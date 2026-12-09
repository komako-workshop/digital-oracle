from __future__ import annotations

import json
import sys
import threading
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderError, ProviderParseError
from digital_oracle.providers.gpu_spot import (
    AKASH_GPU_PRICES_URL,
    SPOT_CAVEAT,
    VAST_BUNDLES_URL,
    GpuSpotProvider,
    GpuSpotQuote,
    GpuSpotSnapshot,
    canonical_model,
    summarize_akash_models,
    summarize_vast_offers,
)

AS_OF = "2026-12-09T12:00:00Z"


def offer(dph_total: Any, num_gpus: Any = 1, verification: str = "verified", gpu_name: str = "H100 SXM") -> dict[str, Any]:
    return {
        "id": 1,
        "gpu_name": gpu_name,
        "num_gpus": num_gpus,
        "dph_total": dph_total,
        "verification": verification,
        "rentable": True,
        "geolocation": "Texas, US",
    }


# Per-GPU prices 1, 2, 3, 4, 5 USD/h among verified hosts, plus two
# unverified machines priced far off the market.
H100_OFFERS = [
    offer(3.0, 1),
    offer(8.0, 8),  # 1.00 per GPU
    offer(8.0, 4),  # 2.00
    offer(8.0, 2),  # 4.00
    offer(5.0, 1),
    offer(0.2, 1, "unverified"),
    offer(40.0, 2, "deverified"),
]

AKASH_PAYLOAD = {
    "availability": {"total": 331, "available": 96},
    "models": [
        {
            "vendor": "nvidia", "model": "h100", "ram": "80Gi", "interface": "SXM5",
            "availability": {"total": 56, "available": 9},
            "providerAvailability": {"total": 6, "available": 3},
            "price": {"currency": "USD", "min": 1.14, "max": 2.48, "avg": 1.59, "weightedAverage": 1.5, "med": 1.4},
        },
        {
            "vendor": "nvidia", "model": "a100", "ram": "40Gi", "interface": "PCIe",
            "availability": {"total": 4, "available": 4},
            "price": {"currency": "USD", "min": 0.6, "max": 0.9, "med": 0.7},
        },
        {
            "vendor": "nvidia", "model": "a100", "ram": "80Gi", "interface": "SXM4",
            "availability": {"total": 30, "available": 2},
            "price": {"currency": "USD", "min": 0.75, "max": 1.6, "med": 1.1},
        },
        {
            "vendor": "nvidia", "model": "a100", "ram": "24Gi", "interface": "PCIe",
            "availability": {"total": 500, "available": 0},
            "price": {"currency": "USD", "min": 0, "max": 0, "med": 0},
        },
        {
            "vendor": "nvidia", "model": "rtx4090", "ram": "24Gi", "interface": "PCIe",
            "availability": {"total": 7, "available": 1},
            "price": {"currency": "USD", "min": 0.3, "max": 0.6, "med": 0.45},
        },
        "garbage",
    ],
}


class FakeGpuClient:
    """Routes Vast.ai by the first requested gpu_name, Akash by URL."""

    def __init__(self, *, vast: Mapping[str, Any] | None = None, akash: Any = None) -> None:
        self.vast = dict(vast or {})
        self.akash = akash
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []
        self._lock = threading.Lock()

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        with self._lock:
            self.calls.append((url, params))
        if url == AKASH_GPU_PRICES_URL:
            value = self.akash
        elif url == VAST_BUNDLES_URL:
            query = json.loads(str((params or {})["q"]))
            value = self.vast.get(query["gpu_name"]["in"][0], {"offers": []})
        else:
            raise AssertionError(f"unexpected url {url}")
        if value is None:
            raise HttpClientError(f"request failed (HTTP 503): {url}", status=503, url=url)
        if isinstance(value, Exception):
            raise value
        return value

    def vast_queries(self) -> list[dict[str, Any]]:
        return [json.loads(str(params["q"])) for url, params in self.calls if url == VAST_BUNDLES_URL]


class CanonicalModelTests(unittest.TestCase):
    def test_aliases(self) -> None:
        cases = {
            "h100": "H100",
            " H100 ": "H100",
            "a100": "A100",
            "rtx4090": "RTX 4090",
            "4090": "RTX 4090",
            "RTX-4090": "RTX 4090",
            "rtx 4090": "RTX 4090",
            "5090": "RTX 5090",
            "rtx-5090": "RTX 5090",
            "h200": "H200",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(canonical_model(raw), expected)

    def test_unknown_model_is_normalised_not_rejected(self) -> None:
        self.assertEqual(canonical_model("l40s"), "L40S")
        self.assertEqual(canonical_model("rtx-a6000"), "RTX A6000")


class SummarizeVastOffersTests(unittest.TestCase):
    def test_per_gpu_price_distribution(self) -> None:
        quote = summarize_vast_offers(H100_OFFERS, model="H100", as_of=AS_OF)
        self.assertEqual(quote.venue, "vast.ai")
        self.assertEqual(quote.model, "H100")
        self.assertEqual(quote.n, 5)
        self.assertAlmostEqual(quote.low, 1.0)
        self.assertAlmostEqual(quote.p25, 2.0)
        self.assertAlmostEqual(quote.median, 3.0)
        self.assertAlmostEqual(quote.p75, 4.0)
        self.assertAlmostEqual(quote.high, 5.0)
        self.assertEqual(quote.as_of, AS_OF)

    def test_multi_gpu_machine_is_priced_per_gpu(self) -> None:
        quote = summarize_vast_offers([offer(16.0, 8)], model="H100", as_of=AS_OF)
        self.assertAlmostEqual(quote.median, 2.0)
        self.assertEqual(quote.n, 1)

    def test_even_sample_interpolates_the_median(self) -> None:
        quote = summarize_vast_offers([offer(p) for p in (1.0, 2.0, 3.0, 4.0)], model="H100", as_of=AS_OF)
        self.assertAlmostEqual(quote.median, 2.5)
        self.assertAlmostEqual(quote.p25, 1.75)
        self.assertAlmostEqual(quote.p75, 3.25)

    def test_unverified_excluded_by_default_and_counted(self) -> None:
        quote = summarize_vast_offers(H100_OFFERS, model="H100", as_of=AS_OF)
        self.assertEqual(quote.note, "verified hosts only; 2 unverified offers excluded")

    def test_note_without_exclusions(self) -> None:
        quote = summarize_vast_offers([offer(2.0)], model="H100", as_of=AS_OF)
        self.assertEqual(quote.note, "verified hosts only")

    def test_include_unverified(self) -> None:
        quote = summarize_vast_offers(H100_OFFERS, model="H100", as_of=AS_OF, include_unverified=True)
        self.assertEqual(quote.n, 7)
        self.assertAlmostEqual(quote.low, 0.2)
        self.assertAlmostEqual(quote.high, 20.0)
        self.assertEqual(quote.note, "verified and unverified hosts")

    def test_broken_offers_are_ignored(self) -> None:
        offers = [
            offer(2.0),
            offer(None),
            offer(0.0),
            offer(-1.0),
            offer(4.0, 0),
            offer(4.0, None),
            "garbage",
        ]
        quote = summarize_vast_offers(offers, model="H100", as_of=AS_OF)
        self.assertEqual(quote.n, 1)
        self.assertEqual(quote.note, "verified hosts only")

    def test_numeric_strings_are_accepted(self) -> None:
        quote = summarize_vast_offers([offer("6.0", "2")], model="H100", as_of=AS_OF)
        self.assertAlmostEqual(quote.median, 3.0)

    def test_no_usable_offers_returns_none(self) -> None:
        self.assertIsNone(summarize_vast_offers([], model="H100", as_of=AS_OF))
        self.assertIsNone(
            summarize_vast_offers([offer(1.0, 1, "unverified")], model="H100", as_of=AS_OF)
        )


class SummarizeAkashTests(unittest.TestCase):
    def test_h100_quote(self) -> None:
        quote = summarize_akash_models(AKASH_PAYLOAD, model="H100", as_of=AS_OF)
        self.assertEqual(quote.venue, "akash")
        self.assertAlmostEqual(quote.median, 1.4)
        self.assertAlmostEqual(quote.low, 1.14)
        self.assertAlmostEqual(quote.high, 2.48)
        self.assertIsNone(quote.p25)
        self.assertIsNone(quote.p75)
        self.assertEqual(quote.n, 56)
        self.assertEqual(quote.n_available, 9)
        self.assertEqual(quote.note, "80Gi SXM5; n = listed GPUs")

    def test_picks_variant_with_most_capacity_and_skips_zero_price(self) -> None:
        quote = summarize_akash_models(AKASH_PAYLOAD, model="A100", as_of=AS_OF)
        # 24Gi lists 500 GPUs but has no price; 80Gi (30) beats 40Gi (4).
        self.assertEqual(quote.n, 30)
        self.assertEqual(quote.n_available, 2)
        self.assertAlmostEqual(quote.median, 1.1)
        self.assertIn("80Gi SXM4", quote.note)

    def test_canonical_name_maps_to_akash_slug(self) -> None:
        quote = summarize_akash_models(AKASH_PAYLOAD, model="RTX 4090", as_of=AS_OF)
        self.assertEqual(quote.model, "RTX 4090")
        self.assertAlmostEqual(quote.median, 0.45)

    def test_unlisted_model_returns_none(self) -> None:
        self.assertIsNone(summarize_akash_models(AKASH_PAYLOAD, model="H200", as_of=AS_OF))

    def test_malformed_payload(self) -> None:
        for payload in ([], {"models": {}}, {"error": "x"}, None):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    summarize_akash_models(payload, model="H100", as_of=AS_OF)


class QuoteAndSnapshotTests(unittest.TestCase):
    def quote(self, model: str, venue: str, n: int) -> GpuSpotQuote:
        return GpuSpotQuote(model=model, venue=venue, median=2.0, p25=None, p75=None, low=1.0, high=3.0, n=n, as_of=AS_OF)

    def test_is_thin_below_ten_samples(self) -> None:
        self.assertTrue(self.quote("H100", "akash", 9).is_thin)
        self.assertFalse(self.quote("H100", "akash", 10).is_thin)

    def test_snapshot_quote_lookup(self) -> None:
        vast = self.quote("RTX 4090", "vast.ai", 40)
        akash = self.quote("RTX 4090", "akash", 7)
        snapshot = GpuSpotSnapshot(as_of=AS_OF, quotes=(vast, akash, self.quote("H100", "akash", 56)))
        self.assertIs(snapshot.quote("4090"), vast)
        self.assertIs(snapshot.quote("rtx-4090", "Akash"), akash)
        self.assertIs(snapshot.quote("RTX 4090", "vast"), vast)
        self.assertIsNone(snapshot.quote("H100", "vast.ai"))
        self.assertIsNone(snapshot.quote("A100"))

    def test_snapshot_carries_the_thin_market_caveat(self) -> None:
        snapshot = GpuSpotSnapshot(as_of=AS_OF, quotes=())
        self.assertEqual(snapshot.caveat, SPOT_CAVEAT)
        self.assertIn("Thin spot market", SPOT_CAVEAT)
        self.assertIn("hyperscaler", SPOT_CAVEAT)


class GpuSpotProviderTests(unittest.TestCase):
    def test_vast_query_shape(self) -> None:
        client = FakeGpuClient(vast={"H100 SXM": {"offers": H100_OFFERS}})
        GpuSpotProvider(client).get_vast_quote("h100")
        url, params = client.calls[0]
        self.assertEqual(url, VAST_BUNDLES_URL)
        self.assertEqual(list(params), ["q"])
        self.assertIsInstance(params["q"], str)
        query = json.loads(params["q"])
        self.assertEqual(query["gpu_name"], {"in": ["H100 SXM", "H100 NVL", "H100 PCIE"]})
        self.assertEqual(query["rentable"], {"eq": True})
        self.assertEqual(query["type"], "on-demand")

    def test_vast_query_for_alias_and_unknown_model(self) -> None:
        client = FakeGpuClient(
            vast={"RTX 4090": {"offers": [offer(0.4)]}, "L40S": {"offers": [offer(0.9)]}}
        )
        provider = GpuSpotProvider(client)
        self.assertEqual(provider.get_vast_quote("4090").model, "RTX 4090")
        self.assertEqual(provider.get_vast_quote("l40s").model, "L40S")
        self.assertEqual(
            [query["gpu_name"]["in"] for query in client.vast_queries()], [["RTX 4090"], ["L40S"]]
        )

    def test_vast_quote_values_and_timestamp(self) -> None:
        client = FakeGpuClient(vast={"H100 SXM": {"offers": H100_OFFERS}})
        quote = GpuSpotProvider(client).get_vast_quote()
        self.assertAlmostEqual(quote.median, 3.0)
        self.assertRegex(quote.as_of, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_provider_level_include_unverified(self) -> None:
        client = FakeGpuClient(vast={"H100 SXM": {"offers": H100_OFFERS}})
        quote = GpuSpotProvider(client, include_unverified=True).get_vast_quote("H100")
        self.assertEqual(quote.n, 7)

    def test_vast_no_offers_raises_provider_error(self) -> None:
        client = FakeGpuClient(vast={"H100 SXM": {"offers": []}})
        with self.assertRaises(ProviderError):
            GpuSpotProvider(client).get_vast_quote("H100")

    def test_vast_malformed_payload(self) -> None:
        for payload in ({"offers": None}, [], {"error": "rate limited"}):
            with self.subTest(payload=payload):
                client = FakeGpuClient(vast={"H100 SXM": payload})
                with self.assertRaises(ProviderParseError):
                    GpuSpotProvider(client).get_vast_quote("H100")

    def test_akash_quote_and_unlisted_model(self) -> None:
        provider = GpuSpotProvider(FakeGpuClient(akash=AKASH_PAYLOAD))
        self.assertEqual(provider.get_akash_quote("h100").n, 56)
        with self.assertRaises(ProviderError):
            provider.get_akash_quote("H200")

    def test_akash_payload_is_fetched_once_for_all_models(self) -> None:
        client = FakeGpuClient(akash=AKASH_PAYLOAD)
        provider = GpuSpotProvider(client)
        provider.get_akash_quote("H100")
        provider.get_akash_quote("A100")
        provider.get_akash_quote("4090")
        self.assertEqual([url for url, _ in client.calls], [AKASH_GPU_PRICES_URL])

    def test_vast_is_cached_per_model(self) -> None:
        client = FakeGpuClient(vast={"H100 SXM": {"offers": H100_OFFERS}, "RTX 4090": {"offers": [offer(0.4)]}})
        provider = GpuSpotProvider(client)
        provider.get_vast_quote("H100")
        provider.get_vast_quote("h100")
        provider.get_vast_quote("4090")
        self.assertEqual(len(client.calls), 2)

    def test_spot_prices_both_venues(self) -> None:
        client = FakeGpuClient(
            vast={"H100 SXM": {"offers": H100_OFFERS}, "RTX 4090": {"offers": [offer(0.4), offer(0.5)]}},
            akash=AKASH_PAYLOAD,
        )
        snapshot = GpuSpotProvider(client).get_spot_prices(["h100", "4090"])
        self.assertEqual(
            [(q.venue, q.model) for q in snapshot.quotes],
            [("vast.ai", "H100"), ("akash", "H100"), ("vast.ai", "RTX 4090"), ("akash", "RTX 4090")],
        )
        self.assertEqual(snapshot.errors, ())
        self.assertEqual(snapshot.caveat, SPOT_CAVEAT)
        self.assertAlmostEqual(snapshot.quote("H100", "vast.ai").median, 3.0)
        self.assertAlmostEqual(snapshot.quote("H100", "akash").median, 1.4)

    def test_partial_failure_lands_in_errors(self) -> None:
        # Akash is down and Vast.ai has no A100 listing; H100 on Vast.ai survives.
        client = FakeGpuClient(vast={"H100 SXM": {"offers": H100_OFFERS}}, akash=None)
        snapshot = GpuSpotProvider(client).get_spot_prices(["H100", "A100"])
        self.assertEqual([(q.venue, q.model) for q in snapshot.quotes], [("vast.ai", "H100")])
        errors = dict(snapshot.errors)
        self.assertEqual(set(errors), {"akash:H100", "vast.ai:A100", "akash:A100"})
        self.assertTrue(errors["akash:H100"].startswith("HttpClientError: "))
        self.assertTrue(errors["vast.ai:A100"].startswith("ProviderError: "))
        self.assertIsNone(snapshot.quote("A100"))

    def test_default_models(self) -> None:
        client = FakeGpuClient(
            vast={
                "H100 SXM": {"offers": H100_OFFERS},
                "A100 SXM4": {"offers": [offer(0.8)]},
                "RTX 4090": {"offers": [offer(0.4)]},
            },
            akash=AKASH_PAYLOAD,
        )
        snapshot = GpuSpotProvider(client).get_spot_prices()
        self.assertEqual(len(snapshot.quotes), 6)
        self.assertEqual({q.model for q in snapshot.quotes}, {"H100", "A100", "RTX 4090"})

    def test_everything_failing_raises(self) -> None:
        client = FakeGpuClient(vast={"H100 SXM": HttpClientError("boom", status=500)}, akash=None)
        with self.assertRaises(ProviderError) as ctx:
            GpuSpotProvider(client).get_spot_prices(["H100"])
        self.assertIn("vast.ai:H100", str(ctx.exception))
        self.assertIn("akash:H100", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()

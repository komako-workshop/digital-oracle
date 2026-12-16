from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from _fake_http import RoutedClient, http_error
from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderError, ProviderParseError

from digital_oracle.providers.gpu_cloud import (
    CLOUD_CAVEAT,
    CLOUD_GPU_IDS,
    UNITED_COMPUTE_GPUS_URL,
    UNITED_COMPUTE_OFFERS_URL,
    GpuCloudProvider,
    canonical_cloud_model,
    parse_gpu_index,
    summarize_cloud_offers,
)

UPDATED = "2026-12-16T00:04:10.334Z"


def offer(provider: str, price: Any, *, cloud: str = "datacenter", gpu_id: str = "h100-sxm-80gb",
          count: Any = 1, in_stock: Any = True, pricing: str = "on_demand", currency: str = "USD") -> dict[str, Any]:
    return {
        "gpu_id": gpu_id, "gpu_name": "H100 SXM", "vram_gb": 80, "provider_id": provider,
        "provider_name": provider.title(), "cloud_type": cloud, "pricing": pricing, "currency": currency,
        "gpu_count": count, "price_per_hour": price, "in_stock": in_stock,
    }


def offers_payload(*offers: Any, stale: bool = False, updated: Any = UPDATED) -> dict[str, Any]:
    return {"updated_at": updated, "stale": stale, "count": len(offers), "offers": list(offers)}


# Per-GPU prices 1, 2, 3, 4, 5 across five clouds; vast lists two tiers.
H100 = offers_payload(
    offer("vast", 1.0, cloud="community"),
    offer("akash", 2.0, cloud="community"),
    offer("vast", 3.0),
    offer("runpod", 4.0),
    offer("lambda", 10.0, count=2),                       # 5.00 per GPU
    offer("aws", 9.0, in_stock=False),                    # out of stock
    offer("gcp", 0.5, pricing="spot"),                    # not on-demand
    offer("ovh", 2.5, currency="EUR"),                    # not dollars
    offer("azure", 3.0, gpu_id="h200-sxm-141gb"),         # another GPU
    offer("broken", None),
    offer("zero", 0),
    "garbage",
)

INDEX = {
    "updated_at": UPDATED, "stale": False, "count": 2,
    "gpus": [
        {"id": "h100-sxm-80gb", "name": "H100 SXM", "vram_gb": 80, "class": "datacenter",
         "cheapest_price_per_hour": 1.7356, "cheapest_provider_id": "vast",
         "cheapest_datacenter_price_per_hour": 3.0076, "cheapest_community_price_per_hour": 1.7356,
         "cheapest_spot_price_per_hour": 0.425, "offers_in_stock": 17, "offers_total": 47, "providers_in_stock": 16},
        {"id": "b200-sxm-180gb", "name": "B200 SXM"},
        {"name": "no id"},
        "garbage",
    ],
}


class CanonicalCloudModelTests(unittest.TestCase):
    def test_aliases(self) -> None:
        cases = {"h100": "H100", " H100 ": "H100", "H100 SXM": "H100", "h100-sxm-80gb": "H100",
                 "h200": "H200", "b200": "B200", "B200 SXM": "B200", "4090": "RTX 4090", "rtx-5090": "RTX 5090"}
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(canonical_cloud_model(raw), expected)

    def test_default_models_map_to_sxm_builds(self) -> None:
        self.assertEqual(CLOUD_GPU_IDS["H100"], "h100-sxm-80gb")
        self.assertEqual(CLOUD_GPU_IDS["H200"], "h200-sxm-141gb")
        self.assertEqual(CLOUD_GPU_IDS["B200"], "b200-sxm-180gb")


class SummarizeCloudOffersTests(unittest.TestCase):
    def test_distribution_over_in_stock_on_demand_dollar_offers(self) -> None:
        quote = summarize_cloud_offers(H100, model="H100", gpu_id="h100-sxm-80gb")
        assert quote is not None
        self.assertEqual((quote.n, quote.providers), (5, 4))
        self.assertAlmostEqual(quote.low, 1.0)
        self.assertAlmostEqual(quote.p25, 2.0)
        self.assertAlmostEqual(quote.median, 3.0)
        self.assertAlmostEqual(quote.p75, 4.0)
        self.assertAlmostEqual(quote.high, 5.0)
        self.assertEqual(quote.cheapest_provider, "Vast")
        self.assertAlmostEqual(quote.datacenter_median, 4.0)  # 3, 4, 5
        self.assertAlmostEqual(quote.community_low, 1.0)
        self.assertEqual(quote.as_of, UPDATED)
        self.assertEqual((quote.gpu_name, quote.vram_gb), ("H100 SXM", 80))
        self.assertAlmostEqual(quote.spread_pct, 200.0)
        self.assertFalse(quote.feed_stale)
        self.assertTrue(quote.is_thin, "four clouds is a thin sample")

    def test_missing_optional_fields_fall_back(self) -> None:
        bare = {"gpu_id": "h100-sxm-80gb", "provider_id": "solo", "price_per_hour": "2.5"}
        quote = summarize_cloud_offers(offers_payload(bare, stale=True), model="H100", gpu_id="h100-sxm-80gb")
        assert quote is not None
        self.assertAlmostEqual(quote.median, 2.5)
        self.assertEqual((quote.gpu_name, quote.vram_gb, quote.cheapest_provider), ("H100", None, "solo"))
        self.assertIsNone(quote.datacenter_median)
        self.assertIsNone(quote.community_low)
        self.assertTrue(quote.feed_stale)

    def test_no_usable_offer_is_none_and_bad_shape_raises(self) -> None:
        self.assertIsNone(summarize_cloud_offers(offers_payload(), model="H100", gpu_id="h100-sxm-80gb"))
        self.assertIsNone(summarize_cloud_offers(H100, model="A100", gpu_id="a100-sxm-80gb"))
        for payload in (None, [], {"offers": None}, {"gpus": []}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    summarize_cloud_offers(payload, model="H100", gpu_id="h100-sxm-80gb")

    def test_index_rows(self) -> None:
        rows = parse_gpu_index(INDEX)
        self.assertEqual([row.gpu_id for row in rows], ["h100-sxm-80gb", "b200-sxm-180gb"])
        self.assertAlmostEqual(rows[0].cheapest, 1.7356)
        self.assertEqual((rows[0].offers_in_stock, rows[0].providers_in_stock), (17, 16))
        self.assertIsNone(rows[1].cheapest)
        self.assertEqual(rows[1].offers_in_stock, 0)
        with self.assertRaises(ProviderParseError):
            parse_gpu_index({"gpus": ["garbage"]})


class GpuCloudProviderTests(unittest.TestCase):
    def client(self, **by_gpu: Any) -> RoutedClient:
        def offers(params: dict[str, object]) -> Any:
            return by_gpu.get(str(params["gpu"]).replace("-", "_"), offers_payload())

        return RoutedClient({UNITED_COMPUTE_OFFERS_URL: offers, UNITED_COMPUTE_GPUS_URL: INDEX})

    def test_get_quote_asks_for_the_sxm_build(self) -> None:
        client = self.client(h100_sxm_80gb=H100)
        quote = GpuCloudProvider(client).get_quote("h100")
        self.assertEqual(quote.model, "H100")
        self.assertEqual(client.calls, [(UNITED_COMPUTE_OFFERS_URL, {"gpu": "h100-sxm-80gb"})])

    def test_unknown_model_is_passed_through_as_a_feed_id(self) -> None:
        client = self.client()
        with self.assertRaisesRegex(ProviderError, "no in-stock on-demand"):
            GpuCloudProvider(client).get_quote("l40s-48gb")
        self.assertEqual(client.calls[0][1], {"gpu": "l40s-48gb"})

    def test_quote_without_a_timestamp_is_schema_drift(self) -> None:
        client = self.client(h100_sxm_80gb=offers_payload(offer("vast", 2.0), updated=None))
        with self.assertRaisesRegex(ProviderParseError, "updated_at"):
            GpuCloudProvider(client).get_quote("H100")

    def test_get_quotes_keeps_what_arrived_and_names_what_did_not(self) -> None:
        client = self.client(h100_sxm_80gb=H100, b200_sxm_180gb=http_error(503))
        snapshot = GpuCloudProvider(client).get_quotes()
        self.assertEqual([q.model for q in snapshot.quotes], ["H100"])
        self.assertEqual(snapshot.quote("h100").n, 5)
        self.assertIsNone(snapshot.quote("B200"))
        self.assertEqual(sorted(label for label, _ in snapshot.errors), ["B200", "H200"])
        errors = dict(snapshot.errors)
        self.assertIn("HttpClientError", errors["B200"])
        self.assertIn("no in-stock on-demand H200", errors["H200"])
        self.assertEqual(snapshot.as_of, UPDATED)
        self.assertEqual(snapshot.caveat, CLOUD_CAVEAT)

    def test_nothing_quotable_raises(self) -> None:
        client = RoutedClient({UNITED_COMPUTE_OFFERS_URL: http_error(None)})
        with self.assertRaisesRegex(ProviderError, "no multi-cloud GPU quotes available"):
            GpuCloudProvider(client).get_quotes(("H100",))
        with self.assertRaises(HttpClientError):
            GpuCloudProvider(client).get_quote("H100")

    def test_results_are_cached_per_gpu(self) -> None:
        client = self.client(h100_sxm_80gb=H100)
        provider = GpuCloudProvider(client)
        provider.get_quote("H100")
        provider.get_quote("h100-sxm-80gb")
        provider.list_gpus()
        provider.list_gpus()
        self.assertEqual(client.urls(), [UNITED_COMPUTE_OFFERS_URL, UNITED_COMPUTE_GPUS_URL])

    def test_metadata(self) -> None:
        self.assertEqual(GpuCloudProvider(RoutedClient()).describe().provider_id, "gpu_cloud")


if __name__ == "__main__":
    unittest.main()

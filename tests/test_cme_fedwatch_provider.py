from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.providers.base import ProviderParseError
from digital_oracle.providers.cme_fedwatch import CMEFedWatchProvider

SAMPLE_RESPONSE = {
    "meetings": [
        {
            "meetingDate": "2026-05-07",
            "currentTarget": "425-450",
            "probabilities": {
                "400-425": "12.5",
                "425-450": "65.3",
                "450-475": "22.2",
            },
        },
        {
            "meetingDate": "2026-06-18",
            "currentTarget": "425-450",
            "probabilities": {
                "375-400": "5.0",
                "400-425": "30.0",
                "425-450": "50.0",
                "450-475": "15.0",
            },
        },
    ]
}

SAMPLE_LIST_FORMAT = [
    {
        "meetingDate": "2026-05-07",
        "currentTarget": "425-450",
        "probabilities": {
            "425-450": "80.0",
            "450-475": "20.0",
        },
    }
]

SAMPLE_ZERO_PROBS = {
    "meetings": [
        {
            "meetingDate": "2026-05-07",
            "currentTarget": "425-450",
            "probabilities": {
                "400-425": "0",
                "425-450": "100.0",
                "450-475": "0.0",
            },
        }
    ]
}

SAMPLE_EMPTY = {"meetings": []}


class FakeJsonClient:
    def __init__(self, data: Any = None) -> None:
        self.data = data
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, params))
        return self.data


class CMEFedWatchProviderTests(unittest.TestCase):
    def test_parse_meetings(self) -> None:
        provider = CMEFedWatchProvider(http_client=FakeJsonClient(SAMPLE_RESPONSE))
        meetings = provider.get_probabilities()
        self.assertEqual(len(meetings), 2)

        m1 = meetings[0]
        self.assertEqual(m1.meeting_date, "2026-05-07")
        self.assertAlmostEqual(m1.current_target_low, 4.25)
        self.assertAlmostEqual(m1.current_target_high, 4.50)
        self.assertEqual(len(m1.probabilities), 3)
        self.assertAlmostEqual(m1.probabilities[0].probability, 0.125)
        self.assertAlmostEqual(m1.probabilities[0].target_low, 4.00)
        self.assertAlmostEqual(m1.probabilities[0].target_high, 4.25)

    def test_list_format(self) -> None:
        provider = CMEFedWatchProvider(http_client=FakeJsonClient(SAMPLE_LIST_FORMAT))
        meetings = provider.get_probabilities()
        self.assertEqual(len(meetings), 1)
        self.assertEqual(meetings[0].meeting_date, "2026-05-07")
        self.assertEqual(len(meetings[0].probabilities), 2)

    def test_zero_probs_filtered(self) -> None:
        provider = CMEFedWatchProvider(http_client=FakeJsonClient(SAMPLE_ZERO_PROBS))
        meetings = provider.get_probabilities()
        self.assertEqual(len(meetings), 1)
        probs = meetings[0].probabilities
        self.assertEqual(len(probs), 1)
        self.assertAlmostEqual(probs[0].probability, 1.0)

    def test_empty_meetings(self) -> None:
        provider = CMEFedWatchProvider(http_client=FakeJsonClient(SAMPLE_EMPTY))
        meetings = provider.get_probabilities()
        self.assertEqual(len(meetings), 0)

    def test_invalid_response_raises(self) -> None:
        provider = CMEFedWatchProvider(http_client=FakeJsonClient("not json"))
        with self.assertRaises(ProviderParseError):
            provider.get_probabilities()

    def test_probabilities_sum_roughly_one(self) -> None:
        provider = CMEFedWatchProvider(http_client=FakeJsonClient(SAMPLE_RESPONSE))
        meetings = provider.get_probabilities()
        for m in meetings:
            total = sum(p.probability for p in m.probabilities)
            self.assertAlmostEqual(total, 1.0, places=2)


class CMEFedWatchMetadataTests(unittest.TestCase):
    def test_describe(self) -> None:
        provider = CMEFedWatchProvider(http_client=FakeJsonClient())
        meta = provider.describe()
        self.assertEqual(meta.provider_id, "cme_fedwatch")
        self.assertIn("FedWatch", meta.display_name)
        self.assertIn("rate_probabilities", meta.capabilities)


class CMEBlockedTests(unittest.TestCase):
    """CME rejects automated clients; the error has to say what to use instead."""

    def test_http_block_is_reported_with_both_working_alternatives(self) -> None:
        from digital_oracle.http import HttpClientError
        from digital_oracle.providers.base import ProviderError

        class BlockedClient:
            def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
                raise HttpClientError("request failed (HTTP 403 Forbidden)", status=403, url=url)

        with self.assertRaises(ProviderError) as ctx:
            CMEFedWatchProvider(http_client=BlockedClient()).get_probabilities()
        message = str(ctx.exception)
        self.assertIn("HTTP 403", message)
        # Both replacements, each as code that can be pasted and run.
        self.assertIn("FedFundsFuturesProvider().get_fed_rate_path()", message)
        self.assertIn('KalshiProvider().list_markets(KalshiMarketQuery(series_ticker="KXFED"))', message)
        # The live smoke classifies this failure as GEO-BLOCKED from the wording.
        self.assertIn("blocks automated clients", message)
        self.assertIsInstance(ctx.exception.__cause__, HttpClientError)

    def test_the_named_alternatives_exist(self) -> None:
        import digital_oracle

        self.assertTrue(callable(digital_oracle.FedFundsFuturesProvider.get_fed_rate_path))
        self.assertTrue(callable(digital_oracle.KalshiProvider.list_markets))
        self.assertIn("series_ticker", digital_oracle.KalshiMarketQuery.__dataclass_fields__)
        doc = CMEFedWatchProvider.__doc__ or ""
        self.assertIn("FedFundsFuturesProvider", doc)
        self.assertIn("KXFED", doc)

    def test_network_failure_without_a_status_is_reported_the_same_way(self) -> None:
        from digital_oracle.http import HttpClientError
        from digital_oracle.providers.base import ProviderError

        class DeadClient:
            def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
                raise HttpClientError("connection reset", status=None, url=url)

        with self.assertRaises(ProviderError) as ctx:
            CMEFedWatchProvider(http_client=DeadClient()).get_probabilities()
        message = str(ctx.exception)
        self.assertIn("no response", message)
        self.assertIn("get_fed_rate_path()", message)
        self.assertIn("KXFED", message)


if __name__ == "__main__":
    unittest.main()

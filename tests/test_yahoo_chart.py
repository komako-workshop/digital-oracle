from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.providers._yahoo_chart import YAHOO_CHART_URL, fetch_chart, parse_chart
from digital_oracle.providers.base import ProviderParseError

DAY = 86400
#: 2026-12-09 05:00:00 UTC = midnight New York, how Yahoo stamps a futures bar.
DEC_9 = 1796792400


def chart_payload(
    closes: list[Any],
    *,
    symbol: str = "ZQH27.CBT",
    last_stamp: int = DEC_9,
    step_days: int = 1,
    gmtoffset: int = -18000,
    price: Any = 95.59,
    extra_meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    count = len(closes)
    stamps = [last_stamp - (count - 1 - index) * step_days * DAY for index in range(count)]
    meta: dict[str, Any] = {
        "currency": "USD",
        "symbol": symbol,
        "instrumentType": "FUTURE",
        "regularMarketTime": last_stamp + 53780,
        "gmtoffset": gmtoffset,
        "regularMarketPrice": price,
        "shortName": "30 Day Federal Funds Futures,Ma",
    }
    meta.update(extra_meta or {})
    return {
        "chart": {
            "result": [{"meta": meta, "timestamp": stamps, "indicators": {"quote": [{"close": closes}]}}],
            "error": None,
        }
    }


class FakeJsonClient:
    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, params))
        return self.payload


class ParseChartTests(unittest.TestCase):
    def test_parses_meta_and_daily_closes(self) -> None:
        series = parse_chart(chart_payload([95.60, 95.595, 95.59]), symbol="ZQH27.CBT")

        self.assertEqual(series.symbol, "ZQH27.CBT")
        self.assertEqual(series.price, 95.59)
        self.assertEqual(series.currency, "USD")
        self.assertEqual(series.instrument_type, "FUTURE")
        self.assertEqual(series.market_time, "2026-12-09T19:56:20Z")
        self.assertEqual([row.date for row in series.observations], ["2026-12-07", "2026-12-08", "2026-12-09"])
        self.assertEqual(series.latest_date, "2026-12-09")
        self.assertEqual(series.latest.value, 95.59)

    def test_null_closes_are_skipped(self) -> None:
        # ^SKEW ships a trailing null for the session that has not printed yet.
        series = parse_chart(chart_payload([152.23, 146.93, 145.27, None], price=145.27), symbol="^SKEW")

        self.assertEqual(len(series.observations), 3)
        self.assertEqual(series.observations[-1].value, 145.27)
        self.assertEqual(series.latest_date, "2026-12-08")

    def test_gmtoffset_puts_the_bar_on_the_exchange_day(self) -> None:
        # 14:30 UTC on 9 Dec, exchange nine hours ahead → already 9 Dec 23:30 local;
        # an exchange ten hours ahead has rolled over to 10 Dec.
        stamp = DEC_9 + 9 * 3600 + 1800
        same_day = parse_chart(chart_payload([1.0], last_stamp=stamp, gmtoffset=9 * 3600), symbol="X")
        next_day = parse_chart(chart_payload([1.0], last_stamp=stamp, gmtoffset=10 * 3600), symbol="X")
        self.assertEqual(same_day.latest_date, "2026-12-09")
        self.assertEqual(next_day.latest_date, "2026-12-10")

    def test_negative_gmtoffset_keeps_an_early_utc_bar_on_the_prior_day(self) -> None:
        # 02:00 UTC on 9 Dec is 20:00 on 8 Dec in Chicago.
        series = parse_chart(
            chart_payload([21.83], last_stamp=DEC_9 - 3 * 3600, gmtoffset=-21600), symbol="^VIX"
        )
        self.assertEqual(series.latest_date, "2026-12-08")

    def test_latest_value_prefers_the_live_price_over_the_last_close(self) -> None:
        series = parse_chart(chart_payload([95.60, 95.595], price=95.59), symbol="ZQH27.CBT")
        self.assertEqual(series.latest_value, 95.59)

    def test_latest_value_falls_back_to_the_last_close(self) -> None:
        series = parse_chart(chart_payload([95.60, 95.595], price=None), symbol="ZQH27.CBT")
        self.assertIsNone(series.price)
        self.assertEqual(series.latest_value, 95.595)

    def test_price_only_payload_has_no_history(self) -> None:
        payload = chart_payload([], price=6.6747, symbol="CNH=X")
        del payload["chart"]["result"][0]["timestamp"]
        series = parse_chart(payload, symbol="CNH=X")

        self.assertEqual(series.observations, ())
        self.assertIsNone(series.latest)
        self.assertIsNone(series.latest_date)
        self.assertEqual(series.latest_value, 6.6747)

    def test_delta_and_pct_delta(self) -> None:
        closes = [100.0] + [101.0] * 6 + [110.0]  # 8 daily bars; 7 days back is 100.0
        series = parse_chart(chart_payload(closes, price=110.0), symbol="SPY")

        self.assertEqual(series.delta(7), 10.0)
        self.assertAlmostEqual(series.pct_delta(7), 10.0)
        self.assertIsNone(series.delta(30))
        self.assertIsNone(series.pct_delta(30))

    def test_pct_delta_is_none_when_the_base_is_zero(self) -> None:
        closes = [0.0] + [1.0] * 6 + [5.0]
        series = parse_chart(chart_payload(closes, price=5.0), symbol="X")
        self.assertEqual(series.delta(7), 5.0)
        self.assertIsNone(series.pct_delta(7))

    def test_symbol_argument_is_used_when_meta_has_none(self) -> None:
        payload = chart_payload([1.0])
        del payload["chart"]["result"][0]["meta"]["symbol"]
        self.assertEqual(parse_chart(payload, symbol="HG=F").symbol, "HG=F")

    def test_missing_result_raises_with_the_upstream_error(self) -> None:
        payload = {"chart": {"result": None, "error": {"code": "Not Found", "description": "No data found"}}}
        with self.assertRaises(ProviderParseError) as caught:
            parse_chart(payload, symbol="ZQH28.CBT")
        self.assertIn("ZQH28.CBT", str(caught.exception))
        self.assertIn("No data found", str(caught.exception))

    def test_malformed_payloads_raise(self) -> None:
        for bad in ([], {"chart": []}, {"chart": {"result": []}}, {"finance": {}}):
            with self.subTest(payload=bad):
                with self.assertRaises(ProviderParseError):
                    parse_chart(bad, symbol="X")


class FetchChartTests(unittest.TestCase):
    def test_requests_range_and_interval(self) -> None:
        client = FakeJsonClient(chart_payload([95.6, 95.59]))
        series = fetch_chart(client, "ZQH27.CBT")

        self.assertEqual(len(series.observations), 2)
        self.assertEqual(client.calls, [(f"{YAHOO_CHART_URL}/ZQH27.CBT", {"range": "3mo", "interval": "1d"})])

    def test_caret_is_percent_encoded_and_equals_is_not(self) -> None:
        client = FakeJsonClient(chart_payload([22.82], symbol="^VIX3M"))
        fetch_chart(client, "^VIX3M", range_="1y")
        fetch_chart(client, "GC=F", range_="5d", interval="1wk")
        fetch_chart(client, "  BTC-USD ")

        self.assertEqual(client.calls[0], (f"{YAHOO_CHART_URL}/%5EVIX3M", {"range": "1y", "interval": "1d"}))
        self.assertEqual(client.calls[1], (f"{YAHOO_CHART_URL}/GC=F", {"range": "5d", "interval": "1wk"}))
        self.assertEqual(client.calls[2][0], f"{YAHOO_CHART_URL}/BTC-USD")

    def test_empty_symbol_is_rejected_before_any_request(self) -> None:
        client = FakeJsonClient(chart_payload([1.0]))
        with self.assertRaises(ValueError):
            fetch_chart(client, "   ")
        self.assertEqual(client.calls, [])

    def test_payload_without_any_price_raises(self) -> None:
        client = FakeJsonClient(chart_payload([None, None], price=None))
        with self.assertRaises(ProviderParseError):
            fetch_chart(client, "DEAD=F")


if __name__ == "__main__":
    unittest.main()

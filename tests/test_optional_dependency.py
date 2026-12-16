"""What happens without ``yfinance``: nothing crashes, and the message says what to install.

The suite itself runs with no third-party package, so "missing" is the real
state on CI. To make the tests independent of the machine they run on, the
import is also forced to fail (``sys.modules["yfinance"] = None``).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from _fake_http import RoutedClient, http_error
import digital_oracle
from digital_oracle import catalog, mcp_server
from digital_oracle.providers import yahoo as yahoo_module
from digital_oracle.providers import yfinance_provider
from digital_oracle.providers._yahoo_chart import YAHOO_CHART_URL, fetch_chart_bars, parse_chart, parse_chart_bars
from digital_oracle.providers.base import MissingDependencyError, ProviderError, ProviderParseError
from digital_oracle.providers.prices import PriceHistoryQuery
from digital_oracle.providers.yahoo import YFINANCE_FALLBACK_NOTE, YahooPriceProvider, _ChartPriceFetcher

DAY = 86_400
START = 1_796_688_000  # 2026-12-08 00:00:00 UTC


def chart_payload(*, closes: list[float | None] | None = None, adjusted: list[float | None] | None = None,
                  offset: int = 0) -> dict[str, Any]:
    closes = closes if closes is not None else [100.0, 102.0, 101.0]
    count = len(closes)
    indicators: dict[str, Any] = {
        "quote": [{
            "open": [None if close is None else close - 1.0 for close in closes],
            "high": [None if close is None else close + 2.0 for close in closes],
            "low": [None if close is None else close - 2.0 for close in closes],
            "close": closes,
            "volume": [1000 + index for index in range(count)],
        }]
    }
    if adjusted is not None:
        indicators["adjclose"] = [{"adjclose": adjusted}]
    return {"chart": {"result": [{
        "meta": {"symbol": "GC=F", "gmtoffset": offset, "regularMarketPrice": closes[-1]},
        "timestamp": [START + index * DAY for index in range(count)],
        "indicators": indicators,
    }], "error": None}}


def without_yfinance() -> Any:
    """``import yfinance`` raises ImportError inside this context, installed or not."""
    return mock.patch.dict(sys.modules, {"yfinance": None})


class ChartBarsTests(unittest.TestCase):
    def test_rows_have_the_shape_the_price_provider_consumes(self) -> None:
        rows = parse_chart_bars(chart_payload(), symbol="GC=F")
        self.assertEqual([row["Date"] for row in rows], ["2026-12-08", "2026-12-09", "2026-12-10"])
        self.assertEqual(rows[0], {"Date": "2026-12-08", "Open": 99.0, "High": 102.0, "Low": 98.0,
                                   "Close": 100.0, "Volume": 1000.0})

    def test_a_bar_without_a_close_is_dropped(self) -> None:
        rows = parse_chart_bars(chart_payload(closes=[100.0, None, 101.0]), symbol="GC=F")
        self.assertEqual([row["Date"] for row in rows], ["2026-12-08", "2026-12-10"])

    def test_prices_are_adjusted_the_way_yfinance_adjusts_them(self) -> None:
        payload = chart_payload(closes=[100.0, 200.0], adjusted=[50.0, 200.0])
        rows = parse_chart_bars(payload, symbol="X")
        self.assertEqual((rows[0]["Open"], rows[0]["High"], rows[0]["Low"], rows[0]["Close"]), (49.5, 51.0, 49.0, 50.0))
        self.assertEqual(rows[1]["Close"], 200.0)
        self.assertEqual(parse_chart_bars(payload, symbol="X", adjust=False)[0]["Close"], 100.0)

    def test_dates_follow_the_exchange_day_not_utc(self) -> None:
        # 00:00 UTC is still the previous evening in New York.
        rows = parse_chart_bars(chart_payload(offset=-5 * 3600), symbol="X")
        self.assertEqual(rows[0]["Date"], "2026-12-07")

    def test_the_live_bar_replaces_the_same_days_earlier_row(self) -> None:
        payload = chart_payload(closes=[100.0, 105.0])
        payload["chart"]["result"][0]["timestamp"] = [START, START + 3600]
        rows = parse_chart_bars(payload, symbol="X")
        self.assertEqual([(row["Date"], row["Close"]) for row in rows], [("2026-12-08", 105.0)])

    @staticmethod
    def stamped(stamps: list[str], *, zone: str | None, offset: int, granularity: str = "1d",
                closes: list[float] | None = None) -> dict[str, Any]:
        """A payload whose bars sit at the given UTC instants (``YYYY-MM-DDTHH:MM``)."""
        seconds = [int(datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc).timestamp()) for stamp in stamps]
        closes = closes or [100.0 + index for index in range(len(stamps))]
        meta: dict[str, Any] = {"symbol": "GC=F", "gmtoffset": offset, "dataGranularity": granularity}
        if zone:
            meta["exchangeTimezoneName"] = zone
        return {"chart": {"result": [{
            "meta": meta,
            "timestamp": seconds,
            "indicators": {"quote": [{
                "open": [close - 1.0 for close in closes], "high": [close + 2.0 for close in closes],
                "low": [close - 2.0 for close in closes], "close": closes,
                "volume": [1000 for _ in closes],
            }]},
        }], "error": None}}

    def test_a_bar_from_the_other_side_of_a_dst_change_keeps_its_own_day(self) -> None:
        """Gold futures bars are stamped at New York midnight: 04:00Z in summer, 05:00Z in winter.

        Read in December with December's offset (-5h), a summer bar lands on
        the evening before: Monday's bar dated Sunday. The zone name fixes it.
        """
        try:
            from zoneinfo import ZoneInfo

            ZoneInfo("America/New_York")
        except Exception:  # noqa: BLE001
            self.skipTest("no time-zone database on this interpreter")
        stamps = ["2026-07-06T04:00", "2026-12-14T05:00"]  # Monday 6 July (EDT), Monday 14 December (EST)
        bars = parse_chart_bars(self.stamped(stamps, zone="America/New_York", offset=-18000), symbol="GC=F")
        self.assertEqual([bar["Date"] for bar in bars], ["2026-07-06", "2026-12-14"])
        closes = parse_chart(self.stamped(stamps, zone="America/New_York", offset=-18000), symbol="GC=F")
        self.assertEqual([row.date for row in closes.observations], ["2026-07-06", "2026-12-14"])

    def test_without_a_zone_name_the_fixed_offset_is_used(self) -> None:
        for zone in (None, "Not/AZone", ""):
            with self.subTest(zone=zone):
                bars = parse_chart_bars(
                    self.stamped(["2026-12-14T05:00", "2026-12-15T05:00"], zone=zone, offset=-18000), symbol="GC=F")
                self.assertEqual([bar["Date"] for bar in bars], ["2026-12-14", "2026-12-15"])

    def test_the_live_row_of_a_weekly_or_monthly_chart_is_folded_into_its_period(self) -> None:
        """Yahoo sends the session in progress as its own last row; one week must stay one bar."""
        weekly = self.stamped(["2026-12-07T05:00", "2026-12-14T05:00", "2026-12-15T21:00"], zone=None, offset=-18000,
                              granularity="1wk", closes=[705.0, 697.0, 688.0])
        bars = parse_chart_bars(weekly, symbol="SPY")
        self.assertEqual([bar["Date"] for bar in bars], ["2026-12-07", "2026-12-14"])
        week = bars[-1]
        self.assertEqual((week["Open"], week["Close"]), (696.0, 688.0), "the week's open, the live close")
        self.assertEqual((week["High"], week["Low"]), (699.0, 686.0), "the wider of the two ranges")
        self.assertEqual(week["Volume"], 2000.0)
        monthly = self.stamped(["2026-11-01T05:00", "2026-12-01T05:00", "2026-12-15T21:00"], zone=None, offset=-18000,
                               granularity="1mo")
        self.assertEqual([bar["Date"] for bar in parse_chart_bars(monthly, symbol="GC=F")], ["2026-11-01", "2026-12-01"])

    def test_separate_periods_and_daily_bars_are_never_folded(self) -> None:
        weekly = self.stamped(["2026-12-07T05:00", "2026-12-14T05:00"], zone=None, offset=-18000, granularity="1wk")
        self.assertEqual(len(parse_chart_bars(weekly, symbol="SPY")), 2)
        daily = self.stamped(["2026-12-14T05:00", "2026-12-15T05:00"], zone=None, offset=-18000, granularity="1d")
        self.assertEqual(len(parse_chart_bars(daily, symbol="SPY")), 2)
        year_end = self.stamped(["2026-12-28T05:00", "2027-01-01T05:00"], zone=None, offset=-18000, granularity="1mo")
        self.assertEqual(len(parse_chart_bars(year_end, symbol="SPY")), 2)

    def test_malformed_payloads_raise_a_parse_error(self) -> None:
        for payload in (None, {}, {"chart": {}}, {"chart": {"result": []}},
                        {"chart": {"result": None, "error": {"code": "Not Found"}}}):
            with self.subTest(payload=payload), self.assertRaises(ProviderParseError):
                parse_chart_bars(payload, symbol="X")
        empty = {"chart": {"result": [{"meta": {}, "indicators": {}}]}}
        self.assertEqual(parse_chart_bars(empty, symbol="X"), [])

    def test_fetch_requests_the_range_and_interval(self) -> None:
        client = RoutedClient({f"{YAHOO_CHART_URL}/GC=F": chart_payload()})
        rows = fetch_chart_bars(client, " GC=F ", range_="1y", interval="1wk")
        self.assertEqual(len(rows), 3)
        self.assertEqual(client.calls, [(f"{YAHOO_CHART_URL}/GC=F", {"range": "1y", "interval": "1wk"})])
        with self.assertRaises(ValueError):
            fetch_chart_bars(client, "  ")


class YahooPriceFallbackTests(unittest.TestCase):
    def test_without_yfinance_the_provider_falls_back_instead_of_raising(self) -> None:
        client = RoutedClient({f"{YAHOO_CHART_URL}/*": chart_payload()})
        with without_yfinance():
            provider = YahooPriceProvider(http_client=client)
        self.assertEqual(provider.backend, "yahoo-chart")
        self.assertEqual(provider.fallback_note, YFINANCE_FALLBACK_NOTE)
        history = provider.get_history(PriceHistoryQuery(symbol="GC=F", limit=2))
        self.assertEqual([bar.date for bar in history.bars], ["2026-12-09", "2026-12-10"])
        self.assertEqual(history.latest.close, 101.0)
        self.assertEqual(history.latest.volume, 1002.0)
        self.assertEqual(history.provider_id, "yahoo")
        self.assertEqual(history.metadata, {"backend": "yahoo-chart", "note": YFINANCE_FALLBACK_NOTE})
        self.assertIn("pip install yfinance", history.metadata["note"])

    def test_the_fallback_maps_limit_and_interval_onto_the_chart_api(self) -> None:
        client = RoutedClient({f"{YAHOO_CHART_URL}/*": chart_payload()})
        with without_yfinance():
            provider = YahooPriceProvider(http_client=client)
        provider.get_history(PriceHistoryQuery(symbol="SPY", interval="w", limit=12))
        provider.get_history(PriceHistoryQuery(symbol="^VIX"))
        self.assertEqual(client.calls[0], (f"{YAHOO_CHART_URL}/SPY", {"range": "6mo", "interval": "1wk"}))
        self.assertEqual(client.calls[1], (f"{YAHOO_CHART_URL}/%5EVIX", {"range": "max", "interval": "1d"}))

    def test_date_filters_still_apply(self) -> None:
        client = RoutedClient({f"{YAHOO_CHART_URL}/*": chart_payload()})
        with without_yfinance():
            provider = YahooPriceProvider(http_client=client)
        history = provider.get_history(PriceHistoryQuery(symbol="GC=F", start_date="2026-12-09", end_date="2026-12-09"))
        self.assertEqual([bar.date for bar in history.bars], ["2026-12-09"])

    def test_an_upstream_failure_is_the_upstreams_error_not_an_import_error(self) -> None:
        client = RoutedClient({f"{YAHOO_CHART_URL}/*": http_error(429)})
        with without_yfinance():
            provider = YahooPriceProvider(http_client=client)
        with self.assertRaises(Exception) as raised:
            provider.get_history(PriceHistoryQuery(symbol="GC=F"))
        self.assertNotIsInstance(raised.exception, ImportError)
        self.assertIn("HTTP 429", str(raised.exception))

    def test_with_yfinance_present_it_is_still_preferred(self) -> None:
        fake_yf = mock.Mock()
        with mock.patch.object(yahoo_module.importlib, "import_module", return_value=fake_yf):
            provider = YahooPriceProvider()
        self.assertEqual(provider.backend, "yfinance")
        self.assertIsNone(provider.fallback_note)

    def test_an_injected_fetcher_is_used_as_is(self) -> None:
        class Fetcher:
            def fetch_history(self, symbol: str, *, period: str, interval: str) -> list[dict[str, Any]]:
                return [{"Date": "2026-12-08", "Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5, "Volume": 3}]

        with without_yfinance():
            provider = YahooPriceProvider(fetcher=Fetcher())
        self.assertEqual(provider.backend, "custom")
        history = provider.get_history(PriceHistoryQuery(symbol="X"))
        self.assertEqual(history.metadata, {"backend": "custom"})
        self.assertEqual(history.latest.close, 1.5)

    def test_the_stooq_alias_inherits_the_fallback(self) -> None:
        with without_yfinance():
            provider = digital_oracle.StooqProvider()
        self.assertEqual(provider._provider.backend, "yahoo-chart")

    def test_the_chart_fetcher_is_a_price_fetcher(self) -> None:
        client = RoutedClient({f"{YAHOO_CHART_URL}/*": chart_payload()})
        rows = _ChartPriceFetcher(client).fetch_history("GC=F", period="3mo", interval="1d")
        self.assertEqual(len(rows), 3)
        self.assertEqual(_ChartPriceFetcher.backend, "yahoo-chart")


class OptionsWithoutYfinanceTests(unittest.TestCase):
    def test_building_the_options_provider_raises_one_clear_typed_error(self) -> None:
        with without_yfinance(), self.assertRaises(MissingDependencyError) as raised:
            digital_oracle.YFinanceProvider()
        error = raised.exception
        self.assertIsInstance(error, ImportError, "what earlier releases raised; the smoke reports it as SKIPPED")
        self.assertIsInstance(error, ProviderError, "so `except ProviderError` degrades like any other source")
        self.assertEqual((error.package, error.install_hint), ("yfinance", "pip install yfinance"))
        self.assertIn("pip install yfinance", str(error))
        self.assertIn("uv run --no-project --with yfinance", str(error))
        self.assertIn("no standard-library fallback", str(error))
        self.assertIsNone(error.__cause__, "no chained traceback noise")

    def test_the_smoke_still_reports_it_as_skipped(self) -> None:
        from digital_oracle import smoke

        with without_yfinance():
            try:
                digital_oracle.YFinanceProvider()
            except ImportError as exc:
                self.assertEqual(smoke.classify(exc), smoke.SKIPPED)
            else:  # pragma: no cover - failure path
                self.fail("expected the missing package to raise")

    def test_importing_the_package_never_needs_yfinance(self) -> None:
        code = (
            "import sys; sys.modules['yfinance'] = None; "
            "import digital_oracle, digital_oracle.mcp_server, digital_oracle.catalog; "
            "from digital_oracle import YahooPriceProvider, YFinanceProvider, StooqProvider, snapshot; "
            "print(YahooPriceProvider().backend)"
        )
        completed = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT),
                                   env={**os.environ, "PYTHONPATH": str(ROOT)}, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "yahoo-chart")

    def test_availability_probe(self) -> None:
        with mock.patch("importlib.util.find_spec", return_value=None):
            self.assertFalse(yfinance_provider.yfinance_available())
        with mock.patch("importlib.util.find_spec", return_value=object()):
            self.assertTrue(yfinance_provider.yfinance_available())
        with mock.patch("importlib.util.find_spec", side_effect=ValueError("yfinance.__spec__ is None")):
            self.assertFalse(yfinance_provider.yfinance_available())


class McpWithoutYfinanceTests(unittest.TestCase):
    """The MCP server on a machine with the standard library and nothing else."""

    def call(self, server: mcp_server.OracleMcpServer, arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        response = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                          "params": {"name": "oracle_signal", "arguments": arguments}})
        result = response["result"]
        return json.loads(result["content"][0]["text"]), result["isError"]

    def test_options_degrade_to_an_install_hint_and_the_server_keeps_serving(self) -> None:
        server = mcp_server.OracleMcpServer(mcp_server.ServerConfig(cache_ttl=0))
        with without_yfinance():
            payload, is_error = self.call(server, {"provider": "yfinance", "action": "get_expirations",
                                                   "params": {"ticker": "SPY"}})
        self.assertTrue(is_error)
        self.assertEqual(payload["summary_line"], "Unavailable here: the optional package yfinance is not installed.")
        self.assertIn("pip install yfinance", payload["hint"])
        self.assertIn("Every other provider works without it", payload["hint"])
        listing = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(len(listing["result"]["tools"]), 5)

    def test_price_history_works_through_the_fallback_and_says_so(self) -> None:
        client = RoutedClient({f"{YAHOO_CHART_URL}/*": chart_payload()})
        server = mcp_server.OracleMcpServer(mcp_server.ServerConfig(cache_ttl=0))
        server.tools.provider_factory = lambda entry: YahooPriceProvider(http_client=client)
        with without_yfinance():
            payload, is_error = self.call(server, {"provider": "yahoo", "action": "get_history",
                                                   "params": {"symbol": "GC=F", "limit": 2}})
        self.assertFalse(is_error, payload)
        self.assertEqual(payload["note"], YFINANCE_FALLBACK_NOTE)
        self.assertEqual([bar["date"] for bar in payload["result"]["bars"]], ["2026-12-09", "2026-12-10"])
        self.assertEqual(payload["result"]["bars"][-1]["close"], 101.0)

    def test_the_catalogue_reports_both_yahoo_providers_honestly(self) -> None:
        server = mcp_server.OracleMcpServer(mcp_server.ServerConfig(cache_ttl=0))
        with mock.patch.object(catalog, "yfinance_available", return_value=False):
            payload, _ = server.tools.call("oracle_list_providers", {})
        status = {row["id"]: row["status"] for row in payload["providers"]}
        self.assertTrue(status["yahoo"].startswith("ready (keyless chart endpoint"))
        self.assertEqual(status["yfinance"], "needs the optional package: pip install yfinance")
        self.assertEqual(sum(1 for value in status.values() if value.startswith("ready")), 33)
        self.assertIn("34 keyless providers, 33 callable here", payload["summary_line"])


if __name__ == "__main__":
    unittest.main()

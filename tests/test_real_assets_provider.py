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
from digital_oracle.providers._yahoo_chart import YAHOO_CHART_URL
from digital_oracle.providers.real_assets import (
    DEFAULT_REAL_ASSETS,
    REAL_ASSET_SYMBOLS,
    RealAssetsProvider,
    resolve_real_asset,
)

DAY = 86_400
START = 1_790_000_000 - (1_790_000_000 % DAY) + 15 * 3600


def chart(symbol: str, closes: list[Any], *, currency: str = "USD", price: Any = None) -> dict[str, Any]:
    meta: dict[str, Any] = {"symbol": symbol, "currency": currency, "gmtoffset": 0}
    if price is not None:
        meta.update(regularMarketPrice=price, regularMarketTime=START + len(closes) * DAY)
    return {"chart": {"result": [{
        "meta": meta,
        "timestamp": [START + i * DAY for i in range(len(closes))],
        "indicators": {"quote": [{"close": closes}]},
    }], "error": None}}


def url(symbol: str) -> str:
    return f"{YAHOO_CHART_URL}/{symbol}"


RISING = [50.0 + i for i in range(41)]  # 50 … 90, one a day


class WhitelistTests(unittest.TestCase):
    def test_task_symbols_are_whitelisted_with_units(self) -> None:
        units = {symbol: info.unit for symbol, info in REAL_ASSET_SYMBOLS.items()}
        self.assertEqual(units, {"TTF=F": "EUR/MWh", "BDRY": "USD", "SRUUF": "USD", "U-UN.TO": "CAD", "^SKEW": "pts"})
        self.assertEqual(DEFAULT_REAL_ASSETS, ("TTF=F", "BDRY", "SRUUF", "^SKEW"))
        keys = [info.key for info in REAL_ASSET_SYMBOLS.values()]
        self.assertEqual(len(keys), len(set(keys)))
        for info in REAL_ASSET_SYMBOLS.values():
            self.assertTrue(info.title and info.note)

    def test_resolve_by_ticker_or_key(self) -> None:
        self.assertEqual(resolve_real_asset(" ttf=f ").symbol, "TTF=F")
        self.assertEqual(resolve_real_asset("dry_bulk").symbol, "BDRY")
        self.assertEqual(resolve_real_asset("^skew").key, "skew")
        self.assertEqual(resolve_real_asset("u-un.to").unit, "CAD")
        with self.assertRaisesRegex(ValueError, "not a whitelisted real-asset symbol"):
            resolve_real_asset("AAPL")


class RealAssetsProviderTests(unittest.TestCase):
    def test_series_with_changes(self) -> None:
        client = RoutedClient({url("TTF=F"): chart("TTF=F", RISING, currency="EUR", price=90.5)})
        series = RealAssetsProvider(client).get_series("ttf")
        self.assertEqual((series.symbol, series.unit, series.currency), ("TTF=F", "EUR/MWh", "EUR"))
        self.assertEqual((series.latest_value, series.price), (90.0, 90.5))
        self.assertEqual((series.delta_7d, series.delta_30d), (7.0, 30.0))
        self.assertAlmostEqual(series.pct_7d, 7.0 / 83.0 * 100.0)
        self.assertAlmostEqual(series.pct_30d, 50.0)
        self.assertEqual(series.as_of, series.observations[-1].date)
        self.assertEqual(client.calls, [(url("TTF=F"), {"range": "3mo", "interval": "1d"})])

    def test_caret_symbol_is_percent_encoded(self) -> None:
        client = RoutedClient({url("%5ESKEW"): chart("^SKEW", [135.0, 136.0])})
        series = RealAssetsProvider(client).get_series("^SKEW")
        self.assertEqual(series.latest_value, 136.0)
        self.assertIsNone(series.delta_7d, "two closes are not a week of history")
        self.assertIsNone(series.pct_30d)

    def test_null_closes_are_skipped(self) -> None:
        client = RoutedClient({url("BDRY"): chart("BDRY", [13.0, None, 13.5, None])})
        series = RealAssetsProvider(client).get_series("BDRY")
        self.assertEqual([obs.value for obs in series.observations], [13.0, 13.5])

    def test_quote_without_daily_closes_is_schema_drift(self) -> None:
        client = RoutedClient({url("SRUUF"): chart("SRUUF", [], price=17.6)})
        with self.assertRaisesRegex(ProviderParseError, "no daily closes"):
            RealAssetsProvider(client).get_series("SRUUF")

    def test_unknown_symbol_and_yahoo_errors(self) -> None:
        missing = {"chart": {"result": None, "error": {"code": "Not Found", "description": "No data found"}}}
        client = RoutedClient({url("SRUUF"): missing, url("BDRY"): http_error(429)})
        provider = RealAssetsProvider(client)
        with self.assertRaisesRegex(ProviderParseError, "no result for SRUUF"):
            provider.get_series("SRUUF")
        with self.assertRaises(HttpClientError) as caught:
            provider.get_series("BDRY")
        self.assertEqual(caught.exception.status, 429)
        with self.assertRaises(ValueError):
            provider.get_series("AAPL")
        self.assertEqual(len(client.calls), 2, "a symbol off the whitelist never reaches the network")

    def test_get_many_leaves_failures_out(self) -> None:
        client = RoutedClient({
            url("TTF=F"): chart("TTF=F", RISING), url("BDRY"): http_error(None),
            url("SRUUF"): chart("SRUUF", [17.0, 17.6]), url("%5ESKEW"): http_error(404),
        })
        provider = RealAssetsProvider(client)
        series = provider.get_many()
        self.assertEqual(list(series), ["TTF=F", "SRUUF"])
        provider.get_series("TTF=F")
        self.assertEqual(client.urls().count(url("TTF=F")), 1, "cached")

    def test_get_many_raises_when_nothing_arrives(self) -> None:
        client = RoutedClient({f"{YAHOO_CHART_URL}/*": http_error(None)})
        with self.assertRaisesRegex(ProviderError, "no real-asset series available"):
            RealAssetsProvider(client).get_many(("TTF=F", "BDRY"))
        self.assertEqual(RealAssetsProvider(client).describe().provider_id, "real_assets")


if __name__ == "__main__":
    unittest.main()

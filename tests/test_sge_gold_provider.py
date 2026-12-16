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
from digital_oracle.providers._eastmoney_quote import QUOTE_HOSTS, QUOTE_PATH, fetch_quote_fields
from digital_oracle.providers._yahoo_chart import YAHOO_CHART_URL
from digital_oracle.providers.sge_gold import (
    GRAMS_PER_TROY_OUNCE,
    MAX_LEG_GAP_SECONDS,
    SGE_AU9999_SECID,
    SgeGoldProvider,
    parse_sge_quote,
    price_at,
)

PUSH2, PUSH2DELAY = (f"{host}{QUOTE_PATH}" for host in QUOTE_HOSTS)
GOLD_URL = f"{YAHOO_CHART_URL}/GC=F"
FX_URL = f"{YAHOO_CHART_URL}/CNY=X"

# Last Au99.99 trade: 2026-12-15 15:29:58 UTC = 23:29:58 Beijing.
TRADE_EPOCH = 1797348598
SGE_DATA = {"f43": 800.0, "f44": 806.0, "f45": 795.5, "f46": 798.0, "f47": 51234.0, "f48": 4.1e10,
            "f57": "AU9999", "f58": "黄金9999", "f60": 796.0, "f86": TRADE_EPOCH, "f170": 0.5}
MINUTE = 60


def chart(bars: list[tuple[int, Any]], *, live: tuple[int, float] | None = None) -> dict[str, Any]:
    meta: dict[str, Any] = {"currency": "USD"}
    if live is not None:
        meta.update(regularMarketTime=live[0], regularMarketPrice=live[1])
    return {"chart": {"result": [{
        "meta": meta,
        "timestamp": [stamp for stamp, _ in bars],
        "indicators": {"quote": [{"close": [close for _, close in bars]}]},
    }], "error": None}}


# COMEX was 3700 at the Shanghai print and has since run to 3730: the stale-leg trap.
GOLD = chart([(TRADE_EPOCH - 20 * MINUTE, 3690.0), (TRADE_EPOCH - 5 * MINUTE, 3700.0),
              (TRADE_EPOCH + 10 * MINUTE, 3715.0)], live=(TRADE_EPOCH + 3600, 3730.0))
FX = chart([(TRADE_EPOCH - 10 * MINUTE, 6.70), (TRADE_EPOCH + 5 * MINUTE, 6.75)], live=(TRADE_EPOCH + 3600, 6.80))


def client(**overrides: Any) -> RoutedClient:
    routes: dict[str, Any] = {PUSH2: {"rc": 0, "data": SGE_DATA}, GOLD_URL: GOLD, FX_URL: FX}
    names = {"push2": PUSH2, "push2delay": PUSH2DELAY, "gold": GOLD_URL, "fx": FX_URL}
    for name, value in overrides.items():
        routes[names[name]] = value
    return RoutedClient(routes)


class FetchQuoteFieldsTests(unittest.TestCase):
    def test_params_and_first_host(self) -> None:
        http = client()
        data = fetch_quote_fields(http, "118.AU9999", ("f43", "f86"))
        self.assertEqual(data["f43"], 800.0)
        self.assertEqual(http.calls, [(PUSH2, {"secid": "118.AU9999", "fltt": 2, "invt": 2, "fields": "f43,f86"})])

    def test_falls_back_to_the_delay_host(self) -> None:
        for failure in (http_error(None), http_error(502), ["not", "an", "object"]):
            with self.subTest(failure=failure):
                http = client(push2=failure, push2delay={"data": SGE_DATA})
                self.assertEqual(fetch_quote_fields(http, "118.AU9999", ("f43",))["f43"], 800.0)
                self.assertEqual(http.urls(), [PUSH2, PUSH2DELAY])

    def test_unknown_instrument_is_an_error_not_an_empty_quote(self) -> None:
        http = client(push2={"rc": 0, "data": None}, push2delay={"rc": 0, "data": None})
        with self.assertRaisesRegex(ProviderError, r"no instrument 113\.zzz \(data is null\)"):
            fetch_quote_fields(http, "113.zzz", ("f43",))

    def test_both_hosts_down_raises_the_last_error(self) -> None:
        http = client(push2=http_error(None), push2delay=http_error(403))
        with self.assertRaises(HttpClientError) as caught:
            fetch_quote_fields(http, "118.AU9999", ("f43",))
        self.assertEqual(caught.exception.status, 403)


class ParseSgeQuoteTests(unittest.TestCase):
    def test_quote_is_dated_in_beijing(self) -> None:
        quote = parse_sge_quote(SGE_DATA)
        self.assertEqual((quote.last, quote.open, quote.high, quote.low), (800.0, 798.0, 806.0, 795.5))
        self.assertEqual((quote.prev_close, quote.change_pct, quote.volume_kg), (796.0, 0.5, 51234.0))
        self.assertEqual(quote.name, "黄金9999")
        self.assertEqual(quote.traded_at, "2026-12-15T15:29:58Z")
        self.assertEqual(quote.as_of, "2026-12-15", "23:29 Beijing is still the 15th there")
        after_midnight = parse_sge_quote({**SGE_DATA, "f86": TRADE_EPOCH + 3600})
        self.assertEqual(after_midnight.traded_at[:10], "2026-12-15")
        self.assertEqual(after_midnight.as_of, "2026-12-16", "00:29 Beijing is the 16th, though UTC says the 15th")

    def test_missing_fields(self) -> None:
        quote = parse_sge_quote({"f43": "800.5", "f86": TRADE_EPOCH, "f46": "-", "f60": "-", "f170": "-"})
        self.assertEqual(quote.last, 800.5)
        self.assertIsNone(quote.open)
        self.assertIsNone(quote.prev_close)
        self.assertIsNone(quote.change_pct)
        self.assertEqual(quote.name, "Au99.99")
        with self.assertRaisesRegex(ProviderParseError, "no last price"):
            parse_sge_quote({**SGE_DATA, "f43": "-"})
        with self.assertRaisesRegex(ProviderParseError, "no trade timestamp"):
            parse_sge_quote({**SGE_DATA, "f86": 0})


class PriceAtTests(unittest.TestCase):
    def test_last_bar_at_or_before_the_moment(self) -> None:
        self.assertEqual(price_at(GOLD, TRADE_EPOCH, symbol="GC=F"), (3700.0, 5 * MINUTE))
        self.assertEqual(price_at(GOLD, TRADE_EPOCH - 5 * MINUTE, symbol="GC=F"), (3700.0, 0))
        self.assertEqual(price_at(GOLD, TRADE_EPOCH + 12 * MINUTE, symbol="GC=F"), (3715.0, 2 * MINUTE))

    def test_live_quote_is_the_newest_observation(self) -> None:
        self.assertEqual(price_at(GOLD, TRADE_EPOCH + 2 * 3600, symbol="GC=F"), (3730.0, 3600))

    def test_moment_older_than_the_chart_uses_the_first_bar_and_says_how_far(self) -> None:
        self.assertEqual(price_at(GOLD, TRADE_EPOCH - 3600, symbol="GC=F"), (3690.0, 40 * MINUTE))

    def test_null_bars_are_skipped(self) -> None:
        payload = chart([(TRADE_EPOCH - 30 * MINUTE, 3680.0), (TRADE_EPOCH - 15 * MINUTE, None)])
        self.assertEqual(price_at(payload, TRADE_EPOCH, symbol="GC=F"), (3680.0, 30 * MINUTE))

    def test_bad_shape_raises(self) -> None:
        for payload in (None, {}, {"chart": {"result": []}}, {"chart": {"result": None}}, chart([])):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    price_at(payload, TRADE_EPOCH, symbol="GC=F")


class SgeGoldProviderTests(unittest.TestCase):
    def test_premium_uses_the_international_price_at_the_shanghai_print(self) -> None:
        http = client()
        premium = SgeGoldProvider(http).get_premium()
        self.assertEqual((premium.comex_usd_per_oz, premium.usd_cny), (3700.0, 6.70))
        shanghai_usd = 800.0 * GRAMS_PER_TROY_OUNCE / 6.70
        self.assertAlmostEqual(premium.sge_usd_per_oz, shanghai_usd)
        self.assertAlmostEqual(premium.premium_usd, shanghai_usd - 3700.0)
        self.assertAlmostEqual(premium.premium_pct, (shanghai_usd - 3700.0) / 3700.0 * 100.0)
        self.assertGreater(premium.premium_usd, 0)
        # Against the live 3730 / 6.80 the same print would read as a 70-dollar discount.
        self.assertLess(800.0 * GRAMS_PER_TROY_OUNCE / 6.80 - 3730.0, -60)
        self.assertEqual(premium.leg_gap_seconds, 10 * MINUTE)
        self.assertTrue(premium.is_time_matched)
        self.assertEqual(premium.as_of, "2026-12-15")
        self.assertEqual(premium.comex_symbol, "GC=F")
        self.assertIn((GOLD_URL, {"range": "5d", "interval": "15m"}), http.calls)
        self.assertAlmostEqual(GRAMS_PER_TROY_OUNCE, 31.1034768)

    def test_unmatched_legs_are_flagged(self) -> None:
        late = chart([(TRADE_EPOCH + 2 * 3600, 3730.0)])
        premium = SgeGoldProvider(client(gold=late)).get_premium()
        self.assertEqual(premium.leg_gap_seconds, 2 * 3600)
        self.assertGreater(premium.leg_gap_seconds, MAX_LEG_GAP_SECONDS)
        self.assertFalse(premium.is_time_matched)

    def test_quote_survives_a_dead_primary_host(self) -> None:
        http = client(push2=http_error(None), push2delay={"data": SGE_DATA})
        self.assertEqual(SgeGoldProvider(http).get_quote().last, 800.0)

    def test_failures_propagate(self) -> None:
        with self.assertRaises(HttpClientError):
            SgeGoldProvider(client(push2=http_error(None), push2delay=http_error(None))).get_quote()
        with self.assertRaises(HttpClientError) as caught:
            SgeGoldProvider(client(fx=http_error(429))).get_premium()
        self.assertEqual(caught.exception.status, 429)
        with self.assertRaises(ProviderParseError):
            SgeGoldProvider(client(gold={"chart": {"result": None, "error": {"code": "Not Found"}}})).get_premium()
        with self.assertRaisesRegex(ProviderError, "non-positive"):
            SgeGoldProvider(client(fx=chart([(TRADE_EPOCH, 0.0)]))).get_premium()
        with self.assertRaisesRegex(ProviderParseError, "no last price"):
            SgeGoldProvider(client(push2={"data": {**SGE_DATA, "f43": "-"}})).get_premium()

    def test_separate_yahoo_client_and_caching(self) -> None:
        eastmoney = RoutedClient({PUSH2: {"data": SGE_DATA}})
        yahoo = RoutedClient({GOLD_URL: GOLD, FX_URL: FX})
        provider = SgeGoldProvider(eastmoney, yahoo_client=yahoo)
        provider.get_premium()
        provider.get_premium()
        provider.get_quote()
        self.assertEqual(eastmoney.urls(), [PUSH2])
        self.assertEqual(sorted(yahoo.urls()), [FX_URL, GOLD_URL])
        self.assertEqual(eastmoney.calls[0][1]["secid"], SGE_AU9999_SECID)
        self.assertEqual(provider.describe().provider_id, "sge_gold")


if __name__ == "__main__":
    unittest.main()

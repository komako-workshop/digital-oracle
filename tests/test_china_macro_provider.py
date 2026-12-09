from __future__ import annotations

import sys
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderError, ProviderParseError
from digital_oracle.providers.china_macro import (
    CHINAMONEY_FIXING_URL,
    CHINAMONEY_GOV_YIELD_URL,
    CHINAMONEY_PAGE_SIZE,
    EASTMONEY_DATACENTER_URL,
    EASTMONEY_STOCK_CONNECT_URL,
    SINA_QUOTE_URL,
    ChinaMacroProvider,
    CnhCnySpread,
    parse_fixing,
    parse_gov_yields,
    parse_margin_balance,
    parse_sina_futures,
    parse_stock_connect,
)

YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart"
NOON_UTC = 1796817600  # 2026-12-09T12:00:00Z


def gov_yields(rows: Sequence[tuple[str, str, str]]) -> dict[str, Any]:
    """rows = (dateString, tenRate, oneRate), newest first like the live feed."""
    return {
        "head": {"rep_code": "200", "rep_message": ""},
        "data": {},
        "records": [
            {"dateString": day, "oneRate": one, "threeRate": "1.2", "fiveRate": "1.4", "tenRate": ten}
            for day, ten, one in rows
        ],
    }


GOV_YIELDS = gov_yields(
    [
        ("09 Dec 2026", "1.5454", "1.1442"),
        ("08 Dec 2026", "1.5500", "1.1500"),
        ("02 Dec 2026", "1.5800", "1.1700"),
        ("20 Nov 2026", "1.6100", "1.2000"),
        ("09 Nov 2026", "1.6454", "1.2300"),
    ]
)

FIXING = {
    "records": [
        {"date": "2026-12-09", "values": ["6.7081"]},
        {"date": "2026-12-08", "values": ["6.7100"]},
        {"date": "2026-12-02", "values": ["6.7281"]},
        {"date": "2026-11-09", "values": ["6.8081"]},
        {"date": "2026-11-08", "values": []},
        {"date": "bad", "values": ["6.9"]},
    ]
}

SINA_TEXT = (
    'var hq_str_nf_I0="铁矿石连续,230000,651.000,651.000,646.000,0.000,648.000,648.500,648.000,'
    '0.000,645.000,7,115,490353.000,74955,连,铁矿石,2026-12-09,1,,,,,,,,,648.601,0.000,0,0.000,0";\n'
    'var hq_str_nf_RB0="螺纹钢连续,230000,3120.000,3135.000,3101.000,0.000,3110.000,3111.000,3110.000,'
    '0.000,3141.000,12,30,1893522.000,812345,沪,螺纹钢,2026-12-09,1,,,,,,,,,3118.2,0.000,0,0.000,0";\n'
)

MARGIN = {
    "success": True,
    "result": {
        "pages": 1,
        "data": [
            {"DIM_DATE": "2026-12-09 00:00:00", "RZYE": None, "RZYEZB": None, "RZJME": None},
            {"DIM_DATE": "2026-12-08 00:00:00", "RZYE": 2195382103143, "RZYEZB": 2.475291, "RZJME": 7359660357},
            {"DIM_DATE": "2026-12-07 00:00:00", "RZYE": 2188022442786, "RZYEZB": 2.47, "RZJME": -1200000000},
            {"DIM_DATE": "2026-12-01 00:00:00", "RZYE": 2175382103143, "RZYEZB": 2.46, "RZJME": 1.0},
            {"DIM_DATE": "2026-11-06 00:00:00", "RZYE": 2095382103143, "RZYEZB": 2.40, "RZJME": 2.0},
        ],
    },
}

STOCK_CONNECT = {
    "rc": 0,
    "data": {
        "hk2sh": {"status": 3, "dayNetAmtIn": 0.0, "netBuyAmt": 0.0, "date2": "2026-12-09"},
        "hk2sz": {"status": 3, "dayNetAmtIn": 0.0, "netBuyAmt": 0.0, "date2": "2026-12-09"},
        "sh2hk": {"status": 3, "dayNetAmtIn": 310000.0, "netBuyAmt": 123456.78, "date2": "2026-12-09"},
        "sz2hk": {"status": 3, "dayNetAmtIn": 210000.0, "netBuyAmt": -23456.78, "date2": "2026-12-09"},
    },
}


def yahoo_chart(symbol: str, price: float | None, market_time: int | None = NOON_UTC) -> dict[str, Any]:
    meta: dict[str, Any] = {"symbol": symbol, "currency": "CNY", "gmtoffset": 0, "instrumentType": "CURRENCY"}
    if price is not None:
        meta["regularMarketPrice"] = price
        meta["regularMarketTime"] = market_time
    closes = [price] if price is not None else []
    stamps = [market_time] if price is not None else []
    return {
        "chart": {
            "result": [{"meta": meta, "timestamp": stamps, "indicators": {"quote": [{"close": closes}]}}],
            "error": None,
        }
    }


class FakeChinaClient:
    """Answers every upstream the provider talks to, routed by URL prefix."""

    def __init__(self, *, fail: Sequence[str] = (), overrides: Mapping[str, Any] | None = None) -> None:
        self.routes: dict[str, Any] = {
            CHINAMONEY_GOV_YIELD_URL: GOV_YIELDS,
            CHINAMONEY_FIXING_URL: FIXING,
            EASTMONEY_DATACENTER_URL: MARGIN,
            EASTMONEY_STOCK_CONNECT_URL: STOCK_CONNECT,
            f"{YAHOO_CHART_URL}/CNH=X": yahoo_chart("CNH=X", 6.7213, NOON_UTC),
            f"{YAHOO_CHART_URL}/CNY=X": yahoo_chart("CNY=X", 6.7093, NOON_UTC - 7200),
            SINA_QUOTE_URL: SINA_TEXT,
        }
        self.routes.update(overrides or {})
        self.fail = tuple(fail)
        self.calls: list[tuple[str, str, Mapping[str, object] | None]] = []
        self._lock = threading.Lock()

    def _answer(self, kind: str, url: str, params: Mapping[str, object] | None) -> Any:
        with self._lock:
            self.calls.append((kind, url, params))
        if any(url.startswith(prefix) for prefix in self.fail):
            raise HttpClientError(f"request failed (HTTP 403 Forbidden): {url}", status=403, url=url)
        for prefix, value in self.routes.items():
            if url.startswith(prefix):
                return value
        raise AssertionError(f"unexpected url {url}")

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        return self._answer("json", url, params)

    def get_text(self, url: str, *, params: Mapping[str, object] | None = None) -> str:
        return self._answer("text", url, params)

    def params_for(self, prefix: str) -> Mapping[str, object]:
        for _, url, params in self.calls:
            if url.startswith(prefix):
                return params or {}
        raise AssertionError(f"no call to {prefix}")

    def urls(self) -> list[str]:
        return [url for _, url, _ in self.calls]


class ParseGovYieldsTests(unittest.TestCase):
    def test_english_dates_and_latest_levels(self) -> None:
        yields = parse_gov_yields(GOV_YIELDS)
        self.assertEqual(yields.as_of, "2026-12-09")
        self.assertEqual(yields.ten_year[0].date, "2026-11-09")  # oldest first
        self.assertAlmostEqual(yields.yield_10y, 1.5454)
        self.assertAlmostEqual(yields.yield_1y, 1.1442)

    def test_slope(self) -> None:
        self.assertAlmostEqual(parse_gov_yields(GOV_YIELDS).slope_10y_1y, 0.4012)

    def test_slope_is_none_when_one_year_is_stale(self) -> None:
        payload = gov_yields([("09 Dec 2026", "1.5454", ""), ("08 Dec 2026", "1.55", "1.15")])
        yields = parse_gov_yields(payload)
        self.assertAlmostEqual(yields.yield_1y, 1.15)
        self.assertIsNone(yields.slope_10y_1y)

    def test_delta_7d_and_exact_delta_30d(self) -> None:
        yields = parse_gov_yields(GOV_YIELDS)
        self.assertAlmostEqual(yields.delta_7d, -0.0346)
        self.assertAlmostEqual(yields.delta_30d, -0.1)

    def test_delta_30d_falls_back_to_a_25_to_30_day_window(self) -> None:
        # ChinaMoney served 28 days of history: nothing on or before 9 Nov.
        payload = gov_yields(
            [("09 Dec 2026", "1.5454", "1.14"), ("01 Dec 2026", "1.58", "1.16"), ("11 Nov 2026", "1.6254", "1.2")]
        )
        self.assertAlmostEqual(parse_gov_yields(payload).delta_30d, -0.08)

    def test_delta_30d_is_none_when_the_window_is_shorter(self) -> None:
        payload = gov_yields(
            [("09 Dec 2026", "1.5454", "1.14"), ("01 Dec 2026", "1.58", "1.16"), ("20 Nov 2026", "1.61", "1.2")]
        )
        yields = parse_gov_yields(payload)
        self.assertIsNone(yields.delta_30d)
        self.assertAlmostEqual(yields.delta_7d, -0.0346)

    def test_single_row_has_no_deltas(self) -> None:
        yields = parse_gov_yields(gov_yields([("09 Dec 2026", "1.5454", "1.14")]))
        self.assertIsNone(yields.delta_7d)
        self.assertIsNone(yields.delta_30d)

    def test_bad_rows_are_skipped(self) -> None:
        payload = gov_yields([("09 Dec 2026", "1.5454", "1.14"), ("not a date", "9.9", "9.9"), ("08 Dec 2026", "---", "1.15")])
        payload["records"].append("garbage")
        yields = parse_gov_yields(payload)
        self.assertEqual([row.date for row in yields.ten_year], ["2026-12-09"])
        self.assertEqual(len(yields.one_year), 2)

    def test_malformed_payloads(self) -> None:
        for payload in ([], {"records": None}, {"records": []}, gov_yields([("09 Dec 2026", "", "1.1")])):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_gov_yields(payload)


class FixingAndSpreadTests(unittest.TestCase):
    def test_parse_fixing(self) -> None:
        fixing = parse_fixing(FIXING)
        self.assertEqual(fixing.as_of, "2026-12-09")
        self.assertAlmostEqual(fixing.usd_cny, 6.7081)
        self.assertEqual(len(fixing.observations), 4)
        self.assertAlmostEqual(fixing.delta_7d, -0.02)
        self.assertAlmostEqual(fixing.delta_30d, -0.1)

    def test_parse_fixing_malformed(self) -> None:
        for payload in (None, {"records": "x"}, {"records": [{"date": "2026-12-09", "values": ["n/a"]}]}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_fixing(payload)

    def test_offshore_weaker_is_a_positive_spread(self) -> None:
        spread = CnhCnySpread(as_of=None, usd_cnh=6.7213, usd_cny=6.7093)
        self.assertAlmostEqual(spread.spread, 0.012)
        self.assertAlmostEqual(spread.spread_pips, 120.0)

    def test_offshore_stronger_is_a_negative_spread(self) -> None:
        spread = CnhCnySpread(as_of=None, usd_cnh=6.7000, usd_cny=6.7055)
        self.assertAlmostEqual(spread.spread, -0.0055)
        self.assertAlmostEqual(spread.spread_pips, -55.0)

    def test_get_cnh_spread_uses_yahoo_and_the_older_timestamp(self) -> None:
        client = FakeChinaClient()
        spread = ChinaMacroProvider(client).get_cnh_spread()
        self.assertAlmostEqual(spread.usd_cnh, 6.7213)
        self.assertAlmostEqual(spread.usd_cny, 6.7093)
        self.assertEqual(spread.as_of, "2026-12-09T10:00:00Z")
        self.assertEqual(spread.source, "yahoo")
        self.assertEqual(client.urls(), [f"{YAHOO_CHART_URL}/CNH=X", f"{YAHOO_CHART_URL}/CNY=X"])
        self.assertEqual(client.calls[0][2], {"range": "5d", "interval": "1d"})

    def test_get_cnh_spread_without_a_price_raises(self) -> None:
        client = FakeChinaClient(overrides={f"{YAHOO_CHART_URL}/CNY=X": yahoo_chart("CNY=X", None)})
        with self.assertRaises(ProviderParseError):
            ChinaMacroProvider(client).get_cnh_spread()


class ParseSinaFuturesTests(unittest.TestCase):
    def test_real_line_format(self) -> None:
        iron, rebar = parse_sina_futures(SINA_TEXT)
        self.assertEqual(iron.code, "I0")
        self.assertEqual(iron.name, "Iron Ore (DCE)")
        self.assertEqual(iron.unit, "CNY/t")
        self.assertAlmostEqual(iron.last, 648.0)
        self.assertAlmostEqual(iron.open, 651.0)
        self.assertAlmostEqual(iron.high, 651.0)
        self.assertAlmostEqual(iron.low, 646.0)
        self.assertAlmostEqual(iron.prev_settle, 645.0)
        self.assertAlmostEqual(iron.open_interest, 490353.0)
        self.assertAlmostEqual(iron.volume, 74955.0)
        self.assertEqual(rebar.code, "RB0")
        self.assertEqual(rebar.name, "Rebar (SHFE)")

    def test_time_and_date_formatting(self) -> None:
        iron = parse_sina_futures(SINA_TEXT)[0]
        self.assertEqual(iron.time, "23:00:00")
        self.assertEqual(iron.date, "2026-12-09")

    def test_change_is_measured_against_previous_settle(self) -> None:
        iron, rebar = parse_sina_futures(SINA_TEXT)
        self.assertAlmostEqual(iron.change_pct, (648.0 / 645.0 - 1) * 100)
        self.assertAlmostEqual(rebar.change_pct, (3110.0 / 3141.0 - 1) * 100)
        self.assertLess(rebar.change_pct, 0)

    def test_unknown_code_keeps_the_decoded_chinese_name(self) -> None:
        text = (
            'var hq_str_nf_FG0="玻璃连续,150000,1011.000,1020.000,1005.000,0.000,1012.000,1013.000,1012.000,'
            '0.000,0.000,3,4,900000.000,500000,郑,玻璃,2026-12-09,1";'
        )
        quote = parse_sina_futures(text)[0]
        self.assertEqual(quote.code, "FG0")
        self.assertEqual(quote.name, "玻璃连续")
        self.assertEqual(quote.unit, "")
        self.assertIsNone(quote.change_pct)  # no previous settle

    def test_empty_quote_string_is_skipped(self) -> None:
        text = 'var hq_str_nf_ZZ0="";\n' + SINA_TEXT
        self.assertEqual([q.code for q in parse_sina_futures(text)], ["I0", "RB0"])

    def test_untraded_contract_and_bad_stamps(self) -> None:
        text = (
            'var hq_str_nf_I0="铁矿石连续,2300,0,0,0,0,0,0,0.000,0,645.000,0,0,1.000,0,连,铁矿石,--,1";\n'
            'var hq_str_nf_RB0="螺纹钢连续,2300,1,1,1,0,1,1,3110.000,0,3141.000,0,0,1.000,0,沪,螺纹钢,--,1";'
        )
        quotes = parse_sina_futures(text)
        self.assertEqual([q.code for q in quotes], ["RB0"])  # last == 0 is not a quote
        self.assertIsNone(quotes[0].time)
        self.assertIsNone(quotes[0].date)

    def test_non_text_and_unrelated_text(self) -> None:
        with self.assertRaises(ProviderParseError):
            parse_sina_futures(None)  # type: ignore[arg-type]
        self.assertEqual(parse_sina_futures("<html>Forbidden</html>"), [])


class MarginAndConnectTests(unittest.TestCase):
    def test_margin_balance_skips_null_rows(self) -> None:
        margin = parse_margin_balance(MARGIN)
        self.assertEqual(margin.as_of, "2026-12-08")
        self.assertEqual(len(margin.observations), 4)
        self.assertAlmostEqual(margin.balance_cny, 2195382103143.0)

    def test_margin_share_of_float_and_net_buy_come_from_the_latest_row(self) -> None:
        margin = parse_margin_balance(MARGIN)
        self.assertAlmostEqual(margin.share_of_float_pct, 2.475291)
        self.assertAlmostEqual(margin.net_buy_cny, 7359660357.0)

    def test_margin_deltas(self) -> None:
        margin = parse_margin_balance(MARGIN)
        self.assertAlmostEqual(margin.delta_7d, 20e9)
        self.assertAlmostEqual(margin.delta_30d, 100e9)

    def test_margin_malformed(self) -> None:
        only_null = {"result": {"data": [{"DIM_DATE": "2026-12-09 00:00:00", "RZYE": None}]}}
        for payload in ([], {"result": None}, {"result": {"data": {}}}, only_null):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_margin_balance(payload)

    def test_northbound_all_zero_is_undisclosed(self) -> None:
        self.assertIsNone(parse_stock_connect(STOCK_CONNECT).northbound_net_cny)

    def test_southbound_is_converted_from_wan_to_cny(self) -> None:
        flow = parse_stock_connect(STOCK_CONNECT)
        self.assertAlmostEqual(flow.southbound_net_cny, 100000.0 * 10_000, places=2)

    def test_northbound_reported_when_disclosed(self) -> None:
        payload = {"data": {"hk2sh": {"netBuyAmt": -5000.0}, "hk2sz": {"netBuyAmt": 2000.0}}}
        flow = parse_stock_connect(payload)
        self.assertAlmostEqual(flow.northbound_net_cny, -30_000_000.0)
        self.assertIsNone(flow.southbound_net_cny)  # legs missing entirely

    def test_stock_connect_malformed(self) -> None:
        for payload in (None, {"data": None}, {"rc": 102}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_stock_connect(payload)


class ChinaMacroProviderTests(unittest.TestCase):
    def test_bond_yield_request_params(self) -> None:
        client = FakeChinaClient()
        yields = ChinaMacroProvider(client).get_bond_yields()
        self.assertAlmostEqual(yields.yield_10y, 1.5454)
        params = client.params_for(CHINAMONEY_GOV_YIELD_URL)
        self.assertEqual(params["lang"], "EN")
        self.assertEqual(params["pageNum"], 1)
        self.assertEqual(params["pageSize"], CHINAMONEY_PAGE_SIZE)
        start = date.fromisoformat(str(params["startDate"]))
        end = date.fromisoformat(str(params["endDate"]))
        self.assertEqual(end - start, timedelta(days=60))

    def test_chinamoney_page_size_stays_under_the_firewall_limit(self) -> None:
        # ChinaMoney answers HTTP 403 to pageSize >= 100, whatever range is asked.
        self.assertEqual(CHINAMONEY_PAGE_SIZE, 50)
        client = FakeChinaClient()
        provider = ChinaMacroProvider(client)
        provider.get_bond_yields(days=5000)
        provider.get_cny_fixing(days=5000)
        for prefix in (CHINAMONEY_GOV_YIELD_URL, CHINAMONEY_FIXING_URL):
            params = client.params_for(prefix)
            self.assertLess(int(params["pageSize"]), 100)
            span = date.fromisoformat(str(params["endDate"])) - date.fromisoformat(str(params["startDate"]))
            self.assertEqual(span, timedelta(days=70))

    def test_fixing_request_params(self) -> None:
        client = FakeChinaClient()
        fixing = ChinaMacroProvider(client).get_cny_fixing()
        self.assertAlmostEqual(fixing.usd_cny, 6.7081)
        params = client.params_for(CHINAMONEY_FIXING_URL)
        self.assertEqual(params["currency"], "USD/CNY")
        self.assertEqual(params["pageSize"], CHINAMONEY_PAGE_SIZE)

    def test_chinamoney_responses_are_cached(self) -> None:
        client = FakeChinaClient()
        provider = ChinaMacroProvider(client)
        provider.get_bond_yields()
        provider.get_bond_yields()
        provider.get_cny_fixing()
        provider.get_cny_fixing()
        self.assertEqual(len(client.calls), 2)

    def test_futures_url_and_code_normalisation(self) -> None:
        client = FakeChinaClient()
        quotes = ChinaMacroProvider(client).get_futures(["i0", " rb0 "])
        self.assertEqual([q.code for q in quotes], ["I0", "RB0"])
        self.assertEqual(client.calls, [("text", SINA_QUOTE_URL + "nf_I0,nf_RB0", None)])

    def test_futures_invalid_codes(self) -> None:
        provider = ChinaMacroProvider(FakeChinaClient())
        for codes in ((), ["  "], ["I0;rm"], ["I0", "RB-0"], ["../x"]):
            with self.subTest(codes=codes):
                with self.assertRaises(ValueError):
                    provider.get_futures(codes)

    def test_futures_without_quotes_raise_provider_error(self) -> None:
        client = FakeChinaClient(overrides={SINA_QUOTE_URL: 'var hq_str_nf_ZZ0="";'})
        with self.assertRaises(ProviderError):
            ChinaMacroProvider(client).get_futures(["ZZ0"])

    def test_margin_request_params(self) -> None:
        client = FakeChinaClient()
        provider = ChinaMacroProvider(client)
        self.assertEqual(provider.get_margin_balance().as_of, "2026-12-08")
        params = client.params_for(EASTMONEY_DATACENTER_URL)
        self.assertEqual(params["reportName"], "RPTA_RZRQ_LSHJ")
        self.assertEqual(params["sortColumns"], "DIM_DATE")
        self.assertEqual(params["sortTypes"], -1)
        self.assertEqual(params["pageSize"], 45)

    def test_margin_page_size_is_clamped(self) -> None:
        for days, expected in ((1, 10), (9999, 250)):
            with self.subTest(days=days):
                client = FakeChinaClient()
                ChinaMacroProvider(client).get_margin_balance(days=days)
                self.assertEqual(client.params_for(EASTMONEY_DATACENTER_URL)["pageSize"], expected)

    def test_stock_connect_request(self) -> None:
        client = FakeChinaClient()
        flow = ChinaMacroProvider(client).get_stock_connect()
        self.assertIsNone(flow.northbound_net_cny)
        self.assertGreater(flow.southbound_net_cny, 0)
        self.assertEqual(client.urls(), [EASTMONEY_STOCK_CONNECT_URL])

    def test_injected_client_is_reused_for_sina_and_yahoo(self) -> None:
        client = FakeChinaClient()
        provider = ChinaMacroProvider(client)
        self.assertIs(provider.sina_client, client)
        self.assertIs(provider.yahoo_client, client)
        provider.get_futures()
        provider.get_cnh_spread()
        self.assertEqual(len(client.calls), 3)

    def test_dedicated_sina_and_yahoo_clients_win(self) -> None:
        main, sina, yahoo = FakeChinaClient(), FakeChinaClient(), FakeChinaClient()
        provider = ChinaMacroProvider(main, sina_client=sina, yahoo_client=yahoo)
        provider.get_futures()
        provider.get_cnh_spread()
        self.assertEqual(main.calls, [])
        self.assertEqual(len(sina.calls), 1)
        self.assertEqual(len(yahoo.calls), 2)

    def test_snapshot_all_sections(self) -> None:
        snapshot = ChinaMacroProvider(FakeChinaClient()).get_snapshot()
        self.assertEqual(snapshot.errors, {})
        self.assertAlmostEqual(snapshot.bond_yields.yield_10y, 1.5454)
        self.assertAlmostEqual(snapshot.fixing.usd_cny, 6.7081)
        self.assertAlmostEqual(snapshot.cnh_spread.spread_pips, 120.0)
        self.assertEqual(snapshot.margin.as_of, "2026-12-08")
        self.assertIsNone(snapshot.stock_connect.northbound_net_cny)
        self.assertEqual(snapshot.future("i0").name, "Iron Ore (DCE)")
        self.assertEqual(snapshot.future(" RB0 ").code, "RB0")
        self.assertIsNone(snapshot.future("CU0"))

    def test_snapshot_collects_errors_per_section(self) -> None:
        client = FakeChinaClient(fail=(CHINAMONEY_GOV_YIELD_URL, SINA_QUOTE_URL, f"{YAHOO_CHART_URL}/CNY=X"))
        snapshot = ChinaMacroProvider(client).get_snapshot()
        self.assertEqual(set(snapshot.errors), {"bond_yields", "futures", "cnh_spread"})
        self.assertTrue(snapshot.errors["bond_yields"].startswith("HttpClientError: "))
        self.assertIn("403", snapshot.errors["bond_yields"])
        self.assertIsNone(snapshot.bond_yields)
        self.assertIsNone(snapshot.cnh_spread)
        self.assertEqual(snapshot.futures, ())
        self.assertIsNone(snapshot.future("I0"))
        # The sections that answered are intact.
        self.assertAlmostEqual(snapshot.fixing.usd_cny, 6.7081)
        self.assertEqual(snapshot.margin.as_of, "2026-12-08")
        self.assertIsNotNone(snapshot.stock_connect)

    def test_snapshot_reports_parse_failures_too(self) -> None:
        client = FakeChinaClient(overrides={EASTMONEY_DATACENTER_URL: {"success": False, "result": None}})
        snapshot = ChinaMacroProvider(client).get_snapshot()
        self.assertEqual(set(snapshot.errors), {"margin"})
        self.assertTrue(snapshot.errors["margin"].startswith("ProviderParseError: "))

    def test_snapshot_never_raises_when_everything_is_down(self) -> None:
        client = FakeChinaClient(fail=("https://",))
        snapshot = ChinaMacroProvider(client).get_snapshot()
        self.assertEqual(
            set(snapshot.errors),
            {"bond_yields", "fixing", "cnh_spread", "futures", "margin", "stock_connect"},
        )
        self.assertIsNone(snapshot.fixing)
        self.assertEqual(snapshot.futures, ())


if __name__ == "__main__":
    unittest.main()

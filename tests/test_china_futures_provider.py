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
from digital_oracle.providers._eastmoney_quote import QUOTE_HOSTS, QUOTE_PATH
from digital_oracle.providers.china_futures import (
    BLANK_QUOTE_NOTE,
    CHINA_MAIN_CONTRACTS,
    DEFAULT_CONTRACTS,
    FUTSSE_QUOTE_URL,
    ChinaFuturesProvider,
    parse_main_contract_quote,
    resolve_contract,
)

PUSH2, PUSH2DELAY = (f"{host}{QUOTE_PATH}" for host in QUOTE_HOSTS)
FUTSSE = FUTSSE_QUOTE_URL.format(key="*").partition("*")[0] + "*"

#: ``futsseapi`` for 114.im, trimmed. Live on 2026-12-17 the push API gave the
#: same instant as f43=627.0 f47=276852 f60=624.0 f86=1797489365 f130=627.5
#: f132=609082 f133=603982.
FUTSSE_IRON_ORE = {"qt": {
    "p": 627.0, "h": 630.5, "l": 620.0, "o": 622.5, "vol": 276852, "cje": 17309077248, "name": "铁矿石主连",
    "qrspj": 624.0, "utime": 1797489365, "zjsj": 627.5, "ccl": 603982, "zccl": 609082, "rz": -5100, "zdf": -0.08,
}}

# 2026-12-15 06:59:57 UTC = 14:59:57 Beijing, the day-session close.
TRADE_EPOCH = 1797317997


def row(last: Any = 3672.5, *, volume: Any = 41250, settle: Any = 3601.6, stamp: Any = TRADE_EPOCH,
        name: str = "欧线集运主连", **extra: Any) -> dict[str, Any]:
    return {"f43": last, "f44": 3699.0, "f45": 3590.0, "f46": 3600.0, "f47": volume, "f48": 1.5e9,
            "f57": "ecm", "f58": name, "f60": 3610.0, "f86": stamp, "f130": settle, "f131": 3650.0,
            "f132": 52000, "f133": 50000, "f170": 1.97, **extra}


#: The row Eastmoney serves for EC / LC / LH between 08:30 Beijing and the open.
BLANK = {key: "-" for key in ("f43", "f44", "f45", "f46", "f47", "f48", "f60", "f130", "f132", "f133", "f170")}
BLANK.update(f57="ecm", f58="欧线集运主连", f86=0)


def by_secid(table: dict[str, Any]) -> Any:
    """Route by ``secid``: a quote row, an exception, or (unlisted) ``data: null``."""

    def route(params: dict[str, object]) -> Any:
        value = table.get(str(params["secid"]))
        return value if isinstance(value, BaseException) else {"rc": 0, "data": value}

    return route


class WhitelistTests(unittest.TestCase):
    def test_every_entry_is_a_main_continuous_alias_never_a_dated_contract(self) -> None:
        for code, contract in CHINA_MAIN_CONTRACTS.items():
            with self.subTest(code=code):
                market, _, symbol = contract.secid.partition(".")
                self.assertTrue(market.isdigit())
                self.assertEqual(symbol, f"{code.lower()}m", "a dated code (rb2705) would expire")
                self.assertFalse(any(ch.isdigit() for ch in symbol))
                self.assertEqual(contract.code, code)
                self.assertTrue(contract.unit and contract.prices and contract.exchange)

    def test_task_contracts_are_the_default(self) -> None:
        self.assertEqual(DEFAULT_CONTRACTS, ("EC", "LC", "LH", "RB"))
        self.assertEqual(resolve_contract(" ec ").secid, "142.ecm")
        self.assertEqual(resolve_contract("lc").secid, "225.lcm")
        self.assertEqual(resolve_contract("LH").secid, "114.lhm")
        self.assertEqual(resolve_contract("rb").secid, "113.rbm")
        with self.assertRaisesRegex(ValueError, "unknown China futures product 'ZZ'"):
            resolve_contract("ZZ")


class ParseMainContractQuoteTests(unittest.TestCase):
    EC = CHINA_MAIN_CONTRACTS["EC"]

    def test_quote(self) -> None:
        quote = parse_main_contract_quote(row(), self.EC)
        self.assertEqual((quote.code, quote.secid, quote.exchange, quote.unit), ("EC", "142.ecm", "INE", "pts"))
        self.assertEqual((quote.last, quote.volume, quote.prev_settle, quote.prev_close), (3672.5, 41250, 3601.6, 3610.0))
        self.assertEqual(quote.local_name, "欧线集运主连")
        self.assertAlmostEqual(quote.change_pct, (3672.5 / 3601.6 - 1) * 100.0)
        self.assertAlmostEqual(quote.change_pct, 1.97, places=2)
        self.assertEqual(quote.open_interest_change, 2000)
        self.assertEqual(quote.as_of, "2026-12-15")
        self.assertEqual(quote.traded_at, "2026-12-15T06:59:57Z")

    def test_night_session_is_dated_in_beijing(self) -> None:
        # 2026-12-15 17:30 UTC is 01:30 on the 16th in Shanghai.
        quote = parse_main_contract_quote(row(stamp=TRADE_EPOCH + 37_803), CHINA_MAIN_CONTRACTS["RB"])
        self.assertEqual(quote.traded_at[:10], "2026-12-15")
        self.assertEqual(quote.as_of, "2026-12-16")

    def test_missing_optional_fields(self) -> None:
        quote = parse_main_contract_quote(row(settle="-", f132="-", f48="-"), self.EC)
        self.assertIsNone(quote.prev_settle)
        self.assertIsNone(quote.change_pct, "no settlement, no change: never measured against something else")
        self.assertIsNone(quote.open_interest_change)
        self.assertIsNone(quote.turnover_cny)

    def test_pre_open_blank_row_is_named_for_what_it_is(self) -> None:
        with self.assertRaises(ProviderError) as caught:
            parse_main_contract_quote(BLANK, self.EC)
        self.assertNotIsInstance(caught.exception, ProviderParseError, "a blank window is not schema drift")
        self.assertIn("EC (142.ecm) is blank right now", str(caught.exception))
        self.assertIn(BLANK_QUOTE_NOTE, str(caught.exception))

    def test_dead_or_untraded_codes_are_rejected(self) -> None:
        cases = [
            (row(last="-"), "has no last price"),
            (row(last=0), "has no last price"),
            (row(volume="-"), "shows no volume"),
            (row(volume=0), "shows no volume"),
            (row(stamp=0), "has no trade timestamp"),
        ]
        for data, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ProviderParseError, message):
                    parse_main_contract_quote(data, self.EC)


class ChinaFuturesProviderTests(unittest.TestCase):
    def test_get_quote_reads_the_main_continuous_alias(self) -> None:
        client = RoutedClient({PUSH2: by_secid({"142.ecm": row()})})
        quote = ChinaFuturesProvider(client).get_quote("ec")
        self.assertEqual(quote.last, 3672.5)
        self.assertEqual(client.calls[0][1]["secid"], "142.ecm")
        self.assertEqual(client.calls[0][1]["fltt"], 2)
        with self.assertRaises(ValueError):
            ChinaFuturesProvider(client).get_quote("rb2705")

    def test_board_keeps_only_products_with_a_real_traded_price(self) -> None:
        table = {
            "142.ecm": BLANK,                                    # pre-open blank
            "225.lcm": row(85160, name="碳酸锂主连"),
            "114.lhm": row(8920, volume=0, name="生猪主连"),       # listed but not trading
            "113.rbm": row(2961, name="螺纹钢主连"),
        }
        client = RoutedClient({PUSH2: by_secid(table)})
        board = ChinaFuturesProvider(client).get_quotes()
        self.assertEqual([quote.code for quote in board.quotes], ["LC", "RB"])
        self.assertEqual(board.quote("rb").last, 2961)
        self.assertIsNone(board.quote("EC"))
        self.assertEqual(sorted(board.errors), ["EC", "LH"])
        self.assertIn("blank right now", board.errors["EC"])
        self.assertIn("shows no volume", board.errors["LH"])

    def test_delisted_alias_and_transport_failures_land_in_errors(self) -> None:
        table = {"113.rbm": row(2961), "113.cum": http_error(None)}  # 142.scm → data: null
        client = RoutedClient({PUSH2: by_secid(table), PUSH2DELAY: by_secid({})})
        board = ChinaFuturesProvider(client).get_quotes(("RB", "CU", "SC", "rb"))
        self.assertEqual([quote.code for quote in board.quotes], ["RB"])
        self.assertIn("no instrument 142.scm", board.errors["SC"])
        self.assertIn("no instrument 113.cum", board.errors["CU"], "the delay host answered: no such instrument")

    def test_delay_host_carries_the_board_when_push2_is_dead(self) -> None:
        client = RoutedClient({PUSH2: http_error(None), PUSH2DELAY: by_secid({"113.rbm": row(2961), "114.lhm": row(8920)})})
        board = ChinaFuturesProvider(client).get_quotes(("RB", "LH"))
        self.assertEqual([quote.code for quote in board.quotes], ["RB", "LH"])
        self.assertEqual(board.errors, {})

    def test_futures_quote_service_answers_when_both_push_hosts_are_down(self) -> None:
        client = RoutedClient({PUSH2: http_error(None), PUSH2DELAY: http_error(502), FUTSSE: FUTSSE_IRON_ORE})
        quote = ChinaFuturesProvider(client).get_quote("I")
        self.assertEqual(client.urls()[-1], FUTSSE_QUOTE_URL.format(key="114_im"))
        self.assertEqual((quote.last, quote.prev_settle, quote.prev_close), (627.0, 627.5, 624.0))
        self.assertEqual((quote.open, quote.high, quote.low), (622.5, 630.5, 620.0))
        self.assertEqual((quote.volume, quote.turnover_cny), (276852, 17309077248))
        # The same two numbers the push API serves as f132 / f133.
        self.assertEqual((quote.open_interest, quote.prev_open_interest), (609082, 603982))
        self.assertEqual((quote.local_name, quote.as_of), ("铁矿石主连", "2026-12-17"))
        self.assertAlmostEqual(quote.change_pct, -0.08, places=2)

    def test_futures_quote_service_is_not_asked_when_a_push_host_answered(self) -> None:
        client = RoutedClient({PUSH2: http_error(None), PUSH2DELAY: by_secid({"113.rbm": row(2961)})})
        self.assertEqual(ChinaFuturesProvider(client).get_quote("RB").last, 2961)
        with self.assertRaisesRegex(ProviderError, "no instrument 142.scm"):
            ChinaFuturesProvider(client).get_quote("SC")  # answered: no such instrument
        self.assertFalse([url for url in client.urls() if "futsseapi" in url])

    def test_push_error_is_raised_when_the_futures_quote_service_fails_too(self) -> None:
        for fallback in (http_error(None), {"qt": None}, []):
            client = RoutedClient({PUSH2: http_error(None), PUSH2DELAY: http_error(502), FUTSSE: fallback})
            with self.subTest(fallback=fallback), self.assertRaises(HttpClientError) as caught:
                ChinaFuturesProvider(client).get_quote("RB")
            self.assertEqual(caught.exception.status, 502)

    def test_nothing_quotable_raises(self) -> None:
        client = RoutedClient({PUSH2: http_error(None), PUSH2DELAY: http_error(None), FUTSSE: http_error(None)})
        with self.assertRaisesRegex(ProviderError, "no China futures quote available"):
            ChinaFuturesProvider(client).get_quotes()
        with self.assertRaises(HttpClientError):
            ChinaFuturesProvider(client).get_quote("RB")
        with self.assertRaises(ValueError):
            ChinaFuturesProvider(client).get_quotes(("RB", "ZZ"))

    def test_quotes_are_cached_briefly(self) -> None:
        client = RoutedClient({PUSH2: by_secid({"113.rbm": row(2961)})})
        provider = ChinaFuturesProvider(client)
        provider.get_quote("RB")
        provider.get_quotes(("RB",))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(provider.describe().provider_id, "china_futures")


if __name__ == "__main__":
    unittest.main()

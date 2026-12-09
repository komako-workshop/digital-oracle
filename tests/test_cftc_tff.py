from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.cache import TTLCache
from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderParseError
from digital_oracle.providers.cftc import (
    CFTC_TFF_URL,
    TFF_MARKETS,
    CftcCotProvider,
    CftcFinancialPositioning,
    CftcFinancialReport,
    resolve_tff_market,
)


def tff_record(
    report_date: str,
    *,
    open_interest: int = 2_150_000,
    dealer: tuple[int, int] = (160_000, 1_010_000),
    asset_mgr: tuple[int, int] = (1_230_000, 190_000),
    lev_money: tuple[int, int] = (150_000, 520_000),
    other: tuple[int, int] = (95_000, 60_000),
    changes: tuple[int, int, int, int] | None = (12_000, -3_000, -8_000, 14_000),
    name: str = "E-MINI S&P 500",
    exchange: str = "E-MINI S&P 500 - CHICAGO MERCANTILE EXCHANGE",
    code: str = "13874A",
) -> dict[str, Any]:
    """One Socrata row of the TFF futures-only dataset (every value a string)."""
    record: dict[str, Any] = {
        "market_and_exchange_names": exchange,
        "contract_market_name": name,
        "cftc_contract_market_code": code,
        "report_date_as_yyyy_mm_dd": f"{report_date}T00:00:00.000",
        "open_interest_all": str(open_interest),
        "dealer_positions_long_all": str(dealer[0]),
        "dealer_positions_short_all": str(dealer[1]),
        "asset_mgr_positions_long": str(asset_mgr[0]),
        "asset_mgr_positions_short": str(asset_mgr[1]),
        "lev_money_positions_long": str(lev_money[0]),
        "lev_money_positions_short": str(lev_money[1]),
        "other_rept_positions_long": str(other[0]),
        "other_rept_positions_short": str(other[1]),
    }
    if changes is not None:
        record.update(
            change_in_asset_mgr_long=str(changes[0]),
            change_in_asset_mgr_short=str(changes[1]),
            change_in_lev_money_long=str(changes[2]),
            change_in_lev_money_short=str(changes[3]),
        )
    return record


#: Four weekly ES reports, newest first, as the API orders them.
ES_RECORDS = [
    tff_record("2026-12-01"),
    tff_record("2026-11-24", asset_mgr=(1_218_000, 193_000), lev_money=(158_000, 506_000),
               changes=(4_000, 1_000, 2_000, -6_000)),
    tff_record("2026-11-17", asset_mgr=(1_214_000, 192_000), lev_money=(156_000, 512_000),
               changes=(-1_000, 500, 3_000, 9_000)),
    tff_record("2026-11-10", asset_mgr=(1_215_000, 191_500), lev_money=(153_000, 503_000),
               changes=(0, 0, 0, 0)),
]


class FakeJsonClient:
    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, params))
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class ResolveTffMarketTests(unittest.TestCase):
    def test_shorthand(self) -> None:
        self.assertEqual(resolve_tff_market("ES"), ("ES", "13874A", "E-mini S&P 500"))
        self.assertEqual(resolve_tff_market(" zn "), ("ZN", "043602", "10Y Treasury Note"))
        self.assertEqual(resolve_tff_market("6j")[:2], ("6J", "097741"))

    def test_every_listed_market_resolves_to_itself(self) -> None:
        for shorthand, (code, name) in TFF_MARKETS.items():
            with self.subTest(market=shorthand):
                self.assertEqual(resolve_tff_market(shorthand), (shorthand, code, name))
                self.assertEqual(resolve_tff_market(code), (shorthand, code, name))

    def test_aliases(self) -> None:
        cases = {
            "S&P 500": "ES", "spx": "ES", "Nasdaq": "NQ", "NDX": "NQ", "10Y": "ZN", "2y": "ZT",
            "DXY": "DX", "dollar": "DX", "yen": "6J", "JPY": "6J", "EUR": "6E", "vix": "VX",
            "bitcoin": "BTC",
        }
        for alias, expected in cases.items():
            with self.subTest(alias=alias):
                self.assertEqual(resolve_tff_market(alias)[0], expected)

    def test_listed_code_maps_back_to_its_shorthand(self) -> None:
        self.assertEqual(resolve_tff_market("13874a"), ("ES", "13874A", "E-mini S&P 500"))
        self.assertEqual(resolve_tff_market("1170E1")[0], "VX")

    def test_unlisted_code_passes_through(self) -> None:
        self.assertEqual(resolve_tff_market("239742"), ("239742", "239742", "239742"))
        self.assertEqual(resolve_tff_market("13874+"), ("13874+", "13874+", "13874+"))

    def test_unknown_names_and_unsafe_input_are_rejected(self) -> None:
        for bad in ("", "   ", "GOLD", "ES; DROP", "13874A' OR '1'='1", "043602 "[:-1] + "'"):
            with self.subTest(market=bad):
                with self.assertRaises(ValueError):
                    resolve_tff_market(bad)


class FinancialReportModelTests(unittest.TestCase):
    def report(self, **overrides: Any) -> CftcFinancialReport:
        fields: dict[str, Any] = dict(
            market="ES", contract_name="E-MINI S&P 500", market_name="", report_date="2026-12-01",
            open_interest=2_150_000, dealer_long=160_000, dealer_short=1_010_000,
            asset_mgr_long=1_230_000, asset_mgr_short=190_000,
            lev_money_long=150_000, lev_money_short=520_000, other_long=95_000, other_short=60_000,
        )
        fields.update(overrides)
        return CftcFinancialReport(**fields)

    def test_net_positions(self) -> None:
        report = self.report()
        self.assertEqual(report.asset_mgr_net, 1_040_000)
        self.assertEqual(report.lev_money_net, -370_000)
        self.assertEqual(report.dealer_net, -850_000)
        self.assertIsNone(report.asset_mgr_net_change)
        self.assertIsNone(report.lev_money_net_change)

    def test_change_falls_back_to_report_difference_without_published_change(self) -> None:
        positioning = CftcFinancialPositioning(
            market="ES",
            contract_name="E-MINI S&P 500",
            reports=(
                self.report(),
                self.report(report_date="2026-11-24", asset_mgr_long=1_200_000, lev_money_short=500_000),
            ),
        )
        self.assertEqual(positioning.asset_mgr_net_change(), 30_000)
        self.assertEqual(positioning.lev_money_net_change(), -20_000)
        self.assertIsNone(positioning.asset_mgr_net_change(weeks=2))

    def test_published_change_wins_for_one_week_only(self) -> None:
        positioning = CftcFinancialPositioning(
            market="ES",
            contract_name="E-MINI S&P 500",
            reports=(
                self.report(asset_mgr_net_change=15_000, lev_money_net_change=-22_000),
                self.report(report_date="2026-11-24", asset_mgr_long=1_200_000),
                self.report(report_date="2026-11-17", asset_mgr_long=1_100_000),
            ),
        )
        self.assertEqual(positioning.asset_mgr_net_change(), 15_000)
        self.assertEqual(positioning.lev_money_net_change(1), -22_000)
        self.assertEqual(positioning.asset_mgr_net_change(weeks=2), 130_000)
        self.assertEqual(positioning.lev_money_net_change(weeks=2), 0)

    def test_single_report_has_no_derived_change(self) -> None:
        positioning = CftcFinancialPositioning(market="ES", contract_name="", reports=(self.report(),))
        self.assertIsNone(positioning.asset_mgr_net_change())
        self.assertIsNone(positioning.lev_money_net_change(weeks=4))


class GetFinancialPositioningTests(unittest.TestCase):
    def test_parses_latest_report(self) -> None:
        client = FakeJsonClient(ES_RECORDS)
        positioning = CftcCotProvider(http_client=client).get_financial_positioning("ES")

        self.assertEqual(positioning.market, "ES")
        self.assertEqual(positioning.contract_name, "E-MINI S&P 500")
        self.assertEqual(positioning.report_date, "2026-12-01")
        self.assertEqual(positioning.asset_mgr_net, 1_040_000)
        self.assertEqual(positioning.lev_money_net, -370_000)
        latest = positioning.latest
        self.assertEqual(latest.market, "ES")
        self.assertEqual(latest.market_name, "E-MINI S&P 500 - CHICAGO MERCANTILE EXCHANGE")
        self.assertEqual(latest.open_interest, 2_150_000)
        self.assertEqual((latest.dealer_long, latest.dealer_short), (160_000, 1_010_000))
        self.assertEqual((latest.other_long, latest.other_short), (95_000, 60_000))
        self.assertEqual(latest.dealer_net, -850_000)

    def test_published_weekly_changes(self) -> None:
        positioning = CftcCotProvider(http_client=FakeJsonClient(ES_RECORDS)).get_financial_positioning()

        # long change minus short change: 12,000 - (-3,000) and -8,000 - 14,000
        self.assertEqual(positioning.latest.asset_mgr_net_change, 15_000)
        self.assertEqual(positioning.latest.lev_money_net_change, -22_000)
        self.assertEqual(positioning.asset_mgr_net_change(), 15_000)
        self.assertEqual(positioning.lev_money_net_change(), -22_000)

    def test_multi_week_changes_come_from_the_history(self) -> None:
        positioning = CftcCotProvider(http_client=FakeJsonClient(ES_RECORDS)).get_financial_positioning()

        self.assertEqual([report.report_date for report in positioning.reports],
                         ["2026-12-01", "2026-11-24", "2026-11-17", "2026-11-10"])
        # 1,040,000 vs 1,023,500 three weeks back; -370,000 vs -350,000
        self.assertEqual(positioning.asset_mgr_net_change(weeks=3), 16_500)
        self.assertEqual(positioning.lev_money_net_change(weeks=3), -20_000)
        self.assertIsNone(positioning.asset_mgr_net_change(weeks=4))

    def test_missing_change_columns_fall_back_to_the_prior_report(self) -> None:
        records = [tff_record("2026-12-01", changes=None), ES_RECORDS[1]]
        positioning = CftcCotProvider(http_client=FakeJsonClient(records)).get_financial_positioning()

        self.assertIsNone(positioning.latest.asset_mgr_net_change)
        self.assertEqual(positioning.asset_mgr_net_change(), 1_040_000 - 1_025_000)
        self.assertEqual(positioning.lev_money_net_change(), -370_000 - (-348_000))

    def test_request_shape(self) -> None:
        client = FakeJsonClient(ES_RECORDS)
        CftcCotProvider(http_client=client).get_financial_positioning("ES", weeks=4)

        self.assertEqual(len(client.calls), 1)
        url, params = client.calls[0]
        self.assertEqual(url, CFTC_TFF_URL)
        self.assertEqual(params["$where"], "cftc_contract_market_code='13874A'")
        self.assertEqual(params["$order"], "report_date_as_yyyy_mm_dd DESC")
        self.assertEqual(params["$limit"], 4)
        columns = str(params["$select"]).split(",")
        for column in (
            "report_date_as_yyyy_mm_dd", "open_interest_all", "asset_mgr_positions_long",
            "asset_mgr_positions_short", "lev_money_positions_long", "lev_money_positions_short",
            "dealer_positions_long_all", "change_in_asset_mgr_long", "change_in_lev_money_short",
            "contract_market_name",
        ):
            self.assertIn(column, columns)

    def test_alias_and_raw_code_query_the_same_contract(self) -> None:
        for market, code in (("10y", "043602"), ("VIX", "1170E1"), ("133741", "133741"), ("239742", "239742")):
            with self.subTest(market=market):
                client = FakeJsonClient(ES_RECORDS)
                CftcCotProvider(http_client=client).get_financial_positioning(market)
                self.assertEqual(client.calls[0][1]["$where"], f"cftc_contract_market_code='{code}'")

    def test_weeks_floor_is_two(self) -> None:
        client = FakeJsonClient(ES_RECORDS)
        provider = CftcCotProvider(http_client=client)
        provider.get_financial_positioning("ES", weeks=1)
        provider.get_financial_positioning("NQ", weeks=0)
        provider.get_financial_positioning("ZN")

        self.assertEqual([params["$limit"] for _, params in client.calls], [2, 2, 8])

    def test_reports_are_sorted_newest_first_whatever_the_api_order(self) -> None:
        client = FakeJsonClient(list(reversed(ES_RECORDS)))
        positioning = CftcCotProvider(http_client=client).get_financial_positioning()

        self.assertEqual(positioning.report_date, "2026-12-01")
        self.assertEqual(positioning.reports[-1].report_date, "2026-11-10")

    def test_contract_name_falls_back_to_the_readable_name(self) -> None:
        record = tff_record("2026-12-01")
        del record["contract_market_name"]
        positioning = CftcCotProvider(http_client=FakeJsonClient([record])).get_financial_positioning("ES")

        self.assertEqual(positioning.contract_name, "E-mini S&P 500")
        self.assertEqual(positioning.latest.contract_name, "")

    def test_renamed_contract_keeps_the_upstream_name(self) -> None:
        records = [tff_record("2026-12-01", name="UST 10Y NOTE", code="043602",
                              exchange="UST 10Y NOTE - CHICAGO BOARD OF TRADE")]
        positioning = CftcCotProvider(http_client=FakeJsonClient(records)).get_financial_positioning("ZN")

        self.assertEqual(positioning.market, "ZN")
        self.assertEqual(positioning.contract_name, "UST 10Y NOTE")

    def test_numeric_and_missing_position_fields(self) -> None:
        record = tff_record("2026-12-01")
        record["open_interest_all"] = 2150000  # a real number instead of a string
        record["asset_mgr_positions_long"] = " 1230000 "
        del record["other_rept_positions_long"]
        record["other_rept_positions_short"] = None
        latest = CftcCotProvider(http_client=FakeJsonClient([record])).get_financial_positioning().latest

        self.assertEqual(latest.open_interest, 2_150_000)
        self.assertEqual(latest.asset_mgr_long, 1_230_000)
        self.assertEqual((latest.other_long, latest.other_short), (0, 0))

    def test_rows_without_a_report_date_are_dropped(self) -> None:
        undated = tff_record("2026-12-08")
        del undated["report_date_as_yyyy_mm_dd"]
        positioning = CftcCotProvider(http_client=FakeJsonClient([undated, *ES_RECORDS[:2]])).get_financial_positioning()

        self.assertEqual(len(positioning.reports), 2)
        self.assertEqual(positioning.report_date, "2026-12-01")

    def test_repeat_calls_are_cached_per_market_and_window(self) -> None:
        client = FakeJsonClient(ES_RECORDS)
        provider = CftcCotProvider(http_client=client)

        first = provider.get_financial_positioning("ES")
        second = provider.get_financial_positioning("S&P 500")
        provider.get_financial_positioning("ES", weeks=4)
        provider.get_financial_positioning("NQ")

        self.assertEqual(first, second)
        self.assertEqual(len(client.calls), 3)

    def test_shared_cache_can_be_injected(self) -> None:
        client = FakeJsonClient(ES_RECORDS)
        cache = TTLCache()
        CftcCotProvider(http_client=client, cache=cache).get_financial_positioning("ES")
        CftcCotProvider(http_client=client, cache=cache).get_financial_positioning("ES")
        self.assertEqual(len(client.calls), 1)

    def test_bad_answers_are_not_cached(self) -> None:
        client = FakeJsonClient([])
        provider = CftcCotProvider(http_client=client)
        with self.assertRaises(ProviderParseError):
            provider.get_financial_positioning("ES")

        client.payload = ES_RECORDS
        self.assertEqual(provider.get_financial_positioning("ES").report_date, "2026-12-01")
        self.assertEqual(len(client.calls), 2)

    def test_empty_answer_raises_with_market_and_code(self) -> None:
        with self.assertRaises(ProviderParseError) as caught:
            CftcCotProvider(http_client=FakeJsonClient([])).get_financial_positioning("BTC")
        self.assertIn("BTC", str(caught.exception))
        self.assertIn("133741", str(caught.exception))

    def test_malformed_payloads_raise(self) -> None:
        for payload in ({"error": True, "message": "Invalid SoQL query"}, ["not-a-record"], None):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    CftcCotProvider(http_client=FakeJsonClient(payload)).get_financial_positioning("ES")

    def test_zero_open_interest_raises(self) -> None:
        records = [tff_record("2026-12-01", open_interest=0)]
        with self.assertRaises(ProviderParseError) as caught:
            CftcCotProvider(http_client=FakeJsonClient(records)).get_financial_positioning("ES")
        self.assertIn("open interest", str(caught.exception))

    def test_http_errors_propagate(self) -> None:
        error = HttpClientError("http error 503", status=503, url=CFTC_TFF_URL)
        with self.assertRaises(HttpClientError):
            CftcCotProvider(http_client=FakeJsonClient(error)).get_financial_positioning("ES")

    def test_unknown_market_fails_before_any_request(self) -> None:
        client = FakeJsonClient(ES_RECORDS)
        with self.assertRaises(ValueError):
            CftcCotProvider(http_client=client).get_financial_positioning("GOLD")
        self.assertEqual(client.calls, [])


if __name__ == "__main__":
    unittest.main()

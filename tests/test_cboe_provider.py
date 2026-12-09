from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path
from typing import Any, Mapping
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.http import HttpClientError
from digital_oracle.providers import cboe as cboe_module
from digital_oracle.providers._series import Observation
from digital_oracle.providers._yahoo_chart import YAHOO_CHART_URL
from digital_oracle.providers.base import ProviderError, ProviderParseError
from digital_oracle.providers.cboe import (
    CBOE_DAILY_OPTIONS_URL,
    CBOE_INDEX_HISTORY_URL,
    CBOE_VX_SETTLEMENT_URL,
    CboeIndexSeries,
    CboeProvider,
    CboeVixTermStructure,
    CboeVxContract,
    CboeVxCurve,
    classify_term_structure,
    parse_daily_options,
    parse_index_csv,
    parse_vx_settlement,
)

VIX_CSV = """DATE,OPEN,HIGH,LOW,CLOSE
11/06/2026,19.500000,20.100000,18.900000,19.080000
11/30/2026,16.800000,17.200000,16.100000,16.350000
12/01/2026,16.400000,17.000000,16.300000,16.590000
12/03/2026,16.100000,16.900000,15.900000,16.020000
12/07/2026,16.900000,17.300000,16.500000,16.710000
12/08/2026,16.600000,16.800000,15.700000,15.800000
"""

VIX3M_CSV = """DATE,OPEN,HIGH,LOW,CLOSE
11/06/2026,21.600000,21.900000,21.200000,21.400000
11/30/2026,19.300000,19.500000,19.000000,19.100000
12/01/2026,19.100000,19.400000,19.000000,19.200000
12/04/2026,19.000000,19.300000,18.900000,19.050000
12/07/2026,19.200000,19.500000,19.100000,19.250000
12/08/2026,19.100000,19.200000,18.800000,18.900000
"""

SKEW_CSV = """DATE,SKEW
12/04/2026,152.23
12/07/2026,146.93
12/08/2026,145.27
"""

DAILY_OPTIONS = {
    "ratios": [
        {"name": "TOTAL PUT/CALL RATIO", "value": "0.92"},
        {"name": "INDEX PUT/CALL RATIO", "value": "1.21"},
        {"name": "EXCHANGE TRADED PRODUCTS PUT/CALL RATIO", "value": "1.08"},
        {"name": "EQUITY PUT/CALL RATIO", "value": "0.58"},
        {"name": "CBOE VOLATILITY INDEX (VIX) PUT/CALL RATIO", "value": "0.47"},
        {"name": "SPX + SPXW + SPXO PUT/CALL RATIO", "value": "1.24"},
        {"name": "OEX PUT/CALL RATIO", "value": "0.89"},
        {"name": "MRUT PUT/CALL RATIO", "value": "0.00"},
    ],
    "SUM OF ALL PRODUCTS": [
        {"name": "VOLUME", "call": 6512345, "put": 5991357, "total": 12503702},
        {"name": "OPEN INTEREST", "call": 301234567, "put": 276543210, "total": 577777777},
    ],
}

VX_SETTLEMENT_CSV = """Product,Symbol,Expiration Date,Price
VX,VX50/Z6,2026-12-09,16.8250
VX,VX/Z6,2026-12-16,17.3500
VX,VX52/Z6,2026-12-23,17.9000
VX,VX/G7,2027-02-17,19.4000
VX,VX/F7,2027-01-20,18.6000
VXM,VXM/Z6,2026-12-16,17.3500
VXM,VXM/F7,2027-01-20,18.6000
VA,VA/Z6,2026-12-18,0.0000
"""

VX_HEADER_ONLY = "Product,Symbol,Expiration Date,Price\n"


class FixedDate(date):
    """Stand-in for ``date`` inside the provider module with a frozen ``today``."""

    frozen = (2026, 12, 9)  # a Wednesday

    @classmethod
    def today(cls) -> "FixedDate":
        return cls(*cls.frozen)


class MondayDate(FixedDate):
    frozen = (2026, 12, 7)


def http_error(status: int, url: str = "https://cdn.cboe.com/x") -> HttpClientError:
    return HttpClientError(f"http error {status}", status=status, url=url)


def index_url(symbol: str) -> str:
    return f"{CBOE_INDEX_HISTORY_URL}/{symbol}_History.csv"


def options_url(day: str) -> str:
    return f"{CBOE_DAILY_OPTIONS_URL}/{day}_daily_options"


def yahoo_chart(closes: list[float], *, last_stamp: int = 1796740200) -> dict[str, Any]:
    """Yahoo chart payload with daily bars ending 2026-12-08 (14:30 UTC open)."""
    count = len(closes)
    stamps = [last_stamp - (count - 1 - index) * 86400 for index in range(count)]
    return {
        "chart": {
            "result": [{
                "meta": {"symbol": "^VIX", "currency": "USD", "instrumentType": "INDEX",
                         "gmtoffset": -21600, "regularMarketPrice": closes[-1],
                         "regularMarketTime": last_stamp + 3600},
                "timestamp": stamps,
                "indicators": {"quote": [{"close": closes}]},
            }],
            "error": None,
        }
    }


class FakeCboeClient:
    """Answers by URL (settlement files by ``dt``); anything unknown is a 403."""

    def __init__(
        self,
        *,
        texts: Mapping[str, object] | None = None,
        jsons: Mapping[str, object] | None = None,
        missing_status: int = 403,
    ) -> None:
        self.texts = dict(texts or {})
        self.jsons = dict(jsons or {})
        self.missing_status = missing_status
        self.text_calls: list[tuple[str, Mapping[str, object] | None]] = []
        self.json_calls: list[tuple[str, Mapping[str, object] | None]] = []

    def _answer(self, table: Mapping[str, object], key: str, url: str) -> Any:
        if key not in table:
            raise http_error(self.missing_status, url)
        value = table[key]
        if isinstance(value, Exception):
            raise value
        return value

    def get_text(self, url: str, *, params: Mapping[str, object] | None = None) -> str:
        self.text_calls.append((url, params))
        key = str(params["dt"]) if params and "dt" in params else url
        return self._answer(self.texts, key, url)

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.json_calls.append((url, params))
        return self._answer(self.jsons, url, url)


class ParseIndexCsvTests(unittest.TestCase):
    def test_ohlc_file_uses_the_close(self) -> None:
        rows = parse_index_csv(VIX_CSV, symbol="VIX")

        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0], Observation("2026-11-06", 19.08))
        self.assertEqual(rows[-1], Observation("2026-12-08", 15.8))

    def test_two_column_file_uses_the_value_column(self) -> None:
        rows = parse_index_csv(SKEW_CSV, symbol="SKEW")
        self.assertEqual(rows[-1], Observation("2026-12-08", 145.27))

    def test_rows_are_sorted_and_malformed_rows_skipped(self) -> None:
        text = (
            "﻿DATE,OPEN,HIGH,LOW,CLOSE\n"
            "12/08/2026,16.6,16.8,15.7,15.8\n"
            "12/07/2026,16.9,17.3,16.5,16.71\n"
            "12/04/2026,16.2,16.4\n"
            "2026-12-03,16.1,16.9,15.9,16.02\n"
            "12/02/2026,16.1,16.9,15.9,n/a\n"
            "\n"
        )
        rows = parse_index_csv(text, symbol="VIX")
        self.assertEqual([row.date for row in rows], ["2026-12-07", "2026-12-08"])

    def test_lowercase_header_is_accepted(self) -> None:
        rows = parse_index_csv("Date,Open,High,Low,Close\n12/08/2026,1,2,0.5,1.5\n", symbol="VVIX")
        self.assertEqual(rows[0].value, 1.5)

    def test_bad_input_raises(self) -> None:
        cases = {
            "empty": "",
            "html challenge": "<html><body>Access Denied</body></html>",
            "one column": "DATE\n12/08/2026\n",
            "header only": "DATE,OPEN,HIGH,LOW,CLOSE\n",
        }
        for label, text in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(ProviderParseError) as caught:
                    parse_index_csv(text, symbol="VIX")
                self.assertIn("VIX", str(caught.exception))


class TermStructureModelTests(unittest.TestCase):
    def test_classify(self) -> None:
        self.assertEqual(classify_term_structure(0.84), "contango")
        self.assertEqual(classify_term_structure(1.15), "backwardation")
        for flat in (0.98, 0.995, 1.0, 1.02):
            self.assertEqual(classify_term_structure(flat), "flat")
        self.assertEqual(classify_term_structure(0.979), "contango")
        self.assertEqual(classify_term_structure(1.021), "backwardation")

    def test_custom_flat_band(self) -> None:
        self.assertEqual(classify_term_structure(1.03, flat_band=0.05), "flat")
        self.assertEqual(classify_term_structure(1.001, flat_band=0.0), "backwardation")

    def test_term_structure_properties(self) -> None:
        calm = CboeVixTermStructure(as_of="2026-12-08", vix=15.8, vix3m=18.9, source="cboe")
        stressed = CboeVixTermStructure(as_of="2026-04-08", vix=52.3, vix3m=41.0, source="cboe")

        self.assertAlmostEqual(calm.ratio, 15.8 / 18.9)
        self.assertAlmostEqual(calm.spread, 3.1)
        self.assertEqual(calm.state, "contango")
        self.assertIsNone(calm.ratio_delta_7d)
        self.assertEqual(stressed.state, "backwardation")
        self.assertAlmostEqual(stressed.spread, -11.3)

    def test_index_series_helpers(self) -> None:
        series = CboeIndexSeries("VIX", "desc", "cboe", parse_index_csv(VIX_CSV, symbol="VIX"))

        self.assertEqual(series.latest_value, 15.8)
        self.assertEqual(series.latest_date, "2026-12-08")
        self.assertEqual(series.delta_7d, -0.79)   # vs 12-01 (16.59)
        self.assertEqual(series.delta_30d, -3.28)  # target 11-08 → 11-06 (19.08)
        self.assertEqual(series.value_on("2026-12-03"), 16.02)
        self.assertIsNone(series.value_on("2026-12-04"))
        self.assertIsNone(series.value_on("2027-01-01"))
        self.assertIsNone(series.value_on("2020-01-01"))


class IndexHistoryTests(unittest.TestCase):
    def test_reads_the_cboe_csv(self) -> None:
        client = FakeCboeClient(texts={index_url("VIX"): VIX_CSV})
        series = CboeProvider(client).get_index_history()

        self.assertEqual((series.symbol, series.source), ("VIX", "cboe"))
        self.assertIn("implied volatility", series.description)
        self.assertEqual(series.latest_value, 15.8)
        self.assertEqual(client.text_calls, [(index_url("VIX"), None)])
        self.assertEqual(client.json_calls, [])

    def test_symbol_is_normalized_and_cached(self) -> None:
        client = FakeCboeClient(texts={index_url("SKEW"): SKEW_CSV})
        provider = CboeProvider(client)

        first = provider.get_index_history(" ^skew ")
        second = provider.get_index_history("SKEW")

        self.assertIs(first, second)
        self.assertEqual(len(client.text_calls), 1)
        self.assertEqual(first.latest_value, 145.27)

    def test_unknown_but_well_formed_symbol_is_fetched(self) -> None:
        client = FakeCboeClient(texts={index_url("OVX"): "DATE,OPEN,HIGH,LOW,CLOSE\n12/08/2026,30,31,29,30.5\n"})
        series = CboeProvider(client).get_index_history("ovx")
        self.assertEqual((series.symbol, series.description, series.latest_value), ("OVX", "OVX", 30.5))

    def test_invalid_symbols_are_rejected_before_any_request(self) -> None:
        client = FakeCboeClient()
        for bad in ("", "  ", "^", "VIX/../x", "VIX 3M", "VIX_History.csv"):
            with self.subTest(symbol=bad):
                with self.assertRaises(ValueError):
                    CboeProvider(client).get_index_history(bad)
        self.assertEqual(client.text_calls, [])

    def test_falls_back_to_yahoo_when_the_cdn_refuses(self) -> None:
        client = FakeCboeClient(jsons={f"{YAHOO_CHART_URL}/%5EVIX": yahoo_chart([16.59, 16.2, 16.71, 15.8])})
        series = CboeProvider(client).get_index_history("VIX")

        self.assertEqual(series.source, "yahoo")
        self.assertEqual(series.symbol, "VIX")
        self.assertEqual(series.latest_value, 15.8)
        self.assertEqual(series.latest_date, "2026-12-08")
        self.assertEqual(client.json_calls, [(f"{YAHOO_CHART_URL}/%5EVIX", {"range": "1y", "interval": "1d"})])

    def test_falls_back_to_yahoo_when_the_csv_is_a_challenge_page(self) -> None:
        client = FakeCboeClient(
            texts={index_url("VIX3M"): "<html>Just a moment...</html>"},
            jsons={f"{YAHOO_CHART_URL}/%5EVIX3M": yahoo_chart([19.2, 18.9])},
        )
        series = CboeProvider(client).get_index_history("VIX3M")
        self.assertEqual((series.source, series.latest_value), ("yahoo", 18.9))

    def test_separate_fallback_client_is_used(self) -> None:
        primary = FakeCboeClient()
        fallback = FakeCboeClient(jsons={f"{YAHOO_CHART_URL}/%5EVIX": yahoo_chart([16.0, 15.8])})
        series = CboeProvider(primary, fallback_client=fallback).get_index_history("VIX")

        self.assertEqual(series.source, "yahoo")
        self.assertEqual(primary.json_calls, [])
        self.assertEqual(len(fallback.json_calls), 1)

    def test_fallback_can_be_disabled(self) -> None:
        client = FakeCboeClient(jsons={f"{YAHOO_CHART_URL}/%5EVIX": yahoo_chart([15.8])})
        with self.assertRaises(HttpClientError) as caught:
            CboeProvider(client, allow_yahoo_fallback=False).get_index_history("VIX")

        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(client.json_calls, [])

    def test_both_sources_failing_raises_one_provider_error(self) -> None:
        client = FakeCboeClient(jsons={f"{YAHOO_CHART_URL}/%5EVIX": http_error(429)})
        with self.assertRaises(ProviderError) as caught:
            CboeProvider(client).get_index_history("VIX")

        self.assertIn("Yahoo fallback", str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, HttpClientError)

    def test_yahoo_answer_without_history_is_a_parse_error(self) -> None:
        payload = yahoo_chart([15.8])
        del payload["chart"]["result"][0]["timestamp"]
        client = FakeCboeClient(jsons={f"{YAHOO_CHART_URL}/%5EVIX": payload})
        with self.assertRaises(ProviderParseError):
            CboeProvider(client).get_index_history("VIX")

    def test_failures_are_not_cached(self) -> None:
        client = FakeCboeClient()
        provider = CboeProvider(client, allow_yahoo_fallback=False)
        with self.assertRaises(HttpClientError):
            provider.get_index_history("VIX")
        client.texts[index_url("VIX")] = VIX_CSV

        self.assertEqual(provider.get_index_history("VIX").latest_value, 15.8)


class VixTermStructureTests(unittest.TestCase):
    def provider(self, **texts: str) -> tuple[CboeProvider, FakeCboeClient]:
        client = FakeCboeClient(texts={index_url(symbol): text for symbol, text in texts.items()})
        return CboeProvider(client), client

    def test_contango(self) -> None:
        provider, client = self.provider(VIX=VIX_CSV, VIX3M=VIX3M_CSV)
        structure = provider.get_vix_term_structure()

        self.assertEqual(structure.as_of, "2026-12-08")
        self.assertEqual((structure.vix, structure.vix3m), (15.8, 18.9))
        self.assertAlmostEqual(structure.ratio, 0.835978836)
        self.assertAlmostEqual(structure.spread, 3.1)
        self.assertEqual(structure.state, "contango")
        self.assertEqual(structure.source, "cboe")
        self.assertEqual({url for url, _ in client.text_calls}, {index_url("VIX"), index_url("VIX3M")})
        self.assertEqual(len(client.text_calls), 2)

    def test_ratio_history_only_covers_common_dates(self) -> None:
        provider, _ = self.provider(VIX=VIX_CSV, VIX3M=VIX3M_CSV)
        structure = provider.get_vix_term_structure()

        # 12-03 is VIX-only, 12-04 is VIX3M-only.
        self.assertEqual(
            [row.date for row in structure.ratio_history],
            ["2026-11-06", "2026-11-30", "2026-12-01", "2026-12-07", "2026-12-08"],
        )
        self.assertAlmostEqual(structure.ratio_history[0].value, 19.08 / 21.4)

    def test_ratio_deltas(self) -> None:
        provider, _ = self.provider(VIX=VIX_CSV, VIX3M=VIX3M_CSV)
        structure = provider.get_vix_term_structure()

        self.assertAlmostEqual(structure.ratio_delta_7d, 15.8 / 18.9 - 16.59 / 19.2)
        self.assertAlmostEqual(structure.ratio_delta_30d, 15.8 / 18.9 - 19.08 / 21.4)

    def test_backwardation(self) -> None:
        provider, _ = self.provider(
            VIX="DATE,OPEN,HIGH,LOW,CLOSE\n04/07/2026,45,60,44,46.98\n04/08/2026,50,57,31,52.33\n",
            VIX3M="DATE,OPEN,HIGH,LOW,CLOSE\n04/07/2026,38,44,37,38.4\n04/08/2026,40,43,33,41.02\n",
        )
        structure = provider.get_vix_term_structure()

        self.assertEqual(structure.state, "backwardation")
        self.assertGreater(structure.ratio, 1.25)
        self.assertLess(structure.spread, 0)

    def test_as_of_is_the_latest_common_date_when_one_leg_lags(self) -> None:
        lagging_far = "".join(VIX3M_CSV.splitlines(keepends=True)[:-1])  # no 12-08 row yet
        provider, _ = self.provider(VIX=VIX_CSV, VIX3M=lagging_far)
        structure = provider.get_vix_term_structure()

        self.assertEqual(structure.as_of, "2026-12-07")
        self.assertEqual((structure.vix, structure.vix3m), (16.71, 19.25))

    def test_mixed_sources_are_labelled(self) -> None:
        client = FakeCboeClient(
            texts={index_url("VIX"): VIX_CSV},
            jsons={f"{YAHOO_CHART_URL}/%5EVIX3M": yahoo_chart([19.25, 18.9])},
        )
        structure = CboeProvider(client).get_vix_term_structure()

        self.assertEqual(structure.source, "cboe+yahoo")
        self.assertEqual((structure.as_of, structure.vix, structure.vix3m), ("2026-12-08", 15.8, 18.9))

    def test_no_common_dates_raises(self) -> None:
        provider, _ = self.provider(
            VIX="DATE,OPEN,HIGH,LOW,CLOSE\n12/08/2026,16,17,15,15.8\n",
            VIX3M="DATE,OPEN,HIGH,LOW,CLOSE\n12/07/2026,19,20,19,19.25\n",
        )
        with self.assertRaises(ProviderParseError):
            provider.get_vix_term_structure()


class PutCallRatioTests(unittest.TestCase):
    def test_parse_daily_options(self) -> None:
        ratios = parse_daily_options(DAILY_OPTIONS, day="2026-12-08")

        self.assertEqual(ratios.date, "2026-12-08")
        self.assertEqual(ratios.total, 0.92)
        self.assertEqual(ratios.index, 1.21)
        self.assertEqual(ratios.equity, 0.58)
        self.assertEqual(ratios.etp, 1.08)
        self.assertEqual(ratios.vix, 0.47)
        self.assertEqual(ratios.spx, 1.24)
        self.assertEqual(len(ratios.all_ratios), 8)
        self.assertIn(("OEX PUT/CALL RATIO", 0.89), ratios.all_ratios)

    def test_parse_tolerates_numeric_values_and_missing_products(self) -> None:
        payload = {"ratios": [
            {"name": "Total Put/Call Ratio", "value": 0.88},
            {"name": "EQUITY PUT/CALL RATIO", "value": "0.61"},
            {"name": "INDEX PUT/CALL RATIO", "value": "N/A"},
            "noise",
        ]}
        ratios = parse_daily_options(payload, day="2026-12-08")

        self.assertEqual((ratios.total, ratios.equity), (0.88, 0.61))
        self.assertIsNone(ratios.index)
        self.assertIsNone(ratios.vix)
        self.assertIsNone(ratios.spx)

    def test_parse_rejects_malformed_payloads(self) -> None:
        for payload in ([], {}, {"ratios": {}}, {"ratios": []}, {"ratios": [{"name": "OEX PUT/CALL RATIO", "value": "0.9"}]}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_daily_options(payload, day="2026-12-08")

    def test_explicit_day_makes_exactly_one_request(self) -> None:
        client = FakeCboeClient(jsons={options_url("2026-12-08"): DAILY_OPTIONS})
        ratios = CboeProvider(client).get_put_call_ratios("2026-12-08")

        self.assertEqual(ratios.equity, 0.58)
        self.assertEqual(client.json_calls, [(options_url("2026-12-08"), None)])

    def test_explicit_weekend_day_is_asked_for_as_given(self) -> None:
        client = FakeCboeClient()
        with self.assertRaises(ProviderError):
            CboeProvider(client).get_put_call_ratios("2026-12-06", lookback_days=5)
        self.assertEqual([url for url, _ in client.json_calls], [options_url("2026-12-06")])

    def test_invalid_day_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            CboeProvider(FakeCboeClient()).get_put_call_ratios("12/08/2026")

    def test_walks_back_to_the_last_published_session(self) -> None:
        client = FakeCboeClient(jsons={options_url("2026-12-08"): DAILY_OPTIONS})
        with mock.patch.object(cboe_module, "date", FixedDate):
            ratios = CboeProvider(client).get_put_call_ratios()

        self.assertEqual(ratios.date, "2026-12-08")
        self.assertEqual([url for url, _ in client.json_calls], [options_url("2026-12-09"), options_url("2026-12-08")])

    def test_weekends_are_skipped_without_a_request(self) -> None:
        client = FakeCboeClient(jsons={options_url("2026-12-04"): DAILY_OPTIONS}, missing_status=404)
        with mock.patch.object(cboe_module, "date", MondayDate):
            ratios = CboeProvider(client).get_put_call_ratios()

        self.assertEqual(ratios.date, "2026-12-04")
        self.assertEqual([url for url, _ in client.json_calls], [options_url("2026-12-07"), options_url("2026-12-04")])

    def test_gives_up_after_the_lookback_window(self) -> None:
        client = FakeCboeClient()
        with mock.patch.object(cboe_module, "date", FixedDate):
            with self.assertRaises(ProviderError) as caught:
                CboeProvider(client).get_put_call_ratios(lookback_days=3)

        self.assertNotIsInstance(caught.exception, ProviderParseError)
        self.assertIsInstance(caught.exception.__cause__, HttpClientError)
        # Wed 9th back to Sun 6th: three weekdays asked for, the Sunday skipped.
        self.assertEqual(
            [url for url, _ in client.json_calls],
            [options_url("2026-12-09"), options_url("2026-12-08"), options_url("2026-12-07")],
        )

    def test_server_errors_are_not_mistaken_for_an_unpublished_day(self) -> None:
        client = FakeCboeClient(jsons={
            options_url("2026-12-09"): http_error(503),
            options_url("2026-12-08"): DAILY_OPTIONS,
        })
        with mock.patch.object(cboe_module, "date", FixedDate):
            with self.assertRaises(HttpClientError) as caught:
                CboeProvider(client).get_put_call_ratios()

        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(len(client.json_calls), 1)

    def test_published_day_is_cached(self) -> None:
        client = FakeCboeClient(jsons={options_url("2026-12-08"): DAILY_OPTIONS})
        provider = CboeProvider(client)
        first = provider.get_put_call_ratios("2026-12-08")
        second = provider.get_put_call_ratios("2026-12-08")

        self.assertIs(first, second)
        self.assertEqual(len(client.json_calls), 1)


class VxFuturesTests(unittest.TestCase):
    def test_parse_keeps_only_monthly_vx_contracts_nearest_first(self) -> None:
        curve = parse_vx_settlement(VX_SETTLEMENT_CSV, day="2026-12-08")

        self.assertEqual(curve.date, "2026-12-08")
        self.assertEqual([contract.symbol for contract in curve.contracts], ["VX/Z6", "VX/F7", "VX/G7"])
        self.assertEqual(curve.contracts[0], CboeVxContract("VX/Z6", "2026-12-16", 17.35))

    def test_curve_metrics(self) -> None:
        curve = parse_vx_settlement(VX_SETTLEMENT_CSV, day="2026-12-08")

        self.assertEqual(curve.m1.symbol, "VX/Z6")
        self.assertEqual(curve.m2.symbol, "VX/F7")
        self.assertAlmostEqual(curve.m2_m1_spread, 1.25)
        self.assertAlmostEqual(curve.contango_pct, (18.6 / 17.35 - 1) * 100)
        self.assertEqual(curve.state, "contango")

    def test_curve_states(self) -> None:
        def curve(m1: float, m2: float) -> CboeVxCurve:
            return CboeVxCurve("2026-12-08", (
                CboeVxContract("VX/Z6", "2026-12-16", m1),
                CboeVxContract("VX/F7", "2027-01-20", m2),
            ))

        self.assertEqual(curve(30.0, 26.0).state, "backwardation")
        self.assertAlmostEqual(curve(30.0, 26.0).m2_m1_spread, -4.0)
        self.assertEqual(curve(20.0, 20.1).state, "flat")
        self.assertEqual(curve(20.0, 19.9).state, "flat")
        self.assertEqual(curve(20.0, 20.3).state, "contango")

    def test_short_curves_have_no_metrics(self) -> None:
        empty = CboeVxCurve("2026-12-09", ())
        single = CboeVxCurve("2026-12-09", (CboeVxContract("VX/Z6", "2026-12-16", 17.35),))

        self.assertIsNone(empty.m1)
        self.assertIsNone(empty.m2)
        for curve in (empty, single):
            self.assertIsNone(curve.m2_m1_spread)
            self.assertIsNone(curve.contango_pct)
            self.assertIsNone(curve.state)
        self.assertEqual(single.m1.settle, 17.35)

    def test_parse_skips_unsettled_and_malformed_rows(self) -> None:
        text = (
            "Product,Symbol,Expiration Date,Price\n"
            "VX,VX/Z6,2026-12-16,0.0000\n"
            "VX,VX/F7,2027-01-20,\n"
            "VX,VX/G7,02/17/2027,19.4\n"
            "VX,VX/H7,2027-03-17\n"
            "vx,vx/j7,2027-04-21,20.1500\n"
        )
        curve = parse_vx_settlement(text, day="2026-12-09")
        self.assertEqual(curve.contracts, (CboeVxContract("VX/J7", "2027-04-21", 20.15),))

    def test_parse_header_only_file_is_an_empty_curve(self) -> None:
        self.assertEqual(parse_vx_settlement(VX_HEADER_ONLY, day="2026-12-09").contracts, ())

    def test_parse_rejects_non_settlement_content(self) -> None:
        for text in ("", "<html>Access Denied</html>", "DATE,OPEN,HIGH,LOW,CLOSE\n"):
            with self.subTest(text=text):
                with self.assertRaises(ProviderParseError):
                    parse_vx_settlement(text, day="2026-12-09")
        with self.assertRaises(ProviderParseError):
            parse_vx_settlement(None, day="2026-12-09")  # type: ignore[arg-type]

    def test_explicit_day_request_shape(self) -> None:
        client = FakeCboeClient(texts={"2026-12-08": VX_SETTLEMENT_CSV})
        curve = CboeProvider(client).get_vx_futures("2026-12-08")

        self.assertEqual(len(curve.contracts), 3)
        self.assertEqual(client.text_calls, [(CBOE_VX_SETTLEMENT_URL, {"dt": "2026-12-08"})])

    def test_explicit_day_returns_even_an_empty_curve(self) -> None:
        client = FakeCboeClient(texts={"2026-12-09": VX_HEADER_ONLY})
        curve = CboeProvider(client).get_vx_futures("2026-12-09")

        self.assertEqual((curve.date, curve.contracts), ("2026-12-09", ()))
        self.assertEqual(len(client.text_calls), 1)

    def test_walks_back_past_the_unsettled_current_session(self) -> None:
        client = FakeCboeClient(texts={"2026-12-09": VX_HEADER_ONLY, "2026-12-08": VX_SETTLEMENT_CSV})
        with mock.patch.object(cboe_module, "date", FixedDate):
            curve = CboeProvider(client).get_vx_futures()

        self.assertEqual(curve.date, "2026-12-08")
        self.assertEqual(curve.m1.symbol, "VX/Z6")
        self.assertEqual([params["dt"] for _, params in client.text_calls], ["2026-12-09", "2026-12-08"])

    def test_weekends_and_unpublished_days_are_skipped(self) -> None:
        client = FakeCboeClient(texts={"2026-12-04": VX_SETTLEMENT_CSV}, missing_status=404)
        with mock.patch.object(cboe_module, "date", MondayDate):
            curve = CboeProvider(client).get_vx_futures()

        self.assertEqual(curve.date, "2026-12-04")
        self.assertEqual([params["dt"] for _, params in client.text_calls], ["2026-12-07", "2026-12-04"])

    def test_no_curve_in_the_window_raises(self) -> None:
        client = FakeCboeClient(texts={"2026-12-09": VX_HEADER_ONLY, "2026-12-08": VX_HEADER_ONLY})
        with mock.patch.object(cboe_module, "date", FixedDate):
            with self.assertRaises(ProviderError):
                CboeProvider(client).get_vx_futures(lookback_days=2)

        self.assertEqual([params["dt"] for _, params in client.text_calls], ["2026-12-09", "2026-12-08", "2026-12-07"])

    def test_server_errors_propagate(self) -> None:
        client = FakeCboeClient(texts={"2026-12-09": http_error(500)})
        with mock.patch.object(cboe_module, "date", FixedDate):
            with self.assertRaises(HttpClientError):
                CboeProvider(client).get_vx_futures()

    def test_invalid_day_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            CboeProvider(FakeCboeClient()).get_vx_futures("yesterday")


class BinaryAnswerTests(unittest.TestCase):
    """A binary body must surface as ProviderParseError on every Python version."""

    def test_nul_bytes_in_index_history(self) -> None:
        with self.assertRaises(ProviderParseError):
            cboe_module.parse_index_csv("PK\x03\x04\x14\x00\x08\x08", symbol="VIX")

    def test_nul_bytes_in_vx_settlement(self) -> None:
        with self.assertRaises(ProviderParseError):
            parse_vx_settlement("PK\x03\x04\x14\x00\x08\x08", day="2026-12-08")

    def test_csv_module_errors_become_parse_errors(self) -> None:
        import csv

        with mock.patch.object(cboe_module.csv, "reader", side_effect=csv.Error("line contains NUL")):
            with self.assertRaises(ProviderParseError) as index_error:
                cboe_module.parse_index_csv("DATE,CLOSE\n12/08/2026,21.83\n", symbol="VIX")
            with self.assertRaises(ProviderParseError) as vx_error:
                parse_vx_settlement("Product,Symbol,Expiration Date,Price\n", day="2026-12-08")
        self.assertIn("not CSV", str(index_error.exception))
        self.assertIn("not CSV", str(vx_error.exception))


if __name__ == "__main__":
    unittest.main()

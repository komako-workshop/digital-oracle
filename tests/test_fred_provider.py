from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path
from typing import Mapping
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.cache import TTLCache
from digital_oracle.cards import is_stale
from digital_oracle.http import HttpClientError
from digital_oracle.providers import fred as fred_module
from digital_oracle.providers.base import ProviderParseError
from digital_oracle.providers.fred import (
    FRED_CSV_URL,
    FRED_SERIES,
    MAX_AGE_DAYS,
    FredProvider,
    FredSeries,
    parse_fred_csv,
)

HY_OAS_CSV = """observation_date,BAMLH0A0HYM2
2026-09-08,3.05
2026-11-06,2.95
2026-11-09,2.93
2026-11-26,.
2026-11-30,2.81
2026-12-01,2.80
2026-12-02,2.84
2026-12-03,2.79
2026-12-04,2.77
2026-12-07,2.78
2026-12-08,2.74
"""

NFCI_CSV = """observation_date,NFCI
2026-11-13,-0.46120
2026-11-20,-0.45010
2026-11-27,-0.42350
2026-12-04,-0.42210
"""

GDPNOW_CSV = """observation_date,GDPNOW
2026-04-01,1.5400
2026-07-01,3.2721
2026-10-01,1.5080
"""

SAHM_CSV = """observation_date,SAHMREALTIME
2026-08-01,0.10
2026-09-01,0.07
2026-10-01,0.13
2026-11-01,0.10
"""

LEGACY_HEADER_CSV = "DATE,DGS10\n2026-12-07,4.12\n2026-12-08,4.15\n"

HTML_ERROR_PAGE = "<!DOCTYPE html>\n<html><head><title>Error - St. Louis Fed</title></head></html>\n"


class FixedDate(date):
    @classmethod
    def today(cls) -> "FixedDate":
        return cls(2026, 12, 9)


class FakeTextClient:
    """Answers ``fredgraph.csv`` by series id and records every call."""

    def __init__(self, bodies: Mapping[str, object]) -> None:
        self.bodies = dict(bodies)
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []

    def get_text(self, url: str, *, params: Mapping[str, object] | None = None) -> str:
        self.calls.append((url, params))
        body = self.bodies.get(str((params or {}).get("id")))
        if body is None:
            raise HttpClientError("http error 404", status=404, url=url)
        if isinstance(body, Exception):
            raise body
        return str(body)

    def ids(self) -> list[str]:
        return [str(params["id"]) for _, params in self.calls if params]


class ParseFredCsvTests(unittest.TestCase):
    def test_parses_rows_oldest_first(self) -> None:
        rows = parse_fred_csv(HY_OAS_CSV, series_id="BAMLH0A0HYM2")

        self.assertEqual(rows[0].date, "2026-09-08")
        self.assertEqual(rows[-1].date, "2026-12-08")
        self.assertEqual(rows[-1].value, 2.74)

    def test_missing_observations_are_dropped(self) -> None:
        rows = parse_fred_csv(HY_OAS_CSV, series_id="BAMLH0A0HYM2")

        self.assertEqual(len(rows), 10)
        self.assertNotIn("2026-11-26", [row.date for row in rows])

    def test_empty_cells_short_rows_and_bad_dates_are_skipped(self) -> None:
        text = "observation_date,SOFR\n2026-12-07,\n2026-12-08\nnot-a-date,3.6\n\n2026-12-08,3.63\n"
        rows = parse_fred_csv(text, series_id="SOFR")
        self.assertEqual([(row.date, row.value) for row in rows], [("2026-12-08", 3.63)])

    def test_legacy_date_header_and_bom_are_accepted(self) -> None:
        rows = parse_fred_csv("﻿" + LEGACY_HEADER_CSV, series_id="DGS10")
        self.assertEqual(rows[-1].value, 4.15)

    def test_unsorted_input_is_sorted(self) -> None:
        text = "observation_date,DGS2\n2026-12-08,3.55\n2026-12-04,3.50\n2026-12-07,3.53\n"
        rows = parse_fred_csv(text, series_id="DGS2")
        self.assertEqual([row.date for row in rows], ["2026-12-04", "2026-12-07", "2026-12-08"])

    def test_negative_values_parse(self) -> None:
        rows = parse_fred_csv(NFCI_CSV, series_id="NFCI")
        self.assertEqual(rows[-1].value, -0.4221)

    def test_empty_response_raises(self) -> None:
        for text in ("", "   \n"):
            with self.subTest(text=text):
                with self.assertRaises(ProviderParseError):
                    parse_fred_csv(text, series_id="SOFR")

    def test_html_error_page_raises(self) -> None:
        with self.assertRaises(ProviderParseError) as caught:
            parse_fred_csv(HTML_ERROR_PAGE, series_id="NOPE")
        self.assertIn("NOPE", str(caught.exception))

    def test_zip_payload_from_a_multi_id_request_raises(self) -> None:
        with self.assertRaises(ProviderParseError):
            parse_fred_csv("PK\x03\x04\x14\x00\x08\x08", series_id="DGS10,DGS2")

    def test_csv_module_errors_become_parse_errors(self) -> None:
        # Python 3.10's csv module raises on NUL bytes where 3.11+ does not;
        # force the error so every interpreter exercises the same path.
        import csv

        with mock.patch("digital_oracle.providers.fred.csv.reader", side_effect=csv.Error("line contains NUL")):
            with self.assertRaises(ProviderParseError) as caught:
                parse_fred_csv("observation_date,SOFR\n2026-12-08,3.91\n", series_id="SOFR")
        self.assertIn("not CSV", str(caught.exception))

    def test_header_only_or_all_missing_raises(self) -> None:
        for text in ("observation_date,SOFR\n", "observation_date,SOFR\n2026-12-08,.\n"):
            with self.subTest(text=text):
                with self.assertRaises(ProviderParseError) as caught:
                    parse_fred_csv(text, series_id="SOFR")
                self.assertIn("no observations", str(caught.exception))


class FredSeriesTests(unittest.TestCase):
    def series(self, series_id: str, csv_text: str) -> FredSeries:
        return FredProvider(FakeTextClient({series_id: csv_text})).get_series(series_id)

    def test_daily_series_metadata_and_deltas(self) -> None:
        series = self.series("BAMLH0A0HYM2", HY_OAS_CSV)

        self.assertEqual(series.title, "US High Yield OAS")
        self.assertEqual((series.unit, series.frequency, series.category), ("%", "daily", "credit"))
        self.assertEqual(series.latest_date, "2026-12-08")
        self.assertEqual(series.latest_value, 2.74)
        self.assertEqual(series.latest.value, 2.74)
        self.assertEqual(series.previous.date, "2026-12-07")
        self.assertAlmostEqual(series.change_vs_previous, -0.04)
        self.assertEqual(series.delta_7d, -0.06)   # vs 12-01 (2.80)
        self.assertEqual(series.delta_30d, -0.21)  # target 11-08 (Sunday) → 11-06 (2.95)
        self.assertEqual(series.delta_90d, -0.31)  # target 09-09 → 09-08 (3.05)
        self.assertEqual(series.max_age_days, 6)

    def test_weekly_series(self) -> None:
        series = self.series("NFCI", NFCI_CSV)

        self.assertEqual(series.frequency, "weekly")
        self.assertEqual(series.max_age_days, 13)
        self.assertEqual(series.delta_7d, 0.0014)
        self.assertIsNone(series.delta_30d)  # only four weeks of history
        self.assertIsNone(series.delta_90d)

    def test_quarterly_series_has_no_short_window_deltas(self) -> None:
        series = self.series("GDPNOW", GDPNOW_CSV)

        self.assertEqual(series.frequency, "quarterly")
        self.assertEqual(series.max_age_days, 125)
        self.assertIsNone(series.delta_7d)
        self.assertIsNone(series.delta_30d)
        self.assertEqual(series.delta_90d, -1.7641)
        self.assertAlmostEqual(series.change_vs_previous, -1.7641)

    def test_monthly_series(self) -> None:
        series = self.series("SAHMREALTIME", SAHM_CSV)

        # The November reading (dated 11-01) is current until the early-January
        # release, but a missed release must still surface.
        self.assertFalse(is_stale("2026-11-01", series.max_age_days, today=date(2027, 1, 8)))
        self.assertTrue(is_stale("2026-11-01", series.max_age_days, today=date(2027, 1, 20)))
        self.assertIsNone(series.delta_7d)
        self.assertEqual(series.delta_30d, -0.03)
        self.assertEqual(series.delta_90d, 0.0)

    def test_single_observation_has_no_previous(self) -> None:
        series = self.series("SOFR", "observation_date,SOFR\n2026-12-08,3.63\n")

        self.assertIsNone(series.previous)
        self.assertIsNone(series.change_vs_previous)
        self.assertIsNone(series.delta_7d)

    def test_history_limit(self) -> None:
        series = self.series("BAMLH0A0HYM2", HY_OAS_CSV)

        self.assertEqual(len(series.history()), 10)
        self.assertEqual([row.date for row in series.history(2)], ["2026-12-07", "2026-12-08"])
        self.assertEqual(series.history(0), series.observations)
        self.assertEqual(len(series.history(500)), 10)


class FredProviderTests(unittest.TestCase):
    def test_whitelist_covers_the_documented_series(self) -> None:
        provider = FredProvider(FakeTextClient({}))
        listed = {info.series_id: info for info in provider.list_series()}

        for series_id in (
            "BAMLH0A0HYM2", "BAMLC0A0CM", "T10YIE", "T5YIFR", "DFII10", "T10Y2Y",
            "SOFR", "NFCI", "MORTGAGE30US", "GDPNOW", "SAHMREALTIME",
        ):
            self.assertIn(series_id, listed)
        self.assertEqual(list(listed), list(FRED_SERIES))
        for info in listed.values():
            self.assertIn(info.frequency, MAX_AGE_DAYS)
            self.assertEqual(info.max_age_days, MAX_AGE_DAYS[info.frequency])
            self.assertTrue(info.title and info.category and info.note)

    def test_request_shape(self) -> None:
        client = FakeTextClient({"SOFR": "observation_date,SOFR\n2026-12-08,3.63\n"})
        with mock.patch.object(fred_module, "date", FixedDate):
            FredProvider(client).get_series("SOFR")

        self.assertEqual(client.calls, [(FRED_CSV_URL, {"id": "SOFR", "cosd": "2025-11-04"})])

    def test_history_days_widens_the_window_but_never_below_120_days(self) -> None:
        client = FakeTextClient({"SOFR": "observation_date,SOFR\n2026-12-08,3.63\n"})
        with mock.patch.object(fred_module, "date", FixedDate):
            provider = FredProvider(client)
            provider.get_series("SOFR", history_days=10)
            provider.get_series("SOFR", history_days=1000)

        self.assertEqual([params["cosd"] for _, params in client.calls], ["2026-08-11", "2024-03-14"])

    def test_series_id_is_normalized(self) -> None:
        client = FakeTextClient({"T10Y2Y": "observation_date,T10Y2Y\n2026-12-08,0.58\n"})
        series = FredProvider(client).get_series("  t10y2y ")

        self.assertEqual(series.series_id, "T10Y2Y")
        self.assertEqual(client.ids(), ["T10Y2Y"])

    def test_unlisted_series_is_refused_before_any_request(self) -> None:
        client = FakeTextClient({"CPIAUCSL": "observation_date,CPIAUCSL\n2026-10-01,330.1\n"})
        with self.assertRaises(ValueError) as caught:
            FredProvider(client).get_series("CPIAUCSL")

        self.assertIn("whitelist", str(caught.exception))
        self.assertEqual(client.calls, [])

    def test_allow_unlisted_fetches_with_placeholder_metadata(self) -> None:
        client = FakeTextClient({"VIXCLS": "observation_date,VIXCLS\n2026-12-07,16.2\n2026-12-08,15.9\n"})
        series = FredProvider(client).get_series("vixcls", allow_unlisted=True)

        self.assertEqual((series.series_id, series.title, series.category), ("VIXCLS", "VIXCLS", "unlisted"))
        self.assertEqual(series.frequency, "daily")
        self.assertEqual(series.latest_value, 15.9)

    def test_malformed_ids_are_rejected(self) -> None:
        client = FakeTextClient({})
        provider = FredProvider(client)
        for bad in ("", "   ", "DGS10,DGS2", "DGS10&id=DGS2", "../etc"):
            with self.subTest(series_id=bad):
                with self.assertRaises(ValueError):
                    provider.get_series(bad, allow_unlisted=True)
        self.assertEqual(client.calls, [])

    def test_repeat_calls_are_served_from_the_cache(self) -> None:
        client = FakeTextClient({"SOFR": "observation_date,SOFR\n2026-12-08,3.63\n"})
        provider = FredProvider(client)

        first = provider.get_series("SOFR")
        second = provider.get_series("sofr")

        self.assertEqual(len(client.calls), 1)
        self.assertIs(first.observations, second.observations)

    def test_shared_cache_is_reused_across_providers(self) -> None:
        client = FakeTextClient({"SOFR": "observation_date,SOFR\n2026-12-08,3.63\n"})
        cache = TTLCache()
        FredProvider(client, cache=cache).get_series("SOFR")
        FredProvider(client, cache=cache).get_series("SOFR")
        self.assertEqual(len(client.calls), 1)

    def test_zero_ttl_disables_caching(self) -> None:
        client = FakeTextClient({"SOFR": "observation_date,SOFR\n2026-12-08,3.63\n"})
        provider = FredProvider(client, cache_ttl_seconds=0.0)
        provider.get_series("SOFR")
        provider.get_series("SOFR")
        self.assertEqual(len(client.calls), 2)

    def test_http_and_parse_errors_propagate_from_get_series(self) -> None:
        provider = FredProvider(FakeTextClient({"SOFR": HTML_ERROR_PAGE}))
        with self.assertRaises(ProviderParseError):
            provider.get_series("SOFR")
        with self.assertRaises(HttpClientError):
            provider.get_series("DGS10")

    def test_failures_are_not_cached(self) -> None:
        client = FakeTextClient({"SOFR": HTML_ERROR_PAGE})
        provider = FredProvider(client)
        with self.assertRaises(ProviderParseError):
            provider.get_series("SOFR")
        client.bodies["SOFR"] = "observation_date,SOFR\n2026-12-08,3.63\n"

        self.assertEqual(provider.get_series("SOFR").latest_value, 3.63)

    def test_get_many_makes_one_request_per_series(self) -> None:
        client = FakeTextClient({"BAMLH0A0HYM2": HY_OAS_CSV, "NFCI": NFCI_CSV, "GDPNOW": GDPNOW_CSV})
        result = FredProvider(client).get_many(["bamlh0a0hym2", "NFCI", "GDPNOW"])

        self.assertEqual(list(result), ["BAMLH0A0HYM2", "NFCI", "GDPNOW"])
        self.assertEqual(sorted(client.ids()), ["BAMLH0A0HYM2", "GDPNOW", "NFCI"])
        self.assertEqual(result["NFCI"].latest_value, -0.4221)
        for _, params in client.calls:
            self.assertNotIn(",", str(params["id"]))

    def test_get_many_leaves_out_failed_series(self) -> None:
        client = FakeTextClient({
            "SOFR": "observation_date,SOFR\n2026-12-08,3.63\n",
            "T10YIE": HTML_ERROR_PAGE,
            "DFII10": HttpClientError("http error 503", status=503, url=FRED_CSV_URL),
        })
        result = FredProvider(client).get_many(["SOFR", "T10YIE", "DFII10", "CPIAUCSL"])

        self.assertEqual(list(result), ["SOFR"])

    def test_get_many_defaults_to_the_whole_whitelist(self) -> None:
        bodies = {sid: f"observation_date,{sid}\n2026-12-08,1.5\n" for sid in FRED_SERIES}
        client = FakeTextClient(bodies)
        result = FredProvider(client).get_many()

        self.assertEqual(list(result), list(FRED_SERIES))
        self.assertEqual(len(client.calls), len(FRED_SERIES))


if __name__ == "__main__":
    unittest.main()

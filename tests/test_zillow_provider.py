from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from _fake_http import PrefixClient, RoutedClient, http_error
from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderError, ProviderParseError
from digital_oracle.http import UrllibJsonClient
from digital_oracle.providers.zillow import (
    PREFIX_BYTES,
    ZHVI_URL,
    ZILLOW_METRICS,
    ZORI_URL,
    ZillowProvider,
    parse_national_row,
)

MONTHS = ["2025-08-31", "2025-09-30", "2025-10-31", "2025-11-30", "2025-12-31", "2026-01-31", "2026-02-28",
          "2026-03-31", "2026-04-30", "2026-05-31", "2026-06-30", "2026-07-31", "2026-08-31", "2026-09-30",
          "2026-10-31"]
HEADER = "RegionID,SizeRank,RegionName,RegionType,StateName," + ",".join(MONTHS)
# 1800 in Aug 2025 rising 10 a month: Oct 2026 = 1940, a year earlier 1820.
NATIONAL = [1800.0 + 10 * i for i in range(len(MONTHS))]


def line(region_id: int, rank: int, name: str, kind: str, state: str, values: list[Any]) -> str:
    quoted = f'"{name}"' if "," in name else name
    return f"{region_id},{rank},{quoted},{kind},{state}," + ",".join("" if v is None else str(v) for v in values)


def csv_text(national: list[Any] = NATIONAL, *, metros: int = 3) -> str:
    rows = [HEADER, line(102001, 0, "United States", "country", "", national)]
    rows += [line(394913 + i, i + 1, f"Metro {i}, NY", "msa", "NY", [2500.0 + i] * len(MONTHS)) for i in range(metros)]
    return "\n".join(rows) + "\n"


class ParseNationalRowTests(unittest.TestCase):
    def test_reads_the_united_states_row(self) -> None:
        observations = parse_national_row(csv_text())
        assert observations is not None
        self.assertEqual(len(observations), len(MONTHS))
        self.assertEqual((observations[0].date, observations[0].value), ("2025-08-31", 1800.0))
        self.assertEqual((observations[-1].date, observations[-1].value), ("2026-10-31", 1940.0))

    def test_a_cut_off_tail_is_ignored(self) -> None:
        text = csv_text()
        cut = text[: text.index("Metro 1") + 20]  # mid-way through a later row
        self.assertEqual(len(parse_national_row(cut) or ()), len(MONTHS))

    def test_national_row_cut_by_the_byte_limit_is_not_trusted(self) -> None:
        text = csv_text()
        national_end = text.index("\n", len(HEADER) + 1)
        self.assertIsNone(parse_national_row(text[: national_end - 30]), "half a row: no trailing newline yet")
        self.assertIsNone(parse_national_row(text[: len(HEADER) - 5]), "not even a full header")
        short_row = HEADER + "\n" + line(102001, 0, "United States", "country", "", NATIONAL[:5]) + "\n"
        self.assertIsNone(parse_national_row(short_row), "fewer cells than the header")

    def test_missing_months_are_skipped(self) -> None:
        values: list[Any] = list(NATIONAL)
        values[0] = values[3] = None
        observations = parse_national_row(csv_text(values))
        assert observations is not None
        self.assertEqual(len(observations), len(MONTHS) - 2)
        self.assertEqual(observations[0].date, "2025-09-30")

    def test_other_region_and_bad_headers(self) -> None:
        self.assertIsNone(parse_national_row(csv_text().replace("United States", "Estados Unidos")))
        self.assertEqual(len(parse_national_row(csv_text(), region="Metro 1, NY") or ()), len(MONTHS))
        with self.assertRaisesRegex(ProviderParseError, "no RegionName column"):
            parse_national_row("<html><body>Access Denied</body></html>\n")
        with self.assertRaisesRegex(ProviderParseError, "no month columns"):
            parse_national_row("RegionID,SizeRank,RegionName\n1,0,United States\n")


class ZillowSeriesTests(unittest.TestCase):
    def series(self, national: list[Any] = NATIONAL) -> Any:
        return ZillowProvider(RoutedClient({ZORI_URL: csv_text(national)})).get_rent_index()

    def test_mom_and_yoy(self) -> None:
        series = self.series()
        self.assertEqual((series.as_of, series.latest_value, series.region), ("2026-10-31", 1940.0, "United States"))
        self.assertAlmostEqual(series.mom_pct, (1940 / 1930 - 1) * 100)
        self.assertAlmostEqual(series.yoy_pct, (1940 / 1820 - 1) * 100)
        self.assertAlmostEqual(series.delta_30d, 10.0)
        self.assertEqual([obs.date for obs in series.yoy_series], ["2026-08-31", "2026-09-30", "2026-10-31"])
        self.assertAlmostEqual(series.yoy_series[-1].value, series.yoy_pct)
        self.assertAlmostEqual(series.yoy_change_1m, (1940 / 1820 - 1930 / 1810) * 100)
        self.assertFalse(series.metric.seasonally_adjusted)

    def test_under_a_year_of_history_has_no_yoy(self) -> None:
        series = self.series([None] * 10 + NATIONAL[10:])
        self.assertEqual(len(series.observations), 5)
        self.assertIsNone(series.yoy_pct)
        self.assertIsNone(series.yoy_change_1m)
        self.assertEqual(series.yoy_series, ())
        self.assertIsNotNone(series.mom_pct)

    def test_one_month_is_not_a_series(self) -> None:
        with self.assertRaisesRegex(ProviderError, "fewer than two months"):
            self.series([None] * 14 + [1940.0])


class ZillowProviderTests(unittest.TestCase):
    def test_reads_only_the_head_of_the_file(self) -> None:
        client = PrefixClient({ZORI_URL: csv_text(metros=5000), ZHVI_URL: csv_text(metros=5000)})
        provider = ZillowProvider(client)
        self.assertGreater(len(client.routes[ZORI_URL]), PREFIX_BYTES * 3, "the fixture is a multi-megabyte-style file")
        self.assertEqual(provider.get_rent_index().latest_value, 1940.0)
        self.assertEqual(provider.get_home_value_index().metric.key, "zhvi")
        self.assertEqual(client.prefix_calls, [(ZORI_URL, PREFIX_BYTES), (ZHVI_URL, PREFIX_BYTES)])
        self.assertEqual(client.calls, [], "the full file was never downloaded")
        provider.get_rent_index()
        self.assertEqual(len(client.prefix_calls), 2, "cached")

    def test_falls_back_to_the_whole_file_when_the_head_is_too_short(self) -> None:
        client = PrefixClient({ZORI_URL: csv_text().rstrip("\n")})
        series = ZillowProvider(client, prefix_bytes=len(HEADER) + 40).get_rent_index()
        self.assertEqual(series.latest_value, 1940.0)
        self.assertEqual(client.prefix_calls, [(ZORI_URL, len(HEADER) + 40)])
        self.assertEqual(client.urls(), [ZORI_URL])

    def test_client_without_range_support_reads_the_whole_file(self) -> None:
        client = RoutedClient({ZHVI_URL: csv_text()})
        self.assertEqual(ZillowProvider(client).get_home_value_index().latest_value, 1940.0)
        self.assertEqual(client.urls(), [ZHVI_URL])

    def test_file_without_a_national_row(self) -> None:
        client = PrefixClient({ZORI_URL: csv_text().replace("United States", "Canada")})
        with self.assertRaisesRegex(ProviderParseError, "ZORI file has no 'United States' row"):
            ZillowProvider(client).get_rent_index()

    def test_failures_propagate(self) -> None:
        with self.assertRaises(HttpClientError) as caught:
            ZillowProvider(PrefixClient({ZORI_URL: http_error(403)})).get_rent_index()
        self.assertEqual(caught.exception.status, 403)
        with self.assertRaises(HttpClientError):
            ZillowProvider(RoutedClient({ZORI_URL: http_error(None)})).get_series("ZORI")
        with self.assertRaisesRegex(ProviderParseError, "no RegionName column"):
            ZillowProvider(PrefixClient({ZORI_URL: "<html>blocked</html>\n"})).get_rent_index()
        with self.assertRaisesRegex(ValueError, "unknown Zillow metric"):
            ZillowProvider(RoutedClient()).get_series("case-shiller")

    def test_metadata(self) -> None:
        self.assertEqual(sorted(ZILLOW_METRICS), ["zhvi", "zori"])
        self.assertTrue(ZILLOW_METRICS["zhvi"].seasonally_adjusted)
        self.assertEqual(ZillowProvider(RoutedClient()).describe().provider_id, "zillow")


class _FakeHeaders:
    def get_content_charset(self) -> str | None:
        return "utf-8"


class _FakeResponse:
    headers = _FakeHeaders()

    def __init__(self, body: bytes) -> None:
        self.body = body
        self.read_sizes: list[Any] = []

    def read(self, size: int | None = None) -> bytes:
        self.read_sizes.append(size)
        return self.body if size is None else self.body[:size]

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class GetTextPrefixTests(unittest.TestCase):
    """The shared client's ranged read, with ``urlopen`` replaced: no network."""

    def test_sends_a_range_header_and_stops_reading_at_the_limit(self) -> None:
        from unittest import mock

        response = _FakeResponse(b"x" * 500)  # a server that ignores Range and sends everything
        with mock.patch("digital_oracle.http.urlopen", return_value=response) as urlopen:
            text = UrllibJsonClient().get_text_prefix("https://example.invalid/big.csv", max_bytes=100)
        self.assertEqual(text, "x" * 100)
        self.assertEqual(response.read_sizes, [100])
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("Range"), "bytes=0-99")

    def test_plain_get_text_sends_no_range(self) -> None:
        from unittest import mock

        response = _FakeResponse(b"hello")
        with mock.patch("digital_oracle.http.urlopen", return_value=response) as urlopen:
            self.assertEqual(UrllibJsonClient().get_text("https://example.invalid/a.csv"), "hello")
        self.assertIsNone(urlopen.call_args.args[0].get_header("Range"))

    def test_rejects_a_non_positive_limit(self) -> None:
        with self.assertRaises(ValueError):
            UrllibJsonClient().get_text_prefix("https://example.invalid/big.csv", max_bytes=0)


if __name__ == "__main__":
    unittest.main()

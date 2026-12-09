from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderError, ProviderParseError
from digital_oracle.providers.finra import FINRA_REGSHO_URL, FinraProvider, parse_regsho_file

HEADER = "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market"


def regsho_file(compact: str, *, nvda_short: float = 36013379.042379, with_tsla: bool = True) -> str:
    lines = [
        HEADER,
        f"{compact}|A|331290.59|1163|631905.59|B,Q,N",
        f"{compact}|BRK/B|812345|1200|2030862.5|Q,N",
        f"{compact}|NVDA|{nvda_short}|215337|114436565.083463|B,Q,N",
    ]
    if with_tsla:
        lines.append(f"{compact}|TSLA|21000000|90000|50000000|B,Q,N")
    lines.append(str(len(lines) - 1))  # trailer: bare record count
    return "\r\n".join(lines) + "\r\n"


def url_for(compact: str) -> str:
    return f"{FINRA_REGSHO_URL}/CNMSshvol{compact}.txt"


class FakeTextClient:
    """Serves the published days; any other date answers like FINRA's CDN (403)."""

    def __init__(self, files: Mapping[str, str | Exception], *, missing_status: int = 403) -> None:
        self.files = dict(files)
        self.missing_status = missing_status
        self.calls: list[str] = []

    def get_text(self, url: str, *, params: Mapping[str, object] | None = None) -> str:
        self.calls.append(url)
        compact = url.rsplit("CNMSshvol", 1)[-1][:8]
        value = self.files.get(compact)
        if value is None:
            raise HttpClientError(
                f"request failed (HTTP {self.missing_status}): {url}", status=self.missing_status, url=url
            )
        if isinstance(value, Exception):
            raise value
        return value

    def days(self) -> list[str]:
        return [url.rsplit("CNMSshvol", 1)[-1][:8] for url in self.calls]


# 2026-12-09 is a Wednesday; 5/6 Dec are the weekend before it.
WEEK = {day: regsho_file(day) for day in ("20261209", "20261208", "20261207", "20261204", "20261203")}


class ParseRegshoFileTests(unittest.TestCase):
    def test_rows_and_ratio(self) -> None:
        rows = parse_regsho_file(regsho_file("20261208"))
        nvda = rows["NVDA"]
        self.assertEqual(nvda.date, "2026-12-08")
        self.assertAlmostEqual(nvda.short_volume, 36013379.042379)
        self.assertAlmostEqual(nvda.short_exempt_volume, 215337.0)
        self.assertAlmostEqual(nvda.total_volume, 114436565.083463)
        self.assertAlmostEqual(nvda.short_ratio, 36013379.042379 / 114436565.083463)
        self.assertAlmostEqual(nvda.short_ratio_pct, 31.4702, places=3)

    def test_markets_column(self) -> None:
        rows = parse_regsho_file(regsho_file("20261208"))
        self.assertEqual(rows["NVDA"].markets, "B,Q,N")
        self.assertEqual(rows["BRK/B"].markets, "Q,N")

    def test_trailer_line_is_not_a_symbol(self) -> None:
        rows = parse_regsho_file(regsho_file("20261208"))
        self.assertEqual(sorted(rows), ["A", "BRK/B", "NVDA", "TSLA"])

    def test_malformed_rows_are_skipped(self) -> None:
        text = "\n".join(
            [
                HEADER,
                "20261208|GOOD|10|0|40|Q",
                "2026-12-08|BADDATE|10|0|40|Q",
                "20261208|NOSHORT||0|40|Q",
                "20261208|NOTOTAL|10|0||Q",
                "20261208|NOMARKET|5||20",
                "",
            ]
        )
        rows = parse_regsho_file(text)
        self.assertEqual(sorted(rows), ["GOOD", "NOMARKET"])
        self.assertEqual(rows["NOMARKET"].markets, "")
        self.assertEqual(rows["NOMARKET"].short_exempt_volume, 0.0)
        self.assertAlmostEqual(rows["GOOD"].short_ratio, 0.25)

    def test_zero_volume_has_no_ratio(self) -> None:
        rows = parse_regsho_file(f"{HEADER}\n20261208|HALT|0|0|0|Q\n1\n")
        self.assertIsNone(rows["HALT"].short_ratio)
        self.assertIsNone(rows["HALT"].short_ratio_pct)

    def test_header_is_checked(self) -> None:
        for text in ("<html>Access Denied</html>", "Symbol|Date|ShortVolume|ShortExemptVolume|TotalVolume\nX|1|1|1|1"):
            with self.subTest(text=text):
                with self.assertRaises(ProviderParseError):
                    parse_regsho_file(text)

    def test_empty_and_rowless_files(self) -> None:
        for text in ("", "   \n", f"{HEADER}\n0\n"):
            with self.subTest(text=text):
                with self.assertRaises(ProviderParseError):
                    parse_regsho_file(text)


class GetShortVolumeTests(unittest.TestCase):
    def test_url_format_and_published_day(self) -> None:
        client = FakeTextClient(WEEK)
        row = FinraProvider(client).get_short_volume("nvda", day="2026-12-09")
        self.assertEqual(row.symbol, "NVDA")
        self.assertEqual(row.date, "2026-12-09")
        self.assertEqual(client.calls, ["https://cdn.finra.org/equity/regsho/daily/CNMSshvol20261209.txt"])

    def test_walks_back_when_today_is_not_published_yet(self) -> None:
        client = FakeTextClient({"20261208": WEEK["20261208"]})
        row = FinraProvider(client).get_short_volume("NVDA", day="2026-12-09")
        self.assertEqual(row.date, "2026-12-08")
        self.assertEqual(client.days(), ["20261209", "20261208"])

    def test_weekends_are_never_requested(self) -> None:
        # Monday's file is missing: the next candidate is Friday, not Sunday.
        client = FakeTextClient({"20261204": WEEK["20261204"]})
        row = FinraProvider(client).get_short_volume("NVDA", day="2026-12-07")
        self.assertEqual(row.date, "2026-12-04")
        self.assertEqual(client.days(), ["20261207", "20261204"])

    def test_starting_on_a_sunday(self) -> None:
        client = FakeTextClient(WEEK)
        row = FinraProvider(client).get_short_volume("NVDA", day="2026-12-06")
        self.assertEqual(row.date, "2026-12-04")
        self.assertEqual(client.days(), ["20261204"])

    def test_404_is_treated_like_403(self) -> None:
        client = FakeTextClient({"20261208": WEEK["20261208"]}, missing_status=404)
        self.assertEqual(FinraProvider(client).get_short_volume("NVDA", day="2026-12-09").date, "2026-12-08")

    def test_other_http_errors_propagate(self) -> None:
        client = FakeTextClient(
            {"20261209": HttpClientError("request failed (HTTP 500)", status=500), "20261208": WEEK["20261208"]}
        )
        with self.assertRaises(HttpClientError) as ctx:
            FinraProvider(client).get_short_volume("NVDA", day="2026-12-09")
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(client.days(), ["20261209"])

    def test_no_file_inside_the_lookback(self) -> None:
        client = FakeTextClient({"20261203": WEEK["20261203"]})
        with self.assertRaises(ProviderError):
            FinraProvider(client).get_short_volume("NVDA", day="2026-12-09", lookback_days=2)
        self.assertEqual(client.days(), ["20261209", "20261208", "20261207"])

    def test_unknown_ticker(self) -> None:
        with self.assertRaises(ProviderError) as ctx:
            FinraProvider(FakeTextClient(WEEK)).get_short_volume("NOPE", day="2026-12-09")
        self.assertIn("NOPE", str(ctx.exception))

    def test_class_share_dot_is_normalised_to_slash(self) -> None:
        row = FinraProvider(FakeTextClient(WEEK)).get_short_volume("brk.b", day="2026-12-09")
        self.assertEqual(row.symbol, "BRK/B")
        self.assertAlmostEqual(row.short_ratio, 812345 / 2030862.5)

    def test_invalid_arguments(self) -> None:
        provider = FinraProvider(FakeTextClient(WEEK))
        with self.assertRaises(ValueError):
            provider.get_short_volume("  ", day="2026-12-09")
        with self.assertRaises(ValueError):
            provider.get_short_volume("NVDA", day="12/09/2026")

    def test_each_day_is_downloaded_once(self) -> None:
        client = FakeTextClient(WEEK)
        provider = FinraProvider(client)
        provider.get_short_volume("NVDA", day="2026-12-09")
        provider.get_short_volume("TSLA", day="2026-12-09")
        provider.get_short_volume_history("A", days=2, day="2026-12-09")
        self.assertEqual(client.days(), ["20261209", "20261208"])


class HistoryAndBatchTests(unittest.TestCase):
    def test_history_is_newest_first_across_the_weekend(self) -> None:
        client = FakeTextClient(WEEK)
        rows = FinraProvider(client).get_short_volume_history("NVDA", days=4, day="2026-12-09")
        self.assertEqual([row.date for row in rows], ["2026-12-09", "2026-12-08", "2026-12-07", "2026-12-04"])
        self.assertEqual(client.days(), ["20261209", "20261208", "20261207", "20261204"])

    def test_history_stops_downloading_once_it_has_enough(self) -> None:
        client = FakeTextClient(WEEK)
        rows = FinraProvider(client).get_short_volume_history("NVDA", days=2, day="2026-12-09")
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(client.calls), 2)

    def test_history_downloads_are_bounded_when_nothing_is_published(self) -> None:
        client = FakeTextClient({})
        with self.assertRaises(ProviderError):
            FinraProvider(client).get_short_volume_history("NVDA", days=2, day="2026-12-09")
        # Window = 2*2+6 = 10 calendar days back: 8 weekdays, no more.
        self.assertEqual(len(client.calls), 8)
        self.assertEqual(client.days()[-1], "20261130")

    def test_history_skips_sessions_without_the_symbol(self) -> None:
        files = dict(WEEK)
        files["20261208"] = regsho_file("20261208", with_tsla=False)
        rows = FinraProvider(FakeTextClient(files)).get_short_volume_history("TSLA", days=3, day="2026-12-09")
        self.assertEqual([row.date for row in rows], ["2026-12-09", "2026-12-07"])

    def test_history_days_are_clamped_to_at_least_one(self) -> None:
        rows = FinraProvider(FakeTextClient(WEEK)).get_short_volume_history("NVDA", days=0, day="2026-12-09")
        self.assertEqual(len(rows), 1)

    def test_get_many_uses_one_download(self) -> None:
        client = FakeTextClient(WEEK)
        rows = FinraProvider(client).get_many(["nvda", "BRK.B", "NOPE", " tsla "], day="2026-12-09")
        self.assertEqual(sorted(rows), ["BRK/B", "NVDA", "TSLA"])
        self.assertEqual(rows["TSLA"].short_ratio_pct, 42.0)
        self.assertEqual(len(client.calls), 1)

    def test_get_many_walks_back_and_validates(self) -> None:
        client = FakeTextClient({"20261204": WEEK["20261204"]})
        provider = FinraProvider(client)
        self.assertEqual(provider.get_many(["NVDA"], day="2026-12-07")["NVDA"].date, "2026-12-04")
        with self.assertRaises(ValueError):
            provider.get_many(["NVDA"], day="yesterday")
        with self.assertRaises(ProviderError):
            FinraProvider(FakeTextClient({})).get_many(["NVDA"], day="2026-12-09")


if __name__ == "__main__":
    unittest.main()

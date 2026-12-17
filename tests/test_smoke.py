"""Offline tests for the live-smoke harness (digital_oracle/smoke.py).

Nothing here touches the network: the judging, classification, summary and
exit-code logic is exercised with fake checks, and the real check list is only
built, never run.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle import smoke
from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderError, ProviderParseError
from digital_oracle.smoke import (
    FAIL,
    GEO_BLOCKED,
    PASS,
    RATE_LIMITED,
    SCHEMA_DRIFT,
    SKIPPED,
    STALE,
    UNREACHABLE,
    Check,
    Fresh,
    Hollow,
    Outcome,
    classify,
    judge,
    normalize_date,
    summarize,
)

TODAY = date(2026, 12, 9)
REAL_JUDGE = smoke.judge


def http_error(code: int) -> HTTPError:
    return HTTPError("https://example.test/data", code, "status", None, None)  # type: ignore[arg-type]


def raising(exc: BaseException):
    def run():
        raise exc

    return run


def returning(value):
    return lambda: value


def run_pinned(checks: list[Check], *, quiet: bool = True) -> list[Outcome]:
    """``run_checks`` with the freshness clock pinned to ``TODAY``."""
    with mock.patch.object(smoke, "judge", lambda result: REAL_JUDGE(result, today=TODAY)):
        return smoke.run_checks(checks, quiet=quiet)


def smoke_args(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    smoke.add_arguments(parser)
    return parser.parse_args(list(argv))


def run_cli(checks: list[Check], *argv: str, parser: argparse.ArgumentParser | None = None) -> tuple[int, str]:
    stdout = io.StringIO()
    with mock.patch.object(smoke, "build_checks", return_value=checks), contextlib.redirect_stdout(stdout):
        code = smoke.run(smoke_args(*argv), parser)
    return code, stdout.getvalue()


class JudgeTests(unittest.TestCase):
    def test_plain_string_passes_unchanged(self) -> None:
        self.assertEqual(judge("5 events", today=TODAY), (PASS, "5 events", None))

    def test_fresh_data_passes_with_a_date_suffix(self) -> None:
        status, detail, as_of = judge(Fresh("VIX 18.2", "2026-12-08", 5), today=TODAY)
        self.assertEqual((status, as_of), (PASS, "2026-12-08"))
        self.assertEqual(detail, "VIX 18.2 [data 2026-12-08]")

    def test_age_equal_to_the_budget_still_passes(self) -> None:
        self.assertEqual(judge(Fresh("x", "2026-12-04", 5), today=TODAY)[0], PASS)
        self.assertEqual(judge(Fresh("x", "2026-12-09", 0), today=TODAY)[0], PASS)

    def test_data_past_its_budget_is_stale(self) -> None:
        status, detail, as_of = judge(Fresh("TGA $886B", "2026-12-01", 5), today=TODAY)
        self.assertEqual(status, STALE)
        self.assertEqual(detail, "TGA $886B [data 2026-12-01 is 8d old, budget 5d]")
        self.assertEqual(as_of, "2026-12-01")

    def test_budget_is_per_source(self) -> None:
        self.assertEqual(judge(Fresh("monthly", "2026-11-01", 50), today=TODAY)[0], PASS)
        self.assertEqual(judge(Fresh("daily", "2026-11-01", 6), today=TODAY)[0], STALE)

    def test_unusable_date_is_schema_drift(self) -> None:
        status, detail, as_of = judge(Fresh("rows 12", "yesterday", 5), today=TODAY)
        self.assertEqual(status, SCHEMA_DRIFT)
        self.assertEqual(detail, "rows 12 [no usable data date: 'yesterday']")
        self.assertEqual(as_of, "yesterday")

    def test_missing_date_is_schema_drift(self) -> None:
        status, detail, as_of = judge(Fresh("rows 12", None, 5), today=TODAY)
        self.assertEqual(status, SCHEMA_DRIFT)
        self.assertIn("no usable data date: None", detail)
        self.assertIsNone(as_of)

    def test_timestamps_and_us_dates_are_normalized(self) -> None:
        self.assertEqual(
            judge(Fresh("x", "2026-12-08T21:15:00+00:00", 5), today=TODAY),
            (PASS, "x [data 2026-12-08]", "2026-12-08"),
        )
        self.assertEqual(
            judge(Fresh("curve", "12/08/2026", 5), today=TODAY),
            (PASS, "curve [data 2026-12-08]", "2026-12-08"),
        )
        self.assertEqual(judge(Fresh("curve", "11/01/2026", 5), today=TODAY)[0], STALE)

    def test_future_dated_data_is_not_stale(self) -> None:
        self.assertEqual(judge(Fresh("x", "2026-12-10", 0), today=TODAY)[0], PASS)

    def test_default_clock_is_today(self) -> None:
        self.assertEqual(judge(Fresh("x", "2001-01-01", 30))[0], STALE)


class DateHelperTests(unittest.TestCase):
    def test_normalize_date(self) -> None:
        cases = {
            "2026-12-08": "2026-12-08",
            "2026-12-08T21:15:00Z": "2026-12-08",
            "2026-12-08 21:15:00": "2026-12-08",
            "  2026-12-08  ": "2026-12-08",
            "12/08/2026": "2026-12-08",
            "1/5/2026": "2026-01-05",
            "2026-13-40": None,
            "08/12": None,
            "Dec 8, 2026": None,
            "": None,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_date(raw), expected)

    def test_normalize_date_rejects_non_strings(self) -> None:
        for raw in (None, 20261208, 1765238400.0, date(2026, 12, 8), ["2026-12-08"]):
            with self.subTest(raw=raw):
                self.assertIsNone(normalize_date(raw))

    def test_data_age_days(self) -> None:
        self.assertEqual(smoke.data_age_days("2026-12-09", today=TODAY), 0)
        self.assertEqual(smoke.data_age_days("2026-12-01", today=TODAY), 8)
        self.assertEqual(smoke.data_age_days("12/01/2026", today=TODAY), 8)
        self.assertEqual(smoke.data_age_days("2026-12-11", today=TODAY), -2)
        self.assertIsNone(smoke.data_age_days("garbage", today=TODAY))
        self.assertIsNone(smoke.data_age_days(None, today=TODAY))

    def test_need(self) -> None:
        smoke.need(True, "unused")
        smoke.need([1], "unused")
        for falsy in (False, None, 0, [], ""):
            with self.subTest(value=falsy):
                with self.assertRaises(Hollow) as caught:
                    smoke.need(falsy, "no rows returned")
                self.assertEqual(str(caught.exception), "no rows returned")


class ClassifyTests(unittest.TestCase):
    def test_hollow_and_parse_errors_are_schema_drift(self) -> None:
        self.assertEqual(classify(Hollow("every price field empty")), SCHEMA_DRIFT)
        self.assertEqual(classify(ProviderParseError("expected a list")), SCHEMA_DRIFT)

    def test_429_is_rate_limited(self) -> None:
        self.assertEqual(classify(http_error(429)), RATE_LIMITED)
        self.assertEqual(classify(HttpClientError("request failed", status=429, url="u")), RATE_LIMITED)

    def test_throttle_wording_is_rate_limited(self) -> None:
        for message in ("CAPTCHA required", "API rate limit exceeded", "Too Many Requests"):
            with self.subTest(message=message):
                self.assertEqual(classify(RuntimeError(message)), RATE_LIMITED)

    def test_401_403_451_are_geo_blocked(self) -> None:
        for code in (401, 403, 451):
            with self.subTest(code=code):
                self.assertEqual(classify(http_error(code)), GEO_BLOCKED)
                self.assertEqual(classify(HttpClientError("request failed", status=code, url="u")), GEO_BLOCKED)

    def test_bot_wall_wording_is_geo_blocked(self) -> None:
        self.assertEqual(classify(ProviderError("CME blocks automated clients")), GEO_BLOCKED)

    def test_import_error_is_skipped(self) -> None:
        self.assertEqual(classify(ImportError("No module named 'yfinance'")), SKIPPED)
        self.assertEqual(classify(ModuleNotFoundError("yfinance")), SKIPPED)

    def test_everything_else_fails(self) -> None:
        for exc in (
            http_error(500), http_error(404), ValueError("bad"), KeyError("field"), RuntimeError("boom"),
            ProviderError("upstream broke"), HttpClientError("invalid json payload: https://x", url="u"),
            HttpClientError("request failed (HTTP 500 Internal Server Error): https://x", status=500, url="u"),
            http_error(501), http_error(400), http_error(410),
            FileNotFoundError("no such file"),
        ):
            with self.subTest(exc=type(exc).__name__):
                self.assertEqual(classify(exc), FAIL)

    def test_gateway_errors_are_unreachable(self) -> None:
        """502 / 503 / 504: the proxy answered, the origin did not. That is the runner's network."""
        self.assertEqual(smoke.GATEWAY_STATUSES, {502, 503, 504})
        eastmoney = HttpClientError(
            "request failed (HTTP 502 Bad Gateway): "
            "https://push2.eastmoney.com/api/qt/clist/get?fid=f62&po=1&pz=10",
            status=502, url="u",
        )  # eastmoney.list_sector_fund_flow on a GitHub-hosted runner, 2026-12-09
        self.assertEqual(classify(eastmoney), UNREACHABLE)
        for code in (502, 503, 504):
            with self.subTest(code=code):
                self.assertEqual(classify(http_error(code)), UNREACHABLE)
                self.assertEqual(classify(HttpClientError("request failed", status=code, url="u")), UNREACHABLE)

    def test_gateway_errors_are_found_through_the_exception_chain(self) -> None:
        try:
            try:
                raise http_error(502)
            except HTTPError as inner:
                raise ProviderError("Eastmoney sector flow failed") from inner
        except ProviderError as outer:
            self.assertEqual(classify(outer), UNREACHABLE)

    def test_throttling_and_drift_still_win_over_a_gateway_status(self) -> None:
        self.assertEqual(classify(HttpClientError("rate limit exceeded", status=503, url="u")), RATE_LIMITED)
        try:
            try:
                raise http_error(502)
            except HTTPError as inner:
                raise ProviderParseError("HTML error page instead of JSON") from inner
        except ProviderParseError as outer:
            self.assertEqual(classify(outer), SCHEMA_DRIFT)

    def test_no_http_answer_at_all_is_unreachable(self) -> None:
        """Timeouts, resets and DNS failures say where the smoke ran, not what broke."""
        fred = HttpClientError(
            "request failed (TimeoutError: The read operation timed out): "
            "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10",
            url="u",
        )  # verbatim from the first GitHub-hosted run
        for exc in (
            fred, TimeoutError("timed out"), URLError("dns"), ConnectionResetError("reset by peer"),
            ConnectionRefusedError("refused"), socket.gaierror("Name or service not known"),
            smoke.CheckTimeout("no result after 45s"),
        ):
            with self.subTest(exc=type(exc).__name__):
                self.assertEqual(classify(exc), UNREACHABLE)

    def test_unreachable_is_found_through_the_exception_chain(self) -> None:
        try:
            try:
                raise TimeoutError("The read operation timed out")
            except TimeoutError as inner:
                raise ProviderError("FRED did not answer") from inner
        except ProviderError as outer:
            self.assertEqual(classify(outer), UNREACHABLE)

    def test_an_http_status_always_wins_over_unreachable(self) -> None:
        for code, expected in ((403, GEO_BLOCKED), (429, RATE_LIMITED), (500, FAIL)):
            try:
                try:
                    raise http_error(code)
                except HTTPError as inner:
                    raise TimeoutError("timed out while retrying") from inner
            except TimeoutError as outer:
                with self.subTest(code=code):
                    self.assertEqual(classify(outer), expected)

    def test_upstream_unavailable_carries_its_own_status(self) -> None:
        for status in (UNREACHABLE, GEO_BLOCKED, RATE_LIMITED):
            self.assertEqual(classify(smoke.UpstreamUnavailable("starved", status)), status)

    def test_network_status_of_error_text(self) -> None:
        cases = {
            "HttpClientError: request failed (TimeoutError: The read operation timed out): https://fred": UNREACHABLE,
            "TimeoutError: signal did not finish in 75s": UNREACHABLE,
            "HttpClientError: request failed (URLError: [Errno -2] Name or service not known): https://x": UNREACHABLE,
            "HttpClientError: request failed (HTTP 403 Forbidden): https://x": GEO_BLOCKED,
            "ProviderError: CME blocks automated clients": GEO_BLOCKED,
            "HttpClientError: request failed (HTTP 429 Too Many Requests): https://x": RATE_LIMITED,
            "RuntimeError: CAPTCHA page returned": RATE_LIMITED,
            "HttpClientError: request failed (HTTP 502 Bad Gateway): https://push2.eastmoney.com/x": UNREACHABLE,
            "HttpClientError: request failed (HTTP 503 Service Unavailable): https://x": UNREACHABLE,
            "HttpClientError: request failed (HTTP 504 Gateway Timeout): https://x": UNREACHABLE,
            "HttpClientError: request failed (HTTP 500 Internal Server Error): https://x": None,
            "HttpClientError: request failed (HTTP 404 Not Found): https://x": None,
            "ProviderParseError: expected a list": None,
            "KeyError: 'observations'": None,
        }
        for message, expected in cases.items():
            with self.subTest(message=message):
                self.assertEqual(smoke.network_status_of(message), expected)

    def test_network_status_of_names_a_dropped_connection(self) -> None:
        for message in (
            "HttpClientError: request failed (RemoteDisconnected: Remote end closed connection without response): https://x",
            "RemoteDisconnected: peer hung up",
            "HttpClientError: request failed (ConnectionResetError: [Errno 104] Connection reset by peer): https://x",
            "ConnectionResetError: [Errno 104]",
        ):
            with self.subTest(message=message):
                self.assertEqual(smoke.network_status_of(message), UNREACHABLE)

    #: Verbatim from the nightly run of 2026-12-16 (GitHub-hosted runner), where
    #: all three were reported FAIL: the provider had caught every host's or
    #: product's failure and raised one ProviderError that only lists them.
    NIGHTLY_2026_12_16 = (
        "every Eastmoney host failed — https://push2his.eastmoney.com: HttpClientError: request failed "
        "(RemoteDisconnected: Remote end closed connection without response): "
        "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get; "
        "https://push2delay.eastmoney.com: HttpClientError: request failed (HTTP 502 Bad Gateway): "
        "https://push2delay.eastmoney.com/api/qt/stock/fflow/daykline/get",
        "every Eastmoney host failed — https://push2.eastmoney.com: HttpClientError: request failed "
        "(HTTP 502 Bad Gateway): https://push2.eastmoney.com/api/qt/clist/get?fid=f62&po=1&pz=5; "
        "https://push2delay.eastmoney.com: HttpClientError: request failed (HTTP 502 Bad Gateway): "
        "https://push2delay.eastmoney.com/api/qt/clist/get?fid=f62&po=1&pz=5",
        "no China futures quote available (I: HttpClientError: request failed (HTTP 502 Bad Gateway): "
        "https://push2delay.eastmoney.com/api/qt/stock/get?secid=114.im&fltt=2&invt=2&fields=f43%2Cf44; "
        "EC: HttpClientError: request failed (HTTP 502 Bad Gateway): "
        "https://push2delay.eastmoney.com/api/qt/stock/get?secid=142.ecm&fltt=2&invt=2&fields=f43%2Cf44)",
    )

    def test_provider_error_listing_only_network_failures_is_unreachable(self) -> None:
        """A ProviderError with no cause attached: the 502 / dropped connection survives as text."""
        for message in self.NIGHTLY_2026_12_16:
            with self.subTest(message=message[:60]):
                error = ProviderError(message)
                self.assertIsNone(error.__cause__)
                self.assertIsNone(smoke._http_status(error))
                self.assertEqual(classify(error), UNREACHABLE)
        for wording in (
            "HTTP 502 Bad Gateway", "HTTP 503 Service Unavailable", "HTTP 504 Gateway Timeout",
            "RemoteDisconnected: Remote end closed connection without response",
            "ConnectionResetError: [Errno 104] Connection reset by peer",
            "TimeoutError: The read operation timed out",
        ):
            with self.subTest(wording=wording):
                error = ProviderError(f"every host failed — a: HttpClientError: request failed ({wording}): https://a/x")
                self.assertEqual(classify(error), UNREACHABLE)

    def test_provider_error_wrapping_a_network_failure_as_its_cause_is_unreachable(self) -> None:
        for inner in (
            HttpClientError("request failed (HTTP 502 Bad Gateway): https://x", status=502, url="u"),
            HttpClientError("request failed (RemoteDisconnected: Remote end closed connection without response): https://x", url="u"),
            ConnectionResetError(104, "Connection reset by peer"),
        ):
            with self.subTest(inner=str(inner)[:50]):
                try:
                    raise ProviderError("upstream did not answer") from inner
                except ProviderError as outer:
                    self.assertEqual(classify(outer), UNREACHABLE)

    def test_provider_error_listing_a_real_fault_still_fails(self) -> None:
        network = "a: HttpClientError: request failed (HTTP 502 Bad Gateway): https://a/x"
        for other in (
            "b: ProviderError: Eastmoney returned no data — the code may be delisted",
            "b: responded 200 but carried no rows",
            "b: HttpClientError: request failed (HTTP 500 Internal Server Error): https://b/x",
            "b: HttpClientError: request failed (HTTP 404 Not Found): https://b/x",
            "b: KeyError: 'klines'",
        ):
            with self.subTest(other=other):
                self.assertEqual(classify(ProviderError(f"every host failed — {network}; {other}")), FAIL)
        # Only a provider's own report is read this way, never an arbitrary exception's text.
        self.assertEqual(classify(RuntimeError(f"every host failed — {network}")), FAIL)
        self.assertEqual(classify(ValueError("HTTP 502 is not a price")), FAIL)

    def test_provider_error_listing_blocks_and_throttles_takes_the_worst(self) -> None:
        blocked = "a: HttpClientError: request failed (HTTP 403 Forbidden): https://a/x"
        gateway = "b: HttpClientError: request failed (HTTP 502 Bad Gateway): https://b/x"
        self.assertEqual(classify(ProviderError(f"every venue failed — {blocked}; {gateway}")), GEO_BLOCKED)
        self.assertEqual(classify(ProviderError(f"every venue failed — {blocked}")), GEO_BLOCKED)

    def test_eastmoney_with_its_preferred_host_unreachable_is_unreachable(self) -> None:
        """The delay host answers "no data" for paths it does not carry; that must not read as a fault."""
        from digital_oracle.providers.eastmoney import EastmoneyFundFlowQuery, EastmoneyProvider

        class Client:
            def __init__(self, dead: str) -> None:
                self.dead = dead

            def get_json(self, url: str, *, params: object = None) -> object:
                if self.dead in url:
                    raise HttpClientError(
                        f"request failed (RemoteDisconnected: Remote end closed connection without response): {url}",
                        url=url,
                    )
                return {"rc": 100, "data": None}

        query = EastmoneyFundFlowQuery(symbol="600519", limit=5)
        with self.assertRaises(ProviderError) as caught:
            EastmoneyProvider(Client("push2his.eastmoney.com")).get_fund_flow(query)
        self.assertIsInstance(caught.exception.__cause__, HttpClientError)
        self.assertEqual(classify(caught.exception), UNREACHABLE)
        # The other way round the preferred host did answer, with nothing: not the network's doing.
        with self.assertRaises(ProviderError) as caught:
            EastmoneyProvider(Client("push2delay.eastmoney.com")).get_fund_flow(query)
        self.assertIn("returned no data", str(caught.exception.__cause__))
        self.assertEqual(classify(caught.exception), FAIL)

    def test_china_futures_with_every_host_down_is_unreachable(self) -> None:
        from digital_oracle.providers.china_futures import ChinaFuturesProvider

        class Client:
            def get_json(self, url: str, *, params: object = None) -> object:
                raise HttpClientError(f"request failed (HTTP 502 Bad Gateway): {url}", status=502, url=url)

        with self.assertRaises(ProviderError) as caught:
            ChinaFuturesProvider(Client()).get_quotes()
        self.assertIsNone(smoke._http_status(caught.exception))
        self.assertEqual(classify(caught.exception), UNREACHABLE)

    def test_status_is_found_through_the_exception_chain(self) -> None:
        try:
            try:
                raise http_error(403)
            except HTTPError as inner:
                raise ProviderError("request failed") from inner
        except ProviderError as outer:
            self.assertEqual(smoke._http_status(outer), 403)
            self.assertEqual(classify(outer), GEO_BLOCKED)

    def test_status_is_found_through_implicit_context(self) -> None:
        try:
            try:
                raise http_error(429)
            except HTTPError:
                raise RuntimeError("wrapped")
        except RuntimeError as outer:
            self.assertEqual(classify(outer), RATE_LIMITED)

    def test_no_status_and_cyclic_chains(self) -> None:
        self.assertIsNone(smoke._http_status(RuntimeError("plain")))
        first, second = RuntimeError("a"), RuntimeError("b")
        first.__cause__, second.__cause__ = second, first
        self.assertIsNone(smoke._http_status(first))
        self.assertEqual(classify(first), FAIL)

    def test_schema_drift_wins_over_an_http_status(self) -> None:
        try:
            try:
                raise http_error(403)
            except HTTPError as inner:
                raise ProviderParseError("HTML instead of JSON") from inner
        except ProviderParseError as outer:
            self.assertEqual(classify(outer), SCHEMA_DRIFT)

    def test_fallback_exerciser_fails_like_a_bot_wall(self) -> None:
        client = smoke._AlwaysForbidden()
        for call in (client.get_text, client.get_json):
            with self.assertRaises(HttpClientError) as caught:
                call("https://example.test/x")
            self.assertEqual(classify(caught.exception), GEO_BLOCKED)


class RunChecksTests(unittest.TestCase):
    def test_statuses_for_every_kind_of_result(self) -> None:
        checks = [
            Check("alpha", "plain", returning("5 rows")),
            Check("alpha", "fresh", returning(Fresh("level 18.2", "2026-12-08", 5))),
            Check("beta", "stale", returning(Fresh("level 3.1", "2026-11-01", 5))),
            Check("beta", "undated", returning(Fresh("level 3.1", None, 5))),
            Check("gamma", "hollow", raising(Hollow("no rows"))),
            Check("gamma", "throttled", raising(http_error(429))),
            Check("delta", "blocked", raising(http_error(403))),
            Check("delta", "optional", raising(ImportError("No module named 'yfinance'"))),
            Check("delta", "broken", raising(RuntimeError("boom"))),
        ]
        outcomes = run_pinned(checks)
        self.assertEqual(
            [(o.provider, o.method, o.status) for o in outcomes],
            [
                ("alpha", "plain", PASS), ("alpha", "fresh", PASS), ("beta", "stale", STALE),
                ("beta", "undated", SCHEMA_DRIFT), ("gamma", "hollow", SCHEMA_DRIFT),
                ("gamma", "throttled", RATE_LIMITED), ("delta", "blocked", GEO_BLOCKED),
                ("delta", "optional", SKIPPED), ("delta", "broken", FAIL),
            ],
        )
        self.assertEqual([o.as_of for o in outcomes[:4]], [None, "2026-12-08", "2026-11-01", None])
        self.assertEqual(outcomes[1].detail, "level 18.2 [data 2026-12-08]")
        self.assertIn("is 38d old, budget 5d", outcomes[2].detail)
        self.assertEqual(outcomes[4].detail, "Hollow: no rows")
        self.assertTrue(outcomes[5].detail.startswith("HTTP 429 — HTTPError:"))
        self.assertTrue(outcomes[6].detail.startswith("HTTP 403 — "))
        self.assertEqual(outcomes[8].detail, "RuntimeError: boom")
        self.assertTrue(all(o.seconds >= 0 for o in outcomes))
        self.assertTrue(all(o.as_of is None for o in outcomes[4:]))

    def test_one_failure_never_stops_the_run(self) -> None:
        outcomes = run_pinned([Check("a", "x", raising(RuntimeError("boom"))), Check("b", "y", returning("ok"))])
        self.assertEqual([o.status for o in outcomes], [FAIL, PASS])

    def test_detail_is_single_line_and_capped(self) -> None:
        outcomes = run_pinned([
            Check("a", "long", returning("word " * 100)),
            Check("a", "multiline", raising(RuntimeError("line one\n\n   line two\ttabbed"))),
        ])
        self.assertEqual(len(outcomes[0].detail), 190)
        self.assertNotIn("  ", outcomes[0].detail)
        self.assertEqual(outcomes[1].detail, "RuntimeError: line one line two tabbed")

    def test_quiet_prints_nothing_and_verbose_prints_one_line_per_check(self) -> None:
        checks = [Check("alpha", "plain", returning("5 rows")), Check("beta", "broken", raising(RuntimeError("boom")))]
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            run_pinned(checks, quiet=True)
        self.assertEqual(stdout.getvalue(), "")
        with contextlib.redirect_stdout(stdout):
            run_pinned(checks, quiet=False)
        lines = stdout.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r"^  PASS\s+alpha\s+plain\s+\d+\.\ds  5 rows$")
        self.assertRegex(lines[1], r"^  FAIL\s+beta\s+broken\s+\d+\.\ds  RuntimeError: boom$")

    def test_no_checks(self) -> None:
        self.assertEqual(smoke.run_checks([], quiet=True), [])

    def test_unpinned_run_uses_the_real_clock(self) -> None:
        outcomes = smoke.run_checks(
            [Check("a", "ancient", returning(Fresh("x", "2001-01-01", 30))), Check("a", "plain", returning("ok"))],
            quiet=True,
        )
        self.assertEqual([o.status for o in outcomes], [STALE, PASS])


class SummarizeTests(unittest.TestCase):
    def outcome(self, provider: str, status: str, as_of: str | None = None) -> Outcome:
        return Outcome(provider, "method", status, "detail", 0.1, as_of)

    def test_one_row_per_provider_in_first_seen_order(self) -> None:
        rows = summarize([
            self.outcome("fred", PASS, "2026-12-08"),
            self.outcome("cboe", PASS, "2026-12-07"),
            self.outcome("fred", STALE, "2026-11-01"),
            self.outcome("fred", PASS, "2026-12-05"),
        ])
        self.assertEqual([row["provider"] for row in rows], ["fred", "cboe"])
        self.assertEqual(
            rows[0],
            {"provider": "fred", "status": STALE, "passed": 2, "checks": 3,
             "latest_data": "2026-12-08", "oldest_data": "2026-11-01"},
        )
        self.assertEqual(rows[1]["status"], PASS)
        self.assertEqual((rows[1]["passed"], rows[1]["checks"]), (1, 1))

    def test_provider_status_is_its_worst_check(self) -> None:
        # What breaks the code or the feed outranks what only describes the network.
        ranked = [FAIL, SCHEMA_DRIFT, STALE, GEO_BLOCKED, UNREACHABLE, RATE_LIMITED, SKIPPED, PASS]
        self.assertEqual(smoke.SEVERITY, ranked)
        for index, worse in enumerate(ranked):
            for better in ranked[index:]:
                with self.subTest(worse=worse, better=better):
                    rows = summarize([self.outcome("p", better), self.outcome("p", worse), self.outcome("p", PASS)])
                    self.assertEqual(rows[0]["status"], worse)

    def test_undated_provider_has_no_data_dates(self) -> None:
        rows = summarize([self.outcome("web", PASS), self.outcome("web", FAIL)])
        self.assertIsNone(rows[0]["latest_data"])
        self.assertIsNone(rows[0]["oldest_data"])
        self.assertEqual(rows[0]["passed"], 1)

    def test_empty(self) -> None:
        self.assertEqual(summarize([]), [])

    def test_rows_are_json_serializable(self) -> None:
        rows = summarize([self.outcome("fred", PASS, "2026-12-08")])
        self.assertEqual(json.loads(json.dumps(rows)), rows)


class BuildChecksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        offline = AssertionError("build_checks must not touch the network")
        with mock.patch("urllib.request.urlopen", side_effect=offline), \
                mock.patch("socket.create_connection", side_effect=offline):
            cls.checks = smoke.build_checks()
        cls.providers = list(dict.fromkeys(check.provider for check in cls.checks))

    def test_covers_at_least_26_providers(self) -> None:
        self.assertGreaterEqual(len(self.providers), 26)

    def test_new_v12_sources_are_all_probed(self) -> None:
        for name in ("fred", "cboe", "nyfed", "fiscal_data", "hyperliquid", "defillama", "gpu_spot",
                     "china_macro", "finra", "fed_funds"):
            with self.subTest(provider=name):
                self.assertIn(name, self.providers)

    def test_v2_real_world_price_sources_are_all_probed(self) -> None:
        methods: dict[str, list[str]] = {}
        for check in self.checks:
            methods.setdefault(check.provider, []).append(check.method)
        expected = {
            "openrouter": ["get_token_prices"],
            "gpu_cloud": ["list_gpus", "get_quotes"],
            "crypto_oi": ["okx.get_venue(BTC)", "bybit.get_venue(BTC)", "binance.get_venue(BTC)", "get_many"],
            "defi_yields": ["get_stablecoin_lending_rates"],
            "btc_mining": ["get_hashrate", "get_difficulty_adjustment", "get_fees"],
            "sge_gold": ["get_quote", "get_premium"],
            "china_futures": ["get_quotes"],
            "real_assets": [f"get_series({symbol})" for symbol in ("TTF=F", "BDRY", "SRUUF", "U-UN.TO", "^SKEW")],
            "zillow": ["get_rent_index", "get_home_value_index"],
            "forecast_crowd": ["search_manifold", "search_metaculus"],
        }
        for provider, names in expected.items():
            with self.subTest(provider=provider):
                self.assertEqual(methods.get(provider), names)
        self.assertEqual(methods["snapshots"], ["snapshot(recession)", "snapshot(energy_shipping)"])
        self.assertGreaterEqual(len(self.providers), 36)

    def test_each_exchange_is_probed_alone_and_expected_to_be_fenced_somewhere(self) -> None:
        """No network reaches OKX, Bybit and Binance at once, so each venue is its own tolerated check."""
        self.assertEqual(
            smoke.EXPECTED_PARTIAL,
            {("crypto_oi", "okx.get_venue(BTC)"), ("crypto_oi", "bybit.get_venue(BTC)"),
             ("crypto_oi", "binance.get_venue(BTC)")},
        )
        names = {(check.provider, check.method) for check in self.checks}
        self.assertTrue(smoke.EXPECTED_PARTIAL <= names)
        self.assertIn(("crypto_oi", "get_many"), names)
        self.assertNotIn(("crypto_oi", "get_many"), smoke.EXPECTED_PARTIAL, "the aggregate must really pass")

    def test_original_sources_are_still_probed(self) -> None:
        for name in ("polymarket", "kalshi", "cftc", "cme_fedwatch", "coingecko", "deribit", "eastmoney", "edgar",
                     "fear_greed", "yahoo", "stooq", "yfinance", "treasury", "worldbank", "bis", "web"):
            with self.subTest(provider=name):
                self.assertIn(name, self.providers)

    def test_every_check_is_a_named_callable(self) -> None:
        self.assertGreaterEqual(len(self.checks), 60)
        for check in self.checks:
            with self.subTest(check=f"{check.provider}.{check.method}"):
                self.assertIsInstance(check, Check)
                self.assertTrue(callable(check.run))
                self.assertRegex(check.provider, r"^[a-z0-9_]+$")
                self.assertTrue(check.method.strip())
                self.assertLessEqual(len(check.provider), 14)  # fits the table column

    def test_check_names_are_unique(self) -> None:
        names = [(check.provider, check.method) for check in self.checks]
        self.assertEqual(len(names), len(set(names)))

    def test_expected_blocked_providers_are_still_probed(self) -> None:
        self.assertEqual(smoke.EXPECTED_BLOCKED, {"cme_fedwatch"})
        self.assertTrue(smoke.EXPECTED_BLOCKED <= set(self.providers))

    def test_cards_layer_is_probed_end_to_end(self) -> None:
        self.assertIn("snapshots", self.providers)

    def test_building_twice_gives_the_same_list(self) -> None:
        again = smoke.build_checks()
        self.assertEqual([(c.provider, c.method) for c in again], [(c.provider, c.method) for c in self.checks])


class RunExitCodeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.passing = [
            Check("fred", "get_series", returning(Fresh("DGS10 4.1", "2999-01-01", 5))),
            Check("fred", "list_series", returning("42 series")),
            Check("cboe", "get_index_history", returning("VIX 18")),
        ]
        self.stale = Check("nyfed", "get_reverse_repo", returning(Fresh("RRP $2B", "2001-01-01", 5)))
        self.fedwatch_blocked = Check("cme_fedwatch", "get_probabilities", raising(http_error(403)))

    def test_all_passing(self) -> None:
        for flags in ((), ("--strict",)):
            with self.subTest(flags=flags):
                code, output = run_cli(self.passing, *flags)
                self.assertEqual(code, 0)
                self.assertIn("digital-oracle live smoke test — 3 checks", output)
                self.assertIn("Provider summary", output)
                self.assertIn("2/2 checks passed  data 2999-01-01", output)
                self.assertIn("Totals: 2 providers (2 fully PASS); PASS=3", output)

    def test_stale_fails_strict_only(self) -> None:
        checks = [*self.passing, self.stale]
        code, output = run_cli(checks)
        self.assertEqual(code, 0)
        self.assertIn("STALE=1", output)
        self.assertIn("3 providers (2 fully PASS)", output)
        self.assertEqual(run_cli(checks, "--strict")[0], 1)

    def test_expected_block_does_not_fail_strict(self) -> None:
        code, output = run_cli([*self.passing, self.fedwatch_blocked], "--strict")
        self.assertEqual(code, 0)
        self.assertRegex(output, r"GEO-BLOCKED\s+cme_fedwatch\s+0/1 checks passed")

    def test_unexpected_block_fails_strict(self) -> None:
        blocked = Check("kalshi", "list_markets", raising(http_error(403)))
        self.assertEqual(run_cli([*self.passing, blocked], "--strict")[0], 1)
        self.assertEqual(run_cli([*self.passing, blocked])[0], 0)

    def test_expected_blocked_provider_failing_another_way_fails_strict(self) -> None:
        for exc in (RuntimeError("boom"), http_error(429), Hollow("empty")):
            with self.subTest(exc=type(exc).__name__):
                broken = Check("cme_fedwatch", "get_probabilities", raising(exc))
                self.assertEqual(run_cli([*self.passing, broken], "--strict")[0], 1)

    def test_every_bad_status_fails_strict(self) -> None:
        bad = {
            FAIL: raising(RuntimeError("boom")),
            SCHEMA_DRIFT: raising(Hollow("empty")),
            RATE_LIMITED: raising(http_error(429)),
            GEO_BLOCKED: raising(http_error(451)),
            STALE: returning(Fresh("x", "2001-01-01", 1)),
        }
        for status, run in bad.items():
            with self.subTest(status=status):
                code, output = run_cli([*self.passing, Check("extra", "method", run)], "--strict")
                self.assertEqual(code, 1)
                self.assertIn(f"{status}=1", output)

    def test_skipped_optional_dependency_does_not_fail_strict(self) -> None:
        skipped = Check("yfinance", "get_chain", raising(ImportError("No module named 'yfinance'")))
        code, output = run_cli([*self.passing, skipped], "--strict")
        self.assertEqual(code, 0)
        self.assertIn("SKIPPED=1", output)

    def test_only_filters_by_provider(self) -> None:
        checks = [*self.passing, self.stale]
        code, output = run_cli(checks, "--only", "cboe", "--strict")
        self.assertEqual(code, 0)
        self.assertIn("1 checks", output)
        self.assertNotIn("nyfed", output)
        self.assertNotIn("fred", output)

    def test_only_is_repeatable_comma_separated_and_case_insensitive(self) -> None:
        checks = [*self.passing, self.stale]
        for flags in (("--only", "cboe", "--only", "nyfed"), ("--only", "CBOE, nyfed"), ("--only", "cboe,,nyfed")):
            with self.subTest(flags=flags):
                code, output = run_cli(checks, *flags, "--strict")
                self.assertEqual(code, 1)  # the stale nyfed check was selected
                self.assertIn("2 checks", output)

    def test_only_with_no_match_is_a_usage_error(self) -> None:
        with self.assertRaises(SystemExit) as caught:
            run_cli(self.passing, "--only", "bloomberg")
        self.assertIn("no checks match --only ['bloomberg']", str(caught.exception.code))
        parser = argparse.ArgumentParser(prog="smoke-test")
        with contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as caught:
            run_cli(self.passing, "--only", "bloomberg", parser=parser)
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("no checks match", stderr.getvalue())

    def test_list_prints_names_once_and_runs_nothing(self) -> None:
        untouchable = [
            Check("fred", "a", raising(AssertionError("must not run"))),
            Check("fred", "b", raising(AssertionError("must not run"))),
            Check("cboe", "c", raising(AssertionError("must not run"))),
        ]
        with mock.patch.object(smoke, "run_checks", side_effect=AssertionError("must not run")):
            code, output = run_cli(untouchable, "--list")
        self.assertEqual(code, 0)
        self.assertEqual(output.splitlines(), ["fred", "cboe"])

    def test_json_mode_keeps_stdout_pure_json_and_moves_the_table_to_stderr(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code, output = run_cli([*self.passing, self.stale], "--json")
        self.assertEqual(code, 0)
        self.assertIn("Provider summary", stderr.getvalue())
        self.assertIn("Totals:", stderr.getvalue())
        self.assertNotIn("Provider summary", output)
        payload = json.loads(output)  # stdout is the JSON document alone
        self.assertEqual(list(payload), ["providers", "checks", "verdict"])
        self.assertEqual(
            payload["verdict"],
            {"healthy": False, "allow_blocked": False, "passed": 3, "ran": 4, "starved": False,
             "failing": ["nyfed.get_reverse_repo"], "tolerated": [], "totals": {"PASS": 3, "STALE": 1}},
        )
        self.assertEqual([row["provider"] for row in payload["providers"]], ["fred", "cboe", "nyfed"])
        self.assertEqual(payload["providers"][2]["status"], STALE)
        self.assertEqual(len(payload["checks"]), 4)
        self.assertEqual(
            set(payload["checks"][0]), {"provider", "method", "status", "detail", "seconds", "as_of"}
        )
        self.assertEqual(payload["checks"][3]["as_of"], "2001-01-01")

    def test_main_parses_its_own_arguments(self) -> None:
        stdout = io.StringIO()
        with mock.patch.object(smoke, "build_checks", return_value=[*self.passing, self.stale]), \
                contextlib.redirect_stdout(stdout):
            self.assertEqual(smoke.main(["--list"]), 0)
            self.assertEqual(smoke.main(["--only", "nyfed", "--strict"]), 1)
            self.assertEqual(smoke.main(["--only", "cboe", "--strict"]), 0)
        self.assertEqual(stdout.getvalue().splitlines()[:3], ["fred", "cboe", "nyfed"])

    def test_arguments(self) -> None:
        defaults = smoke_args()
        self.assertEqual((defaults.only, defaults.json, defaults.strict, defaults.list), ([], False, False, False))
        self.assertEqual(
            (defaults.allow_blocked, defaults.jobs, defaults.check_timeout, defaults.summary), (False, 1, None, None)
        )
        nightly = smoke_args("--strict", "--allow-blocked", "--jobs", "4", "--check-timeout", "45", "--summary", "l.md")
        self.assertEqual(
            (nightly.allow_blocked, nightly.jobs, nightly.check_timeout, nightly.summary), (True, 4, 45.0, "l.md")
        )
        parsed = smoke_args("--only", "a", "--only", "b", "--json", "--strict", "--list")
        self.assertEqual((parsed.only, parsed.json, parsed.strict, parsed.list), (["a", "b"], True, True, True))


def unreachable() -> HttpClientError:
    return HttpClientError("request failed (TimeoutError: The read operation timed out): https://x", url="u")


class PrerequisiteTests(unittest.TestCase):
    """A check that reuses an earlier check's result must not invent a schema fault."""

    def chain(self, first) -> list[Outcome]:
        state: dict[str, str] = {}

        def listing() -> str:
            first()
            state["slug"] = "us-recession"
            return "5 events"

        def dependent() -> str:
            return f"event {smoke.need_from(state, 'slug', 'list_events', 'no slug from list_events')}"

        return run_pinned([Check("pm", "list_events", listing), Check("pm", "get_event", dependent)])

    def test_dependent_check_takes_the_status_of_a_listing_that_did_not_pass(self) -> None:
        cases = {GEO_BLOCKED: http_error(403), RATE_LIMITED: http_error(429), UNREACHABLE: unreachable(),
                 SKIPPED: ImportError("yfinance"), FAIL: RuntimeError("boom"), SCHEMA_DRIFT: Hollow("empty")}
        for status, exc in cases.items():
            with self.subTest(status=status):
                listing, dependent = self.chain(raising(exc))
                self.assertEqual(listing.status, status)
                self.assertEqual(dependent.status, status)
                self.assertEqual(dependent.detail, f"not run: needs list_events, which was {status}")

    def test_dependent_check_runs_when_the_listing_passed(self) -> None:
        listing, dependent = self.chain(lambda: None)
        self.assertEqual((listing.status, dependent.status), (PASS, PASS))
        self.assertEqual(dependent.detail, "event us-recession")

    def test_listing_that_passed_but_left_nothing_is_schema_drift(self) -> None:
        outcomes = run_pinned([
            Check("pm", "list_events", returning("5 events")),
            Check("pm", "get_event", lambda: smoke.need_from({}, "slug", "list_events", "no slug from list_events")),
        ])
        self.assertEqual(outcomes[1].status, SCHEMA_DRIFT)
        self.assertEqual(outcomes[1].detail, "Hollow: no slug from list_events")

    def test_prerequisites_do_not_leak_across_providers(self) -> None:
        outcomes = run_pinned([
            Check("kalshi", "list_events", raising(http_error(403))),
            Check("pm", "get_event", lambda: smoke.need_from({}, "slug", "list_events", "no slug")),
        ])
        self.assertEqual(outcomes[1].status, SCHEMA_DRIFT)

    def test_real_checks_declare_their_prerequisites(self) -> None:
        """Offline: every dependent check in the real list names a check of its own provider."""
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("offline")):
            checks = smoke.build_checks()
        methods = {(check.provider, check.method) for check in checks}
        dependent = {"polymarket": ("get_event", "get_order_book"), "yfinance": ("get_chain",),
                     "kalshi": ("get_market", "get_event", "get_order_book", "get_candlesticks")}
        origins = {"polymarket": "list_events", "kalshi": "list_markets", "yfinance": "get_expirations"}
        for provider, names in dependent.items():
            self.assertIn((provider, origins[provider]), methods)
            for name in names:
                check = next(c for c in checks if (c.provider, c.method) == (provider, name))
                with self.subTest(check=f"{provider}.{name}"), self.assertRaises(smoke.MissingPrerequisite) as caught:
                    check.run()  # nothing listed yet, so it must refuse before any request
                self.assertEqual(caught.exception.origin, origins[provider])


class UnreachableEndpointTests(unittest.TestCase):
    def test_an_endpoint_that_timed_out_is_not_probed_again(self) -> None:
        calls: list[str] = []

        def series(name: str, exc: BaseException | None = None):
            def run() -> str:
                calls.append(name)
                if exc is not None:
                    raise exc
                return f"{name} ok"

            return run

        outcomes = run_pinned([
            Check("fred", "get_series(DGS10)", series("DGS10", unreachable())),
            Check("fred", "get_series(SOFR)", series("SOFR")),
            Check("fred", "get_series(NFCI)", series("NFCI")),
            Check("fred", "list_series", series("catalogue")),
            Check("cboe", "get_series(VIX)", series("VIX")),
        ])
        self.assertEqual([o.status for o in outcomes], [UNREACHABLE, UNREACHABLE, UNREACHABLE, PASS, PASS])
        self.assertEqual(calls, ["DGS10", "catalogue", "VIX"], "one timeout per endpoint is enough")
        self.assertEqual(outcomes[1].detail, "not run: get_series(DGS10) got no answer from the same endpoint")
        self.assertLess(outcomes[1].seconds, 0.5)

    def test_other_failures_do_not_short_circuit_the_endpoint(self) -> None:
        for exc in (http_error(403), http_error(500), Hollow("empty"), http_error(429)):
            with self.subTest(exc=type(exc).__name__):
                outcomes = run_pinned([
                    Check("fred", "get_series(DGS10)", raising(exc)),
                    Check("fred", "get_series(SOFR)", returning("ok")),
                ])
                self.assertEqual(outcomes[1].status, PASS)

    def test_a_gateway_error_is_unreachable_but_the_endpoint_is_probed_again(self) -> None:
        """A 502 comes back at once and may clear, so it must not silence its siblings."""
        calls: list[str] = []

        def flow(name: str, exc: BaseException | None = None):
            def run() -> str:
                calls.append(name)
                if exc is not None:
                    raise exc
                return f"{name} ok"

            return run

        outcomes = run_pinned([
            Check("eastmoney", "list_sector_fund_flow(industry)", flow("industry", http_error(502))),
            Check("eastmoney", "list_sector_fund_flow(concept)", flow("concept")),
            Check("eastmoney", "get_quote", flow("quote", http_error(504))),
        ])
        self.assertEqual([o.status for o in outcomes], [UNREACHABLE, PASS, UNREACHABLE])
        self.assertEqual(calls, ["industry", "concept", "quote"])
        self.assertTrue(outcomes[0].detail.startswith("HTTP 502 — HTTPError:"))

    def test_a_gateway_error_does_not_fail_the_nightly_run(self) -> None:
        checks = [Check("ok", f"m{index}", returning("fine")) for index in range(8)]
        checks.append(Check("eastmoney", "list_sector_fund_flow", raising(http_error(502))))
        outcomes = run_pinned(checks)
        self.assertTrue(smoke.weigh(outcomes, allow_blocked=True).healthy)
        self.assertFalse(smoke.weigh(outcomes).healthy, "plain --strict still reports it")
        code, _ = run_cli(checks, "--strict", "--allow-blocked")
        self.assertEqual(code, 0)
        code, _ = run_cli([*checks, Check("x", "broken", raising(http_error(500)))], "--strict", "--allow-blocked")
        self.assertEqual(code, 1, "an HTTP 500 is the origin failing and still turns the run red")

    def test_check_timeout_abandons_a_hung_check(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        started = time.monotonic()
        with mock.patch.object(smoke, "judge", lambda result: REAL_JUDGE(result, today=TODAY)):
            outcomes = smoke.run_checks(
                [Check("fred", "get_series(DGS10)", lambda: release.wait(30) and "late"),
                 Check("cboe", "get_index_history", returning("VIX 18"))],
                quiet=True, check_timeout=0.2,
            )
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual([o.status for o in outcomes], [UNREACHABLE, PASS])
        self.assertIn("CheckTimeout: no result after 0.2s", outcomes[0].detail)

    def test_check_timeout_leaves_fast_checks_and_their_errors_alone(self) -> None:
        with mock.patch.object(smoke, "judge", lambda result: REAL_JUDGE(result, today=TODAY)):
            outcomes = smoke.run_checks(
                [Check("a", "ok", returning(Fresh("v", "2026-12-08", 5))), Check("a", "blocked", raising(http_error(403))),
                 Check("a", "hollow", raising(Hollow("no rows")))],
                quiet=True, check_timeout=30,
            )
        self.assertEqual([o.status for o in outcomes], [PASS, GEO_BLOCKED, SCHEMA_DRIFT])
        self.assertEqual(outcomes[0].as_of, "2026-12-08")


class ParallelRunTests(unittest.TestCase):
    def test_outcomes_keep_the_order_of_the_checks(self) -> None:
        checks = [Check(provider, f"m{index}", returning(f"{provider}{index}"))
                  for index in range(4) for provider in ("alpha", "beta", "gamma")]
        sequential = [(o.provider, o.method, o.status, o.detail) for o in run_pinned(checks)]
        with mock.patch.object(smoke, "judge", lambda result: REAL_JUDGE(result, today=TODAY)):
            parallel = smoke.run_checks(checks, quiet=True, jobs=3)
        self.assertEqual([(o.provider, o.method, o.status, o.detail) for o in parallel], sequential)

    def test_providers_run_side_by_side_but_each_provider_in_order(self) -> None:
        order: dict[str, list[int]] = {"alpha": [], "beta": []}
        threads: dict[str, set[str]] = {"alpha": set(), "beta": set()}

        def step(provider: str, index: int):
            def run() -> str:
                time.sleep(0.15)
                order[provider].append(index)
                threads[provider].add(threading.current_thread().name)
                return "ok"

            return run

        checks = [Check(provider, f"m{index}", step(provider, index))
                  for index in range(3) for provider in ("alpha", "beta")]
        started = time.monotonic()
        outcomes = smoke.run_checks(checks, quiet=True, jobs=2)
        elapsed = time.monotonic() - started
        self.assertEqual(order, {"alpha": [0, 1, 2], "beta": [0, 1, 2]})
        self.assertEqual({len(names) for names in threads.values()}, {1}, "one thread per provider")
        self.assertLess(elapsed, 0.8, "six 0.15 s checks on two threads take about 0.45 s, not 0.9 s")
        self.assertEqual(len(outcomes), 6)

    def test_prerequisites_and_endpoint_memory_work_across_threads(self) -> None:
        state: dict[str, str] = {}
        checks = [
            Check("pm", "list_events", raising(http_error(403))),
            Check("fred", "get_series(A)", raising(unreachable())),
            Check("pm", "get_event", lambda: smoke.need_from(state, "slug", "list_events", "no slug")),
            Check("fred", "get_series(B)", raising(AssertionError("must not run"))),
        ]
        with mock.patch.object(smoke, "judge", lambda result: REAL_JUDGE(result, today=TODAY)):
            outcomes = smoke.run_checks(checks, quiet=True, jobs=4)
        self.assertEqual([o.status for o in outcomes], [GEO_BLOCKED, UNREACHABLE, GEO_BLOCKED, UNREACHABLE])

    def test_progress_lines_are_whole_lines(self) -> None:
        checks = [Check(f"p{index}", "method", returning("ok")) for index in range(12)]
        stream = io.StringIO()
        smoke.run_checks(checks, stream=stream, jobs=6)
        lines = stream.getvalue().splitlines()
        self.assertEqual(len(lines), 12)
        for line in lines:
            self.assertRegex(line, r"^  PASS\s+p\d+\s+method\s+\d+\.\ds  ok$")


class VerdictTests(unittest.TestCase):
    def outcome(self, provider: str, status: str) -> Outcome:
        return Outcome(provider, "method", status, "detail", 0.1, None)

    def test_strict_counts_every_non_pass_except_the_expected_block(self) -> None:
        outcomes = [self.outcome("fred", PASS), self.outcome("kalshi", GEO_BLOCKED), self.outcome("fred", UNREACHABLE),
                    self.outcome("cme_fedwatch", GEO_BLOCKED), self.outcome("yahoo", SKIPPED)]
        verdict = smoke.weigh(outcomes)
        self.assertEqual([o.provider for o in verdict.failing], ["kalshi", "fred"])
        self.assertEqual([o.provider for o in verdict.tolerated], ["cme_fedwatch"])
        self.assertEqual((verdict.passed, verdict.ran), (1, 4))
        self.assertFalse(verdict.healthy)
        self.assertFalse(verdict.starved, "the pass-share floor only applies to a tolerant run")

    def test_a_fenced_exchange_never_fails_strict_but_a_broken_one_does(self) -> None:
        def venue(name: str, status: str) -> Outcome:
            return Outcome("crypto_oi", f"{name}.get_venue(BTC)", status, "detail", 0.1, None)

        aggregate = Outcome("crypto_oi", "get_many", PASS, "BTC $4.86B", 0.8, None)
        # A US address: Binance 451, Bybit 403. A Philippine line: OKX and Bybit unreachable.
        for outcomes in ([venue("okx", PASS), venue("bybit", GEO_BLOCKED), venue("binance", GEO_BLOCKED), aggregate],
                         [venue("okx", UNREACHABLE), venue("bybit", UNREACHABLE), venue("binance", PASS), aggregate],
                         [venue("okx", RATE_LIMITED), venue("bybit", PASS), venue("binance", PASS), aggregate]):
            with self.subTest(statuses=[o.status for o in outcomes]):
                verdict = smoke.weigh(outcomes)
                self.assertTrue(verdict.healthy)
                self.assertEqual(verdict.failing, [])
                self.assertEqual(len(verdict.tolerated), sum(o.status != PASS for o in outcomes))
                self.assertEqual(verdict.pass_share, 1.0, "fenced venues stay out of the pass share")
                self.assertIn("🟢 healthy\n", smoke.render_ledger(outcomes, verdict) + "\n")
        for broken in (SCHEMA_DRIFT, FAIL, STALE):
            with self.subTest(status=broken):
                verdict = smoke.weigh([venue("okx", broken), venue("binance", PASS), aggregate])
                self.assertFalse(verdict.healthy, "a parse fault at a venue is a code problem, not geography")
        down = Outcome("crypto_oi", "get_many", UNREACHABLE, "no venue answered", 0.8, None)
        verdict = smoke.weigh([venue("okx", UNREACHABLE), venue("bybit", UNREACHABLE), venue("binance", GEO_BLOCKED), down])
        self.assertEqual([o.method for o in verdict.failing], ["get_many"], "every venue fenced: the aggregate fails")

    def test_allow_blocked_tolerates_the_network_statuses_only(self) -> None:
        self.assertEqual(smoke.NETWORK_STATUSES, {GEO_BLOCKED, RATE_LIMITED, UNREACHABLE})
        passing = [self.outcome("ok", PASS)] * 8
        for status in (GEO_BLOCKED, RATE_LIMITED, UNREACHABLE):
            with self.subTest(status=status):
                verdict = smoke.weigh([*passing, self.outcome("x", status)], allow_blocked=True)
                self.assertTrue(verdict.healthy)
                self.assertEqual(len(verdict.tolerated), 1)
        for status in (STALE, SCHEMA_DRIFT, FAIL):
            with self.subTest(status=status):
                verdict = smoke.weigh([*passing, self.outcome("x", status)], allow_blocked=True)
                self.assertFalse(verdict.healthy)
                self.assertEqual([o.status for o in verdict.failing], [status])

    def test_a_tolerant_run_still_has_to_prove_something(self) -> None:
        self.assertEqual(smoke.MIN_PASS_SHARE, 0.5)
        blocked = [self.outcome(f"p{index}", GEO_BLOCKED) for index in range(6)]
        mostly_blocked = smoke.weigh([*blocked, *[self.outcome("ok", PASS)] * 5], allow_blocked=True)
        self.assertTrue(mostly_blocked.starved)
        self.assertFalse(mostly_blocked.healthy)
        half = smoke.weigh([*blocked, *[self.outcome("ok", PASS)] * 6], allow_blocked=True)
        self.assertFalse(half.starved)
        self.assertTrue(half.healthy)

    def test_the_expected_block_does_not_count_towards_the_share(self) -> None:
        fedwatch = self.outcome("cme_fedwatch", GEO_BLOCKED)
        alone = smoke.weigh([fedwatch], allow_blocked=True)
        self.assertEqual((alone.passed, alone.ran, alone.pass_share), (0, 1, 1.0))
        self.assertTrue(alone.healthy, "--only cme_fedwatch must not read as a starved run")
        even = smoke.weigh([fedwatch, self.outcome("fred", PASS), self.outcome("kalshi", GEO_BLOCKED)], allow_blocked=True)
        self.assertEqual(even.pass_share, 0.5)
        self.assertTrue(even.healthy)

    def test_skipped_checks_do_not_count_towards_the_share(self) -> None:
        verdict = smoke.weigh([self.outcome("yahoo", SKIPPED)] * 5 + [self.outcome("fred", PASS)], allow_blocked=True)
        self.assertEqual((verdict.passed, verdict.ran, verdict.pass_share), (1, 1, 1.0))
        self.assertTrue(verdict.healthy)
        self.assertTrue(smoke.weigh([self.outcome("yahoo", SKIPPED)], allow_blocked=True).healthy)
        self.assertTrue(smoke.weigh([], allow_blocked=True).healthy)


class NightlyRunTests(unittest.TestCase):
    """The first GitHub-hosted run, replayed: FRED never answered a datacenter address."""

    def setUp(self) -> None:
        self.fred_calls = 0

        def fred_timeout() -> str:
            self.fred_calls += 1
            raise HttpClientError(
                "request failed (TimeoutError: The read operation timed out): "
                "https://fred.stlouisfed.org/graph/fredgraph.csv?id=X", url="u")

        series = ("BAMLH0A0HYM2", "BAMLC0A0CM", "T10YIE", "T5YIFR", "DFII10", "T10Y2Y", "SOFR", "NFCI",
                  "MORTGAGE30US", "GDPNOW", "SAHMREALTIME", "DGS10", "DGS2", "WALCL")
        self.checks = [
            *[Check(f"p{index // 4}", f"m{index}", returning(Fresh("ok", "2999-01-01", 5))) for index in range(83)],
            Check("cme_fedwatch", "get_probabilities", raising(ProviderError("CME blocks automated clients"))),
            *[Check("fred", f"get_series({name})", fred_timeout) for name in series],
            Check("snapshots", "snapshot(recession)", raising(smoke.UpstreamUnavailable("only 3 cards", UNREACHABLE))),
        ]

    def test_plain_strict_still_reports_it_as_a_failure(self) -> None:
        code, output = run_cli(self.checks, "--strict")
        self.assertEqual(code, 1)
        self.assertIn("UNREACHABLE=15", output)
        self.assertIn("Verdict: FAILED — 15 check(s) fail the run: fred.get_series(BAMLH0A0HYM2) (UNREACHABLE)", output)
        self.assertIn("and 7 more", output)

    def test_allow_blocked_keeps_the_nightly_green_and_says_why(self) -> None:
        code, output = run_cli(self.checks, "--strict", "--allow-blocked", "--jobs", "4")
        self.assertEqual(code, 0)
        self.assertEqual(self.fred_calls, 1, "one timeout, not fourteen")
        self.assertIn("GEO-BLOCKED=1, PASS=83, UNREACHABLE=15", output)
        self.assertIn("Verdict: OK — nothing fails the run; 16 tolerated", output)
        self.assertRegex(output, r"UNREACHABLE\s+fred\s+0/14 checks passed")

    def test_a_real_fault_still_turns_it_red(self) -> None:
        for status, run in ((STALE, returning(Fresh("x", "2001-01-01", 1))), (SCHEMA_DRIFT, raising(Hollow("empty"))),
                            (FAIL, raising(http_error(500)))):
            with self.subTest(status=status):
                code, output = run_cli([*self.checks, Check("nyfed", "get_reverse_repo", run)],
                                       "--strict", "--allow-blocked")
                self.assertEqual(code, 1)
                self.assertIn(f"Verdict: FAILED — 1 check(s) fail the run: nyfed.get_reverse_repo ({status})", output)

    def test_a_network_that_blocks_most_sources_is_red(self) -> None:
        blocked = [Check(f"b{index}", "method", raising(http_error(403))) for index in range(90)]
        code, output = run_cli([*self.checks, *blocked], "--strict", "--allow-blocked")
        self.assertEqual(code, 1)
        self.assertIn("Verdict: FAILED — only 83 of 189 checks passed", output)

    def test_allow_blocked_without_strict_changes_nothing(self) -> None:
        code, output = run_cli(self.checks, "--allow-blocked")
        self.assertEqual(code, 0)
        self.assertNotIn("Verdict:", output)

    def test_summary_file_is_the_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.md"
            code, _ = run_cli(self.checks, "--strict", "--allow-blocked", "--summary", str(path))
            ledger = path.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertTrue(ledger.startswith("## Live smoke: 🟢 healthy, with sources blocked on this network\n"))
        self.assertIn("**83 of 99 checks PASS** across 24 providers · 0 fail the run · 16 tolerated", ledger)
        for row in ("| ✅ PASS | 83 | — |", "| ⏳ STALE | 0 | **yes** |", "| 🧩 SCHEMA-DRIFT | 0 | **yes** |",
                    "| ❌ FAIL | 0 | **yes** |", "| 🚫 GEO-BLOCKED | 1 | no: this runner's network |",
                    "| 🔌 UNREACHABLE | 15 | no: this runner's network |", "| 🐢 RATE-LIMITED | 0 | no: this runner's network |",
                    "| ➖ SKIPPED | 0 | — |"):
            with self.subTest(row=row):
                self.assertIn(row, ledger)
        self.assertIn("### Needs attention\n\nNothing. No check failed the run.", ledger)
        self.assertIn("### Tolerated: blocked or unreachable from this network", ledger)
        self.assertIn("| fred | `get_series(SOFR)` | 🔌 UNREACHABLE | not run: get_series(BAMLH0A0HYM2) got no answer", ledger)
        self.assertIn("| fred | 🔌 UNREACHABLE | 0/14 | — |", ledger)
        self.assertIn("| p0 | ✅ PASS | 4/4 | 2999-01-01 |", ledger)

    def test_ledger_of_a_broken_run(self) -> None:
        outcomes = [
            Outcome("fred", "get_series(DGS10)", PASS, "4.1 [data 2026-12-08]", 0.4, "2026-12-08"),
            Outcome("nyfed", "get_reverse_repo", STALE, "RRP | old\nrow", 0.2, "2026-11-01"),
            Outcome("kalshi", "list_markets", GEO_BLOCKED, "HTTP 403", 0.1, None),
        ]
        strict = smoke.render_ledger(outcomes, smoke.weigh(outcomes))
        self.assertIn("## Live smoke: 🔴 2 check(s) need attention", strict)
        self.assertIn("| 🚫 GEO-BLOCKED | 1 | **yes** |", strict)
        self.assertIn("| nyfed | `get_reverse_repo` | ⏳ STALE | RRP \\| old row |", strict)
        self.assertNotIn("### Tolerated", strict)
        tolerant = smoke.render_ledger(outcomes, smoke.weigh(outcomes, allow_blocked=True))
        self.assertIn("## Live smoke: 🔴 1 check(s) need attention", tolerant)
        self.assertIn("| kalshi | `list_markets` | 🚫 GEO-BLOCKED | HTTP 403 |", tolerant)
        report_only = smoke.render_ledger(outcomes, smoke.weigh(outcomes), strict=False)
        self.assertIn("| ⏳ STALE | 1 | no (report only) |", report_only)
        starved = smoke.weigh([outcomes[2]] * 3 + [outcomes[0]], allow_blocked=True)
        self.assertIn("🔴 only 1 of 4 checks passed", smoke.render_ledger([outcomes[2]] * 3 + [outcomes[0]], starved))
        clean = smoke.render_ledger(outcomes[:1], smoke.weigh(outcomes[:1]))
        self.assertTrue(clean.startswith("## Live smoke: 🟢 healthy\n"))

    def test_json_verdict_names_what_was_tolerated(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            code, output = run_cli(self.checks, "--strict", "--allow-blocked", "--json")
        verdict = json.loads(output)["verdict"]
        self.assertEqual(code, 0)
        self.assertTrue(verdict["healthy"])
        self.assertEqual(verdict["failing"], [])
        self.assertEqual(len(verdict["tolerated"]), 16)
        self.assertIn("cme_fedwatch.get_probabilities", verdict["tolerated"])
        self.assertEqual(verdict["totals"], {"GEO-BLOCKED": 1, "PASS": 83, "UNREACHABLE": 15})


class SnapshotCheckTests(unittest.TestCase):
    """The end-to-end snapshot check must say *why* it came up short."""

    def run_snapshot_check(self, result) -> Outcome:
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("offline")):
            check = next(c for c in smoke.build_checks() if c.provider == "snapshots")
        with mock.patch.object(smoke, "snapshot", return_value=result):
            return run_pinned([check])[0]

    def result(self, cards: int, derived: int, errors: dict[str, str]):
        from digital_oracle import make_card
        from digital_oracle.snapshots import SnapshotResult

        card = make_card("c", "src", "Card", 1.0, "%", "2026-12-08", today=TODAY)
        return SnapshotResult(topic="recession", title="T", question="Q", generated_at="now",
                              cards=[card] * cards, derived_cards=[card] * derived, errors=errors, elapsed_seconds=1.0)

    def test_full_snapshot_passes(self) -> None:
        outcome = self.run_snapshot_check(self.result(7, 5, {}))
        self.assertEqual(outcome.status, PASS)
        self.assertIn("7 cards + 5 derived", outcome.detail)

    def test_snapshot_starved_by_an_unreachable_source_is_unreachable(self) -> None:
        timeout = "HttpClientError: request failed (TimeoutError: The read operation timed out): https://fred"
        outcome = self.run_snapshot_check(self.result(3, 1, {"curve": timeout, "hy_oas": timeout, "sahm": timeout}))
        self.assertEqual(outcome.status, UNREACHABLE)
        self.assertIn("only 3 cards + 1 derived", outcome.detail)

    def test_the_worst_network_cause_is_reported(self) -> None:
        errors = {"curve": "HttpClientError: request failed (TimeoutError: timed out): u",
                  "polymarket": "HttpClientError: request failed (HTTP 403 Forbidden): u"}
        self.assertEqual(self.run_snapshot_check(self.result(2, 0, errors)).status, GEO_BLOCKED)

    def test_a_real_fault_among_the_errors_is_schema_drift(self) -> None:
        errors = {"curve": "HttpClientError: request failed (TimeoutError: timed out): u",
                  "sahm": "ProviderParseError: FRED returned no observations"}
        self.assertEqual(self.run_snapshot_check(self.result(3, 1, errors)).status, SCHEMA_DRIFT)

    def test_too_few_cards_without_any_error_is_schema_drift(self) -> None:
        self.assertEqual(self.run_snapshot_check(self.result(2, 1, {})).status, SCHEMA_DRIFT)
        self.assertEqual(self.run_snapshot_check(self.result(7, 0, {})).status, SCHEMA_DRIFT)


class CheckoutScriptTests(unittest.TestCase):
    def test_live_smoke_script_lists_providers_without_running_checks(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "live_smoke.py"), "--list"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        names = completed.stdout.split()
        self.assertGreaterEqual(len(names), 26)
        self.assertEqual(len(names), len(set(names)))
        self.assertIn("gpu_spot", names)


if __name__ == "__main__":
    unittest.main()

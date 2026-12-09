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
import subprocess
import sys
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
            http_error(500), http_error(404), TimeoutError("timed out"), URLError("dns"), ValueError("bad"),
            KeyError("field"), RuntimeError("boom"), ProviderError("upstream broke"),
        ):
            with self.subTest(exc=type(exc).__name__):
                self.assertEqual(classify(exc), FAIL)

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
        ranked = [FAIL, SCHEMA_DRIFT, GEO_BLOCKED, RATE_LIMITED, STALE, SKIPPED, PASS]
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
                self.assertLessEqual(len(check.provider), 13)  # fits the table column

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
        self.assertEqual(list(payload), ["providers", "checks"])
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
        parsed = smoke_args("--only", "a", "--only", "b", "--json", "--strict", "--list")
        self.assertEqual((parsed.only, parsed.json, parsed.strict, parsed.list), (["a", "b"], True, True, True))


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

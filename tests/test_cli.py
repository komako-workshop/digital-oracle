"""Offline tests for the ``digital-oracle`` command line (digital_oracle/cli.py)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle import cli
from digital_oracle._version import __version__
from digital_oracle.cards import make_card
from digital_oracle.snapshots import SnapshotResult, list_topics

TODAY = date(2026, 12, 9)
TOPIC_IDS = ["recession", "fed_rates", "gold", "btc_crypto", "ai_bubble", "china_macro", "us_equities", "geopolitics",
             "energy_shipping"]


def run_cli(*argv: str) -> tuple[int, str, str]:
    """Run ``main`` and return ``(exit code, stdout, stderr)``; argparse exits are captured too."""
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return code, stdout.getvalue(), stderr.getvalue()


def canned_result(*, cards: bool = True, derived: bool = True) -> SnapshotResult:
    signal_cards = [
        make_card("yahoo_gcf", "Yahoo GC=F", "Gold futures (front month)", 4012.5, "USD", "2026-12-08",
                  delta_7d=55.0, delta_30d=-120.0, context="7d +1.4%; 30d -2.9%", today=TODAY),
        make_card("cftc_cot_gold", "CFTC COT", "Gold managed money net", 160000.0, "contracts", "2026-11-17",
                  delta_7d=4000.0, max_age_days=13, deadband=1000.0, today=TODAY),
    ]
    derived_cards = [
        make_card("gold_silver", "Yahoo GC=F / SI=F", "Gold / Silver ratio", 80.2, "x", "2026-12-08",
                  delta_7d=0.1, context="high: silver cheap to gold", today=TODAY),
    ]
    return SnapshotResult(
        topic="gold", title="Gold", question="What is driving gold, and is the move crowded?",
        generated_at="2026-12-09T12:00:00Z",
        cards=signal_cards if cards else [],
        derived_cards=derived_cards if derived else [],
        errors={"gold_perp": "TimeoutError: task 'gold_perp' did not complete within 75.0s"},
        notes=["a note with ünïcode"],
        elapsed_seconds=4.2,
    )


def patched_snapshot(result: SnapshotResult | None = None, **kwargs):
    return mock.patch("digital_oracle.snapshots.snapshot", return_value=result or canned_result(), **kwargs)


class TopicsCommandTests(unittest.TestCase):
    def test_lists_all_nine_topics(self) -> None:
        code, out, err = run_cli("topics")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        listed = [line.split()[0] for line in out.splitlines() if line and not line.startswith((" ", "Run"))]
        self.assertEqual(listed, TOPIC_IDS)

    def test_listing_shows_question_description_and_counts(self) -> None:
        _, out, _ = run_cli("topics")
        for topic in list_topics():
            with self.subTest(topic=topic.id):
                self.assertIn(topic.question, out)
                self.assertIn(topic.description, out)
                self.assertIn(f"{len(topic.signals)} signal groups, {len(topic.derived)} derived cards", out)
        self.assertTrue(out.rstrip().endswith("digital-oracle snapshot <topic> [--json | --prompt]"))

    def test_json_listing(self) -> None:
        code, out, err = run_cli("topics", "--json")
        self.assertEqual((code, err), (0, ""))
        payload = json.loads(out)
        self.assertEqual([item["id"] for item in payload], TOPIC_IDS)
        for item, topic in zip(payload, list_topics()):
            with self.subTest(topic=topic.id):
                self.assertEqual(set(item), {"id", "title", "question", "description", "signals"})
                self.assertEqual(item["signals"], list(topic.signal_names))
                self.assertEqual(item["title"], topic.title)
                self.assertGreaterEqual(len(item["signals"]), 5)

    def test_listing_touches_no_network(self) -> None:
        offline = AssertionError("topics must not touch the network")
        with mock.patch("urllib.request.urlopen", side_effect=offline), \
                mock.patch("socket.create_connection", side_effect=offline):
            self.assertEqual(run_cli("topics")[0], 0)
            self.assertEqual(run_cli("topics", "--json")[0], 0)


class SnapshotCommandTests(unittest.TestCase):
    def test_markdown_is_the_default(self) -> None:
        result = canned_result()
        with patched_snapshot(result) as snapshot:
            code, out, err = run_cli("snapshot", "gold")
        snapshot.assert_called_once_with("gold", timeout_seconds=75.0)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, result.to_markdown())
        self.assertTrue(out.startswith("# Digital Oracle snapshot: Gold\n"))
        self.assertIn("## Derived cross-market cards", out)
        self.assertIn("[STALE] Gold managed money net", out)
        self.assertIn("- `gold_perp`: TimeoutError", out)

    def test_json_matches_to_dict(self) -> None:
        result = canned_result()
        with patched_snapshot(result):
            code, out, err = run_cli("snapshot", "gold", "--json")
        self.assertEqual((code, err), (0, ""))
        payload = json.loads(out)
        self.assertEqual(payload, result.to_dict())
        self.assertEqual([card["id"] for card in payload["cards"]], ["yahoo_gcf", "cftc_cot_gold"])
        self.assertEqual(payload["cards"][0]["direction"], "rising")
        self.assertIn("ünïcode", out)  # not escaped to \uXXXX

    def test_prompt_prints_cards_only(self) -> None:
        result = canned_result()
        with patched_snapshot(result):
            code, out, err = run_cli("snapshot", "gold", "--prompt")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, result.to_prompt() + "\n")
        self.assertTrue(out.startswith("SIGNAL CARDS"))
        self.assertIn("DERIVED CROSS-MARKET CARDS", out)
        self.assertIn("UNAVAILABLE (do not guess these): gold_perp", out)
        self.assertNotIn("# Digital Oracle", out)

    def test_flag_order_does_not_matter(self) -> None:
        with patched_snapshot() as snapshot:
            code, out, _ = run_cli("snapshot", "--json", "gold")
        self.assertEqual(code, 0)
        snapshot.assert_called_once_with("gold", timeout_seconds=75.0)
        json.loads(out)

    def test_timeout_is_passed_through(self) -> None:
        with patched_snapshot() as snapshot:
            self.assertEqual(run_cli("snapshot", "ai-bubble", "--timeout", "12.5")[0], 0)
        snapshot.assert_called_once_with("ai-bubble", timeout_seconds=12.5)

    def test_json_and_prompt_are_mutually_exclusive(self) -> None:
        with patched_snapshot() as snapshot:
            code, out, err = run_cli("snapshot", "gold", "--json", "--prompt")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("not allowed with", err)
        snapshot.assert_not_called()

    def test_unknown_topic_exits_2_with_the_valid_ids(self) -> None:
        code, out, err = run_cli("snapshot", "weather")  # the real snapshot(): rejected before any fetch
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("digital-oracle: unknown topic 'weather'"))
        for topic_id in TOPIC_IDS:
            self.assertIn(topic_id, err)

    def test_no_cards_exits_1_but_still_prints_the_errors(self) -> None:
        result = canned_result(cards=False, derived=False)
        for flags in ((), ("--json",), ("--prompt",)):
            with self.subTest(flags=flags):
                with patched_snapshot(result):
                    code, out, err = run_cli("snapshot", "gold", *flags)
                self.assertEqual(code, 1)
                self.assertIn("gold_perp", out)
                self.assertEqual(err, "digital-oracle: no signal could be fetched; see the errors above\n")

    def test_derived_cards_alone_are_a_success(self) -> None:
        with patched_snapshot(canned_result(cards=False, derived=True)):
            code, _, err = run_cli("snapshot", "gold")
        self.assertEqual((code, err), (0, ""))

    def test_missing_topic_argument_is_a_usage_error(self) -> None:
        code, out, err = run_cli("snapshot")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("topic", err)

    def test_other_errors_are_not_swallowed(self) -> None:
        with mock.patch("digital_oracle.snapshots.snapshot", side_effect=RuntimeError("bug")):
            with self.assertRaises(RuntimeError):
                cli.main(["snapshot", "gold"])

    def test_ctrl_c_exits_130(self) -> None:
        with mock.patch("digital_oracle.snapshots.snapshot", side_effect=KeyboardInterrupt):
            code, out, err = run_cli("snapshot", "gold")
        self.assertEqual(code, 130)
        self.assertEqual(out, "")
        self.assertEqual(err, "digital-oracle: interrupted\n")

    def test_closed_pipe_is_not_an_error(self) -> None:
        stdout = io.StringIO()
        with mock.patch("digital_oracle.snapshots.snapshot", side_effect=BrokenPipeError), \
                contextlib.redirect_stdout(stdout):
            code = cli.main(["snapshot", "gold"])
        self.assertEqual(code, 0)


class TopLevelTests(unittest.TestCase):
    def test_no_command_prints_help_and_exits_2(self) -> None:
        code, out, err = run_cli()
        self.assertEqual(code, 2)
        self.assertEqual(err, "")
        self.assertTrue(out.startswith("usage: digital-oracle"))
        for command in ("topics", "snapshot", "smoke"):
            self.assertIn(command, out)

    def test_version(self) -> None:
        code, out, _ = run_cli("--version")
        self.assertEqual(code, 0)
        self.assertEqual(out, f"digital-oracle {__version__}\n")
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")
        self.assertGreaterEqual(tuple(int(part) for part in __version__.split(".")), (1, 2, 0))

    def test_help(self) -> None:
        code, out, _ = run_cli("--help")
        self.assertEqual(code, 0)
        self.assertIn("zero-API-key", out)
        code, out, _ = run_cli("snapshot", "--help")
        self.assertEqual(code, 0)
        for flag in ("--json", "--prompt", "--timeout"):
            self.assertIn(flag, out)

    def test_unknown_command_is_a_usage_error(self) -> None:
        code, out, err = run_cli("forecast")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("forecast", err)

    def test_argv_defaults_to_sys_argv(self) -> None:
        stdout = io.StringIO()
        with mock.patch.object(sys, "argv", ["digital-oracle", "topics", "--json"]), \
                contextlib.redirect_stdout(stdout):
            self.assertEqual(cli.main(), 0)
        self.assertEqual(len(json.loads(stdout.getvalue())), 9)

    def test_parser_program_name(self) -> None:
        self.assertEqual(cli.build_parser().prog, "digital-oracle")


class SmokeCommandTests(unittest.TestCase):
    def test_list_names_every_source_without_running_a_check(self) -> None:
        offline = AssertionError("smoke --list must not touch the network")
        with mock.patch("urllib.request.urlopen", side_effect=offline), \
                mock.patch("socket.create_connection", side_effect=offline), \
                mock.patch("digital_oracle.smoke.run_checks", side_effect=offline):
            code, out, err = run_cli("smoke", "--list")
        self.assertEqual((code, err), (0, ""))
        names = out.split()
        self.assertEqual(len(names), len(set(names)))
        self.assertGreaterEqual(len(names), 26)
        for expected in ("fred", "cboe", "nyfed", "fiscal_data", "hyperliquid", "defillama", "gpu_spot",
                         "china_macro", "finra", "fed_funds"):
            with self.subTest(provider=expected):
                self.assertIn(expected, names)

    def test_flags_reach_the_smoke_runner(self) -> None:
        with mock.patch("digital_oracle.smoke.run", return_value=0) as run:
            code, _, _ = run_cli("smoke", "--only", "fred", "--only", "cboe,nyfed", "--json", "--strict")
        self.assertEqual(code, 0)
        args = run.call_args.args[0]
        self.assertEqual(args.only, ["fred", "cboe,nyfed"])
        self.assertEqual((args.json, args.strict, args.list), (True, True, False))

    def test_smoke_exit_code_is_returned(self) -> None:
        with mock.patch("digital_oracle.smoke.run", return_value=1):
            self.assertEqual(run_cli("smoke", "--strict")[0], 1)

    def test_only_with_an_unknown_provider_fails_without_running_anything(self) -> None:
        with mock.patch("digital_oracle.smoke.run_checks", side_effect=AssertionError("must not run")):
            code, _, _ = run_cli("smoke", "--only", "bloomberg")
        self.assertNotEqual(code, 0)


class ModuleEntryPointTests(unittest.TestCase):
    def run_module(self, *argv: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
        return subprocess.run(
            [sys.executable, "-m", "digital_oracle", *argv],
            cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
        )

    def test_python_dash_m_version(self) -> None:
        completed = self.run_module("--version")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), f"digital-oracle {__version__}")

    def test_python_dash_m_topics(self) -> None:
        completed = self.run_module("topics", "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual([item["id"] for item in json.loads(completed.stdout)], TOPIC_IDS)

    def test_python_dash_m_without_a_command(self) -> None:
        completed = self.run_module()
        self.assertEqual(completed.returncode, 2)
        self.assertIn("usage: digital-oracle", completed.stdout)


if __name__ == "__main__":
    unittest.main()

"""Offline tests for the preset topic snapshots (the lower half of digital_oracle/snapshots.py).

The recording / replay HTTP clients in the same module are covered by
tests/test_snapshots.py and are not touched here.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle import snapshots
from digital_oracle.cards import MAX_SUMMARY_CHARS, SignalCard, make_card
from digital_oracle.providers._series import Observation
from digital_oracle.signals import SignalOutput, SignalSources
from digital_oracle.snapshots import SnapshotResult, Topic, list_topics, resolve_topic, snapshot

from tests._v2_stubs import (
    BINANCE_451,
    DEFAULT_FORECASTS,
    FakeChinaFutures,
    FakeCryptoOi,
    FakeForecastCrowd,
    FakeZillow,
)

# Only stubs and builders are imported — no TestCase classes, so nothing runs twice.
from tests.test_signals import (
    Boom,
    FakeCboe,
    FakeFred,
    FakePolymarket,
    FakeYahooClient,
    constant,
    daily,
    fred_series,
    offline_sources,
    ramp,
)

TODAY = date(2026, 12, 9)
TOPIC_IDS = ["recession", "fed_rates", "gold", "btc_crypto", "ai_bubble", "china_macro", "us_equities", "geopolitics",
             "energy_shipping"]


def a_card(card_id: str, *, as_of: str = "2026-12-08", today: date = TODAY, **kwargs) -> SignalCard:
    return make_card(card_id, "Test source", f"Title {card_id}", 1.0, "%", as_of, today=today, **kwargs)


def emits(*card_ids: str, series=None, notes=(), delay: float = 0.0):
    """A stub signal that returns the given cards (and series / notes)."""

    def run(sources: SignalSources) -> SignalOutput:
        if delay:
            time.sleep(delay)
        output = SignalOutput()
        for card_id in card_ids:
            output.add(a_card(card_id, today=sources.today or TODAY))
        output.series.update(series or {})
        output.notes.extend(notes)
        return output

    return run


def fails(message: str = "upstream down", exc_type: type[Exception] = Boom):
    def run(sources: SignalSources) -> SignalOutput:
        raise exc_type(message)

    return run


def topic(signals: dict, derived: tuple = ()) -> Topic:
    return Topic(id="demo", title="Demo topic", question="Does it work?", description="A test playbook.",
                 signals=signals, derived=derived)


def run_demo(signals: dict, derived: tuple = (), **kwargs) -> SnapshotResult:
    kwargs.setdefault("sources", SignalSources(today=TODAY))
    with mock.patch.dict(snapshots.TOPICS, {"demo": topic(signals, derived)}):
        return snapshot("demo", **kwargs)


class TopicCatalogTests(unittest.TestCase):
    def test_exactly_the_nine_preset_topics(self) -> None:
        self.assertEqual([item.id for item in list_topics()], TOPIC_IDS)
        self.assertEqual(list(snapshots.TOPICS), TOPIC_IDS)

    def test_every_topic_has_at_least_five_signal_groups(self) -> None:
        for item in list_topics():
            with self.subTest(topic=item.id):
                self.assertGreaterEqual(len(item.signals), 5)
                self.assertEqual(item.signal_names, tuple(item.signals))
                self.assertTrue(all(callable(fn) for fn in item.signals.values()))
                self.assertTrue(all(callable(fn) for fn in item.derived))
                self.assertGreaterEqual(len(item.derived), 1)

    def test_every_topic_is_described(self) -> None:
        for item in list_topics():
            with self.subTest(topic=item.id):
                self.assertTrue(item.title)
                self.assertTrue(item.question.endswith("?"))
                self.assertGreater(len(item.description), 30)
                self.assertIs(snapshots.TOPICS[item.id], item)

    def test_list_topics_returns_a_fresh_list(self) -> None:
        listed = list_topics()
        listed.clear()
        self.assertEqual(len(list_topics()), 9)

    def test_topics_are_immutable(self) -> None:
        with self.assertRaises(Exception):
            list_topics()[0].id = "other"  # type: ignore[misc]

    def test_ai_bubble_reads_the_price_of_compute(self) -> None:
        names = resolve_topic("ai_bubble").signal_names
        self.assertEqual(names[0], "gpu_spot")
        self.assertEqual(names[1:3], ("gpu_cloud", "token_prices"))
        for expected in ("nvda", "nvda_short", "nvda_insiders", "nasdaq_positioning"):
            self.assertIn(expected, names)

    def test_v2_sources_are_wired_into_the_presets(self) -> None:
        expected = {
            "recession": ("crowd", "housing", "dry_bulk"),
            "fed_rates": ("rents",),
            "gold": ("shanghai_gold",),
            "btc_crypto": ("perp_oi", "defi_rates", "sofr", "mining"),
            "ai_bubble": ("gpu_cloud", "token_prices"),
            "china_macro": ("china_futures", "shanghai_gold"),
            "geopolitics": ("ttf_gas",),
            "energy_shipping": ("brent", "wti", "ttf_gas", "henry_hub", "dry_bulk", "china_freight", "uranium",
                                "uranium_miners", "tankers", "skew", "volatility", "crude_positioning"),
        }
        for topic_id, names in expected.items():
            with self.subTest(topic=topic_id):
                signal_names = resolve_topic(topic_id).signal_names
                for name in names:
                    self.assertIn(name, signal_names)
        self.assertEqual(resolve_topic("energy_shipping").signal_names, expected["energy_shipping"])

    def test_energy_shipping_aliases(self) -> None:
        for alias in ("energy", "shipping", "freight", "oil", "gas", "uranium", "nuclear", "energy-shipping",
                      "Energy Shipping", "ENERGY_SHIPPING"):
            with self.subTest(alias=alias):
                self.assertEqual(resolve_topic(alias).id, "energy_shipping")

    def test_resolve_by_id(self) -> None:
        for topic_id in TOPIC_IDS:
            with self.subTest(topic=topic_id):
                self.assertEqual(resolve_topic(topic_id).id, topic_id)

    def test_resolve_aliases_and_spellings(self) -> None:
        cases = {
            "btc": "btc_crypto", "bitcoin": "btc_crypto", "crypto": "btc_crypto",
            "ai-bubble": "ai_bubble", "AI Bubble": "ai_bubble", "ai": "ai_bubble", "aibubble": "ai_bubble",
            "fed": "fed_rates", "FOMC": "fed_rates", "fed-rates": "fed_rates", "rates": "fed_rates",
            "china": "china_macro", "China Macro": "china_macro",
            "equities": "us_equities", "sp500": "us_equities", "US-Equities": "us_equities",
            "war": "geopolitics", "xau": "gold", "  Gold  ": "gold", "RECESSION": "recession",
        }
        for spelling, topic_id in cases.items():
            with self.subTest(spelling=spelling):
                self.assertEqual(resolve_topic(spelling).id, topic_id)

    def test_unknown_topic_names_the_valid_ones(self) -> None:
        with self.assertRaises(ValueError) as caught:
            resolve_topic("weather")
        message = str(caught.exception)
        self.assertIn("'weather'", message)
        for topic_id in TOPIC_IDS:
            self.assertIn(topic_id, message)

    def test_snapshot_rejects_an_unknown_topic_before_fetching_anything(self) -> None:
        sources = mock.Mock(spec=SignalSources)
        with self.assertRaises(ValueError):
            snapshot("weather", sources=sources)
        self.assertEqual(sources.mock_calls, [])


class SnapshotOrchestrationTests(unittest.TestCase):
    def test_result_metadata(self) -> None:
        result = run_demo({"a": emits("a1")})
        self.assertEqual((result.topic, result.title, result.question), ("demo", "Demo topic", "Does it work?"))
        self.assertRegex(result.generated_at, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertGreaterEqual(result.elapsed_seconds, 0.0)
        self.assertEqual(result.errors, {})
        self.assertEqual(result.notes, [])
        self.assertEqual(result.derived_cards, [])

    def test_cards_follow_playbook_order_not_completion_order(self) -> None:
        result = run_demo({
            "slow": emits("s1", "s2", delay=0.15),
            "medium": emits("m1", delay=0.05),
            "fast": emits("f1"),
        })
        self.assertEqual([card.id for card in result.cards], ["s1", "s2", "m1", "f1"])

    def test_order_is_stable_with_a_single_worker(self) -> None:
        result = run_demo({"a": emits("a1"), "b": emits("b1"), "c": emits("c1")}, max_workers=1)
        self.assertEqual([card.id for card in result.cards], ["a1", "b1", "c1"])

    def test_failing_signal_is_listed_and_the_rest_returned(self) -> None:
        result = run_demo({"good": emits("g1"), "bad": fails("upstream down"), "also_good": emits("g2")})
        self.assertEqual([card.id for card in result.cards], ["g1", "g2"])
        self.assertEqual(result.errors, {"bad": "Boom: upstream down"})

    def test_errors_keep_playbook_order(self) -> None:
        result = run_demo({"z": fails("one"), "ok": emits("c"), "a": fails("two", ValueError)})
        self.assertEqual(list(result.errors.items()), [("z", "Boom: one"), ("a", "ValueError: two")])

    def test_every_signal_failing_is_still_a_result(self) -> None:
        result = run_demo({"a": fails(), "b": fails()})
        self.assertEqual(result.cards, [])
        self.assertEqual(set(result.errors), {"a", "b"})

    def test_long_error_text_is_flattened_and_capped(self) -> None:
        result = run_demo({"bad": fails("line one\n   line two " + "x" * 400)})
        message = result.errors["bad"]
        self.assertTrue(message.startswith("Boom: line one line two x"))
        self.assertEqual(len(message), 220)
        self.assertTrue(message.endswith("…"))

    def test_timed_out_signal_is_an_error_entry(self) -> None:
        release = threading.Event()

        def hangs(sources: SignalSources) -> SignalOutput:
            release.wait(10)
            return SignalOutput()

        started = time.monotonic()
        try:
            result = run_demo({"quick": emits("q1"), "hung": hangs}, timeout_seconds=0.2)
        finally:
            release.set()
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertEqual([card.id for card in result.cards], ["q1"])
        self.assertEqual(list(result.errors), ["hung"])
        self.assertTrue(result.errors["hung"].startswith("TimeoutError:"))
        self.assertIn("0.2s", result.errors["hung"])

    def test_signal_returning_nothing_is_an_error(self) -> None:
        result = run_demo({"none": lambda sources: None, "wrong": lambda sources: ["card"], "ok": emits("c")})
        self.assertEqual(result.errors, {"none": "signal returned no output", "wrong": "signal returned no output"})
        self.assertEqual([card.id for card in result.cards], ["c"])

    def test_duplicate_card_ids_are_deduplicated_first_wins(self) -> None:
        def first(sources: SignalSources) -> SignalOutput:
            return SignalOutput(cards=[a_card("shared", context="from first")])

        def second(sources: SignalSources) -> SignalOutput:
            return SignalOutput(cards=[a_card("shared", context="from second"), a_card("unique")])

        result = run_demo({"first": first, "second": second})
        self.assertEqual([card.id for card in result.cards], ["shared", "unique"])
        self.assertEqual(result.card("shared").context, "from first")

    def test_notes_are_merged_without_duplicates(self) -> None:
        result = run_demo({
            "a": emits("a1", notes=["shared caveat", "note a"]),
            "b": emits("b1", notes=["shared caveat", "note b"]),
        })
        self.assertEqual(result.notes, ["shared caveat", "note a", "note b"])

    def test_derived_cards_are_built_from_the_merged_series(self) -> None:
        received: dict = {}

        def derive_sum(series, today):
            received.update(series)
            total = series["left"][-1].value + series["right"][-1].value
            return make_card("sum", "derived", "Left plus right", total, "%", "2026-12-08", today=today)

        result = run_demo(
            {
                "a": emits("a1", series={"left": (Observation("2026-12-08", 1.5),)}),
                "b": emits(series={"right": (Observation("2026-12-08", 2.0),)}),
            },
            derived=(derive_sum,),
        )
        self.assertEqual(set(received), {"left", "right"})
        self.assertEqual([card.id for card in result.cards], ["a1"])
        self.assertEqual([card.id for card in result.derived_cards], ["sum"])
        self.assertEqual(result.derived_cards[0].latest, 3.5)
        self.assertEqual([card.id for card in result.all_cards], ["a1", "sum"])

    def test_later_signal_overrides_an_earlier_series_key(self) -> None:
        seen: dict = {}

        def derive(series, today):
            seen["value"] = series["key"][-1].value
            return None

        run_demo(
            {
                "a": emits(series={"key": (Observation("2026-12-08", 1.0),)}),
                "b": emits(series={"key": (Observation("2026-12-08", 2.0),)}),
            },
            derived=(derive,),
        )
        self.assertEqual(seen["value"], 2.0)

    def test_derived_builder_returning_none_adds_nothing(self) -> None:
        result = run_demo({"a": emits("a1")}, derived=(lambda series, today: None,))
        self.assertEqual(result.derived_cards, [])
        self.assertEqual(result.errors, {})

    def test_derived_card_with_a_taken_id_is_skipped(self) -> None:
        result = run_demo({"a": emits("a1")}, derived=(lambda series, today: a_card("a1"),))
        self.assertEqual(result.derived_cards, [])
        self.assertEqual(len(result.all_cards), 1)

    def test_raising_derived_builder_is_recorded_not_fatal(self) -> None:
        def _derive_broken(series, today):
            raise ZeroDivisionError("bad ratio")

        def derive_fine(series, today):
            return a_card("fine")

        result = run_demo({"a": emits("a1")}, derived=(_derive_broken, derive_fine))
        self.assertEqual(result.errors, {"derived:derive_broken": "ZeroDivisionError: bad ratio"})
        self.assertEqual([card.id for card in result.derived_cards], ["fine"])
        self.assertEqual([card.id for card in result.cards], ["a1"])

    def test_derived_cards_survive_a_failed_input_signal(self) -> None:
        calls: list = []

        def derive(series, today):
            calls.append(dict(series))
            return a_card("d") if "have" in series else None

        result = run_demo(
            {"ok": emits(series={"have": (Observation("2026-12-08", 1.0),)}), "bad": fails()},
            derived=(derive,),
        )
        self.assertEqual(list(calls[0]), ["have"])
        self.assertEqual([card.id for card in result.derived_cards], ["d"])
        self.assertEqual(list(result.errors), ["bad"])

    def test_today_reaches_signals_and_derived_builders(self) -> None:
        seen: dict = {}

        def signal(sources: SignalSources) -> SignalOutput:
            seen["signal"] = sources.today
            seen["current_date"] = sources.current_date()
            return SignalOutput(cards=[a_card("x", as_of="2026-12-01", today=sources.today)])

        def derive(series, today):
            seen["derived"] = today
            return None

        pinned = date(2027, 3, 1)
        result = run_demo({"s": signal}, derived=(derive,), sources=None, today=pinned)
        self.assertEqual(seen, {"signal": pinned, "current_date": pinned, "derived": pinned})
        self.assertTrue(result.card("x").stale)

    def test_today_is_applied_to_sources_that_have_none(self) -> None:
        sources = SignalSources()
        run_demo({"s": emits("x")}, sources=sources, today=TODAY)
        self.assertEqual(sources.today, TODAY)

    def test_sources_with_their_own_date_keep_it(self) -> None:
        own = date(2026, 1, 2)
        sources = SignalSources(today=own)
        seen: list = []
        run_demo({"s": emits("x")}, derived=(lambda series, today: seen.append(today),), sources=sources,
                 today=TODAY)
        self.assertEqual(sources.today, own)
        self.assertEqual(seen, [own])

    def test_the_same_sources_object_is_shared_by_every_signal(self) -> None:
        seen: list = []

        def signal(sources: SignalSources) -> SignalOutput:
            seen.append(sources)
            return SignalOutput()

        sources = SignalSources(today=TODAY)
        run_demo({"a": signal, "b": signal, "c": signal}, sources=sources)
        self.assertEqual(len(seen), 3)
        self.assertTrue(all(item is sources for item in seen))

    def test_sources_are_built_when_none_are_passed(self) -> None:
        seen: list = []

        def signal(sources: SignalSources) -> SignalOutput:
            seen.append(sources)
            return SignalOutput()

        run_demo({"a": signal}, sources=None, today=TODAY)
        self.assertIsInstance(seen[0], SignalSources)
        self.assertEqual(seen[0].today, TODAY)

    def test_topic_alias_works_in_snapshot(self) -> None:
        with mock.patch.dict(snapshots.TOPICS, {"demo": topic({"a": emits("a1")})}):
            self.assertEqual(snapshot("DEMO", sources=SignalSources(today=TODAY)).topic, "demo")


class SnapshotResultTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fresh = a_card("fresh", delta_7d=0.5)
        self.old = a_card("old", as_of="2026-10-01")
        self.derived = a_card("ratio", delta_7d=0.0)
        self.old_derived = a_card("old_ratio", as_of="2026-09-01")
        self.result = SnapshotResult(
            topic="demo", title="Demo topic", question="Does it work?", generated_at="2026-12-09T12:00:00Z",
            cards=[self.fresh, self.old], derived_cards=[self.derived, self.old_derived],
            errors={"polymarket": "RuntimeError: no open market"}, notes=["a caveat"], elapsed_seconds=3.14159,
        )
        self.empty = SnapshotResult(topic="demo", title="Demo topic", question="Does it work?",
                                    generated_at="2026-12-09T12:00:00Z")

    def test_all_cards_and_lookup(self) -> None:
        self.assertEqual([card.id for card in self.result.all_cards], ["fresh", "old", "ratio", "old_ratio"])
        self.assertIs(self.result.card("fresh"), self.fresh)
        self.assertIs(self.result.card("ratio"), self.derived)
        self.assertIsNone(self.result.card("missing"))

    def test_stale_cards_cover_signal_and_derived_cards(self) -> None:
        self.assertEqual([card.id for card in self.result.stale_cards], ["old", "old_ratio"])
        self.assertEqual(self.empty.stale_cards, [])

    def test_to_dict(self) -> None:
        payload = self.result.to_dict()
        self.assertEqual(
            list(payload),
            ["topic", "title", "question", "generated_at", "elapsed_seconds", "cards", "derived_cards",
             "errors", "notes"],
        )
        self.assertEqual(payload["elapsed_seconds"], 3.14)
        self.assertEqual([card["id"] for card in payload["cards"]], ["fresh", "old"])
        self.assertEqual(payload["cards"][0], self.fresh.to_dict())
        self.assertEqual(payload["derived_cards"][1]["stale"], True)
        self.assertEqual(payload["errors"], {"polymarket": "RuntimeError: no open market"})
        self.assertEqual(payload["notes"], ["a caveat"])

    def test_to_dict_is_json_serializable_and_detached(self) -> None:
        payload = self.result.to_dict()
        self.assertEqual(json.loads(json.dumps(payload)), payload)
        payload["errors"]["x"] = "y"
        payload["notes"].append("z")
        self.assertNotIn("x", self.result.errors)
        self.assertEqual(self.result.notes, ["a caveat"])

    def test_to_markdown(self) -> None:
        text = self.result.to_markdown()
        lines = text.splitlines()
        self.assertEqual(lines[0], "# Digital Oracle snapshot: Demo topic")
        self.assertIn("**Does it work?**", lines)
        self.assertIn(
            "Generated 2026-12-09T12:00:00Z in 3.1s · 2 signal cards · 2 derived · 2 stale · 1 unavailable", lines
        )
        for heading in ("## Signal cards", "## Derived cross-market cards", "## Unavailable signals", "## Notes"):
            self.assertIn(heading, lines)
        self.assertLess(lines.index("## Signal cards"), lines.index("## Derived cross-market cards"))
        self.assertIn(f"- {self.fresh.summary_line}", lines)
        self.assertIn(f"- {self.old_derived.summary_line}", lines)
        self.assertIn("- `polymarket`: RuntimeError: no open market", lines)
        self.assertIn("- a caveat", lines)
        self.assertTrue(text.endswith("\n"))
        self.assertIn("`[STALE]`", text)
        self.assertIn("`flat`", text)

    def test_to_markdown_without_cards(self) -> None:
        text = self.empty.to_markdown()
        self.assertIn("- (none)", text)
        self.assertIn("0 signal cards · 0 derived · 0 stale · 0 unavailable", text)
        for heading in ("## Derived", "## Unavailable", "## Notes"):
            self.assertNotIn(heading, text)

    def test_to_prompt(self) -> None:
        text = self.result.to_prompt()
        sections = text.split("\n\n")
        self.assertEqual(len(sections), 3)
        self.assertTrue(sections[0].startswith("SIGNAL CARDS"))
        self.assertIn(f"- {self.fresh.summary_line}", sections[0])
        self.assertEqual(
            sections[1].splitlines(),
            ["DERIVED CROSS-MARKET CARDS", f"- {self.derived.summary_line}", f"- {self.old_derived.summary_line}"],
        )
        self.assertEqual(
            sections[2], "UNAVAILABLE (do not guess these): polymarket (RuntimeError: no open market)"
        )
        self.assertNotIn("a caveat", text)  # notes are for people, the prompt carries cards only
        self.assertNotIn("#", text)

    def test_to_prompt_without_derived_cards_or_errors(self) -> None:
        result = SnapshotResult(topic="demo", title="t", question="q", generated_at="now", cards=[self.fresh])
        text = result.to_prompt()
        self.assertNotIn("DERIVED", text)
        self.assertNotIn("UNAVAILABLE", text)
        self.assertEqual(self.empty.to_prompt(), "(no signal cards)")


def realistic_sources(**overrides) -> SignalSources:
    """Stubs with believable levels, so the derived cards land in known regimes."""
    yesterday = TODAY - timedelta(days=1)
    fred = FakeFred({
        "T10Y2Y": fred_series("T10Y2Y", ramp(0.74, 0.18), unit="pp"),
        "BAMLH0A0HYM2": fred_series("BAMLH0A0HYM2", ramp(3.0, 3.6)),
        "T10YIE": fred_series("T10YIE", constant(2.2)),
        "DFII10": fred_series("DFII10", constant(1.5)),
        "DGS10": fred_series("DGS10", constant(5.0, end=yesterday)),
        "WALCL": fred_series("WALCL", daily([6_700_000.0] * 6, step=7), unit="USD mn", frequency="weekly"),
        "SAHMREALTIME": fred_series(
            "SAHMREALTIME",
            (Observation("2026-09-01", 0.10), Observation("2026-10-01", 0.20), Observation("2026-11-01", 0.33)),
            unit="pp", frequency="monthly",
        ),
    })
    yahoo = FakeYahooClient(
        {"HG=F": [5.0] * 40, "GC=F": [4000.0] * 40, "SI=F": [50.0] * 40, "HYG": [76.0] * 40, "IEF": [91.2] * 40},
        default=[100.0 + index for index in range(40)],
    )
    providers = dict(fred=fred, yahoo_client=yahoo)
    providers.update(overrides)
    return offline_sources(**providers)


class OfflineEndToEndTests(unittest.TestCase):
    def test_ai_bubble_snapshot(self) -> None:
        result = snapshot("ai_bubble", sources=realistic_sources())
        self.assertEqual(result.topic, "ai_bubble")
        self.assertEqual(result.errors, {})
        ids = [card.id for card in result.cards]
        self.assertEqual(
            ids,
            ["gpu_h100_vastai", "gpu_h100_akash", "gpu_a100_vastai", "gpu_rtx4090_vastai",
             "gpu_cloud_h100_median", "gpu_cloud_h100_min", "gpu_cloud_h200_median", "gpu_cloud_h200_min",
             "gpu_cloud_b200_median", "gpu_cloud_b200_min", "openrouter_frontier_median",
             "openrouter_frontier_floor", "openrouter_flagship_median", "yahoo_nvda",
             "yahoo_smh", "hl_perp_nvda", "finra_short_nvda", "form4_nvda", "cftc_tff_nq", "cboe_vix",
             "cboe_skew", "polymarket_101"],
        )
        self.assertEqual([card.id for card in result.derived_cards], ["vix_term_structure", "hy_oas"])
        self.assertIn("contango", result.card("vix_term_structure").context)
        self.assertIn("n=16 offers", result.card("gpu_h100_vastai").summary_line)
        self.assertTrue(any(note.startswith("GPU spot caveat:") for note in result.notes))
        self.assertTrue(any(note.startswith("GPU cloud caveat:") for note in result.notes))
        self.assertTrue(any(note.startswith("Token price caveat:") for note in result.notes))
        self.assertEqual(result.stale_cards, [])
        self.assertIsNone(result.card("fred_bamlh0a0hym2"))  # fetched as an input only

    def test_recession_snapshot(self) -> None:
        result = snapshot("recession", sources=realistic_sources())
        self.assertEqual(result.errors, {})
        self.assertEqual(
            [card.id for card in result.cards],
            ["fred_bamlc0a0cm", "fred_sahmrealtime", "fred_gdpnow", "fred_nfci", "cboe_vix", "polymarket_101",
             "manifold_m1", "manifold_m2", "zillow_zori_yoy", "zillow_zori", "zillow_zhvi_yoy", "zillow_zhvi",
             "real_dry_bulk"],
        )
        self.assertEqual(
            [card.id for card in result.derived_cards],
            ["2s10s", "hy_oas", "vix_term_structure", "copper_gold", "hyg_ief"],
        )
        self.assertEqual(result.card("2s10s").direction, "falling")
        self.assertIn("flat curve", result.card("2s10s").context)
        self.assertAlmostEqual(result.card("copper_gold").latest, 1.25)
        self.assertAlmostEqual(result.card("hy_oas").latest, 3.6)
        self.assertEqual(result.card("hy_oas").direction, "rising")

    def test_every_topic_runs_offline_without_errors(self) -> None:
        for topic_id in TOPIC_IDS:
            with self.subTest(topic=topic_id):
                result = snapshot(topic_id, sources=realistic_sources())
                self.assertEqual(result.errors, {})
                self.assertGreaterEqual(len(result.cards), 5)
                self.assertEqual(len(result.derived_cards), len(resolve_topic(topic_id).derived))
                ids = [card.id for card in result.all_cards]
                self.assertEqual(len(ids), len(set(ids)))
                for card in result.all_cards:
                    self.assertLessEqual(len(card.summary_line), MAX_SUMMARY_CHARS)
                    self.assertFalse(card.stale, card.summary_line)
                json.dumps(result.to_dict())
                self.assertEqual(len(re.findall(r"^- ", result.to_prompt(), flags=re.M)), len(ids))

    def test_cross_market_cards_of_the_other_topics(self) -> None:
        china = snapshot("china_macro", sources=realistic_sources())
        spread = china.card("cn_us_10y_spread")
        self.assertAlmostEqual(spread.latest, 1.5454 - 5.0)
        self.assertTrue(spread.context.startswith("NEGATIVE"))
        crypto = snapshot("btc_crypto", sources=realistic_sources())
        liquidity = crypto.card("us_net_liquidity")
        self.assertIsNotNone(liquidity)
        self.assertEqual(liquidity.unit, "USD")
        gold = snapshot("gold", sources=realistic_sources())
        self.assertAlmostEqual(gold.card("gold_silver").latest, 80.0)
        self.assertEqual(
            [card.id for card in gold.derived_cards],
            ["real_yield_10y", "breakeven_10y", "gold_silver", "copper_gold"],
        )

    def test_energy_shipping_snapshot(self) -> None:
        result = snapshot("energy_shipping", sources=realistic_sources())
        self.assertEqual(result.errors, {})
        self.assertEqual(
            [card.id for card in result.cards],
            ["yahoo_bzf", "yahoo_clf", "real_ttf", "yahoo_ngf", "real_dry_bulk", "cn_fut_ec", "cn_fut_sc",
             "real_uranium", "yahoo_ura", "yahoo_bwet", "real_skew", "cboe_vix", "cftc_cot_crude_oil"],
        )
        self.assertEqual([card.id for card in result.derived_cards], ["vix_term_structure", "brent_wti_spread"])
        self.assertEqual(result.card("real_ttf").unit, "EUR/MWh")
        self.assertEqual(result.card("yahoo_ngf").unit, "USD/MMBtu")
        self.assertEqual(result.card("cn_fut_ec").unit, "pts")
        self.assertEqual(result.card("cn_fut_sc").unit, "CNY/bbl")
        self.assertEqual(result.card("brent_wti_spread").unit, "USD")
        self.assertEqual(result.stale_cards, [])

    def test_brent_wti_spread_reads_the_two_crude_legs(self) -> None:
        yahoo = FakeYahooClient({"BZ=F": [80.0] * 39 + [84.0], "CL=F": [76.0] * 40}, default=[100.0] * 40)
        result = snapshot("energy_shipping", sources=realistic_sources(yahoo_client=yahoo))
        spread = result.card("brent_wti_spread")
        self.assertAlmostEqual(spread.latest, 8.0)
        self.assertAlmostEqual(spread.delta_7d, 4.0)
        self.assertEqual(spread.direction, "rising")

    def test_v2_cards_in_the_other_topics(self) -> None:
        crypto = snapshot("btc_crypto", sources=realistic_sources())
        for card_id in ("crypto_oi_btc", "crypto_oi_funding_btc", "defi_stable_supply_apy", "btc_hashrate",
                        "btc_difficulty_next", "btc_fee_fastest"):
            self.assertIsNotNone(crypto.card(card_id), card_id)
        self.assertEqual([card.id for card in crypto.derived_cards], ["us_net_liquidity", "defi_sofr_spread"])
        spread = crypto.card("defi_sofr_spread")
        self.assertEqual(spread.unit, "pp")
        self.assertIn("DeFi supply APY 3.10% vs SOFR", spread.context)
        self.assertIsNone(crypto.card("fred_sofr"), "SOFR is fetched as an input only")
        gold = snapshot("gold", sources=realistic_sources())
        self.assertAlmostEqual(gold.card("shanghai_gold_premium").latest, 0.5)
        self.assertAlmostEqual(gold.card("shanghai_gold_premium_usd").latest, 20.0)
        china = snapshot("china_macro", sources=realistic_sources())
        self.assertEqual([card.id for card in china.cards if card.id.startswith("cn_fut_")],
                         ["cn_fut_ec", "cn_fut_lc", "cn_fut_lh", "cn_fut_rb", "cn_fut_cu"])
        self.assertIsNotNone(china.card("sge_au9999"))
        fed = snapshot("fed_rates", sources=realistic_sources())
        self.assertIsNotNone(fed.card("zillow_zori_yoy"))
        self.assertIsNone(fed.card("zillow_zhvi"), "the rates topic reads rents only")
        self.assertIsNotNone(snapshot("geopolitics", sources=realistic_sources()).card("real_ttf"))

    def test_geo_blocked_venue_degrades_the_crypto_snapshot_with_a_note(self) -> None:
        sources = realistic_sources(crypto_oi=FakeCryptoOi(blocked=BINANCE_451))
        result = snapshot("btc_crypto", sources=sources)
        self.assertEqual(result.errors, {}, "a 451 from one venue is not a failed signal")
        card = result.card("crypto_oi_btc")
        self.assertTrue(card.context.startswith("Binance geo-blocked (451), aggregated OKX+Bybit"))
        self.assertIn(
            "Crypto OI (BTC, ETH, SOL): Binance geo-blocked (451), aggregated OKX+Bybit. "
            "A total over fewer venues is not comparable with a full one.",
            result.notes,
        )

    def test_v2_outages_are_listed_not_fatal(self) -> None:
        sources = realistic_sources(
            crypto_oi=FakeCryptoOi(fail=True),
            china_futures=FakeChinaFutures(blank=("EC",)),
            forecast_crowd=FakeForecastCrowd(DEFAULT_FORECASTS[2:]),
            zillow=FakeZillow(fail=("zori", "zhvi")),
        )
        crypto = snapshot("btc_crypto", sources=sources)
        self.assertEqual(list(crypto.errors), ["perp_oi"])
        self.assertIsNotNone(crypto.card("btc_hashrate"))
        energy = snapshot("energy_shipping", sources=sources)
        self.assertEqual(energy.errors, {})
        self.assertIsNone(energy.card("cn_fut_ec"))
        self.assertIsNotNone(energy.card("cn_fut_sc"))
        self.assertTrue(any(note.startswith("China futures EC dropped:") for note in energy.notes))
        recession = snapshot("recession", sources=sources)
        self.assertEqual(list(recession.errors), ["crowd", "housing"])
        self.assertIn("Metaculus withholds", recession.errors["crowd"])
        self.assertIn("UNAVAILABLE (do not guess these): crowd (RuntimeError: no open crowd forecast", recession.to_prompt())
        self.assertIn("; housing (RuntimeError: Zillow ZORI unavailable", recession.to_prompt())

    def test_net_liquidity_degrades_to_the_drain_without_fed_assets(self) -> None:
        sources = realistic_sources(fred=FakeFred(fail=("WALCL",)))
        result = snapshot("btc_crypto", sources=sources)
        self.assertEqual(list(result.errors), ["fed_assets"])
        self.assertIsNone(result.card("us_net_liquidity"))
        self.assertIsNotNone(result.card("us_liquidity_drain"))

    def test_partial_outage_is_reported_not_fatal(self) -> None:
        sources = realistic_sources(
            cboe=FakeCboe(fail=("VIX", "VIX3M", "SKEW")),
            polymarket=FakePolymarket([]),
        )
        result = snapshot("ai_bubble", sources=sources)
        self.assertEqual(list(result.errors), ["volatility", "polymarket"])
        self.assertTrue(result.errors["volatility"].startswith("RuntimeError: CBOE VIX unavailable"))
        self.assertIn("AI bubble", result.errors["polymarket"])
        self.assertEqual([card.id for card in result.derived_cards], ["hy_oas"])
        self.assertIn("gpu_h100_vastai", [card.id for card in result.cards])
        self.assertIn("UNAVAILABLE (do not guess these): volatility", result.to_prompt())
        self.assertIn("## Unavailable signals", result.to_markdown())

    def test_identical_inputs_render_identically(self) -> None:
        first = snapshot("us_equities", sources=realistic_sources())
        second = snapshot("us_equities", sources=realistic_sources())
        self.assertEqual(first.cards, second.cards)
        self.assertEqual(first.derived_cards, second.derived_cards)
        self.assertEqual(first.notes, second.notes)
        self.assertEqual(first.to_prompt(), second.to_prompt())

    def test_rerunning_a_snapshot_weeks_later_marks_everything_dated_stale(self) -> None:
        later = TODAY + timedelta(days=45)
        result = snapshot("recession", sources=realistic_sources(today=later))
        stale_ids = {card.id for card in result.stale_cards}
        self.assertTrue({"cboe_vix", "fred_nfci", "2s10s", "hy_oas", "copper_gold"} <= stale_ids)
        self.assertIn("[STALE]", result.to_prompt())

    def test_one_snapshot_downloads_each_input_once(self) -> None:
        sources = realistic_sources()
        snapshot("geopolitics", sources=sources)
        symbols = [call[0] for call in sources.yahoo_client.calls]
        self.assertEqual(len(symbols), len(set(symbols)))
        self.assertEqual(sorted(symbols), ["BZ=F", "GC=F", "HG=F", "ITA", "SI=F"])


if __name__ == "__main__":
    unittest.main()

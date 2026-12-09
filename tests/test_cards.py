"""Offline tests for the deterministic signal-cards layer (digital_oracle/cards.py)."""

from __future__ import annotations

import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle import cards
from digital_oracle.cards import (
    BP_DEADBAND,
    FALLING,
    FLAT,
    MAX_SUMMARY_CHARS,
    PERCENT_DEADBAND,
    RISING,
    UNKNOWN,
    SignalCard,
    align_series,
    classify_direction,
    combine_series,
    default_deadband,
    format_cards_for_prompt,
    format_delta,
    format_number,
    format_value,
    is_stale,
    make_card,
    series_card,
)
from digital_oracle.providers._series import Observation

TODAY = date(2026, 12, 9)


def daily(values, *, end: date = TODAY, step: int = 1) -> tuple[Observation, ...]:
    """Observations ending on ``end``, ``step`` days apart, oldest first."""
    count = len(values)
    return tuple(
        Observation((end - timedelta(days=(count - 1 - index) * step)).isoformat(), float(value))
        for index, value in enumerate(values)
    )


def constant(value: float, days: int = 40, *, end: date = TODAY) -> tuple[Observation, ...]:
    return daily([value] * days, end=end)


def ramp(start: float, stop: float, days: int = 40, *, end: date = TODAY) -> tuple[Observation, ...]:
    step = (stop - start) / (days - 1)
    return daily([start + step * index for index in range(days)], end=end)


def card(**overrides) -> SignalCard:
    params = dict(
        card_id="demo",
        source="Demo source",
        title="Demo signal",
        latest=4.997,
        unit="%",
        as_of="2026-12-08",
        today=TODAY,
    )
    params.update(overrides)
    return make_card(
        params.pop("card_id"),
        params.pop("source"),
        params.pop("title"),
        params.pop("latest"),
        params.pop("unit"),
        params.pop("as_of"),
        **params,
    )


class DirectionDeadbandTests(unittest.TestCase):
    def test_4998_to_4997_percent_is_flat_never_falling(self) -> None:
        built = card(latest=4.997, delta_7d=4.997 - 4.998)
        self.assertEqual(built.direction, FLAT)
        self.assertNotIn("falling", built.summary_line)
        self.assertNotIn("rising", built.summary_line)
        self.assertIn("| flat", built.summary_line)

    def test_4997_to_4998_percent_is_flat_never_rising(self) -> None:
        built = card(latest=4.998, delta_7d=4.998 - 4.997)
        self.assertEqual(built.direction, FLAT)
        self.assertNotIn("rising", built.summary_line)

    def test_tiny_move_in_a_series_is_flat(self) -> None:
        observations = daily([4.998] * 39 + [4.997])
        built = series_card("y", "FRED", "Yield", observations, "%", today=TODAY)
        self.assertIsNotNone(built)
        assert built is not None
        self.assertAlmostEqual(built.delta_7d, -0.001)
        self.assertEqual(built.direction, FLAT)

    def test_move_outside_the_deadband_is_rising_or_falling(self) -> None:
        self.assertEqual(card(delta_7d=0.03).direction, RISING)
        self.assertEqual(card(delta_7d=-0.03).direction, FALLING)

    def test_move_just_inside_the_deadband_is_flat(self) -> None:
        self.assertEqual(card(delta_7d=0.019).direction, FLAT)
        self.assertEqual(card(delta_7d=-0.019).direction, FLAT)

    def test_deadband_is_configurable(self) -> None:
        self.assertEqual(card(delta_7d=0.05, deadband=0.1).direction, FLAT)
        self.assertEqual(card(delta_7d=0.05, deadband=0.01).direction, RISING)
        self.assertEqual(card(delta_7d=-0.5, deadband=1.0).direction, FLAT)

    def test_zero_change_is_flat_even_with_a_zero_deadband(self) -> None:
        self.assertEqual(card(delta_7d=0.0, deadband=0.0).direction, FLAT)

    def test_default_deadband_per_unit(self) -> None:
        self.assertEqual(default_deadband(4.0, "%"), PERCENT_DEADBAND)
        self.assertEqual(default_deadband(4.0, "pp"), PERCENT_DEADBAND)
        self.assertEqual(default_deadband(4.0, "% SAAR"), PERCENT_DEADBAND)
        self.assertEqual(default_deadband(120.0, "bp"), BP_DEADBAND)
        self.assertAlmostEqual(default_deadband(100.0, "USD"), 0.5)
        self.assertAlmostEqual(default_deadband(-200.0, "contracts"), 1.0)
        self.assertEqual(default_deadband(None, "USD"), 0.0)

    def test_prices_use_a_relative_half_percent_band(self) -> None:
        self.assertEqual(card(latest=100.0, unit="USD", delta_7d=0.4).direction, FLAT)
        self.assertEqual(card(latest=100.0, unit="USD", delta_7d=0.6).direction, RISING)
        self.assertEqual(card(latest=4000.0, unit="USD", delta_7d=-15.0).direction, FLAT)
        self.assertEqual(card(latest=4000.0, unit="USD", delta_7d=-25.0).direction, FALLING)

    def test_direction_falls_back_to_30d_with_a_wider_band(self) -> None:
        # 2bp weekly band doubles to 4bp for the 30-day window.
        self.assertEqual(card(delta_30d=0.03).direction, FLAT)
        self.assertEqual(card(delta_30d=0.05).direction, RISING)
        self.assertEqual(card(delta_30d=-0.05).direction, FALLING)

    def test_7d_change_takes_precedence_over_30d(self) -> None:
        built = card(delta_7d=0.0, delta_30d=1.0)
        self.assertEqual(built.direction, FLAT)
        self.assertEqual(card(delta_7d=-0.5, delta_30d=1.0).direction, FALLING)

    def test_no_delta_is_unknown_and_reads_trend_na(self) -> None:
        built = card()
        self.assertEqual(built.direction, UNKNOWN)
        self.assertIn("| trend n/a", built.summary_line)
        self.assertNotIn("unknown", built.summary_line)
        self.assertNotIn("7d", built.summary_line)
        self.assertNotIn("30d", built.summary_line)

    def test_classify_direction_edges(self) -> None:
        self.assertEqual(classify_direction(None, 1.0), UNKNOWN)
        self.assertEqual(classify_direction(0.5, -3.0), RISING)  # negative band acts as zero
        self.assertEqual(classify_direction(1.0, 1.0), RISING)  # the band edge itself counts
        self.assertEqual(classify_direction(-0.999, 1.0), FLAT)


class StalenessTests(unittest.TestCase):
    def test_old_data_is_stale_and_badged(self) -> None:
        built = card(as_of="2026-12-01", max_age_days=5, delta_7d=0.1)
        self.assertTrue(built.stale)
        self.assertTrue(built.summary_line.startswith("[STALE] "))
        self.assertIn("as of 2026-12-01", built.summary_line)

    def test_fresh_data_has_no_badge(self) -> None:
        built = card(as_of="2026-12-08", max_age_days=5)
        self.assertFalse(built.stale)
        self.assertNotIn("[STALE]", built.summary_line)

    def test_age_equal_to_the_budget_is_still_fresh(self) -> None:
        self.assertFalse(card(as_of="2026-12-04", max_age_days=5).stale)
        self.assertTrue(card(as_of="2026-12-03", max_age_days=5).stale)

    def test_budget_follows_the_source_cadence(self) -> None:
        self.assertTrue(card(as_of="2026-11-20", max_age_days=5).stale)
        self.assertFalse(card(as_of="2026-11-20", max_age_days=50).stale)
        self.assertEqual(card(max_age_days=50).max_age_days, 50)

    def test_missing_date_is_stale(self) -> None:
        built = card(as_of=None)
        self.assertTrue(built.stale)
        self.assertIsNone(built.as_of)
        self.assertIn("unknown date", built.summary_line)
        self.assertTrue(built.summary_line.startswith("[STALE]"))

    def test_garbage_date_is_stale(self) -> None:
        self.assertTrue(card(as_of="not-a-date-at-all").stale)
        self.assertTrue(card(as_of="12/08/2026").stale)
        self.assertTrue(card(as_of="").stale)

    def test_timestamp_is_truncated_to_its_date(self) -> None:
        built = card(as_of="2026-12-09T19:30:30Z")
        self.assertEqual(built.as_of, "2026-12-09")
        self.assertFalse(built.stale)
        self.assertIn("as of 2026-12-09,", built.summary_line)

    def test_is_stale_function(self) -> None:
        self.assertFalse(is_stale("2026-12-09", 0, today=TODAY))
        self.assertTrue(is_stale("2026-12-08", 0, today=TODAY))
        self.assertFalse(is_stale("2026-12-20", 1, today=TODAY))  # a future date is not stale
        self.assertTrue(is_stale(None, 100, today=TODAY))

    def test_same_card_flips_to_stale_as_today_moves_on(self) -> None:
        fresh = card(as_of="2026-12-08", today=date(2026, 12, 9))
        later = card(as_of="2026-12-08", today=date(2026, 12, 30))
        self.assertFalse(fresh.stale)
        self.assertTrue(later.stale)
        self.assertEqual(fresh.latest, later.latest)


class SummaryLineTests(unittest.TestCase):
    def test_line_carries_value_unit_date_source_changes_and_direction(self) -> None:
        built = card(
            title="US high-yield OAS",
            source="FRED BAMLH0A0HYM2",
            latest=3.6,
            delta_7d=0.09,
            delta_30d=0.18,
            context="normal; widening leads equity drawdowns",
        )
        self.assertEqual(
            built.summary_line,
            "US high-yield OAS: 3.60% (as of 2026-12-08, FRED BAMLH0A0HYM2) | 7d +0.090pp | "
            "30d +0.180pp | rising | normal; widening leads equity drawdowns",
        )

    def test_percent_changes_are_percentage_points(self) -> None:
        built = card(latest=42.3, delta_7d=31.7, delta_30d=-5.0, deadband=1.0)
        self.assertIn("7d +31.70pp", built.summary_line)
        self.assertIn("30d -5.00pp", built.summary_line)
        self.assertNotIn("+31.70%", built.summary_line)
        self.assertEqual(format_delta(0.0, "%"), "0pp")
        self.assertEqual(format_delta(None, "%"), "n/a")

    def test_usd_formatting(self) -> None:
        built = card(latest=885.747e9, unit="USD", delta_7d=-146.016e9, delta_30d=24.5e9)
        self.assertIn(": $885.7B (", built.summary_line)
        self.assertIn("7d -$146.0B", built.summary_line)
        self.assertIn("30d +$24.5B", built.summary_line)
        self.assertEqual(format_value(-22.05, "USD", signed=True), "-$22.05")
        self.assertEqual(format_value(110.8, "USD", signed=True), "+$110.8")
        self.assertEqual(format_value(5.85e12, "USD"), "$5.85T")
        self.assertEqual(format_value(281e6, "USD"), "$281.0M")
        self.assertEqual(format_value(-319.1e6, "USD"), "-$319.1M")

    def test_counts_have_no_decimals(self) -> None:
        built = card(latest=-868.0, unit="contracts", delta_7d=73.0, delta_30d=1723.0, deadband=10.0)
        self.assertIn(": -868 contracts (", built.summary_line)
        self.assertIn("7d +73 contracts", built.summary_line)
        self.assertIn("30d +1,723 contracts", built.summary_line)
        self.assertEqual(format_value(-248360.0, "contracts"), "-248,360 contracts")
        self.assertEqual(format_value(-1.2e6, "contracts"), "-1.2M contracts")

    def test_precision_fixes_displayed_decimals_but_not_stored_numbers(self) -> None:
        built = card(latest=6.70813, unit="CNY", delta_7d=0.0002, delta_30d=-0.0107, deadband=0.005, precision=4)
        self.assertIn(": 6.7081 CNY (", built.summary_line)
        self.assertIn("7d +0.0002 CNY", built.summary_line)
        self.assertIn("30d -0.0107 CNY", built.summary_line)
        self.assertEqual(built.latest, 6.70813)
        self.assertEqual(built.delta_30d, -0.0107)

    def test_precision_on_a_percentage(self) -> None:
        built = card(latest=1.5454, delta_7d=-0.0063, precision=3)
        self.assertIn(": 1.545% (", built.summary_line)
        self.assertIn("7d -0.006pp", built.summary_line)

    def test_unit_spacing(self) -> None:
        self.assertEqual(format_value(0.957, "x"), "0.957x")
        self.assertEqual(format_value(21.83, "pts"), "21.83 pts")
        self.assertEqual(format_value(3.4, "USD/GPU-hr"), "3.40 USD/GPU-hr")
        self.assertEqual(format_value(12.5, ""), "12.50")
        self.assertEqual(format_value(None, "USD"), "n/a")

    def test_format_number_scales(self) -> None:
        cases = {
            1.234e12: "1.23T",
            885.7e9: "885.7B",
            3.5e6: "3.5M",
            49625.4: "49,625",
            3790.3: "3,790.3",
            3023.0: "3,023",
            145.27: "145.3",
            4.977: "4.98",
            0.0195: "0.019",  # round-half-even on the binary value
            0.0006: "0.0006",
            0.0: "0",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(format_number(value), expected)
        self.assertEqual(format_number(None), "n/a")
        self.assertEqual(format_number(2.5, signed=True), "+2.50")
        self.assertEqual(format_number(-2.5, signed=True), "-2.50")

    def test_long_context_is_trimmed_with_an_ellipsis(self) -> None:
        built = card(delta_7d=0.1, delta_30d=0.2, context="lorem ipsum dolor sit amet " * 30)
        self.assertLessEqual(len(built.summary_line), MAX_SUMMARY_CHARS)
        self.assertTrue(built.summary_line.endswith("…"))
        self.assertGreater(len(built.summary_line), MAX_SUMMARY_CHARS - 10)

    def test_short_context_is_kept_whole(self) -> None:
        built = card(delta_7d=0.1, context="short note")
        self.assertTrue(built.summary_line.endswith("| short note"))

    def test_context_is_dropped_when_there_is_no_room(self) -> None:
        built = card(title="T" * 250, context="this context cannot fit anywhere")
        self.assertNotIn("this context", built.summary_line)
        self.assertEqual(built.context, "this context cannot fit anywhere")

    def test_typical_cards_land_between_150_and_250_chars(self) -> None:
        typical = [
            card(
                title="US high-yield OAS", source="FRED BAMLH0A0HYM2", latest=3.6, delta_7d=0.09, delta_30d=0.18,
                context="normal; 1y range 2.60-3.77%. Widening leads equity drawdowns",
            ),
            card(
                title="Treasury General Account (TGA)", source="Treasury DTS", latest=885.7e9, unit="USD",
                delta_7d=-146e9, delta_30d=-24.6e9,
                context="government cash at the Fed: rising = liquidity drained from banks, "
                        "falling = Treasury spending cash back into the system",
            ),
            card(
                title="H100 spot rental, median", source="vast.ai", latest=3.4, unit="USD/GPU-hr",
                as_of="2026-12-09",
                context="p25 $2.99 / p75 $3.89; n=16 offers (verified hosts only); thin spot market, "
                        "excludes hyperscaler contracts; live ask, no history yet",
            ),
        ]
        for built in typical:
            with self.subTest(card=built.title):
                self.assertGreaterEqual(len(built.summary_line), 150)
                self.assertLessEqual(len(built.summary_line), 250)


class PromptFormattingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fresh = card(card_id="a", title="Fresh one", delta_7d=0.1)
        self.stale = card(card_id="b", title="Old one", as_of="2026-10-01")

    def test_one_line_per_card_under_a_header(self) -> None:
        text = format_cards_for_prompt([self.fresh, self.stale])
        lines = text.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("SIGNAL CARDS"))
        self.assertIn("deterministically", lines[0])
        self.assertIn("[STALE]", lines[0])  # the legend explains the badge
        self.assertEqual(lines[1], f"- {self.fresh.summary_line}")
        self.assertEqual(lines[2], f"- {self.stale.summary_line}")

    def test_stale_badge_is_visible_on_the_card_line(self) -> None:
        lines = format_cards_for_prompt([self.fresh, self.stale], header=False).splitlines()
        self.assertEqual(len(lines), 2)
        self.assertFalse(lines[0].startswith("- [STALE]"))
        self.assertTrue(lines[1].startswith("- [STALE] Old one"))
        self.assertIn("as of 2026-10-01", lines[1])

    def test_empty_list(self) -> None:
        self.assertEqual(format_cards_for_prompt([]), "(no signal cards)")
        self.assertEqual(format_cards_for_prompt(iter(())), "(no signal cards)")

    def test_accepts_any_iterable(self) -> None:
        text = format_cards_for_prompt(c for c in (self.fresh,))
        self.assertIn(self.fresh.summary_line, text)

    def test_to_dict_round_trips_and_is_json_serializable(self) -> None:
        payload = self.fresh.to_dict()
        self.assertEqual(
            set(payload),
            {"id", "source", "title", "latest", "unit", "as_of", "stale", "delta_7d", "delta_30d",
             "direction", "context", "summary_line", "max_age_days"},
        )
        self.assertEqual(SignalCard(**json.loads(json.dumps(payload))), self.fresh)

    def test_card_is_immutable(self) -> None:
        with self.assertRaises(Exception):
            self.fresh.latest = 1.0  # type: ignore[misc]


class SeriesCardTests(unittest.TestCase):
    def test_empty_series_gives_no_card(self) -> None:
        self.assertIsNone(series_card("x", "s", "t", (), "%", today=TODAY))

    def test_latest_date_and_changes_come_from_the_series(self) -> None:
        observations = ramp(1.0, 4.9, days=40)  # +0.1 per day
        built = series_card("x", "Src", "Ramp", observations, "%", today=TODAY)
        assert built is not None
        self.assertAlmostEqual(built.latest, 4.9)
        self.assertEqual(built.as_of, TODAY.isoformat())
        self.assertAlmostEqual(built.delta_7d, 0.7)
        self.assertAlmostEqual(built.delta_30d, 3.0)
        self.assertEqual(built.direction, RISING)
        self.assertFalse(built.stale)

    def test_single_observation_has_no_trend(self) -> None:
        built = series_card("x", "Src", "One", daily([2.0]), "%", today=TODAY)
        assert built is not None
        self.assertIsNone(built.delta_7d)
        self.assertIsNone(built.delta_30d)
        self.assertEqual(built.direction, UNKNOWN)

    def test_series_that_stopped_updating_is_stale(self) -> None:
        observations = constant(2.0, end=TODAY - timedelta(days=20))
        built = series_card("x", "Src", "Dead feed", observations, "%", max_age_days=6, today=TODAY)
        assert built is not None
        self.assertTrue(built.stale)
        self.assertIn("[STALE]", built.summary_line)

    def test_monthly_series_only_reports_a_30d_change(self) -> None:
        observations = (
            Observation("2026-09-01", 0.10),
            Observation("2026-10-01", 0.20),
            Observation("2026-11-01", 0.33),
        )
        built = series_card("sahm", "FRED", "Sahm", observations, "pp", max_age_days=50, today=TODAY)
        assert built is not None
        self.assertIsNone(built.delta_7d)
        self.assertAlmostEqual(built.delta_30d, 0.13)
        self.assertEqual(built.direction, RISING)


class AlignmentTests(unittest.TestCase):
    def test_strict_join_keeps_only_common_dates(self) -> None:
        left = (Observation("2026-12-01", 1.0), Observation("2026-12-02", 2.0), Observation("2026-12-03", 3.0))
        right = (Observation("2026-12-01", 10.0), Observation("2026-12-03", 30.0))
        rows = align_series([left, right], max_fill_days=0)
        self.assertEqual(rows, [("2026-12-01", (1.0, 10.0)), ("2026-12-03", (3.0, 30.0))])

    def test_forward_fill_bridges_short_gaps(self) -> None:
        left = (Observation("2026-12-01", 1.0), Observation("2026-12-02", 2.0), Observation("2026-12-03", 3.0))
        right = (Observation("2026-12-01", 10.0), Observation("2026-12-03", 30.0))
        rows = align_series([left, right], max_fill_days=2)
        self.assertEqual(rows[1], ("2026-12-02", (2.0, 10.0)))
        self.assertEqual(len(rows), 3)

    def test_rows_start_only_once_every_leg_has_a_value(self) -> None:
        left = daily([1, 2, 3, 4, 5])
        right = daily([30, 40, 50])
        rows = align_series([left, right])
        self.assertEqual(rows[0][0], right[0].date)
        self.assertEqual(len(rows), 3)

    def test_a_leg_that_stopped_updating_ends_the_joined_series(self) -> None:
        live = daily(range(20))
        dead = daily(range(10), end=TODAY - timedelta(days=10))
        rows = align_series([live, dead], max_fill_days=4)
        self.assertEqual(rows[-1][0], (TODAY - timedelta(days=6)).isoformat())
        self.assertEqual(rows[-1][1][1], 9.0)  # carried, but only four days

    def test_each_leg_has_its_own_fill_limit(self) -> None:
        daily_leg = daily(range(15))
        weekly_leg = (Observation((TODAY - timedelta(days=8)).isoformat(), 100.0),)
        self.assertEqual(align_series([daily_leg, weekly_leg], max_fill_days=[5, 5])[-1][0],
                         (TODAY - timedelta(days=3)).isoformat())
        self.assertEqual(align_series([daily_leg, weekly_leg], max_fill_days=[5, 9])[-1][0], TODAY.isoformat())

    def test_empty_leg_gives_no_rows(self) -> None:
        self.assertEqual(align_series([daily([1, 2]), ()]), [])
        self.assertEqual(align_series([]), [])

    def test_fill_list_must_match_the_legs(self) -> None:
        with self.assertRaises(ValueError):
            align_series([daily([1]), daily([2])], max_fill_days=[1])

    def test_combine_series_applies_the_function_and_drops_rejected_rows(self) -> None:
        top = daily([10.0, 20.0, 30.0])
        bottom = daily([2.0, 0.0, 5.0])
        ratio = combine_series([top, bottom], lambda a, b: a / b)
        self.assertEqual([row.value for row in ratio], [5.0, 6.0])  # division by zero dropped
        kept = combine_series([top, bottom], lambda a, b: None if b == 5.0 else a + b)
        self.assertEqual([row.value for row in kept], [12.0, 20.0])
        self.assertEqual(ratio[-1].date, TODAY.isoformat())


class CurveAndRatesCardTests(unittest.TestCase):
    def test_2s10s_regimes(self) -> None:
        cases = {-0.30: "INVERTED", 0.10: "flat curve", 0.50: "normally sloped", 1.50: "steep"}
        for level, expected in cases.items():
            with self.subTest(level=level):
                built = cards.curve_2s10s_card(constant(level), today=TODAY)
                assert built is not None
                self.assertEqual(built.id, "2s10s")
                self.assertEqual(built.unit, "pp")
                self.assertIn(expected, built.context)

    def test_2s10s_reports_the_range_and_direction(self) -> None:
        built = cards.curve_2s10s_card(ramp(0.74, 0.18), today=TODAY)
        assert built is not None
        self.assertIn("1y range +0.18 to +0.74pp", built.context)
        self.assertEqual(built.direction, FALLING)
        self.assertEqual(built.source, "FRED T10Y2Y")
        self.assertIsNone(cards.curve_2s10s_card((), today=TODAY))

    def test_breakeven_regimes(self) -> None:
        cases = {1.5: "below target", 2.2: "anchored", 2.8: "elevated"}
        for level, expected in cases.items():
            with self.subTest(level=level):
                built = cards.breakeven_inflation_card(constant(level), today=TODAY)
                assert built is not None
                self.assertEqual(built.id, "breakeven_10y")
                self.assertIn(expected, built.context)
                self.assertEqual(built.direction, FLAT)
        self.assertIsNone(cards.breakeven_inflation_card((), today=TODAY))

    def test_real_yield_regimes(self) -> None:
        cases = {-0.5: "negative", 0.5: "low", 1.5: "positive", 2.9: "restrictive"}
        for level, expected in cases.items():
            with self.subTest(level=level):
                built = cards.real_yield_card(constant(level), today=TODAY)
                assert built is not None
                self.assertEqual(built.id, "real_yield_10y")
                self.assertTrue(built.context.startswith(expected))
        self.assertIsNone(cards.real_yield_card((), today=TODAY))

    def test_hy_oas_regimes_and_range(self) -> None:
        cases = {3.0: "tight", 4.0: "normal", 6.0: "stressed", 9.0: "crisis-level"}
        for level, expected in cases.items():
            with self.subTest(level=level):
                built = cards.hy_oas_card(constant(level), today=TODAY)
                assert built is not None
                self.assertEqual(built.id, "hy_oas")
                self.assertTrue(built.context.startswith(expected))
        widening = cards.hy_oas_card(ramp(2.6, 3.77), today=TODAY)
        assert widening is not None
        self.assertIn("1y range 2.60-3.77%", widening.context)
        self.assertEqual(widening.direction, RISING)
        self.assertIsNone(cards.hy_oas_card((), today=TODAY))

    def test_rates_cards_go_stale_after_six_days(self) -> None:
        old = constant(2.0, end=TODAY - timedelta(days=7))
        for build in (cards.curve_2s10s_card, cards.breakeven_inflation_card, cards.real_yield_card, cards.hy_oas_card):
            with self.subTest(card=build.__name__):
                built = build(old, today=TODAY)
                assert built is not None
                self.assertTrue(built.stale)


class VixTermStructureCardTests(unittest.TestCase):
    def test_contango(self) -> None:
        built = cards.vix_term_structure_card(constant(18.0), constant(20.0), today=TODAY)
        assert built is not None
        self.assertEqual(built.id, "vix_term_structure")
        self.assertAlmostEqual(built.latest, 0.9)
        self.assertEqual(built.unit, "x")
        self.assertIn("contango", built.context)
        self.assertIn("VIX 18.00 vs VIX3M 20.00", built.context)
        self.assertEqual(built.direction, FLAT)

    def test_backwardation(self) -> None:
        built = cards.vix_term_structure_card(constant(30.0), constant(25.0), today=TODAY)
        assert built is not None
        self.assertAlmostEqual(built.latest, 1.2)
        self.assertIn("BACKWARDATION", built.context)

    def test_flat_band_around_one(self) -> None:
        built = cards.vix_term_structure_card(constant(20.0), constant(20.2), today=TODAY)
        assert built is not None
        self.assertIn("flat term structure", built.context)
        wide = cards.vix_term_structure_card(constant(20.0), constant(20.2), flat_band=0.001, today=TODAY)
        assert wide is not None
        self.assertIn("contango", wide.context)

    def test_join_is_strict_on_dates(self) -> None:
        vix = daily([20.0] * 10 + [40.0])  # VIX has printed today, VIX3M has not
        vix3m = constant(25.0, days=10, end=TODAY - timedelta(days=1))
        built = cards.vix_term_structure_card(vix, vix3m, today=TODAY)
        assert built is not None
        self.assertEqual(built.as_of, (TODAY - timedelta(days=1)).isoformat())
        self.assertAlmostEqual(built.latest, 0.8)

    def test_no_common_dates_or_missing_leg_gives_no_card(self) -> None:
        self.assertIsNone(
            cards.vix_term_structure_card(daily([20.0]), daily([22.0], end=TODAY - timedelta(days=1)), today=TODAY)
        )
        self.assertIsNone(cards.vix_term_structure_card((), constant(20.0), today=TODAY))
        self.assertIsNone(cards.vix_term_structure_card(constant(20.0), (), today=TODAY))

    def test_direction_needs_a_two_point_ratio_move(self) -> None:
        far = constant(20.0)
        small = cards.vix_term_structure_card(daily([18.0] * 39 + [18.2]), far, today=TODAY)
        large = cards.vix_term_structure_card(daily([18.0] * 39 + [19.0]), far, today=TODAY)
        assert small is not None and large is not None
        self.assertEqual(small.direction, FLAT)  # +0.01x
        self.assertEqual(large.direction, RISING)  # +0.05x


class RatioCardTests(unittest.TestCase):
    def test_copper_gold_is_scaled_by_1000(self) -> None:
        built = cards.copper_gold_card(constant(5.0), constant(4000.0), today=TODAY)
        assert built is not None
        self.assertEqual(built.id, "copper_gold")
        self.assertAlmostEqual(built.latest, 1.25)
        self.assertIn("x1000", built.title)
        self.assertIn("growth metal vs fear metal", built.context)

    def test_copper_gold_direction_follows_the_ratio(self) -> None:
        built = cards.copper_gold_card(ramp(6.0, 5.0), constant(4000.0), today=TODAY)
        assert built is not None
        self.assertEqual(built.direction, FALLING)
        self.assertLess(built.delta_30d, 0)

    def test_gold_silver_regimes(self) -> None:
        cases = {40.0: "high", 57.0: "normal range", 80.0: "low"}  # silver price, gold fixed at 4000
        for silver, expected in cases.items():
            with self.subTest(silver=silver):
                built = cards.gold_silver_card(constant(4000.0), constant(silver), today=TODAY)
                assert built is not None
                self.assertEqual(built.id, "gold_silver")
                self.assertAlmostEqual(built.latest, 4000.0 / silver)
                self.assertTrue(built.context.startswith(expected))

    def test_hyg_ief(self) -> None:
        built = cards.hyg_ief_card(constant(76.0), constant(91.2), today=TODAY)
        assert built is not None
        self.assertEqual(built.id, "hyg_ief")
        self.assertAlmostEqual(built.latest, 76.0 / 91.2)
        self.assertIn("credit", built.context)

    def test_generic_ratio_card(self) -> None:
        built = cards.ratio_card("r", "A over B", constant(9.0), constant(3.0), source="test", scale=10.0,
                                 unit="x", context="note", today=TODAY)
        assert built is not None
        self.assertAlmostEqual(built.latest, 30.0)
        self.assertEqual(built.source, "test")
        self.assertEqual(built.context, "note")

    def test_ratio_cards_need_both_legs(self) -> None:
        self.assertIsNone(cards.copper_gold_card((), constant(4000.0), today=TODAY))
        self.assertIsNone(cards.gold_silver_card(constant(4000.0), (), today=TODAY))
        self.assertIsNone(cards.hyg_ief_card((), (), today=TODAY))

    def test_ratio_bridges_a_holiday_on_one_leg(self) -> None:
        numerator = daily([5.0] * 10)
        denominator = tuple(row for row in daily([4000.0] * 10) if row.date != TODAY.isoformat())
        built = cards.copper_gold_card(numerator, denominator, today=TODAY)
        assert built is not None
        self.assertEqual(built.as_of, TODAY.isoformat())


class CnUsSpreadCardTests(unittest.TestCase):
    def test_negative_spread(self) -> None:
        built = cards.cn_us_10y_spread_card(constant(1.55), constant(5.01), today=TODAY)
        assert built is not None
        self.assertEqual(built.id, "cn_us_10y_spread")
        self.assertAlmostEqual(built.latest, -3.46)
        self.assertEqual(built.unit, "pp")
        self.assertTrue(built.context.startswith("NEGATIVE"))
        self.assertIn("CGB 10Y 1.55% vs UST 10Y 5.01%", built.context)

    def test_positive_spread(self) -> None:
        built = cards.cn_us_10y_spread_card(constant(3.2), constant(1.5), today=TODAY)
        assert built is not None
        self.assertAlmostEqual(built.latest, 1.7)
        self.assertTrue(built.context.startswith("positive"))

    def test_mismatched_calendars_still_join(self) -> None:
        china = constant(1.55, days=10)  # printed today
        us = constant(5.0, days=10, end=TODAY - timedelta(days=2))  # FRED lags two days
        built = cards.cn_us_10y_spread_card(china, us, today=TODAY)
        assert built is not None
        self.assertEqual(built.as_of, TODAY.isoformat())
        self.assertAlmostEqual(built.latest, -3.45)
        self.assertFalse(built.stale)

    def test_a_leg_a_week_behind_ends_the_spread_there(self) -> None:
        china = constant(1.55, days=20)
        us = constant(5.0, days=5, end=TODAY - timedelta(days=12))
        built = cards.cn_us_10y_spread_card(china, us, today=TODAY)
        assert built is not None
        self.assertEqual(built.as_of, (TODAY - timedelta(days=7)).isoformat())
        self.assertTrue(built.stale)

    def test_missing_leg(self) -> None:
        self.assertIsNone(cards.cn_us_10y_spread_card((), constant(5.0), today=TODAY))
        self.assertIsNone(cards.cn_us_10y_spread_card(constant(1.5), (), today=TODAY))


class NetLiquidityCardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tga = constant(900e9, days=40)
        self.rrp = constant(100e9, days=40)
        self.assets = daily([6.7e12] * 6, step=7)  # weekly, last print today

    def test_with_fed_assets_it_is_assets_minus_tga_minus_rrp(self) -> None:
        built = cards.net_liquidity_card(self.tga, self.rrp, self.assets, today=TODAY)
        assert built is not None
        self.assertEqual(built.id, "us_net_liquidity")
        self.assertAlmostEqual(built.latest, 6.7e12 - 900e9 - 100e9)
        self.assertEqual(built.unit, "USD")
        self.assertIn("Fed assets $6.70T minus TGA $900.0B + ON RRP $100.0B", built.context)
        self.assertIn("$5.70T", built.summary_line)

    def test_without_fed_assets_it_is_the_drain(self) -> None:
        for assets in (None, ()):
            with self.subTest(assets=assets):
                built = cards.net_liquidity_card(self.tga, self.rrp, assets, today=TODAY)
                assert built is not None
                self.assertEqual(built.id, "us_liquidity_drain")
                self.assertAlmostEqual(built.latest, 1000e9)
                self.assertIn("DRAINED", built.context)
                self.assertIn("TGA $900.0B + ON RRP $100.0B", built.context)

    def test_falling_tga_raises_net_liquidity(self) -> None:
        tga = ramp(1000e9, 800e9, days=40)
        net = cards.net_liquidity_card(tga, self.rrp, self.assets, today=TODAY)
        drain = cards.net_liquidity_card(tga, self.rrp, today=TODAY)
        assert net is not None and drain is not None
        self.assertEqual(net.direction, RISING)
        self.assertEqual(drain.direction, FALLING)
        self.assertGreater(net.delta_7d, 0)
        self.assertLess(drain.delta_7d, 0)

    def test_weekly_balance_sheet_is_carried_between_prints(self) -> None:
        assets = daily([6.7e12] * 6, step=7, end=TODAY - timedelta(days=6))
        built = cards.net_liquidity_card(self.tga, self.rrp, assets, today=TODAY)
        assert built is not None
        self.assertEqual(built.id, "us_net_liquidity")
        self.assertEqual(built.as_of, TODAY.isoformat())

    def test_falls_back_to_the_drain_when_assets_cannot_be_joined(self) -> None:
        assets = daily([6.7e12] * 3, step=7, end=TODAY - timedelta(days=200))
        built = cards.net_liquidity_card(self.tga, self.rrp, assets, today=TODAY)
        assert built is not None
        self.assertEqual(built.id, "us_liquidity_drain")

    def test_missing_leg_gives_no_card(self) -> None:
        self.assertIsNone(cards.net_liquidity_card((), self.rrp, self.assets, today=TODAY))
        self.assertIsNone(cards.net_liquidity_card(self.tga, (), self.assets, today=TODAY))
        self.assertIsNone(cards.net_liquidity_card((), (), today=TODAY))


class DeterminismTests(unittest.TestCase):
    def test_same_inputs_give_identical_cards(self) -> None:
        def build() -> list[SignalCard | None]:
            return [
                cards.curve_2s10s_card(ramp(0.7, 0.2), today=TODAY),
                cards.hy_oas_card(ramp(2.6, 3.6), today=TODAY),
                cards.vix_term_structure_card(ramp(15, 22), ramp(18, 23), today=TODAY),
                cards.copper_gold_card(ramp(5, 5.6), ramp(4100, 3800), today=TODAY),
                cards.gold_silver_card(ramp(4100, 3800), ramp(52, 46), today=TODAY),
                cards.hyg_ief_card(ramp(78, 76), ramp(90, 91), today=TODAY),
                cards.cn_us_10y_spread_card(ramp(1.6, 1.55), ramp(4.8, 5.0), today=TODAY),
                cards.net_liquidity_card(ramp(1e12, 9e11), ramp(5e9, 3e8), daily([6.7e12] * 6, step=7), today=TODAY),
                make_card("m", "s", "t", 1.0, "%", "2026-12-08", delta_7d=0.5, today=TODAY),
            ]

        first, second = build(), build()
        self.assertTrue(all(item is not None for item in first))
        self.assertEqual(first, second)
        self.assertEqual(format_cards_for_prompt(first), format_cards_for_prompt(second))

    def test_ids_of_derived_cards_are_unique(self) -> None:
        built = [
            cards.curve_2s10s_card(constant(0.2), today=TODAY),
            cards.breakeven_inflation_card(constant(2.1), today=TODAY),
            cards.real_yield_card(constant(2.0), today=TODAY),
            cards.hy_oas_card(constant(3.6), today=TODAY),
            cards.vix_term_structure_card(constant(20), constant(22), today=TODAY),
            cards.copper_gold_card(constant(5), constant(4000), today=TODAY),
            cards.gold_silver_card(constant(4000), constant(50), today=TODAY),
            cards.hyg_ief_card(constant(76), constant(91), today=TODAY),
            cards.cn_us_10y_spread_card(constant(1.5), constant(5), today=TODAY),
            cards.net_liquidity_card(constant(9e11), constant(1e9), today=TODAY),
        ]
        ids = [item.id for item in built if item is not None]
        self.assertEqual(len(ids), 10)
        self.assertEqual(len(set(ids)), 10)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.providers._series import (
    Observation,
    age_in_days,
    delta_over_days,
    parse_iso_date,
    parse_us_date,
    pct_change,
    percentile,
    sorted_observations,
    utc_date_from_epoch,
    utc_iso_from_epoch,
    value_on_or_before,
)


def obs(*rows: tuple[str, float]) -> tuple[Observation, ...]:
    return tuple(Observation(day, value) for day, value in rows)


DAILY = obs(
    ("2026-11-06", 3.40),
    ("2026-11-09", 3.42),
    ("2026-11-30", 3.60),
    ("2026-12-01", 3.51),
    ("2026-12-02", 3.48),
    ("2026-12-07", 3.63),
    ("2026-12-08", 3.60),
)


class DateParsingTests(unittest.TestCase):
    def test_parse_iso_date_accepts_dates_and_timestamps(self) -> None:
        self.assertEqual(parse_iso_date("2026-12-08"), date(2026, 12, 8))
        self.assertEqual(parse_iso_date("2026-12-01T00:00:00.000"), date(2026, 12, 1))

    def test_parse_iso_date_rejects_garbage(self) -> None:
        for bad in (None, 20261208, "", "2026-12", "12/08/2026", "2026-13-40", "09 Dec 2026"):
            with self.subTest(value=bad):
                self.assertIsNone(parse_iso_date(bad))

    def test_parse_us_date(self) -> None:
        self.assertEqual(parse_us_date("12/08/2026"), "2026-12-08")
        self.assertEqual(parse_us_date(" 01/02/1990 "), "1990-01-02")

    def test_parse_us_date_rejects_garbage(self) -> None:
        for bad in (None, "", "2026-12-08", "13/40/2026", "DATE"):
            with self.subTest(value=bad):
                self.assertIsNone(parse_us_date(bad))

    def test_epoch_helpers(self) -> None:
        # 2026-12-09 05:00:00 UTC — midnight in New York (gmtoffset -18000).
        stamp = 1796792400
        self.assertEqual(utc_date_from_epoch(stamp), "2026-12-09")
        self.assertEqual(utc_iso_from_epoch(stamp), "2026-12-09T05:00:00Z")

    def test_epoch_offset_moves_the_date_into_the_exchange_day(self) -> None:
        # 2026-12-09 02:00 UTC is still 8 December in Chicago.
        stamp = 1796792400 - 3 * 3600
        self.assertEqual(utc_date_from_epoch(stamp), "2026-12-09")
        self.assertEqual(utc_date_from_epoch(stamp, offset_seconds=-21600), "2026-12-08")


class SortedObservationsTests(unittest.TestCase):
    def test_sorts_oldest_first(self) -> None:
        rows = sorted_observations(obs(("2026-12-08", 3.0), ("2026-12-01", 1.0), ("2026-12-04", 2.0)))
        self.assertEqual([row.date for row in rows], ["2026-12-01", "2026-12-04", "2026-12-08"])

    def test_later_duplicate_wins(self) -> None:
        rows = sorted_observations(obs(("2026-12-08", 3.0), ("2026-12-08", 9.0)))
        self.assertEqual(rows, obs(("2026-12-08", 9.0)))

    def test_accepts_generators_and_empty_input(self) -> None:
        self.assertEqual(sorted_observations(row for row in ()), ())
        self.assertIsInstance(sorted_observations(iter(DAILY)), tuple)


class ValueOnOrBeforeTests(unittest.TestCase):
    def test_exact_match(self) -> None:
        self.assertEqual(value_on_or_before(DAILY, date(2026, 12, 1)), Observation("2026-12-01", 3.51))

    def test_falls_back_to_the_previous_observation_over_a_gap(self) -> None:
        # 5 and 6 December are a weekend: Friday's row is missing too.
        self.assertEqual(value_on_or_before(DAILY, date(2026, 12, 6)), Observation("2026-12-02", 3.48))

    def test_none_before_the_first_observation(self) -> None:
        self.assertIsNone(value_on_or_before(DAILY, date(2026, 11, 5)))

    def test_after_the_last_observation_returns_the_last(self) -> None:
        self.assertEqual(value_on_or_before(DAILY, date(2027, 1, 1)), DAILY[-1])


class DeltaOverDaysTests(unittest.TestCase):
    def test_seven_day_delta_uses_the_row_a_week_back(self) -> None:
        # latest 12-08 → target 12-01 → 3.60 - 3.51
        self.assertEqual(delta_over_days(DAILY, 7), 0.09)

    def test_thirty_day_delta_steps_back_to_the_last_row_on_or_before_target(self) -> None:
        # target 11-08 (a Sunday) → the 11-06 row
        self.assertEqual(delta_over_days(DAILY, 30), 0.2)

    def test_float_noise_is_rounded_away(self) -> None:
        rows = obs(("2026-12-01", 4.998), ("2026-12-08", 4.997))
        self.assertEqual(delta_over_days(rows, 7), -0.001)

    def test_needs_two_observations(self) -> None:
        self.assertIsNone(delta_over_days((), 7))
        self.assertIsNone(delta_over_days(obs(("2026-12-08", 1.0)), 7))

    def test_none_when_history_does_not_reach_back_far_enough(self) -> None:
        rows = obs(("2026-12-05", 1.0), ("2026-12-08", 2.0))
        self.assertIsNone(delta_over_days(rows, 7))

    def test_quarterly_series_has_no_seven_or_thirty_day_delta(self) -> None:
        gdpnow = obs(("2026-04-01", 1.54), ("2026-07-01", 3.2721), ("2026-10-01", 1.508))
        self.assertIsNone(delta_over_days(gdpnow, 7))
        self.assertIsNone(delta_over_days(gdpnow, 30))
        self.assertEqual(delta_over_days(gdpnow, 90), -1.7641)

    def test_monthly_series_has_no_seven_day_delta_but_a_thirty_day_one(self) -> None:
        sahm = obs(("2026-09-01", -0.07), ("2026-10-01", 0.0), ("2026-11-01", -0.03))
        self.assertIsNone(delta_over_days(sahm, 7))
        self.assertEqual(delta_over_days(sahm, 30), -0.03)

    def test_weekly_series_has_a_seven_day_delta(self) -> None:
        nfci = obs(("2026-11-20", -0.45), ("2026-11-27", -0.423), ("2026-12-04", -0.422))
        self.assertEqual(delta_over_days(nfci, 7), 0.001)

    def test_a_hole_in_the_feed_does_not_stretch_the_window(self) -> None:
        rows = obs(("2026-11-10", 1.0), ("2026-12-08", 2.0))
        # 21 days short of the 7-day target: far beyond the 5-day tolerance.
        self.assertIsNone(delta_over_days(rows, 7))

    def test_max_gap_days_overrides_the_default_tolerance(self) -> None:
        rows = obs(("2026-11-10", 1.0), ("2026-12-08", 2.0))
        self.assertEqual(delta_over_days(rows, 7, max_gap_days=30), 1.0)

    def test_zero_tolerance_requires_the_exact_day(self) -> None:
        rows = obs(("2026-12-06", 1.0), ("2026-12-08", 2.0))
        self.assertIsNone(delta_over_days(rows, 1, max_gap_days=0))
        self.assertEqual(delta_over_days(rows, 2, max_gap_days=0), 1.0)

    def test_the_latest_row_is_never_its_own_reference(self) -> None:
        # A zero-day window still compares against the row before the latest.
        rows = obs(("2026-12-07", 1.0), ("2026-12-08", 2.5))
        self.assertEqual(delta_over_days(rows, 0), 1.5)
        self.assertIsNone(delta_over_days(rows, 0, max_gap_days=0))

    def test_unparseable_latest_date_gives_none(self) -> None:
        rows = obs(("2026-12-01", 1.0), ("not-a-date", 2.0))
        self.assertIsNone(delta_over_days(rows, 7))


class ArithmeticTests(unittest.TestCase):
    def test_pct_change(self) -> None:
        self.assertAlmostEqual(pct_change(110.0, 100.0), 10.0)
        self.assertAlmostEqual(pct_change(90.0, 100.0), -10.0)

    def test_pct_change_is_undefined_without_a_base(self) -> None:
        self.assertIsNone(pct_change(1.0, 0))
        self.assertIsNone(pct_change(None, 1.0))
        self.assertIsNone(pct_change(1.0, None))

    def test_age_in_days(self) -> None:
        today = date(2026, 12, 9)
        self.assertEqual(age_in_days("2026-12-08", today=today), 1)
        self.assertEqual(age_in_days("2026-12-09T19:30:30Z", today=today), 0)
        self.assertEqual(age_in_days("2026-10-01", today=today), 69)

    def test_age_in_days_of_garbage_is_none(self) -> None:
        self.assertIsNone(age_in_days(None, today=date(2026, 12, 9)))
        self.assertIsNone(age_in_days("12/08/2026", today=date(2026, 12, 9)))

    def test_percentile_interpolates(self) -> None:
        prices = [1.0, 2.0, 3.0, 4.0, 5.0]
        self.assertEqual(percentile(prices, 0.5), 3.0)
        self.assertEqual(percentile(prices, 0.25), 2.0)
        self.assertEqual(percentile(prices, 0.75), 4.0)
        self.assertAlmostEqual(percentile([1.0, 2.0], 0.5), 1.5)
        self.assertAlmostEqual(percentile([10.0, 20.0, 40.0], 0.75), 30.0)

    def test_percentile_edges(self) -> None:
        self.assertIsNone(percentile([], 0.5))
        self.assertEqual(percentile([7.0], 0.9), 7.0)
        self.assertEqual(percentile([1.0, 9.0], 0.0), 1.0)
        self.assertEqual(percentile([1.0, 9.0], 1.0), 9.0)
        # Out-of-range fractions clamp instead of indexing past the ends.
        self.assertEqual(percentile([1.0, 9.0], 1.7), 9.0)
        self.assertEqual(percentile([1.0, 9.0], -0.3), 1.0)


if __name__ == "__main__":
    unittest.main()

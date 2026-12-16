from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from _fake_http import RoutedClient, http_error
from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderError, ProviderParseError

from digital_oracle.providers.btc_mining import (
    MEMPOOL_DIFFICULTY_URL,
    MEMPOOL_FEES_URL,
    MEMPOOL_HASHRATE_URL,
    BtcMiningProvider,
    parse_difficulty_adjustment,
    parse_fees,
    parse_hashrate,
)

DAY = 86_400
START = 1_790_000_000 - (1_790_000_000 % DAY)  # midnight UTC
EH = 1e18


def hashrate_payload(days: int = 60, *, step: float = 1.0) -> dict[str, Any]:
    """Day i prints (900 + i * step) EH/s."""
    return {
        "hashrates": [{"timestamp": START + i * DAY, "avgHashrate": (900.0 + i * step) * EH} for i in range(days)],
        "difficulties": [],
        "currentHashrate": 987.0 * EH,
        "currentDifficulty": 1.3e14,
    }


DIFFICULTY = {
    "progressPercent": 28.07, "difficultyChange": 5.8, "estimatedRetargetDate": 1798156800000,
    "remainingBlocks": 1450, "remainingTime": 822000000, "previousRetarget": -7.18,
    "previousTime": 1796000000, "nextRetargetHeight": 987840, "timeAvg": 567000, "adjustedTimeAvg": 567000,
    "timeOffset": 0, "expectedBlocks": 540.5,
}
FEES = {"fastestFee": 4, "halfHourFee": 3, "hourFee": 2, "economyFee": 1, "minimumFee": 1}
NOW = "2026-12-16T00:30:00Z"


class ParseHashrateTests(unittest.TestCase):
    def test_seven_day_average_in_exahash(self) -> None:
        series = parse_hashrate(hashrate_payload())
        self.assertEqual(len(series.daily), 60)
        self.assertEqual(len(series.observations), 54, "the first six days have no full window")
        self.assertAlmostEqual(series.daily[-1].value, 959.0)
        self.assertAlmostEqual(series.latest_ehs, 956.0)  # mean of 953..959
        self.assertAlmostEqual(series.delta_7d, 7.0)
        self.assertAlmostEqual(series.delta_30d, 30.0)
        self.assertAlmostEqual(series.pct_7d, 7.0 / 949.0 * 100.0)
        self.assertAlmostEqual(series.pct_30d, 30.0 / 926.0 * 100.0)
        self.assertAlmostEqual(series.current_ehs, 987.0)
        self.assertEqual(series.current_difficulty, 1.3e14)
        self.assertEqual(series.as_of, series.daily[-1].date)

    def test_short_history_falls_back_to_daily_prints_without_inventing_a_trend(self) -> None:
        series = parse_hashrate(hashrate_payload(days=3))
        self.assertEqual(series.observations, series.daily)
        self.assertIsNone(series.delta_7d)
        self.assertIsNone(series.pct_30d)

    def test_unsorted_and_broken_rows(self) -> None:
        payload = hashrate_payload(days=10)
        payload["hashrates"].reverse()
        payload["hashrates"] += [{"timestamp": None, "avgHashrate": 1}, {"timestamp": START, "avgHashrate": 0}, "x"]
        del payload["currentHashrate"]
        series = parse_hashrate(payload)
        self.assertEqual(len(series.daily), 10)
        self.assertLess(series.daily[0].date, series.daily[-1].date)
        self.assertIsNone(series.current_ehs)

    def test_bad_shape_raises(self) -> None:
        for payload in (None, [], {"hashrates": None}, {"hashrates": []}, {"hashrates": [{"timestamp": 1}]}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_hashrate(payload)


class ParseLiveReadingsTests(unittest.TestCase):
    def test_difficulty(self) -> None:
        adjustment = parse_difficulty_adjustment(DIFFICULTY, as_of=NOW)
        self.assertEqual((adjustment.change_pct, adjustment.remaining_blocks), (5.8, 1450))
        self.assertEqual(adjustment.estimated_retarget_date, "2026-12-25")
        self.assertEqual(adjustment.previous_change_pct, -7.18)
        self.assertAlmostEqual(adjustment.avg_block_seconds, 567.0)
        self.assertEqual(adjustment.as_of, NOW)

    def test_difficulty_missing_fields(self) -> None:
        adjustment = parse_difficulty_adjustment({"difficultyChange": "-3.5"}, as_of=NOW)
        self.assertEqual(adjustment.change_pct, -3.5)
        self.assertIsNone(adjustment.estimated_retarget_date)
        self.assertIsNone(adjustment.remaining_blocks)
        self.assertIsNone(adjustment.avg_block_seconds)
        for payload in (None, [], {}, {"difficultyChange": None}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_difficulty_adjustment(payload, as_of=NOW)

    def test_fees(self) -> None:
        fees = parse_fees(FEES, as_of=NOW)
        self.assertEqual((fees.fastest, fees.half_hour, fees.hour, fees.economy, fees.minimum), (4, 3, 2, 1, 1))
        self.assertFalse(fees.is_empty_mempool)
        self.assertTrue(parse_fees({"fastestFee": 1, "minimumFee": 1}, as_of=NOW).is_empty_mempool)
        self.assertTrue(parse_fees({"fastestFee": 1}, as_of=NOW).is_empty_mempool)
        self.assertTrue(parse_fees({"fastestFee": 2, "minimumFee": 2}, as_of=NOW).is_empty_mempool)
        for payload in (None, {}, {"fastestFee": 0}, {"halfHourFee": 3}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_fees(payload, as_of=NOW)


class BtcMiningProviderTests(unittest.TestCase):
    def routes(self, **overrides: Any) -> dict[str, Any]:
        base = {f"{MEMPOOL_HASHRATE_URL}/*": hashrate_payload(), MEMPOOL_DIFFICULTY_URL: DIFFICULTY,
                MEMPOOL_FEES_URL: FEES}
        names = {"hashrate": f"{MEMPOOL_HASHRATE_URL}/*", "difficulty": MEMPOOL_DIFFICULTY_URL, "fees": MEMPOOL_FEES_URL}
        for name, value in overrides.items():
            base[names[name]] = value
        return base

    def test_default_window_is_three_months(self) -> None:
        client = RoutedClient(self.routes())
        provider = BtcMiningProvider(client)
        provider.get_hashrate()
        provider.get_hashrate("1y")
        provider.get_hashrate()
        self.assertEqual(client.urls(), [f"{MEMPOOL_HASHRATE_URL}/3m", f"{MEMPOOL_HASHRATE_URL}/1y"])
        with self.assertRaises(ValueError):
            provider.get_hashrate("10y")

    def test_snapshot_reads_all_three(self) -> None:
        snapshot = BtcMiningProvider(RoutedClient(self.routes())).get_snapshot()
        self.assertAlmostEqual(snapshot.hashrate.latest_ehs, 956.0)
        self.assertEqual(snapshot.difficulty.change_pct, 5.8)
        self.assertEqual(snapshot.fees.fastest, 4)
        self.assertEqual(snapshot.errors, {})
        self.assertRegex(snapshot.fees.as_of, r"^\d{4}-\d\d-\d\dT")

    def test_snapshot_keeps_what_arrived(self) -> None:
        routes = self.routes(hashrate=http_error(None), fees={"fastestFee": None})
        snapshot = BtcMiningProvider(RoutedClient(routes)).get_snapshot()
        self.assertIsNone(snapshot.hashrate)
        self.assertIsNone(snapshot.fees)
        self.assertEqual(snapshot.difficulty.change_pct, 5.8)
        self.assertEqual(sorted(snapshot.errors), ["fees", "hashrate"])
        self.assertIn("HttpClientError", snapshot.errors["hashrate"])
        self.assertIn("ProviderParseError", snapshot.errors["fees"])

    def test_everything_down_raises(self) -> None:
        routes = self.routes(hashrate=http_error(503), difficulty=http_error(503), fees=http_error(None))
        provider = BtcMiningProvider(RoutedClient(routes))
        with self.assertRaisesRegex(ProviderError, "mempool.space returned nothing"):
            provider.get_snapshot()
        with self.assertRaises(HttpClientError) as caught:
            provider.get_difficulty_adjustment()
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(provider.describe().provider_id, "btc_mining")


if __name__ == "__main__":
    unittest.main()

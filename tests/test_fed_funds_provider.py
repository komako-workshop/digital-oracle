from __future__ import annotations

import sys
import threading
import unittest
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderError
from digital_oracle.providers.fed_funds import (
    FedFundsFuturesProvider,
    FedRatePath,
    FedRatePathPoint,
    contract_months,
    get_fed_rate_path,
)

YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart"
DAY = 86400
NOON = 1796817600  # 2026-12-09T12:00:00Z
TODAY = date(2026, 12, 9)


def chart(symbol: str, price: float | None, history: Sequence[tuple[int, float]] = ()) -> dict[str, Any]:
    """history = (days_ago, close) pairs; the latest close is appended at day 0."""
    rows = sorted(history, reverse=True)
    stamps = [NOON - back * DAY for back, _ in rows]
    closes: list[float | None] = [close for _, close in rows]
    meta: dict[str, Any] = {"symbol": symbol, "currency": "USD", "gmtoffset": 0, "instrumentType": "FUTURE"}
    if price is not None:
        meta.update(regularMarketPrice=price, regularMarketTime=NOON + 3600)
        if history:
            stamps.append(NOON)
            closes.append(price)
    return {
        "chart": {
            "result": [{"meta": meta, "timestamp": stamps, "indicators": {"quote": [{"close": closes}]}}],
            "error": None,
        }
    }


class FakeYahooClient:
    """Answers the chart endpoint per symbol; unknown contracts are a 404."""

    def __init__(self, charts: Mapping[str, Any], *, default_price: float | None = None) -> None:
        self.charts = dict(charts)
        self.default_price = default_price
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []
        self._lock = threading.Lock()

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        with self._lock:
            self.calls.append((url, params))
        assert url.startswith(YAHOO_CHART_URL + "/"), url
        symbol = url.rsplit("/", 1)[-1]
        if symbol not in self.charts:
            if self.default_price is not None:
                return chart(symbol, self.default_price, [(1, self.default_price)])
            raise HttpClientError(f"request failed (HTTP 404 Not Found): {url}", status=404, url=url)
        value = self.charts[symbol]
        if isinstance(value, Exception):
            raise value
        return value

    def symbols(self) -> list[str]:
        return sorted(url.rsplit("/", 1)[-1] for url, _ in self.calls)


# A market pricing cuts: 3.64% now, bottoming at 3.10% in February, 3.20% by March.
STRIP = {
    "ZQZ26.CBT": chart("ZQZ26.CBT", 96.36, [(30, 96.30), (7, 96.35), (1, 96.36)]),
    "ZQF27.CBT": chart("ZQF27.CBT", 96.60, [(30, 96.45), (7, 96.65), (1, 96.60)]),
    "ZQG27.CBT": chart("ZQG27.CBT", 96.90, [(1, 96.90)]),
    "ZQH27.CBT": chart("ZQH27.CBT", 96.80, [(1, 96.80)]),
}


def strip_path(**kwargs: Any) -> tuple[FedRatePath, FakeYahooClient]:
    client = FakeYahooClient(kwargs.pop("charts", STRIP))
    kwargs.setdefault("months", 4)
    kwargs.setdefault("today", TODAY)
    return FedFundsFuturesProvider(client).get_fed_rate_path(**kwargs), client


class ContractMonthsTests(unittest.TestCase):
    def test_month_codes_january_to_december(self) -> None:
        months = contract_months(date(2027, 1, 15), 12)
        self.assertEqual("".join(symbol[2] for _, symbol in months), "FGHJKMNQUVXZ")
        self.assertEqual(months[2], ("2027-03", "ZQH27.CBT"))
        self.assertEqual(months[-1], ("2027-12", "ZQZ27.CBT"))

    def test_year_rolls_over_after_december(self) -> None:
        self.assertEqual(
            contract_months(date(2026, 12, 9), 3),
            [("2026-12", "ZQZ26.CBT"), ("2027-01", "ZQF27.CBT"), ("2027-02", "ZQG27.CBT")],
        )

    def test_strip_follows_the_start_date(self) -> None:
        self.assertEqual(contract_months(date(2029, 11, 30), 3)[-1], ("2030-01", "ZQF30.CBT"))
        self.assertEqual(contract_months(date(2031, 6, 1), 1), [("2031-06", "ZQM31.CBT")])

    def test_two_digit_year_is_zero_padded(self) -> None:
        self.assertEqual(contract_months(date(2105, 3, 1), 1), [("2105-03", "ZQH05.CBT")])

    def test_count_is_at_least_one(self) -> None:
        self.assertEqual(len(contract_months(TODAY, 0)), 1)


class FedRatePathTests(unittest.TestCase):
    def test_implied_rate_is_100_minus_price(self) -> None:
        point = FedRatePathPoint(month="2027-03", symbol="ZQH27.CBT", price=96.3625, as_of="2026-12-09")
        self.assertEqual(point.implied_rate, 3.6375)

    def test_strip_is_requested_from_today(self) -> None:
        path, client = strip_path()
        self.assertEqual(client.symbols(), ["ZQF27.CBT", "ZQG27.CBT", "ZQH27.CBT", "ZQZ26.CBT"])
        self.assertEqual([p.month for p in path.points], ["2026-12", "2027-01", "2027-02", "2027-03"])
        self.assertEqual([p.symbol for p in path.points], ["ZQZ26.CBT", "ZQF27.CBT", "ZQG27.CBT", "ZQH27.CBT"])
        self.assertEqual(path.skipped_symbols, ())
        self.assertEqual(client.calls[0][1], {"range": "3mo", "interval": "1d"})

    def test_a_different_today_requests_a_different_strip(self) -> None:
        client = FakeYahooClient({}, default_price=96.0)
        path = FedFundsFuturesProvider(client).get_fed_rate_path(months=3, today=date(2028, 11, 20))
        self.assertEqual(client.symbols(), ["ZQF29.CBT", "ZQX28.CBT", "ZQZ28.CBT"])
        self.assertEqual(path.points[0].symbol, "ZQX28.CBT")

    def test_effr_anchor_and_cuts_are_negative(self) -> None:
        path, _ = strip_path(current_effr=3.89)
        self.assertEqual(path.anchor_source, "effr")
        self.assertEqual(path.anchor_rate, 3.89)
        front, january, february, march = path.points
        self.assertAlmostEqual(path.change_bp(front), -25.0)
        self.assertAlmostEqual(path.moves_priced(front), -1.0)
        self.assertAlmostEqual(path.change_bp(february), -79.0)
        self.assertAlmostEqual(path.moves_priced(february), -3.16)
        self.assertAlmostEqual(path.change_bp(january), -49.0)
        self.assertAlmostEqual(path.moves_priced(january, step_bp=50.0), -0.98)
        self.assertAlmostEqual(path.total_change_bp, -69.0)
        self.assertIs(path.terminal, march)

    def test_front_month_anchor(self) -> None:
        path, _ = strip_path()
        self.assertEqual(path.anchor_source, "front_month")
        self.assertAlmostEqual(path.anchor_rate, 3.64)
        self.assertEqual(path.change_bp(path.points[0]), 0.0)
        self.assertAlmostEqual(path.change_bp(path.points[1]), -24.0)
        self.assertAlmostEqual(path.total_change_bp, -44.0)

    def test_hikes_are_positive(self) -> None:
        charts = {
            "ZQZ26.CBT": chart("ZQZ26.CBT", 96.00, [(1, 96.00)]),
            "ZQF27.CBT": chart("ZQF27.CBT", 95.50, [(1, 95.50)]),
        }
        path, _ = strip_path(charts=charts, months=2, current_effr=4.0)
        self.assertAlmostEqual(path.change_bp(path.terminal), 50.0)
        self.assertAlmostEqual(path.moves_priced(path.terminal), 2.0)
        self.assertIs(path.peak, path.terminal)
        self.assertIs(path.trough, path.points[0])

    def test_trough_peak_terminal(self) -> None:
        path, _ = strip_path()
        self.assertEqual(path.trough.month, "2027-02")
        self.assertAlmostEqual(path.trough.implied_rate, 3.10)
        self.assertEqual(path.peak.month, "2026-12")
        self.assertEqual(path.terminal.month, "2027-03")

    def test_point_at_is_clamped_and_point_for_matches_month(self) -> None:
        path, _ = strip_path()
        self.assertEqual(path.point_at(0).month, "2026-12")
        self.assertEqual(path.point_at(2).month, "2027-02")
        self.assertEqual(path.point_at(99).month, "2027-03")
        self.assertEqual(path.point_at(-5).month, "2026-12")
        self.assertEqual(path.point_for("2027-01").symbol, "ZQF27.CBT")
        self.assertIsNone(path.point_for("2030-01"))

    def test_delta_bp_sign_higher_price_is_a_lower_rate(self) -> None:
        path, _ = strip_path()
        front, january = path.points[0], path.points[1]
        self.assertAlmostEqual(front.delta_7d_bp, -1.0)   # 96.35 → 96.36
        self.assertAlmostEqual(front.delta_30d_bp, -6.0)  # 96.30 → 96.36
        self.assertAlmostEqual(january.delta_7d_bp, 5.0)  # 96.65 → 96.60: rate up
        self.assertAlmostEqual(january.delta_30d_bp, -15.0)
        self.assertIsNone(path.points[2].delta_7d_bp)  # one day of history

    def test_as_of_is_the_latest_price_date(self) -> None:
        path, _ = strip_path()
        self.assertEqual(path.as_of, "2026-12-09")
        self.assertEqual(path.points[0].as_of, "2026-12-09")

    def test_as_of_falls_back_to_the_market_time(self) -> None:
        charts = {"ZQZ26.CBT": chart("ZQZ26.CBT", 96.36)}  # meta price only, no closes
        path, _ = strip_path(charts=charts, months=2)
        self.assertEqual(path.points[0].as_of, "2026-12-09")
        self.assertIsNone(path.points[0].delta_7d_bp)

    def test_missing_contracts_are_skipped(self) -> None:
        charts = {symbol: STRIP[symbol] for symbol in ("ZQZ26.CBT", "ZQG27.CBT")}
        charts["ZQH27.CBT"] = {"chart": {"result": None, "error": {"code": "Not Found"}}}
        path, _ = strip_path(charts=charts)
        self.assertEqual([p.symbol for p in path.points], ["ZQZ26.CBT", "ZQG27.CBT"])
        self.assertEqual(path.skipped_symbols, ("ZQF27.CBT", "ZQH27.CBT"))
        self.assertEqual(path.point_at(1).month, "2027-02")

    def test_expired_front_month_moves_the_anchor(self) -> None:
        charts = {symbol: STRIP[symbol] for symbol in ("ZQF27.CBT", "ZQG27.CBT")}
        path, _ = strip_path(charts=charts)
        self.assertEqual(path.anchor_source, "front_month")
        self.assertAlmostEqual(path.anchor_rate, 3.40)
        self.assertEqual(path.skipped_symbols, ("ZQZ26.CBT", "ZQH27.CBT"))

    def test_implausible_prices_are_rejected(self) -> None:
        charts = {
            "ZQZ26.CBT": STRIP["ZQZ26.CBT"],
            "ZQF27.CBT": chart("ZQF27.CBT", 3.64, [(1, 3.64)]),     # a rate, not a price
            "ZQG27.CBT": chart("ZQG27.CBT", 101.25, [(1, 101.25)]),  # above par
            "ZQH27.CBT": chart("ZQH27.CBT", 80.0, [(1, 80.0)]),
        }
        path, _ = strip_path(charts=charts)
        self.assertEqual([p.symbol for p in path.points], ["ZQZ26.CBT"])
        self.assertEqual(path.skipped_symbols, ("ZQF27.CBT", "ZQG27.CBT", "ZQH27.CBT"))

    def test_all_contracts_failing_raises(self) -> None:
        client = FakeYahooClient({})
        with self.assertRaises(ProviderError) as ctx:
            FedFundsFuturesProvider(client).get_fed_rate_path(months=3, today=TODAY)
        self.assertIn("2026-12", str(ctx.exception))
        self.assertIn("404", str(ctx.exception))
        self.assertEqual(len(client.calls), 3)

    def test_months_are_clamped(self) -> None:
        for months, expected in ((1, 2), (0, 2), (100, 36)):
            with self.subTest(months=months):
                client = FakeYahooClient({}, default_price=96.0)
                path = FedFundsFuturesProvider(client).get_fed_rate_path(months=months, today=TODAY)
                self.assertEqual(len(client.calls), expected)
                self.assertEqual(len(path.points), expected)

    def test_charts_are_cached(self) -> None:
        client = FakeYahooClient(STRIP)
        provider = FedFundsFuturesProvider(client)
        provider.get_fed_rate_path(months=4, today=TODAY)
        provider.get_fed_rate_path(months=4, today=TODAY, current_effr=3.89)
        self.assertEqual(len(client.calls), 4)

    def test_empty_path_helpers(self) -> None:
        path = FedRatePath(as_of=None, anchor_rate=3.9, anchor_source="effr", points=())
        self.assertIsNone(path.point_at(0))
        self.assertIsNone(path.terminal)
        self.assertIsNone(path.trough)
        self.assertIsNone(path.peak)
        self.assertIsNone(path.total_change_bp)

    def test_module_level_shortcut(self) -> None:
        client = FakeYahooClient({}, default_price=96.25)
        path = get_fed_rate_path(months=3, current_effr=3.9, http_client=client)
        self.assertEqual(path.anchor_source, "effr")
        self.assertEqual(len(path.points), 3)
        self.assertAlmostEqual(path.total_change_bp, -15.0)
        for symbol in client.symbols():
            self.assertRegex(symbol, r"^ZQ[FGHJKMNQUVXZ]\d{2}\.CBT$")
        self.assertEqual(client.symbols(), sorted(symbol for _, symbol in contract_months(date.today(), 3)))


if __name__ == "__main__":
    unittest.main()

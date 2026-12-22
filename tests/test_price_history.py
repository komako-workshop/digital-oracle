from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.providers.base import ProviderParseError
from digital_oracle.providers.kalshi import KALSHI_API_URL, KalshiProvider
from digital_oracle.providers.polymarket import DATA_API_BASE_URL, PolymarketProvider

DAY = 86400
HOUR = 3600
MIDNIGHT = 1796774400  # 2026-12-09T00:00:00Z
#: Kalshi's daily candles close at midnight Eastern = 05:00 UTC.
LAST_CLOSE = MIDNIGHT + 5 * HOUR
TICKER = "KXFED-27DEC-T4.25"
#: A public Polymarket outcome id (the API calls it token_id), not a credential.
MARKET_ID = "71321045679252212594626385532706912750332728571942532289631379312455583992563"


class FakeJsonClient:
    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, params))
        return self.payload


def dollars(value: float | None) -> str | None:
    return None if value is None else f"{value:.4f}"


def candle(
    end_ts: int,
    *,
    close: float | None = None,
    previous: float | None = None,
    bid: float | None = 0.0,
    ask: float | None = 1.0,
    volume: str = "0.00",
    open_interest: str = "25252.00",
) -> dict[str, Any]:
    """One candlestick in the live shape: dollar strings, ``_fp`` quantities."""
    price: dict[str, Any] = {}
    if close is not None:
        price.update(
            close_dollars=dollars(close), open_dollars=dollars(close), high_dollars=dollars(close),
            low_dollars=dollars(close), mean_dollars=dollars(close),
        )
    if previous is not None:
        price["previous_dollars"] = dollars(previous)
    return {
        "end_period_ts": end_ts,
        "open_interest_fp": open_interest,
        "price": price,
        "volume_fp": volume,
        "yes_ask": {"close_dollars": dollars(ask), "open_dollars": dollars(ask)},
        "yes_bid": {"close_dollars": dollars(bid), "open_dollars": dollars(bid)},
    }


def kalshi_history(candles: list[Any], **kwargs: Any):
    client = FakeJsonClient({"candlesticks": candles, "ticker": TICKER})
    kwargs.setdefault("end_ts", LAST_CLOSE)
    return KalshiProvider(client).get_candlesticks(TICKER, **kwargs), client


def daily_candles(days: int = 36, *, start: float = 0.20, step: float = 0.01) -> list[dict[str, Any]]:
    """``days`` traded daily candles ending at LAST_CLOSE, probability rising ``step`` a day."""
    return [
        candle(LAST_CLOSE - (days - 1 - index) * DAY, close=start + step * index, bid=0.2, ask=0.9, volume="10.00")
        for index in range(days)
    ]


class KalshiCandlestickRequestTests(unittest.TestCase):
    def test_url_and_params(self) -> None:
        history, client = kalshi_history([])
        url, params = client.calls[0]
        self.assertEqual(url, f"{KALSHI_API_URL}/series/KXFED/markets/KXFED-27DEC-T4.25/candlesticks")
        self.assertEqual(
            params, {"start_ts": LAST_CLOSE - 35 * DAY, "end_ts": LAST_CLOSE, "period_interval": 1440}
        )
        self.assertEqual(history.ticker, TICKER)
        self.assertEqual(history.series_ticker, "KXFED")
        self.assertEqual(history.period_minutes, 1440)

    def test_series_can_be_passed(self) -> None:
        history, client = kalshi_history([], series_ticker="KXFEDDECISION")
        self.assertEqual(client.calls[0][0], f"{KALSHI_API_URL}/series/KXFEDDECISION/markets/{TICKER}/candlesticks")
        self.assertEqual(history.series_ticker, "KXFEDDECISION")

    def test_series_is_the_ticker_prefix(self) -> None:
        client = FakeJsonClient({"candlesticks": []})
        history = KalshiProvider(client).get_candlesticks("  KXRECSSNBER-26  ", end_ts=LAST_CLOSE)
        self.assertEqual(history.series_ticker, "KXRECSSNBER")
        self.assertEqual(client.calls[0][0], f"{KALSHI_API_URL}/series/KXRECSSNBER/markets/KXRECSSNBER-26/candlesticks")

    def test_days_and_period(self) -> None:
        _, client = kalshi_history([], days=7, period_interval=60)
        self.assertEqual(client.calls[0][1], {"start_ts": LAST_CLOSE - 7 * DAY, "end_ts": LAST_CLOSE, "period_interval": 60})
        _, client = kalshi_history([], days=0, period_interval=1)
        self.assertEqual(client.calls[0][1]["start_ts"], LAST_CLOSE - DAY)

    def test_end_defaults_to_now(self) -> None:
        client = FakeJsonClient({"candlesticks": []})
        KalshiProvider(client).get_candlesticks(TICKER)
        params = client.calls[0][1]
        self.assertLess(abs(int(params["end_ts"]) - time.time()), 120)
        self.assertEqual(int(params["end_ts"]) - int(params["start_ts"]), 35 * DAY)

    def test_invalid_period_and_ticker(self) -> None:
        client = FakeJsonClient({"candlesticks": []})
        provider = KalshiProvider(client)
        for period in (0, 5, 1439, 10080):
            with self.subTest(period=period):
                with self.assertRaises(ValueError):
                    provider.get_candlesticks(TICKER, period_interval=period, end_ts=LAST_CLOSE)
        with self.assertRaises(ValueError):
            provider.get_candlesticks("   ", end_ts=LAST_CLOSE)
        self.assertEqual(client.calls, [])

    def test_malformed_payload(self) -> None:
        for payload in ({"error": {"code": "not_found"}}, [], {"candlesticks": None}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    KalshiProvider(FakeJsonClient(payload)).get_candlesticks(TICKER, end_ts=LAST_CLOSE)


class KalshiCandleProbabilityTests(unittest.TestCase):
    def test_trade_close_wins_over_the_quotes(self) -> None:
        history, _ = kalshi_history([candle(LAST_CLOSE, close=0.10, previous=0.30, bid=0.02, ask=0.11, volume="84.00")])
        only = history.candles[0]
        self.assertEqual(only.probability, 0.10)
        self.assertEqual(only.close, 0.10)
        self.assertEqual(only.yes_bid, 0.02)
        self.assertEqual(only.yes_ask, 0.11)
        self.assertEqual(only.volume, 84.0)
        self.assertEqual(only.open_interest, 25252.0)
        self.assertEqual(only.end_ts, LAST_CLOSE)
        self.assertEqual(only.date, "2026-12-09")

    def test_no_trade_two_sided_book_gives_the_midpoint(self) -> None:
        history, _ = kalshi_history([candle(LAST_CLOSE, previous=0.30, bid=0.08, ask=0.12)])
        self.assertIsNone(history.candles[0].close)
        self.assertAlmostEqual(history.candles[0].probability, 0.10)

    def test_one_sided_book_falls_back_to_the_previous_price(self) -> None:
        # Bid 0 / ask 0.11 only bounds the price; (0 + 0.11) / 2 would be made up.
        history, _ = kalshi_history([candle(LAST_CLOSE, previous=0.30, bid=0.0, ask=0.11)])
        self.assertEqual(history.candles[0].probability, 0.30)
        self.assertEqual(history.latest_probability, 0.30)

    def test_missing_quote_side_falls_back_to_the_previous_price(self) -> None:
        history, _ = kalshi_history([candle(LAST_CLOSE, previous=0.30, bid=0.25, ask=None)])
        self.assertEqual(history.candles[0].probability, 0.30)

    def test_candle_without_any_price_is_not_an_observation(self) -> None:
        history, _ = kalshi_history(
            [candle(LAST_CLOSE - DAY, close=0.40, volume="5.00"), candle(LAST_CLOSE, bid=0.0, ask=1.0)]
        )
        self.assertEqual(len(history.candles), 2)
        self.assertIsNone(history.candles[-1].probability)
        self.assertEqual(history.latest_probability, 0.40)
        self.assertEqual(history.latest_date, "2026-12-08")

    def test_legacy_cent_fields_still_parse(self) -> None:
        raw = {
            "end_period_ts": LAST_CLOSE,
            "price": {"close": 42, "previous": 40},
            "yes_bid": {"close": 41},
            "yes_ask": {"close": 43},
            "volume": 7,
            "open_interest": 100,
        }
        history, _ = kalshi_history([raw])
        only = history.candles[0]
        self.assertAlmostEqual(only.probability, 0.42)
        self.assertAlmostEqual(only.yes_bid, 0.41)
        self.assertEqual(only.volume, 7.0)
        self.assertEqual(only.open_interest, 100.0)


class KalshiPriceHistoryTests(unittest.TestCase):
    def test_candles_are_sorted_and_bad_rows_dropped(self) -> None:
        rows: list[Any] = list(reversed(daily_candles(5)))
        rows += ["garbage", {"price": {"close_dollars": "0.9900"}}]
        history, _ = kalshi_history(rows)
        self.assertEqual(len(history.candles), 5)
        self.assertEqual([c.date for c in history.candles][0], "2026-12-05")
        self.assertEqual(history.candles[-1].end_ts, LAST_CLOSE)

    def test_latest_and_deltas(self) -> None:
        history, _ = kalshi_history(daily_candles(36))
        self.assertEqual(history.latest_date, "2026-12-09")
        self.assertAlmostEqual(history.latest_probability, 0.55)
        self.assertAlmostEqual(history.delta_7d, 0.07)
        self.assertAlmostEqual(history.delta_30d, 0.30)

    def test_falling_probability_is_a_negative_delta(self) -> None:
        history, _ = kalshi_history(daily_candles(10, start=0.60, step=-0.02))
        self.assertAlmostEqual(history.delta_7d, -0.14)
        self.assertIsNone(history.delta_30d)  # ten days of history

    def test_one_observation_per_day_last_candle_wins(self) -> None:
        hourly = [
            candle(MIDNIGHT - DAY + 10 * HOUR, close=0.30, volume="1.00"),
            candle(MIDNIGHT - DAY + 22 * HOUR, close=0.34, volume="2.00"),
            candle(MIDNIGHT + 1 * HOUR, close=0.36, volume="3.00"),
            candle(MIDNIGHT + 2 * HOUR, close=0.41, volume="4.00"),
            candle(MIDNIGHT + 3 * HOUR, previous=0.41, bid=0.0, ask=1.0),
        ]
        history, _ = kalshi_history(hourly, period_interval=60)
        self.assertEqual(history.period_minutes, 60)
        self.assertEqual(len(history.candles), 5)
        self.assertEqual(
            [(row.date, row.value) for row in history.observations],
            [("2026-12-08", 0.34), ("2026-12-09", 0.41)],
        )

    def test_total_volume(self) -> None:
        history, _ = kalshi_history(daily_candles(36))
        self.assertAlmostEqual(history.total_volume, 360.0)
        mixed = [candle(LAST_CLOSE - DAY, close=0.5, volume="84.00"), candle(LAST_CLOSE, previous=0.5)]
        mixed[1].pop("volume_fp")
        self.assertEqual(kalshi_history(mixed)[0].total_volume, 84.0)

    def test_empty_history(self) -> None:
        history, _ = kalshi_history([])
        self.assertEqual(history.candles, ())
        self.assertEqual(history.observations, ())
        self.assertIsNone(history.latest_probability)
        self.assertIsNone(history.latest_date)
        self.assertIsNone(history.delta_7d)
        self.assertEqual(history.total_volume, 0.0)


def polymarket_points(days: int = 36, *, start: float = 0.70, step: float = -0.01) -> list[dict[str, Any]]:
    return [
        {"timestamp": MIDNIGHT + 35 - (days - 1 - index) * DAY, "price": round(start + step * index, 4)}
        for index in range(days)
    ]


class PolymarketPriceHistoryTests(unittest.TestCase):
    def test_url_and_default_params(self) -> None:
        client = FakeJsonClient({"data": polymarket_points(3)})
        history = PolymarketProvider(client).get_price_history(MARKET_ID)
        self.assertEqual(
            client.calls,
            [(f"{DATA_API_BASE_URL}/v2/prices-history", {"token_id": MARKET_ID, "interval": "max", "bucket_seconds": 86400})],
        )
        self.assertEqual(history.token_id, MARKET_ID)
        self.assertEqual(history.interval, "max")

    def test_custom_interval_and_fidelity(self) -> None:
        client = FakeJsonClient({"data": []})
        PolymarketProvider(client).get_price_history(f"  {MARKET_ID} ", interval="1w", fidelity=60)
        self.assertEqual(client.calls[0][1], {"token_id": MARKET_ID, "interval": "1w", "bucket_seconds": 3600})
        PolymarketProvider(client).get_price_history(MARKET_ID, interval="1d", fidelity=0)
        self.assertEqual(client.calls[1][1]["bucket_seconds"], 60)

    def test_legacy_clob_history_shape_still_parses(self) -> None:
        rows = [{"t": 1794096035, "p": 0.42}, {"t": 1794182435, "p": 0.48}]
        history = PolymarketProvider(FakeJsonClient({"history": rows})).get_price_history(MARKET_ID)
        self.assertEqual(len(history.points), 2)
        self.assertEqual(history.latest_probability, 0.48)

    def test_every_documented_interval_is_accepted(self) -> None:
        client = FakeJsonClient({"history": []})
        provider = PolymarketProvider(client)
        for interval in ("1h", "6h", "1d", "1w", "1m", "max"):
            provider.get_price_history(MARKET_ID, interval=interval)
        self.assertEqual([params["interval"] for _, params in client.calls], ["1h", "6h", "1d", "1w", "1m", "max"])

    def test_invalid_interval_and_empty_token(self) -> None:
        client = FakeJsonClient({"history": []})
        provider = PolymarketProvider(client)
        for interval in ("30d", "1M", "", "all"):
            with self.subTest(interval=interval):
                with self.assertRaises(ValueError):
                    provider.get_price_history(MARKET_ID, interval=interval)
        with self.assertRaises(ValueError):
            provider.get_price_history("   ")
        self.assertEqual(client.calls, [])

    def test_points_are_sorted_and_bad_rows_dropped(self) -> None:
        rows: list[Any] = [
            {"t": 1794268835, "p": 0.0045},
            {"t": 1794096035, "p": 0.0055},
            {"t": 1794182435, "p": 0.005},
            {"t": None, "p": 0.5},
            {"t": 1794355235},
            "garbage",
        ]
        history = PolymarketProvider(FakeJsonClient({"history": rows})).get_price_history(MARKET_ID)
        self.assertEqual([point.timestamp for point in history.points], [1794096035, 1794182435, 1794268835])
        self.assertEqual([point.date for point in history.points], ["2026-11-08", "2026-11-09", "2026-11-10"])
        self.assertEqual(history.latest_probability, 0.0045)
        self.assertEqual(history.latest_date, "2026-11-10")

    def test_latest_and_deltas(self) -> None:
        history = PolymarketProvider(FakeJsonClient({"data": polymarket_points(36)})).get_price_history(MARKET_ID)
        self.assertEqual(history.latest_date, "2026-12-09")
        self.assertAlmostEqual(history.latest_probability, 0.35)
        self.assertAlmostEqual(history.delta_7d, -0.07)
        self.assertAlmostEqual(history.delta_30d, -0.30)

    def test_short_history_has_no_30d_delta(self) -> None:
        history = PolymarketProvider(FakeJsonClient({"data": polymarket_points(10)})).get_price_history(MARKET_ID)
        self.assertAlmostEqual(history.delta_7d, -0.07)
        self.assertIsNone(history.delta_30d)

    def test_intraday_points_collapse_to_one_observation_per_day(self) -> None:
        rows = [
            {"t": MIDNIGHT - DAY + 1 * HOUR, "p": 0.50},
            {"t": MIDNIGHT - DAY + 13 * HOUR, "p": 0.52},
            {"t": MIDNIGHT + 1 * HOUR, "p": 0.55},
            {"t": MIDNIGHT + 13 * HOUR, "p": 0.61},
        ]
        history = PolymarketProvider(FakeJsonClient({"history": rows})).get_price_history(MARKET_ID, interval="1w", fidelity=720)
        self.assertEqual(len(history.points), 4)
        self.assertEqual(
            [(row.date, row.value) for row in history.observations],
            [("2026-12-08", 0.52), ("2026-12-09", 0.61)],
        )
        self.assertEqual(history.latest_probability, 0.61)

    def test_empty_history(self) -> None:
        history = PolymarketProvider(FakeJsonClient({"history": []})).get_price_history(MARKET_ID)
        self.assertEqual(history.points, ())
        self.assertIsNone(history.latest_probability)
        self.assertIsNone(history.latest_date)
        self.assertIsNone(history.delta_7d)
        self.assertIsNone(history.delta_30d)

    def test_malformed_payload(self) -> None:
        for payload in ({"error": "minimum 'fidelity' for '1m' range is 10"}, [], {"history": None}, None):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    PolymarketProvider(FakeJsonClient(payload)).get_price_history(MARKET_ID)


if __name__ == "__main__":
    unittest.main()

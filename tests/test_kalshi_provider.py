from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.providers import KalshiMarketQuery, KalshiProvider, KalshiSeriesQuery


def _fixture_json(name: str) -> Any:
    path = Path(__file__).resolve().parent / "fixtures" / name
    return json.loads(path.read_text())


class FakeKalshiClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []
        self.markets_payload = _fixture_json("kalshi_markets.json")
        self.market_detail_payload = _fixture_json("kalshi_market_detail.json")
        self.event_payload = _fixture_json("kalshi_event.json")
        self.orderbook_payload = _fixture_json("kalshi_orderbook.json")

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, params))
        if url.endswith("/markets"):
            return self.markets_payload
        if url.endswith("/markets/KXFED-27APR-T4.25"):
            return self.market_detail_payload
        if url.endswith("/events/KXFED-27APR"):
            return self.event_payload
        if url.endswith("/markets/KXFED-27APR-T4.25/orderbook"):
            return self.orderbook_payload
        raise AssertionError(f"unexpected url: {url}")


class KalshiProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake_client = FakeKalshiClient()
        self.provider = KalshiProvider(http_client=self.fake_client)

    def test_list_markets_normalizes_probability_fields_and_query_params(self) -> None:
        markets = self.provider.list_markets(
            KalshiMarketQuery(limit=3, status="open", series_ticker="KXFED")
        )

        self.assertEqual(len(markets), 3)
        self.assertEqual(markets[0].ticker, "KXFED-27APR-T4.25")
        self.assertAlmostEqual(markets[0].yes_bid or 0.0, 0.02)
        self.assertAlmostEqual(markets[0].yes_ask or 0.0, 0.36)
        self.assertAlmostEqual(markets[0].no_bid or 0.0, 0.64)
        self.assertAlmostEqual(markets[0].midpoint or 0.0, 0.19)
        self.assertAlmostEqual(markets[0].floor_strike or 0.0, 4.25)

        _, params = self.fake_client.calls[-1]
        assert params is not None
        self.assertEqual(params["limit"], 3)
        self.assertEqual(params["status"], "open")
        self.assertEqual(params["series_ticker"], "KXFED")
        self.assertEqual(params["mve_filter"], "exclude")

    def test_get_market_returns_single_market_snapshot(self) -> None:
        market = self.provider.get_market("KXFED-27APR-T4.25")

        self.assertEqual(market.ticker, "KXFED-27APR-T4.25")
        self.assertEqual(market.event_ticker, "KXFED-27APR")
        self.assertAlmostEqual(market.last_price or 0.0, 0.03)
        self.assertAlmostEqual(market.yes_bid or 0.0, 0.03)
        self.assertAlmostEqual(market.yes_ask or 0.0, 0.35)
        self.assertEqual(market.status, "active")

    def test_get_event_groups_markets_and_ranks_most_active_market(self) -> None:
        event = self.provider.get_event("KXFED-27APR")

        self.assertEqual(event.event_ticker, "KXFED-27APR")
        self.assertEqual(event.series_ticker, "KXFED")
        self.assertEqual(event.category, "Economics")
        self.assertEqual(len(event.markets), 3)
        self.assertEqual(event.market_by_ticker("KXFED-27APR-T4.00").subtitle, "4.00%")
        self.assertEqual(event.most_active_market().ticker, "KXFED-27APR-T3.75")

    def test_get_orderbook_derives_asks_from_opposite_side(self) -> None:
        book = self.provider.get_order_book("KXFED-27APR-T4.25", depth=10)

        self.assertEqual(len(book.yes_bids), 2)
        self.assertEqual(len(book.no_bids), 10)
        self.assertAlmostEqual(book.best_yes_bid or 0.0, 0.03)
        self.assertAlmostEqual(book.best_no_bid or 0.0, 0.65)
        self.assertAlmostEqual(book.best_yes_ask or 0.0, 0.35)
        self.assertAlmostEqual(book.best_no_ask or 0.0, 0.97)
        self.assertAlmostEqual(book.yes_spread or 0.0, 0.32)
        self.assertAlmostEqual(book.midpoint or 0.0, 0.19)

        _, params = self.fake_client.calls[-1]
        assert params is not None
        self.assertEqual(params["depth"], 10)


class DollarsClient:
    """Serves the current API shape: dollar strings and fixed-point counts."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []
        self.payload = _fixture_json("kalshi_markets_dollars.json")

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, params))
        if url.endswith("/markets"):
            return self.payload
        if url.endswith("/series"):
            return {
                "series": [
                    {"ticker": "FED", "title": "Fed funds rate", "category": "Economics", "tags": ["Interest rates"]},
                    {"ticker": "KXFED", "title": "Fed funds rate", "category": "Economics", "frequency": "custom", "tags": ["Fed"]},
                    {"ticker": "KXRECSSNBER", "title": "Recession", "category": "Economics", "tags": ["Growth"]},
                    {"ticker": "KXCPI", "title": "CPI", "category": "Economics", "tags": None},
                ]
            }
        raise AssertionError(f"unexpected url: {url}")


class KalshiDollarSchemaTests(unittest.TestCase):
    """Kalshi dropped integer-cent fields for ``*_dollars`` / ``*_fp`` strings."""

    def setUp(self) -> None:
        self.client = DollarsClient()
        self.provider = KalshiProvider(http_client=self.client)
        self.live, self.empty = self.provider.list_markets(KalshiMarketQuery(series_ticker="KXFED"))

    def test_dollar_quotes_parse_as_probabilities(self) -> None:
        self.assertAlmostEqual(self.live.yes_bid or 0.0, 0.47)
        self.assertAlmostEqual(self.live.yes_ask or 0.0, 0.62)
        self.assertAlmostEqual(self.live.no_bid or 0.0, 0.38)
        self.assertAlmostEqual(self.live.last_price or 0.0, 0.54)

    def test_fixed_point_counts_parse(self) -> None:
        self.assertAlmostEqual(self.live.volume or 0.0, 5867.95)
        self.assertAlmostEqual(self.live.volume_24h or 0.0, 12.0)
        self.assertAlmostEqual(self.live.open_interest or 0.0, 3120.40)

    def test_two_sided_book_uses_the_midpoint(self) -> None:
        self.assertAlmostEqual(self.live.yes_probability or 0.0, 0.545)

    def test_empty_book_is_not_reported_as_a_coin_flip(self) -> None:
        """Bid 0 / ask 1 is Kalshi's placeholder for "no orders", not a 50% price."""
        self.assertAlmostEqual(self.empty.midpoint or 0.0, 0.5)
        self.assertIsNone(self.empty.yes_probability)

    def test_one_sided_book_prefers_the_last_trade(self) -> None:
        market = self.live
        market.yes_ask = 1.0  # nobody is offering
        self.assertAlmostEqual(market.yes_probability or 0.0, 0.54)

    def test_one_sided_book_without_trades_falls_back_to_midpoint(self) -> None:
        market = self.live
        market.yes_bid, market.yes_ask, market.last_price = 0.0, 0.06, 0.0
        self.assertAlmostEqual(market.yes_probability or 0.0, 0.03)


class KalshiSeriesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = DollarsClient()
        self.provider = KalshiProvider(http_client=self.client)

    def test_filters_by_every_word_and_puts_current_series_first(self) -> None:
        series = self.provider.list_series(KalshiSeriesQuery(category="Economics", title_contains="fed funds"))
        self.assertEqual([item.ticker for item in series], ["KXFED", "FED"])
        self.assertEqual(series[0].tags, ("Fed",))
        self.assertEqual(self.client.calls[0][1], {"category": "Economics"})

    def test_matches_tags_and_tickers_too(self) -> None:
        by_tag = self.provider.list_series(KalshiSeriesQuery(title_contains="growth"))
        self.assertEqual([item.ticker for item in by_tag], ["KXRECSSNBER"])
        by_ticker = self.provider.list_series(KalshiSeriesQuery(title_contains="kxcpi"))
        self.assertEqual([item.ticker for item in by_ticker], ["KXCPI"])

    def test_catalogue_is_fetched_once_per_category(self) -> None:
        for words in ("fed", "recession", "cpi"):
            self.provider.list_series(KalshiSeriesQuery(category="Economics", title_contains=words))
        self.assertEqual(len(self.client.calls), 1)

    def test_limit_is_applied(self) -> None:
        self.assertEqual(len(self.provider.list_series(KalshiSeriesQuery(limit=2))), 2)


if __name__ == "__main__":
    unittest.main()

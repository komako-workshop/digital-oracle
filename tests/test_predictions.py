"""Offline tests for the cross-venue prediction search (digital_oracle/predictions.py)."""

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
from digital_oracle.predictions import (
    KALSHI_SEARCH_URL,
    PredictionMarket,
    PredictionSearch,
    parse_kalshi_search,
    search_predictions,
)
from digital_oracle.providers.forecast_crowd import CrowdForecast
from digital_oracle.providers.polymarket import OutcomeQuote, PolymarketEvent, PolymarketMarket


def kalshi_market(ticker: str, title: str, *, bid: str, ask: str, last: str, volume: int,
                  subtitle: str = "", result: str = "", close: str = "2028-01-31T15:00:00Z") -> dict[str, Any]:
    return {"ticker": ticker, "title": title, "yes_subtitle": subtitle, "yes_bid_dollars": bid,
            "yes_ask_dollars": ask, "last_price_dollars": last, "volume": volume, "close_ts": close,
            "result": result}


#: Shaped like kalshi.com's ``/v1/search/series`` response (2026-12).
KALSHI_PAYLOAD = {
    "total_results_count": 3,
    "current_page": [
        {
            "series_ticker": "KXRECSSNBER", "event_ticker": "KXRECSSNBER-27", "event_title": "Recession in 2027?",
            "markets": [kalshi_market("KXRECSSNBER-27", "Will there be a recession in 2027?",
                                      bid="0.2700", ask="0.2800", last="0.2600", volume=2_654_938)],
        },
        {
            "series_ticker": "KXFEDCUT", "event_ticker": "KXFEDCUT-28", "event_title": "Next Fed rate cut?",
            "markets": [
                kalshi_market("KXFEDCUT-28-A", "Will the Fed cut by June 2027?", subtitle="Before July 2027",
                              bid="0.3200", ask="0.3500", last="0.3800", volume=89_888),
                kalshi_market("KXFEDCUT-28-B", "Will the Fed cut by 2028?", subtitle="Before 2028",
                              bid="0.9800", ask="0.9900", last="0.9900", volume=900_000),
                kalshi_market("KXFEDCUT-28-C", "Will the Fed cut by 2026?", subtitle="Before 2027",
                              bid="0.0000", ask="0.0000", last="0.5000", volume=5_000_000, result="no"),
            ],
        },
        {
            "series_ticker": "KXQUIET", "event_ticker": "KXQUIET-1", "event_title": "Untraded",
            "markets": [kalshi_market("KXQUIET-1", "Nobody trades this", bid="0.0000", ask="1.0000",
                                      last="0.0000", volume=0)],
        },
        {"series_ticker": "KXDONE", "markets": [kalshi_market("KXDONE-1", "Settled", bid="0", ask="0",
                                                              last="1", volume=10, result="yes")]},
        "not an object",
    ],
}


def polymarket_event(slug: str, question: str, probability: float | None, volume: float | None,
                     *, closed: bool = False) -> PolymarketEvent:
    outcomes = () if probability is None else (
        OutcomeQuote(name="Yes", probability=probability, token_id="1"),
        OutcomeQuote(name="No", probability=1 - probability, token_id="2"),
    )
    market = PolymarketMarket(
        id=f"id-{slug}", slug=slug, question=question, condition_id="c", active=True, closed=closed,
        accepting_orders=True, start_date=None, end_date="2027-12-31T00:00:00Z", volume=volume,
        volume_24hr=None, liquidity=None, best_bid=None, best_ask=None, last_trade_price=None, outcomes=outcomes,
    )
    return PolymarketEvent(
        id=f"e-{slug}", slug=slug, title=question, description=None, active=True, closed=closed,
        start_date=None, end_date=None, liquidity=None, volume=volume, volume_24hr=None, open_interest=None,
        markets=(market,),
    )


def crowd(question_id: str, probability: float | None, *, forecasters: int | None = 240, resolved: bool = False,
          kind: str = "binary") -> CrowdForecast:
    return CrowdForecast(source="manifold", question_id=question_id, title=f"Question {question_id}",
                         url=f"https://manifold.markets/q/{question_id}", probability=probability,
                         forecasters=forecasters, volume=4906.0, close_date="2027-12-31", updated_at="2026-12-08",
                         resolved=resolved, kind=kind)


class FakePolymarket:
    def __init__(self, events: list[PolymarketEvent] | Exception) -> None:
        self.events, self.calls = events, []

    def search_events(self, text: str, *, limit: int = 10, include_closed: bool = False) -> list[PolymarketEvent]:
        self.calls.append((text, limit))
        if isinstance(self.events, Exception):
            raise self.events
        return self.events


class FakeKalshi:
    def __init__(self, route: Any) -> None:
        self.http_client = RoutedClient({KALSHI_SEARCH_URL: route})


class FakeCrowd:
    def __init__(self, forecasts: list[CrowdForecast]) -> None:
        self.forecasts = forecasts

    def search_manifold(self, query: str, *, limit: int = 5) -> list[CrowdForecast]:
        return self.forecasts


class KalshiSearchParsingTests(unittest.TestCase):
    def test_one_row_per_event_with_an_open_market(self) -> None:
        rows = parse_kalshi_search(KALSHI_PAYLOAD)
        self.assertEqual([row.id for row in rows], ["KXRECSSNBER-27", "KXFEDCUT-28-A", "KXQUIET-1"])
        self.assertTrue(all(row.venue == "kalshi" and row.stake == "real-money" for row in rows))

    def test_probability_is_the_midpoint_of_a_two_sided_book(self) -> None:
        recession = parse_kalshi_search(KALSHI_PAYLOAD)[0]
        self.assertAlmostEqual(recession.probability, 0.275)
        self.assertEqual(recession.probability_pct, 27.5)
        self.assertEqual(recession.volume, 2_654_938)
        self.assertEqual(recession.volume_unit, "contracts")
        self.assertEqual(recession.closes, "2028-01-31")
        self.assertEqual(recession.url, "https://kalshi.com/markets/kxrecssnber")
        self.assertFalse(recession.thin)

    def test_an_event_quotes_its_undecided_strike_not_its_most_traded_one(self) -> None:
        cut = parse_kalshi_search(KALSHI_PAYLOAD)[1]
        self.assertEqual(cut.id, "KXFEDCUT-28-A", "the 98.5% strike traded more but says nothing")
        self.assertAlmostEqual(cut.probability, 0.335)
        self.assertEqual(cut.title, "Will the Fed cut by June 2027? [Before July 2027]")

    def test_an_empty_book_has_no_probability_it_is_not_fifty_percent(self) -> None:
        quiet = parse_kalshi_search(KALSHI_PAYLOAD)[2]
        self.assertIsNone(quiet.probability)
        self.assertTrue(quiet.thin)
        self.assertIn("no price", quiet.line)

    def test_cent_prices_are_read_when_dollar_strings_are_absent(self) -> None:
        payload = {"current_page": [{"series_ticker": "KX", "markets": [
            {"ticker": "KX-1", "title": "Cents", "yes_bid": 40, "yes_ask": 44, "last_price": 41, "volume": 20_000}]}]}
        self.assertAlmostEqual(parse_kalshi_search(payload)[0].probability, 0.42)

    def test_limit_and_malformed_payloads(self) -> None:
        self.assertEqual(len(parse_kalshi_search(KALSHI_PAYLOAD, limit=1)), 1)
        self.assertEqual(parse_kalshi_search({"current_page": []}), [])
        for payload in ([], {"current_page": None}, {}, "text"):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                parse_kalshi_search(payload)


class SearchTests(unittest.TestCase):
    def search(self, **overrides: Any) -> PredictionSearch:
        providers: dict[str, Any] = dict(
            polymarket=FakePolymarket([
                polymarket_event("recession-2026", "US recession by end of 2026?", 0.012, 2_647_330.0),
                polymarket_event("recession-2027", "US recession by end of 2027?", 0.34, 73_364.0),
                polymarket_event("closed", "Old question", 0.5, 1e6, closed=True),
            ]),
            kalshi=FakeKalshi(KALSHI_PAYLOAD),
            crowd=FakeCrowd([crowd("a", 0.27, forecasters=12), crowd("b", 0.9, resolved=True),
                             crowd("c", None, kind="multiple_choice")]),
        )
        providers.update(overrides)
        return search_predictions("  US   recession ", limit=5, **providers)

    def test_three_venues_in_one_shape(self) -> None:
        found = self.search()
        self.assertEqual(found.query, "US recession")
        self.assertEqual(found.errors, {})
        self.assertEqual([m.id for m in found.from_venue("polymarket")], ["recession-2026", "recession-2027"])
        self.assertEqual(len(found.from_venue("kalshi")), 3)
        self.assertEqual([m.id for m in found.from_venue("manifold")], ["a"], "resolved and non-binary are dropped")
        manifold = found.from_venue("manifold")[0]
        self.assertEqual((manifold.stake, manifold.volume_unit, manifold.thin), ("play-money", "mana", True))
        polymarket = found.from_venue("polymarket")[1]
        self.assertEqual((polymarket.volume_unit, polymarket.closes, polymarket.thin), ("USD", "2027-12-31", True))
        self.assertEqual(polymarket.url, "https://polymarket.com/event/recession-2027")

    def test_the_query_reaches_each_venue(self) -> None:
        polymarket = FakePolymarket([])
        kalshi = FakeKalshi(KALSHI_PAYLOAD)
        search_predictions("fed cut", limit=3, polymarket=polymarket, kalshi=kalshi, crowd=FakeCrowd([]))
        self.assertEqual(polymarket.calls, [("fed cut", 3)])
        url, params = kalshi.http_client.calls[0]
        self.assertEqual(url, KALSHI_SEARCH_URL)
        self.assertEqual(params["query"], "fed cut")

    def test_best_match_prefers_a_contract_the_market_is_undecided_on(self) -> None:
        found = self.search()
        self.assertEqual(found.best("polymarket").id, "recession-2027", "1.2% is pinned; 34% is live")
        self.assertEqual(found.best("kalshi").id, "KXRECSSNBER-27")
        self.assertIsNone(PredictionSearch("q", ()).best("kalshi"))

    def test_summary_states_the_gap_and_refuses_to_call_it_mispricing(self) -> None:
        found = self.search()
        self.assertEqual(found.spread_pp, 7.0)
        self.assertEqual(
            found.summary_line.split(" | ")[0],
            "US recession: polymarket 34.0% [thin] · kalshi 27.5% · manifold 27.0% [thin]",
        )
        self.assertIn("may not be the same question", found.summary_line)
        self.assertIn("resolution rules", found.summary_line)

    def test_a_near_settled_best_match_is_flagged_and_kept_out_of_the_gap(self) -> None:
        """In December a "recession this year" contract trades near 1%: that is a deadline, not a disagreement."""
        only_pinned = FakePolymarket([polymarket_event("recession-2026", "US recession by end of 2026?", 0.012, 2_647_330.0)])
        found = self.search(polymarket=only_pinned)
        self.assertEqual(found.best("polymarket").id, "recession-2026")
        self.assertEqual(found.spread_pp, 0.5, "only Kalshi 27.5% and Manifold 27% are live")
        self.assertIn("polymarket 1.2% [near-settled]", found.summary_line)
        alone = self.search(polymarket=only_pinned, crowd=FakeCrowd([]))
        self.assertIsNone(alone.spread_pp, "one live price is not a gap")
        self.assertNotIn("differ by", alone.summary_line)

    def test_one_venue_failing_leaves_the_others(self) -> None:
        found = self.search(kalshi=FakeKalshi(http_error(403)), polymarket=FakePolymarket(RuntimeError("boom")))
        self.assertEqual(set(found.errors), {"polymarket", "kalshi"})
        self.assertIn("HTTP 403", found.errors["kalshi"])
        self.assertEqual([m.venue for m in found.markets], ["manifold"])
        self.assertIsNone(found.spread_pp, "one venue is not a spread")
        self.assertIn("polymarket unavailable · kalshi unavailable · manifold 27.0%", found.summary_line)
        self.assertNotIn("differ by", found.summary_line)

    def test_no_match_is_not_an_error(self) -> None:
        found = self.search(polymarket=FakePolymarket([]), kalshi=FakeKalshi({"current_page": []}),
                            crowd=FakeCrowd([]))
        self.assertEqual((found.markets, found.errors), ((), {}))
        self.assertEqual(found.summary_line, "US recession: polymarket no match · kalshi no match · manifold no match")

    def test_limit_is_bounded_and_a_blank_query_is_refused(self) -> None:
        polymarket = FakePolymarket([])
        search_predictions("x", limit=500, polymarket=polymarket, kalshi=FakeKalshi({"current_page": []}),
                           crowd=FakeCrowd([]))
        self.assertEqual(polymarket.calls, [("x", 20)])
        for query in ("", "   ", None):
            with self.subTest(query=query), self.assertRaises(ValueError):
                search_predictions(query)  # type: ignore[arg-type]

    def test_venue_selection(self) -> None:
        found = self.search(venues=("kalshi",))
        self.assertEqual({m.venue for m in found.markets}, {"kalshi"})

    def test_market_line(self) -> None:
        row = PredictionMarket("polymarket", "real-money", "x", "T" * 200, 0.5, 1234.4, "USD", None, "", True)
        self.assertEqual(row.line, f"polymarket: {'T' * 110} = 50.0%, $1,234 traded [thin]")
        unpriced = PredictionMarket("kalshi", "real-money", "x", "Q", None, None, "contracts", "2027-01-01", "", True)
        self.assertEqual(unpriced.line, "kalshi: Q = no price, closes 2027-01-01 [thin]")
        self.assertIsNone(unpriced.probability_pct)


if __name__ == "__main__":
    unittest.main()

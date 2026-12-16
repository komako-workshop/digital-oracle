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
from digital_oracle.providers.forecast_crowd import (
    MANIFOLD_SEARCH_URL,
    METACULUS_POSTS_URL,
    METACULUS_WITHHELD_NOTE,
    THIN_FORECASTERS,
    ForecastCrowdProvider,
    parse_manifold_markets,
    parse_metaculus_posts,
)

MANIFOLD = [
    {"id": "abc123", "question": "US Recession in 2027?", "url": "https://manifold.markets/u/us-recession-in-2027",
     "outcomeType": "BINARY", "probability": 0.27, "uniqueBettorCount": 17, "volume": 5120.5,
     "closeTime": 1830297600000, "lastBetTime": 1797300000000, "isResolved": False},
    {"id": "big1", "question": "Will the Fed cut in March?", "url": "https://manifold.markets/u/fed-march",
     "outcomeType": "BINARY", "probability": 0.61, "uniqueBettorCount": 240, "volume": 90210.0,
     "closeTime": 253402300799000 * 10, "lastUpdatedTime": 1797200000000, "isResolved": False},
    {"id": "multi", "question": "Which quarter does the recession start?", "url": "https://manifold.markets/u/q",
     "outcomeType": "MULTIPLE_CHOICE", "probability": 0.4, "uniqueBettorCount": 55, "isResolved": False},
    {"id": "done", "question": "US recession in 2025?", "outcomeType": "BINARY", "probability": 0.02,
     "uniqueBettorCount": 900, "isResolved": True},
    {"id": "odd", "question": "Broken probability", "outcomeType": "BINARY", "probability": 1.7},
    {"question": "no id"},
    "garbage",
]

# What an anonymous client gets: the questions, with every aggregation's `latest` null.
METACULUS = {"count": 2, "next": None, "results": [
    {"id": 31001, "title": "Will the US enter a recession before 2028?", "nr_forecasters": 412, "resolved": False,
     "scheduled_close_time": "2027-12-31T23:59:00Z",
     "question": {"id": 30500, "type": "binary", "aggregations": {
         "recency_weighted": {"history": [], "latest": None, "score_data": {}},
         "unweighted": {"history": [], "latest": None}, "metaculus_prediction": {"history": [], "latest": None}}}},
    {"id": 31002, "title": "US unemployment rate by year", "nr_forecasters": 88, "resolved": False,
     "group_of_questions": {"questions": [{"id": 1}, {"id": 2}]}},
    {"id": 31003, "title": "What will US GDP growth be in 2027?", "nr_forecasters": 150, "resolved": False,
     "question": {"type": "numeric", "aggregations": {"recency_weighted": {"latest": {"centers": [0.4]}}}}},
    {"title": "no id"},
]}


def metaculus_with_probability(value: Any, *, method: str = "recency_weighted") -> dict[str, Any]:
    return {"results": [{"id": 7, "title": "Signed-in view", "nr_forecasters": 300, "resolved": False,
                         "question": {"type": "binary", "aggregations": {method: {"latest": {"centers": [value]}}}}}]}


class ParseManifoldTests(unittest.TestCase):
    def test_binary_market(self) -> None:
        market = parse_manifold_markets(MANIFOLD)[0]
        self.assertEqual((market.source, market.question_id, market.kind), ("manifold", "abc123", "binary"))
        self.assertEqual((market.probability, market.forecasters, market.volume), (0.27, 17, 5120.5))
        self.assertEqual((market.close_date, market.updated_at), ("2028-01-01", "2026-12-15"))
        self.assertTrue(market.is_binary)
        self.assertTrue(market.is_thin, f"17 traders is under the {THIN_FORECASTERS}-forecaster line")
        self.assertFalse(market.resolved)

    def test_edge_rows(self) -> None:
        markets = {m.question_id: m for m in parse_manifold_markets(MANIFOLD)}
        self.assertEqual(sorted(markets), ["abc123", "big1", "done", "multi", "odd"])
        self.assertIsNone(markets["big1"].close_date, "a year-9999 'never closes' time is not a date")
        self.assertEqual(markets["big1"].updated_at, "2026-12-13")
        self.assertFalse(markets["big1"].is_thin)
        self.assertIsNone(markets["multi"].probability, "a multiple-choice market has no single probability")
        self.assertFalse(markets["multi"].is_binary)
        self.assertTrue(markets["done"].resolved)
        self.assertIsNone(markets["odd"].probability, "1.7 is not a probability")
        self.assertTrue(markets["odd"].is_thin, "no trader count is treated as thin")

    def test_bad_shape_raises(self) -> None:
        for payload in (None, {}, {"error": "rate limited"}, "<html>"):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_manifold_markets(payload)
        self.assertEqual(parse_manifold_markets([]), [])


class ParseMetaculusTests(unittest.TestCase):
    def test_anonymous_payload_has_questions_but_no_probability(self) -> None:
        posts = parse_metaculus_posts(METACULUS)
        self.assertEqual([p.question_id for p in posts], ["31001", "31002", "31003"])
        self.assertEqual([p.kind for p in posts], ["binary", "group", "numeric"])
        self.assertEqual([p.probability for p in posts], [None, None, None], "never invent the withheld number")
        self.assertEqual(posts[0].url, "https://www.metaculus.com/questions/31001/")
        self.assertEqual((posts[0].forecasters, posts[0].close_date), (412, "2027-12-31"))
        self.assertIsNone(posts[0].volume)

    def test_probability_is_read_when_the_payload_carries_one(self) -> None:
        self.assertEqual(parse_metaculus_posts(metaculus_with_probability(0.35))[0].probability, 0.35)
        self.assertEqual(parse_metaculus_posts(metaculus_with_probability(0.2, method="unweighted"))[0].probability, 0.2)
        for bad in (None, "n/a", 1.4, -0.1):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_metaculus_posts(metaculus_with_probability(bad))[0].probability)

    def test_bad_shape_raises(self) -> None:
        for payload in (None, [], {"results": None}, {"detail": "Not found."}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_metaculus_posts(payload)


class ForecastCrowdProviderTests(unittest.TestCase):
    def client(self, **overrides: Any) -> RoutedClient:
        routes: dict[str, Any] = {MANIFOLD_SEARCH_URL: MANIFOLD, METACULUS_POSTS_URL: METACULUS}
        names = {"manifold": MANIFOLD_SEARCH_URL, "metaculus": METACULUS_POSTS_URL}
        for name, value in overrides.items():
            routes[names[name]] = value
        return RoutedClient(routes)

    def test_search_both_communities(self) -> None:
        client = self.client()
        result = ForecastCrowdProvider(client).search("  US   recession ", limit=5)
        self.assertEqual(result.query, "US recession")
        self.assertEqual(len(result.from_source("manifold")), 5)
        self.assertEqual(len(result.from_source("Metaculus")), 3)
        self.assertEqual(result.errors, {})
        self.assertEqual([f.question_id for f in result.priced], ["big1", "abc123"], "most forecasters first; open binary only")
        self.assertEqual([f.question_id for f in result.unpriced], ["multi", "odd", "31001", "31002", "31003"])
        self.assertIn((MANIFOLD_SEARCH_URL, {"term": "US recession", "limit": 5}), client.calls)
        self.assertIn((METACULUS_POSTS_URL, {"search": "US recession", "limit": 5}), client.calls)

    def test_metaculus_alone_yields_no_priced_forecast(self) -> None:
        result = ForecastCrowdProvider(self.client()).search("US recession", sources=("metaculus",))
        self.assertEqual(result.priced, ())
        self.assertEqual(len(result.unpriced), 3)
        self.assertIn("withholds the community prediction", METACULUS_WITHHELD_NOTE)

    def test_one_source_down_degrades(self) -> None:
        for failure, name in ((http_error(403), "HttpClientError"), (http_error(None), "HttpClientError"),
                              ({"detail": "throttled"}, "ProviderParseError")):
            with self.subTest(failure=failure):
                result = ForecastCrowdProvider(self.client(metaculus=failure)).search("US recession")
                self.assertEqual(len(result.forecasts), 5)
                self.assertEqual(list(result.errors), ["metaculus"])
                self.assertIn(name, result.errors["metaculus"])
        result = ForecastCrowdProvider(self.client(manifold=http_error(429))).search("US recession")
        self.assertEqual(list(result.errors), ["manifold"])
        self.assertEqual(result.priced, ())

    def test_both_down_raises(self) -> None:
        provider = ForecastCrowdProvider(self.client(manifold=http_error(None), metaculus=http_error(503)))
        with self.assertRaisesRegex(ProviderError, "no forecast source answered"):
            provider.search("US recession")
        with self.assertRaises(HttpClientError):
            provider.search_manifold("US recession")

    def test_no_match_is_an_empty_result_not_an_error(self) -> None:
        result = ForecastCrowdProvider(self.client(manifold=[], metaculus={"results": []})).search("zzz qqq")
        self.assertEqual((result.forecasts, result.errors), ((), {}))

    def test_arguments(self) -> None:
        client = self.client()
        provider = ForecastCrowdProvider(client)
        for query in ("", "   "):
            with self.assertRaisesRegex(ValueError, "query is required"):
                provider.search(query)
        with self.assertRaisesRegex(ValueError, "unknown forecast source 'kalshi'"):
            provider.search("x", sources=("kalshi",))
        provider.search_manifold("fed", limit=0)
        provider.search_manifold("fed", limit=0)
        self.assertEqual(client.calls, [(MANIFOLD_SEARCH_URL, {"term": "fed", "limit": 1})], "clamped and cached")
        self.assertEqual(provider.describe().provider_id, "forecast_crowd")


if __name__ == "__main__":
    unittest.main()

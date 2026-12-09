from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.providers import PolymarketEventQuery, PolymarketProvider


def _fixture(name: str) -> Any:
    path = Path(__file__).resolve().parent / "fixtures" / name
    return json.loads(path.read_text())


class FakeJsonClient:
    def __init__(self, *, events_payload: list[Mapping[str, Any]], book_payload: Mapping[str, Any]):
        self.events_payload = events_payload
        self.book_payload = book_payload
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, params))
        if url.endswith("/events"):
            if params and params.get("slug") == "missing-slug":
                return []
            return self.events_payload
        if url.endswith("/book"):
            return self.book_payload
        raise AssertionError(f"unexpected url: {url}")


class PolymarketProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake_client = FakeJsonClient(
            events_payload=_fixture("polymarket_events.json"),
            book_payload=_fixture("polymarket_book.json"),
        )
        self.provider = PolymarketProvider(http_client=self.fake_client)

    def test_list_events_normalizes_primary_market_and_probabilities(self) -> None:
        events = self.provider.list_events(PolymarketEventQuery(limit=1))
        self.assertEqual(len(events), 1)

        event = events[0]
        market = event.primary_market()

        self.assertIsNotNone(market)
        assert market is not None
        self.assertEqual(event.slug, "microstrategy-sell-any-bitcoin-in-2025")
        self.assertEqual(market.slug, "microstrategy-sells-any-bitcoin-by-december-31-2026")
        self.assertAlmostEqual(market.yes_probability or 0.0, 0.155)
        self.assertEqual(
            market.token_id_for("yes"),
            "111128191581505463501777127559667396812474366956707382672202929745167742497287",
        )
        self.assertEqual(self.fake_client.calls[0][1]["order"], "volume24hr")

    def test_get_event_returns_none_when_missing(self) -> None:
        event = self.provider.get_event("missing-slug")
        self.assertIsNone(event)

    def test_get_order_book_sorts_levels_and_computes_spread(self) -> None:
        book = self.provider.get_order_book(
            "111128191581505463501777127559667396812474366956707382672202929745167742497287"
        )

        self.assertEqual(book.timestamp_ms, 1773198857001)
        self.assertAlmostEqual(book.best_bid or 0.0, 0.15)
        self.assertAlmostEqual(book.best_ask or 0.0, 0.16)
        self.assertAlmostEqual(book.spread or 0.0, 0.01)
        self.assertEqual(len(book.bids), 3)
        self.assertEqual(len(book.asks), 3)


def _event(slug: str, title: str, *, volume24hr: float | None = None, closed: bool = False) -> dict[str, Any]:
    return {
        "id": slug,
        "slug": slug,
        "title": title,
        "active": True,
        "closed": closed,
        "volume24hr": volume24hr,
        "markets": [
            {
                "id": f"m-{slug}",
                "slug": slug,
                "question": title,
                "active": True,
                "closed": closed,
                "outcomes": '["Yes", "No"]',
                "outcomePrices": '["0.25", "0.75"]',
            }
        ],
    }


class SearchClient:
    """Tag lookup answers from ``tagged``; full-text search answers from ``found``."""

    def __init__(self, *, tagged: list[dict[str, Any]], found: Any) -> None:
        self.tagged = tagged
        self.found = found
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, params))
        if url.endswith("/events"):
            return self.tagged
        if url.endswith("/public-search"):
            if isinstance(self.found, Exception):
                raise self.found
            return self.found
        raise AssertionError(f"unexpected url: {url}")

    def searched(self) -> list[Mapping[str, object] | None]:
        return [params for url, params in self.calls if url.endswith("/public-search")]


class PolymarketKeywordSearchTests(unittest.TestCase):
    """A phrase that is not a tag used to come back as an empty list, silently."""

    def test_phrase_that_is_not_a_tag_is_found_through_search(self) -> None:
        client = SearchClient(
            tagged=[],
            found={"events": [_event("fed-decision-in-december", "Fed Decision in December?", volume24hr=9.0)]},
        )
        events = PolymarketProvider(http_client=client).list_events(
            PolymarketEventQuery(slug_contains="fed-decision", limit=5)
        )
        self.assertEqual([e.slug for e in events], ["fed-decision-in-december"])
        self.assertEqual(client.searched()[0]["q"], "fed decision")
        self.assertEqual(client.searched()[0]["events_status"], "active")

    def test_search_tops_up_a_short_tag_result_and_reorders_by_volume(self) -> None:
        client = SearchClient(
            tagged=[_event("japan-recession-in-2026", "Japan recession in 2026?")],
            found={
                "events": [
                    _event("japan-recession-in-2026", "Japan recession in 2026?"),
                    _event("us-recession-by-end-of-2026", "US recession by end of 2026?", volume24hr=1816.0),
                ]
            },
        )
        events = PolymarketProvider(http_client=client).list_events(
            PolymarketEventQuery(slug_contains="recession", limit=5)
        )
        self.assertEqual(
            [e.slug for e in events],
            ["us-recession-by-end-of-2026", "japan-recession-in-2026"],
        )

    def test_search_hits_must_contain_every_keyword(self) -> None:
        client = SearchClient(
            tagged=[],
            found={
                "events": [
                    _event("presidential-election-winner-2028", "Presidential Election Winner 2028"),
                    _event("us-tariff-rate-on-china", "US tariff rate on China?"),
                ]
            },
        )
        events = PolymarketProvider(http_client=client).list_events(
            PolymarketEventQuery(slug_contains="president-2028", limit=5)
        )
        self.assertEqual([e.slug for e in events], ["presidential-election-winner-2028"])

    def test_closed_events_from_search_are_dropped_by_default(self) -> None:
        client = SearchClient(
            tagged=[],
            found={"events": [_event("us-recession-in-2025", "US recession in 2025?", closed=True)]},
        )
        events = PolymarketProvider(http_client=client).list_events(
            PolymarketEventQuery(slug_contains="recession")
        )
        self.assertEqual(events, [])

    def test_search_is_skipped_when_the_tag_already_fills_the_page(self) -> None:
        client = SearchClient(
            tagged=[_event(f"bitcoin-{i}", f"Bitcoin market {i}") for i in range(3)],
            found={"events": []},
        )
        events = PolymarketProvider(http_client=client).list_events(
            PolymarketEventQuery(slug_contains="bitcoin", limit=3)
        )
        self.assertEqual(len(events), 3)
        self.assertEqual(client.searched(), [])

    def test_search_failure_keeps_the_tag_results(self) -> None:
        from digital_oracle.http import HttpClientError

        client = SearchClient(
            tagged=[_event("taiwan-blockade", "China blockades Taiwan?")],
            found=HttpClientError("request failed (HTTP 500): search", status=500),
        )
        events = PolymarketProvider(http_client=client).list_events(
            PolymarketEventQuery(slug_contains="taiwan", limit=5)
        )
        self.assertEqual([e.slug for e in events], ["taiwan-blockade"])

    def test_no_keyword_means_no_search(self) -> None:
        client = SearchClient(tagged=[_event("anything", "Anything")], found={"events": []})
        PolymarketProvider(http_client=client).list_events(PolymarketEventQuery(limit=5))
        self.assertEqual(client.searched(), [])

    def test_search_events_returns_relevance_order_unfiltered(self) -> None:
        client = SearchClient(
            tagged=[],
            found={
                "events": [
                    _event("ai-bubble-burst-by", "AI bubble burst by...?"),
                    _event("openai-announces-agi", "OpenAI announces AGI?"),
                    _event("old-one", "Resolved AI market", closed=True),
                ]
            },
        )
        provider = PolymarketProvider(http_client=client)
        events = provider.search_events("AI bubble", limit=5)
        self.assertEqual([e.slug for e in events], ["ai-bubble-burst-by", "openai-announces-agi"])
        self.assertAlmostEqual(events[0].primary_market().yes_probability or 0.0, 0.25)

        with_closed = provider.search_events("AI bubble", limit=5, include_closed=True)
        self.assertEqual(len(with_closed), 3)
        self.assertIsNone(client.searched()[-1]["events_status"])

    def test_search_events_tolerates_missing_events_key(self) -> None:
        client = SearchClient(tagged=[], found={"pagination": {"hasMore": False}})
        self.assertEqual(PolymarketProvider(http_client=client).search_events("nothing"), [])


if __name__ == "__main__":
    unittest.main()

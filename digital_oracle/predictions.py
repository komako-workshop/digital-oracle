"""One query, three venues: Polymarket, Kalshi and Manifold side by side.

``search_predictions("US recession")`` asks all three at once and returns the
matching contracts in one shape, so an agent can set real money (Polymarket,
Kalshi) against the crowd (Manifold) without learning three APIs.

What it deliberately does **not** do is decide that two contracts are the same
question. A Polymarket "recession in 2026" and a Kalshi "recession this year"
can settle on different rules and dates; the result says so, and reports the
gap between the best match on each venue as something to check, never as a
mispricing.

Kalshi's documented API has no keyword search over markets, so this module
uses the search endpoint behind kalshi.com (``/v1/search/series``). It is
keyless but unofficial: when it fails, the Kalshi column carries the error and
the other two venues are still returned.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .concurrent import gather
from .http import UrllibJsonClient
from .providers._coerce import _coerce_float
from .providers.forecast_crowd import ForecastCrowdProvider
from .providers.kalshi import KalshiProvider
from .providers.polymarket import PolymarketProvider

__all__ = [
    "KALSHI_SEARCH_URL",
    "PredictionMarket",
    "PredictionSearch",
    "parse_kalshi_search",
    "search_predictions",
]

KALSHI_SEARCH_URL = "https://api.elections.kalshi.com/v1/search/series"

VENUES = ("polymarket", "kalshi", "manifold")

#: Probabilities outside this band are pinned: the market has made up its mind.
_UNDECIDED = (0.03, 0.97)

#: A real-money contract with less traded than this is indicative only.
THIN_USD = 100_000.0
THIN_CONTRACTS = 10_000.0
THIN_TRADERS = 20


@dataclass(frozen=True)
class PredictionMarket:
    venue: str  # "polymarket" | "kalshi" | "manifold"
    #: ``real-money`` or ``play-money``: only the first is money on the line.
    stake: str
    id: str
    title: str
    #: Probability of "yes", 0-1. ``None`` when the venue has no price for it.
    probability: float | None
    volume: float | None
    volume_unit: str  # "USD", "contracts" or "mana"
    closes: str | None  # ISO date
    url: str
    #: Too little behind the price to lean on it.
    thin: bool

    @property
    def probability_pct(self) -> float | None:
        return None if self.probability is None else round(self.probability * 100.0, 2)

    @property
    def line(self) -> str:
        price = "no price" if self.probability is None else f"{self.probability * 100.0:.1f}%"
        if self.volume is None:
            volume = ""
        elif self.volume_unit == "USD":
            volume = f", ${self.volume:,.0f} traded"
        else:
            volume = f", {self.volume:,.0f} {self.volume_unit}"
        closes = f", closes {self.closes}" if self.closes else ""
        return f"{self.venue}: {self.title[:110]} = {price}{volume}{closes}{' [thin]' if self.thin else ''}"


@dataclass(frozen=True)
class PredictionSearch:
    query: str
    markets: tuple[PredictionMarket, ...]
    #: venue → why it returned nothing.
    errors: dict[str, str] = field(default_factory=dict)

    def from_venue(self, venue: str) -> tuple[PredictionMarket, ...]:
        return tuple(market for market in self.markets if market.venue == venue)

    def best(self, venue: str) -> PredictionMarket | None:
        """The venue's first priced match: its own relevance order, undecided contracts first."""
        priced = [market for market in self.from_venue(venue) if market.probability is not None]
        undecided = [market for market in priced if not _pinned(market)]
        return (undecided or priced or [None])[0]

    @property
    def spread_pp(self) -> float | None:
        """Largest gap, in points, between the venues' best matches that are still undecided.

        A contract pinned near 0 or 100% has all but settled (a "recession in
        2026" contract in December 2026): setting it against a live one would
        report a gap that is only a difference of deadlines.
        """
        values = [best.probability for venue in VENUES
                  if (best := self.best(venue)) is not None and not _pinned(best)]
        if len(values) < 2:
            return None
        return round((max(values) - min(values)) * 100.0, 2)

    @property
    def summary_line(self) -> str:
        parts = []
        for venue in VENUES:
            best = self.best(venue)
            if best is not None and best.probability is not None:
                flags = (" [near-settled]" if _pinned(best) else "") + (" [thin]" if best.thin else "")
                parts.append(f"{venue} {best.probability * 100.0:.1f}%{flags}")
            elif venue in self.errors:
                parts.append(f"{venue} unavailable")
            else:
                parts.append(f"{venue} no match")
        line = f"{self.query}: " + " · ".join(parts)
        spread = self.spread_pp
        if spread is not None:
            line += (
                f" | top matches differ by {spread:.1f}pp; they may not be the same question: "
                "compare titles, deadlines and resolution rules before reading the gap"
            )
        return line


def _pinned(market: PredictionMarket) -> bool:
    """No price, or one so close to 0 or 100% that the market has made up its mind."""
    low, high = _UNDECIDED
    return market.probability is None or not low <= market.probability <= high


# ── Polymarket ───────────────────────────────────────────────────


def _polymarket_rows(provider: Any, query: str, limit: int) -> list[PredictionMarket]:
    rows: list[PredictionMarket] = []
    for event in provider.search_events(query, limit=limit):
        market = event.primary_market()
        if market is None or market.closed:
            continue
        volume = market.volume if market.volume is not None else event.volume
        end = market.end_date or event.end_date
        rows.append(
            PredictionMarket(
                venue="polymarket",
                stake="real-money",
                id=market.slug or event.slug or market.id,
                title=market.question or event.title,
                probability=market.yes_probability,
                volume=volume,
                volume_unit="USD",
                closes=end[:10] if isinstance(end, str) and len(end) >= 10 else None,
                url=f"https://polymarket.com/event/{event.slug}" if event.slug else "",
                thin=volume is None or volume < THIN_USD,
            )
        )
    return rows[:limit]


# ── Kalshi ───────────────────────────────────────────────────────


def _dollars(raw: Mapping[str, Any], name: str) -> float | None:
    """A price in dollars (0-1): the ``*_dollars`` string when present, else cents."""
    exact = _coerce_float(raw.get(f"{name}_dollars"))
    if exact is not None:
        return exact
    cents = _coerce_float(raw.get(name))
    return None if cents is None else cents / 100.0


def _kalshi_probability(raw: Mapping[str, Any]) -> float | None:
    """Midpoint of a two-sided book, else the last trade. Empty sides are not prices."""
    bid, ask, last = _dollars(raw, "yes_bid"), _dollars(raw, "yes_ask"), _dollars(raw, "last_price")
    if bid is not None and ask is not None and bid > 0.0 and 0.0 < ask < 1.0:
        return (bid + ask) / 2.0
    if last is not None and last > 0.0:
        return last
    return None


def parse_kalshi_search(payload: Any, *, limit: int = 5) -> list[PredictionMarket]:
    """Rows of the kalshi.com search response: one per event, quoting its liveliest market."""
    if not isinstance(payload, Mapping):
        raise ValueError("expected the Kalshi search payload to be an object")
    page = payload.get("current_page")
    if not isinstance(page, list):
        raise ValueError("the Kalshi search payload has no current_page list")
    rows: list[PredictionMarket] = []
    for item in page:
        if not isinstance(item, Mapping):
            continue
        markets = [market for market in item.get("markets") or [] if isinstance(market, Mapping)]
        open_markets = [market for market in markets if not market.get("result")]
        if not open_markets:
            continue
        low, high = _UNDECIDED
        priced = [(market, _kalshi_probability(market)) for market in open_markets]
        undecided = [pair for pair in priced if pair[1] is not None and low <= pair[1] <= high]
        candidates = undecided or [pair for pair in priced if pair[1] is not None] or priced
        chosen, probability = max(candidates, key=lambda pair: _coerce_float(pair[0].get("volume")) or 0.0)
        ticker = str(chosen.get("ticker") or item.get("event_ticker") or "")
        event_title = str(item.get("event_title") or item.get("series_title") or "")
        title = str(chosen.get("title") or event_title)
        subtitle = str(chosen.get("yes_subtitle") or "")
        if len(open_markets) > 1 and subtitle and subtitle.lower() not in title.lower():
            title = f"{title} [{subtitle}]"
        volume = _coerce_float(chosen.get("volume"))
        close = chosen.get("close_ts")
        series = str(item.get("series_ticker") or "")
        rows.append(
            PredictionMarket(
                venue="kalshi",
                stake="real-money",
                id=ticker,
                title=title,
                probability=probability,
                volume=volume,
                volume_unit="contracts",
                closes=close[:10] if isinstance(close, str) and len(close) >= 10 else None,
                url=f"https://kalshi.com/markets/{series.lower()}" if series else "",
                thin=volume is None or volume < THIN_CONTRACTS,
            )
        )
        if len(rows) >= limit:
            break
    return rows


def _kalshi_rows(provider: Any, query: str, limit: int) -> list[PredictionMarket]:
    client = getattr(provider, "http_client", None) or UrllibJsonClient()
    payload = client.get_json(
        KALSHI_SEARCH_URL,
        params={"query": query, "order_by": "querymatch", "page_size": max(limit, 5)},
    )
    return parse_kalshi_search(payload, limit=limit)


# ── Manifold ─────────────────────────────────────────────────────


def _manifold_rows(provider: Any, query: str, limit: int) -> list[PredictionMarket]:
    rows: list[PredictionMarket] = []
    for forecast in provider.search_manifold(query, limit=limit):
        if forecast.resolved or not forecast.is_binary:
            continue
        rows.append(
            PredictionMarket(
                venue="manifold",
                stake="play-money",
                id=forecast.question_id,
                title=forecast.title,
                probability=forecast.probability,
                volume=forecast.volume,
                volume_unit="mana",
                closes=forecast.close_date,
                url=forecast.url,
                thin=forecast.forecasters is None or forecast.forecasters < THIN_TRADERS,
            )
        )
    return rows[:limit]


def search_predictions(
    query: str,
    *,
    limit: int = 5,
    polymarket: Any | None = None,
    kalshi: Any | None = None,
    crowd: Any | None = None,
    venues: Sequence[str] = VENUES,
    timeout_seconds: float | None = 40.0,
) -> PredictionSearch:
    """Search Polymarket, Kalshi and Manifold in parallel for contracts matching ``query``.

    A venue that fails or times out is listed in ``errors`` and the others are
    still returned. Pass providers to reuse their caches, or fakes in tests.
    """
    text = " ".join(str(query or "").split())
    if not text:
        raise ValueError("query is required")
    count = max(1, min(int(limit), 20))
    tasks = {
        "polymarket": lambda: _polymarket_rows(polymarket or PolymarketProvider(), text, count),
        "kalshi": lambda: _kalshi_rows(kalshi or KalshiProvider(), text, count),
        "manifold": lambda: _manifold_rows(crowd or ForecastCrowdProvider(), text, count),
    }
    wanted = [venue for venue in VENUES if venue in set(venues)]
    outcome = gather({venue: tasks[venue] for venue in wanted}, timeout_seconds=timeout_seconds)
    markets: list[PredictionMarket] = []
    errors: dict[str, str] = {}
    for venue in wanted:
        if venue in outcome.errors:
            exc = outcome.errors[venue]
            message = " ".join(f"{type(exc).__name__}: {exc}".split())
            errors[venue] = message if len(message) <= 200 else message[:199] + "…"
            continue
        markets.extend(outcome.results.get(venue) or [])
    return PredictionSearch(query=text, markets=tuple(markets), errors=errors)

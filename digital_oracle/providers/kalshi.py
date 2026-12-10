from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Protocol

from digital_oracle.cache import TTLCache
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._series import Observation, delta_over_days, sorted_observations, utc_date_from_epoch
from .base import ProviderError, ProviderParseError, SignalProvider

KALSHI_API_URL = "https://api.elections.kalshi.com/trade-api/v2"


class KalshiHttpClient(JsonHttpClient, Protocol):
    pass


def _unwrap_object(payload: Any, *, key: str) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        raise ProviderParseError("expected Kalshi payload to be an object")
    value = payload.get(key)
    if not isinstance(value, Mapping):
        raise ProviderParseError(f"expected Kalshi payload.{key} to be an object")
    return value


def _unwrap_list(payload: Any, *, key: str) -> list[object]:
    if not isinstance(payload, Mapping):
        raise ProviderParseError("expected Kalshi payload to be an object")
    value = payload.get(key)
    if not isinstance(value, list):
        raise ProviderParseError(f"expected Kalshi payload.{key} to be a list")
    return value


def _cent_probability(value: object) -> float | None:
    raw = _coerce_float(value)
    if raw is None:
        return None
    return raw / 100.0


def _price(raw: Mapping[str, Any], name: str) -> float | None:
    """Read a quote as a 0-1 probability.

    Kalshi now ships prices as dollar strings (``yes_bid_dollars: "0.0600"``).
    The integer-cent fields this provider was written against (``yes_bid: 6``)
    were removed from the API, so they are only a fallback for old snapshots.
    """
    dollars = _coerce_float(raw.get(f"{name}_dollars"))
    if dollars is not None:
        return dollars
    return _cent_probability(raw.get(name))


def _quantity(raw: Mapping[str, Any], name: str) -> float | None:
    """Read a contract count: fixed-point string (``volume_fp``) or legacy number."""
    fixed_point = _coerce_float(raw.get(f"{name}_fp"))
    if fixed_point is not None:
        return fixed_point
    return _coerce_float(raw.get(name))


def _first_float(*values: object) -> float | None:
    for value in values:
        number = _coerce_float(value)
        if number is not None:
            return number
    return None


def _text(raw: Mapping[str, Any], name: str) -> str | None:
    value = raw.get(name)
    return value if isinstance(value, str) else None


#: The series catalogue changes rarely and the full listing is ~20 MB.
SERIES_TTL_SECONDS = 3600.0

#: The largest ``limit`` the markets endpoint accepts (it answers HTTP 400 above it).
MAX_PAGE_SIZE = 1000


@dataclass(frozen=True)
class KalshiMarketQuery:
    limit: int = 20
    cursor: str | None = None
    status: str | None = "open"
    event_ticker: str | None = None
    series_ticker: str | None = None
    tickers: tuple[str, ...] = ()
    exclude_multivariate: bool = True


@dataclass(frozen=True)
class KalshiSeriesQuery:
    """Find series tickers by topic — Kalshi has no keyword search on markets."""

    #: Server-side filter, e.g. "Economics", "Financials", "Commodities",
    #: "Crypto", "Politics", "Elections". Strongly recommended: the unfiltered
    #: catalogue is ~20 MB.
    category: str | None = None
    #: Client-side, case-insensitive. Every word must appear in the series
    #: title, ticker or tags ("fed funds" matches "Fed funds rate").
    title_contains: str | None = None
    limit: int = 50


@dataclass(frozen=True)
class KalshiSeries:
    ticker: str
    title: str
    category: str | None
    frequency: str | None
    tags: tuple[str, ...] = ()


@dataclass
class KalshiMarket:
    ticker: str
    event_ticker: str
    status: str
    market_type: str
    title: str
    subtitle: str | None
    yes_sub_title: str | None
    no_sub_title: str | None
    yes_bid: float | None
    yes_ask: float | None
    no_bid: float | None
    no_ask: float | None
    last_price: float | None
    volume: float | None
    volume_24h: float | None
    open_interest: float | None
    liquidity: float | None
    strike_type: str | None
    floor_strike: float | None
    open_time: str | None
    close_time: str | None
    expiration_time: str | None
    rules_primary: str | None
    rules_secondary: str | None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @property
    def midpoint(self) -> float | None:
        if self.yes_bid is None or self.yes_ask is None:
            return None
        return (self.yes_bid + self.yes_ask) / 2.0

    @property
    def yes_probability(self) -> float | None:
        """Probability estimate for the "yes" outcome.

        Midpoint of yes_bid/yes_ask when the book is two-sided, otherwise the
        last trade.  Kalshi reports an empty side as bid ``0`` / ask ``1``, so a
        naive midpoint would read every untraded market as a coin flip; those
        placeholder quotes are not treated as prices.  Returns ``None`` when the
        market has neither a real quote nor a trade.
        """
        has_bid = self.yes_bid is not None and self.yes_bid > 0.0
        has_ask = self.yes_ask is not None and self.yes_ask < 1.0
        if has_bid and has_ask:
            return self.midpoint
        if self.last_price is not None and self.last_price > 0.0:
            return self.last_price
        if has_bid or has_ask:
            return self.midpoint
        return None


@dataclass
class KalshiEvent:
    event_ticker: str
    series_ticker: str
    title: str
    subtitle: str | None
    category: str | None
    strike_date: str | None
    mutually_exclusive: bool | None
    available_on_brokers: bool | None
    markets: tuple[KalshiMarket, ...]
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def market_by_ticker(self, ticker: str) -> KalshiMarket:
        for market in self.markets:
            if market.ticker == ticker:
                return market
        raise KeyError(ticker)

    def most_active_market(self) -> KalshiMarket:
        if not self.markets:
            raise ProviderParseError("event has no markets")
        return max(
            self.markets,
            key=lambda market: (
                market.volume_24h or 0.0,
                market.volume or 0.0,
                market.open_interest or 0.0,
            ),
        )


@dataclass(frozen=True)
class KalshiOrderLevel:
    price: float
    size: float


@dataclass
class KalshiOrderBook:
    market_ticker: str
    yes_bids: tuple[KalshiOrderLevel, ...]
    no_bids: tuple[KalshiOrderLevel, ...]
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @property
    def best_yes_bid(self) -> float | None:
        if not self.yes_bids:
            return None
        return self.yes_bids[0].price

    @property
    def best_no_bid(self) -> float | None:
        if not self.no_bids:
            return None
        return self.no_bids[0].price

    @property
    def best_yes_ask(self) -> float | None:
        if self.best_no_bid is None:
            return None
        return 1.0 - self.best_no_bid

    @property
    def best_no_ask(self) -> float | None:
        if self.best_yes_bid is None:
            return None
        return 1.0 - self.best_yes_bid

    @property
    def yes_spread(self) -> float | None:
        if self.best_yes_bid is None or self.best_yes_ask is None:
            return None
        return self.best_yes_ask - self.best_yes_bid

    @property
    def midpoint(self) -> float | None:
        if self.best_yes_bid is None or self.best_yes_ask is None:
            return None
        return (self.best_yes_bid + self.best_yes_ask) / 2.0


@dataclass(frozen=True)
class KalshiCandle:
    end_ts: int
    date: str  # UTC date the candle closed on
    #: Yes probability at the close, 0-1: last trade, else the quote midpoint.
    probability: float | None
    close: float | None  # last traded price in the period (None = no trade)
    yes_bid: float | None
    yes_ask: float | None
    volume: float | None
    open_interest: float | None


@dataclass(frozen=True)
class KalshiPriceHistory:
    """Candlesticks for one market, oldest first."""

    ticker: str
    series_ticker: str
    period_minutes: int
    candles: tuple[KalshiCandle, ...]

    @property
    def observations(self) -> tuple[Observation, ...]:
        """One probability per day (the last candle of each day wins)."""
        return sorted_observations(
            Observation(candle.date, candle.probability)
            for candle in self.candles
            if candle.probability is not None
        )

    @property
    def latest_probability(self) -> float | None:
        rows = self.observations
        return rows[-1].value if rows else None

    @property
    def latest_date(self) -> str | None:
        rows = self.observations
        return rows[-1].date if rows else None

    @property
    def delta_7d(self) -> float | None:
        """Change in the yes probability over 7 days, in probability points (0-1)."""
        return delta_over_days(self.observations, 7)

    @property
    def delta_30d(self) -> float | None:
        return delta_over_days(self.observations, 30)

    @property
    def total_volume(self) -> float:
        return sum(candle.volume or 0.0 for candle in self.candles)


def _candle_side(raw: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    side = raw.get(name)
    return side if isinstance(side, Mapping) else {}


def _parse_candle(raw: Mapping[str, Any]) -> KalshiCandle | None:
    end_ts = _coerce_float(raw.get("end_period_ts"))
    if end_ts is None:
        return None
    price, bid, ask = (_candle_side(raw, name) for name in ("price", "yes_bid", "yes_ask"))
    close = _price(price, "close")
    yes_bid = _price(bid, "close")
    yes_ask = _price(ask, "close")
    probability = close
    if probability is None:
        # No trade in the period. A two-sided quote gives a midpoint; a
        # one-sided book (bid 0) only bounds the price, so fall back to the
        # last price that actually traded.
        if yes_bid is not None and yes_ask is not None and yes_bid > 0 and yes_ask > 0:
            probability = (yes_bid + yes_ask) / 2.0
        else:
            probability = _price(price, "previous")
    return KalshiCandle(
        end_ts=int(end_ts),
        date=utc_date_from_epoch(end_ts),
        probability=probability,
        close=close,
        yes_bid=yes_bid,
        yes_ask=yes_ask,
        volume=_quantity(raw, "volume"),
        open_interest=_quantity(raw, "open_interest"),
    )


class KalshiProvider(SignalProvider):
    provider_id = "kalshi"
    display_name = "Kalshi"
    capabilities = ("event_markets", "order_book", "price_history")

    def __init__(self, http_client: KalshiHttpClient | None = None):
        self.http_client = http_client or UrllibJsonClient()
        self._series_cache = TTLCache(max_entries=32)

    def list_series(self, query: KalshiSeriesQuery | None = None) -> list[KalshiSeries]:
        """List series (the ``series_ticker`` values ``list_markets`` filters on).

        Current series are prefixed ``KX``; un-prefixed tickers are legacy
        series that usually have no open markets, so they are sorted last.
        """
        query = query or KalshiSeriesQuery()
        payload = self._series_cache.get_or_call(
            query.category,
            SERIES_TTL_SECONDS,
            lambda: self.http_client.get_json(
                f"{KALSHI_API_URL}/series", params={"category": query.category}
            ),
        )
        words = (query.title_contains or "").lower().split()
        matches: list[KalshiSeries] = []
        for raw in _unwrap_list(payload, key="series"):
            if not isinstance(raw, Mapping):
                continue
            raw_tags = raw.get("tags")
            tags = tuple(str(tag) for tag in raw_tags) if isinstance(raw_tags, list) else ()
            series = KalshiSeries(
                ticker=str(raw.get("ticker", "")),
                title=str(raw.get("title", "")),
                category=_text(raw, "category"),
                frequency=_text(raw, "frequency"),
                tags=tags,
            )
            haystack = " ".join((series.title, series.ticker, *series.tags)).lower()
            if all(word in haystack for word in words):
                matches.append(series)
        matches.sort(key=lambda item: (not item.ticker.startswith("KX"), item.ticker))
        return matches[: max(0, query.limit)]

    def list_markets(self, query: KalshiMarketQuery | None = None) -> list[KalshiMarket]:
        """One page of markets: at most ``query.limit`` rows, in Kalshi's own order.

        A series with several events (``KXFED`` lists every upcoming meeting)
        does not fit one small page, and the page is not ordered by date — use
        :meth:`list_all_markets` when the answer must be complete.
        """
        return self._markets_page(query or KalshiMarketQuery())[0]

    def list_all_markets(
        self,
        query: KalshiMarketQuery | None = None,
        *,
        max_pages: int = 10,
    ) -> list[KalshiMarket]:
        """Every market matching ``query``, following the cursor page by page.

        Pages are always :data:`MAX_PAGE_SIZE` rows — ``query.limit`` is not
        used here — starting from ``query.cursor``. A market repeated across
        pages is returned once.

        ``max_pages`` bounds the requests, so a cursor that never ends cannot
        loop forever. A listing that is still going after that many pages
        raises :class:`ProviderError` rather than returning a silent part of
        the answer: narrow the query (``event_ticker``) or raise ``max_pages``.
        """
        if max_pages < 1:
            raise ValueError("max_pages must be at least 1")
        query = query or KalshiMarketQuery()
        markets: list[KalshiMarket] = []
        seen_tickers: set[str] = set()
        seen_cursors: set[str] = set()
        cursor = query.cursor
        for _ in range(max_pages):
            page, cursor = self._markets_page(replace(query, limit=MAX_PAGE_SIZE, cursor=cursor))
            for market in page:
                if market.ticker not in seen_tickers:
                    seen_tickers.add(market.ticker)
                    markets.append(market)
            if not page or not cursor or cursor in seen_cursors:
                return markets
            seen_cursors.add(cursor)
        raise ProviderError(
            f"Kalshi listing did not end after {max_pages} pages ({len(markets)} markets): "
            "narrow the query with event_ticker or raise max_pages"
        )

    def _markets_page(self, query: KalshiMarketQuery) -> tuple[list[KalshiMarket], str | None]:
        """One page of markets and the cursor of the next (``None`` on the last page)."""
        payload = self.http_client.get_json(
            f"{KALSHI_API_URL}/markets",
            params={
                "limit": query.limit,
                "cursor": query.cursor,
                "status": query.status,
                "event_ticker": query.event_ticker,
                "series_ticker": query.series_ticker,
                "tickers": ",".join(query.tickers) if query.tickers else None,
                "mve_filter": "exclude" if query.exclude_multivariate else None,
            },
        )
        raw_markets = _unwrap_list(payload, key="markets")
        markets: list[KalshiMarket] = []
        for raw in raw_markets:
            if not isinstance(raw, Mapping):
                raise ProviderParseError("expected Kalshi market rows to be objects")
            markets.append(self._parse_market(raw))
        cursor = payload.get("cursor") if isinstance(payload, Mapping) else None
        return markets, cursor if isinstance(cursor, str) and cursor else None

    def get_market(self, ticker: str) -> KalshiMarket:
        payload = self.http_client.get_json(f"{KALSHI_API_URL}/markets/{ticker}")
        raw = _unwrap_object(payload, key="market")
        return self._parse_market(raw)

    def get_event(self, event_ticker: str) -> KalshiEvent:
        payload = self.http_client.get_json(f"{KALSHI_API_URL}/events/{event_ticker}")
        raw_event = _unwrap_object(payload, key="event")
        raw_markets = _unwrap_list(payload, key="markets")
        markets: list[KalshiMarket] = []
        for raw in raw_markets:
            if not isinstance(raw, Mapping):
                raise ProviderParseError("expected Kalshi event markets to be objects")
            markets.append(self._parse_market(raw))
        return KalshiEvent(
            event_ticker=str(raw_event.get("event_ticker", "")),
            series_ticker=str(raw_event.get("series_ticker", "")),
            title=str(raw_event.get("title", "")),
            subtitle=raw_event.get("sub_title") if isinstance(raw_event.get("sub_title"), str) else None,
            category=raw_event.get("category") if isinstance(raw_event.get("category"), str) else None,
            strike_date=raw_event.get("strike_date") if isinstance(raw_event.get("strike_date"), str) else None,
            mutually_exclusive=bool(raw_event.get("mutually_exclusive"))
            if raw_event.get("mutually_exclusive") is not None
            else None,
            available_on_brokers=bool(raw_event.get("available_on_brokers"))
            if raw_event.get("available_on_brokers") is not None
            else None,
            markets=tuple(markets),
            raw=raw_event,
        )

    def get_candlesticks(
        self,
        ticker: str,
        *,
        series_ticker: str | None = None,
        days: int = 35,
        period_interval: int = 1440,
        end_ts: int | None = None,
    ) -> KalshiPriceHistory:
        """Price history for one market, for 7d / 30d probability trends.

        ``period_interval`` is the candle length in minutes and must be 1, 60 or
        1440 (Kalshi accepts nothing else). ``series_ticker`` defaults to the
        part of the market ticker before the first dash (``KXFED-27DEC-T4.25``
        → ``KXFED``), which holds for every series Kalshi lists today.
        """
        cleaned = ticker.strip()
        if not cleaned:
            raise ValueError("ticker is required")
        if period_interval not in (1, 60, 1440):
            raise ValueError("period_interval must be 1, 60 or 1440 minutes")
        series = (series_ticker or cleaned.split("-", 1)[0]).strip()
        end = int(end_ts if end_ts is not None else time.time())
        start = end - max(1, days) * 86400
        payload = self.http_client.get_json(
            f"{KALSHI_API_URL}/series/{series}/markets/{cleaned}/candlesticks",
            params={"start_ts": start, "end_ts": end, "period_interval": period_interval},
        )
        candles = [
            candle
            for candle in (
                _parse_candle(raw)
                for raw in _unwrap_list(payload, key="candlesticks")
                if isinstance(raw, Mapping)
            )
            if candle is not None
        ]
        candles.sort(key=lambda candle: candle.end_ts)
        return KalshiPriceHistory(
            ticker=cleaned,
            series_ticker=series,
            period_minutes=period_interval,
            candles=tuple(candles),
        )

    def get_order_book(self, ticker: str, *, depth: int = 10) -> KalshiOrderBook:
        payload = self.http_client.get_json(
            f"{KALSHI_API_URL}/markets/{ticker}/orderbook",
            params={"depth": depth},
        )
        if not isinstance(payload, Mapping):
            raise ProviderParseError("expected Kalshi orderbook payload to be an object")

        orderbook_fp = payload.get("orderbook_fp")
        orderbook = payload.get("orderbook")
        if isinstance(orderbook_fp, Mapping):
            yes_levels = self._parse_orderbook_side(orderbook_fp.get("yes_dollars"))
            no_levels = self._parse_orderbook_side(orderbook_fp.get("no_dollars"))
        elif isinstance(orderbook, Mapping):
            yes_levels = self._parse_orderbook_side(orderbook.get("yes_dollars") or orderbook.get("yes"), cents_fallback=True)
            no_levels = self._parse_orderbook_side(orderbook.get("no_dollars") or orderbook.get("no"), cents_fallback=True)
        else:
            raise ProviderParseError("expected Kalshi orderbook or orderbook_fp payload")

        return KalshiOrderBook(
            market_ticker=ticker,
            yes_bids=yes_levels,
            no_bids=no_levels,
            raw=payload,
        )

    def _parse_market(self, raw: Mapping[str, Any]) -> KalshiMarket:
        return KalshiMarket(
            ticker=str(raw.get("ticker", "")),
            event_ticker=str(raw.get("event_ticker", "")),
            status=str(raw.get("status", "")),
            market_type=str(raw.get("market_type", "")),
            title=str(raw.get("title", "")),
            subtitle=raw.get("subtitle") if isinstance(raw.get("subtitle"), str) else None,
            yes_sub_title=raw.get("yes_sub_title") if isinstance(raw.get("yes_sub_title"), str) else None,
            no_sub_title=raw.get("no_sub_title") if isinstance(raw.get("no_sub_title"), str) else None,
            yes_bid=_price(raw, "yes_bid"),
            yes_ask=_price(raw, "yes_ask"),
            no_bid=_price(raw, "no_bid"),
            no_ask=_price(raw, "no_ask"),
            last_price=_price(raw, "last_price"),
            volume=_quantity(raw, "volume"),
            volume_24h=_quantity(raw, "volume_24h"),
            open_interest=_quantity(raw, "open_interest"),
            liquidity=_first_float(raw.get("liquidity_dollars"), raw.get("liquidity")),
            strike_type=raw.get("strike_type") if isinstance(raw.get("strike_type"), str) else None,
            floor_strike=_coerce_float(raw.get("floor_strike")),
            open_time=raw.get("open_time") if isinstance(raw.get("open_time"), str) else None,
            close_time=raw.get("close_time") if isinstance(raw.get("close_time"), str) else None,
            expiration_time=raw.get("expiration_time") if isinstance(raw.get("expiration_time"), str) else None,
            rules_primary=raw.get("rules_primary") if isinstance(raw.get("rules_primary"), str) else None,
            rules_secondary=raw.get("rules_secondary") if isinstance(raw.get("rules_secondary"), str) else None,
            raw=raw,
        )

    def _parse_orderbook_side(
        self,
        raw_levels: object,
        *,
        cents_fallback: bool = False,
    ) -> tuple[KalshiOrderLevel, ...]:
        if raw_levels is None:
            return ()
        if not isinstance(raw_levels, list):
            raise ProviderParseError("expected Kalshi orderbook side to be a list")

        levels: list[KalshiOrderLevel] = []
        for raw_level in raw_levels:
            if not isinstance(raw_level, (list, tuple)) or len(raw_level) < 2:
                raise ProviderParseError("expected Kalshi orderbook levels to contain price and size")
            price_raw = raw_level[0]
            size_raw = raw_level[1]
            if cents_fallback and isinstance(price_raw, (int, float)):
                price = float(price_raw) / 100.0
            else:
                price = _coerce_float(price_raw)
            size = _coerce_float(size_raw)
            if price is None or size is None:
                raise ProviderParseError(f"invalid Kalshi orderbook level: {raw_level}")
            levels.append(KalshiOrderLevel(price=price, size=size))
        return tuple(sorted(levels, key=lambda level: level.price, reverse=True))

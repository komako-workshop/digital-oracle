"""Live smoke test: call every provider method against the real upstream.

Unlike the unit tests (offline, deterministic), this module hits the network.
Use it to find out which data sources are healthy *right now, from this host*.

    digital-oracle smoke                      # run everything
    digital-oracle smoke --only kalshi        # one provider (repeatable)
    digital-oracle smoke --json               # JSON on stdout, table on stderr
    digital-oracle smoke --strict             # exit 1 on any non-PASS
    digital-oracle smoke --strict --allow-blocked --jobs 4 --check-timeout 45 --summary ledger.md
                                              # the nightly CI form, see below
    python3 scripts/live_smoke.py             # same thing, from a checkout

Each check is classified as one of:

    PASS          call succeeded, the payload carries the fields we rely on,
                  and (where the source is dated) the data is fresh
    STALE         the call worked but the newest data point is older than the
                  source normally publishes — a feed that quietly stopped
    SCHEMA-DRIFT  upstream answered but the payload no longer parses / is hollow
    RATE-LIMITED  HTTP 429 or an explicit throttle / CAPTCHA response
    GEO-BLOCKED   HTTP 401 / 403 / 451, or an upstream that refuses automated
                  clients — blocked by region or bot protection
    UNREACHABLE   no usable answer from the origin: timeout, connection reset,
                  DNS, or a gateway in front of it answering HTTP 502 / 503 /
                  504 after the client's retries — also when a provider
                  reports that for every host or product it tried. From a
                  datacenter address this is usually a silent block; from
                  your own network it means the host is down
    FAIL          anything else (HTTP 404 / 500, unexpected exception)
    SKIPPED       optional dependency (yfinance) is not installed

A check that needs the result of an earlier one (an order book needs a market
from the listing) takes that earlier check's status when it did not pass, so a
blocked listing is not followed by a row of false SCHEMA-DRIFT.

GEO-BLOCKED, RATE-LIMITED and UNREACHABLE describe the network the smoke ran
from, not the code. ``--allow-blocked`` keeps them out of the ``--strict`` exit
code — for runners on datacenter addresses — while STALE, SCHEMA-DRIFT and FAIL
still fail the run, and so does a run in which fewer than half the checks pass
(a network that blocks most sources proves nothing either way).

A check only passes when its validator returns no complaint, so "200 OK with
every price field empty" is reported as SCHEMA-DRIFT rather than PASS, and a
check that returns a data date is held to a per-source freshness budget.

CME FedWatch is expected to be GEO-BLOCKED (CME rejects automated clients); it
is still probed so that a change in that status is noticed, but it does not
fail ``--strict``. ``FedFundsFuturesProvider`` is the working replacement.

The three crypto venues behind ``crypto_oi`` are each probed on their own
(``okx.get_venue(BTC)`` …). Every one of them is geo-fenced somewhere, so a network
status on a single venue is tolerated too; ``crypto_oi get_many``, which only
needs one venue to answer, is the check that has to pass.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import ssl
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, TextIO, Union
from urllib.error import HTTPError, URLError

from . import (
    BisCreditGapQuery,
    BisProvider,
    BisRateQuery,
    BtcMiningProvider,
    CHINA_MAIN_CONTRACTS,
    CMEFedWatchProvider,
    CboeProvider,
    CftcCotProvider,
    CftcCotQuery,
    CoinGeckoMarketQuery,
    CoinGeckoPriceQuery,
    CoinGeckoProvider,
    ChinaFuturesProvider,
    ChinaMacroProvider,
    CryptoOiProvider,
    DefiLlamaProvider,
    DefiYieldsProvider,
    DeribitFuturesCurveQuery,
    DeribitOptionChainQuery,
    DeribitProvider,
    EastmoneyFundFlowQuery,
    EastmoneyKlineQuery,
    EastmoneyProvider,
    EastmoneyQuoteQuery,
    EastmoneySectorFlowQuery,
    EdgarInsiderQuery,
    EdgarProvider,
    EdgarSearchQuery,
    ExchangeRateQuery,
    FearGreedProvider,
    FedFundsFuturesProvider,
    FinraProvider,
    FiscalDataProvider,
    ForecastCrowdProvider,
    FredProvider,
    GpuCloudProvider,
    GpuSpotProvider,
    HyperliquidProvider,
    KalshiMarketQuery,
    KalshiProvider,
    KalshiSeriesQuery,
    NyFedProvider,
    OpenRouterProvider,
    OptionsChainQuery,
    PolymarketEventQuery,
    PolymarketProvider,
    PriceHistoryQuery,
    REAL_ASSET_SYMBOLS,
    RealAssetsProvider,
    SgeGoldProvider,
    StooqProvider,
    USTreasuryProvider,
    WebSearchProvider,
    WorldBankProvider,
    WorldBankQuery,
    YFinanceProvider,
    YahooPriceProvider,
    YieldCurveQuery,
    ZillowProvider,
    snapshot,
)
from .http import HttpClientError
from .providers.base import ProviderError, ProviderParseError
from .providers.cftc import TFF_MARKETS
from .providers.crypto_oi import VENUES as CRYPTO_OI_VENUES
from .providers.fred import FRED_SERIES

PASS = "PASS"
STALE = "STALE"
FAIL = "FAIL"
RATE_LIMITED = "RATE-LIMITED"
GEO_BLOCKED = "GEO-BLOCKED"
UNREACHABLE = "UNREACHABLE"
SCHEMA_DRIFT = "SCHEMA-DRIFT"
SKIPPED = "SKIPPED"

#: Providers known to be blocked upstream; reported, but not a --strict failure.
EXPECTED_BLOCKED = {"cme_fedwatch"}

#: Statuses that describe the network the smoke ran from, not the provider's
#: code. ``--allow-blocked`` keeps them out of the exit code.
NETWORK_STATUSES = frozenset({GEO_BLOCKED, RATE_LIMITED, UNREACHABLE})

#: Checks that probe one geo-fenced venue on its own. Every exchange fences off
#: some country (Binance answers a US address with HTTP 451, Bybit with 403; a
#: Philippine line cannot reach OKX or Bybit at all), so there is no network on
#: which all three pass. A network status on one of them is the expected
#: reading and never fails ``--strict``; the aggregate check, which needs only
#: one venue, is the one that has to pass.
EXPECTED_PARTIAL: frozenset[tuple[str, str]] = frozenset(
    ("crypto_oi", f"{venue.lower()}.get_venue(BTC)") for venue in CRYPTO_OI_VENUES
)

#: With ``--allow-blocked`` a run must still prove something: at least this
#: share of the checks that ran has to pass.
MIN_PASS_SHARE = 0.5


class Hollow(Exception):
    """Raised by a validator when a response parsed but carries no usable data."""


class MissingPrerequisite(Hollow):
    """A check could not run because an earlier check did not hand it an input.

    ``origin`` is the ``method`` of that earlier check. If it did not pass, the
    dependent check takes its status; if it passed and still left nothing, the
    payload was hollow and the usual SCHEMA-DRIFT applies.
    """

    def __init__(self, message: str, origin: str) -> None:
        super().__init__(message)
        self.origin = origin


class CheckTimeout(Exception):
    """A check ran past ``--check-timeout`` and was abandoned."""


class UpstreamUnavailable(Exception):
    """A composite check came up short only because its upstreams did not answer.

    Carries the network status to report, so a snapshot starved by a blocked
    source reads as that block instead of as SCHEMA-DRIFT.
    """

    def __init__(self, message: str, status: str) -> None:
        super().__init__(message)
        self.smoke_status = status


def _signed(value: float | None, digits: int = 2) -> str:
    """A change for a detail line: ``+0.21``, ``-7.18``, or ``n/a`` when there is none."""
    return "n/a" if value is None else f"{value:+.{digits}f}"


def need(condition: object, message: str) -> None:
    if not condition:
        raise Hollow(message)


def need_from(state: dict[str, Any], key: str, origin: str, message: str) -> Any:
    """``state[key]``, which the earlier check ``origin`` was meant to leave behind."""
    value = state.get(key)
    if not value:
        raise MissingPrerequisite(message, origin)
    return value


@dataclass
class Fresh:
    """A check result that carries the date of the newest data point.

    ``as_of`` older than ``max_age_days`` turns a pass into ``STALE``.
    """

    detail: str
    as_of: str | None
    max_age_days: int


CheckResult = Union[str, Fresh]


@dataclass
class Check:
    provider: str
    method: str
    run: Callable[[], CheckResult]


@dataclass
class Outcome:
    provider: str
    method: str
    status: str
    detail: str
    seconds: float
    #: Date of the newest data point, when the check reports one.
    as_of: str | None = None


def normalize_date(as_of: object) -> str | None:
    """ISO date from an ISO date/timestamp or a US ``MM/DD/YYYY`` date."""
    if not isinstance(as_of, str):
        return None
    text = as_of.strip()
    for candidate, pattern in ((text[:10], "%Y-%m-%d"), (text, "%m/%d/%Y")):
        try:
            return datetime.strptime(candidate, pattern).date().isoformat()
        except ValueError:
            continue
    return None


def data_age_days(as_of: str | None, *, today: date | None = None) -> int | None:
    """Whole days since ``as_of``; ``None`` if it is not a recognizable date."""
    iso = normalize_date(as_of)
    if iso is None:
        return None
    return ((today or datetime.now(timezone.utc).date()) - date.fromisoformat(iso)).days


def judge(result: CheckResult, *, today: date | None = None) -> tuple[str, str, str | None]:
    """Turn a check's return value into ``(status, detail, as_of)``."""
    if not isinstance(result, Fresh):
        return PASS, result, None
    age = data_age_days(result.as_of, today=today)
    if age is None:
        return SCHEMA_DRIFT, f"{result.detail} [no usable data date: {result.as_of!r}]", result.as_of
    as_of = normalize_date(result.as_of)
    if age > result.max_age_days:
        return (
            STALE,
            f"{result.detail} [data {as_of} is {age}d old, budget {result.max_age_days}d]",
            as_of,
        )
    return PASS, f"{result.detail} [data {as_of}]", as_of


def _http_status(exc: BaseException) -> int | None:
    """Walk the exception chain looking for the HTTP status that caused it."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, HTTPError):
            return current.code
        status = getattr(current, "status", None)
        if isinstance(status, int):
            return status
        current = current.__cause__ or current.__context__
    return None


#: Gateway answers: the proxy or CDN in front of the origin replied, the origin
#: did not. The shared client has already retried these three times, so what is
#: left is an upstream that is down or refusing this network (Eastmoney's
#: sector-flow host answers a GitHub-hosted runner with 502 and a home
#: connection with data) — the same thing a timeout says, one hop later.
#: HTTP 500 is not in the set: that is the origin itself failing on our request.
GATEWAY_STATUSES = frozenset({502, 503, 504})

#: Raised when a connection never produced an HTTP answer.
_TRANSPORT_ERRORS = (TimeoutError, ConnectionError, socket.gaierror, ssl.SSLError)


def _never_answered(exc: BaseException) -> bool:
    """True when the failure is the transport's: timeout, reset, refused, DNS, TLS."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (CheckTimeout, *_TRANSPORT_ERRORS)):
            return True
        if isinstance(current, URLError) and not isinstance(current, HTTPError):
            return True
        # The shared client's wording for "every attempt died before a status line".
        if isinstance(current, HttpClientError) and current.status is None and str(current).startswith("request failed ("):
            return True
        current = current.__cause__ or current.__context__
    return False


_UNREACHABLE_WORDING = (
    "timeouterror", "timed out", "connectionerror", "connection reset", "connection refused",
    "connection aborted", "remote end closed", "urlerror", "gaierror", "name or service not known",
    "temporary failure in name resolution", "checktimeout", "remotedisconnected", "connectionreseterror",
)


def network_status_of(message: str) -> str | None:
    """The network status an error *message* describes, or ``None`` if it reads like a real fault.

    For errors that only survive as text (``SnapshotResult.errors``).
    """
    text = message.lower()
    found = re.search(r"\bhttp (\d{3})\b", text)
    code = int(found.group(1)) if found else None
    if code == 429 or "captcha" in text or "rate limit" in text or "too many requests" in text:
        return RATE_LIMITED
    if code in (401, 403, 451) or "blocks automated clients" in text:
        return GEO_BLOCKED
    if code in GATEWAY_STATUSES:
        return UNREACHABLE
    if code is None and any(marker in text for marker in _UNREACHABLE_WORDING):
        return UNREACHABLE
    return None


def _reported_network_status(exc: BaseException) -> str | None:
    """The network status of a :class:`ProviderError` that kept its causes only as text.

    A provider that tries several hosts or products collects what each one
    said and raises one error listing them, ``"; "`` between entries
    (``every Eastmoney host failed — <host>: HttpClientError: request failed
    (HTTP 502 Bad Gateway): …``). The exceptions are gone by then, so the chain
    has nothing to find. Every entry must describe the network: one that reads
    like a real fault keeps the whole error a FAIL.
    """
    if not isinstance(exc, ProviderError):
        return None
    causes = [network_status_of(entry) for entry in str(exc).split("; ") if entry.strip()]
    if causes and all(causes):
        return min(causes, key=SEVERITY.index)
    return None


def classify(exc: BaseException) -> str:
    if isinstance(exc, ImportError):
        return SKIPPED
    if isinstance(exc, UpstreamUnavailable):
        return exc.smoke_status
    if isinstance(exc, (Hollow, ProviderParseError)):
        return SCHEMA_DRIFT
    status = _http_status(exc)
    text = f"{type(exc).__name__}: {exc}".lower()
    if status == 429 or "captcha" in text or "rate limit" in text or "too many requests" in text:
        return RATE_LIMITED
    if status in (401, 403, 451) or "blocks automated clients" in text:
        return GEO_BLOCKED
    if status in GATEWAY_STATUSES:
        return UNREACHABLE
    if status is None and _never_answered(exc):
        return UNREACHABLE
    if status is None:
        return _reported_network_status(exc) or FAIL
    return FAIL


class _AlwaysForbidden:
    """Stand-in client that fails like a bot-challenged CDN, to exercise fallbacks."""

    def get_text(self, url: str, *, params: Any = None) -> str:
        from .http import HttpClientError

        raise HttpClientError(f"request failed (HTTP 403 Forbidden): {url}", status=403, url=url)

    get_json = get_text


def build_checks() -> list[Check]:
    checks: list[Check] = []

    def add(provider: str, method: str, run: Callable[[], str]) -> None:
        checks.append(Check(provider, method, run))

    # ── Polymarket ───────────────────────────────────────────────
    state: dict[str, Any] = {}

    def pm_list() -> str:
        events = PolymarketProvider().list_events(PolymarketEventQuery(limit=5))
        need(events, "no events returned")
        market = next((e.primary_market() for e in events if e.markets), None)
        need(market is not None, "events carry no markets")
        need(market.yes_probability is not None or market.outcomes, "market has no outcome prices")
        state["pm_slug"] = events[0].slug
        state["pm_token"] = next(
            (o.token_id for e in events for m in e.markets for o in m.outcomes if o.token_id and m.active and not m.closed),
            None,
        )
        return f"{len(events)} events; top: {events[0].title[:40]!r}"

    def pm_tag() -> str:
        events = PolymarketProvider().list_events(PolymarketEventQuery(slug_contains="bitcoin", limit=10))
        need(events, "tag search for 'bitcoin' returned nothing")
        return f"{len(events)} events matching 'bitcoin'"

    def pm_get() -> str:
        slug = need_from(state, "pm_slug", "list_events", "no slug from list_events")
        event = PolymarketProvider().get_event(slug)
        need(event is not None, "event lookup by slug returned None")
        return f"{event.slug[:40]} ({len(event.markets)} markets)"

    def pm_book() -> str:
        token = need_from(state, "pm_token", "list_events", "no token id from list_events")
        book = PolymarketProvider().get_order_book(token)
        need(book.bids or book.asks, "order book is empty on both sides")
        return f"bid={book.best_bid} ask={book.best_ask}"

    def pm_phrase() -> str:
        # Not a tag: only works through the full-text search fallback.
        events = PolymarketProvider().list_events(PolymarketEventQuery(slug_contains="fed-decision", limit=5))
        need(events, "phrase search for 'fed-decision' returned nothing")
        return f"{len(events)} events; top: {events[0].title[:40]!r}"

    def pm_search() -> str:
        events = PolymarketProvider().search_events("US recession", limit=5)
        need(events, "full-text search for 'US recession' returned nothing")
        market = events[0].primary_market()
        need(market is not None and market.outcomes, "search result carries no priced market")
        return f"{len(events)} events; {events[0].title[:34]!r} yes={market.yes_probability}"

    add("polymarket", "list_events", pm_list)
    add("polymarket", "list_events(slug_contains)", pm_tag)
    add("polymarket", "list_events(phrase)", pm_phrase)
    add("polymarket", "search_events", pm_search)
    add("polymarket", "get_event", pm_get)
    add("polymarket", "get_order_book", pm_book)

    # ── Kalshi ───────────────────────────────────────────────────
    def kalshi_list() -> str:
        markets = KalshiProvider().list_markets(KalshiMarketQuery(series_ticker="KXFED", limit=20))
        need(markets, "KXFED series returned no open markets")
        priced = [m for m in markets if m.yes_probability is not None]
        need(priced, "no market carries a yes price (quote fields missing)")
        for m in priced:
            need(0.0 <= m.yes_probability <= 1.0, f"yes_probability out of range: {m.yes_probability}")
        need(any(m.volume for m in markets), "every market reports zero/None volume")
        state["kalshi_ticker"] = max(markets, key=lambda m: m.volume or 0).ticker
        state["kalshi_event"] = markets[0].event_ticker
        top = priced[0]
        return f"{len(markets)} markets; {top.ticker} yes={top.yes_probability:.2f}"

    def kalshi_all() -> str:
        markets = KalshiProvider().list_all_markets(KalshiMarketQuery(series_ticker="KXFED"))
        need(markets, "KXFED series returned no open markets")
        need(len({m.ticker for m in markets}) == len(markets), "pagination returned a market twice")
        closes: dict[str, str] = {}
        for m in markets:
            if m.close_time:
                closes[m.event_ticker] = min(m.close_time, closes.get(m.event_ticker, m.close_time))
        need(closes, "no market carries a close_time (the nearest meeting cannot be found)")
        nearest = min(closes, key=lambda event: closes[event])
        priced = [m for m in markets if m.event_ticker == nearest and m.yes_probability is not None]
        need(priced, f"nearest event {nearest} has no priced strike")
        return (f"{len(markets)} markets in {len(closes)} events; nearest {nearest} "
                f"closes {closes[nearest][:10]}, {len(priced)} priced strikes")

    def kalshi_market() -> str:
        ticker = need_from(state, "kalshi_ticker", "list_markets", "no ticker from list_markets")
        market = KalshiProvider().get_market(ticker)
        need(market.yes_probability is not None, "market has no yes price")
        return f"{market.ticker} yes={market.yes_probability:.2f} vol={market.volume}"

    def kalshi_event() -> str:
        event_ticker = need_from(state, "kalshi_event", "list_markets", "no event ticker from list_markets")
        event = KalshiProvider().get_event(event_ticker)
        need(event.markets, "event has no markets")
        return f"{event.event_ticker}: {event.title[:36]!r} ({len(event.markets)} markets)"

    def kalshi_book() -> str:
        ticker = need_from(state, "kalshi_ticker", "list_markets", "no ticker from list_markets")
        book = KalshiProvider().get_order_book(ticker)
        need(book.yes_bids or book.no_bids, "order book is empty on both sides")
        for level in (*book.yes_bids, *book.no_bids):
            need(0.0 <= level.price <= 1.0, f"order level price out of range: {level.price}")
        return f"yes_bid={book.best_yes_bid} yes_ask={book.best_yes_ask}"

    def kalshi_series() -> str:
        series = KalshiProvider().list_series(KalshiSeriesQuery(category="Economics", title_contains="fed funds"))
        need(series, "no Economics series match 'fed funds'")
        need(any(item.ticker == "KXFED" for item in series), "KXFED missing from the series catalogue")
        return f"{len(series)} series; e.g. {series[0].ticker} ({series[0].title})"

    add("kalshi", "list_series", kalshi_series)
    add("kalshi", "list_markets", kalshi_list)
    add("kalshi", "list_all_markets", kalshi_all)
    add("kalshi", "get_market", kalshi_market)
    add("kalshi", "get_event", kalshi_event)
    add("kalshi", "get_order_book", kalshi_book)

    # ── CFTC COT ─────────────────────────────────────────────────
    def cftc_gold() -> CheckResult:
        reports = CftcCotProvider().list_reports(CftcCotQuery(commodity_name="GOLD", limit=4))
        need(reports, "no COT reports for GOLD")
        latest = reports[0]
        need(latest.open_interest > 0, "open interest is zero")
        need(latest.mm_long or latest.mm_short, "managed-money fields are empty")
        return Fresh(f"GOLD mm_net={latest.mm_net:+,} oi={latest.open_interest:,}", latest.report_date, 13)

    add("cftc", "list_reports", cftc_gold)

    # ── CME FedWatch ─────────────────────────────────────────────
    def cme() -> str:
        meetings = CMEFedWatchProvider().get_probabilities()
        need(meetings, "no meetings returned")
        return f"{len(meetings)} meetings; next {meetings[0].meeting_date}"

    add("cme_fedwatch", "get_probabilities", cme)

    # ── CoinGecko ────────────────────────────────────────────────
    def cg_prices() -> str:
        prices = CoinGeckoProvider().get_prices(CoinGeckoPriceQuery(coin_ids=("bitcoin", "ethereum")))
        need(len(prices) == 2, f"expected 2 coins, got {len(prices)}")
        need(prices[0].market_cap_usd, "market cap missing")
        return f"BTC {prices[0].price_usd:,.0f} USD ({prices[0].price_change_24h_pct})"

    def cg_global() -> str:
        g = CoinGeckoProvider().get_global()
        need(g.btc_dominance_pct > 0, "btc dominance missing")
        return f"cap {g.total_market_cap_usd / 1e12:.2f}T, BTC dom {g.btc_dominance_pct:.1f}%"

    def cg_markets() -> str:
        markets = CoinGeckoProvider().list_markets(CoinGeckoMarketQuery(per_page=5))
        need(markets, "no markets returned")
        return f"{len(markets)} coins; #1 {markets[0].name}"

    add("coingecko", "get_prices", cg_prices)
    add("coingecko", "get_global", cg_global)
    add("coingecko", "list_markets", cg_markets)

    # ── Deribit ──────────────────────────────────────────────────
    def deribit_futures() -> str:
        curve = DeribitProvider().get_futures_term_structure(DeribitFuturesCurveQuery(currency="BTC"))
        need(curve.points, "no futures points")
        perpetual = curve.perpetual()
        need(perpetual is not None and perpetual.mark_price, "perpetual mark price missing")
        dated = [p for p in curve.points if not p.is_perpetual]
        need(dated, "no dated futures")
        need(any(p.annualized_basis_vs_perpetual is not None for p in dated), "no basis computed")
        far = dated[-1]
        return f"{len(curve.points)} points; perp={perpetual.mark_price:,.0f}; {far.expiration_label} basis={far.annualized_basis_vs_perpetual:+.2%}"

    def deribit_options() -> str:
        chain = DeribitProvider().get_option_chain(DeribitOptionChainQuery(currency="BTC"))
        need(chain is not None and chain.strikes, "option chain has no strikes")
        atm = chain.atm_strike()
        need(atm is not None, "cannot locate ATM strike (underlying price missing)")
        iv = next((q.mark_iv for q in (atm.call, atm.put) if q is not None and q.mark_iv is not None), None)
        need(iv is not None, "ATM mark IV missing")
        return f"{chain.expiration_label}: {len(chain.strikes)} strikes, ATM {atm.strike:,.0f} IV {iv:.1f}%"

    def deribit_book() -> str:
        book = DeribitProvider().get_order_book("BTC-PERPETUAL", depth=5)
        need(book.bids and book.asks, "order book empty")
        return f"bid={book.best_bid} ask={book.best_ask}"

    add("deribit", "get_futures_term_structure", deribit_futures)
    add("deribit", "get_option_chain", deribit_options)
    add("deribit", "get_order_book", deribit_book)

    # ── Eastmoney / Tencent (China A-share) ──────────────────────
    em = EastmoneyProvider()

    def em_quote() -> str:
        quote = em.get_quote(EastmoneyQuoteQuery(symbol="600519"))
        need(quote.last is not None and quote.name, "quote is hollow")
        return f"{quote.name} last={quote.last} ({quote.change_pct}%) PE={quote.pe_ttm}"

    def em_history() -> CheckResult:
        kline = em.get_history(EastmoneyKlineQuery(symbol="600519", limit=30))
        need(len(kline.bars) >= 20, f"expected ~30 bars, got {len(kline.bars)}")
        need(kline.bars[-1].close is not None, "latest close missing")
        return Fresh(f"{len(kline.bars)} bars, close={kline.bars[-1].close}", kline.bars[-1].date, 10)

    def em_flow() -> CheckResult:
        flow = em.get_fund_flow(EastmoneyFundFlowQuery(symbol="600519", limit=5))
        need(flow.days, "no fund-flow days")
        need(flow.days[-1].main_net is not None, "main_net missing")
        return Fresh(f"{len(flow.days)} days; main_net={flow.days[-1].main_net:,.0f}", flow.days[-1].date, 10)

    def em_sectors() -> str:
        sectors = em.list_sector_fund_flow(EastmoneySectorFlowQuery(limit=5))
        need(sectors, "no sectors returned")
        need(sectors[0].main_net_cny is not None, "sector net inflow missing")
        return f"{len(sectors)} sectors; top {sectors[0].name}"

    add("eastmoney", "get_quote", em_quote)
    add("eastmoney", "get_history", em_history)
    add("eastmoney", "get_fund_flow", em_flow)
    add("eastmoney", "list_sector_fund_flow", em_sectors)

    # ── SEC EDGAR ────────────────────────────────────────────────
    edgar = EdgarProvider()

    def edgar_insider() -> str:
        summary = edgar.get_insider_transactions(EdgarInsiderQuery(ticker="NVDA", limit=5))
        need(summary.recent_form4s, "no Form 4 filings for NVDA")
        return f"{summary.company_name}: {summary.total_form4_count} Form 4s, latest {summary.recent_form4s[0].filing_date}"

    def edgar_search() -> str:
        hits = edgar.search_filings(EdgarSearchQuery(query="artificial intelligence", forms="10-K", limit=5))
        need(hits, "full-text search returned nothing")
        need(hits[0].form_type and hits[0].file_date, "search hit is missing form type / date")
        need(hits[0].entity_name, "search hit is missing the entity name")
        return f"{len(hits)} hits; {hits[0].entity_name[:30]!r} {hits[0].form_type} {hits[0].file_date}"

    add("edgar", "get_insider_transactions", edgar_insider)
    add("edgar", "search_filings", edgar_search)

    # ── CNN Fear & Greed ─────────────────────────────────────────
    def fear_greed() -> CheckResult:
        snap = FearGreedProvider().get_index()
        need(0 <= snap.score <= 100, f"score out of range: {snap.score}")
        return Fresh(f"{snap.score:.1f} ({snap.rating}); 1w ago {snap.one_week_ago}", snap.timestamp, 4)

    add("fear_greed", "get_index", fear_greed)

    # ── Yahoo price history (needs yfinance) ─────────────────────
    def yahoo_prices() -> CheckResult:
        history = YahooPriceProvider().get_history(PriceHistoryQuery(symbol="GC=F", limit=30))
        need(len(history.bars) >= 20, f"expected ~30 bars, got {len(history.bars)}")
        return Fresh(f"GC=F {len(history.bars)} bars, close={history.latest.close:.1f}", history.latest.date, 5)

    def yahoo_weekly() -> str:
        history = YahooPriceProvider().get_history(PriceHistoryQuery(symbol="SPY", interval="w", limit=12))
        need(len(history.bars) >= 10, f"expected ~12 weekly bars, got {len(history.bars)}")
        return f"SPY {len(history.bars)} weekly bars to {history.latest.date}"

    def stooq_prices() -> str:
        history = StooqProvider().get_history(PriceHistoryQuery(symbol="xauusd", limit=10))
        need(history.bars, "no bars")
        return f"xauusd→{history.symbol} {len(history.bars)} bars, close={history.latest.close:.1f}"

    add("yahoo", "get_history(daily)", yahoo_prices)
    add("yahoo", "get_history(weekly)", yahoo_weekly)
    add("stooq", "get_history (compat shim)", stooq_prices)

    # ── yfinance options ─────────────────────────────────────────
    def yf_expirations() -> str:
        exp = YFinanceProvider().get_expirations("SPY")
        need(exp.expirations, "no expirations")
        state["yf_expiry"] = exp.expirations[min(2, len(exp.expirations) - 1)]
        return f"{len(exp.expirations)} expirations; using {state['yf_expiry']}"

    def yf_chain() -> str:
        expiry = need_from(state, "yf_expiry", "get_expirations", "no expiration from get_expirations")
        chain = YFinanceProvider().get_chain(OptionsChainQuery(ticker="SPY", expiration=expiry))
        need(chain.calls and chain.puts, "chain has no contracts")
        need(chain.underlying_price, "underlying price missing")
        # An unquoted chain (before the US open) is a healthy source with
        # nothing to price yet: still a pass, and the detail says so.
        atm = f"ATM IV {chain.atm_iv:.1%}" if chain.atm_iv is not None else (
            f"ATM IV n/a: {chain.quote_warning or 'no ATM implied volatility'}"
        )
        return f"SPY {chain.expiration}: {len(chain.calls)}C/{len(chain.puts)}P, {atm}"

    add("yfinance", "get_expirations", yf_expirations)
    add("yfinance", "get_chain", yf_chain)

    # ── US Treasury ──────────────────────────────────────────────
    def tsy_nominal() -> CheckResult:
        curve = USTreasuryProvider().latest_yield_curve()
        need(curve is not None, "no curve rows for the current year")
        need(curve.yield_for("10Y") is not None and curve.yield_for("2Y") is not None, "10Y/2Y missing")
        return Fresh(f"10Y={curve.yield_for('10Y')} 2Y={curve.yield_for('2Y')}", str(curve.date), 6)

    def tsy_real() -> CheckResult:
        curve = USTreasuryProvider().latest_yield_curve(YieldCurveQuery(curve_kind="real"))
        need(curve is not None and curve.points, "no real-yield rows")
        return Fresh(f"10Y real={curve.yield_for('10Y')}", str(curve.date), 6)

    def tsy_fx() -> str:
        rows = USTreasuryProvider().list_exchange_rates(ExchangeRateQuery(countries=("Japan",), limit=3))
        need(rows and rows[0].exchange_rate, "no exchange rates")
        return f"{rows[0].country_currency_desc} {rows[0].exchange_rate} @ {rows[0].record_date}"

    add("treasury", "latest_yield_curve(nominal)", tsy_nominal)
    add("treasury", "latest_yield_curve(real)", tsy_real)
    add("treasury", "list_exchange_rates", tsy_fx)

    # ── World Bank ───────────────────────────────────────────────
    def worldbank() -> str:
        result = WorldBankProvider().get_indicator(
            WorldBankQuery(indicator="NY.GDP.MKTP.KD.ZG", countries=("US", "CN"))
        )
        valued = [p for p in result.points if p.value is not None]
        need(valued, "no non-null data points")
        newest = max(valued, key=lambda p: p.date)
        return f"{len(result.points)} points; newest {newest.country_code} {newest.date}={newest.value:.2f}"

    add("worldbank", "get_indicator", worldbank)

    # ── BIS ──────────────────────────────────────────────────────
    def bis_rates() -> str:
        rates = BisProvider().get_policy_rates(BisRateQuery(countries=("US", "CN"), start_year=2024))
        need(rates, "no policy rates")
        need({r.country for r in rates} == {"US", "CN"}, "expected both US and CN series")
        last = [r for r in rates if r.country == "US"][-1]
        return f"{len(rates)} obs; US {last.period}={last.rate}"

    def bis_gap() -> str:
        gaps = BisProvider().get_credit_to_gdp(BisCreditGapQuery(countries=("US",), start_year=2022))
        need(gaps, "no credit-gap observations")
        need(abs(gaps[-1].gap_pct) < 60, f"value looks like a ratio, not a gap: {gaps[-1].gap_pct}")
        return f"{len(gaps)} obs; US {gaps[-1].period} gap={gaps[-1].gap_pct}"

    add("bis", "get_policy_rates", bis_rates)
    add("bis", "get_credit_to_gdp", bis_gap)

    # ── Web search / fetch ───────────────────────────────────────
    def web_search() -> str:
        result = WebSearchProvider().search("VIX index current level")
        need(result.snippets, "search returned no snippets")
        need(result.snippets[0].url.startswith("http"), f"result URL is not absolute: {result.snippets[0].url[:60]}")
        return f"{len(result.snippets)} snippets; {result.snippets[0].url[:50]}"

    def web_fetch() -> str:
        page = WebSearchProvider().fetch_page("https://example.com/")
        need("Example Domain" in page.text or "Example Domain" in page.title, "unexpected page body")
        return f"title={page.title!r}, {len(page.text)} chars"

    add("web", "search", web_search)
    add("web", "fetch_page", web_fetch)

    # ══ v1.2 signal sources ═══════════════════════════════════════

    # ── Polymarket / Kalshi probability history ──────────────────
    def pm_history() -> CheckResult:
        events = PolymarketProvider().search_events("US recession", limit=5)
        market = next((e.primary_market() for e in events if e.primary_market() is not None), None)
        need(market is not None, "no market to take a token id from")
        token = market.token_id_for("Yes")
        need(token, "market has no Yes token id")
        history = PolymarketProvider().get_price_history(token)
        need(len(history.points) >= 5, f"only {len(history.points)} history points")
        need(all(0.0 <= point.price <= 1.0 for point in history.points), "price outside 0-1")
        return Fresh(
            f"{len(history.points)} points; p={history.latest_probability:.3f} 7d={history.delta_7d} 30d={history.delta_30d}",
            history.latest_date,
            3,
        )

    def kalshi_candles() -> CheckResult:
        ticker = need_from(state, "kalshi_ticker", "list_markets", "no ticker from list_markets")
        history = KalshiProvider().get_candlesticks(ticker)
        need(history.candles, "no candlesticks returned")
        need(history.latest_probability is not None, "no candle carries a probability")
        need(0.0 <= history.latest_probability <= 1.0, "probability outside 0-1")
        return Fresh(
            f"{history.ticker}: {len(history.candles)} candles; p={history.latest_probability:.2f} 7d={history.delta_7d}",
            history.latest_date,
            4,
        )

    add("polymarket", "get_price_history", pm_history)
    add("kalshi", "get_candlesticks", kalshi_candles)

    # ── FRED (keyless CSV) ───────────────────────────────────────
    fred = FredProvider()

    def fred_check(series_id: str) -> Callable[[], CheckResult]:
        def run() -> CheckResult:
            series = fred.get_series(series_id)
            need(len(series.observations) >= 3, f"only {len(series.observations)} observations")
            need(abs(series.latest_value) < 1e9, f"implausible value {series.latest_value}")
            return Fresh(
                f"{series.latest_value:g} {series.unit}; 7d={series.delta_7d} 30d={series.delta_30d} 90d={series.delta_90d}",
                series.latest_date,
                series.max_age_days,
            )

        return run

    for series_id in FRED_SERIES:
        add("fred", f"get_series({series_id})", fred_check(series_id))

    # ── CFTC Traders in Financial Futures ────────────────────────
    cftc = CftcCotProvider()

    def tff_check(market: str) -> Callable[[], CheckResult]:
        def run() -> CheckResult:
            positioning = cftc.get_financial_positioning(market, weeks=4)
            latest = positioning.latest
            need(latest.open_interest > 0, "open interest is zero")
            need(latest.asset_mgr_long or latest.asset_mgr_short, "asset manager fields are empty")
            need(latest.lev_money_long or latest.lev_money_short, "leveraged funds fields are empty")
            return Fresh(
                f"{positioning.contract_name}: AM net {positioning.asset_mgr_net:+,} "
                f"LF net {positioning.lev_money_net:+,} (1w {positioning.lev_money_net_change()})",
                positioning.report_date,
                13,
            )

        return run

    for market in TFF_MARKETS:
        add("cftc", f"get_financial_positioning({market})", tff_check(market))

    # ── CBOE ─────────────────────────────────────────────────────
    cboe = CboeProvider(allow_yahoo_fallback=False)

    def cboe_index(symbol: str) -> Callable[[], CheckResult]:
        def run() -> CheckResult:
            history = cboe.get_index_history(symbol)
            need(len(history.observations) > 200, f"only {len(history.observations)} rows")
            need(0 < history.latest_value < 1000, f"implausible level {history.latest_value}")
            return Fresh(f"{symbol} {history.latest_value:.2f}; 7d={history.delta_7d} 30d={history.delta_30d}",
                         history.latest_date, 5)

        return run

    def cboe_term() -> CheckResult:
        term = cboe.get_vix_term_structure()
        need(0.3 < term.ratio < 3, f"implausible VIX/VIX3M ratio {term.ratio}")
        return Fresh(f"VIX {term.vix:.2f} / VIX3M {term.vix3m:.2f} = {term.ratio:.3f} ({term.state})", term.as_of, 5)

    def cboe_fallback() -> CheckResult:
        history = CboeProvider(http_client=_AlwaysForbidden(), fallback_client=cboe.fallback_client).get_index_history("VIX3M")
        need(history.source == "yahoo", f"expected the Yahoo fallback, got {history.source}")
        return Fresh(f"^VIX3M via Yahoo {history.latest_value:.2f} ({len(history.observations)} rows)", history.latest_date, 5)

    def cboe_put_call() -> CheckResult:
        ratios = cboe.get_put_call_ratios()
        need(ratios.equity is not None and ratios.total is not None, "equity/total ratio missing")
        need(0.1 < ratios.equity < 5, f"implausible equity put/call {ratios.equity}")
        return Fresh(f"equity {ratios.equity:.2f} total {ratios.total:.2f} index {ratios.index}", ratios.date, 5)

    def cboe_vx() -> CheckResult:
        curve = cboe.get_vx_futures()
        need(curve.m1 is not None and curve.m2 is not None, "fewer than two monthly contracts")
        return Fresh(
            f"M1 {curve.m1.symbol} {curve.m1.settle:.2f} / M2 {curve.m2.symbol} {curve.m2.settle:.2f} "
            f"= {curve.contango_pct:+.2f}% ({curve.state}); {len(curve.contracts)} months",
            curve.date,
            5,
        )

    for symbol in ("VIX", "VIX3M", "SKEW", "VVIX"):
        add("cboe", f"get_index_history({symbol})", cboe_index(symbol))
    add("cboe", "get_vix_term_structure", cboe_term)
    add("cboe", "yahoo fallback (^VIX3M)", cboe_fallback)
    add("cboe", "get_put_call_ratios", cboe_put_call)
    add("cboe", "get_vx_futures", cboe_vx)

    # ── NY Fed ───────────────────────────────────────────────────
    nyfed = NyFedProvider()

    def nyfed_rates() -> CheckResult:
        rates = nyfed.get_reference_rates()
        need("SOFR" in rates and "EFFR" in rates, f"missing SOFR/EFFR, got {sorted(rates)}")
        sofr, effr = rates["SOFR"], rates["EFFR"]
        need(sofr.percentile_99 is not None and sofr.volume_usd_bn, "SOFR percentiles / volume missing")
        return Fresh(
            f"EFFR {effr.rate} (target {effr.target_from}-{effr.target_to}); SOFR {sofr.rate} "
            f"p1/p99 {sofr.percentile_1}/{sofr.percentile_99} vol ${sofr.volume_usd_bn:,.0f}B",
            sofr.date,
            5,
        )

    def nyfed_rrp() -> CheckResult:
        usage = nyfed.get_reverse_repo()
        need(len(usage.daily_totals) >= 10, f"only {len(usage.daily_totals)} days")
        return Fresh(f"ON RRP ${usage.latest_usd / 1e9:.3f}B; 7d={usage.delta_7d} 30d={usage.delta_30d} rate {usage.latest_rate}",
                     usage.latest_date, 5)

    def nyfed_srf() -> CheckResult:
        usage = nyfed.get_standing_repo()
        need(len(usage.daily_totals) >= 10, f"only {len(usage.daily_totals)} days")
        return Fresh(f"SRF ${usage.latest_usd / 1e9:.3f}B; 45d peak ${usage.peak_usd / 1e9:.1f}B", usage.latest_date, 5)

    def nyfed_history() -> CheckResult:
        rows = nyfed.get_rate_history("SOFR")
        need(len(rows) >= 15, f"only {len(rows)} SOFR prints")
        return Fresh(f"{len(rows)} SOFR prints {rows[0].date}..{rows[-1].date}", rows[-1].date, 5)

    add("nyfed", "get_reference_rates", nyfed_rates)
    add("nyfed", "get_rate_history(SOFR)", nyfed_history)
    add("nyfed", "get_reverse_repo", nyfed_rrp)
    add("nyfed", "get_standing_repo", nyfed_srf)

    # ── Treasury cash & auctions ─────────────────────────────────
    fiscal = FiscalDataProvider()

    def fiscal_tga() -> CheckResult:
        tga = fiscal.get_tga_balance()
        need(1e10 < tga.balance_usd < 5e12, f"implausible TGA balance {tga.balance_usd}")
        need(tga.delta_7d is not None, "weekly change could not be computed")
        return Fresh(f"TGA ${tga.balance_usd / 1e9:.1f}B; 7d {tga.delta_7d / 1e9:+.1f}B 30d {tga.delta_30d}", tga.as_of, 6)

    def fiscal_auction(term: str) -> Callable[[], CheckResult]:
        def run() -> CheckResult:
            demand = fiscal.get_auction_demand(term)
            latest = demand.latest
            need(latest.bid_to_cover and 1.0 < latest.bid_to_cover < 6.0, f"implausible bid-to-cover {latest.bid_to_cover}")
            need(latest.high_yield is not None, "high yield missing")
            return Fresh(
                f"{latest.term}: yield {latest.high_yield:.3f}% btc {latest.bid_to_cover:.2f} "
                f"(prev {demand.bid_to_cover_change}) indirect {latest.indirect_share}",
                latest.auction_date,
                50,
            )

        return run

    add("fiscal_data", "get_tga_balance", fiscal_tga)
    for term in ("2Y", "10Y", "30Y"):
        add("fiscal_data", f"get_auction_demand({term})", fiscal_auction(term))

    # ── Hyperliquid ──────────────────────────────────────────────
    hyperliquid = HyperliquidProvider()
    today_iso = datetime.now(timezone.utc).date().isoformat()

    def hl_fundings() -> str:
        fundings = hyperliquid.get_predicted_fundings(("BTC", "ETH", "SOL"))
        need(len(fundings) == 3, f"expected 3 coins, got {len(fundings)}")
        btc = fundings[0]
        venues = {venue.venue for venue in btc.venues}
        need({"Binance", "Bybit", "Hyperliquid"} <= venues, f"expected 3 venues for BTC, got {sorted(venues)}")
        return "BTC " + ", ".join(f"{v.venue} {v.annualized_pct:+.1f}%" for v in btc.venues)

    def hl_crypto() -> str:
        asset = hyperliquid.get_asset("BTC")
        need(asset.mark_price and asset.open_interest, "BTC mark price / open interest missing")
        return f"BTC mark {asset.mark_price:,.0f} OI ${asset.open_interest_usd / 1e9:.2f}B funding {asset.funding_annualized_pct:+.1f}%"

    def hl_stocks() -> str:
        assets = hyperliquid.get_assets(("NVDA", "TSLA", "GOLD"))
        need(len(assets) == 3, f"expected NVDA/TSLA/GOLD, got {[a.name for a in assets]}")
        need(all(asset.mark_price for asset in assets), "a stock perp has no mark price")
        return "; ".join(f"{asset.symbol} {asset.mark_price:,.2f}" for asset in assets)

    add("hyperliquid", "get_predicted_fundings", hl_fundings)
    add("hyperliquid", "get_asset(BTC)", hl_crypto)
    add("hyperliquid", "get_assets(stock perps)", hl_stocks)

    # ── DefiLlama ────────────────────────────────────────────────
    llama = DefiLlamaProvider()

    def llama_stables() -> CheckResult:
        supply = llama.get_stablecoin_supply()
        need(supply.total_usd > 5e10, f"implausible stablecoin supply {supply.total_usd}")
        need(supply.delta_7d is not None and supply.delta_30d is not None, "7d/30d flows missing")
        need(supply.asset("USDT") is not None, "USDT missing from the breakdown")
        return Fresh(f"${supply.total_usd / 1e9:.1f}B; 7d {supply.delta_7d / 1e9:+.2f}B 30d {supply.delta_30d / 1e9:+.2f}B",
                     supply.as_of, 3)

    def llama_tvl() -> CheckResult:
        tvl = llama.get_chain_tvl()
        need(tvl.tvl_usd > 1e9, f"implausible TVL {tvl.tvl_usd}")
        return Fresh(f"TVL ${tvl.tvl_usd / 1e9:.1f}B; 7d {tvl.pct_7d:+.1f}% 30d {tvl.pct_30d:+.1f}%", tvl.as_of, 3)

    def llama_chains() -> str:
        chains = llama.list_chains(limit=5)
        need(chains and chains[0].tvl_usd > 0, "no chain rows")
        return ", ".join(f"{row.name} ${row.tvl_usd / 1e9:.1f}B" for row in chains[:3])

    add("defillama", "get_stablecoin_supply", llama_stables)
    add("defillama", "get_chain_tvl", llama_tvl)
    add("defillama", "list_chains", llama_chains)

    # ── GPU spot ─────────────────────────────────────────────────
    gpu = GpuSpotProvider()

    def gpu_vast() -> CheckResult:
        quote = gpu.get_vast_quote("H100")
        need(quote.median and 0.2 < quote.median < 50, f"implausible H100 median {quote.median}")
        need(quote.p25 is not None and quote.p75 is not None, "p25/p75 missing")
        return Fresh(f"H100 median ${quote.median:.2f} (p25 {quote.p25:.2f} / p75 {quote.p75:.2f}) n={quote.n}", quote.as_of, 1)

    def gpu_akash() -> CheckResult:
        quote = gpu.get_akash_quote("H100")
        need(quote.median and 0.2 < quote.median < 50, f"implausible H100 median {quote.median}")
        return Fresh(f"H100 median ${quote.median:.2f} n={quote.n} GPUs ({quote.n_available} free)", quote.as_of, 1)

    def gpu_all() -> CheckResult:
        prices = gpu.get_spot_prices()
        need(len(prices.quotes) >= 4, f"only {len(prices.quotes)} quotes; errors {prices.errors}")
        return Fresh("; ".join(f"{q.model}@{q.venue} ${q.median:.2f} n={q.n}" for q in prices.quotes), prices.as_of, 1)

    add("gpu_spot", "get_vast_quote(H100)", gpu_vast)
    add("gpu_spot", "get_akash_quote(H100)", gpu_akash)
    add("gpu_spot", "get_spot_prices", gpu_all)

    # ── China macro ──────────────────────────────────────────────
    china = ChinaMacroProvider()

    def china_bonds() -> CheckResult:
        bonds = china.get_bond_yields()
        need(0 < bonds.yield_10y < 10, f"implausible 10Y yield {bonds.yield_10y}")
        return Fresh(f"CGB 10Y {bonds.yield_10y:.4f}% 1Y {bonds.yield_1y}; 7d={bonds.delta_7d} 30d={bonds.delta_30d}", bonds.as_of, 10)

    def china_fixing() -> CheckResult:
        fixing = china.get_cny_fixing()
        need(4 < fixing.usd_cny < 10, f"implausible fixing {fixing.usd_cny}")
        return Fresh(f"USD/CNY fixing {fixing.usd_cny:.4f}; 7d={fixing.delta_7d} 30d={fixing.delta_30d}", fixing.as_of, 10)

    def china_cnh() -> CheckResult:
        spread = china.get_cnh_spread()
        need(abs(spread.spread) < 0.5, f"implausible CNH-CNY spread {spread.spread}")
        return Fresh(f"CNH {spread.usd_cnh:.4f} CNY {spread.usd_cny:.4f} spread {spread.spread_pips:+.0f} pips", spread.as_of, 4)

    def china_futures() -> CheckResult:
        quotes = china.get_futures(("I0", "RB0"))
        need(len(quotes) == 2, f"expected iron ore + rebar, got {[q.code for q in quotes]}")
        return Fresh("; ".join(f"{q.name} {q.last:g} ({q.change_pct:+.2f}%)" for q in quotes), quotes[0].date, 10)

    def china_margin() -> CheckResult:
        margin = china.get_margin_balance()
        need(margin.balance_cny > 1e11, f"implausible margin balance {margin.balance_cny}")
        return Fresh(f"financing balance {margin.balance_cny / 1e12:.3f}T CNY; 7d={margin.delta_7d} 30d={margin.delta_30d}", margin.as_of, 10)

    def china_connect() -> str:
        flow = china.get_stock_connect()
        return f"northbound {flow.northbound_net_cny} (None = undisclosed) southbound {flow.southbound_net_cny}"

    add("china_macro", "get_bond_yields", china_bonds)
    add("china_macro", "get_cny_fixing", china_fixing)
    add("china_macro", "get_cnh_spread", china_cnh)
    add("china_macro", "get_futures", china_futures)
    add("china_macro", "get_margin_balance", china_margin)
    add("china_macro", "get_stock_connect", china_connect)

    # ── FINRA short volume ───────────────────────────────────────
    finra = FinraProvider()

    def finra_short() -> CheckResult:
        rows = finra.get_many(("NVDA", "AAPL", "TSLA", "SPY"))
        need(len(rows) == 4, f"expected 4 tickers, got {sorted(rows)}")
        for row in rows.values():
            need(row.short_ratio is not None and 0 < row.short_ratio < 1, f"{row.symbol} ratio out of range")
        return Fresh("; ".join(f"{row.symbol} {row.short_ratio_pct:.1f}%" for row in rows.values()), rows["NVDA"].date, 5)

    add("finra", "get_many", finra_short)

    # ── SEC EDGAR Form 4 XML ─────────────────────────────────────
    def edgar_form4() -> CheckResult:
        summary = edgar.get_form4_trades("NVDA", limit=6)
        need(summary.filings_parsed > 0, "no Form 4 document could be parsed")
        need(summary.trades, "parsed Form 4s carry no transactions")
        return Fresh(
            f"{summary.filings_parsed} filings, {len(summary.trades)} lines; buys ${summary.total_buy_usd:,.0f} "
            f"sales ${summary.total_sell_usd:,.0f}",
            summary.latest_filing_date,
            90,
        )

    add("edgar", "get_form4_trades", edgar_form4)

    # ── Fed funds futures ────────────────────────────────────────
    def fed_path() -> CheckResult:
        path = FedFundsFuturesProvider().get_fed_rate_path()
        need(len(path.points) >= 6, f"only {len(path.points)} contracts priced (skipped {path.skipped_symbols})")
        need(all(0 <= point.implied_rate < 20 for point in path.points), "implied rate out of range")
        terminal = path.terminal
        return Fresh(
            f"{len(path.points)} contracts {path.points[0].month}..{terminal.month}; "
            f"front {path.points[0].implied_rate:.3f}% → {terminal.implied_rate:.3f}% ({path.total_change_bp:+.0f}bp)",
            path.as_of,
            4,
        )

    add("fed_funds", "get_fed_rate_path", fed_path)

    # ══ v2.0 real-world price sources ═════════════════════════════

    # ── OpenRouter token prices ──────────────────────────────────
    def openrouter_prices() -> CheckResult:
        prices = OpenRouterProvider().get_token_prices()
        need(len(prices.families) >= 5, f"only {len(prices.families)} labs priced: {prices.families}")
        median = prices.median_blended
        need(median is not None and 0.001 < median < 500, f"implausible median blended price {median}")
        cheapest = prices.cheapest
        return Fresh(
            f"median blended ${median:.2f}/1M tok (in ${prices.median_input:.2f} / out ${prices.median_output:.2f}); "
            f"floor ${cheapest.blended_usd_per_mtok:.3f} {cheapest.model_id}; "
            f"n={len(prices.models)} from {len(prices.families)} labs",
            prices.as_of,
            1,
        )

    add("openrouter", "get_token_prices", openrouter_prices)

    # ── Multi-cloud GPU prices ───────────────────────────────────
    gpu_cloud = GpuCloudProvider()

    def gpu_cloud_index() -> str:
        rows = gpu_cloud.list_gpus()
        need(len(rows) >= 20, f"only {len(rows)} GPU models in the index")
        h100 = next((row for row in rows if row.gpu_id == "h100-sxm-80gb"), None)
        need(h100 is not None and h100.cheapest, "H100 SXM is missing from the index")
        return f"{len(rows)} GPU models; H100 SXM from ${h100.cheapest:.2f} ({h100.providers_in_stock} clouds in stock)"

    def gpu_cloud_quotes() -> CheckResult:
        prices = gpu_cloud.get_quotes()
        need(len(prices.quotes) >= 2, f"only {len(prices.quotes)} quotes; errors {prices.errors}")
        for quote in prices.quotes:
            need(quote.median and 0.2 < quote.median < 100, f"implausible {quote.model} median {quote.median}")
            need(quote.low is not None and quote.low <= quote.median, f"{quote.model} min above median")
        return Fresh(
            "; ".join(f"{q.model} median ${q.median:.2f} min ${q.low:.2f} n={q.n}/{q.providers} clouds" for q in prices.quotes),
            prices.as_of,
            2,
        )

    add("gpu_cloud", "list_gpus", gpu_cloud_index)
    add("gpu_cloud", "get_quotes", gpu_cloud_quotes)

    # ── Perp open interest across venues ─────────────────────────
    crypto_oi = CryptoOiProvider()

    def crypto_venue(venue: str) -> Callable[[], str]:
        def run() -> str:
            row = crypto_oi.get_venue(venue, "BTC")
            need(row.open_interest > 0 and row.open_interest_usd > 1e7, f"implausible open interest {row.open_interest_usd}")
            funding = row.funding_annualized_pct
            return (f"BTC OI {row.open_interest:,.0f} BTC = ${row.open_interest_usd / 1e9:.2f}B; "
                    f"funding {'n/a' if funding is None else f'{funding:+.1f}% ann.'}")

        return run

    def crypto_oi_all() -> CheckResult:
        aggregates = crypto_oi.get_many(("BTC", "ETH", "SOL"))
        need(len(aggregates) == 3, f"expected BTC/ETH/SOL, got {sorted(aggregates)}")
        btc = aggregates["BTC"]
        need(btc.total_open_interest_usd > 1e8, f"implausible BTC open interest {btc.total_open_interest_usd}")
        need(btc.weighted_funding_annualized_pct is not None, "no venue reported funding")
        return Fresh(
            "; ".join(f"{coin} ${a.total_open_interest_usd / 1e9:.2f}B {a.weighted_funding_annualized_pct:+.1f}%"
                      for coin, a in aggregates.items()) + f" | {btc.coverage_note}",
            btc.as_of,
            1,
        )

    # Named per venue: each is its own host, so one that never answers must
    # not stop the next from being probed.
    for venue in CRYPTO_OI_VENUES:
        add("crypto_oi", f"{venue.lower()}.get_venue(BTC)", crypto_venue(venue))
    add("crypto_oi", "get_many", crypto_oi_all)

    # ── DeFi lending rates ───────────────────────────────────────
    def defi_rates() -> CheckResult:
        rates = DefiYieldsProvider().get_stablecoin_lending_rates()
        need(len(rates.pools) >= 3, f"only {len(rates.pools)} of 4 markets found: {[p.label for p in rates.pools]}")
        weighted = rates.weighted_apy
        need(weighted is not None and 0 <= weighted < 60, f"implausible weighted APY {weighted}")
        return Fresh(
            f"weighted {weighted:.2f}% (7d {_signed(rates.weighted_change_7d)}pp); "
            + ", ".join(f"{pool.label} {pool.apy_base:.2f}%" for pool in rates.pools),
            rates.as_of,
            1,
        )

    add("defi_yields", "get_stablecoin_lending_rates", defi_rates)

    # ── Bitcoin mining ───────────────────────────────────────────
    btc_mining = BtcMiningProvider()

    def mining_hashrate() -> CheckResult:
        hashrate = btc_mining.get_hashrate()
        need(len(hashrate.daily) >= 40, f"only {len(hashrate.daily)} daily points")
        need(50 < hashrate.latest_ehs < 100_000, f"implausible hashrate {hashrate.latest_ehs} EH/s")
        need(hashrate.delta_7d is not None and hashrate.delta_30d is not None, "7d/30d changes missing")
        return Fresh(f"{hashrate.latest_ehs:,.0f} EH/s (7d avg); 7d {hashrate.pct_7d:+.1f}% 30d {hashrate.pct_30d:+.1f}%",
                     hashrate.as_of, 3)

    def mining_difficulty() -> CheckResult:
        adjustment = btc_mining.get_difficulty_adjustment()
        need(abs(adjustment.change_pct) < 60, f"implausible adjustment {adjustment.change_pct}")
        need(adjustment.remaining_blocks is not None, "remaining blocks missing")
        return Fresh(f"next {adjustment.change_pct:+.2f}% in {adjustment.remaining_blocks} blocks "
                     f"(~{adjustment.estimated_retarget_date}); previous {_signed(adjustment.previous_change_pct)}%",
                     adjustment.as_of, 1)

    def mining_fees() -> CheckResult:
        fees = btc_mining.get_fees()
        need(0 < fees.fastest < 100_000, f"implausible fee {fees.fastest}")
        return Fresh(f"fastest {fees.fastest:g} sat/vB; 1h {fees.hour} economy {fees.economy}", fees.as_of, 1)

    add("btc_mining", "get_hashrate", mining_hashrate)
    add("btc_mining", "get_difficulty_adjustment", mining_difficulty)
    add("btc_mining", "get_fees", mining_fees)

    # ── Shanghai gold ────────────────────────────────────────────
    sge_gold = SgeGoldProvider()

    def sge_quote() -> CheckResult:
        quote = sge_gold.get_quote()
        need(100 < quote.last < 10_000, f"implausible Au99.99 price {quote.last} CNY/g")
        return Fresh(f"Au99.99 {quote.last:.2f} CNY/g ({quote.change_pct}%); last trade {quote.traded_at}", quote.as_of, 8)

    def sge_premium() -> CheckResult:
        premium = sge_gold.get_premium()
        need(abs(premium.premium_pct) < 15, f"implausible premium {premium.premium_pct}%")
        matched = "matched" if premium.is_time_matched else "NOT time-matched"
        return Fresh(
            f"premium {premium.premium_usd:+.2f} USD/oz ({premium.premium_pct:+.3f}%); SGE ${premium.sge_usd_per_oz:,.2f} "
            f"vs GC=F ${premium.comex_usd_per_oz:,.2f} at {premium.usd_cny:.4f}; legs {premium.leg_gap_seconds / 60:.0f} min apart ({matched})",
            premium.as_of,
            8,
        )

    add("sge_gold", "get_quote", sge_quote)
    add("sge_gold", "get_premium", sge_premium)

    # ── China main-contract futures ──────────────────────────────
    def china_main_contracts() -> CheckResult:
        board = ChinaFuturesProvider().get_quotes(tuple(CHINA_MAIN_CONTRACTS))
        # Before the day session opens the products with no night session are
        # blank; the ones with a night session must still be there.
        need(len(board.quotes) >= 3, f"only {len(board.quotes)} of {len(CHINA_MAIN_CONTRACTS)} contracts quoted; errors {board.errors}")
        dropped = f"; dropped {sorted(board.errors)}" if board.errors else ""
        return Fresh(
            "; ".join(f"{q.code} {q.last:g} ({q.change_pct:+.2f}%)" for q in board.quotes if q.change_pct is not None) + dropped,
            max(q.as_of for q in board.quotes),
            10,
        )

    add("china_futures", "get_quotes", china_main_contracts)

    # ── Real-asset proxies ───────────────────────────────────────
    real_assets = RealAssetsProvider()

    def real_asset_check(symbol: str) -> Callable[[], CheckResult]:
        def run() -> CheckResult:
            series = real_assets.get_series(symbol)
            need(len(series.observations) >= 30, f"only {len(series.observations)} daily closes")
            need(series.latest_value > 0, f"implausible value {series.latest_value}")
            return Fresh(f"{series.latest_value:g} {series.unit}; 7d {_signed(series.delta_7d)} 30d {_signed(series.delta_30d)}",
                         series.as_of, 6)

        return run

    for symbol in REAL_ASSET_SYMBOLS:
        add("real_assets", f"get_series({symbol})", real_asset_check(symbol))

    # ── Zillow rent and home values ──────────────────────────────
    zillow = ZillowProvider()

    def zillow_check(metric: str) -> Callable[[], CheckResult]:
        def run() -> CheckResult:
            series = zillow.get_series(metric)
            need(len(series.observations) >= 24, f"only {len(series.observations)} months")
            need(series.yoy_pct is not None and abs(series.yoy_pct) < 40, f"implausible YoY {series.yoy_pct}")
            return Fresh(f"{metric.upper()} ${series.latest_value:,.0f}; MoM {series.mom_pct:+.2f}% YoY {series.yoy_pct:+.2f}% "
                         f"({len(series.observations)} months)", series.as_of, 80)

        return run

    add("zillow", "get_rent_index", zillow_check("zori"))
    add("zillow", "get_home_value_index", zillow_check("zhvi"))

    # ── Crowd forecasts ──────────────────────────────────────────
    crowd = ForecastCrowdProvider()

    def crowd_manifold() -> str:
        forecasts = crowd.search_manifold("US recession")
        need(forecasts, "Manifold search for 'US recession' returned nothing")
        priced = [f for f in forecasts if f.probability is not None]
        need(priced, "no Manifold market carries a probability")
        top = priced[0]
        return f"{len(forecasts)} markets; {top.title[:34]!r} p={top.probability:.2f} ({top.forecasters} traders)"

    def crowd_metaculus() -> str:
        forecasts = crowd.search_metaculus("US recession")
        need(forecasts, "Metaculus search for 'US recession' returned nothing")
        need(any(f.forecasters for f in forecasts), "no question carries a forecaster count")
        priced = sum(1 for f in forecasts if f.probability is not None)
        # Anonymous clients get the questions without the community prediction.
        return (f"{len(forecasts)} questions; {priced} with a published probability "
                f"({'withheld from anonymous clients' if not priced else 'published'}); {forecasts[0].title[:34]!r}")

    add("forecast_crowd", "search_manifold", crowd_manifold)
    add("forecast_crowd", "search_metaculus", crowd_metaculus)

    # ── Preset snapshots (cards layer end to end) ────────────────
    def snapshot_check(topic: str) -> Callable[[], str]:
        def run() -> str:
            result = snapshot(topic)
            if len(result.cards) < 4 or not result.derived_cards:
                problem = (
                    f"only {len(result.cards)} cards + {len(result.derived_cards)} derived; "
                    f"errors {result.errors}"
                )
                # Starved by sources that did not answer: report that, not a parse fault.
                causes = [network_status_of(message) for message in result.errors.values()]
                if causes and all(causes):
                    raise UpstreamUnavailable(problem, min(causes, key=SEVERITY.index))
                raise Hollow(problem)
            stale = [card.id for card in result.stale_cards]
            return (
                f"{len(result.cards)} cards + {len(result.derived_cards)} derived in {result.elapsed_seconds:.1f}s; "
                f"errors {sorted(result.errors) or 'none'}; stale {stale or 'none'}"
            )

        return run

    add("snapshots", "snapshot(recession)", snapshot_check("recession"))
    add("snapshots", "snapshot(energy_shipping)", snapshot_check("energy_shipping"))

    return checks


def _execute(check: Check, timeout: float | None) -> CheckResult:
    """Run one check, abandoning it after ``timeout`` seconds when one is set."""
    if not timeout or timeout <= 0:
        return check.run()
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = check.run()
        except BaseException as exc:  # noqa: BLE001 — re-raised in the caller's thread
            box["error"] = exc

    worker = threading.Thread(target=target, name=f"smoke-{check.provider}", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise CheckTimeout(f"no result after {timeout:g}s; check abandoned")
    if "error" in box:
        raise box["error"]
    return box["value"]


def _endpoint(method: str) -> str:
    """``get_series(DGS10)`` and ``get_series(SOFR)`` are one endpoint: ``get_series``."""
    return method.split("(", 1)[0].strip()


def _run_one(check: Check, earlier: list[Outcome], timeout: float | None) -> Outcome:
    """Run ``check``; ``earlier`` holds the outcomes of the same provider so far."""
    started = time.monotonic()
    as_of: str | None = None
    # An endpoint that just timed out is not probed again for every symbol:
    # fourteen FRED series against a host that never answers is fifteen minutes.
    # A gateway error is different: it comes back at once and may clear on the
    # next call, so those endpoints are probed again.
    dead = next(
        (
            o for o in earlier
            if o.status == UNREACHABLE and not o.detail.startswith("HTTP ")
            and _endpoint(o.method) == _endpoint(check.method)
        ),
        None,
    )
    if dead is not None:
        status, detail = UNREACHABLE, f"not run: {dead.method} got no answer from the same endpoint"
    else:
        try:
            status, detail, as_of = judge(_execute(check, timeout))
        except MissingPrerequisite as exc:
            origin = next((o for o in earlier if o.method == exc.origin), None)
            if origin is not None and origin.status != PASS:
                status, detail = origin.status, f"not run: needs {exc.origin}, which was {origin.status}"
            else:
                status, detail = SCHEMA_DRIFT, f"Hollow: {exc}"
        except Exception as exc:  # noqa: BLE001 — every failure is a data point here
            status = classify(exc)
            code = _http_status(exc)
            detail = f"{type(exc).__name__}: {exc}"
            if code is not None:
                detail = f"HTTP {code} — {detail}"
    return Outcome(
        check.provider, check.method, status, " ".join(detail.split())[:190], time.monotonic() - started, as_of
    )


def run_checks(
    checks: list[Check],
    *,
    quiet: bool = False,
    stream: TextIO | None = None,
    jobs: int = 1,
    check_timeout: float | None = None,
) -> list[Outcome]:
    """Run every check and return the outcomes in the order the checks were given.

    ``jobs`` > 1 runs providers side by side; the checks of one provider always
    run in order on one thread, because later ones reuse what earlier ones found.
    ``check_timeout`` abandons a check that has produced nothing after that long.
    """
    out = stream if stream is not None else sys.stdout
    outcomes: list[Outcome | None] = [None] * len(checks)
    by_provider: dict[str, list[Outcome]] = {}
    lock = threading.Lock()

    def record(index: int, check: Check) -> None:
        with lock:
            earlier = list(by_provider.setdefault(check.provider, []))
        outcome = _run_one(check, earlier, check_timeout)
        with lock:
            by_provider[check.provider].append(outcome)
            outcomes[index] = outcome
            if not quiet:
                print(
                    f"  {outcome.status:<13} {check.provider:<14} {check.method:<34} "
                    f"{outcome.seconds:5.1f}s  {outcome.detail}",
                    file=out,
                    flush=True,
                )

    if jobs <= 1:
        for index, check in enumerate(checks):
            record(index, check)
    else:
        groups: dict[str, list[tuple[int, Check]]] = {}
        for index, check in enumerate(checks):
            groups.setdefault(check.provider, []).append((index, check))

        def run_group(items: list[tuple[int, Check]]) -> None:
            for index, check in items:
                record(index, check)

        with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="smoke") as pool:
            for future in [pool.submit(run_group, items) for items in groups.values()]:
                future.result()
    return [outcome for outcome in outcomes if outcome is not None]


#: Worst first: the provider summary shows each provider's worst check. The
#: three that mean "the code or the feed is broken" outrank the network ones.
SEVERITY = [FAIL, SCHEMA_DRIFT, STALE, GEO_BLOCKED, UNREACHABLE, RATE_LIMITED, SKIPPED, PASS]


def summarize(outcomes: list[Outcome]) -> list[dict[str, Any]]:
    """One row per provider: worst status, pass count, newest data date."""
    by_provider: dict[str, list[Outcome]] = {}
    for outcome in outcomes:
        by_provider.setdefault(outcome.provider, []).append(outcome)
    rows = []
    for provider, items in by_provider.items():
        dates = [item.as_of for item in items if item.as_of]
        rows.append(
            {
                "provider": provider,
                "status": min((item.status for item in items), key=SEVERITY.index),
                "passed": sum(1 for item in items if item.status == PASS),
                "checks": len(items),
                "latest_data": max(dates) if dates else None,
                "oldest_data": min(dates) if dates else None,
            }
        )
    return rows


@dataclass
class Verdict:
    """What a run adds up to under ``--strict``."""

    #: Checks that fail a strict run.
    failing: list[Outcome]
    #: Non-passing checks that do not: the expected CME block, and with
    #: ``--allow-blocked`` everything in :data:`NETWORK_STATUSES`.
    tolerated: list[Outcome]
    passed: int
    ran: int  # checks that were not SKIPPED
    allow_blocked: bool

    #: Checks blocked by design (``EXPECTED_BLOCKED``, and a geo-fenced venue
    #: of ``EXPECTED_PARTIAL``); they stay out of the pass share.
    expected_blocked: int = 0

    @property
    def pass_share(self) -> float:
        judged = self.ran - self.expected_blocked
        return self.passed / judged if judged > 0 else 1.0

    @property
    def starved(self) -> bool:
        """Too few checks passed for a tolerant run to mean anything."""
        return self.allow_blocked and self.pass_share < MIN_PASS_SHARE

    @property
    def healthy(self) -> bool:
        return not self.failing and not self.starved

    def to_dict(self) -> dict[str, Any]:
        return {
            "healthy": self.healthy,
            "allow_blocked": self.allow_blocked,
            "passed": self.passed,
            "ran": self.ran,
            "starved": self.starved,
            "failing": [f"{o.provider}.{o.method}" for o in self.failing],
            "tolerated": [f"{o.provider}.{o.method}" for o in self.tolerated],
        }


def weigh(outcomes: list[Outcome], *, allow_blocked: bool = False) -> Verdict:
    """Sort the non-passing checks into the ones that fail ``--strict`` and the ones that do not."""
    failing: list[Outcome] = []
    tolerated: list[Outcome] = []
    expected_blocked = 0
    for outcome in outcomes:
        if outcome.status in (PASS, SKIPPED):
            continue
        expected = (outcome.provider in EXPECTED_BLOCKED and outcome.status == GEO_BLOCKED) or (
            (outcome.provider, outcome.method) in EXPECTED_PARTIAL and outcome.status in NETWORK_STATUSES
        )
        expected_blocked += expected
        if expected or (allow_blocked and outcome.status in NETWORK_STATUSES):
            tolerated.append(outcome)
        else:
            failing.append(outcome)
    ran = [outcome for outcome in outcomes if outcome.status != SKIPPED]
    return Verdict(
        failing=failing,
        tolerated=tolerated,
        passed=sum(1 for outcome in ran if outcome.status == PASS),
        ran=len(ran),
        allow_blocked=allow_blocked,
        expected_blocked=expected_blocked,
    )


_LEDGER_ORDER = [PASS, STALE, SCHEMA_DRIFT, FAIL, GEO_BLOCKED, UNREACHABLE, RATE_LIMITED, SKIPPED]
_LEDGER_ICON = {
    PASS: "✅", STALE: "⏳", SCHEMA_DRIFT: "🧩", FAIL: "❌",
    GEO_BLOCKED: "🚫", UNREACHABLE: "🔌", RATE_LIMITED: "🐢", SKIPPED: "➖",
}


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_ledger(outcomes: list[Outcome], verdict: Verdict, *, strict: bool = True) -> str:
    """The run as Markdown: one bill of PASS / STALE / GEO-BLOCKED / FAIL, then the detail.

    Written for a CI job summary, so the first screen answers "is anything
    actually broken?" without opening the report.
    """
    rows = summarize(outcomes)
    counts: dict[str, int] = {}
    for outcome in outcomes:
        counts[outcome.status] = counts.get(outcome.status, 0) + 1

    if verdict.failing:
        headline = f"🔴 {len(verdict.failing)} check(s) need attention"
    elif verdict.starved:
        headline = f"🔴 only {verdict.passed} of {verdict.ran} checks passed: this network blocks too much to judge from"
    elif any(
        outcome.provider not in EXPECTED_BLOCKED and (outcome.provider, outcome.method) not in EXPECTED_PARTIAL
        for outcome in verdict.tolerated
    ):
        headline = "🟢 healthy, with sources blocked on this network"
    else:
        headline = "🟢 healthy"

    def counts_against(status: str) -> str:
        if status in (PASS, SKIPPED):
            return "—"
        if not strict:
            return "no (report only)"
        if status in NETWORK_STATUSES and verdict.allow_blocked:
            return "no: this runner's network"
        return "**yes**"

    lines = [
        f"## Live smoke: {headline}",
        "",
        f"**{verdict.passed} of {verdict.ran} checks PASS** across {len(rows)} providers · "
        f"{len(verdict.failing)} fail the run · {len(verdict.tolerated)} tolerated",
        "",
        "| Status | Checks | Fails the run |",
        "|---|---:|---|",
    ]
    lines += [
        f"| {_LEDGER_ICON[status]} {status} | {counts.get(status, 0)} | {counts_against(status)} |"
        for status in _LEDGER_ORDER
    ]

    def detail_table(title: str, items: list[Outcome], empty: str) -> list[str]:
        block = ["", f"### {title}", ""]
        if not items:
            return [*block, empty]
        block += ["| Provider | Check | Status | Detail |", "|---|---|---|---|"]
        block += [
            f"| {o.provider} | `{_cell(o.method)}` | {_LEDGER_ICON[o.status]} {o.status} | {_cell(o.detail)} |"
            for o in items
        ]
        return block

    lines += detail_table("Needs attention", verdict.failing, "Nothing. No check failed the run.")
    if verdict.tolerated:
        lines += detail_table(
            "Tolerated: blocked or unreachable from this network",
            verdict.tolerated,
            "",
        )
        lines += [
            "",
            "These describe where the smoke ran, not the code: `cme_fedwatch` is blocked everywhere, "
            "each crypto venue (`crypto_oi <venue>.get_venue(BTC)`) fences off some countries, "
            "and datacenter addresses are refused or left hanging by some sources that answer a home connection.",
        ]
    lines += ["", "### Providers", "", "| Provider | Status | Passed | Newest data |", "|---|---|---:|---|"]
    lines += [
        f"| {row['provider']} | {_LEDGER_ICON[row['status']]} {row['status']} | "
        f"{row['passed']}/{row['checks']} | {row['latest_data'] or '—'} |"
        for row in rows
    ]
    return "\n".join(lines) + "\n"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--only", action="append", default=[], metavar="PROVIDER", help="run only this provider (repeatable)")
    parser.add_argument("--json", action="store_true", help="print results as JSON on stdout (the table moves to stderr)")
    parser.add_argument("--strict", action="store_true", help="exit 1 if any check is not PASS/SKIPPED")
    parser.add_argument(
        "--allow-blocked", action="store_true",
        help="with --strict: GEO-BLOCKED, RATE-LIMITED and UNREACHABLE do not fail the run "
             "(for datacenter runners); STALE, SCHEMA-DRIFT and FAIL still do",
    )
    parser.add_argument("--jobs", type=int, default=1, metavar="N", help="run N providers side by side (default: 1)")
    parser.add_argument(
        "--check-timeout", type=float, default=None, metavar="SECONDS",
        help="abandon a check that has produced nothing after this long (reported as UNREACHABLE)",
    )
    parser.add_argument("--summary", metavar="FILE", help="also write the run as a Markdown ledger to FILE")
    parser.add_argument("--list", action="store_true", help="list provider names and exit")


def run(args: argparse.Namespace, parser: argparse.ArgumentParser | None = None) -> int:
    checks = build_checks()
    if getattr(args, "list", False):
        for name in dict.fromkeys(check.provider for check in checks):
            print(name)
        return 0
    if args.only:
        wanted = {name.strip().lower() for chunk in args.only for name in chunk.split(",") if name.strip()}
        checks = [c for c in checks if c.provider in wanted]
        if not checks:
            message = f"no checks match --only {sorted(wanted)}"
            if parser is not None:
                parser.error(message)
            raise SystemExit(message)

    # With --json, stdout carries the JSON document alone (pipeable to jq);
    # the human-readable progress table moves to stderr.
    as_json = bool(getattr(args, "json", False))
    strict = bool(getattr(args, "strict", False))
    allow_blocked = bool(getattr(args, "allow_blocked", False))
    out = sys.stderr if as_json else sys.stdout

    print(f"digital-oracle live smoke test — {len(checks)} checks\n", file=out)
    outcomes = run_checks(
        checks,
        stream=out,
        jobs=max(1, int(getattr(args, "jobs", 1) or 1)),
        check_timeout=getattr(args, "check_timeout", None),
    )

    print("\nProvider summary", file=out)
    rows = summarize(outcomes)
    for row in rows:
        dated = f"  data {row['latest_data']}" if row["latest_data"] else ""
        print(f"  {row['status']:<13} {row['provider']:<14} {row['passed']}/{row['checks']} checks passed{dated}", file=out)

    counts: dict[str, int] = {}
    for outcome in outcomes:
        counts[outcome.status] = counts.get(outcome.status, 0) + 1
    healthy = sum(1 for row in rows if row["status"] == PASS)
    print(
        f"\nTotals: {len(rows)} providers ({healthy} fully PASS); "
        + ", ".join(f"{status}={count}" for status, count in sorted(counts.items())),
        file=out,
    )

    verdict = weigh(outcomes, allow_blocked=allow_blocked)
    if strict:
        if verdict.failing:
            names = ", ".join(f"{o.provider}.{o.method} ({o.status})" for o in verdict.failing[:8])
            more = f" and {len(verdict.failing) - 8} more" if len(verdict.failing) > 8 else ""
            print(f"Verdict: FAILED — {len(verdict.failing)} check(s) fail the run: {names}{more}", file=out)
        elif verdict.starved:
            print(
                f"Verdict: FAILED — only {verdict.passed} of {verdict.ran} checks passed; "
                "this network blocks too many sources to judge from",
                file=out,
            )
        else:
            tolerated = f"; {len(verdict.tolerated)} tolerated" if verdict.tolerated else ""
            print(f"Verdict: OK — nothing fails the run{tolerated}", file=out)

    summary_path = getattr(args, "summary", None)
    if summary_path:
        Path(summary_path).write_text(render_ledger(outcomes, verdict, strict=strict), encoding="utf-8")

    if as_json:
        print(
            json.dumps(
                {
                    "providers": rows,
                    "checks": [outcome.__dict__ for outcome in outcomes],
                    "verdict": {**verdict.to_dict(), "totals": dict(sorted(counts.items()))},
                },
                indent=2,
                ensure_ascii=False,
            )
        )

    return 1 if (strict and not verdict.healthy) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="digital-oracle smoke", description=__doc__.split("\n\n")[0]
    )
    add_arguments(parser)
    return run(parser.parse_args(argv), parser)


if __name__ == "__main__":
    raise SystemExit(main())

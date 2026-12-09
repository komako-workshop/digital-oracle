#!/usr/bin/env python3
"""Live smoke test: call every provider method against the real upstream.

Unlike the unit tests (offline, deterministic), this script hits the network.
Use it to find out which data sources are healthy *right now, from this host*.

    python3 scripts/live_smoke.py                 # run everything
    python3 scripts/live_smoke.py --only kalshi   # one provider (repeatable)
    python3 scripts/live_smoke.py --json          # machine-readable
    python3 scripts/live_smoke.py --strict        # exit 1 on any non-PASS

Each check is classified as one of:

    PASS          call succeeded and the payload carries the fields we rely on
    SCHEMA-DRIFT  upstream answered but the payload no longer parses / is hollow
    RATE-LIMITED  HTTP 429 or an explicit throttle / CAPTCHA response
    GEO-BLOCKED   HTTP 401 / 403 / 451, or an upstream that refuses automated
                  clients — blocked by region or bot protection
    FAIL          anything else (timeout, DNS, 5xx, unexpected exception)
    SKIPPED       optional dependency (yfinance) is not installed

A check only passes when its validator returns no complaint, so "200 OK with
every price field empty" is reported as SCHEMA-DRIFT rather than PASS.

CME FedWatch is expected to be GEO-BLOCKED (CME rejects automated clients); it
is still probed so that a change in that status is noticed, but it does not
fail ``--strict``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from digital_oracle import (  # noqa: E402
    BisCreditGapQuery,
    BisProvider,
    BisRateQuery,
    CMEFedWatchProvider,
    CftcCotProvider,
    CftcCotQuery,
    CoinGeckoMarketQuery,
    CoinGeckoPriceQuery,
    CoinGeckoProvider,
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
    KalshiMarketQuery,
    KalshiProvider,
    KalshiSeriesQuery,
    OptionsChainQuery,
    PolymarketEventQuery,
    PolymarketProvider,
    PriceHistoryQuery,
    StooqProvider,
    USTreasuryProvider,
    WebSearchProvider,
    WorldBankProvider,
    WorldBankQuery,
    YFinanceProvider,
    YahooPriceProvider,
    YieldCurveQuery,
)
from digital_oracle.providers.base import ProviderParseError  # noqa: E402

PASS = "PASS"
FAIL = "FAIL"
RATE_LIMITED = "RATE-LIMITED"
GEO_BLOCKED = "GEO-BLOCKED"
SCHEMA_DRIFT = "SCHEMA-DRIFT"
SKIPPED = "SKIPPED"

#: Providers known to be blocked upstream; reported, but not a --strict failure.
EXPECTED_BLOCKED = {"cme_fedwatch"}


class Hollow(Exception):
    """Raised by a validator when a response parsed but carries no usable data."""


def need(condition: object, message: str) -> None:
    if not condition:
        raise Hollow(message)


@dataclass
class Check:
    provider: str
    method: str
    run: Callable[[], str]


@dataclass
class Outcome:
    provider: str
    method: str
    status: str
    detail: str
    seconds: float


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


def classify(exc: BaseException) -> str:
    if isinstance(exc, ImportError):
        return SKIPPED
    if isinstance(exc, (Hollow, ProviderParseError)):
        return SCHEMA_DRIFT
    status = _http_status(exc)
    text = f"{type(exc).__name__}: {exc}".lower()
    if status == 429 or "captcha" in text or "rate limit" in text or "too many requests" in text:
        return RATE_LIMITED
    if status in (401, 403, 451) or "blocks automated clients" in text:
        return GEO_BLOCKED
    return FAIL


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
        need(state.get("pm_slug"), "no slug from list_events")
        event = PolymarketProvider().get_event(state["pm_slug"])
        need(event is not None, "event lookup by slug returned None")
        return f"{event.slug[:40]} ({len(event.markets)} markets)"

    def pm_book() -> str:
        need(state.get("pm_token"), "no token id from list_events")
        book = PolymarketProvider().get_order_book(state["pm_token"])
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

    def kalshi_market() -> str:
        need(state.get("kalshi_ticker"), "no ticker from list_markets")
        market = KalshiProvider().get_market(state["kalshi_ticker"])
        need(market.yes_probability is not None, "market has no yes price")
        return f"{market.ticker} yes={market.yes_probability:.2f} vol={market.volume}"

    def kalshi_event() -> str:
        need(state.get("kalshi_event"), "no event ticker from list_markets")
        event = KalshiProvider().get_event(state["kalshi_event"])
        need(event.markets, "event has no markets")
        return f"{event.event_ticker}: {event.title[:36]!r} ({len(event.markets)} markets)"

    def kalshi_book() -> str:
        need(state.get("kalshi_ticker"), "no ticker from list_markets")
        book = KalshiProvider().get_order_book(state["kalshi_ticker"])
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
    add("kalshi", "get_market", kalshi_market)
    add("kalshi", "get_event", kalshi_event)
    add("kalshi", "get_order_book", kalshi_book)

    # ── CFTC COT ─────────────────────────────────────────────────
    def cftc_gold() -> str:
        reports = CftcCotProvider().list_reports(CftcCotQuery(commodity_name="GOLD", limit=4))
        need(reports, "no COT reports for GOLD")
        latest = reports[0]
        need(latest.open_interest > 0, "open interest is zero")
        need(latest.mm_long or latest.mm_short, "managed-money fields are empty")
        return f"{latest.report_date} mm_net={latest.mm_net:+,} oi={latest.open_interest:,}"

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

    def em_history() -> str:
        kline = em.get_history(EastmoneyKlineQuery(symbol="600519", limit=30))
        need(len(kline.bars) >= 20, f"expected ~30 bars, got {len(kline.bars)}")
        need(kline.bars[-1].close is not None, "latest close missing")
        return f"{len(kline.bars)} bars to {kline.bars[-1].date}, close={kline.bars[-1].close}"

    def em_flow() -> str:
        flow = em.get_fund_flow(EastmoneyFundFlowQuery(symbol="600519", limit=5))
        need(flow.days, "no fund-flow days")
        need(flow.days[-1].main_net is not None, "main_net missing")
        return f"{len(flow.days)} days; {flow.days[-1].date} main_net={flow.days[-1].main_net:,.0f}"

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
    def fear_greed() -> str:
        snap = FearGreedProvider().get_index()
        need(0 <= snap.score <= 100, f"score out of range: {snap.score}")
        return f"{snap.score:.1f} ({snap.rating}); 1w ago {snap.one_week_ago}"

    add("fear_greed", "get_index", fear_greed)

    # ── Yahoo price history (needs yfinance) ─────────────────────
    def yahoo_prices() -> str:
        history = YahooPriceProvider().get_history(PriceHistoryQuery(symbol="GC=F", limit=30))
        need(len(history.bars) >= 20, f"expected ~30 bars, got {len(history.bars)}")
        return f"GC=F {len(history.bars)} bars to {history.latest.date}, close={history.latest.close:.1f}"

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
        need(state.get("yf_expiry"), "no expiration from get_expirations")
        chain = YFinanceProvider().get_chain(OptionsChainQuery(ticker="SPY", expiration=state["yf_expiry"]))
        need(chain.calls and chain.puts, "chain has no contracts")
        need(chain.underlying_price, "underlying price missing")
        return f"SPY {chain.expiration}: {len(chain.calls)}C/{len(chain.puts)}P, ATM IV {chain.atm_iv}"

    add("yfinance", "get_expirations", yf_expirations)
    add("yfinance", "get_chain", yf_chain)

    # ── US Treasury ──────────────────────────────────────────────
    def tsy_nominal() -> str:
        curve = USTreasuryProvider().latest_yield_curve()
        need(curve is not None, "no curve rows for the current year")
        need(curve.yield_for("10Y") is not None and curve.yield_for("2Y") is not None, "10Y/2Y missing")
        return f"{curve.date}: 10Y={curve.yield_for('10Y')} 2Y={curve.yield_for('2Y')}"

    def tsy_real() -> str:
        curve = USTreasuryProvider().latest_yield_curve(YieldCurveQuery(curve_kind="real"))
        need(curve is not None and curve.points, "no real-yield rows")
        return f"{curve.date}: 10Y real={curve.yield_for('10Y')}"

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

    return checks


def run_checks(checks: list[Check]) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for check in checks:
        started = time.monotonic()
        try:
            detail = check.run()
            status = PASS
        except Exception as exc:  # noqa: BLE001 — every failure is a data point here
            status = classify(exc)
            code = _http_status(exc)
            detail = f"{type(exc).__name__}: {exc}"
            if code is not None:
                detail = f"HTTP {code} — {detail}"
        elapsed = time.monotonic() - started
        outcomes.append(Outcome(check.provider, check.method, status, " ".join(detail.split())[:150], elapsed))
        print(f"  {status:<13} {check.provider:<13} {check.method:<30} {elapsed:5.1f}s  {outcomes[-1].detail}", flush=True)
    return outcomes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", action="append", default=[], metavar="PROVIDER", help="run only this provider (repeatable)")
    parser.add_argument("--json", action="store_true", help="print results as JSON after the table")
    parser.add_argument("--strict", action="store_true", help="exit 1 if any check is not PASS/SKIPPED")
    args = parser.parse_args(argv)

    checks = build_checks()
    if args.only:
        wanted = {name.lower() for name in args.only}
        checks = [c for c in checks if c.provider in wanted]
        if not checks:
            parser.error(f"no checks match --only {sorted(wanted)}")

    print(f"digital-oracle live smoke test — {len(checks)} checks\n")
    outcomes = run_checks(checks)

    by_provider: dict[str, list[Outcome]] = {}
    for outcome in outcomes:
        by_provider.setdefault(outcome.provider, []).append(outcome)

    print("\nProvider summary")
    severity = [FAIL, SCHEMA_DRIFT, GEO_BLOCKED, RATE_LIMITED, SKIPPED, PASS]
    for provider, rows in by_provider.items():
        worst = min((r.status for r in rows), key=severity.index)
        passed = sum(1 for r in rows if r.status == PASS)
        print(f"  {worst:<13} {provider:<13} {passed}/{len(rows)} checks passed")

    counts: dict[str, int] = {}
    for outcome in outcomes:
        counts[outcome.status] = counts.get(outcome.status, 0) + 1
    print("\nTotals: " + ", ".join(f"{status}={count}" for status, count in sorted(counts.items())))

    if args.json:
        print(json.dumps([outcome.__dict__ for outcome in outcomes], indent=2, ensure_ascii=False))

    bad = [
        o
        for o in outcomes
        if o.status not in (PASS, SKIPPED)
        and not (o.provider in EXPECTED_BLOCKED and o.status == GEO_BLOCKED)
    ]
    return 1 if (args.strict and bad) else 0


if __name__ == "__main__":
    raise SystemExit(main())

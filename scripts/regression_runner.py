#!/usr/bin/env python3
"""Regression runner: fetch the full signal set for real prediction questions.

Each scenario mirrors what the skill does for a real question — one
``gather()`` call across several sources — against live upstreams. Scenarios
1-11 call the providers directly; 12-15 go through the signal factories, so
they also exercise the card layer SKILL.md tells an agent to quote from. A
call can end three ways:

    ok      returned data
    empty   returned without error but carried nothing (wrong ticker, no market)
    fail    raised

``empty`` is reported separately on purpose: a provider that quietly returns
``[]`` looks healthy while contributing no signal, which is how stale tickers
and dead search terms go unnoticed.

Usage:
    python3 scripts/regression_runner.py            # list scenarios
    python3 scripts/regression_runner.py 4          # run one
    python3 scripts/regression_runner.py all        # run everything

Needs ``yfinance`` for the price-history and options tasks of scenarios 1-11;
scenarios 12-15 run on the standard library alone.
"""
from __future__ import annotations

import sys
import traceback
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from digital_oracle import (  # noqa: E402
    BisProvider, BisRateQuery,
    CftcCotProvider, CftcCotQuery,
    CoinGeckoProvider, CoinGeckoPriceQuery,
    DeribitProvider, DeribitFuturesCurveQuery, DeribitOptionChainQuery,
    EastmoneyProvider, EastmoneyFundFlowQuery, EastmoneyKlineQuery,
    EastmoneyQuoteQuery, EastmoneySectorFlowQuery,
    EdgarProvider, EdgarInsiderQuery,
    FearGreedProvider,
    KalshiProvider, KalshiMarketQuery,
    OptionsChainQuery,
    PolymarketProvider, PolymarketEventQuery,
    PriceHistoryQuery,
    SignalCard,
    SignalSources,
    USTreasuryProvider,
    WebSearchProvider,
    WorldBankProvider, WorldBankQuery,
    YFinanceProvider,
    YahooPriceProvider,
    gather,
)
from digital_oracle import signals as sig  # noqa: E402

YEAR = date.today().year


class _Lazy:
    """Build a provider on first use, so a missing optional dependency only
    fails the tasks that need it instead of the whole run."""

    def __init__(self, factory):
        self._factory = factory
        self._instance = None

    def __getattr__(self, name):
        if self._instance is None:
            self._instance = self._factory()
        return getattr(self._instance, name)


# ── providers (reused across scenarios) ──
pm = PolymarketProvider()
kalshi = KalshiProvider()
yahoo = _Lazy(YahooPriceProvider)   # needs yfinance
options = _Lazy(YFinanceProvider)   # needs yfinance
deribit = DeribitProvider()
treasury = USTreasuryProvider()
web = WebSearchProvider()
cftc = CftcCotProvider()
coingecko = CoinGeckoProvider()
bis = BisProvider()
wb = WorldBankProvider()
edgar = EdgarProvider()  # honours EDGAR_USER_EMAIL
fear_greed = FearGreedProvider()
eastmoney = EastmoneyProvider()


def price(symbol: str, limit: int = 30):
    return lambda: yahoo.get_history(PriceHistoryQuery(symbol=symbol, limit=limit))


sources = SignalSources()  # one set of providers (and caches) for every card scenario


def cards_of(factory):
    """Run one signal factory; the task's value is its list of signal cards."""
    return lambda: factory(sources).cards


def _is_empty(val) -> bool:
    if val is None:
        return True
    if isinstance(val, (list, tuple, dict, str)):
        return len(val) == 0
    for attr in ("bars", "snippets", "points", "days", "strikes"):
        items = getattr(val, attr, None)
        if items is not None and len(items) == 0:
            return True
    return False


def run_test(name: str, tasks: dict) -> dict:
    """Run a gather() call, print results summary, return stats."""
    print(f"\n{'='*70}")
    print(f"  SCENARIO: {name}")
    print(f"{'='*70}")

    result = gather(tasks, timeout_seconds=60, max_workers=8)

    stats = {"name": name, "ok": 0, "empty": [], "fail": 0, "errors": {}}
    for key in sorted(tasks.keys()):
        if key in result.errors:
            err = result.errors[key]
            err_str = f"{type(err).__name__}: {err}"
            stats["errors"][key] = err_str
            stats["fail"] += 1
            print(f"  ✗ {key}: {err_str[:200]}")
            continue
        val = result.results.get(key)
        if _is_empty(val):
            stats["empty"].append(key)
            print(f"  ∅ {key}: returned no data")
        else:
            stats["ok"] += 1
            print(f"  ✓ {key}: {_summarize(key, val)}")

    total = len(tasks)
    print(f"\n  Result: {stats['ok']}/{total} ok, {len(stats['empty'])} empty, {stats['fail']} failed")
    return stats


def _summarize(key: str, val) -> str:
    """Create a one-line summary of any result type."""
    if isinstance(val, list) and val and isinstance(val[0], SignalCard):
        flags = sum(card.stale for card in val)
        stale = f", {flags} STALE" if flags else ""
        return f"{len(val)} card(s){stale}: {val[0].summary_line[:120]}"
    if val is None:
        return "None"
    t = type(val).__name__

    # Lists
    if isinstance(val, list):
        if not val:
            return f"{t}(empty)"
        first = val[0]
        ft = type(first).__name__
        # Try to get a title/name
        title = getattr(first, 'title', None) or getattr(first, 'market_name', None) or getattr(first, 'coin_id', None) or ""
        if title:
            return f"{t}[{len(val)}] first={ft}('{title}')"
        return f"{t}[{len(val)}] of {ft}"

    # A-share quote / fund flow / kline
    if hasattr(val, 'last') and hasattr(val, 'turnover_rate_pct'):
        return f"Quote({val.symbol} {val.name}, last={val.last}, {val.change_pct}%)"
    if hasattr(val, 'days'):
        return f"FundFlow({val.symbol}, {len(val.days)} days, latest main_net={val.days[-1].main_net:,.0f})"
    if hasattr(val, 'bars') and hasattr(val, 'adjust'):
        return f"Kline({val.symbol}, {len(val.bars)} bars to {val.bars[-1].date})"

    # PriceHistory
    if hasattr(val, 'bars') and hasattr(val, 'symbol') and hasattr(val, 'interval'):
        bars = val.bars
        if bars:
            return f"PriceHistory({val.symbol}, {len(bars)} bars, {bars[0].date}~{bars[-1].date}, latest={bars[-1].close})"
        return f"PriceHistory({val.symbol}, 0 bars)"

    # YieldCurveSnapshot
    if hasattr(val, 'points') and hasattr(val, 'curve_kind'):
        return f"YieldCurve({val.date}, {len(val.points)} tenors)"

    # DeribitFuturesTermStructure
    if hasattr(val, 'points') and hasattr(val, 'currency'):
        return f"FuturesCurve({val.currency}, {len(val.points)} points)"

    # OptionsChain
    if hasattr(val, 'calls') and hasattr(val, 'puts'):
        return f"OptionsChain({val.ticker} {val.expiration}, {len(val.calls)}C/{len(val.puts)}P, atm_iv={val.atm_iv})"

    # FearGreedSnapshot
    if hasattr(val, 'score') and hasattr(val, 'rating'):
        return f"FearGreed({val.score:.1f}, {val.rating})"

    # WebSearchResult
    if hasattr(val, 'snippets') and hasattr(val, 'query'):
        q = val.query if isinstance(val.query, str) else getattr(val.query, 'query', '')
        return f"WebSearch('{q[:40]}', {len(val.snippets)} results)"

    # WorldBankResult
    if hasattr(val, 'points') and hasattr(val, 'indicator_id'):
        return f"WorldBank({val.indicator_id}, {len(val.points)} points)"

    # EdgarInsiderSummary
    if hasattr(val, 'recent_form4s'):
        return f"Edgar({val.ticker}, {len(val.recent_form4s)} form4s)"

    # CoinGeckoGlobal
    if hasattr(val, 'btc_dominance_pct'):
        return f"CryptoGlobal(btc_dom={val.btc_dominance_pct:.1f}%, cap={val.total_market_cap_usd/1e12:.2f}T)"

    # Fallback
    return f"{t}(...)"


# ═══════════════════════════════════════════════════════════════
# SCENARIOS
# ═══════════════════════════════════════════════════════════════

TESTS = {}

TESTS[1] = ("Will the US enter a recession?", {
    "pm_recession": lambda: pm.list_events(PolymarketEventQuery(slug_contains="recession", limit=5)),
    "kalshi_recession": lambda: kalshi.list_markets(KalshiMarketQuery(series_ticker="KXRECSSNBER")),
    "yield_curve": lambda: treasury.latest_yield_curve(),
    "spy": price("SPY"),
    "copper": price("HG=F"),
    "gold": price("GC=F"),
    "copper_cot": lambda: cftc.list_reports(CftcCotQuery(commodity_name="COPPER", limit=4)),
    "btc": lambda: coingecko.get_prices(CoinGeckoPriceQuery(coin_ids=("bitcoin",))),
    "gdp": lambda: wb.get_indicator(WorldBankQuery(indicator="NY.GDP.MKTP.KD.ZG", countries=("US",))),
    "fear_greed": lambda: fear_greed.get_index(),
    "vix": lambda: web.search("VIX index current level"),
    "hy_spread": lambda: web.search("US high yield bond spread OAS current"),
})

TESTS[2] = ("Is AI in a bubble?", {
    "pm_ai": lambda: pm.search_events("AI bubble", limit=5),
    "nvda": price("NVDA", 60),
    "smh": price("SMH", 60),
    "msft": price("MSFT", 60),
    "googl": price("GOOGL", 60),
    "nvda_insider": lambda: edgar.get_insider_transactions(EdgarInsiderQuery(ticker="NVDA", limit=10)),
    "asml": lambda: web.search(f"ASML orders backlog {YEAR} semiconductor equipment"),
    "ai_capex": lambda: web.search(f"big tech AI capital expenditure {YEAR} spending"),
    "gpu_rental": lambda: web.search(f"GPU cloud rental price per hour {YEAR}"),
})

TESTS[3] = ("Will China invade Taiwan in the next 3 years?", {
    "pm_taiwan": lambda: pm.list_events(PolymarketEventQuery(slug_contains="taiwan", limit=5)),
    "pm_china": lambda: pm.search_events("China invade Taiwan", limit=5),
    "usdcny": price("USDCNY=X", 60),
    "usdtwd": price("USDTWD=X", 60),
    "tsm": price("TSM", 60),
    "fxi": price("FXI", 60),
    "gold": price("GC=F"),
    "defense": price("LMT"),
    "bis_cn": lambda: bis.get_policy_rates(BisRateQuery(countries=("CN",), start_year=YEAR - 2)),
    "china_gdp": lambda: wb.get_indicator(WorldBankQuery(indicator="NY.GDP.MKTP.KD.ZG", countries=("CN",))),
    "taiwan_risk": lambda: web.search(f"Taiwan strait military tension {YEAR}"),
})

TESTS[4] = ("Should I buy Bitcoin now?", {
    "btc_price": lambda: coingecko.get_prices(CoinGeckoPriceQuery(coin_ids=("bitcoin",))),
    "crypto_global": lambda: coingecko.get_global(),
    "btc_futures": lambda: deribit.get_futures_term_structure(DeribitFuturesCurveQuery(currency="BTC")),
    "btc_options": lambda: deribit.get_option_chain(DeribitOptionChainQuery(currency="BTC")),
    "pm_btc": lambda: pm.list_events(PolymarketEventQuery(slug_contains="bitcoin", limit=5)),
    "kalshi_btc": lambda: kalshi.list_markets(KalshiMarketQuery(series_ticker="KXBTC")),
    "spy": price("SPY"),
    "dxy": lambda: web.search("US dollar index DXY current level"),
    "fed": lambda: web.search(f"Federal Reserve interest rate decision {YEAR}"),
})

TESTS[5] = ("Where is the oil price headed?", {
    "oil": price("CL=F", 60),
    "ng": price("NG=F"),
    "oil_cot": lambda: cftc.list_reports(CftcCotQuery(commodity_name="CRUDE OIL", limit=4)),
    "xom": price("XOM"),
    "pm_oil": lambda: pm.list_events(PolymarketEventQuery(slug_contains="crude-oil", limit=5)),
    "kalshi_oil": lambda: kalshi.list_markets(KalshiMarketQuery(series_ticker="KXWTI")),
    "opec": lambda: web.search(f"OPEC production cuts {YEAR} oil supply"),
    "strait": lambda: web.search(f"Strait of Hormuz oil shipping {YEAR}"),
})

TESTS[6] = ("What will the Fed do with rates?", {
    "pm_fed": lambda: pm.list_events(PolymarketEventQuery(slug_contains="fed-decision", limit=5)),
    "kalshi_fed": lambda: kalshi.list_markets(KalshiMarketQuery(series_ticker="KXFED")),
    "yield_curve": lambda: treasury.latest_yield_curve(),
    "rates_us": lambda: bis.get_policy_rates(BisRateQuery(countries=("US",), start_year=YEAR - 3)),
    "spy": price("SPY"),
    "gold": price("GC=F"),
    "tlt": price("TLT"),
    "dxy": lambda: web.search("US dollar index DXY current level"),
    "fed_minutes": lambda: web.search(f"FOMC minutes {YEAR} rate decision"),
})

TESTS[7] = ("Is NVDA options premium overpriced?", {
    "nvda": price("NVDA", 60),
    "nvda_chain": lambda: options.get_chain(OptionsChainQuery(ticker="NVDA")),
    "nvda_insider": lambda: edgar.get_insider_transactions(EdgarInsiderQuery(ticker="NVDA", limit=10)),
    "smh": price("SMH"),
    "spy": price("SPY"),
    "nvda_news": lambda: web.search(f"NVIDIA earnings guidance {YEAR}"),
})

TESTS[8] = ("When will the Russia-Ukraine war end?", {
    "pm_ukraine": lambda: pm.list_events(PolymarketEventQuery(slug_contains="ukraine", limit=10)),
    "pm_ceasefire": lambda: pm.list_events(PolymarketEventQuery(slug_contains="ceasefire", limit=5)),
    "wheat": price("ZW=F"),
    "ng_eu": lambda: web.search(f"TTF natural gas price Europe {YEAR}"),
    "usdrub": price("USDRUB=X"),
    "gold": price("GC=F"),
    "defense": price("ITA"),
    "bis_ru": lambda: bis.get_policy_rates(BisRateQuery(countries=("RU",), start_year=YEAR - 2)),
    "ceasefire_news": lambda: web.search(f"Russia Ukraine ceasefire negotiations {YEAR}"),
})

TESTS[9] = ("Can gold keep rallying?", {
    "gold": price("GC=F", 90),
    "silver": price("SI=F", 60),
    "gold_cot": lambda: cftc.list_reports(CftcCotQuery(commodity_name="GOLD", limit=8)),
    "gdx": price("GDX", 60),
    "dxy": lambda: web.search("US dollar index DXY current level"),
    "real_yields": lambda: treasury.latest_yield_curve(),
    "bis_rates": lambda: bis.get_policy_rates(BisRateQuery(countries=("US", "CN"), start_year=YEAR - 2)),
    "pm_gold": lambda: pm.list_events(PolymarketEventQuery(slug_contains="gold-price", limit=5)),
    "central_bank_gold": lambda: web.search(f"central bank gold buying {YEAR} reserves"),
})

TESTS[10] = ("Who will win the 2028 US presidential election?", {
    "pm_2028": lambda: pm.list_events(PolymarketEventQuery(slug_contains="president-2028", limit=5)),
    "pm_nominee_d": lambda: pm.search_events("Democratic presidential nominee 2028", limit=5),
    "pm_nominee_r": lambda: pm.search_events("Republican presidential nominee 2028", limit=5),
    "kalshi_2028": lambda: kalshi.list_markets(KalshiMarketQuery(series_ticker="KXPRESPERSON")),
    "spy": price("SPY"),
    "polls": lambda: web.search("2028 presidential election polls"),
})

TESTS[11] = ("Is institutional money flowing into Kweichow Moutai (600519)?", {
    "quote": lambda: eastmoney.get_quote(EastmoneyQuoteQuery(symbol="600519")),
    "fund_flow": lambda: eastmoney.get_fund_flow(EastmoneyFundFlowQuery(symbol="600519", limit=10)),
    "history": lambda: eastmoney.get_history(EastmoneyKlineQuery(symbol="600519", limit=60)),
    "sectors": lambda: eastmoney.list_sector_fund_flow(EastmoneySectorFlowQuery(limit=15)),
    "yahoo_cross_check": price("600519.SS"),
    "fxi": price("FXI"),
    "usdcny": price("USDCNY=X"),
})

# ── v1.2 sources, through the signal factories (standard library only) ──

TESTS[12] = ("How many Fed cuts are priced, and is dollar liquidity tightening?", {
    "fed_path": cards_of(sig.fed_path_signal()),
    "kalshi_fed": cards_of(sig.kalshi_signal("KXFED", label="Kalshi Fed funds")),
    "pm_fed": cards_of(sig.polymarket_signal("Fed decision", label="Fed market", max_markets=2)),
    "funding": cards_of(sig.nyfed_liquidity_signal()),
    "tga": cards_of(sig.tga_signal()),
    "auction_10y": cards_of(sig.auction_signal("10Y")),
    "curve": cards_of(sig.fred_signal("T10Y2Y")),
    "breakeven": cards_of(sig.fred_signal("T10YIE")),
    "real_yield": cards_of(sig.fred_signal("DFII10")),
    "positioning_2y": cards_of(sig.cftc_tff_signal("ZT")),
})

TESTS[13] = ("Is AI compute in a glut while NVDA is priced for perfection?", {
    "gpu_spot": cards_of(sig.gpu_spot_signal()),
    "nvda": cards_of(sig.yahoo_signal("NVDA", "NVIDIA share price")),
    "nvda_perp": cards_of(sig.hyperliquid_perp_signal("NVDA")),
    "nvda_short": cards_of(sig.finra_short_signal("NVDA")),
    "nvda_insiders": cards_of(sig.form4_signal("NVDA")),
    "nasdaq_positioning": cards_of(sig.cftc_tff_signal("NQ")),
    "volatility": cards_of(sig.cboe_volatility_signal(indexes=("VIX", "SKEW"))),
    "put_call": cards_of(sig.cboe_put_call_signal()),
    "credit": cards_of(sig.fred_signal("BAMLH0A0HYM2")),
    "pm_ai": cards_of(sig.polymarket_signal("AI bubble", label="AI market")),
})

TESTS[14] = ("Is crypto rallying on leverage or on new money?", {
    "btc": cards_of(sig.yahoo_signal("BTC-USD", "Bitcoin spot")),
    "funding": cards_of(sig.hyperliquid_funding_signal(("BTC", "ETH", "SOL"))),
    "btc_perp": cards_of(sig.hyperliquid_perp_signal("BTC")),
    "stablecoins": cards_of(sig.stablecoin_signal()),
    "tvl": cards_of(sig.defi_tvl_signal()),
    "cme_positioning": cards_of(sig.cftc_tff_signal("BTC")),
    "vx_futures": cards_of(sig.cboe_vx_futures_signal()),
    "fear_greed": cards_of(sig.fear_greed_signal()),
    "pm_btc": cards_of(sig.polymarket_signal("What price will Bitcoin hit", label="Bitcoin market")),
})

TESTS[15] = ("What are China's own markets pricing?", {
    "china": cards_of(sig.china_macro_signal()),
    "ust_10y": cards_of(sig.fred_signal("DGS10")),
    "copper": cards_of(sig.yahoo_signal("HG=F", "Copper futures (front month)")),
    "gold_positioning": cards_of(sig.cftc_cot_signal("GOLD")),
    "fxi": cards_of(sig.yahoo_signal("FXI", "China large-cap ETF (FXI)")),
    "hang_seng": cards_of(sig.yahoo_signal("^HSI", "Hang Seng index", unit="pts")),
})

# ── v2.0: real-world prices ──────────────────────────────────────

TESTS[16] = ("What do the prices of a GPU-hour and of a token say about the AI trade?", {
    "gpu_spot": cards_of(sig.gpu_spot_signal()),
    "gpu_cloud": cards_of(sig.gpu_cloud_signal()),
    "token_prices": cards_of(sig.token_price_signal()),
    "nvda": cards_of(sig.yahoo_signal("NVDA", "NVIDIA share price")),
    "credit": cards_of(sig.fred_signal("BAMLH0A0HYM2")),
})

TESTS[17] = ("Are energy, freight and uranium pricing a supply shock?", {
    "brent": cards_of(sig.yahoo_signal("BZ=F", "Brent crude futures (front month)")),
    "ttf_gas": cards_of(sig.real_asset_signal("TTF=F")),
    "dry_bulk": cards_of(sig.real_asset_signal("BDRY")),
    "china_freight": cards_of(sig.china_futures_signal(("EC", "SC", "RB"))),
    "uranium": cards_of(sig.real_asset_signal("SRUUF")),
    "skew": cards_of(sig.real_asset_signal("^SKEW")),
    "crude_positioning": cards_of(sig.cftc_cot_signal("CRUDE OIL")),
})

TESTS[18] = ("Is crypto leverage building, is China bidding for gold, and are rents re-accelerating?", {
    "perp_oi": cards_of(sig.crypto_oi_signal()),
    "defi_rates": cards_of(sig.defi_yield_signal()),
    "mining": cards_of(sig.btc_mining_signal()),
    "shanghai_gold": cards_of(sig.shanghai_gold_signal()),
    "china_futures": cards_of(sig.china_futures_signal()),
    "rents": cards_of(sig.zillow_signal()),
    "crowd": cards_of(sig.crowd_forecast_signal("US recession", label="Recession")),
})


def main() -> int:
    if len(sys.argv) < 2:
        print("Available scenarios:")
        for n, (title, _) in TESTS.items():
            print(f"  {n}: {title}")
        print(f"\nUsage: python3 {sys.argv[0]} <number>")
        print(f"       python3 {sys.argv[0]} all")
        return 0

    arg = sys.argv[1]
    if arg == "all":
        test_numbers = sorted(TESTS.keys())
    else:
        try:
            test_numbers = [int(arg)]
        except ValueError:
            print(f"Not a scenario number: {arg!r} (use a number or 'all')")
            return 2

    all_stats = []
    for n in test_numbers:
        if n not in TESTS:
            print(f"Unknown scenario: {n}")
            continue
        title, tasks = TESTS[n]
        try:
            all_stats.append(run_test(f"#{n} {title}", tasks))
        except Exception as exc:
            print(f"\n  FATAL: {type(exc).__name__}: {exc}")
            traceback.print_exc()
            all_stats.append(
                {"name": f"#{n} {title}", "ok": 0, "empty": [], "fail": len(tasks), "errors": {"FATAL": str(exc)}}
            )

    total_ok = sum(s["ok"] for s in all_stats)
    total_empty = sum(len(s["empty"]) for s in all_stats)
    total_fail = sum(s["fail"] for s in all_stats)
    if len(all_stats) > 1:
        print(f"\n{'='*70}")
        print(f"  SUMMARY: {len(all_stats)} scenarios")
        print(f"{'='*70}")
        for s in all_stats:
            status = "✓" if not s["fail"] and not s["empty"] else ("∅" if not s["fail"] else "✗")
            calls = s["ok"] + len(s["empty"]) + s["fail"]
            print(f"  {status} {s['name']}: {s['ok']}/{calls}")
            for key in s["empty"]:
                print(f"      ∅ {key}: returned no data")
            for k, v in s["errors"].items():
                print(f"      ✗ {k}: {v[:160]}")
        print(f"\n  Total: {total_ok} ok, {total_empty} empty, {total_fail} failed")
    return 1 if total_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())

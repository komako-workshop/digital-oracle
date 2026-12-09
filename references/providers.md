# Provider API Reference

Every provider is keyless. `YahooPriceProvider` and `YFinanceProvider` need the
`yfinance` package; the other twelve use only the Python standard library.

```python
from digital_oracle import (
    PolymarketProvider, PolymarketEventQuery,
    KalshiProvider, KalshiMarketQuery, KalshiSeriesQuery,
    YahooPriceProvider, PriceHistoryQuery,   # needs yfinance
    YFinanceProvider, OptionsChainQuery,     # needs yfinance
    DeribitProvider, DeribitFuturesCurveQuery, DeribitOptionChainQuery,
    USTreasuryProvider, YieldCurveQuery, ExchangeRateQuery,
    CftcCotProvider, CftcCotQuery,
    CoinGeckoProvider, CoinGeckoPriceQuery, CoinGeckoMarketQuery,
    EdgarProvider, EdgarInsiderQuery, EdgarSearchQuery,
    BisProvider, BisRateQuery, BisCreditGapQuery,
    WorldBankProvider, WorldBankQuery,
    FearGreedProvider,
    EastmoneyProvider, EastmoneyQuoteQuery, EastmoneyKlineQuery,
    EastmoneyFundFlowQuery, EastmoneySectorFlowQuery,
    WebSearchProvider, WebSearchQuery, WebPageQuery,
    gather, ProviderError, HttpClientError,
)
```

Contents: [Polymarket](#polymarketprovider) · [Kalshi](#kalshiprovider) ·
[Yahoo prices](#yahoopriceprovider) · [Options](#yfinanceprovider) ·
[Deribit](#deribitprovider) · [US Treasury](#ustreasuryprovider) ·
[CFTC COT](#cftccotprovider) · [CoinGecko](#coingeckoprovider) ·
[SEC EDGAR](#edgarprovider) · [BIS](#bisprovider) ·
[World Bank](#worldbankprovider) · [Fear & Greed](#feargreedprovider) ·
[Eastmoney (A-share)](#eastmoneyprovider) · [Web search](#websearchprovider) ·
[Running in parallel](#gather) · [Errors](#errors) ·
[Unavailable / legacy](#unavailable-and-legacy)

## PolymarketProvider

Prediction market. Find event contracts, read their probabilities and order books.

```python
pm = PolymarketProvider()

# Keyword lookup. Every word must appear in the event slug or title;
# "fed-decision" and "fed decision" are equivalent. The keyword is tried as a
# server-side tag first, then topped up from full-text search.
events = pm.list_events(PolymarketEventQuery(
    slug_contains="recession",
    limit=20,                  # max events returned
    active=True,               # only live events (default)
    closed=False,              # exclude resolved events (default)
    order="volume_24hr",       # default; also "volume", "liquidity", "end_date"
))
# -> list[PolymarketEvent]
# event.title, event.slug, event.volume, event.volume_24hr, event.liquidity
# event.markets -> tuple[PolymarketMarket, ...]
# event.primary_market() -> the live market with the most 24h volume
# market.question, market.yes_probability, market.best_bid, market.best_ask
# market.outcomes -> tuple[OutcomeQuote(name, probability, token_id), ...]
# market.probability_for("Yes"), market.token_id_for("Yes")

# Other filters: tag_slug="bitcoin" (exact tag), title_contains="...", slug="exact-slug"

# Free-text search, in Polymarket's relevance order. Results are NOT filtered
# client-side, so loosely related events can appear — read the titles.
events = pm.search_events("China invade Taiwan", limit=5, include_closed=False)

# One event by exact slug (take the slug from a list/search result)
event = pm.get_event(events[0].slug)   # -> PolymarketEvent | None

# Order book for one outcome token
book = pm.get_order_book(token_id=event.markets[0].token_id_for("Yes"))
# book.best_bid, book.best_ask, book.spread, book.bids, book.asks
```

`yes_probability` is `None` for markets whose outcomes are not Yes/No (e.g.
team names); read `market.outcomes` instead. Discount contracts with less than
roughly 100K USD of volume.

## KalshiProvider

US-regulated event contracts, organised as series → events → markets.

```python
kalshi = KalshiProvider()

# Step 1 — find the series ticker. There is no keyword search over markets.
series = kalshi.list_series(KalshiSeriesQuery(
    category="Economics",        # strongly recommended; the full catalogue is ~20 MB
    title_contains="recession",  # every word must be in the title, ticker or tags
    limit=50,
))
# -> list[KalshiSeries]; current "KX…" series first, legacy tickers last
# s.ticker ("KXRECSSNBER"), s.title, s.category, s.frequency, s.tags
# Categories: Economics, Financials, Commodities, Crypto, Politics, Elections,
#             Companies, World, Climate and Weather, Science and Technology, …

# Step 2 — list that series' open markets
markets = kalshi.list_markets(KalshiMarketQuery(series_ticker="KXFED", limit=20))
# -> list[KalshiMarket]
# m.ticker, m.event_ticker, m.title, m.status
# m.yes_bid, m.yes_ask, m.no_bid, m.no_ask, m.last_price   (0-1 probabilities)
# m.yes_probability   midpoint of a two-sided book, else last trade, else None
# m.volume, m.volume_24h, m.open_interest                  (contracts)
# m.floor_strike, m.strike_type, m.close_time

# Other filters: event_ticker="KXFED-27APR", tickers=("…", "…"), status="open"

market = kalshi.get_market(markets[0].ticker)
event = kalshi.get_event(markets[0].event_ticker)
# event.title, event.category, event.markets, event.most_active_market()

book = kalshi.get_order_book(markets[0].ticker, depth=10)
# book.best_yes_bid, book.best_yes_ask, book.yes_spread, book.midpoint
```

**Common series:** `KXFED` (Fed funds rate after each meeting) · `KXRECSSNBER`
(NBER recession) · `KXCPIYOY`, `KXCPI` (inflation) · `KXGDP` (real GDP) ·
`KXU3` (unemployment) · `KXINX` (S&P 500 daily) · `KXINXY` (S&P 500 year-end) ·
`KXNASDAQ100` · `KXWTI` (crude oil) · `KXBTC`, `KXBTCD`, `KXETH` ·
`KXPRESPERSON`, `KXPRESPARTY` (presidential election).

An unknown or retired `series_ticker` returns an empty list, not an error. A
market with no resting orders reports bid 0 / ask 1; `yes_probability` treats
that as "no price" rather than 50%.

## YahooPriceProvider

Global OHLCV history: stocks, ETFs, FX, futures, indices. **Needs `yfinance`.**

```python
yahoo = YahooPriceProvider()

history = yahoo.get_history(PriceHistoryQuery(
    symbol="GC=F",       # see symbols.md
    interval="d",        # "d" daily (default), "w" weekly, "m" monthly
    limit=30,            # most recent N bars
    # start_date="2026-01-01", end_date="2026-06-30"   # optional, YYYY-MM-DD
))
# -> PriceHistory
# history.bars -> tuple[PriceBar, ...] oldest first
# bar.date (YYYY-MM-DD), bar.open, bar.high, bar.low, bar.close, bar.volume
# history.latest, history.earliest
```

**Symbol conventions (Yahoo Finance):**
- US stocks / ETFs: `SPY`, `NVDA`, `LMT`, `HYG`
- Futures: `GC=F` (gold), `SI=F`, `CL=F`, `BZ=F`, `NG=F`, `HG=F`, `ZW=F`, `TTF=F`
- FX: `EURUSD=X`, `USDJPY=X`, `USDCNY=X`; dollar index `DX-Y.NYB`
- Indices: `^VIX`, `^MOVE`, `^GSPC`, `^TNX` (10Y yield)
- Non-US listings: `RHM.DE`, `BA.L`, `600519.SS`, `000977.SZ`
- Crypto: `BTC-USD`, `ETH-USD`

FX pairs and indices report zero volume; that is normal. During market hours
the last bar is the session in progress.

## YFinanceProvider

US equity options chains with Black-Scholes Greeks. **Needs `yfinance`.**

```python
yf = YFinanceProvider()

expirations = yf.get_expirations("SPY")
# -> OptionsExpirations: .ticker, .expirations -> tuple["YYYY-MM-DD", ...]

chain = yf.get_chain(OptionsChainQuery(
    ticker="SPY",
    expiration=expirations.expirations[4],  # omit for the nearest expiry
    risk_free_rate=0.045,                   # used for Greeks, default 4.5%
    compute_greeks=True,                    # default
))
# -> OptionsChain
# chain.ticker, chain.expiration, chain.underlying_price
# chain.calls / chain.puts -> tuple[OptionContract, ...]
#   c.strike, c.bid, c.ask, c.mid, c.last_price, c.volume, c.open_interest
#   c.implied_volatility, c.in_the_money
#   c.greeks -> OptionGreeks(delta, gamma, theta, vega) | None

chain.atm_strike              # strike nearest the underlying
chain.atm_call, chain.atm_put
chain.atm_iv                  # average of ATM call/put IV (0.22 = 22%)
chain.implied_move()          # ATM straddle / underlying price
chain.put_call_volume_ratio
chain.put_call_oi_ratio
chain.total_volume, chain.total_open_interest
chain.max_pain()              # strike that minimises total option payout

# Greeks on their own (pure stdlib)
from digital_oracle import black_scholes_greeks
g = black_scholes_greeks(S=150, K=145, T=0.1, r=0.045, sigma=0.25, option_type="call")
```

**Reading it:**
- `|put delta|` ≈ rough probability that strike finishes in the money.
- `put_call_volume_ratio > 1.5` is bearish; extremes above 3 often mark a bottom.
- `implied_move()` is the consensus range into expiry.
- `atm_iv` vs realised volatility from `YahooPriceProvider` tells you whether options are rich.
- The nearest expiry is often today: no time value and `greeks` is `None`. Pick one 2–6 weeks out.
- Outside market hours bid/ask can be 0 and IV unreliable.

## DeribitProvider

Crypto derivatives: futures term structure, option chains, order books.

```python
deribit = DeribitProvider()

# Futures term structure (contango / backwardation = risk appetite)
curve = deribit.get_futures_term_structure(DeribitFuturesCurveQuery(currency="BTC"))
# curve.points -> tuple[DeribitFutureTermPoint, ...], perpetual first
# p.instrument_name, p.expiration_label, p.mark_price, p.open_interest
# p.basis_vs_perpetual (fraction), p.annualized_basis_vs_perpetual (fraction)
# curve.perpetual()

# Option chain for one expiry
chain = deribit.get_option_chain(DeribitOptionChainQuery(
    currency="BTC",
    # expiration_label="25DEC26",   # optional; default is the nearest expiry
))
# -> DeribitOptionChain | None
# chain.expiration_label, chain.underlying_price
# chain.strikes -> tuple[DeribitOptionStrike(strike, call, put), ...]
# quote.mark_iv (percent, e.g. 85.2), quote.mark_price, quote.open_interest
# chain.atm_strike() -> strike nearest the underlying   (a method)

# Instruments and order book
instruments = deribit.list_instruments()            # default: BTC futures
book = deribit.get_order_book("BTC-PERPETUAL", depth=5)
# book.best_bid, book.best_ask, book.spread, book.mark_price, book.index_price
```

`currency` is `"BTC"` or `"ETH"`. Expiry labels look like `25DEC26`; read valid
ones from `curve.points[i].expiration_label`.

## USTreasuryProvider

US Treasury yield curves and Treasury reporting exchange rates.

```python
treasury = USTreasuryProvider()

# Latest curve. If the current year has no rows yet (early January) it falls
# back to the previous year automatically.
curve = treasury.latest_yield_curve()                              # nominal
real = treasury.latest_yield_curve(YieldCurveQuery(curve_kind="real"))
# -> YieldCurveSnapshot | None
# curve.date ("MM/DD/YYYY"), curve.points -> tuple[YieldPoint(tenor, value), ...]
# tenors: 1M 1.5M 2M 3M 4M 6M 1Y 2Y 3Y 5Y 7Y 10Y 20Y 30Y; value in percent

curve.yield_for("10Y")         # -> float | None
curve.spread("10Y", "2Y")      # percentage points; negative = inverted
breakeven_10y = curve.yield_for("10Y") - real.yield_for("10Y")

# A whole year, newest first. curve_kind: nominal | real | bill | long_term
snapshots = treasury.list_yield_curve(YieldCurveQuery(year=2025, curve_kind="nominal"))

# Quarterly Treasury reporting rates of exchange (not a live FX feed)
rates = treasury.list_exchange_rates(ExchangeRateQuery(countries=("China", "Japan"), limit=10))
# r.record_date, r.country, r.currency, r.exchange_rate
```

The real curve only has 5Y, 7Y, 10Y, 20Y and 30Y. The curve is published once
per business day after the close.

## CftcCotProvider

CFTC Commitments of Traders (disaggregated): who holds the futures.

```python
cftc = CftcCotProvider()

reports = cftc.list_reports(CftcCotQuery(commodity_name="GOLD", limit=4))
# -> list[CftcCotReport], newest first, one per report date
# r.report_date, r.market_name, r.commodity, r.open_interest
# r.mm_long, r.mm_short, r.mm_spread          Managed Money (speculators)
# r.prod_long, r.prod_short                   Producer / Merchant (commercials)
# r.swap_long, r.swap_short, r.swap_spread    Swap Dealers
# r.other_long, r.other_short, r.other_spread
# r.mm_net   = mm_long - mm_short
# r.prod_net = prod_long - prod_short
```

`commodity_name` is an uppercase substring match: `"GOLD"`, `"SILVER"`,
`"CRUDE OIL"`, `"NATURAL GAS"`, `"COPPER"`, `"WHEAT"`, `"CORN"`, `"SOYBEANS"`.

With `primary_only=True` (default) you get one report per date — the contract
with the highest open interest among all contracts of that commodity — for the
latest `limit` dates. An exact commodity match wins over a longer one
(`"NATURAL GAS"` will not return a `NATURAL GAS LIQUIDS` contract).
`primary_only=False` returns raw rows, one per contract.

Data is as of Tuesday, published Friday; a call takes around five seconds. This
dataset covers **physical commodities**. Financial futures (S&P 500, VIX,
Treasuries, currencies) live in a different CFTC report and return an empty list.

## CoinGeckoProvider

Crypto spot: prices, market cap, dominance.

```python
coingecko = CoinGeckoProvider()

prices = coingecko.get_prices(CoinGeckoPriceQuery(coin_ids=("bitcoin", "ethereum", "solana")))
# -> list[CoinGeckoPrice]
# p.coin_id, p.price_usd, p.market_cap_usd, p.volume_24h_usd, p.price_change_24h_pct

g = coingecko.get_global()
# g.total_market_cap_usd, g.total_volume_24h_usd, g.btc_dominance_pct,
# g.eth_dominance_pct, g.market_cap_change_24h_pct, g.active_cryptocurrencies

markets = coingecko.list_markets(CoinGeckoMarketQuery(per_page=10, page=1))
# m.coin_id, m.symbol, m.name, m.current_price, m.market_cap, m.market_cap_rank,
# m.total_volume, m.price_change_24h_pct, m.high_24h, m.low_24h, m.ath, m.atl
```

`coin_ids` are CoinGecko ids (`"bitcoin"`), not tickers. The free tier allows
roughly 10–30 requests a minute; HTTP 429 is retried with backoff, but don't
pack many CoinGecko calls into one `gather()`.

## EdgarProvider

SEC EDGAR: insider (Form 4) filing cadence and full-text filing search.

```python
edgar = EdgarProvider()                      # or EdgarProvider(user_email="you@example.com")

summary = edgar.get_insider_transactions(EdgarInsiderQuery(ticker="NVDA", limit=20))
# -> EdgarInsiderSummary
# summary.ticker, summary.company_name, summary.cik
# summary.total_form4_count        Form 4s among the company's recent filings
# summary.recent_form4s -> tuple[EdgarFiling, ...] newest first
# f.filing_date, f.report_date, f.accession_number, f.primary_document

hits = edgar.search_filings(EdgarSearchQuery(
    query="artificial intelligence risk",
    forms="10-K",              # optional form filter
    date_start="2026-01-01",   # optional
    date_end="2026-12-31",     # optional
    limit=10,
))
# -> list[EdgarSearchHit]
# h.entity_name, h.form_type, h.file_date, h.period_ending,
# h.file_number, h.accession_number, h.description
```

SEC requires a contact in the User-Agent. A project default is used unless you
pass `user_email=` or set `EDGAR_USER_EMAIL`. Form 4 results are filing
metadata, not parsed transactions: a cluster of filings tells you insiders are
trading, not in which direction. Share classes may be written `BRK.B` or `BRK-B`.

## BisProvider

Bank for International Settlements: policy rates and credit-to-GDP gaps.

```python
bis = BisProvider()

rates = bis.get_policy_rates(BisRateQuery(countries=("US", "CN", "JP", "GB"), start_year=2022))
# -> list[BisPolicyRate], monthly
# r.country ("US"), r.period ("2026-11"), r.rate (percent)

gaps = bis.get_credit_to_gdp(BisCreditGapQuery(countries=("US", "CN"), start_year=2015))
# -> list[BisCreditGap], quarterly
# g.country, g.period ("2026-Q2"), g.gap_pct
```

`get_credit_to_gdp` returns the **gap** — deviation of credit-to-GDP from its
long-run trend, in percentage points (US ≈ −9). Above +10 is the classic BIS
credit-bubble warning. For the raw ratio (US ≈ 142%) pass
`series=CREDIT_GAP_SERIES["ratio"]` from `digital_oracle.providers.bis`.
Country codes are ISO-2 (`"US"`, `"CN"`, `"JP"`, `"GB"`, `"KR"`, `"BR"`,
`"IN"`, `"AU"`). The euro area is `"XM"`; `"EU"` is accepted as an alias. Euro
members (`"DE"`, `"FR"`, `"IT"`) have no policy rate of their own and raise
`ProviderError` when requested alone. Updated monthly / quarterly — a
long-horizon signal.

## WorldBankProvider

World Bank indicators: GDP, inflation, trade, population.

```python
wb = WorldBankProvider()

result = wb.get_indicator(WorldBankQuery(
    indicator="NY.GDP.MKTP.KD.ZG",   # GDP growth (annual %)
    countries=("US", "CN", "JP"),
    # date_range="2015:2025"         # default: the trailing ~decade through this year
))
# -> WorldBankResult
# result.indicator_id, result.indicator_name
# result.points -> tuple[WorldBankDataPoint, ...] newest first per country
# p.country_code, p.country_name, p.date ("2025"), p.value (float | None)
```

**Common indicators:** `NY.GDP.MKTP.CD` GDP (current USD) · `NY.GDP.MKTP.KD.ZG`
GDP growth · `FP.CPI.TOTL.ZG` CPI inflation · `NE.TRD.GNFS.ZS` trade (% of GDP)
· `BN.CAB.XOKA.CD` current account · `SP.POP.TOTL` population.

Annual data that lags one to two years; the newest year is often `None`. An
unknown indicator or country raises `ProviderError`.

## FearGreedProvider

CNN Fear & Greed Index — a composite of seven market price signals, not a survey.

```python
snapshot = FearGreedProvider().get_index()
# -> FearGreedSnapshot
# snapshot.score            0-100 (below 25 extreme fear, above 75 extreme greed)
# snapshot.rating           CNN's label, lowercase as served: "extreme fear", "fear",
#                           "neutral", "greed", "extreme greed" — compare case-insensitively
# snapshot.timestamp        ISO-8601
# snapshot.previous_close, snapshot.one_week_ago, snapshot.one_month_ago, snapshot.one_year_ago
```

Components: S&P 500 momentum vs its 125-day average, 52-week highs vs lows,
market breadth, put/call ratio, junk-bond demand, VIX, and safe-haven demand
(stocks vs bonds).

## EastmoneyProvider

China A-share quotes, OHLCV, order-size fund flow and sector rotation. Keyless,
stdlib only. Pass a bare 6-digit code; the exchange is resolved for you
(`.SH` / `.SS` / `.SZ` / `.BJ` suffixes are accepted too).

```python
em = EastmoneyProvider()

quote = em.get_quote(EastmoneyQuoteQuery(symbol="600519"))
# -> EastmoneyQuote
# quote.symbol, quote.name
# quote.last, quote.prev_close, quote.open, quote.high, quote.low
# quote.change, quote.change_pct (percent)
# quote.volume_lots (1 lot = 100 shares), quote.turnover_cny, quote.turnover_rate_pct
# quote.pe_ttm, quote.pb, quote.market_cap_cny, quote.float_market_cap_cny

kline = em.get_history(EastmoneyKlineQuery(symbol="600519", period="daily", adjust="forward", limit=120))
# -> EastmoneyKline; period: daily | weekly | monthly; adjust: none | forward | backward
# bar.date, bar.open, bar.close, bar.high, bar.low, bar.volume_lots, bar.turnover_cny

flow = em.get_fund_flow(EastmoneyFundFlowQuery(symbol="600519", limit=20))
# -> EastmoneyFundFlow; one entry per trading day, net inflow in CNY (positive = buying)
# d.date
# d.main_net          institutional = extra_large + large
# d.extra_large_net, d.large_net
# d.medium_net, d.small_net     retail
# d.main_net_pct      institutional net as % of turnover

sectors = em.list_sector_fund_flow(EastmoneySectorFlowQuery(kind="industry", limit=20))
# -> list[EastmoneySectorFlow], ranked by institutional net inflow; kind: industry | concept
# s.code ("BK1036"), s.name, s.change_pct, s.main_net_cny, s.main_net_pct
```

**Why it matters.** Anyone can read a price; only order-size fund flow shows
*who* is buying. Institutions accumulating while retail sells is a different
tape from the reverse, and the two look identical on a price chart.

**Sources and limits**

- `get_quote` and `get_history` ask **Tencent first** and fall back to Eastmoney.
  Eastmoney throttles its quote hosts by source address and is unreachable from
  some networks; Tencent serves the same fields without a limit. Bars that came
  from Tencent have `turnover_cny = None` and an empty `name`.
- Fund flow and sector rotation exist only on Eastmoney. They fall back to its
  delay host (`push2delay`, ~15 minutes behind) when the realtime host throttles.
- Fund flow publishes **after the close** — an intraday question gets yesterday's tape.
- No prediction market prices mainland single names. A probability has to be
  reasoned from positioning and volatility.
- Responses are cached in-process: quotes 60 s, sectors 300 s, fund flow and
  klines 1800 s. A failing host is parked for 300 s. Override with
  `EASTMONEY_QUOTE_TTL`, `EASTMONEY_SECTOR_TTL`, `EASTMONEY_FUND_FLOW_TTL`,
  `EASTMONEY_KLINE_TTL`, `EASTMONEY_HOST_COOLDOWN` (seconds).
- Optional egress rotation: set `EASTMONEY_PROXIES` (or `DIGITAL_ORACLE_PROXIES`)
  to a comma-separated list of proxy URLs you trust. Empty by default — public
  proxy lists are unreliable and would route queries through unknown hosts.

## WebSearchProvider

DuckDuckGo search and page-text extraction, for trading data that has no
structured source (sovereign CDS, freight rates, credit spreads).

```python
web = WebSearchProvider()

result = web.search("US high yield bond spread OAS")
# -> WebSearchResult
# result.snippets -> tuple[WebSearchSnippet(title, url, snippet), ...]
# result.text()   -> readable block for the model

result = web.search(WebSearchQuery(query="Baltic Dry Index current", max_results=3))

page = web.fetch_page("https://example.com/article")
# -> WebPageContent: page.title, page.text, page.truncated
page = web.fetch_page(WebPageQuery(url="https://example.com/article", max_chars=16000))
```

Searches are serialised with a 2-second spacing and retried on CAPTCHA pages, so
many searches in one `gather()` take a few seconds each. Paywalled or
bot-protected pages raise `ProviderError`. Prefer a structured provider whenever
one exists: VIX, MOVE, the dollar index and TTF gas are all on `YahooPriceProvider`.

## gather

Run independent calls concurrently and keep partial results.

```python
result = gather({
    "curve": lambda: treasury.latest_yield_curve(),
    "gold": lambda: yahoo.get_history(PriceHistoryQuery(symbol="GC=F", limit=30)),
}, timeout_seconds=60)

result.get("curve")          # value, or re-raises that task's error
result.get_or("gold", None)  # value, or the default if the task failed
result.errors                # {label: exception}
result.ok                    # True when nothing failed
```

`timeout_seconds` bounds the whole batch: `gather` returns at the deadline and
reports unfinished tasks as `TimeoutError`. `fail_fast=True` raises
`GatherError` on the first failure. `max_workers` defaults to one thread per task.

## Errors

| Exception | Meaning |
|-----------|---------|
| `ProviderError` | The source refused, had nothing for that symbol, or every fallback failed |
| `ProviderParseError` (subclass) | The source answered in a shape the parser does not recognise |
| `HttpClientError` | Transport failure; `.status` is the HTTP code, or `None` for network errors |
| `ImportError` | `yfinance` is missing (Yahoo prices / options only) |

The shared HTTP client times out after 20 s and retries network errors and
HTTP 429 / 502 / 503 / 504 up to three times with backoff.

## Unavailable and legacy

- **`CMEFedWatchProvider`** — CME's bot protection rejects automated clients, so
  `get_probabilities()` raises `ProviderError`. Use Kalshi `KXFED` for the
  market-implied rate path.
- **`StooqProvider`** — kept for backward compatibility. It maps old Stooq-style
  symbols (`spy.us`, `xauusd`, `cl.c`) onto `YahooPriceProvider`; new code should
  call `YahooPriceProvider` directly.

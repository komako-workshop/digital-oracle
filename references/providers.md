# Provider API Reference

Every provider is keyless. Thirty-two (32 of 34) use only the Python standard
library. The two Yahoo providers are the ones that touch the `yfinance`
package: `YFinanceProvider` (options chains) needs it, and `YahooPriceProvider`
uses it when it is installed and otherwise falls back to Yahoo's keyless chart
endpoint.

```python
from digital_oracle import (
    PolymarketProvider, PolymarketEventQuery,
    KalshiProvider, KalshiMarketQuery, KalshiSeriesQuery,
    YahooPriceProvider, PriceHistoryQuery,   # yfinance optional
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
    # v1.2 — these take plain arguments, no query objects
    FredProvider, CboeProvider, NyFedProvider, FiscalDataProvider,
    HyperliquidProvider, DefiLlamaProvider, GpuSpotProvider,
    ChinaMacroProvider, FinraProvider, FedFundsFuturesProvider,
    # v2.0 — real-world prices; plain arguments too
    OpenRouterProvider, GpuCloudProvider, CryptoOiProvider, DefiYieldsProvider,
    BtcMiningProvider, SgeGoldProvider, ChinaFuturesProvider, RealAssetsProvider,
    ZillowProvider, ForecastCrowdProvider,
    snapshot, list_topics, SignalCard, make_card, series_card, format_cards_for_prompt,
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
[FRED](#fredprovider) · [Cboe](#cboeprovider) · [NY Fed](#nyfedprovider) ·
[Treasury cash & auctions](#fiscaldataprovider) ·
[Hyperliquid](#hyperliquidprovider) · [DefiLlama](#defillamaprovider) ·
[GPU spot](#gpuspotprovider) · [China macro](#chinamacroprovider) ·
[FINRA short volume](#finraprovider) · [Fed funds path](#fedfundsfuturesprovider) ·
[LLM token prices](#openrouterprovider) · [GPU cloud rates](#gpucloudprovider) ·
[Exchange open interest](#cryptooiprovider) · [DeFi lending rates](#defiyieldsprovider) ·
[Bitcoin mining](#btcminingprovider) · [Shanghai gold](#sgegoldprovider) ·
[China futures](#chinafuturesprovider) · [Real assets](#realassetsprovider) ·
[Zillow](#zillowprovider) · [Crowd forecasts](#forecastcrowdprovider) ·
[Signal cards & topic snapshots](#signal-cards-and-topic-snapshots) ·
[Running in parallel](#gather) · [Errors](#errors) ·
[Unavailable / legacy](#unavailable-and-legacy)

The ten v1.2 providers return objects that already carry `latest`-style
values, the **data date** and `delta_7d` / `delta_30d`. Quote those; do not
recompute them from the raw observations. The ten v2.0 providers read
real-world prices (compute, tokens, leverage, freight, energy, gold, rent);
several are live tables with **no history**, and say so.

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

# Probability history of one outcome token: is the market moving, and which way?
history = pm.get_price_history(event.markets[0].token_id_for("Yes"))
# -> PolymarketPriceHistory; default interval="max", fidelity=1440 (one point per day)
# history.latest_probability (0-1), history.latest_date
# history.delta_7d, history.delta_30d      change in probability (0.05 = +5 points)
# history.points, history.observations     oldest first
```

`yes_probability` is `None` for markets whose outcomes are not Yes/No (e.g.
team names); read `market.outcomes` instead. Discount contracts with less than
roughly 100K USD of volume.

`get_price_history` intervals are `1h`, `6h`, `1d`, `1w`, `1m`, `max`. Keep
`max` when the 30-day change matters: `1m` starts exactly a month back and
leaves no earlier point to compare against, so `delta_30d` comes back `None`.
A market younger than 30 days has no `delta_30d` either.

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

# list_markets() is ONE page: `limit` rows (max 1000), in Kalshi's order, not by
# date. KXFED lists ~25 strikes for each of ~9 meetings, so a small page cuts
# the nearest meeting short. For a complete answer follow the cursor:
everything = kalshi.list_all_markets(
    KalshiMarketQuery(series_ticker="KXFED"),   # `limit` is ignored: pages are always 1000 rows
    max_pages=10,                               # default; bounds the loop
)
# -> list[KalshiMarket], every open market of the series, each ticker once.
# A listing still going after max_pages raises ProviderError instead of
# returning part of the answer: narrow it with event_ticker or raise max_pages.

market = kalshi.get_market(markets[0].ticker)
event = kalshi.get_event(markets[0].event_ticker)
# event.title, event.category, event.markets, event.most_active_market()

book = kalshi.get_order_book(markets[0].ticker, depth=10)
# book.best_yes_bid, book.best_yes_ask, book.yes_spread, book.midpoint

# Daily candlesticks: the 7d / 30d trend of one market's probability
history = kalshi.get_candlesticks(markets[0].ticker, days=35)
# -> KalshiPriceHistory
# history.latest_probability (0-1), history.latest_date
# history.delta_7d, history.delta_30d, history.total_volume (contracts)
# history.candles -> tuple[KalshiCandle(date, probability, close, yes_bid, yes_ask,
#                                       volume, open_interest), ...] oldest first
```

**Common series:** `KXFED` (Fed funds rate after each meeting) · `KXRECSSNBER`
(NBER recession) · `KXCPIYOY`, `KXCPI` (inflation) · `KXGDP` (real GDP) ·
`KXU3` (unemployment) · `KXINX` (S&P 500 daily) · `KXINXY` (S&P 500 year-end) ·
`KXNASDAQ100` · `KXWTI` (crude oil) · `KXBTC`, `KXBTCD`, `KXETH` ·
`KXPRESPERSON`, `KXPRESPARTY` (presidential election).

An unknown or retired `series_ticker` returns an empty list, not an error. A
market with no resting orders reports bid 0 / ask 1; `yes_probability` treats
that as "no price" rather than 50%.

`get_candlesticks(ticker, *, series_ticker=None, days=35, period_interval=1440)`:
`period_interval` is the candle length in minutes and must be 1, 60 or 1440.
The series is taken from the ticker prefix (`KXFED-27DEC-T4.25` → `KXFED`);
pass `series_ticker=` if a market ever breaks that convention. Ask for at
least 35 days if you want `delta_30d`.

## YahooPriceProvider

Global OHLCV history: stocks, ETFs, FX, futures, indices. **`yfinance` is
optional.** With it installed the bars come from `yfinance`; without it the
provider reads Yahoo's keyless chart endpoint over plain HTTP and returns the
same `PriceHistory`. `yahoo.backend` says which one is in use (`"yfinance"` or
`"yahoo-chart"`), and `history.metadata` repeats it with a one-line note.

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

The chart fallback adjusts bars for splits and dividends from Yahoo's
`adjclose`, as `yfinance` does by default, and everything else on this page
(intervals, `limit`, `start_date` / `end_date`) behaves the same. A refusal
from Yahoo surfaces as `ProviderError`.

## YFinanceProvider

US equity options chains with Black-Scholes Greeks. **Needs `yfinance`.**

```python
yf = YFinanceProvider()

expirations = yf.get_expirations("SPY")
# -> OptionsExpirations, an object, NOT a list: index .expirations, not the result
#    expirations.expirations -> ("2026-12-11", "2026-12-18", ...)  tuple[str], nearest first
#    expirations.ticker      -> "SPY"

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
#   c.is_quoted            bid or ask above zero; when False, mid / implied_volatility / greeks are None
#   c.has_two_sided_quote  bid and ask both above zero

chain.atm_strike              # strike nearest the underlying
chain.atm_call, chain.atm_put
chain.atm_iv                  # average of ATM call/put IV (0.22 = 22%); None when the ATM is unquoted
chain.implied_move()          # ATM straddle (bid/ask midpoints) / underlying price; None when unquoted
chain.atm_quoted              # False before the US open, when Yahoo sends bid 0 / ask 0
chain.quote_warning           # None, or why atm_iv / implied_move() are None — print it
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
- Before the US open and overnight Yahoo serves contracts with bid 0 / ask 0 and
  an `impliedVolatility` that is only its solver's bracket (0.78%, 3.1%, 12.5%…).
  Those are not prices: an unquoted contract has `mid`, `implied_volatility` and
  `greeks` set to `None`, and when an ATM leg lacks a two-sided quote `atm_iv`
  and `implied_move()` are `None` too. `chain.quote_warning` then reads
  `"Options chain has zero bid/ask quotes (pre-market or illiquid); retry during
  regular US market hours"` (or names the ATM leg that is missing). Report
  options as unavailable; never quote an IV or expected move from such a chain.
  Volume, open interest, the put/call ratios and `max_pain()` stay valid.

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

CFTC Commitments of Traders: who holds the futures. Two reports — the
disaggregated one for physical commodities (`list_reports`) and Traders in
Financial Futures for index, rate, currency, VIX and bitcoin futures
(`get_financial_positioning`).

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

# Financial futures (TFF report): asset managers vs leveraged funds
pos = cftc.get_financial_positioning("ES", weeks=8)
# -> CftcFinancialPositioning; pos.reports newest first
# pos.market ("ES"), pos.contract_name ("E-MINI S&P 500"), pos.report_date
# pos.asset_mgr_net, pos.lev_money_net            contracts, long minus short
# pos.asset_mgr_net_change(), pos.lev_money_net_change()      vs one week earlier
# pos.lev_money_net_change(weeks=4)                           vs four reports earlier
# pos.latest -> CftcFinancialReport: open_interest, dealer_long/short,
#               asset_mgr_long/short, lev_money_long/short, other_long/short, dealer_net
```

`commodity_name` is an uppercase substring match: `"GOLD"`, `"SILVER"`,
`"CRUDE OIL"`, `"NATURAL GAS"`, `"COPPER"`, `"WHEAT"`, `"CORN"`, `"SOYBEANS"`.

With `primary_only=True` (default) you get one report per date — the contract
with the highest open interest among all contracts of that commodity — for the
latest `limit` dates. An exact commodity match wins over a longer one
(`"NATURAL GAS"` will not return a `NATURAL GAS LIQUIDS` contract).
`primary_only=False` returns raw rows, one per contract.

Data is as of Tuesday, published Friday; a call takes around five seconds.
`list_reports` covers **physical commodities** only — asking it for the S&P 500
or Treasuries returns an empty list. Use `get_financial_positioning` for those.

`get_financial_positioning` markets: `ES` (E-mini S&P 500), `NQ` (Nasdaq-100),
`ZN` (10Y Treasury note), `ZT` (2Y note), `DX` (dollar index), `6J` (yen),
`6E` (euro), `VX` (VIX futures), `BTC` (CME bitcoin). Common aliases (`SPX`,
`NDX`) and raw CFTC contract market codes are accepted; anything else raises
`ValueError`. Asset managers are slow, long-biased real money; leveraged funds
are the fast money that gets squeezed. The two moving in opposite directions
is the signal. Results are cached for six hours.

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

SEC EDGAR: insider (Form 4) filing cadence, parsed insider trades in dollars,
and full-text filing search.

```python
edgar = EdgarProvider()                      # or EdgarProvider(user_email="you@example.com")

summary = edgar.get_insider_transactions(EdgarInsiderQuery(ticker="NVDA", limit=20))
# -> EdgarInsiderSummary
# summary.ticker, summary.company_name, summary.cik
# summary.total_form4_count        Form 4s among the company's recent filings
# summary.recent_form4s -> tuple[EdgarFiling, ...] newest first
# f.filing_date, f.report_date, f.accession_number, f.primary_document

# The trades inside those filings: who bought or sold, how much, at what price
trades = edgar.get_form4_trades("NVDA", limit=10)     # one extra request per filing
# -> EdgarForm4Summary
# trades.total_buy_usd, trades.total_sell_usd, trades.net_usd   open-market only
# trades.open_market_buys, trades.open_market_sales             tuple[EdgarForm4Trade, ...]
# trades.planned_sale_share     share of sale dollars under 10b5-1 plans (0-1) | None
# trades.latest_filing_date, trades.filings_parsed, trades.filings_failed
# t.transaction_date, t.owner_name, t.owner_role, t.code, t.shares, t.price,
# t.value_usd, t.is_10b5_1, t.shares_owned_after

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
pass `user_email=` or set `EDGAR_USER_EMAIL`. Share classes may be written
`BRK.B` or `BRK-B`.

`get_insider_transactions` returns filing metadata only: a cluster of filings
tells you insiders are trading, not in which direction. `get_form4_trades`
answers the direction. Its dollar totals count only open-market buys (SEC code
`P`) and sales (code `S`) — grants, option exercises, tax withholding and gifts
are returned in `trades.trades` but left out of the totals. Most executive
selling is scheduled under 10b5-1 plans and says little; an open-market **buy**
is the rare, strong signal. The window is the last `limit` filings, not a
calendar period — keep `limit` modest (SEC allows 10 requests a second) and
check `filings_failed` before trusting a total.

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

## FredProvider

FRED series that are prices or flows set by money — credit spreads, breakevens,
real yields, funding rates, financial conditions — read from the keyless CSV
behind every FRED chart.

```python
fred = FredProvider()

hy = fred.get_series("BAMLH0A0HYM2")        # US high-yield OAS
# -> FredSeries
# hy.series_id, hy.title, hy.unit ("%"), hy.frequency ("daily"), hy.category, hy.note
# hy.latest_value, hy.latest_date           the newest non-missing observation
# hy.delta_7d, hy.delta_30d, hy.delta_90d   in the series' own unit (% → percentage points)
# hy.change_vs_previous                     vs the previous print (use for weekly / monthly series)
# hy.observations                           tuple[Observation(date, value), ...] oldest first
# hy.history(limit=30)

batch = fred.get_many(["T10YIE", "DFII10", "T10Y2Y"])   # parallel, one request each
# -> dict[str, FredSeries]; a series that fails is left out, not raised
catalogue = fred.list_series()                           # the whitelist, with units and notes
```

**Whitelist:** `BAMLH0A0HYM2` (high-yield OAS) · `BAMLC0A0CM` (investment-grade
OAS) · `T10YIE` (10Y breakeven) · `T5YIFR` (5y5y forward inflation) · `DFII10`
(10Y TIPS real yield) · `T10Y2Y` (10Y−2Y) · `SOFR` · `NFCI` (Chicago Fed
financial conditions, weekly) · `MORTGAGE30US` (weekly) · `GDPNOW` (Atlanta Fed
nowcast) · `SAHMREALTIME` (Sahm rule, monthly) · `DGS10`, `DGS2` · `WALCL`
(Fed total assets, USD millions, weekly).

Any other id raises `ValueError` unless you pass `allow_unlisted=True`. The
guard is deliberate: CPI, payrolls and survey series are lagging statistics,
not market pricing. `delta_7d` is `None` for monthly and quarterly series
(there is no observation a week back) — use `change_vs_previous`. `GDPNOW` is
dated by quarter start, so its date looks old while the value is current.
OAS values are in percent (3.60 = 360 bp). Daily series post with a one-day lag.

## CboeProvider

Cboe volatility and tail-risk pricing: the VIX family, put/call ratios and the
VIX futures curve.

```python
cboe = CboeProvider()

vix = cboe.get_index_history("VIX")          # also VIX9D, VIX3M, VIX6M, VIX1Y, SKEW, VVIX
# -> CboeIndexSeries
# vix.latest_value, vix.latest_date, vix.delta_7d, vix.delta_30d
# vix.source ("cboe", or "yahoo" when the fallback was used), vix.observations

term = cboe.get_vix_term_structure()
# -> CboeVixTermStructure
# term.vix, term.vix3m, term.as_of
# term.ratio (VIX / VIX3M), term.spread (VIX3M − VIX, vol points)
# term.state: "contango" (ratio < 0.98, the calm default), "backwardation" (> 1.02, stress), "flat"
# term.ratio_delta_7d, term.ratio_delta_30d

pc = cboe.get_put_call_ratios()              # most recent published session
# -> CboePutCallRatios: pc.date, pc.total, pc.index, pc.equity, pc.etp, pc.vix, pc.spx

curve = cboe.get_vx_futures()
# -> CboeVxCurve: curve.date, curve.contracts (CboeVxContract(symbol, expiration, settle), nearest first)
# curve.m1, curve.m2, curve.m2_m1_spread, curve.contango_pct, curve.state
```

Reading it: equity put/call around 0.5 is complacent, above 0.9 fearful. SKEW
near 115 is calm, above 140 means heavy crash hedging. VIX above VIX3M
(backwardation) means the market is paying more for protection now than later —
it happens in stress, rarely otherwise. Everything is end-of-day: the files
for the current session fill in after the close, and both `get_put_call_ratios`
and `get_vx_futures` walk back over weekends and holidays (`lookback_days=7`)
unless you pass an explicit `day="YYYY-MM-DD"`. If the Cboe CDN challenges the
request, index history falls back to Yahoo's chart endpoint
(`allow_yahoo_fallback=True`); check `.source` when the provenance matters.

## NyFedProvider

New York Fed Markets API: overnight reference rates and the two facilities that
show where dollar liquidity is pooling or running short.

```python
nyfed = NyFedProvider()

rates = nyfed.get_reference_rates()          # -> dict: "EFFR", "OBFR", "SOFR", "TGCR", "BGCR"
sofr = rates["SOFR"]
# -> NyFedRate
# sofr.rate (percent), sofr.date, sofr.volume_usd_bn
# sofr.percentile_1, sofr.percentile_25, sofr.percentile_75, sofr.percentile_99
# sofr.tail_spread_bp               99th percentile minus the rate: stress among the worst borrowers
# rates["EFFR"].target_from, rates["EFFR"].target_to, rates["EFFR"].spread_to_target_ceiling_bp

history = nyfed.get_rate_history("SOFR", days=45)   # -> list[NyFedRate], oldest first

rrp = nyfed.get_reverse_repo(days=45)        # ON RRP: cash parked at the Fed
srf = nyfed.get_standing_repo(days=45)       # SRF: banks borrowing from the Fed
# -> NyFedFacilityUsage
# rrp.latest_usd (US dollars), rrp.latest_date, rrp.delta_7d, rrp.delta_30d, rrp.peak_usd
# rrp.latest_rate, rrp.latest_counterparties
# rrp.daily_totals -> tuple[Observation, ...]; rrp.operations -> tuple[NyFedOperation, ...]
```

A draining ON RRP is liquidity flowing back into markets; near zero, the buffer
is gone and reserves start to bite. The SRF is normally close to zero — real
usage means private repo is stressed. SOFR printing above the top of the Fed's
target range, or a widening `tail_spread_bp`, is the same story in price form.
Amounts are US dollars (not millions). Rates publish the morning after the
date they describe; facility results publish the same day.
Answers are cached for ten minutes once they have parsed; a malformed or empty
answer raises `ProviderParseError` and is never cached.

## FiscalDataProvider

US Treasury cash and auction demand: the Treasury General Account balance from
the Daily Treasury Statement, and note / bond auction results from
TreasuryDirect.

```python
fiscal = FiscalDataProvider()

tga = fiscal.get_tga_balance(days=60)
# -> TgaBalance
# tga.balance_usd (US dollars), tga.as_of
# tga.delta_1d, tga.delta_7d, tga.delta_30d
# tga.observations -> tuple[Observation, ...] oldest first

demand = fiscal.get_auction_demand("10Y")    # also "2Y", "3Y", "5Y", "7Y", "20Y", "30Y"
# -> TreasuryAuctionDemand; demand.auctions newest first
# demand.latest, demand.previous -> TreasuryAuction
# demand.bid_to_cover_change, demand.high_yield_change, demand.average_bid_to_cover
# a.auction_date, a.term, a.original_term, a.high_yield (percent), a.bid_to_cover
# a.offering_amount_usd, a.is_reopening
# a.indirect_share, a.direct_share, a.dealer_share      fractions (0-1) of the competitive award

auctions = fiscal.list_auctions(term="30Y", limit=5)    # kinds=("Note", "Bond") by default
```

Cash piling up in the TGA is liquidity drained from the banking system; a
falling TGA releases it. A sliding bid-to-cover, or a rising dealer share
(dealers take what nobody else wanted), means weaker demand for US duration.
The Daily Treasury Statement lags one to two business days. `term` matches the
*original* term, so a "9-Year 11-Month" reopening counts as a 10-year auction.
`kinds` also accepts `"TIPS"`, `"FRN"` and `"Bill"`. Auction results come from
TreasuryDirect rather than FiscalData's own auction dataset, which lags by days.
Parsed answers are cached for thirty minutes; an error body or a list with no
auction in it raises `ProviderParseError` and is never cached.

## HyperliquidProvider

Hyperliquid: next funding rates on Binance, Bybit and Hyperliquid in one call,
and perpetuals that trade around the clock — crypto, plus US stocks and
commodities on the `xyz` builder exchange.

```python
hl = HyperliquidProvider()

fundings = hl.get_predicted_fundings(("BTC", "ETH", "SOL"))
# -> list[FundingComparison]
# f.coin, f.venues -> tuple[VenueFunding, ...]      venue: "Binance" | "Bybit" | "Hyperliquid"
# f.average_annualized_pct, f.max_spread_annualized_pct
# f.venue("Binance").annualized_pct, .funding_rate, .interval_hours, .next_funding_time

nvda = hl.get_asset("NVDA")                  # a bare stock name resolves to "xyz:NVDA"
# -> HyperliquidAsset
# nvda.name, nvda.dex, nvda.mark_price, nvda.oracle_price, nvda.prev_day_price
# nvda.change_24h_pct, nvda.funding_annualized_pct, nvda.premium
# nvda.open_interest (units), nvda.open_interest_usd, nvda.day_notional_volume_usd, nvda.max_leverage

several = hl.get_assets(["BTC", "NVDA", "GOLD"])     # unknown names are skipped
stocks = hl.list_assets("xyz")                       # "" = crypto perps, "xyz" = stocks / commodities
```

Positive funding means longs pay shorts: leveraged demand to be long. Funding
intervals differ by venue (hourly on Hyperliquid, usually 8 h on Binance and
Bybit), so compare `annualized_pct`, never the raw `funding_rate`. Binance and Bybit
geo-block many networks; this endpoint is how their funding is read from
anywhere. Stock perps are useful on weekends and overnight, when the cash
market is shut — but they are small, so check `open_interest_usd` before
leaning on the price. Everything is a live value; there is no history, so
there are no 7d / 30d changes.

## DefiLlamaProvider

DefiLlama: stablecoin supply (dollars entering or leaving crypto) and DeFi
total value locked.

```python
llama = DefiLlamaProvider()

supply = llama.get_stablecoin_supply()
# -> StablecoinSupply
# supply.total_usd, supply.as_of
# supply.delta_1d, supply.delta_7d, supply.delta_30d      net mint (+) or burn (−), US dollars
# supply.pct_7d, supply.pct_30d
# supply.top_assets -> tuple[StablecoinAsset(symbol, name, peg_type, circulating_usd,
#                                            delta_1d, delta_7d, delta_30d), ...]
# supply.asset("USDT")

tvl = llama.get_chain_tvl()                  # all chains; or get_chain_tvl("Ethereum")
# -> ChainTvl: tvl.tvl_usd, tvl.as_of, tvl.delta_7d, tvl.delta_30d, tvl.pct_7d, tvl.pct_30d

chains = llama.list_chains(limit=10)         # -> list[ChainTvlRow(name, tvl_usd, token_symbol)]
```

A stablecoin is minted when fiat comes in and burned when it leaves, so net
mint over 7 and 30 days is new buying power arriving and net burn is capital
going home. TVL moves with token prices as well as with flows — a falling TVL
in a falling market is mostly price. `get_stablecoin_supply(include_assets=False)`
skips the per-coin breakdown and its ~600 KB download; if that second request
fails, `top_assets` is simply empty.

## GpuSpotProvider

Live GPU rental asks on Vast.ai and Akash: the spot price of AI compute.

```python
gpu = GpuSpotProvider()

snap = gpu.get_spot_prices(("H100", "A100", "RTX 4090"))     # both venues, in parallel
# -> GpuSpotSnapshot
# snap.quotes -> tuple[GpuSpotQuote, ...]; snap.errors -> ((label, message), ...); snap.caveat
h100 = snap.quote("H100", "vast")
# -> GpuSpotQuote | None
# h100.median (USD per GPU-hour), h100.p25, h100.p75, h100.low, h100.high
# h100.n            offers (Vast.ai) or listed GPUs (Akash) behind the quote
# h100.is_thin      True when n < 10
# h100.venue ("vast.ai" | "akash"), h100.as_of (fetch time, UTC), h100.note

one = gpu.get_vast_quote("H200")             # a single venue; also get_akash_quote("H200")
```

Models: `H100`, `H200`, `A100`, `RTX 4090`, `RTX 5090`.

**Read `n` before the price.** This is a thin spot market: a few dozen listed
machines set each quote, hyperscaler contract pricing is not in it, and one
host repricing can move the median. Judge the level against `n` and the trend
over weeks, not hours. Vast.ai quotes use verified hosts only unless you
construct `GpuSpotProvider(include_unverified=True)`. Akash publishes min /
median / max, so `p25` and `p75` are `None` there, and `n_available` is the
number of GPUs currently free. The two venues are different products
(peer-to-peer hosts vs a decentralised cloud); expect a persistent gap. Quotes
are live asks with no history, so there is no 7d / 30d change.

## ChinaMacroProvider

What China's own markets price: government bond yields, the yuan, onshore
commodity futures and equity leverage. Sources are ChinaMoney (CFETS), Sina,
Eastmoney and, for the offshore yuan, Yahoo's chart endpoint.

```python
china = ChinaMacroProvider()

bonds = china.get_bond_yields()
# -> ChinaBondYields
# bonds.yield_10y, bonds.yield_1y (percent), bonds.as_of
# bonds.delta_7d, bonds.delta_30d (10Y, percentage points), bonds.slope_10y_1y
# bonds.ten_year, bonds.one_year -> tuple[Observation, ...] oldest first

fixing = china.get_cny_fixing()              # PBoC daily USD/CNY central parity
# -> CnyFixing: fixing.usd_cny, fixing.as_of, fixing.delta_7d, fixing.delta_30d

spread = china.get_cnh_spread()              # offshore vs onshore spot
# -> CnhCnySpread: spread.usd_cnh, spread.usd_cny, spread.spread, spread.spread_pips

futures = china.get_futures(("I0", "RB0"))   # iron ore, rebar (continuous contracts)
# -> list[ChinaFuturesQuote]
# q.code, q.name, q.unit ("CNY/t"), q.last, q.prev_settle, q.change_pct
# q.open_interest, q.volume, q.date, q.time

margin = china.get_margin_balance()          # A-share margin financing
# -> ChinaMarginBalance: margin.balance_cny, margin.as_of, margin.delta_7d, margin.delta_30d,
#    margin.share_of_float_pct, margin.net_buy_cny

flows = china.get_stock_connect()
# -> StockConnectFlow: flows.southbound_net_cny, flows.northbound_net_cny (None — see below)

everything = china.get_snapshot()            # all of the above in parallel
# -> ChinaMacroSnapshot: .bond_yields, .fixing, .cnh_spread, .futures, .margin,
#    .stock_connect, .errors (dict of whatever failed), .future("I0")
```

Futures codes: `I0` iron ore, `RB0` rebar, `HC0` hot-rolled coil, `CU0` copper,
`AU0` gold, `SC0` crude oil, `JM0` coking coal, `M0` soybean meal.

Reading it: a positive `spread` (USD/CNH above USD/CNY) means the offshore yuan
is weaker than the onshore one — capital wants out. A falling 10Y yield is the
bond market pricing weak growth and more easing. Iron ore and rebar are the
real-time price of Chinese construction demand.

Gotchas:

- **ChinaMoney serves about one month of yield history**, however wide a range
  is requested. `delta_30d` therefore uses the oldest row available when the
  window is 25–30 days long, and is `None` when it is shorter.
- **Northbound Stock Connect net buying is no longer disclosed.**
  `northbound_net_cny` is `None`; do not read that as zero. Southbound is live.
- The mainland hosts answer worldwide but are slower and flakier from outside
  China. Each call is independent, and `get_snapshot()` returns partial results
  with the failures listed in `.errors` instead of raising.
- Margin balance publishes after the close for the previous session.

## FinraProvider

FINRA Reg SHO daily short-sale volume: how much of a ticker's off-exchange
volume was sold short.

```python
finra = FinraProvider()

sv = finra.get_short_volume("NVDA")          # most recent published session
# -> FinraShortVolume
# sv.symbol, sv.date
# sv.short_volume, sv.short_exempt_volume, sv.total_volume     shares
# sv.short_ratio (0-1), sv.short_ratio_pct (0-100)

week = finra.get_short_volume_history("NVDA", days=5)    # -> list, newest first
many = finra.get_many(["NVDA", "AMD", "TSLA"])           # -> dict[str, FinraShortVolume], one file
```

**This is not short interest.** Short interest is the outstanding short
position, published twice a month; this is one day's flow. A ratio around
40–50% is normal, because market makers sell short to fill ordinary buy
orders. Compare a ticker with its own recent sessions, not with a fixed level.
The file covers off-exchange (FINRA-reported) volume only, not the whole
market. It publishes in the evening; before that — and on weekends and
holidays — the provider walks back to the last published session
(`lookback_days=7`). Each session is one ~550 KB download (cached for 12
hours), so keep `days` small.

## FedFundsFuturesProvider

The market-implied Fed path from CBOT 30-day fed funds futures. This is the
working replacement for `CMEFedWatchProvider`: FedWatch is arithmetic on these
same public prices.

```python
ff = FedFundsFuturesProvider()

effr = NyFedProvider().get_reference_rates()["EFFR"].rate
path = ff.get_fed_rate_path(months=14, current_effr=effr)
# -> FedRatePath
# path.anchor_rate, path.anchor_source ("effr" | "front_month"), path.as_of
# path.points -> tuple[FedRatePathPoint, ...], one per listed contract month
# p.month ("2027-03"), p.symbol ("ZQH27.CBT"), p.price, p.implied_rate (100 − price)
# p.delta_7d_bp, p.delta_30d_bp                 how that month repriced
# path.change_bp(p)                             implied rate minus the anchor, in bp
# path.moves_priced(p)                          the same in 25 bp steps (negative = cuts)
# path.point_for("2027-06"), path.point_at(6)   by month, or N months ahead
# path.terminal, path.trough, path.peak, path.total_change_bp
```

`from digital_oracle import get_fed_rate_path` is the same call without
constructing the provider.

**The implied rate is a monthly average, not a meeting outcome.** Each contract
settles at 100 minus the *average* effective fed funds rate for its month, so a
month containing a meeting blends the rate before and after it. The provider
reports that raw number and does **not** split it into per-meeting
probabilities — that needs the FOMC calendar and an assumption about the
intra-month step. For a per-meeting distribution use Kalshi `KXFED`; use this
for the level and the total easing or tightening priced. Pass `current_effr`
(the NY Fed EFFR print) so "cuts priced" is measured from today's rate;
without it the anchor is the front-month contract, which already blends the
days of the month that have happened. Contracts that are not listed yet are
skipped and named in `path.skipped_symbols`. Prices come from Yahoo's chart
endpoint over plain HTTP — no `yfinance` needed.

## OpenRouterProvider

The list price of intelligence: what a model vendor charges per million tokens.

```python
tokens = OpenRouterProvider()

snap = tokens.get_token_prices()                 # the 5 newest priced text models of each frontier lab
# -> TokenPriceSnapshot
# snap.models -> tuple[TokenPrice, ...]; snap.families -> ("GPT", "Claude", "Gemini", …)
# snap.median_input, snap.median_output, snap.median_blended      USD per 1M tokens
# snap.cheapest, snap.priciest -> TokenPrice | None
# snap.flagships -> each lab's priciest recent model; snap.flagship_median_blended
# snap.by_family("Claude"), snap.catalog_size, snap.priced_count, snap.as_of, snap.caveat
# m.model_id ("anthropic/claude-opus-5.5"), m.family, m.input_usd_per_mtok, m.output_usd_per_mtok,
# m.blended_usd_per_mtok (3 input tokens per output token), m.created (ISO date), m.context_length

narrow = tokens.get_token_prices(("GPT", "Claude"), per_family=3)
everything = tokens.list_models()                # every priced text model, newest first
claude = tokens.list_models("Claude")
```

Labs: `GPT`, `Claude`, `Gemini`, `DeepSeek`, `Llama`, `Grok`, `Mistral`, `Qwen`
(`FRONTIER_FAMILIES`); any other label raises `ValueError`.

**List prices, no history.** Enterprise discounts, batch tiers and prompt
caching are not in the catalogue, and it is a live table: a card built from it
is a level, never a trend. Compare two fetches weeks apart. Aliases
(`…-latest`), tier variants (`…:free`), free routes, safety classifiers,
embedding models and image / audio generators are skipped on purpose. `as_of`
is the fetch time.

## GpuCloudProvider

On-demand GPU rental list prices across dozens of clouds (UnitedCompute): the
rate card, to set against the spot marketplaces of `GpuSpotProvider`.

```python
clouds = GpuCloudProvider()

snap = clouds.get_quotes(("H100", "H200", "B200"))       # in parallel
# -> GpuCloudSnapshot
# snap.quotes -> tuple[GpuCloudQuote, ...]; snap.errors -> ((model, message), ...); snap.caveat
h100 = snap.quote("H100")
# -> GpuCloudQuote | None
# h100.median, h100.low, h100.high, h100.p25, h100.p75      USD per GPU-hour, on-demand, in stock
# h100.n (offers), h100.providers (distinct clouds), h100.cheapest_provider
# h100.datacenter_median, h100.community_low, h100.spread_pct (median over cheapest, %)
# h100.is_thin        True under 5 clouds
# h100.as_of          the feed's own updated_at; h100.feed_stale is the feed's own flag
# h100.gpu_id ("h100-sxm-80gb"), h100.gpu_name, h100.vram_gb, h100.offers

one = clouds.get_quote("B200")                   # raises ProviderError when nothing is in stock
index = clouds.list_gpus()                       # -> list[GpuCloudSummary]: every model the feed tracks
```

Models: `H100`, `H200`, `B200`, `A100`, `RTX 4090`, `RTX 5090` map to the SXM /
desktop builds in `CLOUD_GPU_IDS`; any other string is passed through as a
literal feed id (`"l40s-48gb"`).

**List prices, one row per provider and tier.** Not volume-weighted; reserved
and enterprise pricing is absent; no history, so there is no 7d / 30d change.
Always report `n` and the cloud count beside the price.

## CryptoOiProvider

Perpetual open interest and funding, summed over OKX, Bybit and Binance.

```python
oi = CryptoOiProvider()

btc = oi.get_open_interest("BTC")
# -> AggregatedOpenInterest
# btc.total_open_interest (coins), btc.total_open_interest_usd
# btc.weighted_funding_annualized_pct      OI-weighted across the venues that answered
# btc.venues -> tuple[VenueOpenInterest, ...]; btc.venue("OKX") -> VenueOpenInterest | None
# btc.failures -> tuple[VenueFailure, ...]; btc.is_partial; btc.venue_names
# btc.coverage_note    "Binance geo-blocked (451), aggregated OKX+Bybit"
# v.venue, v.symbol, v.open_interest, v.open_interest_usd, v.mark_price,
# v.funding_rate, v.funding_interval_hours, v.funding_annualized_pct, v.as_of

many = oi.get_many(("BTC", "ETH", "SOL"))         # -> {coin: AggregatedOpenInterest}
okx = oi.get_venue("OKX", "BTC")                  # one venue; raises whatever that venue threw
```

**No network reaches all three exchanges.** Measured 2026-12-16: a US address
gets HTTP 451 from Binance and HTTP 403 from Bybit; a Philippine line cannot
reach OKX or Bybit at all. A venue that fails is left out, named in `failures`
and in `coverage_note`, and not asked again for five minutes. `get_open_interest`
raises `ProviderError` only when no venue answers. A total over two venues is
not comparable with a total over three: quote `coverage_note` with the number.
Live quotes with no history, so there is no 7d / 30d change.

## DefiYieldsProvider

What a dollar earns lent on-chain: the stablecoin supply rate in Aave v3 and
Compound v3 (DefiLlama yields).

```python
defi = DefiYieldsProvider()

rates = defi.get_stablecoin_lending_rates()      # Ethereum, aave-v3 + compound-v3, USDC + USDT
# -> StablecoinLendingRates
# rates.weighted_apy                 deposit-weighted base supply APY, percent
# rates.weighted_change_7d, rates.weighted_change_30d      percentage points (None unless every pool has one)
# rates.total_tvl_usd, rates.chain, rates.as_of (fetch time)
# rates.pools -> tuple[LendingPool, ...], largest first; rates.pool("aave-v3", "USDC")
# p.project, p.symbol, p.tvl_usd, p.apy_base, p.apy_reward,
# p.apy_change_1d, p.apy_change_7d, p.apy_change_30d, p.apy_mean_30d, p.label

other = defi.get_stablecoin_lending_rates(projects=("aave-v3",), symbols=("USDC",), chain="Arbitrum")
```

For a treasury review, distinguish outstanding supply from the liquidity in the
reserve. This optional call reads [Bitpont](https://www.bitpont.com/api/v1/read/aave.reserve?network=base)
only when requested. It sends a network name and caches each result for 60 seconds.

```python
reserve = defi.get_aave_usdc_reserve(network="base")  # or "ethereum"
print(reserve.block, reserve.block_timestamp_ms, reserve.supply_apy_pct)
print(reserve.liquidity_usdc, reserve.total_supply_usdc)
```

Check the block time and the paused and frozen flags before interpreting the
snapshot. Pool liquidity does not establish how much a particular account can
withdraw. The supply APY is already a percentage. It never enters the
DefiLlama weighted rate.

`apy_base` is the organic rate paid by borrowers; token incentives
(`apy_reward`) are reported separately and never added. A project lists
several pools per coin (Aave's Prime and Horizon markets): the main market is
the unlabelled pool with the most deposits, and the others are ignored. The
changes are DefiLlama's own. No matching market raises `ProviderError`, never
a zero rate.

## BtcMiningProvider

Bitcoin's physical layer, from mempool.space.

```python
mining = BtcMiningProvider()

snap = mining.get_snapshot()                     # all three in parallel
# -> BtcMiningSnapshot: snap.hashrate, snap.difficulty, snap.fees (each may be None), snap.errors

rate = mining.get_hashrate()                     # window "3m" (also "1m", "6m", "1y", "2y", "3y")
# -> BtcHashrate
# rate.latest_ehs, rate.as_of            7-day average, EH/s
# rate.delta_7d, rate.delta_30d, rate.pct_7d, rate.pct_30d
# rate.observations (7-day average), rate.daily (raw daily estimates), rate.current_ehs

adj = mining.get_difficulty_adjustment()
# -> BtcDifficultyAdjustment
# adj.change_pct (expected at the next retarget), adj.remaining_blocks, adj.progress_pct,
# adj.estimated_retarget_date, adj.previous_change_pct, adj.avg_block_seconds, adj.as_of

fees = mining.get_fees()
# -> BtcFees: fees.fastest, fees.half_hour, fees.hour, fees.economy, fees.minimum (sat/vB)
# fees.is_empty_mempool      True when the next block costs no more than the relay floor
```

Daily hashrate is an estimate from block times and jumps 10% from one day to
the next, so the headline series is a 7-day average. `"1m"` holds 30 daily
points, one short of a 30-day change, hence the three-month default. The
difficulty change is a live forecast until the retarget happens.

## SgeGoldProvider

Shanghai gold and its premium over the world price.

```python
sge = SgeGoldProvider()

quote = sge.get_quote()
# -> SgeGoldQuote
# quote.last (CNY per gram), quote.open, quote.high, quote.low, quote.prev_close, quote.change_pct
# quote.volume_kg, quote.as_of (trade date in Beijing), quote.traded_at (UTC)

premium = sge.get_premium()
# -> ShanghaiGoldPremium
# premium.premium_usd        Shanghai minus COMEX, USD per troy ounce (positive = China pays more)
# premium.premium_pct        the same in percent of the COMEX price
# premium.sge_usd_per_oz, premium.comex_usd_per_oz, premium.usd_cny, premium.sge, premium.as_of
# premium.leg_gap_seconds, premium.is_time_matched
```

`premium = Au99.99 × 31.1034768 / USDCNY − COMEX`, from Eastmoney `118.AU9999`
and Yahoo `GC=F` and `CNY=X`. **The legs are matched in time**: the Shanghai
exchange shuts between sessions while COMEX trades almost around the clock, so
the international legs are read from 15-minute bars at the moment of the last
Shanghai trade. `is_time_matched` is false when no bar lies within 30 minutes
(`leg_gap_seconds` says how far); treat the premium as indicative then. The
comparison is against front-month futures, not London spot, and the onshore
yuan: the premium an importer faces. Live quote, no history. Yahoo's futures
feed runs about ten minutes behind, so in a fast market the premium carries
several dollars of noise: read anything inside roughly ±0.3% as parity.

## ChinaFuturesProvider

Main-contract China commodity futures (Eastmoney): prices no Western exchange
quotes.

```python
cn = ChinaFuturesProvider()

board = cn.get_quotes(("EC", "LC", "LH", "RB"))  # in parallel
# -> ChinaFuturesBoard
# board.quotes -> tuple[MainContractQuote, ...]; board.errors -> {code: why it was dropped}
ec = board.quote("EC")
# -> MainContractQuote | None
# ec.last, ec.unit ("pts"), ec.change_pct (vs the previous settlement), ec.prev_settle, ec.prev_close
# ec.open, ec.high, ec.low, ec.volume, ec.turnover_cny
# ec.open_interest, ec.open_interest_change
# ec.as_of (trade date in Beijing), ec.traded_at (UTC), ec.name, ec.local_name, ec.exchange, ec.prices

rebar = cn.get_quote("RB")                       # one product; raises when it has no price or volume
```

| Code | Product | Exchange | Unit |
|------|---------|----------|------|
| `EC` | Container freight index, Europe line | INE | index points |
| `LC` | Lithium carbonate | GFEX | CNY/t |
| `LH` | Live hogs | DCE | CNY/t |
| `RB` | Rebar | SHFE | CNY/t |
| `HC` | Hot-rolled coil | SHFE | CNY/t |
| `I` | Iron ore | DCE | CNY/t |
| `JM` | Coking coal | DCE | CNY/t |
| `CU` | Copper | SHFE | CNY/t |
| `SC` | Crude oil | INE | CNY/bbl |

Each product is read through its main-continuous alias (`142.ecm`, `113.rbm`,
the table is `CHINA_MAIN_CONTRACTS`), which Eastmoney rolls to the most-traded
month: no dated contract code is stored anywhere. **The quote is its own
test**: a product that answers with no price, or no volume in its latest
session, is dropped into `errors` and never returned as a number. That
includes the half hour before the 09:00 Beijing open, when Eastmoney blanks
every product that has no night session (`EC`, `LC`, `LH`). An unknown code
raises `ValueError`. Live quotes, no history from this endpoint.

## RealAssetsProvider

Five real-asset and tail-risk series from Yahoo's chart endpoint, with units.

```python
real = RealAssetsProvider()

ttf = real.get_series("TTF=F")                   # or the short key: "ttf"
# -> RealAssetSeries
# ttf.latest_value, ttf.unit ("EUR/MWh"), ttf.as_of, ttf.title
# ttf.delta_7d, ttf.delta_30d, ttf.pct_7d, ttf.pct_30d
# ttf.observations (three months of daily closes), ttf.price (live quote), ttf.currency, ttf.info.note

many = real.get_many(("TTF=F", "BDRY", "SRUUF", "^SKEW"))     # -> {symbol: RealAssetSeries}
```

| Symbol | Key | What it is | Unit |
|--------|-----|------------|------|
| `TTF=F` | `ttf` | Dutch TTF natural gas, front month | EUR/MWh |
| `BDRY` | `dry_bulk` | Dry bulk freight futures ETF | USD |
| `SRUUF` | `uranium` | Sprott Physical Uranium Trust (OTC, USD) | USD |
| `U-UN.TO` | `uranium_cad` | The same trust on Toronto | CAD |
| `^SKEW` | `skew` | CBOE SKEW index | points |

A whitelist (`REAL_ASSET_SYMBOLS`) on purpose: every entry carries its unit
and its trap. Any other ticker raises `ValueError`; use `yahoo_signal()` for
it. No `yfinance` needed.

## ZillowProvider

Zillow's national rent and home-value indexes.

```python
zillow = ZillowProvider()

rent = zillow.get_rent_index()                   # ZORI: typical asking rent
# -> ZillowSeries
# rent.latest_value (USD), rent.as_of (month end), rent.mom_pct, rent.yoy_pct
# rent.yoy_change_1m         this month's year-over-year rate minus last month's, in points
# rent.observations, rent.yoy_series, rent.region ("United States"), rent.metric.seasonally_adjusted

homes = zillow.get_home_value_index()            # ZHVI: typical home value, seasonally adjusted
same = zillow.get_series("zhvi")
```

The files are several megabytes of metro rows; the national row is the first
one, so the provider asks for the first 96 KB with an HTTP `Range` request and
falls back to the whole file only if the row is not in it. Monthly, published
mid-month for the month before: a 3 to 7 week old reading is current. ZORI is
**not** seasonally adjusted, so its month-over-month rate carries the season;
read the year-over-year rate.

## ForecastCrowdProvider

Crowd forecasts from Manifold and Metaculus: a second opinion on an event,
never a price.

```python
crowd = ForecastCrowdProvider()

result = crowd.search("US recession", limit=5)   # both communities, in parallel
# -> CrowdForecastResult
# result.forecasts -> tuple[CrowdForecast, ...]; result.errors -> {source: message}
# result.priced      open binary questions with a probability, most forecasters first
# result.unpriced    open questions with no published probability
# result.from_source("manifold")
# f.source, f.title, f.url, f.probability (0-1 or None), f.forecasters, f.volume (mana),
# f.close_date, f.updated_at, f.resolved, f.kind, f.is_binary, f.is_thin (under 20 forecasters)

markets = crowd.search_manifold("US recession")
questions = crowd.search_metaculus("US recession")
```

**Manifold is play money (mana); Metaculus is reputation.** Neither is a
real-money price: set them against Polymarket or Kalshi, never in their place.
**Metaculus withholds its community prediction from anonymous API clients**:
the questions come back with `probability` `None`. That means "not published
here", not zero; the provider never invents the number, and
`crowd_forecast_signal` lists those questions in `output.notes` instead of
making a card. A multiple-choice or numeric question has no single
probability either. Search results are unfiltered: read the title and the
close date before comparing with a contract.

## Signal cards and topic snapshots

Numbers reach the model already computed. A `SignalCard` is one signal with
its value, data date, staleness, 7d / 30d change and direction; `snapshot()`
returns a list of them for a preset question.

```python
result = snapshot("fed_rates")               # also: recession, gold, btc_crypto, ai_bubble, china_macro,
                                             #       us_equities, geopolitics, energy_shipping
# -> SnapshotResult
# result.cards, result.derived_cards -> list[SignalCard]
# result.errors -> {signal label: message}     report these; never fill them in
# result.stale_cards, result.card("card_id"), result.notes, result.elapsed_seconds
print(result.to_prompt())                    # card lines only; to_markdown() / to_dict() also exist

topics = list_topics()                       # -> list[Topic]: t.id, t.title, t.question, t.description

# Building cards yourself
card = make_card("us10y", "US Treasury", "US 10Y yield", 4.997, "%", "2026-12-08",
                 delta_7d=-0.001, delta_30d=0.21)
# card.direction == "flat"       a 0.001-point move is inside the deadband, never "falling"
# card.stale, card.as_of, card.summary_line, card.to_dict()

hy = FredProvider().get_series("BAMLH0A0HYM2")
card = series_card("hy_oas", "FRED BAMLH0A0HYM2", hy.title, hy.observations, hy.unit)
print(format_cards_for_prompt([card]))
```

### Signal factories

`snapshot()` is built from factories in `digital_oracle.signals`. Use them
directly to assemble your own deck: each factory returns a callable that takes
a `SignalSources` and gives back a `SignalOutput` (`.cards`, `.series`, `.notes`).

```python
from digital_oracle import SignalSources, cards, format_cards_for_prompt, gather
from digital_oracle import signals as sig

sources = SignalSources()                    # builds each provider once and shares its cache
picks = {
    "fed_path": sig.fed_path_signal(),
    "credit": sig.fred_signal("BAMLH0A0HYM2"),
    "tga": sig.tga_signal(),
    "rrp": sig.nyfed_liquidity_signal(),
    "fed_assets": sig.fred_signal("WALCL", card=False),     # an input series only, no card
}
result = gather({label: (lambda fn=fn: fn(sources)) for label, fn in picks.items()}, timeout_seconds=75)

deck = [card for output in result.results.values() for card in output.cards]
series = {key: obs for output in result.results.values() for key, obs in output.series.items()}
liquidity = cards.net_liquidity_card(
    series.get("treasury:tga", ()), series.get("nyfed:rrp", ()), series.get("fred:WALCL")
)
print(format_cards_for_prompt(deck + ([liquidity] if liquidity else [])))
# result.errors -> {label: exception} for whatever did not arrive
```

| Factory | Cards it returns | Series it stores |
|---------|------------------|------------------|
| `fred_signal(series_id, *, card=True)` | One whitelisted FRED series | `fred:<ID>` |
| `yahoo_signal(symbol, title, *, unit="USD", card=True, note="")` | Daily closes of any Yahoo symbol, over plain HTTP (no `yfinance`) | `yahoo:<SYMBOL>` |
| `fed_path_signal(*, horizons=(3, 6, 12))` | Implied Fed funds rate 3, 6 and 12 months out, anchored to EFFR | — |
| `nyfed_liquidity_signal()` | ON RRP, SRF, EFFR, SOFR | `nyfed:rrp`, `nyfed:effr` |
| `tga_signal()` | Treasury General Account balance | `treasury:tga` |
| `auction_signal(term)` | Bid-to-cover of the latest auction of `term` (`"2Y"`, `"10Y"`, `"30Y"`) | — |
| `cboe_volatility_signal(*, indexes=("VIX", "SKEW", "VVIX"))` | One card per index | `cboe:<INDEX>`, always including `cboe:VIX` and `cboe:VIX3M` |
| `cboe_put_call_signal()` | Equity put/call ratio (one session, no trend) | — |
| `cboe_vx_futures_signal()` | VIX futures M2 over M1, in percent | — |
| `cftc_tff_signal(market)` | Leveraged-funds net position in a financial future (`"ES"`, `"NQ"`, `"ZT"`, `"DX"`, …) | — |
| `cftc_cot_signal(commodity)` | Managed-money net position in a commodity (`"GOLD"`, `"CRUDE OIL"`) | — |
| `finra_short_signal(ticker)` | Short-sale volume ratio of one US ticker | — |
| `form4_signal(ticker, *, filings=10)` | Insider open-market net dollars over the last `filings` Form 4s | — |
| `fear_greed_signal()` | CNN Fear & Greed index | — |
| `polymarket_signal(query, *, label=None, max_markets=1)` | The most-traded open contract(s) matching `query`, with the 7d / 30d probability change | — |
| `kalshi_signal(series_ticker, *, label, event_ticker=None, prefer="nearest")` | The most-traded undecided strike of the nearest open event of a Kalshi series, with the 7d / 30d probability change | — |
| `hyperliquid_funding_signal(coins=("BTC", "ETH", "SOL"))` | Cross-venue average funding per coin (live, no trend) | — |
| `hyperliquid_perp_signal(name, *, title=None)` | Mark price of one perpetual (`"BTC"`, `"NVDA"`, `"GOLD"`) | — |
| `stablecoin_signal()` | Total USD stablecoin supply with net mint / burn | — |
| `defi_tvl_signal(chain=None)` | DeFi TVL, all chains or one | — |
| `gpu_spot_signal(models=("H100", "A100", "RTX 4090"))` | Median rental ask per model and venue (live, no trend) | — |
| `china_macro_signal()` | CGB 10Y, yuan fixing, CNH−CNY spread, iron ore, rebar, margin balance | `china:cgb10y` |
| `token_price_signal(*, per_family=5)` | Frontier LLM list price per 1M tokens: median, cheapest and flagship-tier blended price (live, no trend); one note per lab | — |
| `gpu_cloud_signal(models=("H100", "H200", "B200"), *, floor=True)` | Multi-cloud on-demand price per model: the median cloud and, with `floor`, the cheapest (live, no trend) | — |
| `crypto_oi_signal(coins=("BTC", "ETH", "SOL"))` | Per coin: perp open interest in USD and OI-weighted funding over OKX, Bybit and Binance; the venue coverage is in every card's context and in a note | — |
| `defi_yield_signal()` | Deposit-weighted Aave v3 + Compound v3 stablecoin supply APY, plus one card per pool, with DefiLlama's 7d / 30d change | `defi:stable_apy` |
| `btc_mining_signal()` | Bitcoin hashrate (7-day average), the expected next difficulty adjustment, the next-block fee rate | `btc:hashrate` |
| `shanghai_gold_signal()` | SGE Au99.99 in CNY/g and the Shanghai premium over COMEX in percent and in USD/oz (live, no trend) | — |
| `china_futures_signal(codes=("EC", "LC", "LH", "RB"))` | One card per main contract with a real price and volume; dropped products are notes | — |
| `real_asset_signal(symbol)` | One whitelisted series (`"TTF=F"`, `"BDRY"`, `"SRUUF"`, `"U-UN.TO"`, `"^SKEW"`) with 7d / 30d change | `yahoo:<SYMBOL>` |
| `zillow_signal(*, home_values=True)` | Zillow rent (ZORI): year-over-year rate and level; with `home_values`, the same for ZHVI | `zillow:zori`, `zillow:zori_yoy`, `zillow:zhvi`, `zillow:zhvi_yoy` |
| `crowd_forecast_signal(query, *, label=None, max_markets=2)` | Open binary Manifold (and, when published, Metaculus) forecasts matching `query`; raises when none carries a probability | — |

`polymarket_signal` takes whatever the search ranks first among contracts the
market is still undecided on, so read the card's title before quoting it: a
loose query can return a neighbouring question.

`kalshi_signal` reads one event of the series. A series holds one event per
date — `KXFED` has every upcoming FOMC meeting, each a ladder of "above X%"
strikes — and by default (`prefer="nearest"`) the card is about the open event
that closes soonest, i.e. the next meeting, not a contract a year out that has
traded more. Within the event it quotes the most-traded strike the market is
still undecided on (3–97%). Pass `event_ticker="KXFED-27MAR"` for a specific
meeting. `prefer="volume"` takes the single most-traded market instead — of
the whole series, or of `event_ticker` when one is given — whatever its date
and however pinned its price. Every open market is fetched page by page, so no
strike of the chosen event is missing. The card quotes one strike; the event's
ladder is in `output.notes` — every priced strike, or the 40 around the quoted
one when an event lists more. Print the notes: `P(above the current upper
bound)` at the next meeting is the hike probability, and it lives in the
ladder, not in the headline number.

Derived cards are pure functions in `digital_oracle.cards` over those series
(each returns `None` when an input is empty): `curve_2s10s_card(spread)`,
`breakeven_inflation_card(breakeven)`, `real_yield_card(real_yield)`,
`hy_oas_card(oas)`, `vix_term_structure_card(vix, vix3m)`,
`copper_gold_card(copper, gold)`, `gold_silver_card(gold, silver)`,
`hyg_ief_card(hyg, ief)`, `cn_us_10y_spread_card(china_10y, us_10y)`,
`net_liquidity_card(tga_usd, rrp_usd, fed_assets_usd=None)`,
`defi_sofr_spread_card(defi_apy, sofr)` (the on-chain dollar rate minus SOFR)
and the general `ratio_card(card_id, title, numerator, denominator, *, source)`.
`forecast_gap_card(market, crowd)` takes two probability **cards** rather than
series (a Polymarket or Kalshi card and a Manifold one) and returns real money
minus crowd in percentage points; it cannot check that the two questions
resolve on the same terms, so the context names both for you to compare.

Cards from live tables (`token_price_signal`, `gpu_cloud_signal`,
`crypto_oi_signal`, `shanghai_gold_signal`, `china_futures_signal`,
`crowd_forecast_signal`) print `trend n/a`: those sources publish no history.
`crypto_oi_signal` never fails because one exchange is geo-blocked; it fails
only when none of the three answers.

### Card fields

`SignalCard` fields: `id`, `source`, `title`, `latest`, `unit`, `as_of`,
`stale`, `delta_7d`, `delta_30d`, `direction`, `context`, `summary_line`.

- `direction` is `rising`, `falling`, `flat` or `unknown` (no change available).
  It describes the 7-day change, or the 30-day change when the source has no
  7-day one (monthly series); quote `delta_30d` itself for the longer trend.
  The deadband is 0.02 for units in percent or percentage points, 2 for `bp`,
  and 0.5% of the level otherwise; override it with `deadband=`.
- `stale` is `True` when `as_of` is missing or older than `max_age_days`
  (default 5; the preset signals set it per source cadence). The summary line
  then starts with `[STALE]`.
- `as_of` is the data date from the source, not the fetch time.
- A card with no history prints `trend n/a`. That is a statement about the
  source, not a flat reading.
- `snapshot()` is standard library only (prices come from Yahoo's chart
  endpoint, not `yfinance`), takes a `timeout_seconds` (default 75) and accepts
  aliases such as `"btc"`, `"ai"`, `"china"`, `"fed"`, `"energy"`, `"shipping"`,
  `"uranium"`. An unknown topic raises
  `ValueError`.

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
| `MissingDependencyError` (subclass of `ProviderError` and `ImportError`) | `yfinance` is missing and the call needs it: options chains only. `.install_hint` holds the one-line fix |

The shared HTTP client times out after 20 s and retries network errors and
HTTP 429 / 502 / 503 / 504 up to three times with backoff.

## Unavailable and legacy

- **`CMEFedWatchProvider`** — CME's bot protection rejects automated clients, so
  `get_probabilities()` raises `ProviderError`, and the message names both
  replacements: `FedFundsFuturesProvider().get_fed_rate_path()` for the
  market-implied rate path, and Kalshi `KXFED`
  (`KalshiProvider().list_markets(KalshiMarketQuery(series_ticker="KXFED"))`)
  for per-meeting contracts.
- **`StooqProvider`** — kept for backward compatibility. It maps old Stooq-style
  symbols (`spy.us`, `xauusd`, `cl.c`) onto `YahooPriceProvider`; new code should
  call `YahooPriceProvider` directly.

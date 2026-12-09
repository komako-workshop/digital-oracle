---
name: digital-oracle
version: 1.2.0
description: "Answer prediction questions using market trading data, not opinions. Use when the user asks probability questions about geopolitics, economics, markets, industries, or any topic where real money is being traded on the outcome. Examples: 'What's the probability of WW3?', 'Will there be a recession?', 'Is AI in a bubble?', 'When will the Russia-Ukraine war end?', 'Is it a good time to buy gold?', 'Will SPY drop 5% this month?', 'Is NVDA options premium overpriced?'. The skill reads prices from prediction markets, commodities, equities, options chains, derivatives, yield curves, and currencies, then cross-validates multiple signals to produce a structured probability report."
metadata: { "openclaw": { "emoji": "📈", "requires": { "bins": ["uv"] } } }
---

# digital-oracle

> Markets are efficient. Price contains all public information. Reading price = reading market consensus.

## Methodology

**Answer questions using only market trading data — no news, opinions, or statistical reports as causal evidence.** If something is true, some market has already priced it in.

Five iron rules:

1. **Trading data only** — prices, volume, open interest, spreads, premiums. Never cite analyst opinions.
2. **Explicit reasoning from price to judgment** — explain clearly "why this price answers this question."
3. **Multi-signal cross-validation** — never conclude from a single signal. At least 3 independent dimensions.
4. **Label the time horizon of each signal** — options price 3 months, equipment orders price 3 years — don't mix them in the same vote.
5. **Structured output** — the final report must follow the Step 6 template: layered signal tables → contradiction analysis → probability scenarios → signal consistency assessment. Do not substitute prose for structured reporting.

## Workflow

### Step 1: Understand the question

Decompose the user's question into:
- **Core variable**: What event or trend?
- **Time window**: Is the user asking about 3 months, 1 year, or 5 years?
- **Priceability**: Is there real money being traded on this outcome?

### Step 2: Select signals

Based on question type, select from the signal menu below. **Don't use just one category — cover at least 3.**

#### Geopolitical conflict / War risk
- Polymarket: Search for related event contracts (ceasefire, invasion, regime change, declaration of war)
- Kalshi: Search for related binary contracts
- Safe-haven assets: Gold (GC=F), silver (SI=F), Swiss franc (USDCHF=X)
- Conflict proxies: Crude oil (CL=F), natural gas (NG=F), wheat (ZW=F), defense ETF (ITA), defense stocks
- Risk ratios: Copper/Gold ratio (risk-off indicator), Gold/Silver ratio
- CFTC COT: Institutional positioning changes in crude/gold/wheat (which direction is smart money betting)
- BIS: Central bank policy rate trends in relevant countries
- FearGreedProvider: CNN Fear & Greed Index (composite of 7 price signals)
- Volatility: VIX (`^VIX`) and MOVE (`^MOVE`) through YahooPriceProvider
- FredProvider: high-yield OAS (`BAMLH0A0HYM2`) — structured, no web search needed
- Web search: sovereign CDS, war risk premiums, BDI freight rates
- Currencies: Currency pairs of relevant countries (e.g. USDRUB=X, USDCNY=X)
- Country ETFs: Asset flows in relevant countries (e.g. FXI, EWY)

#### Economic recession / Macro cycle
- Treasury: Yield curve shape (10Y-2Y spread, 10Y-3M spread), real rates, breakeven inflation
- YahooPriceProvider: SPY, copper (HG=F), crude oil (CL=F), price trends
- Risk ratios: Copper/Gold ratio
- CFTC COT: Speculative net positions in copper/crude (is managed money bullish or bearish)
- BIS: Credit-to-GDP gap (credit overheating = late cycle), policy rate directions
- World Bank: GDP growth rate historical trends, cross-country comparisons
- Deribit: BTC futures basis (risk appetite proxy)
- CoinGecko: Crypto total market cap + BTC dominance (risk appetite proxy)
- FearGreedProvider: CNN Fear & Greed Index (7 price signals composite → 0-100)
- Kalshi `KXFED` series: FOMC rate-decision contracts — the rate path. `KXRECSSNBER`: NBER recession contracts. FedFundsFuturesProvider: the implied rate path from fed funds futures. (CMEFedWatchProvider is blocked by CME's bot protection; do not use it.)
- Polymarket: Recession-related contracts, central bank rate path
- Currencies: Dollar index (`DX-Y.NYB`), emerging market currencies
- Volatility and credit: VIX (`^VIX`), MOVE (`^MOVE`), high-yield bond ETF (`HYG`) through YahooPriceProvider
- FredProvider: high-yield OAS (`BAMLH0A0HYM2`), Sahm rule (`SAHMREALTIME`), GDPNow, financial conditions (`NFCI`)
- Web search: TED spread, BDI freight rates

#### Industry cycle / Bubble assessment
- YahooPriceProvider: Industry leader stock trends, sector ETFs
- Find the industry's "single-purpose commodity" (e.g. GPU rental price → AI, rebar → construction)
- Upstream equipment maker orders/stock price (e.g. ASML → semiconductors)
- Leader company valuation discount (e.g. TSMC vs peers → Taiwan Strait risk pricing)
- EDGAR: Industry leader insider trading cadence (Form 4) — concentrated selling = bearish signal
- CFTC COT: Institutional positioning changes in related commodities
- CoinGecko: For crypto industry, look at BTC/ETH/altcoin market cap distribution
- Web search: VC funding concentration, leveraged ETF concentration, margin debt levels
- Deribit: Implied volatility of related crypto assets

#### Asset pricing / Whether to buy
- YahooPriceProvider: Target asset price trend (daily/weekly/monthly)
- Relative price changes of correlated assets (divergence between two commodities = structural signal)
- Treasury: Risk-free rate as valuation anchor
- YFinance: Options chain (IV, put/call ratio, max pain, Greeks, implied move)
- EDGAR: Insider selling cadence (heavy Form 4 selling = insiders bearish)
- CFTC COT: Speculative vs commercial net position divergence for commodity assets
- CoinGecko: For crypto assets, check market cap, ATH/ATL distance, 24h volatility
- Deribit: Crypto options chain (implied volatility = market's expected range)
- Polymarket/Kalshi: Probability pricing of related events
- FearGreedProvider: CNN Fear & Greed composite score (momentum, breadth, VIX, put/call, junk bond demand, volatility, safe haven)
- Web search: corporate bond issuance volume, margin debt

#### Stock/Options analysis / Crash probability
- YFinance: Options chain → ATM IV (expected volatility), IV skew (upside/downside fear asymmetry), put/call ratio (bull/bear sentiment), max pain (market maker profit zone), implied move (expected price range), Greeks (delta ≈ ITM probability)
- YahooPriceProvider: Underlying historical price → realized volatility (compare vs implied volatility to judge options premium)
- Kalshi: SPY/NASDAQ price range markets → direct probability pricing
- CFTC COT: Positioning in the commodity that drives the name (crude for energy, copper for cyclicals, gold for miners)
- Defensive rotation: XLY (cyclical) vs XLP (defensive) vs XLU (utilities) relative performance → market defensiveness
- Treasury: Yield curve shape → recession signal
- FearGreedProvider: CNN Fear & Greed Index
- YahooPriceProvider `^VIX`: Spot VIX level and its recent path
- Web search: margin debt level, leveraged ETF concentration

#### China A-share: individual stock / ETF / sector
Mainland listings are quoted in CNY on exchanges no US venue prices, so the usual
Polymarket/Kalshi/CFTC layer has nothing to say about them. Route these to Eastmoney.

- Eastmoney `get_quote`: Live quote for a 6-digit code → last, change %, turnover rate, PE(TTM), PB, market cap. Pass the bare code (`600519`, `000977`) — the exchange is resolved for you.
- Eastmoney `get_fund_flow`: **The signal with actual skin in the game.** Daily net inflow split by order size — extra-large / large (together the "main force", i.e. institutional) vs medium / small (retail). Institutions buying while retail sells is a different tape than the reverse, and price alone cannot show it.
- Eastmoney `list_sector_fund_flow`: Industry or concept boards ranked by institutional net inflow → which sector money is rotating into. Answers "which sector is seeing inflows" directly.
- Eastmoney `get_history`: OHLCV with forward adjustment (`adjust="forward"`) → realized volatility, trend, volume confirmation.
- YahooPriceProvider: Same listings via `600519.SS` / `000977.SZ` suffixes — useful as a cross-check, and the only way to put an A-share on the same axis as a US comparable.
- FXI / USDCNY=X: Foreign risk appetite toward Chinese assets and capital-flow direction — the offshore view on the same question.
- Sector read-through: For semiconductors / AI hardware, cross-check US comparables (NVDA, AMD, SOXX) since the supply chain is shared.

Two cautions. Eastmoney publishes fund flow **after the close**, so intraday questions get yesterday's tape. And no prediction market prices Chinese single names — if the user wants a probability, it has to be reasoned from positioning and volatility, not looked up.

**Available trading symbols directory:** See [references/symbols.md](references/symbols.md)
**Provider API reference:** See [references/providers.md](references/providers.md)

### Step 3: Signal routing

Before fetching data, evaluate each candidate signal from Step 2 against three criteria:

1. **Relevance**: Can this signal actually answer the user's specific question? (e.g., asking about Taiwan → skip CoinGecko)
2. **Time match**: Does the signal's pricing horizon match the question's time window? (e.g., asking about 3 months → skip World Bank GDP which lags 1-2 years)
3. **Information increment**: Does this signal provide an independent perspective not already covered by other signals? Avoid redundancy, keep complementary signals.

Only keep signals that pass all three checks. This reduces noise, saves fetch time, and produces cleaner analysis.

### Step 4: Fetch data

**Where to run.** The `digital_oracle` package sits next to this file and is not pip-installed. Point `PYTHONPATH` at the skill directory (the folder containing this `SKILL.md`) so the import resolves from wherever your script lives:

```bash
export PYTHONPATH=<skill-directory>
uv run --with yfinance python my_fetch.py   # everything, including Yahoo prices and options
python3 my_fetch.py                         # also fine: 22 of 24 providers are pure stdlib
```

(A script saved *inside* the skill directory, or code piped to `python3 -` from that directory, imports without `PYTHONPATH`.) Without `uv`, install the one optional dependency with `pip install yfinance`, or `uv pip install --target <skill-directory>/.deps yfinance`, which the package picks up automatically.

#### v1.2 fast path: `snapshot(topic)` first, `gather()` for the rest

If the question matches one of eight preset topics, start with one call. It fetches that topic's signals in parallel (standard library only, no `yfinance`; capped at 75 s by default) and returns them as **signal cards**.

| Topic id | Use it when the question is about |
|----------|-----------------------------------|
| `recession` | US recession odds, the macro cycle |
| `fed_rates` | The Fed path, cuts or hikes priced, front-end rates |
| `gold` | Gold: what is driving it, whether the trade is crowded |
| `btc_crypto` | Bitcoin / crypto: leverage vs real inflows |
| `ai_bubble` | AI bubble, GPU / compute pricing, NVDA positioning |
| `china_macro` | China growth, the yuan, onshore commodities and leverage |
| `us_equities` | US equity risk, volatility, crash hedging, positioning |
| `geopolitics` | War and geopolitical risk premia |

```python
from digital_oracle import snapshot

result = snapshot("recession")
print(result.to_prompt())      # card lines, derived cross-market cards, and what was UNAVAILABLE
for label, error in result.errors.items():
    print(f"MISSING {label}: {error}")
```

Then use `gather()` (below) for whatever the preset does not cover — the specific Polymarket / Kalshi contracts for this question, a single stock's options chain, A-share fund flow — and analyse both together. The preset is a floor, not the report: the iron rules, Step 5 and the Step 6 structure still apply. Skip it when no topic fits.

**How to use the cards:**

- Every number on a card — value, 7d / 30d change, direction — was computed in code. Quote it as printed. Do not recompute a change, re-derive a ratio from two cards, or turn `flat` into "rising" / "falling": `flat` means the move is inside the noise band.
- Always carry the card's `as of` date into the report. It is the data date, not today.
- A `[STALE]` card is older than its source normally publishes. Say so and down-weight it.
- `trend n/a` means the source has no history (GPU asks, perpetual marks). Do not infer a trend.
- Anything under `UNAVAILABLE` / `result.errors` is reported as missing. Never fill it in.

**Ten providers added in v1.2** (plain arguments, no query objects — signatures and gotchas in [references/providers.md](references/providers.md)):

- `FredProvider().get_series("BAMLH0A0HYM2")` — high-yield / investment-grade OAS, breakevens, real yield, 2s10s, SOFR, NFCI, GDPNow, Sahm rule
- `CboeProvider()` — `get_vix_term_structure()`, `get_put_call_ratios()`, `get_vx_futures()`, `get_index_history("SKEW")`
- `NyFedProvider()` — `get_reference_rates()` (SOFR, EFFR), `get_reverse_repo()`, `get_standing_repo()`
- `FiscalDataProvider()` — `get_tga_balance()`, `get_auction_demand("10Y")`
- `HyperliquidProvider()` — `get_predicted_fundings()` (Binance / Bybit / Hyperliquid), `get_asset("NVDA")` (24x7 stock perp)
- `DefiLlamaProvider()` — `get_stablecoin_supply()` (mint / burn), `get_chain_tvl()`
- `GpuSpotProvider().get_spot_prices()` — H100 / A100 / RTX 4090 rental asks; a thin market, always report `n`
- `ChinaMacroProvider().get_snapshot()` — CGB yields, yuan fixing, CNH−CNY spread, iron ore / rebar, margin balance
- `FinraProvider().get_short_volume("NVDA")` — daily short-sale volume; this is not short interest
- `FedFundsFuturesProvider().get_fed_rate_path()` — implied policy rate per month (a monthly average, not per-meeting odds); the working replacement for CME FedWatch

Also new on existing providers: `cftc.get_financial_positioning("ES")` (asset managers vs leveraged funds in index, rate, FX, VIX and bitcoin futures), `edgar.get_form4_trades("NVDA")` (insider buys and sales in dollars), `kalshi.get_candlesticks(ticker)` and `pm.get_price_history(token_id)` (7d / 30d probability trend).

Use digital-oracle's Python providers to fetch structured data, calling all sources in parallel with `gather()` (including web search):

```python
from digital_oracle import (
    PolymarketProvider, PolymarketEventQuery,
    KalshiProvider, KalshiMarketQuery, KalshiSeriesQuery,
    YahooPriceProvider, PriceHistoryQuery,   # requires yfinance
    DeribitProvider, DeribitFuturesCurveQuery,
    USTreasuryProvider, YieldCurveQuery,
    WebSearchProvider,
    CftcCotProvider, CftcCotQuery,
    CoinGeckoProvider, CoinGeckoPriceQuery,
    EdgarProvider, EdgarInsiderQuery,
    BisProvider, BisRateQuery,
    WorldBankProvider, WorldBankQuery,
    YFinanceProvider, OptionsChainQuery,      # requires yfinance
    FearGreedProvider,
    EastmoneyProvider, EastmoneyQuoteQuery, EastmoneyKlineQuery,
    EastmoneyFundFlowQuery, EastmoneySectorFlowQuery,
    gather,
)

pm = PolymarketProvider()
kalshi = KalshiProvider()
yahoo = YahooPriceProvider()  # requires yfinance
deribit = DeribitProvider()
treasury = USTreasuryProvider()
web = WebSearchProvider()
cftc = CftcCotProvider()
coingecko = CoinGeckoProvider()
edgar = EdgarProvider()  # set EDGAR_USER_EMAIL to identify yourself to SEC (a default contact is used otherwise)
bis = BisProvider()
wb = WorldBankProvider()
yf = YFinanceProvider()  # requires yfinance
fear_greed = FearGreedProvider()
eastmoney = EastmoneyProvider()  # China A-share: quotes, OHLCV, fund flow, sector rotation

result = gather({
    # Prediction markets: keyword lookup, or free-text search for looser questions
    "pm_events": lambda: pm.list_events(PolymarketEventQuery(slug_contains="recession", limit=10)),
    "pm_search": lambda: pm.search_events("US recession", limit=5),
    "yield_curve": lambda: treasury.latest_yield_curve(),
    "gold": lambda: yahoo.get_history(PriceHistoryQuery(symbol="GC=F", limit=30)),
    # Volatility comes straight from Yahoo — no web search needed
    "vix": lambda: yahoo.get_history(PriceHistoryQuery(symbol="^VIX", limit=30)),
    # Institutional positioning
    "gold_cot": lambda: cftc.list_reports(CftcCotQuery(commodity_name="GOLD", limit=4)),
    # Crypto market sentiment
    "crypto": lambda: coingecko.get_prices(CoinGeckoPriceQuery(coin_ids=("bitcoin", "ethereum"))),
    # Insider trades
    "insider": lambda: edgar.get_insider_transactions(EdgarInsiderQuery(ticker="AAPL", limit=10)),
    # Central bank policy rates
    "rates": lambda: bis.get_policy_rates(BisRateQuery(countries=("US", "CN"), start_year=2023)),
    # GDP data
    "gdp": lambda: wb.get_indicator(WorldBankQuery(indicator="NY.GDP.MKTP.CD", countries=("US", "CN"))),
    # BTC futures term structure (risk appetite proxy)
    "btc_futures": lambda: deribit.get_futures_term_structure(DeribitFuturesCurveQuery(currency="BTC")),
    # Kalshi markets are addressed by series/event ticker; list_series finds the ticker
    "kalshi_fed": lambda: kalshi.list_markets(KalshiMarketQuery(series_ticker="KXFED", limit=10)),
    "kalshi_find": lambda: kalshi.list_series(KalshiSeriesQuery(category="Economics", title_contains="recession")),
    # Options chain with Greeks (nearest expiry; pass expiration="YYYY-MM-DD" from get_expirations() for another)
    "spy_options": lambda: yf.get_chain(OptionsChainQuery(ticker="SPY")),
    # CNN Fear & Greed (composite of 7 price signals)
    "fear_greed": lambda: fear_greed.get_index(),
    # China A-share: institutional vs retail flow, and which sector money rotated into
    "cn_stock": lambda: eastmoney.get_quote(EastmoneyQuoteQuery(symbol="002156")),
    "cn_flow": lambda: eastmoney.get_fund_flow(EastmoneyFundFlowQuery(symbol="002156", limit=10)),
    "cn_sectors": lambda: eastmoney.list_sector_fund_flow(EastmoneySectorFlowQuery(limit=15)),
    # Web search runs in parallel with structured providers
    "bdi": lambda: web.search("Baltic Dry Index current"),
    "cds": lambda: web.search("Israel sovereign CDS 5 year spread"),
}, timeout_seconds=60)

# Partial failures don't affect other results
curve = result.get("yield_curve")           # re-raises if this task failed
bdi_info = result.get_or("bdi", None)       # WebSearchResult — use .text() to render
for label, error in result.errors.items():  # always check what did not come back
    print(f"MISSING {label}: {error}")

# Options data usage
chain = result.get_or("spy_options", None)
if chain:
    print(f"ATM IV: {chain.atm_iv:.1%}, Implied move: {chain.implied_move():.1%}")
    print(f"Put/Call OI ratio: {chain.put_call_oi_ratio:.2f}")
    print(f"Max pain: {chain.max_pain()}")
```

**All 24 providers:**

| Provider | Data Type | Purpose | Dependency |
|----------|-----------|---------|------------|
| PolymarketProvider | Prediction market contracts | Event probability pricing, order books | stdlib |
| KalshiProvider | US-regulated event contracts | Rates, recession, CPI, index ranges, elections | stdlib |
| YahooPriceProvider | Price history | Stocks/ETFs/FX/commodities/indices incl. `^VIX`, `^MOVE` | yfinance |
| YFinanceProvider | US options chains | IV, Greeks, put/call ratio, max pain | yfinance |
| DeribitProvider | Crypto derivatives | Futures term structure, options IV | stdlib |
| USTreasuryProvider | Treasury yields | Yield curves, real yields, breakeven inflation | stdlib |
| CftcCotProvider | Futures positioning | Institutional direction (smart money) | stdlib |
| CoinGeckoProvider | Crypto spot | BTC/ETH price, market cap, dominance | stdlib |
| EdgarProvider | SEC filings | Insider Form 4 cadence, full-text filing search | stdlib |
| BisProvider | Central bank data | Policy rates, credit-to-GDP gap | stdlib |
| WorldBankProvider | Development indicators | GDP, population, trade, macro data | stdlib |
| FearGreedProvider | Market sentiment | CNN 7-signal composite → 0-100 score | stdlib |
| EastmoneyProvider | China A-share | Quotes, OHLCV, order-size fund flow, sector rotation | stdlib |
| WebSearchProvider | Web search | CDS, BDI and other unstructured data | stdlib |
| FredProvider | FRED market series | HY / IG OAS, breakevens, real yield, 2s10s, SOFR, NFCI, GDPNow, Sahm rule | stdlib |
| CboeProvider | Volatility and options sentiment | VIX family, VIX/VIX3M term structure, put/call ratios, VX futures | stdlib |
| NyFedProvider | Money-market plumbing | SOFR / EFFR with percentiles, ON RRP and SRF usage | stdlib |
| FiscalDataProvider | Treasury cash and auctions | TGA balance, bid-to-cover, indirect / dealer share | stdlib |
| HyperliquidProvider | Perpetuals | Cross-exchange funding, open interest, 24x7 stock / commodity perps | stdlib |
| DefiLlamaProvider | On-chain dollars | Stablecoin mint / burn, DeFi TVL | stdlib |
| GpuSpotProvider | GPU rental prices | H100 / A100 / RTX 4090 spot asks on Vast.ai and Akash (thin market) | stdlib |
| ChinaMacroProvider | China macro pricing | CGB yields, yuan fixing, CNH−CNY spread, iron ore / rebar, margin balance | stdlib |
| FinraProvider | Short-sale volume | Daily short volume ratio per US ticker (not short interest) | stdlib |
| FedFundsFuturesProvider | Fed funds futures | Market-implied policy rate path, cuts / hikes priced | stdlib |

> 22 of the 24 providers have zero external dependencies; none needs an API key. YahooPriceProvider and YFinanceProvider require `yfinance`.
>
> Two more classes exist but are not counted: `CMEFedWatchProvider` (blocked by CME's bot protection — use `FedFundsFuturesProvider` or Kalshi `KXFED`) and `StooqProvider` (a legacy shim that forwards to YahooPriceProvider).

**WebSearchProvider usage:**
- `web.search("query")` → returns `WebSearchResult` (search summary) — render with `.text()`
- `web.fetch_page("url")` → returns `WebPageContent` (page body extraction)
- Search engine is DuckDuckGo, zero API keys needed

**Data not available via structured providers — use web search instead:** sovereign CDS spreads, BDI freight rates, war risk premiums — these need to be fetched from financial web pages. They are still trading data and comply with the methodology. (VIX, MOVE, the dollar index and TTF gas *are* structured: `^VIX`, `^MOVE`, `DX-Y.NYB`, `TTF=F` on YahooPriceProvider. So is high-yield OAS: `FredProvider().get_series("BAMLH0A0HYM2")`.)

**When a call fails or returns nothing:** say so in the report rather than silently dropping the signal. An empty list from a prediction market means no contract matched — try `search_events()` with different wording, or `list_series()` for Kalshi — not that the probability is zero.

### Step 5: Data analysis

This is the key to report quality. Don't just summarize data — derive judgment from data.

Four analysis dimensions:

1. **Signal interpretation**: What is each data point saying? Derive meaning from price. Not "gold up 3%" but "the market is pricing in tail risk." e.g., Copper/Gold ratio declining → industrial demand weaker than safe-haven demand → risk-off.

2. **Cross-validation**: Which signals point in the same direction (resonance)? Which signals disagree (divergence)? Divergence itself is a high-value signal. e.g., gold says "disaster" but equities say "fine" → two markets pricing different time windows.

3. **Time alignment**: Group signals by their pricing horizon. Don't mix signals from different time windows in the same vote.
   - Short-term (3-12mo): Prediction market contracts, VIX/MOVE, price reaction patterns, executive selling
   - Medium-term (1-3yr): Leader revenue consensus, CapEx plans, VC concentration, leverage concentration
   - Long-term (3-10yr): Equipment maker orders, irreversible capital allocation, ultra-long infrastructure investment
   - Short-term bearish + long-term bullish ≠ contradiction, = S-curve inflection

4. **Weight judgment**: Not all signals are equally reliable. Signals backed by real money > surveys. Liquid markets > illiquid markets. Direct pricing > indirect proxies. e.g., Polymarket high-liquidity contract > CDS quotes (slow updates, low liquidity).

**Core principle: Don't vote by majority.** When signals diverge:
- Check the time dimension first — different signals price different future windows
- Look for "two things happening at once" — old economy Japanification + new economy boom can coexist
- Consider "direction right but timing wrong" — long-term bullish but short-term overheated → wait for a pullback

### Step 6: Output report

**Must follow this structure.** You can adjust the number of layers and wording, but the four main sections (data summary, analysis, probability estimates, conclusion) cannot be omitted or merged into prose paragraphs:

```markdown
# [Question Title]: Multi-Signal Synthesis

## Data Summary

### Layer 1: [Most direct signal source]
| Signal | Data | What it's saying |
|--------|------|-----------------|
(table, one signal per row, third column is reasoning from price to meaning)

### Layer 2: [Secondary signal source]
(same format)

### Layer N: ...
(as needed, typically 3-5 layers)

## Analysis

### Resonance signals
(which signals point in the same direction, and what judgment they form)

### Key divergences
(A says X, B says Y → explain why + who is more credible)

### Time stratification
(what do short-term / medium-term / long-term signals each point to)

## Probability Estimates
| Scenario | Probability | Basis |
|----------|-------------|-------|

### Most likely path: [one-sentence summary]
**Core logic chain:** (2-3 paragraphs, reasoning from data to conclusion)

## Conclusion

> [One-sentence summary, preferably including a specific probability estimate]

### Sub-conclusions
| Dimension | Judgment | Confidence |
|-----------|----------|------------|
| Short-term (6-12mo) | ... | High/Medium/Low |
| Medium-term (1-3yr) | ... | High/Medium/Low |
| Long-term (3-5yr) | ... | High/Medium/Low |
| Systemic risk | ... | High/Medium/Low |
(adjust dimensions to match the question — e.g., replace "systemic risk" with whatever dimension is most relevant)

### Risk factors
- **Upside risk:** what scenario would make things better than expected
- **Downside risk:** what scenario would make things worse than expected

### Signals to monitor
| Signal | Current value | Threshold | Meaning |
|--------|--------------|-----------|---------|
| ... | ... | if crosses X | then Y |
(3-5 concrete signals with specific trigger levels and what they would imply)

---
*Data sources: [list all structured and web data sources]*
*Fetched at: [date]*
```

## Notes

- Polymarket `slug_contains` is a keyword match: every word must appear in the event slug or title (`"fed-decision"` = `"fed decision"`). It tries the keyword as a tag first and tops up from full-text search. For looser questions use `pm.search_events("free text")`, which returns Polymarket's relevance ranking unfiltered — check titles before quoting a probability
- YahooPriceProvider uses Yahoo Finance symbols: futures use `=F` suffix (e.g. `GC=F`, `CL=F`, `HG=F`), forex uses `=X` suffix (e.g. `EURUSD=X`), US stocks/ETFs use plain tickers (e.g. `SPY`, `LMT`)
- YahooPriceProvider requires `yfinance` — `uv run --with yfinance …`, `pip install yfinance`, or `uv pip install --target .deps yfinance`
- Index-style symbols work on YahooPriceProvider: `^VIX`, `^MOVE`, `^TNX` (10Y yield), `^GSPC`, `DX-Y.NYB` (dollar index), `TTF=F` (European gas)
- European stocks available on Yahoo Finance with exchange suffix (e.g. `RHM.DE` for Rheinmetall, `BA.L` for BAE Systems)
- Prediction market contracts vary in liquidity — contracts with volume < $100K should be discounted
- Different signals update at different frequencies: prediction markets real-time, Yahoo Finance daily bars (the latest bar is intraday during market hours), Treasury curve daily after the close, CFTC weekly
- CFTC COT is as of Tuesday, published Friday. `commodity_name` is an uppercase substring ("GOLD", "CRUDE OIL", "COPPER", "NATURAL GAS", "WHEAT"). `list_reports` covers **physical commodities only** and returns an empty list for equity-index, VIX, rates and currency futures — read those with `cftc.get_financial_positioning("ES")` (also NQ, ZN, ZT, DX, 6J, 6E, VX, BTC). One report per date is returned: the contract with the highest open interest
- CoinGecko free API has rate limits (~10-30 req/min) — don't pack too many CoinGecko calls in gather
- EDGAR: SEC requires a contact email in the User-Agent. `EdgarProvider()` works out of the box with a project default; set `EDGAR_USER_EMAIL` (or pass `user_email=`) to identify yourself properly under SEC's fair-access policy. First call downloads the ticker→CIK map, slightly slow
- EDGAR `get_insider_transactions` returns Form 4 *filings* (dates and accession numbers), not parsed buy/sell amounts — read it as filing cadence. A burst of Form 4s is a prompt to look closer, not proof of selling. To see direction and dollars, call `edgar.get_form4_trades(ticker)`: open-market buys vs sales, and the share sold under 10b5-1 plans
- BIS data updates infrequently (monthly/quarterly) — suitable for long-term trends, not short-term trading. Country codes are ISO-2; the euro area is `XM` (`EU` is accepted as an alias). Euro members (DE, FR, IT) have no policy rate of their own
- World Bank GDP data typically lags 1-2 years — latest year may return `None`
- YFinance requires `yfinance` (pulls in pandas). After-hours IV may be inaccurate (bid/ask = 0) — use during market hours
- `OptionsChainQuery(ticker=...)` without `expiration` takes the nearest expiry, which is often today (0DTE): no time value, no Greeks. For a meaningful read call `yf.get_expirations(ticker)` and pick one 2-6 weeks out
- YFinance `get_chain()` auto-computes Black-Scholes Greeks (pure stdlib `math.erf`, no scipy needed)
- Absolute value of put delta ≈ probability of that strike being ITM at expiration (rough estimate)
- Put/Call ratio > 1.5 is typically bearish, but as a contrarian indicator, extreme values (> 3) may signal a bottom
- Max pain is the strike price maximizing market maker profit — actual expiration price often converges toward max pain
- Kalshi markets are filtered by `series_ticker` or `event_ticker`, not keywords. Find the ticker with `kalshi.list_series(KalshiSeriesQuery(category="Economics", title_contains="recession"))` — always pass a `category` ("Economics", "Financials", "Commodities", "Crypto", "Politics", "Elections"), the unfiltered catalogue is ~20 MB. Common series: `KXFED` (Fed funds after each meeting), `KXRECSSNBER` (recession), `KXCPIYOY` (inflation), `KXGDP` (GDP), `KXU3` (unemployment), `KXINX` (S&P 500 daily range), `KXWTI` (crude oil), `KXBTC` (Bitcoin range)
- An unknown or legacy `series_ticker` returns an empty list, not an error. Current series start with `KX`
- `KalshiMarket.yes_probability` is the bid/ask midpoint for a two-sided book, else the last trade, else `None`. A market with no orders is not a 50% probability
- Deribit futures method is `get_futures_term_structure()`, not `get_futures_curve()`. Option chain method is `get_option_chain()`
- FearGreedProvider has no API key requirement. Returns a single composite score (0-100) synthesizing 7 market price signals: stock momentum, breadth, VIX, put/call ratio, junk bond demand, volatility, safe haven demand. Score < 25 = Extreme Fear, > 75 = Extreme Greed
- CMEFedWatchProvider is **unusable**: CME's bot protection rejects automated clients from residential and datacenter hosts alike. Don't spend a round-trip on it — use `FedFundsFuturesProvider().get_fed_rate_path()` for the implied rate path (monthly averages) and Kalshi `KXFED` for per-meeting contracts
- BIS `get_credit_to_gdp()` returns the **gap** (deviation from long-run trend, e.g. US ≈ -12pp), not the raw credit-to-GDP ratio (≈ 140%). Pass `series=CREDIT_GAP_SERIES["ratio"]` if you want the level instead. A double-digit positive gap is the classic credit-bubble warning
- EastmoneyProvider takes bare 6-digit A-share codes and resolves the exchange itself (Shanghai, Shenzhen, Beijing). Fund flow amounts are CNY and publish after the close. `main_net` = `extra_large_net` + `large_net`, i.e. institutional; `medium`/`small` are retail
- Eastmoney throttles per source IP and is unreachable from some networks. `get_quote` and `get_history` therefore source from Tencent first and only fall back to Eastmoney; fund flow and sector rotation exist only on Eastmoney and fall back to its delay host. Bars that came from Tencent have `turnover_cny = None` and an empty `name`; the OHLCV is complete
- `gather(..., timeout_seconds=N)` returns at the deadline; tasks still running are reported in `result.errors` as `TimeoutError`
- Failures raise `ProviderError` (bad symbol, upstream refused, nothing returned) or `HttpClientError` (transport; `.status` holds the HTTP code). Both are importable from `digital_oracle`
- When reporting dollar amounts, use `USD` instead of `$` to avoid markdown renderers interpreting `$...$` as LaTeX

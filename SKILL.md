---
name: digital-oracle
version: 2.0.0
description: "Use Digital Oracle for prediction market research and macro forecasting. Compare Polymarket and Kalshi odds, check how prices changed over 7 or 30 days, and test whether credit, rates or positioning tell the same story. Use for questions about recession probability, the next Fed decision, inflation, elections, geopolitical risk, gold, FX, rates, US and Hong Kong stocks, crypto, energy and shipping, or AI infrastructure demand. Choose relevant signals from 34 zero-API-key live financial sources including FRED, CFTC, CBOE, NY Fed, SEC EDGAR, FINRA, Hyperliquid, H100 GPU spot and cloud rentals, LLM token prices, the Shanghai gold premium, freight and uranium proxies, Zillow rents and China A-share flows. Check contract terms, liquidity, data dates and gaps before interpreting a price. Answer in the user's language with dated evidence and what would change the conclusion."
metadata: { "openclaw": { "emoji": "📈", "requires": { "bins": ["uv"] } } }
---

# Digital Oracle

> **Don't read news. Read market prices.**

A headline is an opinion. A price is an opinion somebody paid for. This skill gives you 34 live, keyless sources of what money is doing (odds, spreads, curves, positioning, flows, and the real-world prices of compute, tokens, freight, energy, gold and rent) and a card layer that computes every number in code. You do what code cannot: choose the markets that price the question, find where they disagree, and say what would prove you wrong.

**You route.** There is no mandatory first call and no fixed playbook. Read the question, pick the 4–8 signals from the [atlas](#the-34-source-signal-atlas) that price it most directly, fetch them in parallel, then reason. A single stock, an A-share, a long-tail geopolitical question and a macro call need different mixes. The atlas says what each source is good for; the choice is yours.

## Ground rules

1. **Prices over prose.** The call rests on Tier 1–2 evidence (below). News never carries a conclusion.
2. **Numbers come from code.** Quote cards as printed: value, change, direction, date. No arithmetic by eye.
3. **Every number carries its date.** Stale is stale and missing is missing. Never fill a gap from memory.
4. **Independent signals, matched horizons.** At least three that do not derive from each other. A one-week options read does not outvote a two-year curve; they answer different questions.
5. **Check the contracts.** Compare event definitions, deadlines, strike thresholds and settlement rules. If they differ, label the difference before comparing prices.
6. **Disagreement is the product.** Never majority-vote. Explain why two markets price the same thing differently.
7. **Be falsifiable.** Every call ships with observable triggers that would break it.
8. **Answer in the user's language.** 中文提问，就出中文报告。Tickers, series ids and card numbers stay verbatim.

## Evidence hierarchy

| Tier | What it is | In this toolkit | Role |
|------|------------|-----------------|------|
| **1 · Money on the line** | Prices, odds and flows where being wrong costs money today | Prediction-market odds, futures, options, credit spreads, perp funding, on-chain lending rates, stablecoin mint / burn, GPU spot asks and cloud rate cards, LLM token prices, China freight / lithium / hog futures, the Shanghai gold premium, insider open-market trades, order-size fund flow | Anchors the call |
| **2 · Structure and positioning** | The shape and ownership of Tier 1 markets | Curve inversion, VIX term structure, CFTC COT / TFF positioning, auction demand, RRP / TGA liquidity, short-sale volume, exchange open interest, Bitcoin hashrate | Explains the anchor: crowding, fragility, who is on the other side |
| **3 · Slow baselines** | Low-frequency levels, and forecasts nobody paid for | World Bank, BIS, GDPNow, Sahm rule, Zillow rent and home-value indexes, play-money crowd forecasts | Sets the base rate. Never times anything |
| **4 · News and web** | Text | Search, articles, filing prose | Verifies facts only: dates, resolution terms, what the catalyst was. A commentator's view is never evidence of probability |

A higher tier beats a lower one, unless the higher one is stale or thin. Then say so and weigh it accordingly.

## Run it

```bash
cd <skill-dir>                                            # the folder holding this SKILL.md; the package runs in place
python3 fetch.py                                          # 32 of 34 providers are pure standard library
uv run --no-project --with yfinance python3 fetch.py      # adds YFinanceProvider (options chains)
python3 -m digital_oracle smoke --only kalshi             # is a source alive from this network?
```

All 34 providers are keyless. Keep `--no-project`: without it `uv` treats the skill folder as a project and builds a `.venv` inside it. A script kept elsewhere needs `PYTHONPATH=<skill-dir>`; without `uv`, `pip install yfinance` works. Only options chains need that package: without it `YahooPriceProvider` reads Yahoo's keyless chart endpoint on its own. Signatures and return fields: [references/providers.md](references/providers.md). Symbols: [references/symbols.md](references/symbols.md).

**Through MCP.** When the oracle tools are connected (`python3 -m digital_oracle mcp`, or the hosted endpoint), no script is needed: `oracle_snapshot` returns a preset deck, `oracle_signal` calls any provider method or signal factory in the atlas below by name, and `oracle_search_predictions` puts Polymarket, Kalshi and Manifold side by side. The rules in this file apply unchanged: a tool result is evidence to weigh, with its date and its gaps.

## Signal cards: the default way to fetch

`digital_oracle.signals` holds one factory per signal group. Each returns **signal cards** whose value, data date, 7d / 30d change, direction and staleness are already computed. Pick factories, run them through `gather()`, print the cards.

```python
from digital_oracle import SignalSources, cards, format_cards_for_prompt, gather
from digital_oracle import signals as sig

picks = {                                   # an example mix for "is NVDA / AI overpriced?": choose your own
    "nvda":    sig.yahoo_signal("NVDA", "NVIDIA share price"),      # any Yahoo symbol, no yfinance needed
    "short":   sig.finra_short_signal("NVDA"),
    "insider": sig.form4_signal("NVDA"),
    "gpu":     sig.gpu_spot_signal(),
    "nasdaq":  sig.cftc_tff_signal("NQ"),
    "vol":     sig.cboe_volatility_signal(indexes=("VIX", "SKEW")),
    "credit":  sig.fred_signal("BAMLH0A0HYM2"),
    "odds":    sig.polymarket_signal("AI bubble", max_markets=2),
    "copper":  sig.yahoo_signal("HG=F", "Copper", card=False),      # card=False: only an input series
    "gold":    sig.yahoo_signal("GC=F", "Gold", card=False),
}
sources = SignalSources()                   # builds each provider once and shares its cache
result = gather({label: (lambda fn=fn: fn(sources)) for label, fn in picks.items()}, timeout_seconds=75)

deck = [card for output in result.results.values() for card in output.cards]
series = {key: obs for output in result.results.values() for key, obs in output.series.items()}
ratio = cards.copper_gold_card(series.get("yahoo:HG=F", ()), series.get("yahoo:GC=F", ()))  # derived in code
print(format_cards_for_prompt(deck + ([ratio] if ratio else [])))
for label, error in result.errors.items():
    print(f"UNAVAILABLE {label}: {error}")  # report it; never fill it in
for output in result.results.values():
    for note in output.notes:
        print(f"NOTE {note}")               # caveats, and detail a card cannot hold (a Kalshi strike ladder)
```

**Factories:** `yahoo_signal()` · `fred_signal()` · `fed_path_signal()` · `nyfed_liquidity_signal()` · `tga_signal()` · `auction_signal()` · `cboe_volatility_signal()` · `cboe_put_call_signal()` · `cboe_vx_futures_signal()` · `cftc_tff_signal()` · `cftc_cot_signal()` · `finra_short_signal()` · `form4_signal()` · `fear_greed_signal()` · `polymarket_signal()` · `kalshi_signal()` · `hyperliquid_funding_signal()` · `hyperliquid_perp_signal()` · `stablecoin_signal()` · `defi_tvl_signal()` · `gpu_spot_signal()` · `china_macro_signal()`. **Real-world prices (v2.0):** `gpu_cloud_signal()` · `token_price_signal()` · `crypto_oi_signal()` · `defi_yield_signal()` · `btc_mining_signal()` · `shanghai_gold_signal()` · `china_futures_signal()` · `real_asset_signal()` · `zillow_signal()` · `crowd_forecast_signal()`.

**Derived cards** (`digital_oracle.cards`, pure functions over `output.series`): `curve_2s10s_card()` · `vix_term_structure_card()` · `copper_gold_card()` · `gold_silver_card()` · `hyg_ief_card()` · `cn_us_10y_spread_card()` · `net_liquidity_card()` · `defi_sofr_spread_card()` · `forecast_gap_card()` (real-money odds minus a crowd forecast) · `ratio_card()` for any two series.

**No factory for it?** Options chains, A-share fund flow, Deribit, the full Treasury curve, CoinGecko, BIS, World Bank and web search are called on the provider directly. Quote the fields the returned object already computes (`atm_iv`, `implied_move()`, `main_net`, `curve.spread("10Y", "3M")`). When you need a trend, build the card in code:

```python
from digital_oracle import EastmoneyKlineQuery, EastmoneyProvider, Observation, series_card

kline = EastmoneyProvider().get_history(EastmoneyKlineQuery(symbol="600519", limit=60))
card = series_card("moutai", "Eastmoney", "Kweichow Moutai close",
                   [Observation(bar.date, bar.close) for bar in kline.bars], "CNY")
print(card.summary_line)                    # value, as-of date, 7d / 30d change, direction
```

**Optional shortcut.** For nine common themes (`recession`, `fed_rates`, `gold`, `btc_crypto`, `ai_bubble`, `china_macro`, `us_equities`, `geopolitics`, `energy_shipping`), `snapshot(topic).to_prompt()` returns a ready-made deck (CLI: `python3 -m digital_oracle snapshot <topic> --prompt`).
It is a convenience when the question matches, never a required first step and never the whole analysis.

## The 34-Source Signal Atlas

Each row: **what real-money signal it reads · when to reach for it · how fresh it is and how it bites.** T1–T4 is the evidence tier. Entry points are method names; arguments are in [references/providers.md](references/providers.md).

### Event odds

| Source · entry points | Reads | Reach for it when | Cadence · traps |
|---|---|---|---|
| **`PolymarketProvider`** · T1<br>`search_events()` `list_events()` `get_price_history()` `get_order_book()` | Real-money odds on named events: wars, elections, recessions, Fed decisions, price targets, tech milestones | An event with a date exists or might exist. Check first for geopolitics, politics and any long-tail "will X happen" | Real-time. Under ~100K USD volume is indicative only. Search results are unfiltered: read the title and end date before quoting. An empty result means no contract, **not** 0%. `yes_probability` is `None` on non-Yes/No markets; read `outcomes` |
| **`KalshiProvider`** · T1<br>`list_series()` `list_markets()` `list_all_markets()` `get_candlesticks()` `get_order_book()` | CFTC-regulated contracts: `KXFED` (Fed funds after each meeting), `KXRECSSNBER`, `KXCPIYOY`, `KXU3`, `KXGDP`, `KXINX`, `KXWTI`, `KXBTC` | US macro prints, per-meeting Fed odds, index and commodity ranges; the second venue that cross-checks Polymarket | Real-time. No keyword search over markets: find the series with `list_series()` (always pass `category`), then list it. An unknown series returns an empty list, not an error. A book with no orders has `yes_probability` `None`, not 50%. `KXFED` strikes are "upper bound above X%" thresholds: a ladder to read across, not one number. `list_markets()` is one page (`limit` rows, not in date order): use `list_all_markets()` for a whole series. `kalshi_signal()` quotes the nearest open event (the next meeting) and puts its strike ladder in `output.notes`; pass `event_ticker` (e.g. KXFED-27MAR) for a later one |
| **`ForecastCrowdProvider`** · T3<br>`search()` `search_manifold()` `search_metaculus()` | Crowd forecasts on the events the real-money venues price: Manifold (play-money markets with a binary probability and a trader count) and Metaculus (matching questions and their forecaster count) | A second opinion to set against a Polymarket or Kalshi price, or the only number there is when no real-money contract exists. `crowd_forecast_signal()` builds the cards | Real-time. **Play money and reputation, not dollars: never the anchor of a call.** Metaculus withholds its community prediction from anonymous clients: `probability` is `None` there, which means not published, not 0%. Under 20 forecasters `is_thin` is true. Match resolution terms and deadline before comparing with a contract |

### Rates, the Fed and dollar liquidity

| Source · entry points | Reads | Reach for it when | Cadence · traps |
|---|---|---|---|
| **`FedFundsFuturesProvider`** · T1<br>`get_fed_rate_path()` | Implied policy rate per contract month from CBOT fed funds futures; cuts or hikes priced in 25 bp steps; 7d / 30d repricing | Anything about the Fed: how many cuts, the terminal rate, whether a data release moved the path | Daily settle. **A monthly average rate, not per-meeting odds**: use Kalshi `KXFED` for one meeting. Pass `current_effr` (NY Fed) so moves are measured from today's rate. This replaces FedWatch: CME blocks automated clients, so never call `CMEFedWatchProvider` |
| **`USTreasuryProvider`** · T2<br>`latest_yield_curve()` `list_yield_curve()` | The full nominal and real (TIPS) curve; any spread between two tenors | Curve shape and inversion, term premium, the real-rate anchor behind any valuation | Daily, after the US close. `date` is `MM/DD/YYYY`. The real curve starts at 5Y. Re-steepening out of an inversion is the late-cycle warning, not the inversion itself |
| **`FredProvider`** · T1–3<br>`get_series()` `get_many()` | A whitelist of market-priced series: `BAMLH0A0HYM2` (high-yield OAS), `BAMLC0A0CM` (IG OAS), `T10YIE` / `T5YIFR` (inflation expectations), `DFII10` (real yield), `T10Y2Y`, `DGS2` / `DGS10`, `SOFR`, `NFCI`, `MORTGAGE30US`, `WALCL`; baselines `GDPNOW`, `SAHMREALTIME` | Credit stress, inflation expectations, real rates, financial conditions: the backbone of a macro or valuation read | Daily series lag one day. `NFCI`, `WALCL`, `MORTGAGE30US` are weekly; `SAHMREALTIME` is monthly, so it has no 7d change (use `change_vs_previous`). OAS is in percent: 3.60 = 360 bp. `GDPNOW` is dated by quarter start: an old date on a current value. Other ids raise `ValueError` on purpose (CPI and payrolls are statistics, not prices) |
| **`NyFedProvider`** · T2<br>`get_reference_rates()` `get_reverse_repo()` `get_standing_repo()` `get_rate_history()` | Overnight funding: SOFR / EFFR with percentiles and volume; cash parked at the Fed (ON RRP); banks borrowing from it (SRF) | Liquidity and funding stress, "is QT biting", quarter-end squeezes; the EFFR anchor for the Fed path | Rates print the morning after; facility results the same day. Amounts are dollars, not millions. SRF is normally near zero, so sustained usage is the signal. RRP near zero means the buffer is spent |
| **`FiscalDataProvider`** · T2<br>`get_tga_balance()` `get_auction_demand()` `list_auctions()` | Treasury cash (TGA) and auction demand: bid-to-cover, high yield, indirect vs dealer share | Dollar liquidity being drained or released; "does the world still want US duration"; debt-ceiling dynamics | TGA lags 1–2 business days. Auctions are events: the latest 10Y can be weeks old and still be the current reading. A rising dealer share is weak demand. A reopening counts under its original term |

### Equities, volatility and positioning

| Source · entry points | Reads | Reach for it when | Cadence · traps |
|---|---|---|---|
| **`YahooPriceProvider`** · T1<br>`get_history()` | Daily / weekly / monthly OHLCV for almost anything listed: US stocks and ETFs, `=F` futures, `=X` FX, `^VIX`, `^MOVE`, `DX-Y.NYB`, `BTC-USD`, `0700.HK`, `600519.SS`, `RHM.DE` | Any single name, sector ETF, commodity or currency; relative strength between two assets; realized volatility to set against implied | Uses `yfinance` when installed, else Yahoo's keyless chart endpoint (same daily bars; say which in a footnote if adjusted closes matter). During market hours the last bar is the session in progress. FX and indices report zero volume. For a dated price card, use `yahoo_signal()` |
| **`YFinanceProvider`** · T1<br>`get_expirations()` `get_chain()` | A US options chain with Greeks: ATM IV, `implied_move()`, put/call volume and OI ratios, `max_pain()`, per-strike delta | The best probability source for one US stock or ETF: the expected range into earnings or an event, crash odds (the absolute put delta approximates the chance of finishing below that strike), whether premium is rich (IV vs realized) | Needs `yfinance`. `get_expirations()` returns an object, not a list: the dates are its `.expirations` tuple. The default expiry is the nearest, often 0DTE with no Greeks: pick one 2–6 weeks out, or the first one after the event. Before the US open Yahoo sends bid 0 / ask 0: `atm_iv` and `implied_move()` are then `None` and `quote_warning` says why. Report options as unavailable and retry in regular hours; never quote an IV from an unquoted chain |
| **`CboeProvider`** · T1–2<br>`get_vix_term_structure()` `get_put_call_ratios()` `get_vx_futures()` `get_index_history()` | Index-option fear pricing: the VIX family (`VIX9D` to `VIX1Y`), `SKEW`, `VVIX`, the VIX / VIX3M ratio, equity put/call, the VX futures curve | US equity risk, crash-hedging demand, "is this a panic or a drift" | End-of-day: today's files fill in after the close. Backwardation (VIX above VIX3M) is acute stress and rare. Put/call is a one-day reading with no trend. Check `source`: index history can fall back to Yahoo |
| **`CftcCotProvider`** · T2<br>`list_reports()` `get_financial_positioning()` | Who holds the futures. COT: managed money vs producers in physical commodities. TFF: asset managers vs leveraged funds in `ES`, `NQ`, `ZN`, `ZT`, `DX`, `6J`, `6E`, `VX`, `BTC` | Crowding and squeeze risk; whether a move is owned by fast money or real money | **Weekly: positions as of Tuesday, released Friday.** A card is 3–10 days old by design, so never read it as today's flow. `list_reports()` covers physical commodities only and is empty for index, rate and FX futures: use `get_financial_positioning()`. About 5 s per call |
| **`FinraProvider`** · T2<br>`get_short_volume()` `get_short_volume_history()` `get_many()` | The share of a US ticker's off-exchange volume that was sold short, per day | Single-stock pressure: is selling aggressive relative to the name's own recent sessions | **Daily short-sale volume, not short interest** (the outstanding position, published twice a month, is not here). 40–50% is ordinary market-making. Compare a ticker only with its own history. Posts in the US evening |
| **`EdgarProvider`** · T1<br>`get_form4_trades()` `get_insider_transactions()` `search_filings()` | Insiders' own money: open-market buys and sales in dollars and the 10b5-1 share; filing cadence; full-text filing search | Any US-listed company: a conviction check against the price. Filing search verifies a fact | Trades are filed within two business days. Most sales are scheduled (10b5-1) and say little; an open-market **buy** is the rare, strong signal. The window is the last N filings, not a period: check `filings_failed`. `get_insider_transactions()` gives cadence only, no direction |
| **`FearGreedProvider`** · T2<br>`get_index()` | CNN's composite of seven price gauges (momentum, breadth, put/call, junk-bond demand, VIX, safe haven), 0–100 | A one-line sentiment read; contrarian only at the extremes (below 25, above 75) | Daily. It is built from signals you may already hold (VIX, put/call, junk bonds): never count it as independent confirmation |

### Crypto and compute

| Source · entry points | Reads | Reach for it when | Cadence · traps |
|---|---|---|---|
| **`HyperliquidProvider`** · T1<br>`get_predicted_fundings()` `get_asset()` `get_assets()` `list_assets()` | Perp funding on Binance, Bybit and Hyperliquid side by side; open interest; 24x7 perps on crypto, US stocks and commodities (`NVDA`, `GOLD`) | Crypto leverage and crowding; what a stock or gold is doing over a weekend or overnight, before the cash open | Live quotes with **no history: `trend n/a`**. Compare `annualized_pct` only, since venues fund on different intervals. Stock perps are small: read `open_interest_usd` before trusting the mark |
| **`DeribitProvider`** · T1<br>`get_futures_term_structure()` `get_option_chain()` `get_order_book()` | BTC / ETH futures basis and option IV by strike | Crypto risk appetite (annualized basis), the expected range, tail pricing | Real-time. BTC and ETH only. `mark_iv` is already in percent (85.2). The default chain is the nearest expiry |
| **`DefiLlamaProvider`** · T1<br>`get_stablecoin_supply()` `get_chain_tvl()` `list_chains()` | Stablecoin net mint or burn (dollars entering or leaving crypto) and DeFi TVL | Telling real inflows from leverage: is a rally funded by new dollars | Daily. Mint / burn is the clean flow. TVL moves with token prices, so a falling TVL in a falling market is mostly price |
| **`CoinGeckoProvider`** · T1<br>`get_prices()` `get_global()` `list_markets()` | Spot price, market cap, 24h volume, BTC dominance, rank, distance from the all-time high | The breadth of a crypto move (alt season or BTC only); any token beyond BTC and ETH | Real-time. Takes CoinGecko ids (`bitcoin`), not tickers. Roughly 10–30 calls a minute: one or two per batch |
| **`GpuSpotProvider`** · T1<br>`get_spot_prices()` `get_vast_quote()` `get_akash_quote()` | Live rental asks for `H100`, `H200`, `A100`, `RTX 4090`, `RTX 5090` on Vast.ai and Akash: the spot price of AI compute | AI-bubble and capex questions, GPU supply and demand, NVDA and neocloud theses: is compute scarce or glutted | **A thin spot market with no history: `trend n/a`.** It is a level, never a trend. Always report `n` beside the price; `is_thin` (n below 10) is indicative only. Hyperscaler contract pricing is not in it. The two venues are different products, so expect a gap |
| **`GpuCloudProvider`** · T1<br>`get_quotes()` `get_quote()` `list_gpus()` | On-demand rental list prices for `H100`, `H200` and `B200` (SXM builds) across dozens of clouds, via UnitedCompute: the cheapest cloud, the median cloud, and how many have stock | The rate card to set against the spot marketplaces: is a glut reaching list prices, or is spot being dumped while contracts hold | **List prices with no history: `trend n/a`.** One row per provider and tier, not volume-weighted; reserved and enterprise pricing is absent. Report `n` and the cloud count beside the price; `is_thin` (under 5 clouds) is indicative only. `feed_stale` is the source's own flag |
| **`OpenRouterProvider`** · T1<br>`get_token_prices()` `list_models()` | The list price of intelligence: USD per million tokens for the newest text models of eight frontier labs (GPT, Claude, Gemini, DeepSeek, Llama, Grok, Mistral, Qwen), as a median, a floor and a flagship tier | AI-bubble and pricing-power questions: is inference a commodity racing to cost, or does the frontier still charge a premium | **List prices with no history: `trend n/a`.** Enterprise discounts, batch tiers and prompt caching are not in them. The blended price assumes three input tokens per output token (`blended_usd_per_mtok`). Compare fetches weeks apart, never hours |
| **`CryptoOiProvider`** · T1–2<br>`get_open_interest()` `get_many()` `get_venue()` | Perp open interest in coins and dollars and OI-weighted funding for `BTC`, `ETH` and `SOL`, summed over OKX, Bybit and Binance | How much leverage is standing in crypto and who pays for it: a rally with rising open interest and funding is levered, one without is spot-led | Live quotes with no history: `trend n/a`. **Every exchange fences off some country** (Binance answers a US address with HTTP 451, Bybit with 403), so the sum covers the venues that answered. Read `coverage_note` ("Binance geo-blocked (451), aggregated OKX+Bybit") and never compare a partial total with a full one. It raises only when no venue answers |
| **`DefiYieldsProvider`** · T1<br>`get_stablecoin_lending_rates()` | The supply APY on USDC and USDT in the main Ethereum markets of Aave v3 and Compound v3, and their deposit-weighted rate: the on-chain overnight dollar rate | Crypto leverage demand with no exchange in the middle. Set it against SOFR (the derived DeFi-minus-SOFR card): far above means a leverage boom, below means nobody is borrowing | Refreshed about hourly and dated by the fetch. `apy_base` is the organic rate paid by borrowers; token incentives are excluded. The 7d / 30d changes are DefiLlama's own, in percentage points. Side markets (Prime, Horizon) are ignored on purpose |
| **`BtcMiningProvider`** · T2<br>`get_snapshot()` `get_hashrate()` `get_difficulty_adjustment()` `get_fees()` | Bitcoin's physical layer from mempool.space: network hashrate (7-day average, EH/s), the expected next difficulty adjustment, and the next-block fee rate in sat/vB | Miner economics and on-chain demand: is hashrate leaving (capitulation), is block space contested, is the chain busy or empty while the price moves | Hashrate is an estimate from block times: read the 7-day average, never one daily print. The difficulty number is a live forecast that moves until the retarget. Fees are a live quote (`trend n/a`); 1 sat/vB is an empty mempool, not a broken feed |

### China

| Source · entry points | Reads | Reach for it when | Cadence · traps |
|---|---|---|---|
| **`EastmoneyProvider`** · T1<br>`get_quote()` `get_fund_flow()` `list_sector_fund_flow()` `get_history()` | A-share quotes and valuation; **order-size fund flow** (institutional `main_net` vs retail); industry and concept boards ranked by institutional inflow | Any mainland stock, ETF or sector: "is big money buying X", "which sector is money rotating into" | Pass the bare 6-digit code. Fund flow posts **after the close**: intraday you are reading yesterday. No prediction market and no US-style options chain covers A-shares, so a probability must be derived and labelled as derived. Amounts are CNY |
| **`ChinaMacroProvider`** · T1–2<br>`get_snapshot()` `get_bond_yields()` `get_cny_fixing()` `get_cnh_spread()` `get_futures()` `get_margin_balance()` `get_stock_connect()` | China's own pricing: CGB 10Y / 1Y yields, the PBoC fixing, the CNH−CNY spread, iron ore and rebar, margin balance, Stock Connect | China growth and deflation, the yuan, property and steel demand, retail leverage, capital-flow pressure | **Northbound Stock Connect is no longer disclosed: `northbound_net_cny` is `None`. That is "not published", not zero and not "no inflow".** Southbound is live. ChinaMoney serves about one month of yields, so `delta_30d` can be `None`. Futures are live quotes (`trend n/a`). `get_snapshot()` returns partial data: read `errors` |
| **`ChinaFuturesProvider`** · T1<br>`get_quotes()` `get_quote()` | Main-contract China futures through Eastmoney: `EC` (Shanghai to Europe container freight), `LC` (lithium carbonate), `LH` (live hogs), `RB` (rebar), plus `HC`, `I`, `JM`, `CU` and `SC` | Global box freight and Red Sea disruption, the battery chain, China's food inflation, construction and steel demand, the onshore copper and crude price | Live quotes with no history: `trend n/a`; the day's move is against the previous settlement. Codes are main-continuous aliases that roll by themselves. A product with no price or no volume is dropped into `errors`, never returned as a number; before the 09:00 Beijing open, products without a night session come back blank. Prices are CNY (EC in index points) |

### Real assets: energy, freight, metals

| Source · entry points | Reads | Reach for it when | Cadence · traps |
|---|---|---|---|
| **`RealAssetsProvider`** · T1<br>`get_series()` `get_many()` | Five keyless Yahoo series with their units attached: `TTF=F` (Dutch gas, EUR/MWh), `BDRY` (dry bulk freight futures ETF), `SRUUF` and `U-UN.TO` (physical uranium trust), `^SKEW` (S&P 500 tail-hedging demand) | Energy security and European gas, seaborne trade, the nuclear build-out, and whether crash protection is being bought | Daily closes with three months of history, so cards carry 7d / 30d changes. TTF is in euros per MWh, not dollars. BDRY is a fund: roll cost is in the price. The uranium trust trades at a premium or discount to its metal. SKEW is not a volatility level. Any other ticker raises `ValueError`: use `yahoo_signal()` |
| **`SgeGoldProvider`** · T1<br>`get_premium()` `get_quote()` | Au99.99 spot on the Shanghai Gold Exchange (CNY per gram) and its premium over COMEX gold, in percent and USD per ounce, converted at onshore USD/CNY | Who is driving gold: a Shanghai premium means Chinese physical demand is outrunning import quotas, a discount means the rally is someone else's | Live quote with no history: `trend n/a`. The international legs are read at the minute of the last Shanghai trade; when no bar is within 30 minutes `is_time_matched` is false and the premium is indicative only (see `leg_gap_seconds`). It compares with front-month futures, not London spot, so a small basis is in it |

### Slow baselines and verification

| Source · entry points | Reads | Reach for it when | Cadence · traps |
|---|---|---|---|
| **`BisProvider`** · T3<br>`get_policy_rates()` `get_credit_to_gdp()` | Central-bank policy rates across countries; the credit-to-GDP gap | The cross-country rate regime; the base rate for "is this a credit bubble" | Monthly / quarterly. It returns the **gap** (deviation from trend), not the ratio. The euro area is `XM` |
| **`WorldBankProvider`** · T3<br>`get_indicator()` | Annual GDP, growth, inflation, trade and population by country | Structural context and cross-country scale for long-horizon questions | Annual, lagging one to two years; the latest year is often `None`. Never a timing signal |
| **`ZillowProvider`** · T3<br>`get_rent_index()` `get_home_value_index()` `get_series()` | Zillow's national indexes: ZORI (typical asking rent) and ZHVI (typical home value), monthly, with `mom_pct` and `yoy_pct` computed | US shelter inflation ahead of the CPI (asking rents lead CPI shelter by 6 to 12 months); housing as an input to a recession or rate-cut call | **Monthly, published mid-month for the month before: a card is 3 to 7 weeks old by design.** ZORI is not seasonally adjusted, so read the year-over-year rate, not month-over-month. National row only. A base rate, never a timing signal |
| **`WebSearchProvider`** · T4<br>`search()` `fetch_page()` | Text. Also the only route to priced data with no feed here: sovereign CDS, freight rates, war-risk premia | Verifying a date, a contract's resolution terms, or what a catalyst was; fetching a quoted market level and citing it | Searches are spaced about 2 s apart. A level found on the web needs its source and date. An article's opinion is never evidence |

## Composing a read

Compositions to adapt, not checklists. Drop what the question does not need; add what it does.

- **US single stock** ("NVDA 还能买吗"): price card · options chain (implied move, put delta) · Form 4 · FINRA short volume · sector ETF for relative strength · the physical price behind the story (GPU spot for NVDA, crude positioning for an oil major) · the weekend perp when the cash market is shut.
- **A-share or sector** ("主力在买宁德时代吗"): Eastmoney quote, fund flow and sector flow · a Yahoo `.SS` / `.SZ` price card · margin balance and CGB yield · FXI and the CNH−CNY spread for the offshore view. The probability is derived, never quoted.
- **Hong Kong name**: Yahoo `.HK` card · southbound Stock Connect · CNH−CNY spread · options on the US-listed ADR or closest peer.
- **Macro odds** ("recession next year?"): the contract on both venues · a Manifold crowd forecast as the second opinion · curve · high-yield OAS · the Fed path · copper/gold · TFF positioning · Zillow asking rents when the question turns on inflation.
- **Crypto**: spot · cross-venue funding · exchange open interest · the DeFi dollar rate against SOFR · stablecoin mint · hashrate and fees · Deribit basis and IV · CME bitcoin positioning · price-target contracts.
- **AI compute and tokens** ("AI 是泡沫吗"): GPU spot asks against the multi-cloud rate card (H100 / H200 / B200) · frontier token prices (median, floor, flagship) · NVDA price, shorts and insiders · Nasdaq positioning · credit.
- **Energy, shipping, nuclear** ("红海还堵吗", "uranium"): Brent and WTI · TTF gas · BDRY and the `EC` freight future · the uranium trust against miners (URA) · crude positioning · the event contract if one exists.
- **Gold**: COMEX price · real yield and breakeven · the Shanghai premium (who is buying) · managed-money positioning · gold/silver.
- **Long-tail or cross-domain** ("会打台海吗", "will this merger close"): search both prediction venues with two or three phrasings · name the assets that would move if it were true (a defence ETF, TSM, the yuan, oil, the target's share price against the offer) and check whether they have moved · use the web only for terms and dates. If nothing prices it, say exactly that and give the nearest proxies.

## Data honesty

| On the card or result | It means | You must |
|---|---|---|
| `as of YYYY-MM-DD` | The data date from the source, not the fetch time | Carry it into the evidence table. Yesterday's close is not "today" |
| `rising` / `falling` / `flat` | The 7d change (30d when there is no 7d) after a noise band | Use the word as printed. `flat` is not "edging up". For the longer trend quote the 30d number itself |
| `[STALE]` | Older than the source's normal cadence: the feed stalled | Flag it (⚠️) in the table, down-weight it, never present it as the current reading, never let it carry the call alone |
| `trend n/a` | The source has no history (GPU asks and cloud list prices, token prices, perp marks, funding, exchange open interest, put/call, China futures, the Shanghai premium, crowd forecasts) | Report the level only. No trend words and no inferred direction |
| `UNAVAILABLE`, `result.errors`, a raised `ProviderError` | The signal did not arrive | Say it is missing and what it would have shown. Retry once or substitute a named source. **Never fill the gap with a remembered or estimated number** |
| `None`, or an empty list | Not published, or nothing matched | Treat it as unknown, never as zero. No contract is not a 0% probability |

- **No arithmetic by eye.** A change, average, ratio or volatility that no card carries is computed in code (`series_card()`, `ratio_card()`, the object's own properties) and quoted from the output. Never derive it from a column of observations.
- **Memory is not data.** A price you did not fetch in this session is a price you do not know.
- **Thin is a fact, so report it:** volume, open interest and `n` belong next to the number they qualify.
- Write money as `USD 1.2B`, not with a dollar sign: paired dollar signs render as LaTeX in many clients.

## Cross-market divergence

The most valuable sentence in a report is *"market A says X, market B says Y, and here is why."* Look for it on purpose:

| Set against each other | What a gap tells you |
|---|---|
| Event odds ↔ rates and credit (recession contract vs `T10Y2Y`, high-yield OAS, cuts priced) | A thin contract chasing headlines, or a slow bond market. Depth wins; credit usually leads equities |
| Kalshi `KXFED` ↔ fed funds futures | One thing priced on two venues: a gap means one is thin or stale. Say which |
| Equity volatility ↔ credit (VIX and its term structure vs OAS, HYG/IEF) | Vol up with calm credit is a positioning scare. Credit widening under a low VIX is complacency: trust credit |
| Fast money ↔ real money (TFF leveraged funds vs asset managers) | A crowded leveraged side facing real money is squeeze fuel |
| Price ↔ insiders ↔ shorts (a stock vs Form 4, FINRA short volume, options) | A falling price with open-market insider buying is a different story from one with heavy unscheduled selling |
| Narrative ↔ physical price (AI equities vs H100 spot; stimulus headlines vs iron ore and CGB yields) | The commodity nobody can spin is the check on the story |
| GPU spot ↔ cloud rate card ↔ token price (H100 on Vast.ai vs the median cloud; flagship vs floor token prices) | Spot far under the rate card is a glut that has not reached contracts yet. A collapsing token floor under a firm flagship tier is commoditisation at the bottom with pricing power on top: capex is justified only by the top |
| Paper ↔ physical in freight and uranium (shipping and miner equities vs `EC`, BDRY and the uranium trust) | Equities front-run the story; the freight future and the metal are the story. Miners up with flat metal is a narrative bid |
| Shanghai ↔ COMEX gold (the Shanghai premium vs the dollar price and COT positioning) | A rally with a Shanghai discount is Western paper demand; a premium with flat managed money is Chinese physical buying |
| Exchange leverage ↔ on-chain rate ↔ SOFR (open interest and funding vs the DeFi supply rate) | Funding and the DeFi rate both far above SOFR is a leverage boom on every venue. High funding with a DeFi rate under SOFR is an exchange-only squeeze |
| Asking rent ↔ rate pricing (Zillow rent year over year vs cuts priced and `T5YIFR`) | Rents re-accelerating while the market prices cuts means one of them is early: shelter is the slowest part of the CPI |
| Real money ↔ crowd (Polymarket or Kalshi vs Manifold) | Money and forecasters disagreeing by more than 5 points is usually a thin contract or different resolution terms. Check both before calling it mispricing |
| Leverage ↔ inflows (funding and open interest vs stablecoin net mint) | A rally on funding without mint is leverage, and fragile |
| Onshore ↔ offshore (CNH−CNY, A-share fund flow vs FXI and Hong Kong) | Locals and foreigners are pricing different risks |
| Gold ↔ real yields | Gold rising with real yields is a buyer who ignores carry: central banks, or fear |
| Cash close ↔ 24x7 perp | A weekend gap is news the cash market has not priced yet. Check open interest first |

Resolve a gap in this order: **same thing?** (resolution terms, horizon) → **same date?** (`as_of`) → **depth?** (volume, open interest, `n`) → **who trades it?** (hedgers, speculators, insiders) → if both still stand, they are describing one regime from two sides, so name it. Never average two markets and never count votes.

## The report

Write it in the user's language. Scale it to the question: a quick question gets a tight version, but these five parts are never dropped or merged into prose.

1. **Bottom line.** The call in one or two sentences, with a number and a horizon: an implied probability, a range, or "priced at X". Say whether the number is *quoted* (a contract trades it) or *derived* (inferred from options, spreads or positioning), and give a derived number as a range, not a point.
2. **Evidence table.** One row per signal, strongest tier first; readings copied from the cards. (The rows below only show the format.)

   | Signal | Reading | As of | Fresh | Tier | What it prices |
   |---|---|---|---|---|---|
   | High-yield OAS | 3.60%, 7d +0.09pp, rising | 2026-12-08 | ✅ | 1 | Credit stress building from a tight base |
   | S&P 500 futures, leveraged funds net | −248,360 contracts, falling | 2026-12-01 | ✅ weekly | 2 | Fast money adding to shorts |
   | H100 spot, Vast.ai median | USD 3.25 per GPU-hour, n=19 | 2026-12-09 | ✅ live, trend n/a | 1 | A level only: thin market |

3. **Key divergences.** Where the signals disagree, which one you believe, and why.
4. **Falsification triggers.** At least three observable conditions, each tied to a signal you can re-fetch here, and at least one that would flip the call.

   | Watch | Now | Trigger | If it hits |
   |---|---|---|---|
   | High-yield OAS | 3.60% | above 5.00% | Credit confirms the slowdown: recession odds reprice higher |

5. **Gaps and caveats.** Unavailable signals, stale cards, thin markets, anything you could not check. One line each, then the sources used and the fetch date.

**Probability discipline.** A liquid contract that prices the question is the anchor: move away from it only for a stated reason from another tier. With no contract (single stocks, A-shares, most long-tail questions), derive a range from the options-implied move, positioning and spreads, and show the derivation in one line. If the market does not price the question at all, that is the answer: say so and give the nearest proxies. Report what is priced and where you would be wrong; do not issue buy or sell instructions as certainties.

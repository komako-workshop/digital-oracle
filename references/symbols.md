# Symbol Directory

Symbols verified against `YahooPriceProvider` (Yahoo Finance notation). Fetch with
`yahoo.get_history(PriceHistoryQuery(symbol=..., interval="d" | "w" | "m", limit=N))`.
China A-shares have their own section at the end — they go through `EastmoneyProvider`.

## Precious metals

| Symbol | Instrument | What it signals |
|--------|-----------|-----------------|
| `GC=F` | Gold futures | Core safe haven; tail-risk pricing |
| `SI=F` | Silver futures | Safe haven plus industrial demand (solar, electronics, defense) |

**Ratio:** Gold/Silver = `GC=F` / `SI=F`. Rising = pure safe-haven bid; falling =
industrial demand or speculative heat. Long-run median ≈ 70; above 100 in panics,
below 50 in manias.

## Energy

| Symbol | Instrument | What it signals |
|--------|-----------|-----------------|
| `CL=F` | WTI crude futures | Supply disruption / geopolitical conflict proxy |
| `BZ=F` | Brent crude futures | International oil benchmark |
| `NG=F` | US natural gas futures | North American energy balance |
| `TTF=F` | Dutch TTF gas futures | European energy security. Quoted in EUR/MWh; `RealAssetsProvider` carries the unit |
| `BDRY` | Dry bulk freight futures ETF | Seaborne bulk trade: a tradable Baltic Dry proxy (`RealAssetsProvider`) |
| `BWET` | Crude tanker freight futures ETF | Tanker rates: oil on the water, rerouting and sanctions |

## Grains

| Symbol | Instrument | What it signals |
|--------|-----------|-----------------|
| `ZW=F` | Wheat futures | Black Sea corridor / war persistence |
| `ZC=F` | Corn futures | Global food balance |
| `ZS=F` | Soybean futures | South America / China trade |

## Industrial metals

| Symbol | Instrument | What it signals |
|--------|-----------|-----------------|
| `HG=F` | Copper futures | Barometer of global industrial activity |

**Ratio:** Copper/Gold = `HG=F` / `GC=F` × 1000. Falling = risk-off (industrial
demand weaker than safe-haven demand); rising = risk-on.

## Volatility, rates and credit

| Symbol | Instrument | What it signals |
|--------|-----------|-----------------|
| `^VIX` | CBOE Volatility Index | Equity implied volatility; short-term fear |
| `^MOVE` | ICE BofA MOVE Index | Treasury implied volatility |
| `^TNX` | 10-year Treasury yield | Quick rate read (use `USTreasuryProvider` for the full curve) |
| `HYG` | iShares High Yield Corporate Bond ETF | Credit risk appetite; falls when spreads widen |
| `TLT` | iShares 20+ Year Treasury ETF | Long-duration rate expectations |
| `VIXY` | ProShares VIX Short-Term Futures ETF | Tradable VIX proxy |

## US equity indices and sectors

| Symbol | Instrument | What it signals |
|--------|-----------|-----------------|
| `SPY` / `^GSPC` | S&P 500 ETF / index | US equities overall |
| `QQQ` | Nasdaq 100 ETF | Large-cap tech |
| `SMH` / `SOXX` | Semiconductor ETFs | AI / chip cycle |
| `XLY` | Consumer Discretionary | Cyclical appetite |
| `XLP` | Consumer Staples | Defensive rotation |
| `XLU` | Utilities | Defensive rotation |

Defensive rotation = `XLP` and `XLU` outperforming `XLY`.

## Defense

| Symbol | Instrument | What it signals |
|--------|-----------|-----------------|
| `LMT` | Lockheed Martin | Largest US defense contractor |
| `RTX` | RTX (Raytheon) | Missiles / air defense |
| `GD` | General Dynamics | Naval / land systems |
| `NOC` | Northrop Grumman | Stealth / space |
| `ITA` | iShares US Aerospace & Defense ETF | US defense sector |
| `XAR` | SPDR S&P Aerospace & Defense ETF | Equal-weight defense |
| `PPA` | Invesco Aerospace & Defense ETF | Alternative defense basket |
| `RHM.DE` | Rheinmetall | European rearmament flagship |
| `BA.L` | BAE Systems | UK defense |
| `HO.PA` | Thales | French defense |
| `SAAB-B.ST` | Saab | Swedish defense |

## Uranium and nuclear

| Symbol | Instrument | What it signals |
|--------|-----------|-----------------|
| `CCJ` | Cameco | Largest listed uranium miner |
| `UEC` | Uranium Energy Corp | US uranium |
| `URA` | Uranium miners ETF | The equity side of the nuclear trade |
| `SRUUF` / `U-UN.TO` | Sprott Physical Uranium Trust (USD OTC / CAD Toronto) | Holds only U3O8: a daily proxy for the uranium price (`RealAssetsProvider`) |

Spot uranium itself has no Yahoo symbol. The physical trust is the nearest daily
price; it trades at a premium or discount to its metal. For the published spot
level, web search "uranium spot price".

## Currencies

| Symbol | Pair | What it signals |
|--------|------|-----------------|
| `DX-Y.NYB` | US Dollar Index (DXY) | Broad dollar strength |
| `EURUSD=X` | EUR/USD | Relative US–Europe strength |
| `USDJPY=X` | USD/JPY | Yen: classic safe haven, also rate-differential driven |
| `USDCHF=X` | USD/CHF | Franc: the purest safe haven; falling = flight to safety |
| `USDCNY=X` | USD/CNY | China capital flows; falling = yuan strength = inflows |
| `USDTWD=X` | USD/TWD | Taiwan risk |
| `USDRUB=X` | USD/RUB | Sanction pressure / energy revenue |
| `GBPUSD=X` | GBP/USD | UK economy |

FX pairs report zero volume on Yahoo — FX is an OTC market.

## Country and region ETFs

| Symbol | Instrument | What it signals |
|--------|-----------|-----------------|
| `FXI` | iShares China Large-Cap ETF | Foreign risk pricing of Chinese assets |
| `EWY` | iShares MSCI South Korea ETF | Korea / peninsula risk |
| `EWZ` | iShares MSCI Brazil ETF | Brazil / emerging markets |
| `EWA` | iShares MSCI Australia ETF | Commodity economy |
| `TSM` | TSMC ADR | Taiwan Strait risk priced into one company |

## Crypto

| Symbol | Instrument | Note |
|--------|-----------|------|
| `BTC-USD` / `ETH-USD` | Spot history | Use `CoinGeckoProvider` for market cap and dominance, `DeribitProvider` for derivatives |

## China A-shares (EastmoneyProvider — bare 6-digit code)

The exchange is inferred from the code prefix; no suffix needed. To put an
A-share on the same axis as a US comparable, `YahooPriceProvider` also serves
them with `.SS` (Shanghai) / `.SZ` (Shenzhen) suffixes.

| Code range | Exchange | Board | Example |
|------------|----------|-------|---------|
| `600xxx` `601xxx` `603xxx` `605xxx` | Shanghai | Main board | `600519` Kweichow Moutai |
| `688xxx` | Shanghai | STAR Market | `688981` SMIC |
| `000xxx` `001xxx` `002xxx` `003xxx` | Shenzhen | Main board | `000977` Inspur |
| `300xxx` `301xxx` | Shenzhen | ChiNext | `300750` CATL |
| `51xxxx` `58xxxx` | Shanghai | ETF | `510300` CSI 300 ETF |
| `15xxxx` `16xxxx` | Shenzhen | ETF / LOF | `159915` ChiNext ETF |
| `43xxxx` `83xxxx` `87xxxx` `920xxx` | Beijing | BSE | `920819` |

**Sector codes** come back from `list_sector_fund_flow()` and look like `BK1036`
(semiconductors); there is no list to maintain by hand.

**Offshore cross-checks**

| Symbol | Instrument | What it signals |
|--------|-----------|-----------------|
| `FXI` | iShares China Large-Cap ETF | Foreign risk appetite toward China |
| `USDCNY=X` | USD/CNY | Capital-flow direction |
| `SOXX` | iShares Semiconductor ETF | US read-through for A-share semiconductors |

## China futures (ChinaFuturesProvider — product code)

| Code | Product | What it signals |
|------|---------|-----------------|
| `EC` | Container freight index, Europe line (INE) | Shanghai-to-Europe box rates: goods trade, Red Sea / Suez disruption |
| `LC` | Lithium carbonate (GFEX) | EV and energy-storage demand against mine supply |
| `LH` | Live hogs (DCE) | The swing item in China's CPI |
| `RB` / `HC` | Rebar / hot-rolled coil (SHFE) | Construction and manufacturing steel demand |
| `I` / `JM` | Iron ore / coking coal (DCE) | Steelmaking inputs |
| `CU` / `SC` | Copper (SHFE) / crude oil (INE) | The onshore side of the global benchmarks |

## Compute, tokens and on-chain rates (no ticker: call the provider)

| Data | Provider | What it signals |
|------|----------|-----------------|
| H100 / H200 / B200 on-demand price across clouds | `GpuCloudProvider` | The cloud rate card for AI compute |
| Frontier LLM price per million tokens | `OpenRouterProvider` | Pricing power, or commoditisation, in inference |
| BTC / ETH / SOL perp open interest and funding | `CryptoOiProvider` | Leverage standing on OKX, Bybit and Binance |
| USDC / USDT supply APY on Aave v3 and Compound v3 | `DefiYieldsProvider` | The on-chain dollar rate, to set against SOFR |
| Bitcoin hashrate, difficulty, fees | `BtcMiningProvider` | Miner economics and on-chain demand |
| Au99.99 and the Shanghai premium | `SgeGoldProvider` | Chinese physical gold demand against COMEX |
| US asking rent and home value | `ZillowProvider` | Shelter inflation ahead of the CPI |

## Still needs web search

Trading data with no structured source here. Fetch with `WebSearchProvider`.

| Data | Search phrase | What it signals |
|------|---------------|-----------------|
| Sovereign CDS | "[country] sovereign CDS 5 year spread" | Direct pricing of default / war risk |
| Baltic Dry Index (the index level itself) | "Baltic Dry Index current" | Global shipping activity; `BDRY` and the `EC` future are the tradable proxies |
| War risk premium | "war risk insurance premium shipping [region]" | Insurers' price for a conflict zone |
| Uranium spot | "uranium spot price" | Nuclear fuel cycle |

Since v1.2 several series that used to need a search have a structured source —
see [providers.md](providers.md): high-yield and investment-grade OAS, breakeven
inflation and real yields (`FredProvider`, e.g. `BAMLH0A0HYM2`), VIX3M / SKEW /
put-call ratios (`CboeProvider`), SOFR and reverse-repo usage (`NyFedProvider`),
the Fed funds implied path (`FedFundsFuturesProvider`), China government bond
yields and onshore iron ore / rebar (`ChinaMacroProvider`). Since v2.0 the same
is true of freight (`BDRY`, the `EC` container-freight future), a daily uranium
proxy, European gas with its unit, GPU cloud prices and LLM token prices.

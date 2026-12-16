**English** | [中文](README.zh-CN.md)

<p align="center">
  <a href="https://oracle.komako.me">
    <img src="assets/banner.svg" width="100%" alt="Digital Oracle — Don't read news. Read market prices. 34 live zero-API-key financial data sources.">
  </a>
</p>

**A prediction market and macro forecasting skill for AI agents. Compare Polymarket and Kalshi odds with signals from 34 financial data sources.**

[![Tests (CI)](https://github.com/komako-workshop/digital-oracle/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/komako-workshop/digital-oracle/actions/workflows/ci.yml)
[![Nightly Live Sources](https://github.com/komako-workshop/digital-oracle/actions/workflows/live-smoke.yml/badge.svg?branch=main)](https://github.com/komako-workshop/digital-oracle/actions/workflows/live-smoke.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Providers](https://img.shields.io/badge/data%20providers-34-orange.svg)](#provider-matrix)
[![API keys](https://img.shields.io/badge/API%20keys-none-brightgreen.svg)](#provider-matrix)
[![Works with](https://img.shields.io/badge/works%20with-Claude%20Code%20%7C%20Cursor%20%7C%20Codex%20%7C%20OpenClaw%20%7C%20Gemini%20CLI-8A2BE2.svg)](#install)

**Try it** · [Ask a question in your browser](https://oracle.komako.me/) · [Compare Polymarket and Kalshi recession contracts](#example-output)

> Compare US recession contracts on Polymarket and Kalshi. Show the settlement rules, give an example where the outcomes differ, and check high-yield credit spreads for signs of stress.

Digital Oracle checks the deadlines and settlement rules before comparing prices. Your agent gets dated signal cards with changes calculated in Python where history is available. It flags stale readings, explains disagreements and tells you what would change its assessment. Thin markets can mislead, even when the quote is fresh.

## Install

Three ways in. All are free, and none needs an API key or a third-party package.

| | Way | Best for | What you do |
|---|---|---|---|
| **1** | [Hosted MCP](#1-hosted-mcp-nothing-to-install) | Trying it in a minute: Claude, Cursor, OpenClaw | Paste one URL |
| **2** | [Local MCP server](#2-local-mcp-server-one-line) | Any MCP client, on your own network | One `uvx` line |
| **3** | [Agent skill / CLI](#3-agent-skill--cli) | The full method: evidence tiers, the signal atlas, the report contract | `npx skills add` |

Ways 1 and 2 give your agent the data as tools. Way 3 adds [`SKILL.md`](SKILL.md), which teaches it how to reason from that data to a probability. They combine well.

### 1. Hosted MCP: nothing to install

Paste this URL where your client adds a remote MCP server (Claude: Settings → Connectors; Cursor and OpenClaw: MCP settings):

```text
https://oracle.komako.me/mcp
```

> **Opening with v2.0.** This is a free, rate-limited test endpoint that goes live alongside the v2.0 release. Until it answers, use way 2: it is the same server, running on your machine.

### 2. Local MCP server: one line

```bash
uvx --from git+https://github.com/komako-workshop/digital-oracle digital-oracle mcp
```

That is the whole server: standard library only, no SDK, nothing else downloaded. Add it to any client that takes the standard `mcpServers` block (Claude Desktop, Cursor, OpenClaw and others):

```json
{
  "mcpServers": {
    "digital-oracle": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/komako-workshop/digital-oracle", "digital-oracle", "mcp"]
    }
  }
}
```

<details>
<summary>Claude Code, Codex, and running without <code>uvx</code></summary>

**Claude Code**

```bash
claude mcp add digital-oracle -- uvx --from git+https://github.com/komako-workshop/digital-oracle digital-oracle mcp
```

**Codex** (`~/.codex/config.toml`)

```toml
[mcp_servers.digital-oracle]
command = "uvx"
args = ["--from", "git+https://github.com/komako-workshop/digital-oracle", "digital-oracle", "mcp"]
```

**From a checkout or a `pip install`** the command is `digital-oracle mcp` (or `python -m digital_oracle mcp`); use that as `command` / `args`.

**Options chains** are the one thing that needs a package. Add `--with yfinance` after `uvx` to enable them; everything else, including Yahoo price history, works without it.

</details>

The tools your agent gets are described under [MCP server](#mcp-server).

### 3. Agent skill / CLI

```bash
npx skills add komako-workshop/digital-oracle
```

That one command works for Claude Code, Cursor, Codex, Gemini CLI and [other agents](https://skills.sh) — add `-a claude-code` (or another agent name) to target one, `-g` to install for every project.

<details>
<summary>Other ways to install the skill</summary>

**OpenClaw**

```bash
clawhub install digital-oracle
```

**Manual (Claude Code shown; any agent that reads `SKILL.md` works the same way)**

```bash
git clone https://github.com/komako-workshop/digital-oracle.git ~/.claude/skills/digital-oracle
```

**Or just tell your agent**

> Clone https://github.com/komako-workshop/digital-oracle and follow its SKILL.md.

</details>

**Requirements:** Python 3.10+. Thirty-two of the thirty-four providers — and all signal cards, topic snapshots, the CLI and the MCP server — run on the standard library alone. The two Yahoo providers are the only ones that touch a third-party package, and only one of them needs it: `YahooPriceProvider` uses `yfinance` when it is installed and otherwise falls back to Yahoo's keyless chart endpoint on its own; options chains through `YFinanceProvider` do need it. The skill uses [`uv`](https://docs.astral.sh/uv/) to supply it on the fly (`uv run --no-project --with yfinance …`, where `--no-project` stops `uv` from building a `.venv` inside the skill folder); `pip install yfinance` works too.

Want the Python package and the `digital-oracle` command without an agent? See [Python package & CLI](#python-package--cli).

## What's new in v2.0.0

**The real-world price atlas.** v1.2 read what financial markets price. v2.0 adds the prices of the things those markets are arguing about: a GPU-hour, a million tokens, a container to Rotterdam, a megawatt-hour of gas, an ounce of gold in Shanghai, a month of rent.

- **A built-in MCP server.** `digital-oracle mcp` serves the snapshots, all 34 sources and a cross-venue prediction-market search to any MCP client, over stdio or Streamable HTTP, on the standard library alone. See [Install](#install) and [MCP server](#mcp-server).
- **No optional package is required to get started.** Without `yfinance`, `YahooPriceProvider` now falls back to Yahoo's keyless chart endpoint instead of raising, and `YFinanceProvider` (options chains) fails with one line that says what to install.
- **Ten new keyless providers (24 → 34).** See the [provider matrix](#provider-matrix).
  - **AI compute and tokens:** `GpuCloudProvider` (H100 / H200 / B200 on-demand prices across dozens of clouds: cheapest and median) and `OpenRouterProvider` (frontier LLM list prices per million tokens: median, floor, flagship tier).
  - **Crypto leverage:** `CryptoOiProvider` (BTC / ETH / SOL perp open interest and OI-weighted funding over OKX, Bybit and Binance), `DefiYieldsProvider` (Aave v3 / Compound v3 USDC and USDT supply APY: the on-chain dollar rate) and `BtcMiningProvider` (hashrate, next difficulty adjustment, fees).
  - **Gold and China:** `SgeGoldProvider` (Au99.99 and the Shanghai premium over COMEX in percent and USD/oz, with the legs matched in time) and `ChinaFuturesProvider` (main contracts: `EC` container freight, `LC` lithium carbonate, `LH` live hogs, `RB` rebar and five more).
  - **Energy, freight, housing, crowd:** `RealAssetsProvider` (TTF gas, the BDRY dry-bulk ETF, the physical uranium trust, CBOE SKEW), `ZillowProvider` (national rent and home-value indexes with MoM / YoY) and `ForecastCrowdProvider` (Manifold and Metaculus, to set against real-money odds).
- **Ten new signal factories and two derived cards.** `gpu_cloud_signal`, `token_price_signal`, `crypto_oi_signal`, `defi_yield_signal`, `btc_mining_signal`, `shanghai_gold_signal`, `china_futures_signal`, `real_asset_signal`, `zillow_signal`, `crowd_forecast_signal`; plus `defi_sofr_spread_card` (the on-chain dollar rate minus SOFR) and `forecast_gap_card` (real money minus crowd).
- **A ninth preset topic, `energy_shipping`,** and the new sources wired into `ai_bubble`, `gold`, `btc_crypto`, `recession`, `fed_rates`, `china_macro` and `geopolitics`. See [preset topic snapshots](#preset-topic-snapshots).
- **Degradation is part of the contract.** No network reaches every crypto exchange (Binance answers a US address with HTTP 451, Bybit with 403), so the open-interest aggregate sums the venues that answered and says so on every card: `Binance geo-blocked (451), aggregated OKX+Bybit`. A China future with no price or no volume is dropped, never returned as a number. Metaculus withholds its community prediction from anonymous clients, so those questions are listed without a probability instead of being given one.
- **[`SKILL.md`](SKILL.md) routes by a 34-row atlas** with new cross-market checks: GPU spot against the cloud rate card and token prices, paper against physical in freight and uranium, Shanghai against COMEX gold, exchange leverage against the on-chain rate and SOFR, asking rents against the rate path, real money against the crowd.

Everything from v1.2 still imports and behaves the same, there is still no API key anywhere, and the new providers are standard library only. The major version marks the widened scope, not a breaking change.

## What's new in v1.2.2

- Polymarket probability history now uses Data API v2. Upgrade if the retired history endpoint returns HTTP 410. The Python call still accepts `fidelity` in minutes.
- Hyperliquid funding lookups now handle mixed-case symbols such as `kPEPE` ([#3](https://github.com/komako-workshop/digital-oracle/pull/3)).

## What's new in v1.2.0

- **Ten new keyless providers (14 → 24).** Credit spreads, breakevens and real yields (FRED), the VIX family and put/call ratios (Cboe), dollar-liquidity plumbing (NY Fed, Treasury cash and auctions), cross-exchange funding and 24x7 stock perps (Hyperliquid), stablecoin flows (DefiLlama), GPU rental prices (Vast.ai, Akash), China's own markets (ChinaMoney, Sina, Eastmoney), short-sale volume (FINRA) and the Fed path from fed funds futures. See the [provider matrix](#provider-matrix).
- **More from the existing providers.** `CftcCotProvider.get_financial_positioning` reads the TFF report — asset managers vs leveraged funds in ES, NQ, ZN, ZT, DX, 6J, 6E, VX and BTC futures. `EdgarProvider.get_form4_trades` parses Form 4 XML into dollar amounts. `KalshiProvider.get_candlesticks` and `PolymarketProvider.get_price_history` give the 7- and 30-day trend of a probability, not just its level.
- **A rewritten [`SKILL.md`](SKILL.md).** The step-by-step playbook is gone. The agent now routes by a signal atlas with one row per source (what each source reads, when to reach for it, how fresh it is and how it misleads), weighs evidence by tier, hunts for divergences between markets, and ends every report with falsification triggers.
- **[Signal cards](#signal-cards).** One deterministic record per signal: value, data date, staleness flag, 7d / 30d change, direction.
- **[Preset topic snapshots](#preset-topic-snapshots).** `snapshot("recession")` gathers the right signals for eight common questions in one parallel call.
- **[Python package & CLI](#python-package--cli).** `pip install .`, then `digital-oracle snapshot gold`.
- **[Freshness-aware health check](#verify-it-yourself).** The live smoke now reports `STALE` when a feed answers but has quietly stopped updating, and `UNREACHABLE` when a host never answers; CI runs the offline suite on Python 3.10–3.13 and a nightly job runs the live check and publishes a ledger.

Everything from v1.1 still imports and behaves the same, and there is still no API key anywhere.

### v1.2.1 fixes

Three bugs found by installing the skill into an empty environment and asking it real questions:

- **No made-up options numbers before the open.** Before the US open Yahoo serves options with bid 0 / ask 0, and v1.2.0 turned that into an "ATM IV" of 0.78% and an expected move of 0. Now `atm_iv` and `implied_move()` are `None` and `chain.quote_warning` says why; unquoted contracts carry no IV or Greeks.
- **`kalshi_signal("KXFED")` answers about the next meeting.** It used to read the first 100 contracts and pick the most-traded one — a meeting a year out. It now pages through the whole series, quotes the nearest open event and reports that event's strike ladder in the notes; `event_ticker=` picks another meeting, and `KalshiProvider.list_all_markets` follows the cursor for you.
- **`uv run --no-project --with yfinance`.** Without `--no-project`, `uv` built a `.venv` inside the installed skill folder.

## What it can answer

- "What's the probability of a US recession by the end of next year?"
- "Is AI in a bubble?"
- "Is now a good time to buy gold?"
- "Will China blockade Taiwan?"
- "Has Bitcoin bottomed?"
- "Is NVDA options premium overpriced?"
- "Is institutional money flowing into Chinese semiconductors?"

If a market is pricing the outcome, the skill can read the price.

## Example output

### Why did Polymarket and Kalshi price US recession risk 5.5 percentage points apart?

On December 9, 2026, the Kalshi midpoint was **27%** and Polymarket quoted **32.5%**. The contracts cover different periods and use different tests. Combining the quotes into a probability range for a recession starting in 2027 would be misleading.

The readings come from a December 9 report. We checked the rules and revised the interpretation on December 14. Each contract links to the exchange's current terms.

| Contract | What qualifies for a Yes |
|---|---|
| [Kalshi KXRECSSNBER-27](https://api.elections.kalshi.com/trade-api/v2/markets/KXRECSSNBER-27) | Two consecutive quarters of negative annualized US real GDP growth from Q4 2026 through Q4 2027. Kalshi uses the Bureau of Economic Analysis (BEA) advance estimate for each quarter. Q4 2026 and Q1 2027 count as a pair. |
| [Polymarket US recession by end of 2027](https://gamma-api.polymarket.com/markets/slug/us-recession-by-end-of-2027-20260807185409760) | Two consecutive quarters of negative US real GDP growth from Q2 2025 through Q4 2027. The previous quarter can use the latest revision available at the time. A Yes also follows if the National Bureau of Economic Research (NBER) announces by the BEA’s Q4 2027 advance release that a US recession occurred at any point in 2025, 2026 or 2027. |

**Suppose the NBER announces a 2027 recession by the deadline, but no two consecutive BEA advance estimates in Kalshi's window show a contraction.** Polymarket settles Yes and Kalshi settles No. The rules explain how outcomes can diverge. The prices alone cannot tell us how much of the gap came from those rules.

### Evidence

Freshness is relative to December 9, 2026. Changes use percentage points (pp) or basis points (bp).

| Signal | Reading | As of | Fresh | Tier | Interpretation |
|--------|---------|-------|-------|------|----------------|
| Kalshi `KXRECSSNBER-27` "Recession in 2027?" | 27% (bid 26 / ask 28), 1.26M contracts | 2026-12-09 | ✅ | 1 | Two consecutive declines in real GDP on first release |
| Polymarket "US recession by end of 2027?" | 32.5%, 7d −2.00pp, 30d +5.00pp | 2026-12-09 | ✅ thin (USD 68.8K) | 1 | Longer window and an additional NBER condition |
| Kalshi "Recession in 2026?" | 1.5%, flat | 2026-12-09 | ✅ | 1 | Separate 2026 contract |
| Fed funds futures, June 2027 | 4.67%, +78 bp vs EFFR 3.89% = 3.1 hikes priced | 2026-12-09 | ✅ | 1 | Implied rate above the prevailing effective rate |
| High-yield OAS | 3.60%, 7d +0.09pp, rising | 2026-12-08 | ✅ | 1 | Credit spreads widened 9 basis points in a week |
| 10Y − 2Y spread | 0.18pp, 30d −0.17pp, falling | 2026-12-08 | ✅ | 2 | Flatter curve, still positive |
| VIX / VIX3M | 0.957x, rising (VIX 21.83) | 2026-12-08 | ✅ | 2 | Near-term volatility below three-month volatility |
| S&P 500 futures, leveraged funds net | −248,360 contracts, 7d −15,923, falling | 2026-12-01 | ✅ weekly | 2 | Leveraged funds added to net shorts |
| Copper / gold ratio (x1000) | 1.48x, falling | 2026-12-09 | ✅ | 2 | Copper weakened relative to gold |
| Sahm rule | −0.03pp, flat | 2026-11-01 | ✅ monthly | 3 | Below the 0.50 percentage point threshold |

Sources for the December 9 report include Kalshi, Polymarket, CBOT fed funds futures, FRED, Cboe, CFTC and Yahoo Finance.

### Key divergences

High-yield spreads widened 9 basis points in the week to December 8. The Polymarket quote fell 2 percentage points in the week to December 9. The two windows differ by a day, so the data cannot establish which market moved first. With only $68,800 traded on Polymarket, liquidity could also affect short-term moves. The December 1 CFTC positions predate that week.

### Falsification triggers

These thresholds prompt a review of the analysis. The contracts settle under the rules above.

| Watch | At the time | Review trigger | What to check next |
|---|---|---|---|
| High-yield OAS | 3.60% | Above 5.00% | Has credit stress spread across sectors? |
| VIX / VIX3M | 0.957 | Above 1.02 | Does demand for near-term hedging persist? |
| June 2027 fed funds futures | About 3.1 hikes priced | Cuts priced instead | Do inflation or labor data explain the change? |
| Kalshi 2027 contract | 27% | Below 15% | Check recent trades, bid–ask spreads and GDP advance estimates. |

## Signal cards

A language model asked to compare 4.998% with 4.997% will sometimes call it "rising". So the arithmetic never reaches the model: every signal is turned into a `SignalCard` in code, and the model is told to quote it.

- `id`, `source`, `title` — what the signal is and where it came from
- `latest`, `unit` — the value, with its unit (`%`, `bp`, `USD`, `contracts`, `x` …)
- `as_of` — the **data date** from the source, never the fetch time
- `stale` — `True` when `as_of` is older than that source's normal publishing cadence allows (roughly a week for a daily series, two for a weekly one); rendered as a `[STALE]` badge
- `delta_7d`, `delta_30d` — change against the last observation on or before 7 and 30 days earlier; `None` when the source has no history that far back, never a stretched window
- `direction` — `rising`, `falling`, `flat` or `unknown`. A deadband decides `flat`: 0.02 percentage points for yields and rates, 2 bp for spreads quoted in bp, 0.5% of the level for prices and amounts. A move from 4.998% to 4.997% is **flat**, guaranteed
- `context` — the source's own caveat or reading aid (sample size, regime, what the level means)
- `summary_line` — all of the above as one line, the form the model sees

```python
from digital_oracle import FredProvider, series_card, format_cards_for_prompt

hy = FredProvider().get_series("BAMLH0A0HYM2")          # ICE BofA high-yield OAS, no key
card = series_card("hy_oas", "FRED BAMLH0A0HYM2", hy.title, hy.observations, hy.unit)

print(card.direction, card.stale)     # rising False
print(format_cards_for_prompt([card]))
```

```text
SIGNAL CARDS — values, dates, changes and directions are computed deterministically in code. Dates are data dates, not fetch time. [STALE] = older than the source's normal cadence; 'flat' = change inside the noise band.
- US High Yield OAS: 3.60% (as of 2026-12-08, FRED BAMLH0A0HYM2) | 7d +0.090pp | 30d +0.180pp | rising
```

`make_card(...)` builds a card from numbers you already have; `series_card(...)` builds one from a dated series and works out the changes itself; `card.to_dict()` is JSON-ready.

**Derived cards** combine two sources on matching dates, again in code: the 2s10s curve slope, 10Y breakeven inflation, the 10Y TIPS real yield, VIX / VIX3M term structure, copper / gold, gold / silver, HYG / IEF (credit vs duration), high-yield OAS with its one-year range, the China–US 10Y yield spread, and US net liquidity (Fed assets − TGA − ON RRP).

## Preset topic snapshots

For nine questions that come up constantly, the signal selection is already done. One call fetches everything in parallel and returns cards:

| Topic | Question | What it reads |
|-------|----------|---------------|
| `recession` | Is a US recession being priced? | Curve slope, credit spreads, the Sahm rule, GDPNow, financial conditions, copper/gold, the recession contract and the Manifold crowd forecast, Zillow rent and home values, dry-bulk freight |
| `fed_rates` | What is the market pricing for the Fed? | Fed funds futures path, overnight rates, the 2-year yield, breakevens, real yields, 2Y auction demand, Treasury positioning, the Kalshi Fed market, Zillow asking rents |
| `gold` | What is driving gold, and is the move crowded? | Gold and silver, real yields, breakevens, speculative positioning, the dollar, the 24x7 gold perpetual, the Shanghai premium over COMEX |
| `btc_crypto` | Is leverage or real money driving crypto? | BTC price, cross-exchange funding, perp open interest on OKX / Bybit / Binance, the DeFi dollar rate against SOFR, hashrate and fees, stablecoin mint/burn, DeFi TVL, CME positioning, dollar liquidity |
| `ai_bubble` | Is AI a bubble? What do the prices of compute and of a token say? | GPU rental prices on the spot marketplaces (H100 / A100 / RTX 4090) and across clouds (H100 / H200 / B200), frontier LLM token prices, NVDA cash and 24x7 perp, short-sale volume, insider selling, Nasdaq positioning, credit spreads |
| `china_macro` | What are China's own markets saying about growth and the yuan? | CGB yields, the yuan fixing and CNH/CNY spread, iron ore and rebar, margin leverage, copper, the CN–US yield gap, container freight / lithium / hog / rebar futures, Shanghai gold |
| `us_equities` | How stretched is US equity risk? | S&P 500, the VIX family and term structure, put/call, VIX futures, S&P and Nasdaq positioning, Fear & Greed, credit, liquidity |
| `geopolitics` | Is geopolitical risk being priced, or just talked about? | Oil, European gas (TTF), gold, defense stocks, tail-risk pricing, dollar and yen positioning, the conflict contracts on Polymarket |
| `energy_shipping` | What are energy, freight and uranium pricing: supply shock, demand, or calm? | Brent and WTI and their spread, TTF and Henry Hub gas, dry-bulk freight (BDRY), China container-freight and crude futures, the uranium trust against miners, tanker freight, SKEW and VIX, crude positioning |

```python
from digital_oracle import snapshot, list_topics

print([topic.id for topic in list_topics()])

result = snapshot("ai_bubble")       # one parallel fetch; standard library only

result.cards                         # list[SignalCard], one per signal
result.derived_cards                 # cross-market cards (ratios, spreads)
result.errors                        # {signal: message} for whatever did not come back
result.to_markdown()                 # the report below
result.to_prompt()                   # card lines only, for a model prompt
result.to_dict()                     # JSON-ready
```

Abridged from a real run on 2026-12-09 (17 cards in 3 seconds; long context trimmed with `…`):

```text
# Digital Oracle snapshot: AI bubble

**Is AI a bubble? What does the price of compute say?**

Generated 2026-12-09T20:39:24Z in 3.0s · 15 signal cards · 2 derived · 0 stale · 0 unavailable

## Signal cards

- H100 spot rental, median: 3.40 USD/GPU-hr (as of 2026-12-09, vast.ai) | trend n/a | p25 $2.92 / p75 $3.74; n=16 offers (verified hosts only; 13 unverified offers excluded); thin spot market, excludes hyperscaler contracts; live ask, no history yet
- H100 spot rental, median: 2.56 USD/GPU-hr (as of 2026-12-09, akash) | trend n/a | min $2.55 / max $3.16; n=56 GPUs listed, 9 free …
- NVIDIA share price: $129.5 (as of 2026-12-09, Yahoo NVDA) | 7d -$22.20 | 30d -$49.15 | falling | 7d -14.6%; 30d -27.5%
- NVDA perpetual (24x7) mark price: $129.6 (as of 2026-12-09, Hyperliquid) | trend n/a | 24h -0.4%; funding +5.5% ann.; OI $364.6M …
- NVDA short-sale volume ratio: 31.47% (as of 2026-12-08, FINRA Reg SHO) | 7d -10.23pp | falling | 5-session avg 33.2%; short 36.0M of 114.4M shares; off-exchange volume only; 40-50% is normal market-making, not short interest
- NVDA insider open-market net (last 10 filings): -$319.1M (as of 2026-12-04, SEC EDGAR Form 4) | trend n/a | buys $0 in 0 lines; sales $319.1M in 20 lines; 6% of sales under 10b5-1 plans …
- E-mini Nasdaq-100 futures: leveraged funds net: -18,061 contracts (as of 2026-12-01, CFTC TFF) | 7d -9,124 contracts | 30d -28,134 contracts | falling | asset managers net +82,414 (1w -4,056); OI 311,327 …
- AI market: AI bubble burst in 2026?: 42.35% (as of 2026-12-09, Polymarket) | 7d +32.55pp | 30d +34.80pp | rising | volume $4.0M; ends 2027-01-01 …

## Derived cross-market cards

- VIX / VIX3M term structure: 0.957x (as of 2026-12-08, CBOE) | 7d +0.038x | 30d -0.086x | rising | contango: near-term vol below 3-month, the calm default; VIX 21.83 vs VIX3M 22.82
- US high-yield OAS: 3.60% (as of 2026-12-08, FRED BAMLH0A0HYM2) | 7d +0.090pp | 30d +0.180pp | rising | normal; 1y range 2.60-3.77%. Widening leads equity drawdowns
```

A snapshot is the evidence, not the answer: the skill still has to reason from these cards to a probability. `trend n/a` means the source publishes only a live value (GPU asks, perp marks), so there is no 7- or 30-day change to report — the card says so instead of inventing one.

## Python package & CLI

The skill needs no installation beyond `npx skills add`. To use the same code as a library or from a shell, install it from a checkout:

```bash
git clone https://github.com/komako-workshop/digital-oracle.git && cd digital-oracle
pip install .                  # core: standard library only, no dependencies
pip install ".[yfinance]"      # adds YFinanceProvider (options chains); YahooPriceProvider then uses yfinance too
```

```bash
digital-oracle topics                          # the nine preset topics
digital-oracle snapshot recession              # live signal cards as Markdown
digital-oracle snapshot gold --json            # the same, machine-readable
digital-oracle snapshot ai_bubble --prompt     # card lines only, for a model prompt
digital-oracle smoke                           # live health check of every source
digital-oracle smoke --only fred --only cboe   # just these providers
digital-oracle smoke --strict --json           # exit 1 on any unexpected non-PASS; JSON on stdout, table on stderr
digital-oracle smoke --strict --allow-blocked --jobs 4 --check-timeout 45 --summary ledger.md   # the nightly CI form
digital-oracle smoke --list                    # provider names accepted by --only
digital-oracle mcp                             # MCP server on stdio, for a local agent
digital-oracle mcp --transport http --host 127.0.0.1 --port 8010   # MCP over Streamable HTTP
```

`python -m digital_oracle …` is equivalent, and works from a checkout without installing anything.

## MCP server

`digital-oracle mcp` is a [Model Context Protocol](https://modelcontextprotocol.io) server written against the standard library: JSON-RPC 2.0 over stdio, or Streamable HTTP (`POST /mcp`, `GET /health`). It speaks protocol revisions `2024-11-05`, `2025-03-26` and `2025-06-18`, and adds no dependency to the package. [Install](#install) shows how to connect a client.

Every tool answers in compact JSON that starts with a `summary_line`, so an agent can read one line and decide whether it needs the rest:

- **`oracle_list_topics`**: the nine preset topics and the signals each one gathers.
- **`oracle_snapshot`** (`topic`): one topic's full deck, gathered live and in parallel: signal cards, derived cross-market cards, divergence hints (pairs moving against their usual relationship) and the signals that could not be fetched. Accepts aliases such as `btc`, `ai-bubble`, `china`.
- **`oracle_list_providers`** (`provider`): the 34 sources with what each reads and whether it is callable here; name one to get its actions and parameters.
- **`oracle_signal`** (`provider`, `action`, `params`): any provider method or signal factory, by name. `provider=fred, action=fred_signal, params={"series_id": "T10Y2Y"}` returns a card; `provider=kalshi, action=list_markets, params={"series_ticker": "KXFED"}` returns the data, with raw payloads dropped and long lists trimmed.
- **`oracle_search_predictions`** (`query`, `limit`): Polymarket and Kalshi (real money) and Manifold (play money) searched in parallel, odds side by side, with a reminder that the top matches may not be the same question.
- **`oracle_history`** (`action`, `metric_id`, `market_id`, `days`): recorded price history from a SQLite store. Listed only when the server was started with `--history-db` and the file exists.

A source that fails is reported as unavailable with its error; it is never filled in, and it never takes the server down.

**Serving it over HTTP.** The HTTP transport is stateless, so it sits behind any reverse proxy. It is built to be put on the internet:

```bash
digital-oracle mcp --transport http --host 127.0.0.1 --port 8010 --allow-origin '*' --client-ip-header X-Real-IP --rate-limit-per-hour 60 --usage-log /var/log/oracle-mcp-usage.jsonl --history-db /var/lib/oracle-history/prices.sqlite
```

| Flag | What it does |
|---|---|
| `--rate-limit-per-hour N` | Tool calls per client address per hour (per /64 for IPv6). Over it the answer is HTTP 429 with `Retry-After`. The handshake and `tools/list` are not charged |
| `--usage-log PATH` | One JSON line per tool call: `ts`, `tool`, `args_summary`, `ok`, `duration_ms`, `ip_hash`. The address is never written: `ip_hash` is a salted hash. Parameter values are not logged, only their names; a search query is kept, cut to 80 characters, with e-mail addresses, key-shaped strings and long numbers masked |
| `--history-db PATH` | A SQLite price-history store (`runs`, `series_points`, `prediction_books`), opened read-only. Enables `oracle_history` |
| `--allow-origin ORIGIN` | Browser origins allowed to call the server (CORS). Default: loopback pages only, which is what stops a website from reaching a local server. `'*'` opens it for a public endpoint. Clients that send no `Origin` are never affected |
| `--client-ip-header NAME` | The header your reverse proxy sets to the client address, so the rate limit counts real clients and not the proxy |
| `--cache-ttl SECONDS` | Identical live calls are answered from memory for this long (default 60) |

Tool reference, a reverse-proxy example and the privacy details: [references/mcp.md](references/mcp.md).

## Provider matrix

Thirty-four providers, all free, **none needs an API key**. Status is from the live smoke test in this repo; the date is the newest data point each source returned. The first 24 rows were last recorded on 2026-12-09 from a US residential network, the ten v2.0 rows on 2026-12-16 from a Philippine residential line.

| Provider | Source | What you get | Dependency | Live (data date) |
|----------|--------|--------------|------------|:----------------:|
| `PolymarketProvider` | Polymarket | Event contracts, probabilities, order books, full-text search, probability history (7d / 30d trend) | stdlib | ✅ 2026-12-09 |
| `KalshiProvider` | Kalshi | US-regulated contracts: Fed path, recession, CPI, index ranges, elections; daily candlesticks (7d / 30d trend) | stdlib | ✅ 2026-12-09 |
| `YahooPriceProvider` | Yahoo Finance | OHLCV for stocks, ETFs, FX, futures, indices (`^VIX`, `^MOVE`, DXY) | `yfinance` (optional: falls back to stdlib) | ✅ 2026-12-09 |
| `YFinanceProvider` | Yahoo Finance | US options chains: IV, Greeks, put/call ratio, max pain, implied move | `yfinance` | ✅ live chain |
| `DeribitProvider` | Deribit | Crypto futures term structure, option chains, order books | stdlib | ✅ real-time |
| `USTreasuryProvider` | US Treasury | Nominal and real yield curves, breakeven inflation | stdlib | ✅ 2026-12-08 |
| `CftcCotProvider` | CFTC | Commitments of Traders: speculative vs commercial positioning in commodities; TFF report for financial futures (asset managers vs leveraged funds in ES, NQ, ZN, ZT, DX, 6J, 6E, VX, BTC) | stdlib | ✅ 2026-12-01 |
| `CoinGeckoProvider` | CoinGecko | Crypto prices, market cap, BTC dominance | stdlib | ✅ real-time |
| `EdgarProvider` | SEC EDGAR | Insider Form 4 filing cadence, parsed Form 4 trades in dollars (buys, sales, 10b5-1 share), full-text filing search | stdlib | ✅ 2026-12-04 |
| `BisProvider` | BIS | Central bank policy rates, credit-to-GDP gap | stdlib | ✅ monthly / quarterly |
| `WorldBankProvider` | World Bank | GDP, inflation, trade, population | stdlib | ✅ annual |
| `FearGreedProvider` | CNN | Fear & Greed Index (composite of seven price signals) | stdlib | ✅ 2026-12-09 |
| `EastmoneyProvider` | Eastmoney + Tencent | China A-share quotes, OHLCV, order-size fund flow, sector rotation | stdlib | ✅ 2026-12-09 |
| `WebSearchProvider` | DuckDuckGo | Search and page text for data with no structured source (CDS, freight) | stdlib | ✅ live search |
| `FredProvider` | FRED (St. Louis Fed), keyless chart CSV | Curated market-priced series: high-yield and investment-grade OAS, 10Y breakeven, 5y5y forward inflation, 10Y TIPS real yield, 2s10s, SOFR, NFCI, 30Y mortgage rate, GDPNow, Sahm rule, Fed balance sheet | stdlib | ✅ 2026-12-08 |
| `CboeProvider` | Cboe | VIX family history (VIX, VIX9D, VIX3M, VIX6M, VIX1Y, SKEW, VVIX), VIX / VIX3M term structure, put/call ratios, VX futures curve | stdlib | ✅ 2026-12-08 |
| `NyFedProvider` | New York Fed Markets API | SOFR, EFFR, OBFR, TGCR, BGCR with percentiles and volume; overnight reverse repo (ON RRP) and Standing Repo Facility usage | stdlib | ✅ 2026-12-09 |
| `FiscalDataProvider` | US Treasury FiscalData + TreasuryDirect | Treasury General Account balance; note and bond auction demand (bid-to-cover, high yield, indirect / direct / dealer share) | stdlib | ✅ 2026-12-08 |
| `HyperliquidProvider` | Hyperliquid | Predicted funding on Binance, Bybit and Hyperliquid side by side; perp open interest; 24x7 stock and commodity perps (NVDA, gold) | stdlib | ✅ real-time |
| `DefiLlamaProvider` | DefiLlama | Total stablecoin supply with 1d / 7d / 30d mint or burn, largest stablecoins, DeFi TVL by chain | stdlib | ✅ 2026-12-09 |
| `GpuSpotProvider` | Vast.ai + Akash | GPU rental asks (H100, H200, A100, RTX 4090, RTX 5090): median, p25 / p75 or min / max, sample size `n` | stdlib | ✅ 2026-12-09 |
| `ChinaMacroProvider` | ChinaMoney (CFETS) + Sina + Eastmoney + Yahoo | China government bond 10Y / 1Y yields, USD/CNY fixing, CNH−CNY spread, iron ore and rebar futures, margin-financing balance, Stock Connect southbound flow | stdlib | ✅ 2026-12-09 |
| `FinraProvider` | FINRA Reg SHO | Daily short-sale volume and ratio for any US ticker (off-exchange volume) | stdlib | ✅ 2026-12-08 |
| `FedFundsFuturesProvider` | CBOT 30-day fed funds futures (Yahoo chart API) | Market-implied Fed path: implied average rate per contract month, bp change vs today, 25 bp moves priced, 7d / 30d repricing | stdlib | ✅ 2026-12-09 |
| `OpenRouterProvider` | OpenRouter model catalogue | Frontier LLM list prices per million tokens (GPT, Claude, Gemini, DeepSeek, Llama, Grok, Mistral, Qwen): median, floor, flagship tier | stdlib | ✅ live table |
| `GpuCloudProvider` | UnitedCompute | On-demand GPU prices across dozens of clouds (H100, H200, B200, A100, RTX 4090 / 5090): cheapest, median, quartiles, clouds in stock | stdlib | ✅ 2026-12-16 |
| `CryptoOiProvider` | OKX + Bybit + Binance | BTC / ETH / SOL perp open interest and OI-weighted funding, aggregated over the venues reachable from your network, with the coverage stated | stdlib | ✅ real-time (1 of 3 venues from the Philippines) |
| `DefiYieldsProvider` | DefiLlama yields | Aave v3 and Compound v3 USDC / USDT supply APY on Ethereum, deposit-weighted, with 7d / 30d change | stdlib | ✅ hourly |
| `BtcMiningProvider` | mempool.space | Bitcoin hashrate (7-day average), expected next difficulty adjustment, recommended fees in sat/vB | stdlib | ✅ 2026-12-16 |
| `SgeGoldProvider` | Eastmoney (SGE) + Yahoo chart API | Au99.99 spot in CNY/g and the Shanghai premium over COMEX gold in percent and USD/oz, legs matched in time | stdlib | ✅ 2026-12-16 |
| `ChinaFuturesProvider` | Eastmoney | Main-contract China futures: container freight (EC), lithium carbonate (LC), live hogs (LH), rebar (RB), coil, iron ore, coking coal, copper, crude | stdlib | ✅ 2026-12-16 |
| `RealAssetsProvider` | Yahoo chart API | TTF gas (EUR/MWh), the BDRY dry-bulk ETF, the physical uranium trust (SRUUF, U-UN.TO), CBOE SKEW, each with 7d / 30d change | stdlib | ✅ 2026-12-15 |
| `ZillowProvider` | Zillow Research CSVs | National rent index (ZORI) and home-value index (ZHVI) with MoM and YoY rates | stdlib | ✅ 2026-10-31 (monthly) |
| `ForecastCrowdProvider` | Manifold + Metaculus | Crowd forecasts to set against real-money odds: Manifold play-money probabilities; Metaculus questions (probability withheld from anonymous clients) | stdlib | ✅ live search |

Not counted: `CMEFedWatchProvider` — CME blocks automated clients, so it is kept only for API compatibility; `FedFundsFuturesProvider` is the working replacement (Kalshi `KXFED` prices the same path meeting by meeting) — and `StooqProvider`, a legacy alias that forwards to Yahoo.

API details: [references/providers.md](references/providers.md) · Symbols: [references/symbols.md](references/symbols.md)

## How it works

There is no fixed playbook. [`SKILL.md`](SKILL.md) gives the agent a signal atlas and a few hard rules, and trusts it to route:

1. **Frame the question** — the variable, the horizon, and whether real money trades on it.
2. **Route by the atlas** — one row per source: what real-money signal it reads, when to reach for it, how fresh it is and how it misleads. The agent picks the 4–8 that price the question most directly; a single stock, an A-share and a macro call get different mixes. Preset topics are an optional shortcut, never a required first step.
3. **Fetch as signal cards** — in parallel through `gather()`; a failed source never sinks the others, and every number arrives computed in code with its data date.
4. **Weigh by evidence tier** — money on the line, then structure and positioning, then slow baselines. News and web text verify facts; they are never evidence of probability.
5. **Find the divergence** — where two markets price the same thing differently, and why both can be right. No majority voting.
6. **Report** — bottom line with an implied probability or range → evidence table with dates and freshness → key divergences → falsification triggers → gaps.

```python
from digital_oracle import (
    PolymarketProvider, PolymarketEventQuery,
    KalshiProvider, KalshiMarketQuery,
    USTreasuryProvider, FearGreedProvider, gather,
)

pm, kalshi, treasury = PolymarketProvider(), KalshiProvider(), USTreasuryProvider()

result = gather({
    "polymarket": lambda: pm.list_events(PolymarketEventQuery(slug_contains="recession", limit=5)),
    "kalshi": lambda: kalshi.list_markets(KalshiMarketQuery(series_ticker="KXRECSSNBER")),
    "curve": lambda: treasury.latest_yield_curve(),
    "sentiment": lambda: FearGreedProvider().get_index(),
}, timeout_seconds=60)

curve = result.get("curve")
print(curve.date, "10Y-2Y:", round(curve.spread("10Y", "2Y"), 2))
for market in result.get_or("kalshi", []):
    print(market.title, market.yes_probability)
print(result.errors)   # whatever did not come back, by label
```

Nothing has to be installed to run this — save it inside the repository, or run it from anywhere with `PYTHONPATH=/path/to/digital-oracle`. `pip install .` works too.

## Verify it yourself

```bash
python3 -m unittest discover -s tests      # 1,500+ offline tests, no network, a few seconds
digital-oracle smoke                       # every provider method against the real upstream
python3 scripts/live_smoke.py              # the same check from a checkout, nothing installed
python3 scripts/regression_runner.py all   # 18 end-to-end questions, 149 live calls
```

The live smoke tells you in one run which sources work from *your* network. Run it first if the agent seems stuck. Each check ends in one status:

| Status | Meaning |
|--------|---------|
| `PASS` | The call succeeded, the payload has the fields the code relies on, and dated data is fresh |
| `STALE` | The call worked, but the newest data point is older than that source normally publishes — a feed that quietly stopped |
| `SCHEMA-DRIFT` | The upstream answered, but the payload no longer parses or is hollow ("200 OK with every price empty") |
| `RATE-LIMITED` | HTTP 429, or an explicit throttle or CAPTCHA page |
| `GEO-BLOCKED` | HTTP 401 / 403 / 451, or an upstream that refuses automated clients |
| `UNREACHABLE` | No usable answer from the origin: timeout, connection reset, DNS, or a gateway answering HTTP 502 / 503 / 504 after the client's retries. From a datacenter address this is usually a silent block; from your own network it means the host is down |
| `FAIL` | Anything else: HTTP 404 or 500, an unexpected exception |
| `SKIPPED` | The optional dependency (`yfinance`) is not installed. Only the options checks need it |

`--strict` exits 1 when any check is not `PASS` or `SKIPPED`. There are two exceptions. `cme_fedwatch` is expected to be `GEO-BLOCKED` and is probed only so that a change is noticed. And each crypto exchange is probed on its own (`crypto_oi` `okx.` / `bybit.` / `binance.get_venue(BTC)`): every exchange fences off some country, so a network status on one of them is tolerated, while the aggregate check, which needs only one venue, has to pass. In the 2026-12-09 run from a US residential network every check passed apart from that expected block.

`GEO-BLOCKED`, `RATE-LIMITED` and `UNREACHABLE` describe the network the smoke ran from, not the code. Add `--allow-blocked` and they no longer fail a `--strict` run, while `STALE`, `SCHEMA-DRIFT` and `FAIL` still do, and so does a run in which fewer than half the checks pass. `--jobs N` runs providers side by side, `--check-timeout SECONDS` abandons a check that hangs, and `--summary FILE` writes the whole run as a Markdown ledger. A check that needs an earlier one (an order book needs a market from the listing) takes that check's status when it did not pass, so one blocked listing is not followed by a row of false alarms.

Two GitHub Actions workflows keep this honest; their badges are at the top of this page:

- [`ci.yml`](.github/workflows/ci.yml) (**Tests (CI)**) — on every push and pull request: byte-compile, the offline suite and a `pip install .` check on Python 3.10, 3.11, 3.12 and 3.13. No network, no secrets.
- [`live-smoke.yml`](.github/workflows/live-smoke.yml) (**Nightly Live Sources**) — nightly and on demand: `digital-oracle smoke --strict --allow-blocked`, with the ledger in the job summary and the full report uploaded as an artifact. It turns red only for `STALE`, `SCHEMA-DRIFT` or `FAIL`. GitHub-hosted runners sit on datacenter addresses: on the first run there (2026-12-09) 83 of 99 checks passed, and the only casualty was FRED, whose chart CSV never answers a datacenter address — reported as `UNREACHABLE` and tolerated, since the same checks pass from a home connection.

## Project layout

```
digital-oracle/
├── SKILL.md              # the skill: evidence tiers, 34-source signal atlas, report contract
├── pyproject.toml        # pip install . → the `digital-oracle` command; one optional extra
├── digital_oracle/       # Python package (import from the repo root, or pip install)
│   ├── providers/        # one module per data source
│   ├── cards.py          # SignalCard: deterministic values, dates, deltas, direction
│   ├── signals.py        # one function per signal → cards, shared by the topics
│   ├── snapshots.py      # snapshot(topic) presets; record / replay HTTP for tests
│   ├── cli.py            # digital-oracle topics | snapshot | smoke | mcp
│   ├── mcp_server.py     # MCP server: stdio and Streamable HTTP, standard library only
│   ├── catalog.py        # the 34 providers as callable, JSON-described actions
│   ├── predictions.py    # Polymarket + Kalshi + Manifold search, side by side
│   ├── history.py        # read-only SQLite price-history reader
│   ├── smoke.py          # live health check with freshness budgets
│   ├── http.py           # shared client: timeouts, retries, error translation
│   ├── concurrent.py     # gather() — parallel calls with partial-failure tolerance
│   └── cache.py          # in-process TTL cache
├── references/           # provider API reference, symbol directory, MCP server guide
├── scripts/              # live smoke wrapper, regression runner, per-provider demos
├── tests/                # offline unit tests and fixtures
└── .github/workflows/    # CI (offline suite) and nightly live smoke
```

Design choices: standard library first; every provider takes an injectable `http_client`; one failing source never breaks a batch; upstream drift is caught by tests that check values, not just "no exception".

## Limitations & disclaimer

- **Not financial advice.** This is a research tool that reports what markets are pricing. Markets are often wrong, and a probability is not a prediction. Do your own research; you alone are responsible for your decisions.
- **Prices are not truth.** Thin prediction markets can be moved by a single trader. Treat contracts with less than roughly 100K USD of volume as weak evidence.
- **Data latency varies.** Prediction markets, crypto, perps and GPU asks are real-time; Yahoo prices are daily bars (and can be delayed); Treasury curves, FRED, Cboe and NY Fed series post once per business day, usually for the previous session; FINRA short volume posts in the evening; the Treasury cash balance lags a business day or two; CFTC positioning is weekly with a three-day lag; A-share fund flow and margin balances post after the close; BIS and World Bank data lag by months to years. Every signal card carries its own data date for this reason.
- **GPU rental prices are a thin spot market.** A few dozen listed machines set each quote, hyperscaler contract pricing is not in it, and one host repricing can move the median. Read the level against the sample size `n` on the card, and the trend over weeks. There is no price history yet, so these cards have no 7d / 30d change.
- **Token and cloud GPU prices are list prices.** OpenRouter and UnitedCompute publish rate cards: enterprise discounts, reserved capacity and prompt caching are not in them, nothing is volume-weighted, and neither feed has history, so these cards are levels with no 7d / 30d change.
- **Exchange open interest is whatever your network can reach.** Binance answers a US address with HTTP 451 and Bybit with 403; other countries lose other venues. The aggregate names the venues it covers, and a two-venue total is not comparable with a three-venue one.
- **The Shanghai gold premium is against futures.** It compares Au99.99 with front-month COMEX at the onshore yuan, so it carries a small futures basis, and it is a live quote with no history. When the two legs cannot be matched within 30 minutes the card says so. The COMEX leg comes from a feed that runs about ten minutes behind, so in a fast market read anything inside roughly ±0.3% as parity.
- **China futures are live quotes only.** No history from this endpoint, and in the half hour before the 09:00 Beijing open Eastmoney blanks the products that have no night session (container freight, lithium, hogs): they are reported as dropped, not guessed.
- **Crowd forecasts are not money.** Manifold is play money and Metaculus is reputation; Metaculus does not publish its community prediction to anonymous clients, so only the question list comes back.
- **Zillow is monthly.** The indexes are published mid-month for the month before; the rent index is not seasonally adjusted, so use the year-over-year rate.
- **Short-sale volume is not short interest.** FINRA's daily file covers off-exchange volume only, and a ratio of 40–50% is ordinary market-making. Compare a ticker with its own recent range.
- **The Fed path is a monthly average.** Each fed funds contract prices the *average* effective rate for its month. The provider reports that number and the basis points priced against today; it does not split a month into per-meeting probabilities the way FedWatch does.
- **China data has short memory.** ChinaMoney serves about one month of government bond yield history, so the 30-day change uses the oldest row available when the window is 25–30 days long. Stock Connect northbound net buying is no longer disclosed and comes back as `None`; only southbound is reported.
- **Free endpoints rate-limit and change.** CoinGecko allows roughly 10–30 requests a minute; DuckDuckGo may throttle bursts of searches; Eastmoney throttles by source address; ChinaMoney rejects large page sizes. These are unofficial or public endpoints with no SLA — schemas drift, which is what `digital-oracle smoke` is for.
- **Reachability depends on where you are.** Some sources (for example Polymarket, Yahoo Finance and DuckDuckGo) are not reachable from mainland China without a proxy; Eastmoney's quote hosts are unreliable from outside it (the A-share provider falls back to Tencent), and the other mainland hosts are slower from abroad. CME FedWatch rejected every network we tested.
- **Coverage gaps.** No prediction market prices Chinese single stocks. CFTC financial positioning covers nine contracts (ES, NQ, ZN, ZT, DX, 6J, 6E, VX, BTC), not every future. Parsed insider trades cover the most recent Form 4 filings you ask for, not a full history.
- Not affiliated with any of the data sources. Respect their terms of use.

## License

MIT © 2026 komako-workshop — see [LICENSE](LICENSE).

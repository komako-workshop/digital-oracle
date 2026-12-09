**English** | [中文](README.zh-CN.md)

# Digital Oracle 📈

**An Agent Skill that answers "what are the odds?" from market prices instead of opinions.**

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Providers](https://img.shields.io/badge/data%20providers-24-orange.svg)](#provider-matrix)
[![API keys](https://img.shields.io/badge/API%20keys-none-brightgreen.svg)](#provider-matrix)
[![Works with](https://img.shields.io/badge/works%20with-Claude%20Code%20%7C%20Cursor%20%7C%20Codex%20%7C%20OpenClaw%20%7C%20Gemini%20CLI-8A2BE2.svg)](#install)

> Markets are efficient. Price contains all public information. Reading price = reading market consensus.

Ask your agent *"Will the US enter a recession next year?"* and most will summarise the news. Digital Oracle makes it read what people have **paid** to believe: prediction-market contracts, the yield curve, futures positioning, options skew, insider filings, credit and volatility. It pulls 3+ independent signals in parallel, reasons through where they disagree, and returns a structured probability report with the full chain from price to conclusion.

Every number the model quotes is computed in code first: each signal arrives as a **signal card** with its value, data date, 7- and 30-day change and direction already worked out, so the model interprets figures instead of doing arithmetic on them.

No news. No analyst opinions. No API keys.

## Install

```bash
npx skills add komako-workshop/digital-oracle
```

That one command works for Claude Code, Cursor, Codex, Gemini CLI and [other agents](https://skills.sh) — add `-a claude-code` (or another agent name) to target one, `-g` to install for every project.

<details>
<summary>Other ways to install</summary>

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

**Requirements:** Python 3.10+. Twenty-two of the twenty-four providers — and all signal cards, topic snapshots and the CLI — run on the standard library alone. Price history through `YahooPriceProvider` and options chains through `YFinanceProvider` need one package — the skill uses [`uv`](https://docs.astral.sh/uv/) to supply it on the fly (`uv run --with yfinance …`); `pip install yfinance` works too.

Want the Python package and the `digital-oracle` command without an agent? See [Python package & CLI](#python-package--cli).

## What's new in v1.2.0

- **Ten new keyless providers (14 → 24).** Credit spreads, breakevens and real yields (FRED), the VIX family and put/call ratios (Cboe), dollar-liquidity plumbing (NY Fed, Treasury cash and auctions), cross-exchange funding and 24x7 stock perps (Hyperliquid), stablecoin flows (DefiLlama), GPU rental prices (Vast.ai, Akash), China's own markets (ChinaMoney, Sina, Eastmoney), short-sale volume (FINRA) and the Fed path from fed funds futures. See the [provider matrix](#provider-matrix).
- **More from the existing providers.** `CftcCotProvider.get_financial_positioning` reads the TFF report — asset managers vs leveraged funds in ES, NQ, ZN, ZT, DX, 6J, 6E, VX and BTC futures. `EdgarProvider.get_form4_trades` parses Form 4 XML into dollar amounts. `KalshiProvider.get_candlesticks` and `PolymarketProvider.get_price_history` give the 7- and 30-day trend of a probability, not just its level.
- **[Signal cards](#signal-cards).** One deterministic record per signal: value, data date, staleness flag, 7d / 30d change, direction.
- **[Preset topic snapshots](#preset-topic-snapshots).** `snapshot("recession")` gathers the right signals for eight common questions in one parallel call.
- **[Python package & CLI](#python-package--cli).** `pip install .`, then `digital-oracle snapshot gold`.
- **[Freshness-aware health check](#verify-it-yourself).** The live smoke now reports `STALE` when a feed answers but has quietly stopped updating; CI runs the offline suite on Python 3.10–3.13 and a nightly job runs the live check.

Everything from v1.1 still imports and behaves the same, and there is still no API key anywhere.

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

Abridged from a real run on 2026-12-09 — every figure was fetched live by the providers below. Yours will differ.

```markdown
# US recession in 2027: Multi-Signal Synthesis

## Data Summary

### Layer 1: Prediction markets — direct pricing
| Signal | Data | What it's saying |
|--------|------|------------------|
| Kalshi `KXRECSSNBER` "Recession in 2027?" | 27% (bid 26 / ask 28, 1.26M contracts traded) | Deepest book on the question: a real but minority risk |
| Polymarket "US recession by end of 2027?" | 32.5% (69K USD volume) | Same direction, thin market — discount it |
| Kalshi "Recession in 2026?" | 1.5% | Nobody is paying for an imminent downturn |

### Layer 2: Rates
| Signal | Data | What it's saying |
|--------|------|------------------|
| 10Y − 2Y Treasury spread | +0.18 pp | Not inverted, but nearly flat: little growth premium |
| 10Y − 3M Treasury spread | +0.64 pp | The classic recession signal is off |
| 10Y real yield / breakeven | 2.88% / 2.13% | Restrictive real rates, anchored inflation expectations |

### Layer 3: Risk appetite
| Signal | Data | What it's saying |
|--------|------|------------------|
| VIX | 21.5, up from 15.4 over 60 sessions | Hedging demand is rising, not panicking |
| Copper (60 sessions) | −12.1%; managed-money net long 35.1K → 18.3K contracts over four weekly reports | Speculators are cutting growth exposure fast |
| High-yield bonds (HYG) | −1.7% | Credit is soft, not stressed |
| CNN Fear & Greed | 29 "fear" (43 a week ago) | Sentiment deteriorated sharply in one week |

## Analysis
**Resonance:** copper positioning, VIX and sentiment all turned risk-off in the same month.
**Key divergence:** risk assets are de-risking, but the curve is not inverted and credit is
calm — the market is pricing a slowdown scare, not a credit event.
**Time stratification:** short-term signals (VIX, sentiment) are stressed; the 12-month
contracts sit near 27–33%; nothing priced for 2026 itself.

## Probability Estimates
| Scenario | Probability | Basis |
|----------|-------------|-------|
| No recession through 2027 | ~70% | Kalshi 27%, un-inverted curve, calm credit |
| Recession starts in 2027 | ~27–30% | Kalshi mid, corroborated by copper de-risking |
| Recession already under way | <3% | 2026 contract at 1.5% |

## Conclusion
> Markets put roughly a 3-in-10 chance on a 2027 US recession: elevated, not the base case.

### Signals to monitor
| Signal | Current | Threshold | Meaning |
|--------|---------|-----------|---------|
| 10Y − 3M spread | +0.64 pp | below 0 | Curve inverts → recession odds reprice higher |
| Kalshi 2027 recession | 27% | above 40% | Minority view becomes contested |
| HYG | −1.7% (60d) | below −5% | Credit joins the risk-off move |

*Data sources: Kalshi, Polymarket, US Treasury, Yahoo Finance, CFTC COT, CNN Fear & Greed*
```

The full report template (risk factors, confidence by horizon, contradiction analysis) is in [SKILL.md](SKILL.md).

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

For eight questions that come up constantly, the signal selection is already done. One call fetches everything in parallel and returns cards:

| Topic | Question | What it reads |
|-------|----------|---------------|
| `recession` | Is a US recession being priced? | Curve slope, credit spreads, the Sahm rule, GDPNow, financial conditions, copper/gold, the recession contract |
| `fed_rates` | What is the market pricing for the Fed? | Fed funds futures path, overnight rates, the 2-year yield, breakevens, real yields, 2Y auction demand, Treasury positioning, the Kalshi Fed market |
| `gold` | What is driving gold, and is the move crowded? | Gold and silver, real yields, breakevens, speculative positioning, the dollar, the 24x7 gold perpetual |
| `btc_crypto` | Is leverage or real money driving crypto? | BTC price, cross-exchange funding, perp open interest, stablecoin mint/burn, DeFi TVL, CME positioning, dollar liquidity |
| `ai_bubble` | Is AI a bubble? What does the price of compute say? | GPU rental prices (H100 / A100 / RTX 4090), NVDA cash and 24x7 perp, short-sale volume, insider selling, Nasdaq positioning, credit spreads |
| `china_macro` | What are China's own markets saying about growth and the yuan? | CGB yields, the yuan fixing and CNH/CNY spread, iron ore and rebar, margin leverage, copper, the CN–US yield gap |
| `us_equities` | How stretched is US equity risk? | S&P 500, the VIX family and term structure, put/call, VIX futures, S&P and Nasdaq positioning, Fear & Greed, credit, liquidity |
| `geopolitics` | Is geopolitical risk being priced, or just talked about? | Oil, gold, defense stocks, tail-risk pricing, dollar and yen positioning, the conflict contracts on Polymarket |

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
pip install ".[yfinance]"      # adds YahooPriceProvider and YFinanceProvider (options chains)
```

```bash
digital-oracle topics                          # the eight preset topics
digital-oracle snapshot recession              # live signal cards as Markdown
digital-oracle snapshot gold --json            # the same, machine-readable
digital-oracle snapshot ai_bubble --prompt     # card lines only, for a model prompt
digital-oracle smoke                           # live health check of every source
digital-oracle smoke --only fred --only cboe   # just these providers
digital-oracle smoke --strict --json           # exit 1 on any unexpected non-PASS; JSON on stdout, table on stderr
digital-oracle smoke --list                    # provider names accepted by --only
```

`python -m digital_oracle …` is equivalent, and works from a checkout without installing anything.

## Provider matrix

Twenty-four providers, all free, **none needs an API key**. Status is from the live smoke test in this repo, last run 2026-12-09 from a US residential network; the date is the newest data point each source returned in that run.

| Provider | Source | What you get | Dependency | Live (data date) |
|----------|--------|--------------|------------|:----------------:|
| `PolymarketProvider` | Polymarket | Event contracts, probabilities, order books, full-text search, probability history (7d / 30d trend) | stdlib | ✅ 2026-12-09 |
| `KalshiProvider` | Kalshi | US-regulated contracts: Fed path, recession, CPI, index ranges, elections; daily candlesticks (7d / 30d trend) | stdlib | ✅ 2026-12-09 |
| `YahooPriceProvider` | Yahoo Finance | OHLCV for stocks, ETFs, FX, futures, indices (`^VIX`, `^MOVE`, DXY) | `yfinance` | ✅ 2026-12-09 |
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

Not counted: `CMEFedWatchProvider` — CME blocks automated clients, so it is kept only for API compatibility; `FedFundsFuturesProvider` is the working replacement (Kalshi `KXFED` prices the same path meeting by meeting) — and `StooqProvider`, a legacy alias that forwards to Yahoo.

API details: [references/providers.md](references/providers.md) · Symbols: [references/symbols.md](references/symbols.md)

## How it works

1. **Understand the question** — core variable, time window, and whether real money trades on it.
2. **Select signals** — at least three independent categories from a menu keyed to the question type.
3. **Route** — drop signals that are irrelevant, mismatched in horizon, or redundant.
4. **Fetch in parallel** — one `gather()` call, or one `snapshot(topic)` when a preset fits; a failed source never sinks the others.
5. **Reason through contradictions** — when markets disagree, find out why both can be right. No majority voting.
6. **Report** — layered signal tables → analysis → probability scenarios → signals to watch.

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
python3 -m unittest discover -s tests      # 1,200+ offline tests, no network, a few seconds
digital-oracle smoke                       # every provider method against the real upstream
python3 scripts/live_smoke.py              # the same check from a checkout, nothing installed
python3 scripts/regression_runner.py all   # 11 end-to-end questions, 95 live calls
```

The live smoke tells you in one run which sources work from *your* network. Run it first if the agent seems stuck. Each check ends in one status:

| Status | Meaning |
|--------|---------|
| `PASS` | The call succeeded, the payload has the fields the code relies on, and dated data is fresh |
| `STALE` | The call worked, but the newest data point is older than that source normally publishes — a feed that quietly stopped |
| `SCHEMA-DRIFT` | The upstream answered, but the payload no longer parses or is hollow ("200 OK with every price empty") |
| `RATE-LIMITED` | HTTP 429, or an explicit throttle or CAPTCHA page |
| `GEO-BLOCKED` | HTTP 401 / 403 / 451, or an upstream that refuses automated clients |
| `FAIL` | Anything else: timeout, DNS, 5xx, an unexpected exception |
| `SKIPPED` | The optional dependency (`yfinance`) is not installed |

`--strict` exits 1 when any check is not `PASS` or `SKIPPED`. The one exception is `cme_fedwatch`, which is expected to be `GEO-BLOCKED` and is probed only so that a change is noticed. In the 2026-12-09 run from a US residential network every check passed apart from that expected block.

Two GitHub Actions workflows keep this honest:

- [`ci.yml`](.github/workflows/ci.yml) — on every push and pull request: byte-compile, the offline suite and a `pip install .` check on Python 3.10, 3.11, 3.12 and 3.13. No network, no secrets.
- [`live-smoke.yml`](.github/workflows/live-smoke.yml) — nightly and on demand: `digital-oracle smoke --strict --json`, with the full report uploaded as an artifact whether or not it passed. GitHub-hosted runners sit on datacenter addresses, so Polymarket, Kalshi, ChinaMoney or Yahoo can report `GEO-BLOCKED` or `RATE-LIMITED` there while working from a home connection; read a red nightly run as "check the artifact", not as "the provider is broken".

## Project layout

```
digital-oracle/
├── SKILL.md              # the skill: methodology, signal menus, report template
├── pyproject.toml        # pip install . → the `digital-oracle` command; one optional extra
├── digital_oracle/       # Python package (import from the repo root, or pip install)
│   ├── providers/        # one module per data source
│   ├── cards.py          # SignalCard: deterministic values, dates, deltas, direction
│   ├── signals.py        # one function per signal → cards, shared by the topics
│   ├── snapshots.py      # snapshot(topic) presets; record / replay HTTP for tests
│   ├── cli.py            # digital-oracle topics | snapshot | smoke
│   ├── smoke.py          # live health check with freshness budgets
│   ├── http.py           # shared client: timeouts, retries, error translation
│   ├── concurrent.py     # gather() — parallel calls with partial-failure tolerance
│   └── cache.py          # in-process TTL cache
├── references/           # provider API reference and symbol directory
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
- **Short-sale volume is not short interest.** FINRA's daily file covers off-exchange volume only, and a ratio of 40–50% is ordinary market-making. Compare a ticker with its own recent range.
- **The Fed path is a monthly average.** Each fed funds contract prices the *average* effective rate for its month. The provider reports that number and the basis points priced against today; it does not split a month into per-meeting probabilities the way FedWatch does.
- **China data has short memory.** ChinaMoney serves about one month of government bond yield history, so the 30-day change uses the oldest row available when the window is 25–30 days long. Stock Connect northbound net buying is no longer disclosed and comes back as `None`; only southbound is reported.
- **Free endpoints rate-limit and change.** CoinGecko allows roughly 10–30 requests a minute; DuckDuckGo may throttle bursts of searches; Eastmoney throttles by source address; ChinaMoney rejects large page sizes. These are unofficial or public endpoints with no SLA — schemas drift, which is what `digital-oracle smoke` is for.
- **Reachability depends on where you are.** Some sources (for example Polymarket, Yahoo Finance and DuckDuckGo) are not reachable from mainland China without a proxy; Eastmoney's quote hosts are unreliable from outside it (the A-share provider falls back to Tencent), and the other mainland hosts are slower from abroad. CME FedWatch rejected every network we tested.
- **Coverage gaps.** No prediction market prices Chinese single stocks. CFTC financial positioning covers nine contracts (ES, NQ, ZN, ZT, DX, 6J, 6E, VX, BTC), not every future. Parsed insider trades cover the most recent Form 4 filings you ask for, not a full history.
- Not affiliated with any of the data sources. Respect their terms of use.

## License

MIT © 2026 komako-workshop — see [LICENSE](LICENSE).

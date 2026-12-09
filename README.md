**English** | [中文](README.zh-CN.md)

# Digital Oracle 📈

**An Agent Skill that answers "what are the odds?" from market prices instead of opinions.**

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Providers](https://img.shields.io/badge/data%20providers-14-orange.svg)](#provider-matrix)
[![API keys](https://img.shields.io/badge/API%20keys-none-brightgreen.svg)](#provider-matrix)
[![Works with](https://img.shields.io/badge/works%20with-Claude%20Code%20%7C%20Cursor%20%7C%20Codex%20%7C%20OpenClaw%20%7C%20Gemini%20CLI-8A2BE2.svg)](#install)

> Markets are efficient. Price contains all public information. Reading price = reading market consensus.

Ask your agent *"Will the US enter a recession next year?"* and most will summarise the news. Digital Oracle makes it read what people have **paid** to believe: prediction-market contracts, the yield curve, futures positioning, options skew, insider filings, credit and volatility. It pulls 3+ independent signals in parallel, reasons through where they disagree, and returns a structured probability report with the full chain from price to conclusion.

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

**Requirements:** Python 3.10+. Twelve of the fourteen providers run on the standard library alone. Price history and options chains (Yahoo Finance) need one package — the skill uses [`uv`](https://docs.astral.sh/uv/) to supply it on the fly (`uv run --with yfinance …`); `pip install yfinance` works too.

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

## Provider matrix

Fourteen providers, all free, **none needs an API key**. Status is from the live smoke test in this repo, last run 2026-12-09 from a US residential network.

| Provider | Source | What you get | Dependency | Live |
|----------|--------|--------------|------------|:----:|
| `PolymarketProvider` | Polymarket | Event contracts, probabilities, order books, full-text search | stdlib | ✅ |
| `KalshiProvider` | Kalshi | US-regulated contracts: Fed path, recession, CPI, index ranges, elections | stdlib | ✅ |
| `YahooPriceProvider` | Yahoo Finance | OHLCV for stocks, ETFs, FX, futures, indices (`^VIX`, `^MOVE`, DXY) | `yfinance` | ✅ |
| `YFinanceProvider` | Yahoo Finance | US options chains: IV, Greeks, put/call ratio, max pain, implied move | `yfinance` | ✅ |
| `DeribitProvider` | Deribit | Crypto futures term structure, option chains, order books | stdlib | ✅ |
| `USTreasuryProvider` | US Treasury | Nominal and real yield curves, breakeven inflation | stdlib | ✅ |
| `CftcCotProvider` | CFTC | Commitments of Traders: speculative vs commercial positioning | stdlib | ✅ |
| `CoinGeckoProvider` | CoinGecko | Crypto prices, market cap, BTC dominance | stdlib | ✅ |
| `EdgarProvider` | SEC EDGAR | Insider Form 4 filing cadence, full-text filing search | stdlib | ✅ |
| `BisProvider` | BIS | Central bank policy rates, credit-to-GDP gap | stdlib | ✅ |
| `WorldBankProvider` | World Bank | GDP, inflation, trade, population | stdlib | ✅ |
| `FearGreedProvider` | CNN | Fear & Greed Index (composite of seven price signals) | stdlib | ✅ |
| `EastmoneyProvider` | Eastmoney + Tencent | China A-share quotes, OHLCV, order-size fund flow, sector rotation | stdlib | ✅ |
| `WebSearchProvider` | DuckDuckGo | Search and page text for data with no structured source (CDS, freight) | stdlib | ✅ |

Not counted: `CMEFedWatchProvider` — CME blocks automated clients, so it is kept only for API compatibility (use Kalshi `KXFED` for the rate path) — and `StooqProvider`, a legacy alias that forwards to Yahoo.

API details: [references/providers.md](references/providers.md) · Symbols: [references/symbols.md](references/symbols.md)

## How it works

1. **Understand the question** — core variable, time window, and whether real money trades on it.
2. **Select signals** — at least three independent categories from a menu keyed to the question type.
3. **Route** — drop signals that are irrelevant, mismatched in horizon, or redundant.
4. **Fetch in parallel** — one `gather()` call; a failed source never sinks the others.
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

There is nothing to install for the package itself — save this inside the repository, or run it from anywhere with `PYTHONPATH=/path/to/digital-oracle`.

## Verify it yourself

```bash
python3 -m unittest discover -s tests      # 350+ offline tests, no network, under 2 seconds
python3 scripts/live_smoke.py              # calls every provider method against the real upstream
python3 scripts/regression_runner.py all   # 11 end-to-end questions, 95 live calls
```

`live_smoke.py` classifies each call as `PASS`, `SCHEMA-DRIFT`, `RATE-LIMITED`, `GEO-BLOCKED` or `FAIL`, so you can tell in one run which sources are reachable from *your* network. Run it first if the agent seems stuck.

## Project layout

```
digital-oracle/
├── SKILL.md              # the skill: methodology, signal menus, report template
├── digital_oracle/       # Python package (import from the repo root)
│   ├── providers/        # one module per data source
│   ├── http.py           # shared client: timeouts, retries, error translation
│   ├── concurrent.py     # gather() — parallel calls with partial-failure tolerance
│   ├── cache.py          # in-process TTL cache
│   └── snapshots.py      # record / replay HTTP for tests
├── references/           # provider API reference and symbol directory
├── scripts/              # live smoke test, regression runner, per-provider demos
└── tests/                # offline unit tests and fixtures
```

Design choices: standard library first; every provider takes an injectable `http_client`; one failing source never breaks a batch; upstream drift is caught by tests that check values, not just "no exception".

## Limitations & disclaimer

- **Not financial advice.** This is a research tool that reports what markets are pricing. Markets are often wrong, and a probability is not a prediction. Do your own research; you alone are responsible for your decisions.
- **Prices are not truth.** Thin prediction markets can be moved by a single trader. Treat contracts with less than roughly 100K USD of volume as weak evidence.
- **Data latency varies.** Prediction markets and crypto are real-time; Yahoo prices are daily bars (and can be delayed); Treasury curves post after the close; CFTC positioning is weekly with a three-day lag; A-share fund flow posts after the close; BIS and World Bank data lag by months to years.
- **Free endpoints rate-limit and change.** CoinGecko allows roughly 10–30 requests a minute; DuckDuckGo may throttle bursts of searches; Eastmoney throttles by source address. These are unofficial or public endpoints with no SLA — schemas drift, which is what `live_smoke.py` is for.
- **Reachability depends on where you are.** Some sources (for example Polymarket, Yahoo Finance and DuckDuckGo) are not reachable from mainland China without a proxy, and Eastmoney's quote hosts are unreliable from outside it (the A-share provider falls back to Tencent). CME FedWatch rejected every network we tested.
- **Coverage gaps.** No prediction market prices Chinese single stocks. CFTC data here covers physical commodities, not index or rate futures. Insider data is Form 4 filing cadence, not parsed trade sizes.
- Not affiliated with any of the data sources. Respect their terms of use.

## License

MIT © 2026 komako-workshop — see [LICENSE](LICENSE).

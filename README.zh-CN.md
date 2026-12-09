[English](README.md) | **中文**

# Digital Oracle 📈

**让 AI Agent 用市场价格、而不是观点，来回答「概率是多少」的开源 Skill。**

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Providers](https://img.shields.io/badge/数据源-24-orange.svg)](#数据源一览)
[![API keys](https://img.shields.io/badge/API%20Key-不需要-brightgreen.svg)](#数据源一览)
[![Works with](https://img.shields.io/badge/适用于-Claude%20Code%20%7C%20Cursor%20%7C%20Codex%20%7C%20OpenClaw%20%7C%20Gemini%20CLI-8A2BE2.svg)](#安装)

> 市场是有效的。价格包含了所有公开信息。读价格，就是读市场共识。

我们生活在一个噪音泛滥的时代：有人说房价要崩，有人说黄金要上天，有人说明天就打仗。这些观点顺应的是情绪，不是数据。

交易数据不一样。一个人要把自己的钱押在某个结果上时，会比发一条短视频认真得多。**所有公开信息都已经被价格消化了。**

问你的 Agent「美国明年会衰退吗」，多数 Agent 会去总结新闻。Digital Oracle 让它去读人们**花了真金白银**表达的判断：预测市场合约、国债收益率曲线、期货持仓、期权偏度、内部人申报、信用利差与波动率。它并行拉取 3 个以上相互独立的信号，推演它们为什么会分歧，然后输出一份结构化的概率报告，从价格到结论的推理链完整可查。

模型引用的每个数字都先由代码算好：每个信号以一张**信号卡**的形式交给模型，数值、数据日期、7 日与 30 日变化、方向都已确定，模型只负责解读，不负责做算术。

不看新闻，不引分析师观点，不需要任何 API Key。

## 安装

```bash
npx skills add komako-workshop/digital-oracle
```

这一条命令适用于 Claude Code、Cursor、Codex、Gemini CLI 及[其他 Agent](https://skills.sh)。加 `-a claude-code`（或别的 agent 名）只装给某一个，加 `-g` 装到全局。

<details>
<summary>其他安装方式</summary>

**OpenClaw**

```bash
clawhub install digital-oracle
```

**手动安装（以 Claude Code 为例，任何读取 `SKILL.md` 的 Agent 同理）**

```bash
git clone https://github.com/komako-workshop/digital-oracle.git ~/.claude/skills/digital-oracle
```

**或者直接告诉你的 Agent**

> 克隆 https://github.com/komako-workshop/digital-oracle 并按其中的 SKILL.md 工作。

</details>

**前置依赖：** Python 3.10+。24 个数据源里有 22 个只用标准库，信号卡、主题快照和命令行也都只用标准库。`YahooPriceProvider` 的价格历史与 `YFinanceProvider` 的期权链需要一个额外的包，skill 会用 [`uv`](https://docs.astral.sh/uv/) 临时提供（`uv run --with yfinance …`），直接 `pip install yfinance` 也可以。

不通过 Agent、只想要 Python 包和 `digital-oracle` 命令？见 [Python 包与命令行](#python-包与命令行)。

## v1.2.0 新增了什么

- **新增 10 个免 Key 数据源（14 → 24）。** 信用利差、盈亏平衡通胀与实际利率（FRED），VIX 家族与 put/call 比（Cboe），美元流动性管道（纽约联储、财政部现金与拍卖），跨交易所资金费率与 7×24 美股永续（Hyperliquid），稳定币增发与销毁（DefiLlama），GPU 租赁现货价（Vast.ai、Akash），中国自己的市场（中国货币网、新浪、东方财富），卖空成交量（FINRA），以及由联邦基金期货推出的美联储利率路径。详见[数据源一览](#数据源一览)。
- **原有数据源也更深了。** `CftcCotProvider.get_financial_positioning` 读取 TFF 报告——ES、NQ、ZN、ZT、DX、6J、6E、VX、BTC 期货上资管与杠杆基金各自的净持仓。`EdgarProvider.get_form4_trades` 把 Form 4 的 XML 解析成美元金额。`KalshiProvider.get_candlesticks` 与 `PolymarketProvider.get_price_history` 给出概率的 7 日、30 日走势，而不只是当前水平。
- **[信号卡](#信号卡)。** 每个信号一条确定性的记录：数值、数据日期、是否过期、7 日 / 30 日变化、方向。
- **[预设主题快照](#预设主题快照)。** `snapshot("recession")` 一次并行调用，就把 8 个常见问题各自该看的信号取齐。
- **[Python 包与命令行](#python-包与命令行)。** `pip install .` 之后即可 `digital-oracle snapshot gold`。
- **[带时效检查的健康体检](#自己验证)。** 在线冒烟测试新增 `STALE` 状态：接口能通，但数据悄悄停更了。CI 在 Python 3.10–3.13 上跑离线测试，另有每晚一次的在线体检。

v1.1 的所有接口照常可用、行为不变，依然不需要任何 API Key。

## 能回答什么问题？

- 「美国明年底前衰退的概率是多少？」
- 「AI 是不是泡沫？」
- 「现在适合买黄金吗？」
- 「中国会封锁台湾吗？」
- 「比特币到底了吗？」
- 「NVDA 的期权是不是太贵了？」
- 「主力资金是不是在流入半导体？」

只要有市场在给这件事定价，这个 skill 就能把价格读出来。

## 输出示例

节选自 2026-12-09 的一次真实运行，表中每个数字都是下方数据源实时取回的；你运行时的数字会不同。

```markdown
# 美国 2027 年是否衰退：多信号综合

## 数据摘要

### 第一层：预测市场——直接定价
| 信号 | 数据 | 它在说什么 |
|------|------|-----------|
| Kalshi `KXRECSSNBER`「2027 年衰退？」 | 27%（买 26 / 卖 28，累计成交 126 万张） | 这个问题上最深的盘口：真实存在、但属少数派的风险 |
| Polymarket「2027 年底前美国衰退？」 | 32.5%（成交额 6.9 万美元） | 方向一致，但市场很薄，需打折 |
| Kalshi「2026 年衰退？」 | 1.5% | 没有人在为「马上衰退」付钱 |

### 第二层：利率
| 信号 | 数据 | 它在说什么 |
|------|------|-----------|
| 10Y − 2Y 美债利差 | +0.18 个百分点 | 没有倒挂，但接近走平：增长溢价很低 |
| 10Y − 3M 美债利差 | +0.64 个百分点 | 经典的衰退信号没有亮 |
| 10Y 实际利率 / 盈亏平衡通胀 | 2.88% / 2.13% | 实际利率偏紧，通胀预期稳定 |

### 第三层：风险偏好
| 信号 | 数据 | 它在说什么 |
|------|------|-----------|
| VIX | 21.5，60 个交易日前为 15.4 | 对冲需求在上升，但不是恐慌 |
| 铜（60 个交易日） | −12.1%；投机净多头在四期周报内从 3.51 万张降到 1.83 万张 | 投机资金在快速撤出增长敞口 |
| 高收益债 (HYG) | −1.7% | 信用偏弱，尚未承压 |
| CNN 恐惧贪婪指数 | 29「恐惧」（一周前 43） | 情绪在一周内明显恶化 |

## 分析
**共振：** 铜的持仓、VIX 与情绪指数在同一个月内一起转向避险。
**关键分歧：** 风险资产在降风险，但曲线没有倒挂、信用市场平静——市场在给「增长放缓的
惊吓」定价，而不是给信用事件定价。
**时间分层：** 短期信号（VIX、情绪）紧张；12 个月合约落在 27–33%；2026 年内几乎没有定价。

## 概率估计
| 情景 | 概率 | 依据 |
|------|------|------|
| 到 2027 年底不衰退 | ~70% | Kalshi 27%、曲线未倒挂、信用平静 |
| 2027 年开始衰退 | ~27–30% | Kalshi 中间价，铜的去风险行为佐证 |
| 衰退已经开始 | <3% | 2026 年合约仅 1.5% |

## 结论
> 市场给 2027 年美国衰退的定价大约是三成：风险偏高，但不是基准情形。

### 需要盯的信号
| 信号 | 当前 | 阈值 | 含义 |
|------|------|------|------|
| 10Y − 3M 利差 | +0.64 个百分点 | 跌破 0 | 曲线倒挂 → 衰退概率将被重新定价 |
| Kalshi 2027 衰退合约 | 27% | 超过 40% | 少数派观点变成争议观点 |
| HYG | −1.7%（60 日） | 跌破 −5% | 信用市场加入避险 |

*数据来源：Kalshi、Polymarket、美国财政部、Yahoo Finance、CFTC COT、CNN Fear & Greed*
```

完整的报告模板（风险因素、分期限置信度、矛盾分析）见 [SKILL.md](SKILL.md)。

## 信号卡

让语言模型比较 4.998% 和 4.997%，它有时会说「上升」。所以算术根本不交给模型：每个信号都先在代码里变成一张 `SignalCard`，模型只被要求照着引用。

- `id`、`source`、`title`——这是什么信号、从哪来
- `latest`、`unit`——数值及其单位（`%`、`bp`、`USD`、`contracts`、`x` 等）
- `as_of`——数据源给出的**数据日期**，不是抓取时间
- `stale`——`as_of` 超出该数据源正常发布节奏所允许的范围时为 `True`（日频序列大约一周，周频大约两周），显示为 `[STALE]` 标记
- `delta_7d`、`delta_30d`——相对 7 天前、30 天前（取当日或之前最近一个观测值）的变化；数据源没有那么长的历史时为 `None`，绝不拉长窗口凑数
- `direction`——`rising`、`falling`、`flat` 或 `unknown`。是否算 `flat` 由死区决定：收益率和利率为 0.02 个百分点，以 bp 报价的利差为 2 bp，价格和金额为水平值的 0.5%。从 4.998% 到 4.997% **一定**是 flat
- `context`——数据源自带的提醒或读法（样本量、所处区间、这个水平意味着什么）
- `summary_line`——以上内容拼成的一行，也就是模型实际看到的形式

```python
from digital_oracle import FredProvider, series_card, format_cards_for_prompt

hy = FredProvider().get_series("BAMLH0A0HYM2")          # ICE BofA 高收益债 OAS，免 Key
card = series_card("hy_oas", "FRED BAMLH0A0HYM2", hy.title, hy.observations, hy.unit)

print(card.direction, card.stale)     # rising False
print(format_cards_for_prompt([card]))
```

```text
SIGNAL CARDS — values, dates, changes and directions are computed deterministically in code. Dates are data dates, not fetch time. [STALE] = older than the source's normal cadence; 'flat' = change inside the noise band.
- US High Yield OAS: 3.60% (as of 2026-12-08, FRED BAMLH0A0HYM2) | 7d +0.090pp | 30d +0.180pp | rising
```

`make_card(...)` 用你手头已有的数字建卡；`series_card(...)` 接收一段带日期的序列，自己算出变化；`card.to_dict()` 可直接序列化成 JSON。卡片文本保持英文，便于直接放进提示词。

**衍生卡**把两个数据源按日期对齐后再计算，同样在代码里完成：2s10s 曲线斜率、10 年期盈亏平衡通胀、10 年期 TIPS 实际利率、VIX / VIX3M 期限结构、铜金比、金银比、HYG / IEF（信用对久期）、带一年区间的高收益债 OAS、中美 10 年期利差，以及美国净流动性（美联储总资产 − TGA − 隔夜逆回购）。

## 预设主题快照

有 8 个问题被问得太频繁，信号已经替你选好了。一次调用并行取回全部数据，返回的就是信号卡：

| 主题 | 问题 | 读哪些信号 |
|------|------|-----------|
| `recession` | 市场在给美国衰退定价吗？ | 曲线斜率、信用利差、萨姆规则、GDPNow、金融条件、铜金比、衰退合约 |
| `fed_rates` | 市场给美联储定了什么价？ | 联邦基金期货路径、隔夜利率、2 年期收益率、盈亏平衡通胀、实际利率、2 年期拍卖需求、美债期货持仓、Kalshi 利率合约 |
| `gold` | 黄金在被什么推动，交易拥挤吗？ | 金银价格、实际利率、盈亏平衡通胀、投机持仓、美元、7×24 黄金永续 |
| `btc_crypto` | 推动加密市场的是杠杆还是真钱？ | BTC 价格、跨交易所资金费率、永续未平仓量、稳定币增发 / 销毁、DeFi TVL、CME 持仓、美元流动性 |
| `ai_bubble` | AI 是泡沫吗？算力的价格怎么说？ | GPU 租赁价（H100 / A100 / RTX 4090）、NVDA 现货与 7×24 永续、卖空成交量、内部人卖出、纳指持仓、信用利差 |
| `china_macro` | 中国自己的市场怎么看增长和人民币？ | 国债收益率、人民币中间价与 CNH/CNY 价差、铁矿石与螺纹钢、两融杠杆、铜、中美利差 |
| `us_equities` | 美股风险有多紧绷？ | 标普 500、VIX 家族与期限结构、put/call、VIX 期货、标普与纳指持仓、恐惧贪婪指数、信用、流动性 |
| `geopolitics` | 地缘风险是真被定价了，还是只在嘴上？ | 原油、黄金、军工股、尾部风险定价、美元与日元持仓、Polymarket 上的冲突合约 |

```python
from digital_oracle import snapshot, list_topics

print([topic.id for topic in list_topics()])

result = snapshot("ai_bubble")       # 一次并行拉取，只用标准库

result.cards                         # list[SignalCard]，每个信号一张
result.derived_cards                 # 跨市场衍生卡（比值、利差）
result.errors                        # {信号: 错误信息}，没取回来的部分
result.to_markdown()                 # 下面这份报告
result.to_prompt()                   # 只有卡片行，可直接放进提示词
result.to_dict()                     # 可序列化为 JSON
```

节选自 2026-12-09 的一次真实运行（17 张卡，耗时 3 秒；过长的说明用 `…` 截断）：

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

快照是证据，不是答案：从这些卡片推到一个概率，仍然是 skill 要做的事。`trend n/a` 表示该数据源只发布实时值（GPU 报价、永续标记价），没有 7 日或 30 日变化可报——卡片会如实写明，而不是编一个。

## Python 包与命令行

作为 skill 使用，`npx skills add` 之外不需要任何安装。想把同一套代码当库用、或者在终端里直接跑，从仓库安装即可：

```bash
git clone https://github.com/komako-workshop/digital-oracle.git && cd digital-oracle
pip install .                  # 核心：只用标准库，没有任何依赖
pip install ".[yfinance]"      # 另加 YahooPriceProvider 与 YFinanceProvider（期权链）
```

```bash
digital-oracle topics                          # 列出 8 个预设主题
digital-oracle snapshot recession              # 实时信号卡，Markdown 格式
digital-oracle snapshot gold --json            # 同样的内容，机器可读
digital-oracle snapshot ai_bubble --prompt     # 只输出卡片行，用于提示词
digital-oracle smoke                           # 对所有数据源做在线体检
digital-oracle smoke --only fred --only cboe   # 只查这几个
digital-oracle smoke --strict --json           # 出现意料之外的非 PASS 时退出码为 1；JSON 走 stdout，表格走 stderr
digital-oracle smoke --list                    # --only 接受的数据源名称
```

`python -m digital_oracle …` 与之等价，在仓库目录里不安装也能用。

## 数据源一览

24 个数据源，全部免费，**全部不需要 API Key**。「实测」一列来自本仓库的在线冒烟测试，最近一次于 2026-12-09 在美国家庭宽带上运行；日期是那次运行中各数据源返回的最新一个数据点。

| Provider | 来源 | 提供什么 | 依赖 | 实测（数据日期） |
|----------|------|---------|------|:----------------:|
| `PolymarketProvider` | Polymarket | 事件合约、概率、盘口、全文搜索、概率历史（7 日 / 30 日走势） | 标准库 | ✅ 2026-12-09 |
| `KalshiProvider` | Kalshi | 美国持牌合约：利率路径、衰退、CPI、指数区间、大选；日 K（7 日 / 30 日走势） | 标准库 | ✅ 2026-12-09 |
| `YahooPriceProvider` | Yahoo Finance | 股票、ETF、外汇、期货、指数的 K 线（含 `^VIX`、`^MOVE`、美元指数） | `yfinance` | ✅ 2026-12-09 |
| `YFinanceProvider` | Yahoo Finance | 美股期权链：隐含波动率、Greeks、put/call 比、最大痛点、隐含波幅 | `yfinance` | ✅ 实时期权链 |
| `DeribitProvider` | Deribit | 加密期货期限结构、期权链、盘口 | 标准库 | ✅ 实时 |
| `USTreasuryProvider` | 美国财政部 | 名义与实际收益率曲线、盈亏平衡通胀 | 标准库 | ✅ 2026-12-08 |
| `CftcCotProvider` | CFTC | 持仓报告：商品上投机盘与产业盘的方向；金融期货的 TFF 报告（ES、NQ、ZN、ZT、DX、6J、6E、VX、BTC 上资管与杠杆基金的净持仓） | 标准库 | ✅ 2026-12-01 |
| `CoinGeckoProvider` | CoinGecko | 加密现货价格、市值、BTC 占比 | 标准库 | ✅ 实时 |
| `EdgarProvider` | SEC EDGAR | 内部人 Form 4 申报节奏、解析后的 Form 4 交易金额（买入、卖出、10b5-1 计划占比）、公告全文检索 | 标准库 | ✅ 2026-12-04 |
| `BisProvider` | 国际清算银行 | 各国央行政策利率、信贷/GDP 缺口 | 标准库 | ✅ 月度 / 季度 |
| `WorldBankProvider` | 世界银行 | GDP、通胀、贸易、人口 | 标准库 | ✅ 年度 |
| `FearGreedProvider` | CNN | 恐惧贪婪指数（7 个价格信号合成） | 标准库 | ✅ 2026-12-09 |
| `EastmoneyProvider` | 东方财富 + 腾讯 | A 股行情、K 线、拆单量级资金流、板块轮动 | 标准库 | ✅ 2026-12-09 |
| `WebSearchProvider` | DuckDuckGo | 没有结构化来源的数据（CDS、运价）的搜索与网页正文 | 标准库 | ✅ 实时搜索 |
| `FredProvider` | FRED（圣路易斯联储），免 Key 的图表 CSV | 精选的市场定价序列：高收益债与投资级 OAS、10 年期盈亏平衡通胀、5y5y 远期通胀、10 年期 TIPS 实际利率、2s10s、SOFR、NFCI、30 年期房贷利率、GDPNow、萨姆规则、美联储资产负债表 | 标准库 | ✅ 2026-12-08 |
| `CboeProvider` | Cboe | VIX 家族历史（VIX、VIX9D、VIX3M、VIX6M、VIX1Y、SKEW、VVIX）、VIX / VIX3M 期限结构、put/call 比、VX 期货曲线 | 标准库 | ✅ 2026-12-08 |
| `NyFedProvider` | 纽约联储 Markets API | SOFR、EFFR、OBFR、TGCR、BGCR 及其分位数与成交量；隔夜逆回购（ON RRP）与常备回购便利（SRF）用量 | 标准库 | ✅ 2026-12-09 |
| `FiscalDataProvider` | 美国财政部 FiscalData + TreasuryDirect | 财政部一般账户（TGA）余额；中长期国债拍卖需求（投标倍数、中标利率、间接 / 直接 / 交易商占比） | 标准库 | ✅ 2026-12-08 |
| `HyperliquidProvider` | Hyperliquid | Binance、Bybit、Hyperliquid 三家的预测资金费率并排对比；永续未平仓量；7×24 交易的美股与商品永续（NVDA、黄金） | 标准库 | ✅ 实时 |
| `DefiLlamaProvider` | DefiLlama | 稳定币总供应量及 1 日 / 7 日 / 30 日增发或销毁、头部稳定币、各链 DeFi TVL | 标准库 | ✅ 2026-12-09 |
| `GpuSpotProvider` | Vast.ai + Akash | GPU 租赁报价（H100、H200、A100、RTX 4090、RTX 5090）：中位数、p25 / p75 或最低 / 最高、样本量 `n` | 标准库 | ✅ 2026-12-09 |
| `ChinaMacroProvider` | 中国货币网（CFETS）+ 新浪 + 东方财富 + Yahoo | 中国国债 10 年 / 1 年期收益率、人民币中间价、CNH−CNY 价差、铁矿石与螺纹钢期货、两融余额、港股通（南向）资金 | 标准库 | ✅ 2026-12-09 |
| `FinraProvider` | FINRA Reg SHO | 任意美股代码的每日卖空成交量与占比（场外成交部分） | 标准库 | ✅ 2026-12-08 |
| `FedFundsFuturesProvider` | CBOT 30 天联邦基金期货（Yahoo 图表接口） | 市场隐含的美联储路径：各合约月份的隐含平均利率、相对当前的 bp 变化、已定价的 25 bp 次数、7 日 / 30 日重定价 | 标准库 | ✅ 2026-12-09 |

未计入：`CMEFedWatchProvider`——CME 的反爬会拒绝自动化客户端，仅为接口兼容而保留，可用的替代是 `FedFundsFuturesProvider`（Kalshi 的 `KXFED` 则按每次议息会议给同一条路径定价）；`StooqProvider`——旧接口的别名，内部转发到 Yahoo。

接口说明：[references/providers.md](references/providers.md) · 交易符号：[references/symbols.md](references/symbols.md)（参考文档为英文）

## 工作原理

1. **理解问题**——核心变量、时间窗口，以及是否有真金白银在交易这件事。
2. **选择信号**——按问题类型从信号菜单里选，至少覆盖 3 个相互独立的类别。
3. **信号路由**——去掉不相关、期限不匹配、或信息重复的信号。
4. **并行拉取**——一次 `gather()` 调用，有合适的预设主题时一次 `snapshot(topic)`；某个数据源失败不会拖垮其他结果。
5. **矛盾推理**——市场之间出现分歧时，找出它们为什么可以同时正确，而不是少数服从多数。
6. **输出报告**——分层信号表 → 分析 → 概率情景 → 需要盯的信号。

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
print(result.errors)   # 没取回来的部分，按标签列出
```

运行这段代码不需要安装任何东西——把脚本存在仓库里，或者在任意位置用 `PYTHONPATH=/path/to/digital-oracle` 运行；`pip install .` 也可以。

## 自己验证

```bash
python3 -m unittest discover -s tests      # 1200+ 个离线测试，不联网，几秒跑完
digital-oracle smoke                       # 把每个 provider 的每个方法对真实上游调一遍
python3 scripts/live_smoke.py              # 同一套检查，在仓库目录里直接跑，无需安装
python3 scripts/regression_runner.py all   # 11 个端到端问题，95 次在线调用
```

在线冒烟测试跑一次，就知道哪些数据源在**你的网络**下可用。如果 Agent 看起来卡住了，先跑它。每项检查落在下面一种状态：

| 状态 | 含义 |
|------|------|
| `PASS` | 调用成功，返回里有代码依赖的字段，带日期的数据也是新的 |
| `STALE` | 调用成功，但最新数据点比该数据源正常的发布节奏更旧——接口还在，数据悄悄停更了 |
| `SCHEMA-DRIFT` | 上游有响应，但内容解析不了或是空壳（「200 OK，价格字段全空」） |
| `RATE-LIMITED` | HTTP 429，或明确的限流 / 验证码页面 |
| `GEO-BLOCKED` | HTTP 401 / 403 / 451，或上游拒绝自动化客户端 |
| `FAIL` | 其他情况：超时、DNS、5xx、意料之外的异常 |
| `SKIPPED` | 没有安装可选依赖（`yfinance`） |

加 `--strict` 后，只要有一项不是 `PASS` 或 `SKIPPED`，退出码就是 1。唯一的例外是 `cme_fedwatch`：它预期就是 `GEO-BLOCKED`，保留探测只是为了在状态变化时能发现。2026-12-09 在美国家庭宽带上的那次运行，除这一项预期中的屏蔽外全部通过。

两个 GitHub Actions 工作流负责持续盯着：

- [`ci.yml`](.github/workflows/ci.yml)——每次 push 和 pull request：字节码编译、离线测试、`pip install .` 检查，覆盖 Python 3.10、3.11、3.12、3.13。不联网，不需要任何 secret。
- [`live-smoke.yml`](.github/workflows/live-smoke.yml)——每晚一次，也可手动触发：运行 `digital-oracle smoke --strict --json`，无论通过与否都把完整报告作为 artifact 上传。GitHub 托管的 runner 用的是机房 IP，Polymarket、Kalshi、中国货币网或 Yahoo 在那里可能报 `GEO-BLOCKED` 或 `RATE-LIMITED`，而在家庭宽带上是正常的；夜间任务变红，意思是「去看 artifact」，不是「这个数据源坏了」。

## 项目结构

```
digital-oracle/
├── SKILL.md              # Skill 本体：方法论、信号菜单、报告模板
├── pyproject.toml        # pip install . → `digital-oracle` 命令；一个可选依赖组
├── digital_oracle/       # Python 包（从仓库根目录导入，或 pip 安装）
│   ├── providers/        # 一个数据源一个模块
│   ├── cards.py          # SignalCard：确定性的数值、日期、变化量、方向
│   ├── signals.py        # 一个信号一个函数 → 信号卡，各主题共用
│   ├── snapshots.py      # snapshot(topic) 预设主题；录制 / 回放 HTTP 响应（测试用）
│   ├── cli.py            # digital-oracle topics | snapshot | smoke
│   ├── smoke.py          # 在线体检，带数据时效预算
│   ├── http.py           # 共用 HTTP 客户端：超时、重试、错误转换
│   ├── concurrent.py     # gather()——并行调用，容忍部分失败
│   └── cache.py          # 进程内 TTL 缓存
├── references/           # Provider 接口参考与符号目录
├── scripts/              # 在线冒烟测试入口、回归脚本、各 provider 演示
├── tests/                # 离线单元测试与 fixtures
└── .github/workflows/    # CI（离线测试）与每晚的在线体检
```

设计取舍：标准库优先；每个 provider 都可以注入 `http_client`；单个数据源失败不影响整批结果；测试检查的是取回的值对不对，而不只是「没抛异常」，所以上游接口改版能被发现。

## 局限与免责声明

- **不构成投资建议。** 这是一个研究工具，报告的是市场正在给什么定价。市场经常出错，概率也不是预言。请自行研究，决策后果自负。
- **价格不等于真相。** 流动性差的预测市场，一个交易者就能推动。成交额低于约 10 万美元的合约只能当作弱证据。
- **数据时效不一。** 预测市场、加密市场、永续合约和 GPU 报价是实时的；Yahoo 价格是日线（可能有延迟）；美债曲线、FRED、Cboe 与纽约联储的序列每个工作日发布一次，通常是上一个交易日的数据；FINRA 卖空成交量晚间发布；财政部现金余额滞后一到两个工作日；CFTC 持仓每周一次、滞后三天；A 股资金流与两融余额收盘后才更新；BIS 与世界银行数据滞后数月到数年。正因如此，每张信号卡都带着自己的数据日期。
- **GPU 租赁价是一个很薄的现货市场。** 每个报价只由几十台挂牌机器决定，不包含云厂商的合约价，一家机主改价就能带动中位数。看水平时要对照卡片上的样本量 `n`，看趋势要以周为单位。目前还没有价格历史，所以这类卡片没有 7 日 / 30 日变化。
- **卖空成交量不是空头持仓。** FINRA 的日度文件只覆盖场外成交，40–50% 的占比属于做市商的日常操作。要和这只股票自己近期的区间比。
- **利率路径是月均值。** 每张联邦基金期货合约定价的是当月有效利率的**平均值**。Provider 报告的就是这个数，以及相对当前利率已定价的基点；它不像 FedWatch 那样把一个月拆成逐次会议的概率。
- **中国数据的「记忆」很短。** 中国货币网只提供约一个月的国债收益率历史，所以当可用窗口为 25–30 天时，30 日变化用的是最早的那一行。沪深股通（北向）净买入已不再披露，返回 `None`；只有南向资金有数。
- **免费接口会限流、会改版。** CoinGecko 大约每分钟 10–30 次；DuckDuckGo 对密集搜索会限流；东方财富按来源 IP 限流；中国货币网会拒绝过大的分页。这些都是非官方或公开接口，没有 SLA，字段会变——`digital-oracle smoke` 就是为此准备的。
- **可用性取决于你的网络。** 部分数据源（如 Polymarket、Yahoo Finance、DuckDuckGo）在中国大陆需要代理才能访问；东方财富的行情主机在大陆以外不稳定（A 股 provider 会自动改走腾讯），其他大陆主机从海外访问也偏慢。CME FedWatch 在我们测过的所有网络下都被拒绝。
- **覆盖缺口。** 没有预测市场给 A 股个股定价。CFTC 金融期货持仓只覆盖 9 个合约（ES、NQ、ZN、ZT、DX、6J、6E、VX、BTC），不是所有品种。解析后的内部人交易只覆盖你请求的最近若干份 Form 4，不是完整历史。
- 本项目与上述任何数据源均无隶属关系，请遵守各自的使用条款。

## License

MIT © 2026 komako-workshop — 见 [LICENSE](LICENSE)。

[English](README.md) | **中文**

<p align="center">
  <a href="https://oracle.komako.me">
    <img src="assets/banner.svg" width="100%" alt="Digital Oracle — 别读新闻，读市场价格。34 路免 API Key 实时金融数据源。">
  </a>
</p>

**给 AI Agent 用的预测市场与宏观分析 Skill。结合 34 路金融数据，对照 Polymarket、Kalshi 的赔率与债券、期货市场的定价。**

[![Tests (CI)](https://github.com/komako-workshop/digital-oracle/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/komako-workshop/digital-oracle/actions/workflows/ci.yml)
[![Nightly Live Sources](https://github.com/komako-workshop/digital-oracle/actions/workflows/live-smoke.yml/badge.svg?branch=main)](https://github.com/komako-workshop/digital-oracle/actions/workflows/live-smoke.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Providers](https://img.shields.io/badge/数据源-34-orange.svg)](#数据源一览)
[![API keys](https://img.shields.io/badge/API%20Key-不需要-brightgreen.svg)](#数据源一览)
[![Works with](https://img.shields.io/badge/适用于-Claude%20Code%20%7C%20Cursor%20%7C%20Codex%20%7C%20OpenClaw%20%7C%20Gemini%20CLI-8A2BE2.svg)](#安装)

[在线提问](https://oracle.komako.me/) · [对照 Polymarket 和 Kalshi 的衰退合约](#输出示例)

> 请比较 Polymarket 和 Kalshi 的美国衰退合约。列出各自的结算规则，举一个两边结算结果不同的例子，再用高收益债利差核对市场压力。

Agent 先核对合约的截止日和结算规则，再比较价格。信号卡会列出数据日期，有历史数据时由 Python 计算变化。报告标明哪些读数已过期、市场之间有哪些分歧、哪些证据会改变判断。对成交稀少的合约，即使报价很新，也要谨慎解读。

## 安装

三种接入方式，全部免费，都不需要 API Key，也不需要第三方包。

| | 方式 | 适合 | 要做什么 |
|---|---|---|---|
| **1** | [远端托管 MCP](#1-远端托管-mcp免安装) | 一分钟试用：Claude、Cursor、OpenClaw | 填一个 URL |
| **2** | [本地 MCP Server](#2-本地-mcp-server一行启动) | 任何 MCP 客户端，数据请求从你自己的网络发出 | 一行 `uvx` |
| **3** | [Agent Skill / 命令行](#3-agent-skill--命令行) | 完整方法论：证据分级、信号地图、报告规范 | `npx skills add` |

方式 1 和 2 把数据作为工具交给 Agent。方式 3 多一份 [`SKILL.md`](SKILL.md)，教 Agent 怎样从这些数据推理出概率。可以同时用。

### 1. 远端托管 MCP：免安装

在客户端添加远程 MCP 服务器的地方填入这个地址（Claude：设置 → Connectors；Cursor 和 OpenClaw：MCP 设置）：

```text
https://oracle.komako.me/mcp
```

> **随 v2.0 开放。** 这是一个免费、有限流的测试端点，和 v2.0 版本一同上线。在它开通之前请用方式 2：同一个服务，跑在你自己的机器上。

### 2. 本地 MCP Server：一行启动

```bash
uvx --from git+https://github.com/komako-workshop/digital-oracle digital-oracle mcp
```

这就是完整的服务：只用标准库，没有 SDK，不会再下载别的东西。把它加进任何支持标准 `mcpServers` 配置的客户端（Claude Desktop、Cursor、OpenClaw 等）：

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
<summary>Claude Code、Codex，以及不用 <code>uvx</code> 的启动方式</summary>

**Claude Code**

```bash
claude mcp add digital-oracle -- uvx --from git+https://github.com/komako-workshop/digital-oracle digital-oracle mcp
```

**Codex**（`~/.codex/config.toml`）

```toml
[mcp_servers.digital-oracle]
command = "uvx"
args = ["--from", "git+https://github.com/komako-workshop/digital-oracle", "digital-oracle", "mcp"]
```

**从仓库目录或 `pip install` 之后启动：** 命令是 `digital-oracle mcp`（或 `python -m digital_oracle mcp`），把它填进 `command` / `args` 即可。

**期权链**是唯一需要额外包的功能。在 `uvx` 后面加 `--with yfinance` 就能启用；其余功能（包括 Yahoo 价格历史）不装也能用。

</details>

Agent 拿到的工具见 [MCP Server](#mcp-server)。

### 3. Agent Skill / 命令行

```bash
npx skills add komako-workshop/digital-oracle
```

这一条命令适用于 Claude Code、Cursor、Codex、Gemini CLI 及[其他 Agent](https://skills.sh)。加 `-a claude-code`（或别的 agent 名）只装给某一个，加 `-g` 装到全局。

<details>
<summary>Skill 的其他安装方式</summary>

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

**前置依赖：** Python 3.10+。34 个数据源里有 32 个只用标准库，信号卡、主题快照、命令行和 MCP Server 也都只用标准库。只有两个 Yahoo 数据源会用到第三方包，其中真正离不开它的只有一个：`YahooPriceProvider` 装了 `yfinance` 就用它，没装会自动改用 Yahoo 免 Key 的 chart 接口；`YFinanceProvider` 的期权链则必须有它。skill 会用 [`uv`](https://docs.astral.sh/uv/) 临时提供（`uv run --no-project --with yfinance …`，`--no-project` 让 `uv` 不在 skill 目录里建 `.venv`），直接 `pip install yfinance` 也可以。

不通过 Agent、只想要 Python 包和 `digital-oracle` 命令？见 [Python 包与命令行](#python-包与命令行)。

## v2.0.0 新增了什么

**真实世界价格图谱。** v1.2 读的是金融市场在给什么定价；v2.0 把这些市场争论的东西本身的价格也接了进来：一个 GPU 小时、一百万 token、一个去鹿特丹的集装箱、一兆瓦时天然气、上海的一盎司黄金、一个月的房租。

- **内置 MCP Server。** `digital-oracle mcp` 把主题快照、全部 34 个数据源和跨平台预测市场搜索提供给任何 MCP 客户端，支持 stdio 和 Streamable HTTP，只用标准库。见[安装](#安装)和 [MCP Server](#mcp-server)。
- **上手不需要任何可选包。** 没装 `yfinance` 时，`YahooPriceProvider` 会改用 Yahoo 免 Key 的 chart 接口，不再报错；`YFinanceProvider`（期权链）则用一行话说明该装什么。
- **新增 10 个免 Key 数据源（24 → 34）。** 详见[数据源一览](#数据源一览)。
  - **AI 算力与 token：** `GpuCloudProvider`（H100 / H200 / B200 在几十家云上的按需租价：最低价与中位数）、`OpenRouterProvider`（前沿大模型每百万 token 的挂牌价：中位数、地板价、旗舰档）。
  - **加密杠杆：** `CryptoOiProvider`（OKX、Bybit、Binance 三家 BTC / ETH / SOL 永续未平仓量与按持仓加权的资金费率）、`DefiYieldsProvider`（Aave v3 / Compound v3 的 USDC、USDT 存款利率，也就是链上美元利率）、`BtcMiningProvider`（算力、下次难度调整、手续费）。
  - **黄金与中国：** `SgeGoldProvider`（上金所 Au99.99 现货，以及按时间对齐后的沪金相对 COMEX 溢价，给出百分比和美元/盎司）、`ChinaFuturesProvider`（主力合约：`EC` 集运欧线、`LC` 碳酸锂、`LH` 生猪、`RB` 螺纹钢，另有 5 个品种）。
  - **能源、航运、住房与群体预测：** `RealAssetsProvider`（TTF 天然气、BDRY 干散货 ETF、实物铀信托、CBOE SKEW）、`ZillowProvider`（全美租金与房价指数，带环比和同比）、`ForecastCrowdProvider`（Manifold 与 Metaculus，用来和真金白银的赔率对照）。
- **10 个新的信号工厂和 2 张衍生卡。** `gpu_cloud_signal`、`token_price_signal`、`crypto_oi_signal`、`defi_yield_signal`、`btc_mining_signal`、`shanghai_gold_signal`、`china_futures_signal`、`real_asset_signal`、`zillow_signal`、`crowd_forecast_signal`；外加 `defi_sofr_spread_card`（链上美元利率减 SOFR）和 `forecast_gap_card`（真钱赔率减群体预测）。
- **第 9 个预设主题 `energy_shipping`，** 新数据源也接进了 `ai_bubble`、`gold`、`btc_crypto`、`recession`、`fed_rates`、`china_macro`、`geopolitics`。见[预设主题快照](#预设主题快照)。
- **降级是契约的一部分。** 没有哪个网络能同时访问所有加密交易所（Binance 对美国 IP 返回 HTTP 451，Bybit 返回 403），所以未平仓量聚合只加总答复了的交易所，并在每张卡上写明：`Binance geo-blocked (451), aggregated OKX+Bybit`。中国期货品种如果没有价格或没有成交量，直接剔除，绝不当成数字返回。Metaculus 不向匿名客户端公布社区预测，所以这类问题只列出、不给概率，更不会编一个。
- **[`SKILL.md`](SKILL.md) 的信号地图扩到 34 行，** 并新增跨市场对照：GPU 现货价对云厂商挂牌价和 token 价，航运与铀的“纸面”对“实物”，沪金对 COMEX，交易所杠杆对链上利率和 SOFR，挂牌租金对利率路径，真钱对群体预测。

v1.2 的所有接口照常可用，依然没有任何 API Key，新增数据源全部只用标准库。主版本号升级代表的是覆盖范围变大，不是破坏性改动。

## v1.2.2 更新

- Polymarket 历史概率改用 Data API v2。旧接口返回 HTTP 410 时请升级，Python 参数 `fidelity` 仍按分钟填写。
- Hyperliquid 资金费率查询支持 `kPEPE` 等大小写混合的合约代码（[#3](https://github.com/komako-workshop/digital-oracle/pull/3)）。

## v1.2.0 新增了什么

- **新增 10 个免 Key 数据源（14 → 24）。** 信用利差、盈亏平衡通胀与实际利率（FRED），VIX 家族与 put/call 比（Cboe），美元流动性管道（纽约联储、财政部现金与拍卖），跨交易所资金费率与 7×24 美股永续（Hyperliquid），稳定币增发与销毁（DefiLlama），GPU 租赁现货价（Vast.ai、Akash），中国自己的市场（中国货币网、新浪、东方财富），卖空成交量（FINRA），以及由联邦基金期货推出的美联储利率路径。详见[数据源一览](#数据源一览)。
- **原有数据源也更深了。** `CftcCotProvider.get_financial_positioning` 读取 TFF 报告——ES、NQ、ZN、ZT、DX、6J、6E、VX、BTC 期货上资管与杠杆基金各自的净持仓。`EdgarProvider.get_form4_trades` 把 Form 4 的 XML 解析成美元金额。`KalshiProvider.get_candlesticks` 与 `PolymarketProvider.get_price_history` 给出概率的 7 日、30 日走势，而不只是当前水平。
- **重写了 [`SKILL.md`](SKILL.md)。** 按步骤走的固定剧本没有了。Agent 现在按一张信号地图选路，每个数据源一行（每个数据源读什么、什么场景先调它、多久更新、会在哪里误导你），按证据层级加权，主动找市场之间的分歧，每份报告都以证伪触发条件收尾。
- **[信号卡](#信号卡)。** 每个信号一条确定性的记录：数值、数据日期、是否过期、7 日 / 30 日变化、方向。
- **[预设主题快照](#预设主题快照)。** `snapshot("recession")` 一次并行调用，就把 8 个常见问题各自该看的信号取齐。
- **[Python 包与命令行](#python-包与命令行)。** `pip install .` 之后即可 `digital-oracle snapshot gold`。
- **[带时效检查的健康体检](#自己验证)。** 在线冒烟测试新增 `STALE` 状态（接口能通，但数据悄悄停更了）和 `UNREACHABLE` 状态（主机始终不响应）。CI 在 Python 3.10–3.13 上跑离线测试，另有每晚一次的在线体检并输出账单。

v1.1 的所有接口照常可用、行为不变，依然不需要任何 API Key。

### v1.2.1 修复

在全新空环境里装上 skill、拿真实问题实测，抓出了三个问题：

- **盘前不再产出假的期权数字。** 美股开盘前 Yahoo 给的期权报价是买 0 / 卖 0，v1.2.0 会据此算出 0.78% 的「平值 IV」和 0 的预期波幅。现在 `atm_iv` 与 `implied_move()` 返回 `None`，`chain.quote_warning` 说明原因；没有报价的合约不再带 IV 和 Greeks。
- **`kalshi_signal("KXFED")` 回答的是最近一次议息会议。** 以前只读前 100 个合约、再挑成交量最大的那个，结果是一年后的会议。现在翻页读完整个系列，取最近一期未结束的会议，并在备注里给出该会议的档位阶梯；`event_ticker=` 可指定其他会议，`KalshiProvider.list_all_markets` 负责按游标翻页。
- **`uv run --no-project --with yfinance`。** 不加 `--no-project` 时，`uv` 会在已安装的 skill 目录里建一个 `.venv`。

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

### 为什么 Polymarket 和 Kalshi 的美国衰退报价相差 5.5 个百分点？

2026 年 12 月 9 日，Kalshi 的买卖中间价为 **27%**，Polymarket 报 **32.5%**。两份合约对衰退的定义和观察期都不同，不能把这两个数合成美国在 2027 年开始衰退的概率区间。

以下读数取自当天的历史报告。我们于 12 月 14 日复核交易所规则并修订了解读。点击合约名可查看交易所当前的规则原文。

| 合约 | 何时结算为 Yes |
|---|---|
| [Kalshi KXRECSSNBER-27](https://api.elections.kalshi.com/trade-api/v2/markets/KXRECSSNBER-27) | 2026 年第四季度至 2027 年第四季度之间，连续两个季度的美国实际 GDP 环比折年增长率为负。每季取美国经济分析局（BEA）首次公布的估计值，跨年也算。 |
| [Polymarket 美国在 2027 年底前衰退](https://gamma-api.polymarket.com/markets/slug/us-recession-by-end-of-2027-20260807185409760) | 2025 年第二季度至 2027 年第四季度之间，连续两个季度实际 GDP 负增长，前一季可采用当时最新的修订值。另一种满足条件的情况是，美国全国经济研究局（NBER）在 BEA 发布 2027 年第四季度初值时或之前，宣布美国在 2025 至 2027 年间发生过衰退。 |

**假设 NBER 按时宣布美国在 2027 年经历了衰退，但 Kalshi 观察期内从未连续两季出现负增长初值。** 此时 Polymarket 结算为 Yes，Kalshi 结算为 No。规则差异能解释为什么两边可能给出不同报价，无法单独解释全部价差。

### 信号证据

下表的新鲜度以 2026 年 12 月 9 日为准。pp 表示百分点，bp 表示基点。

| 信号 | 读数 | 数据日期 | 新鲜度 | 层级 | 如何解读 |
|------|------|----------|--------|------|----------|
| Kalshi `KXRECSSNBER-27`「2027 年衰退？」 | 27%（买 26 / 卖 28），累计成交 126 万张 | 2026-12-09 | ✅ | 1 | 连续两季实际 GDP 初值负增长 |
| Polymarket「2027 年底前美国衰退？」 | 32.5%，7 日 −2.00pp，30 日 +5.00pp | 2026-12-09 | ✅ 市场很薄（USD 6.88 万） | 1 | 覆盖更长时段，另有 NBER 条件 |
| Kalshi「2026 年衰退？」 | 1.5%，持平 | 2026-12-09 | ✅ | 1 | 单独的 2026 年合约 |
| 联邦基金利率期货，2027 年 6 月 | 4.67%，较 EFFR 3.89% 高 78 bp = 定价 3.1 次加息 | 2026-12-09 | ✅ | 1 | 隐含利率高于当时的有效联邦基金利率 |
| 高收益债 OAS | 3.60%，7 日 +0.09pp，上升 | 2026-12-08 | ✅ | 1 | 信用利差一周扩大 9 个基点 |
| 10Y − 2Y 利差 | 0.18pp，30 日 −0.17pp，下降 | 2026-12-08 | ✅ | 2 | 利差收窄，仍为正值 |
| VIX / VIX3M | 0.957x，上升（VIX 21.83） | 2026-12-08 | ✅ | 2 | 短期隐含波动率仍低于三个月期 |
| 标普 500 期货，杠杆基金净头寸 | −248,360 张，7 日 −15,923，下降 | 2026-12-01 | ✅ 周度 | 2 | 杠杆基金净空头增加 |
| 铜金比（x1000） | 1.48x，下降 | 2026-12-09 | ✅ | 2 | 铜价相对黄金走弱 |
| Sahm 规则 | −0.03pp，持平 | 2026-11-01 | ✅ 月度 | 3 | 低于 0.50 个百分点的触发线 |

12 月 9 日报告的数据来自 Kalshi、Polymarket、CBOT 联邦基金期货、FRED、Cboe、CFTC 和 Yahoo Finance。

### 关键分歧

截至 12 月 8 日的一周，高收益债利差扩大 9 个基点。截至 12 月 9 日的一周，Polymarket 的衰退报价下降了 2 个百分点。两个统计窗口相差一天，仅凭这些读数无法判断哪个市场先动。它的累计成交额仅约 6.88 万美元，解读短期波动时还要看流动性。CFTC 持仓数据截至 12 月 1 日，无法验证随后一周的变化。

### 证伪触发条件

这些阈值用于复核判断，交易所另有结算标准。

| 观察项 | 当时读数 | 复核条件 | 下一步 |
|---|---|---|---|
| 高收益债利差 | 3.60% | 升破 5.00% | 检查信用压力是否已扩散到多个行业 |
| VIX / VIX3M | 0.957 | 升破 1.02 | 核对短期对冲需求能否持续 |
| 2027 年 6 月联邦基金期货 | 隐含约 3.1 次加息 | 转为隐含降息 | 和通胀及就业数据一起判断降息动因 |
| Kalshi 2027 年合约 | 27% | 跌破 15% | 核对成交、买卖价差及最新 GDP 初值 |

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

有 9 个问题被问得太频繁，信号已经替你选好了。一次调用并行取回全部数据，返回的就是信号卡：

| 主题 | 问题 | 读哪些信号 |
|------|------|-----------|
| `recession` | 市场在给美国衰退定价吗？ | 曲线斜率、信用利差、萨姆规则、GDPNow、金融条件、铜金比、衰退合约与 Manifold 群体预测、Zillow 租金与房价、干散货运价 |
| `fed_rates` | 市场给美联储定了什么价？ | 联邦基金期货路径、隔夜利率、2 年期收益率、盈亏平衡通胀、实际利率、2 年期拍卖需求、美债期货持仓、Kalshi 利率合约、Zillow 挂牌租金 |
| `gold` | 黄金在被什么推动，交易拥挤吗？ | 金银价格、实际利率、盈亏平衡通胀、投机持仓、美元、7×24 黄金永续、沪金相对 COMEX 的溢价 |
| `btc_crypto` | 推动加密市场的是杠杆还是真钱？ | BTC 价格、跨交易所资金费率、OKX / Bybit / Binance 永续未平仓量、链上美元利率对 SOFR、算力与手续费、稳定币增发 / 销毁、DeFi TVL、CME 持仓、美元流动性 |
| `ai_bubble` | AI 是泡沫吗？算力和 token 的价格怎么说？ | 现货市场的 GPU 租赁价（H100 / A100 / RTX 4090）与多云按需价（H100 / H200 / B200）、前沿大模型 token 价、NVDA 现货与 7×24 永续、卖空成交量、内部人卖出、纳指持仓、信用利差 |
| `china_macro` | 中国自己的市场怎么看增长和人民币？ | 国债收益率、人民币中间价与 CNH/CNY 价差、铁矿石与螺纹钢、两融杠杆、铜、中美利差、集运欧线 / 碳酸锂 / 生猪 / 螺纹钢主力合约、沪金 |
| `us_equities` | 美股风险有多紧绷？ | 标普 500、VIX 家族与期限结构、put/call、VIX 期货、标普与纳指持仓、恐惧贪婪指数、信用、流动性 |
| `geopolitics` | 地缘风险是真被定价了，还是只在嘴上？ | 原油、欧洲天然气（TTF）、黄金、军工股、尾部风险定价、美元与日元持仓、Polymarket 上的冲突合约 |
| `energy_shipping` | 能源、运价和铀在给什么定价：供给冲击、需求，还是风平浪静？ | 布伦特与 WTI 及其价差、TTF 与 Henry Hub 天然气、干散货运价（BDRY）、集运欧线与上海原油期货、实物铀信托对铀矿股、油轮运价、SKEW 与 VIX、原油持仓 |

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
pip install ".[yfinance]"      # 另加 YFinanceProvider（期权链），YahooPriceProvider 也会改用 yfinance
```

```bash
digital-oracle topics                          # 列出 9 个预设主题
digital-oracle snapshot recession              # 实时信号卡，Markdown 格式
digital-oracle snapshot gold --json            # 同样的内容，机器可读
digital-oracle snapshot ai_bubble --prompt     # 只输出卡片行，用于提示词
digital-oracle smoke                           # 对所有数据源做在线体检
digital-oracle smoke --only fred --only cboe   # 只查这几个
digital-oracle smoke --strict --json           # 出现意料之外的非 PASS 时退出码为 1；JSON 走 stdout，表格走 stderr
digital-oracle smoke --strict --allow-blocked --jobs 4 --check-timeout 45 --summary ledger.md   # 夜间 CI 用的形式
digital-oracle smoke --list                    # --only 接受的数据源名称
digital-oracle mcp                             # stdio 上的 MCP Server，给本地 Agent 用
digital-oracle mcp --transport http --host 127.0.0.1 --port 8010   # Streamable HTTP 上的 MCP
```

`python -m digital_oracle …` 与之等价，在仓库目录里不安装也能用。

## MCP Server

`digital-oracle mcp` 是一个只用标准库写成的 [Model Context Protocol](https://modelcontextprotocol.io) 服务器：stdio 上的 JSON-RPC 2.0，或 Streamable HTTP（`POST /mcp`、`GET /health`）。支持协议版本 `2024-11-05`、`2025-03-26` 和 `2025-06-18`，没有给包增加任何依赖。客户端怎么接见[安装](#安装)。

每个工具都返回紧凑的 JSON，第一个字段是 `summary_line`，Agent 读一行就能判断要不要看其余内容：

- **`oracle_list_topics`**：9 个预设主题，以及每个主题采集哪些信号。
- **`oracle_snapshot`**（`topic`）：一个主题的全部内容，实时并行采集：信号卡、跨市场衍生卡、背离提示（走势和通常关系相反的信号对），以及没取到的信号。接受 `btc`、`ai-bubble`、`china` 这样的别名。
- **`oracle_list_providers`**（`provider`）：34 个数据源各读什么、当前环境能不能调用；指定一个数据源可以看它的全部方法和参数。
- **`oracle_signal`**（`provider`、`action`、`params`）：按名字调用任何数据源方法或信号工厂。`provider=fred, action=fred_signal, params={"series_id": "T10Y2Y"}` 返回一张信号卡；`provider=kalshi, action=list_markets, params={"series_ticker": "KXFED"}` 返回数据，原始响应已去掉，长列表已截短。
- **`oracle_search_predictions`**（`query`、`limit`）：并行搜索 Polymarket、Kalshi（真钱）和 Manifold（虚拟币），把赔率并排列出，并提醒排在最前的结果未必是同一个问题。
- **`oracle_history`**（`action`、`metric_id`、`market_id`、`days`）：从 SQLite 库读取已记录的价格历史。只有启动时带了 `--history-db` 且文件存在，这个工具才会出现。

某个数据源失败时，结果会写明它不可用和错误原因，不会补一个数字，也不会拖垮服务。

**通过 HTTP 提供服务。** HTTP 传输是无状态的，可以放在任何反向代理后面，可以直接对公网开放：

```bash
digital-oracle mcp --transport http --host 127.0.0.1 --port 8010 --allow-origin '*' --client-ip-header X-Real-IP --rate-limit-per-hour 60 --usage-log /var/log/oracle-mcp-usage.jsonl --history-db /var/lib/oracle-history/prices.sqlite
```

| 参数 | 作用 |
|---|---|
| `--rate-limit-per-hour N` | 每个客户端地址（IPv6 按 /64）每小时可调用工具的次数。超出后返回 HTTP 429 和 `Retry-After`。握手和 `tools/list` 不计入 |
| `--usage-log PATH` | 每次工具调用写一行 JSON：`ts`、`tool`、`args_summary`、`ok`、`duration_ms`、`ip_hash`。不记录 IP 地址，`ip_hash` 是加盐哈希。参数只记名字、不记取值；搜索词会保留，截到 80 个字符，其中的邮箱、形似密钥的字符串和长数字会打码 |
| `--history-db PATH` | SQLite 价格历史库（`runs`、`series_points`、`prediction_books`），只读打开。启用 `oracle_history` |
| `--allow-origin ORIGIN` | 允许调用服务的浏览器来源（CORS）。默认只允许本机页面，这样外部网站够不到本地服务。公网端点用 `'*'` 放开。不带 `Origin` 的客户端不受影响 |
| `--client-ip-header NAME` | 反向代理用来传客户端地址的请求头，让限流按真实客户端计数，而不是按代理计数 |
| `--cache-ttl SECONDS` | 相同的实时调用在这段时间内直接从内存返回（默认 60 秒） |

工具参考、反向代理示例和隐私细节：[references/mcp.md](references/mcp.md)（英文）。

## 数据源一览

34 个数据源，全部免费，**全部不需要 API Key**。「实测」一列来自本仓库的在线冒烟测试，日期是各数据源返回的最新一个数据点。前 24 行记录于 2026-12-09（美国家庭宽带），v2.0 新增的 10 行记录于 2026-12-16（菲律宾家庭宽带）。

| Provider | 来源 | 提供什么 | 依赖 | 实测（数据日期） |
|----------|------|---------|------|:----------------:|
| `PolymarketProvider` | Polymarket | 事件合约、概率、盘口、全文搜索、概率历史（7 日 / 30 日走势） | 标准库 | ✅ 2026-12-09 |
| `KalshiProvider` | Kalshi | 美国持牌合约：利率路径、衰退、CPI、指数区间、大选；日 K（7 日 / 30 日走势） | 标准库 | ✅ 2026-12-09 |
| `YahooPriceProvider` | Yahoo Finance | 股票、ETF、外汇、期货、指数的 K 线（含 `^VIX`、`^MOVE`、美元指数） | `yfinance`（可选，没装时改用标准库） | ✅ 2026-12-09 |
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
| `OpenRouterProvider` | OpenRouter 模型目录 | 前沿大模型每百万 token 的挂牌价（GPT、Claude、Gemini、DeepSeek、Llama、Grok、Mistral、Qwen）：中位数、地板价、旗舰档 | 标准库 | ✅ 实时价目表 |
| `GpuCloudProvider` | UnitedCompute | 几十家云的 GPU 按需租价（H100、H200、B200、A100、RTX 4090 / 5090）：最低价、中位数、四分位、有货的云数量 | 标准库 | ✅ 2026-12-16 |
| `CryptoOiProvider` | OKX + Bybit + Binance | BTC / ETH / SOL 永续未平仓量与按持仓加权的资金费率，只聚合当前网络能访问的交易所，并写明覆盖范围 | 标准库 | ✅ 实时（菲律宾网络可达 3 家中的 1 家） |
| `DefiYieldsProvider` | DefiLlama yields | 以太坊上 Aave v3 与 Compound v3 的 USDC / USDT 存款利率，按存款额加权，带 7 日 / 30 日变化 | 标准库 | ✅ 每小时 |
| `BtcMiningProvider` | mempool.space | 比特币全网算力（7 日均值）、预计下次难度调整、推荐手续费（sat/vB） | 标准库 | ✅ 2026-12-16 |
| `SgeGoldProvider` | 东方财富（上金所）+ Yahoo 图表接口 | Au99.99 现货（元/克），以及沪金相对 COMEX 黄金的溢价（百分比与美元/盎司），两条腿按时间对齐 | 标准库 | ✅ 2026-12-16 |
| `ChinaFuturesProvider` | 东方财富 | 中国期货主力合约：集运欧线（EC）、碳酸锂（LC）、生猪（LH）、螺纹钢（RB），以及热卷、铁矿石、焦煤、沪铜、原油 | 标准库 | ✅ 2026-12-16 |
| `RealAssetsProvider` | Yahoo 图表接口 | TTF 天然气（欧元/兆瓦时）、BDRY 干散货 ETF、实物铀信托（SRUUF、U-UN.TO）、CBOE SKEW，均带 7 日 / 30 日变化 | 标准库 | ✅ 2026-12-15 |
| `ZillowProvider` | Zillow Research CSV | 全美租金指数（ZORI）与房价指数（ZHVI），带环比与同比 | 标准库 | ✅ 2026-10-31（月度） |
| `ForecastCrowdProvider` | Manifold + Metaculus | 用来对照真钱赔率的群体预测：Manifold 虚拟币市场的概率；Metaculus 的问题列表（概率不向匿名客户端公布） | 标准库 | ✅ 实时搜索 |

未计入：`CMEFedWatchProvider`——CME 的反爬会拒绝自动化客户端，仅为接口兼容而保留，可用的替代是 `FedFundsFuturesProvider`（Kalshi 的 `KXFED` 则按每次议息会议给同一条路径定价）；`StooqProvider`——旧接口的别名，内部转发到 Yahoo。

接口说明：[references/providers.md](references/providers.md) · 交易符号：[references/symbols.md](references/symbols.md)（参考文档为英文）

## 工作原理

没有固定剧本。[`SKILL.md`](SKILL.md) 给 Agent 一张信号地图和几条硬规则，然后相信它自己会选路：

1. **拆解问题**——核心变量、时间窗口，以及是否有真金白银在交易这件事。
2. **按信号地图选路**——每个数据源一行：它读的是什么真金白银信号、什么场景该先调它、多久更新一次、会在哪里误导你。Agent 从中挑出最直接给这个问题定价的 4–8 路；个股、A 股和宏观判断用的组合各不相同。预设主题只是可选的快捷方式，不是必须的第一步。
3. **以信号卡的形式取数**——通过 `gather()` 并行拉取；某个数据源失败不会拖垮其他结果，每个数字都由代码算好并带着数据日期。
4. **按证据层级加权**——真金白银的定价最重，其次是结构与持仓，再次是慢变量基线。新闻和网页只用来核实事实，绝不当作概率的依据。
5. **找分歧**——两个市场对同一件事给出不同定价时，找出原因，以及它们为什么可以同时正确。不搞少数服从多数。
6. **输出报告**——带隐含概率或区间的核心判断 → 带日期与新鲜度的信号证据表 → 关键分歧 → 证伪触发条件 → 数据缺口。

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
python3 -m unittest discover -s tests      # 1500+ 个离线测试，不联网，几秒跑完
digital-oracle smoke                       # 把每个 provider 的每个方法对真实上游调一遍
python3 scripts/live_smoke.py              # 同一套检查，在仓库目录里直接跑，无需安装
python3 scripts/regression_runner.py all   # 18 个端到端问题，149 次在线调用
```

在线冒烟测试跑一次，就知道哪些数据源在**你的网络**下可用。如果 Agent 看起来卡住了，先跑它。每项检查落在下面一种状态：

| 状态 | 含义 |
|------|------|
| `PASS` | 调用成功，返回里有代码依赖的字段，带日期的数据也是新的 |
| `STALE` | 调用成功，但最新数据点比该数据源正常的发布节奏更旧——接口还在，数据悄悄停更了 |
| `SCHEMA-DRIFT` | 上游有响应，但内容解析不了或是空壳（「200 OK，价格字段全空」） |
| `RATE-LIMITED` | HTTP 429，或明确的限流 / 验证码页面 |
| `GEO-BLOCKED` | HTTP 401 / 403 / 451，或上游拒绝自动化客户端 |
| `UNREACHABLE` | 源站没有给出可用的响应：超时、连接被重置、DNS 失败，或者客户端重试之后网关仍然返回 HTTP 502 / 503 / 504。在机房 IP 上通常是被悄悄屏蔽；在你自己的网络上则说明对方主机挂了 |
| `FAIL` | 其他情况：HTTP 404 或 500、意料之外的异常 |
| `SKIPPED` | 没有安装可选依赖（`yfinance`）。只有期权相关的检查需要它 |

加 `--strict` 后，只要有一项不是 `PASS` 或 `SKIPPED`，退出码就是 1。例外有两处。`cme_fedwatch` 预期就是 `GEO-BLOCKED`，保留探测只是为了在状态变化时能发现。另外，三家加密交易所各有一项单独的探测（`crypto_oi` 的 `okx.` / `bybit.` / `binance.get_venue(BTC)`）：每家交易所都会屏蔽某些国家，所以其中某一家出现网络类状态是被容忍的；真正必须通过的是聚合检查，它只需要一家交易所可用。2026-12-09 在美国家庭宽带上的那次运行，除这一项预期中的屏蔽外全部通过。

`GEO-BLOCKED`、`RATE-LIMITED` 和 `UNREACHABLE` 描述的是跑测试的那个网络，而不是代码。加上 `--allow-blocked` 后，这三种状态不再让 `--strict` 失败；`STALE`、`SCHEMA-DRIFT` 和 `FAIL` 照样失败，通过的检查不足一半时也失败。`--jobs N` 让多个数据源并行检查，`--check-timeout 秒数` 会放弃卡住的检查，`--summary 文件` 把整次运行写成一份 Markdown 账单。依赖前一项结果的检查（盘口需要先从列表里拿到一个市场），在前一项没通过时会沿用它的状态，所以一个列表被屏蔽不会带出一串假警报。

两个 GitHub Actions 工作流负责持续盯着，它们的徽章就在本页顶部：

- [`ci.yml`](.github/workflows/ci.yml)（**Tests (CI)**）——每次 push 和 pull request：字节码编译、离线测试、`pip install .` 检查，覆盖 Python 3.10、3.11、3.12、3.13。不联网，不需要任何 secret。
- [`live-smoke.yml`](.github/workflows/live-smoke.yml)（**Nightly Live Sources**）——每晚一次，也可手动触发：运行 `digital-oracle smoke --strict --allow-blocked`，账单写进 job summary，完整报告作为 artifact 上传。只有出现 `STALE`、`SCHEMA-DRIFT` 或 `FAIL` 才会变红。GitHub 托管的 runner 用的是机房 IP：2026-12-09 首次在上面运行时，99 项检查通过了 83 项，唯一受影响的是 FRED——它的图表 CSV 对机房 IP 始终不响应，因此记为 `UNREACHABLE` 并被容忍，因为同样的检查在家庭宽带上是通过的。

## 项目结构

```
digital-oracle/
├── SKILL.md              # Skill 本体：证据层级、34 路信号地图、报告契约
├── pyproject.toml        # pip install . → `digital-oracle` 命令；一个可选依赖组
├── digital_oracle/       # Python 包（从仓库根目录导入，或 pip 安装）
│   ├── providers/        # 一个数据源一个模块
│   ├── cards.py          # SignalCard：确定性的数值、日期、变化量、方向
│   ├── signals.py        # 一个信号一个函数 → 信号卡，各主题共用
│   ├── snapshots.py      # snapshot(topic) 预设主题；录制 / 回放 HTTP 响应（测试用）
│   ├── cli.py            # digital-oracle topics | snapshot | smoke | mcp
│   ├── mcp_server.py     # MCP Server：stdio 与 Streamable HTTP，只用标准库
│   ├── catalog.py        # 34 个数据源，整理成可按名字调用、带 JSON 说明的方法
│   ├── predictions.py    # Polymarket + Kalshi + Manifold 并排搜索
│   ├── history.py        # 只读的 SQLite 价格历史读取器
│   ├── smoke.py          # 在线体检，带数据时效预算
│   ├── http.py           # 共用 HTTP 客户端：超时、重试、错误转换
│   ├── concurrent.py     # gather()——并行调用，容忍部分失败
│   └── cache.py          # 进程内 TTL 缓存
├── references/           # Provider 接口参考、符号目录、MCP Server 指南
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
- **Token 价和云 GPU 价都是挂牌价。** OpenRouter 和 UnitedCompute 公布的是价目表：不含企业折扣、预留容量和缓存折扣，也没有按成交量加权，两个源都没有历史，所以这些卡只有水平，没有 7 日 / 30 日变化。
- **交易所未平仓量取决于你的网络能连上谁。** Binance 对美国 IP 返回 HTTP 451，Bybit 返回 403；别的国家会丢掉别的交易所。聚合结果会写明覆盖了哪几家，两家的合计和三家的合计不能直接比较。
- **沪金溢价对标的是期货。** 它用在岸人民币把 Au99.99 和 COMEX 近月合约相比，所以含一点期货基差，而且是没有历史的实时报价。两条腿无法在 30 分钟内对齐时，卡片会明确标出。COMEX 这条腿来自延迟约 10 分钟的行情，行情快的时候溢价里会带几美元噪声，±0.3% 以内应视为平价。
- **中国期货只有实时报价。** 这个接口不提供历史；北京时间 09:00 开盘前的半小时，东方财富会把没有夜盘的品种（集运欧线、碳酸锂、生猪）清空，此时它们被报告为“已剔除”，不会被猜一个数。
- **群体预测不是钱。** Manifold 用的是虚拟币，Metaculus 靠的是声誉；Metaculus 不向匿名客户端公布社区预测，所以只能拿到问题列表。
- **Zillow 是月度数据。** 指数在每月中旬公布上个月的数；租金指数未做季节调整，要看同比。
- **卖空成交量不是空头持仓。** FINRA 的日度文件只覆盖场外成交，40–50% 的占比属于做市商的日常操作。要和这只股票自己近期的区间比。
- **利率路径是月均值。** 每张联邦基金期货合约定价的是当月有效利率的**平均值**。Provider 报告的就是这个数，以及相对当前利率已定价的基点；它不像 FedWatch 那样把一个月拆成逐次会议的概率。
- **中国数据的「记忆」很短。** 中国货币网只提供约一个月的国债收益率历史，所以当可用窗口为 25–30 天时，30 日变化用的是最早的那一行。沪深股通（北向）净买入已不再披露，返回 `None`；只有南向资金有数。
- **免费接口会限流、会改版。** CoinGecko 大约每分钟 10–30 次；DuckDuckGo 对密集搜索会限流；东方财富按来源 IP 限流；中国货币网会拒绝过大的分页。这些都是非官方或公开接口，没有 SLA，字段会变——`digital-oracle smoke` 就是为此准备的。
- **可用性取决于你的网络。** 部分数据源（如 Polymarket、Yahoo Finance、DuckDuckGo）在中国大陆需要代理才能访问；东方财富的行情主机在大陆以外不稳定（A 股 provider 会自动改走腾讯），其他大陆主机从海外访问也偏慢。CME FedWatch 在我们测过的所有网络下都被拒绝。
- **覆盖缺口。** 没有预测市场给 A 股个股定价。CFTC 金融期货持仓只覆盖 9 个合约（ES、NQ、ZN、ZT、DX、6J、6E、VX、BTC），不是所有品种。解析后的内部人交易只覆盖你请求的最近若干份 Form 4，不是完整历史。
- 本项目与上述任何数据源均无隶属关系，请遵守各自的使用条款。

## License

MIT © 2026 komako-workshop — 见 [LICENSE](LICENSE)。

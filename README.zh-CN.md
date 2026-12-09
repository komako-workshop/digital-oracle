[English](README.md) | **中文**

# Digital Oracle 📈

**让 AI Agent 用市场价格、而不是观点，来回答「概率是多少」的开源 Skill。**

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Providers](https://img.shields.io/badge/数据源-14-orange.svg)](#数据源一览)
[![API keys](https://img.shields.io/badge/API%20Key-不需要-brightgreen.svg)](#数据源一览)
[![Works with](https://img.shields.io/badge/适用于-Claude%20Code%20%7C%20Cursor%20%7C%20Codex%20%7C%20OpenClaw%20%7C%20Gemini%20CLI-8A2BE2.svg)](#安装)

> 市场是有效的。价格包含了所有公开信息。读价格，就是读市场共识。

我们生活在一个噪音泛滥的时代：有人说房价要崩，有人说黄金要上天，有人说明天就打仗。这些观点顺应的是情绪，不是数据。

交易数据不一样。一个人要把自己的钱押在某个结果上时，会比发一条短视频认真得多。**所有公开信息都已经被价格消化了。**

问你的 Agent「美国明年会衰退吗」，多数 Agent 会去总结新闻。Digital Oracle 让它去读人们**花了真金白银**表达的判断：预测市场合约、国债收益率曲线、期货持仓、期权偏度、内部人申报、信用利差与波动率。它并行拉取 3 个以上相互独立的信号，推演它们为什么会分歧，然后输出一份结构化的概率报告，从价格到结论的推理链完整可查。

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

**前置依赖：** Python 3.10+。14 个数据源里有 12 个只用标准库。价格历史与期权链（Yahoo Finance）需要一个额外的包，skill 会用 [`uv`](https://docs.astral.sh/uv/) 临时提供（`uv run --with yfinance …`），直接 `pip install yfinance` 也可以。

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

## 数据源一览

14 个数据源，全部免费，**全部不需要 API Key**。「实测」一列来自本仓库的在线冒烟测试，最近一次于 2026-12-09 在美国家庭宽带上运行。

| Provider | 来源 | 提供什么 | 依赖 | 实测 |
|----------|------|---------|------|:----:|
| `PolymarketProvider` | Polymarket | 事件合约、概率、盘口、全文搜索 | 标准库 | ✅ |
| `KalshiProvider` | Kalshi | 美国持牌合约：利率路径、衰退、CPI、指数区间、大选 | 标准库 | ✅ |
| `YahooPriceProvider` | Yahoo Finance | 股票、ETF、外汇、期货、指数的 K 线（含 `^VIX`、`^MOVE`、美元指数） | `yfinance` | ✅ |
| `YFinanceProvider` | Yahoo Finance | 美股期权链：隐含波动率、Greeks、put/call 比、最大痛点、隐含波幅 | `yfinance` | ✅ |
| `DeribitProvider` | Deribit | 加密期货期限结构、期权链、盘口 | 标准库 | ✅ |
| `USTreasuryProvider` | 美国财政部 | 名义与实际收益率曲线、盈亏平衡通胀 | 标准库 | ✅ |
| `CftcCotProvider` | CFTC | 持仓报告：投机盘与产业盘的方向 | 标准库 | ✅ |
| `CoinGeckoProvider` | CoinGecko | 加密现货价格、市值、BTC 占比 | 标准库 | ✅ |
| `EdgarProvider` | SEC EDGAR | 内部人 Form 4 申报节奏、公告全文检索 | 标准库 | ✅ |
| `BisProvider` | 国际清算银行 | 各国央行政策利率、信贷/GDP 缺口 | 标准库 | ✅ |
| `WorldBankProvider` | 世界银行 | GDP、通胀、贸易、人口 | 标准库 | ✅ |
| `FearGreedProvider` | CNN | 恐惧贪婪指数（7 个价格信号合成） | 标准库 | ✅ |
| `EastmoneyProvider` | 东方财富 + 腾讯 | A 股行情、K 线、拆单量级资金流、板块轮动 | 标准库 | ✅ |
| `WebSearchProvider` | DuckDuckGo | 没有结构化来源的数据（CDS、运价）的搜索与网页正文 | 标准库 | ✅ |

未计入：`CMEFedWatchProvider`——CME 的反爬会拒绝自动化客户端，仅为接口兼容而保留（利率路径请用 Kalshi 的 `KXFED`）；`StooqProvider`——旧接口的别名，内部转发到 Yahoo。

接口说明：[references/providers.md](references/providers.md) · 交易符号：[references/symbols.md](references/symbols.md)（参考文档为英文）

## 工作原理

1. **理解问题**——核心变量、时间窗口，以及是否有真金白银在交易这件事。
2. **选择信号**——按问题类型从信号菜单里选，至少覆盖 3 个相互独立的类别。
3. **信号路由**——去掉不相关、期限不匹配、或信息重复的信号。
4. **并行拉取**——一次 `gather()` 调用；某个数据源失败不会拖垮其他结果。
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

这个包本身不需要安装——把脚本存在仓库里，或者在任意位置用 `PYTHONPATH=/path/to/digital-oracle` 运行。

## 自己验证

```bash
python3 -m unittest discover -s tests      # 350+ 个离线测试，不联网，2 秒内跑完
python3 scripts/live_smoke.py              # 把每个 provider 的每个方法对真实上游调一遍
python3 scripts/regression_runner.py all   # 11 个端到端问题，95 次在线调用
```

`live_smoke.py` 会把每次调用归为 `PASS`、`SCHEMA-DRIFT`（接口改版）、`RATE-LIMITED`（限流）、`GEO-BLOCKED`（地区或反爬屏蔽）或 `FAIL`，跑一次就知道哪些数据源在**你的网络**下可用。如果 Agent 看起来卡住了，先跑它。

## 项目结构

```
digital-oracle/
├── SKILL.md              # Skill 本体：方法论、信号菜单、报告模板
├── digital_oracle/       # Python 包（从仓库根目录导入）
│   ├── providers/        # 一个数据源一个模块
│   ├── http.py           # 共用 HTTP 客户端：超时、重试、错误转换
│   ├── concurrent.py     # gather()——并行调用，容忍部分失败
│   ├── cache.py          # 进程内 TTL 缓存
│   └── snapshots.py      # 录制 / 回放 HTTP 响应（测试用）
├── references/           # Provider 接口参考与符号目录
├── scripts/              # 在线冒烟测试、回归脚本、各 provider 演示
└── tests/                # 离线单元测试与 fixtures
```

设计取舍：标准库优先；每个 provider 都可以注入 `http_client`；单个数据源失败不影响整批结果；测试检查的是取回的值对不对，而不只是「没抛异常」，所以上游接口改版能被发现。

## 局限与免责声明

- **不构成投资建议。** 这是一个研究工具，报告的是市场正在给什么定价。市场经常出错，概率也不是预言。请自行研究，决策后果自负。
- **价格不等于真相。** 流动性差的预测市场，一个交易者就能推动。成交额低于约 10 万美元的合约只能当作弱证据。
- **数据时效不一。** 预测市场与加密市场是实时的；Yahoo 价格是日线（可能有延迟）；美债曲线收盘后发布；CFTC 持仓每周一次、滞后三天；A 股资金流收盘后才更新；BIS 与世界银行数据滞后数月到数年。
- **免费接口会限流、会改版。** CoinGecko 大约每分钟 10–30 次；DuckDuckGo 对密集搜索会限流；东方财富按来源 IP 限流。这些都是非官方或公开接口，没有 SLA，字段会变——`live_smoke.py` 就是为此准备的。
- **可用性取决于你的网络。** 部分数据源（如 Polymarket、Yahoo Finance、DuckDuckGo）在中国大陆需要代理才能访问；东方财富的行情主机在大陆以外不稳定（A 股 provider 会自动改走腾讯）。CME FedWatch 在我们测过的所有网络下都被拒绝。
- **覆盖缺口。** 没有预测市场给 A 股个股定价。这里的 CFTC 数据只覆盖实物商品，不含股指与利率期货。内部人数据是 Form 4 的申报节奏，不是解析后的买卖金额。
- 本项目与上述任何数据源均无隶属关系，请遵守各自的使用条款。

## License

MIT © 2026 komako-workshop — 见 [LICENSE](LICENSE)。

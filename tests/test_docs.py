"""Keep the docs honest: an agent follows them literally, so drift is a bug.

Everything here is offline. The examples in SKILL.md, the READMEs and the
reference are parsed, and every name, keyword argument and link they use is
checked against the code that actually ships.
"""

from __future__ import annotations

import ast
import builtins
import dataclasses
import inspect
import json
import re
import sys
import unittest
from datetime import date
from pathlib import Path

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    tomllib = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import digital_oracle
from digital_oracle import cards as cards_module
from digital_oracle import mcp_server as mcp_module
from digital_oracle import signals as signals_module
from digital_oracle import snapshots as snapshots_module
from digital_oracle.providers.base import SignalProvider

DOCS = (
    "SKILL.md", "README.md", "README.zh-CN.md",
    "references/providers.md", "references/symbols.md", "references/mcp.md",
)
PYTHON_BLOCK = re.compile(r"```python\n(.*?)```", re.DOTALL)
RELATIVE_LINK = re.compile(r"\]\((?!https?://|#|mailto:)([^)#]+)(?:#[^)]*)?\)")

#: The thirty-four providers the docs count. CMEFedWatchProvider (blocked
#: upstream; FedFundsFuturesProvider is the working replacement) and
#: StooqProvider (legacy alias) exist but are deliberately not counted.
WORKING_PROVIDERS = {
    "PolymarketProvider",
    "KalshiProvider",
    "YahooPriceProvider",
    "YFinanceProvider",
    "DeribitProvider",
    "USTreasuryProvider",
    "CftcCotProvider",
    "CoinGeckoProvider",
    "EdgarProvider",
    "BisProvider",
    "WorldBankProvider",
    "FearGreedProvider",
    "EastmoneyProvider",
    "WebSearchProvider",
    # v1.2.0
    "FredProvider",
    "CboeProvider",
    "NyFedProvider",
    "FiscalDataProvider",
    "HyperliquidProvider",
    "DefiLlamaProvider",
    "GpuSpotProvider",
    "ChinaMacroProvider",
    "FinraProvider",
    "FedFundsFuturesProvider",
    # v2.0.0: real-world prices
    "OpenRouterProvider",
    "GpuCloudProvider",
    "CryptoOiProvider",
    "DefiYieldsProvider",
    "BtcMiningProvider",
    "SgeGoldProvider",
    "ChinaFuturesProvider",
    "RealAssetsProvider",
    "ZillowProvider",
    "ForecastCrowdProvider",
}
UNCOUNTED_PROVIDERS = {"CMEFedWatchProvider", "StooqProvider"}
#: The only providers that need a third-party package.
YFINANCE_PROVIDERS = {"YahooPriceProvider", "YFinanceProvider"}
PROVIDER_COUNT = len(WORKING_PROVIDERS)
STDLIB_COUNT = PROVIDER_COUNT - len(YFINANCE_PROVIDERS)

PROVIDER_ROW = re.compile(r"^\| `(\w+Provider)` \|.*$", re.MULTILINE)
#: A table row whose first cell is a lowercase identifier in backticks. In the
#: READMEs that shape is reserved for the preset-topic table.
TOPIC_ROW = re.compile(r"^\| `([a-z][a-z0-9_]*)` \|", re.MULTILINE)

#: One row of the SKILL.md signal atlas:
#: ``| **`XProvider`** · T1<br>`method()` … | reads | reach for it when | cadence · traps |``
ATLAS_ROW = re.compile(r"^\| \*\*`(\w+Provider)`\*\* · (T[1-4](?:–[1-4])?)<br>(.*)\|\s*$", re.MULTILINE)
BACKTICKED = re.compile(r"`([^`\n]+)`")
BASH_BLOCK = re.compile(r"```bash\n(.*?)```", re.DOTALL)
REPO_SLUG = "komako-workshop/digital-oracle"

#: Counts that were true in an earlier release. Each pattern is narrow on
#: purpose: "10 new providers" or "14 → 24" must not trip it.
STALE_COUNT_PATTERNS = (
    r"(?<!\d)(?:1[2-5]|24) (?:data |working )?(?:providers|sources)\b",   # "14 providers", "24 data sources"
    r"(?<!\d)(?:1[2-5]|24) ?个(?:数据源|来源| ?[Pp]rovider)",                # "14 个数据源"
    r"(?i)\b(?:twelve|thirteen|fourteen|fifteen|twenty-four) (?:data |working )?(?:providers|sources)\b",
    r"(?i)\bof the (?:twelve|thirteen|fourteen|fifteen|twenty-four)\b",   # "Twelve of the fourteen providers"
    r"(?i)\bother (?:eleven|twelve|thirteen|twenty-two)\b",               # "the other twelve use only stdlib"
    r"(?<!\d)1[0-3] of (?:the )?1[2-5]\b",                                # "12 of 14", "12 of the 14"
    r"(?<!\d)22 of (?:the )?24\b",                                        # "22 of 24"
    r"(?i)\ball (?:1[2-5]|24)\b",                                         # "All 14 providers"
    r"(?:1[2-5]|24) 个数据源里",                                             # "14 个数据源里有 12 个"
    r"(?:data%20providers|数据源)-(?:1[2-5]|24)\b",                         # shields.io badges
    r"(?i)(?<!\d)24-source\b",                                            # "The 24-Source Signal Atlas"
)


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def python_blocks(name: str) -> list[str]:
    return PYTHON_BLOCK.findall(read(name))


def parsed_blocks() -> list[tuple[str, ast.Module]]:
    trees = []
    for name in DOCS:
        for index, block in enumerate(python_blocks(name)):
            trees.append((f"{name} block {index + 1}", ast.parse(block)))
    return trees


def atlas_rows() -> dict[str, tuple[str, list[str]]]:
    """Provider → (tier, [entry points, reads, reach for it when, cadence · traps])."""
    rows: dict[str, tuple[str, list[str]]] = {}
    for match in ATLAS_ROW.finditer(read("SKILL.md")):
        cells = [cell.strip() for cell in match.group(3).split(" | ")]
        rows[match.group(1)] = (match.group(2), cells)
    return rows


def signal_factories() -> set[str]:
    return {name for name in signals_module.__all__ if name.endswith("_signal")}


def code_vocabulary() -> set[str]:
    """Every public name an agent could legitimately be told to use.

    Module-level names, attributes and dataclass fields of every exported
    class, the parameter names of every public callable, and the topic ids.
    """
    names: set[str] = set(dir(builtins))
    owners: list[object] = [digital_oracle, signals_module, cards_module, snapshots_module]
    owners += [getattr(digital_oracle, name) for name in digital_oracle.__all__]
    owners += [signals_module.SignalOutput, snapshots_module.SnapshotResult, digital_oracle.GatherResult]
    for owner in owners:
        if not (inspect.ismodule(owner) or inspect.isclass(owner)):
            continue
        for attribute in dir(owner):
            if attribute.startswith("_"):
                continue
            names.add(attribute)
            member = getattr(owner, attribute, None)
            if callable(member):
                try:
                    names.update(inspect.signature(member).parameters)
                except (TypeError, ValueError):
                    pass
        if inspect.isclass(owner) and dataclasses.is_dataclass(owner):
            names.update(field.name for field in dataclasses.fields(owner))
    names.update(topic.id for topic in digital_oracle.list_topics())
    names.update(mcp_module.tool_names())  # what an agent calls when the oracle is connected over MCP
    return names


def regression_scenarios() -> tuple[int, int]:
    """(scenarios, live calls) in scripts/regression_runner.py, read from its source."""
    tree = ast.parse(read("scripts/regression_runner.py"))
    scenarios = calls = 0
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Subscript)):
            continue
        target = node.targets[0].value
        if isinstance(target, ast.Name) and target.id == "TESTS" and isinstance(node.value, ast.Tuple):
            scenarios += 1
            calls += len(node.value.elts[1].keys)  # type: ignore[attr-defined]
    return scenarios, calls


class VersionTests(unittest.TestCase):
    def test_skill_frontmatter_matches_package_version(self) -> None:
        match = re.search(r"^version:\s*(\S+)\s*$", read("SKILL.md"), re.MULTILINE)
        self.assertIsNotNone(match, "SKILL.md frontmatter has no version")
        assert match is not None
        self.assertEqual(match.group(1), digital_oracle.__version__)

    def test_skill_frontmatter_has_name_and_description(self) -> None:
        frontmatter = read("SKILL.md").split("---")[1]
        self.assertRegex(frontmatter, r"(?m)^name:\s*digital-oracle\s*$")
        self.assertRegex(frontmatter, r"(?m)^description:\s*\S")

    def test_skill_frontmatter_is_clean(self) -> None:
        """Only the keys a skill loader reads, each on one line, nothing else."""
        text = read("SKILL.md")
        self.assertTrue(text.startswith("---\n"), "frontmatter must open the file")
        lines = text.split("---")[1].strip().splitlines()
        keys = [line.split(":", 1)[0] for line in lines]
        self.assertEqual(keys, ["name", "version", "description", "metadata"])
        self.assertIn('"bins": ["uv"]', lines[3], "OpenClaw needs to know the skill shells out to uv")

    def test_skill_description_is_a_usable_trigger(self) -> None:
        """The description is all a host model sees before it decides to load the skill."""
        match = re.search(r'(?m)^description: "([^"\n]+)"$', read("SKILL.md").split("---")[1])
        self.assertIsNotNone(match, "description must be one double-quoted line without inner double quotes")
        assert match is not None
        description = match.group(1)
        self.assertLessEqual(len(description), 1024, "Agent Skills cap the description at 1024 characters")
        self.assertGreater(len(description), 300)
        self.assertIn(f"{PROVIDER_COUNT} zero-API-key live financial sources", description)
        for trigger in ("Polymarket", "Kalshi", "FRED", "CFTC", "CBOE", "NY Fed", "Hyperliquid",
                        "H100 GPU spot", "SEC EDGAR", "A-share", "probability"):
            with self.subTest(trigger=trigger):
                self.assertIn(trigger, description)


class ExportTests(unittest.TestCase):
    def test_everything_in_all_is_importable(self) -> None:
        missing = [name for name in digital_oracle.__all__ if not hasattr(digital_oracle, name)]
        self.assertEqual(missing, [])

    def test_provider_classes_are_exactly_the_documented_set(self) -> None:
        exported = {
            name
            for name in digital_oracle.__all__
            if isinstance(getattr(digital_oracle, name), type)
            and issubclass(getattr(digital_oracle, name), SignalProvider)
            and getattr(digital_oracle, name) is not SignalProvider
        }
        self.assertEqual(exported, WORKING_PROVIDERS | UNCOUNTED_PROVIDERS)


class CodeExampleTests(unittest.TestCase):
    def test_every_python_block_parses(self) -> None:
        for name in DOCS:
            for index, block in enumerate(python_blocks(name)):
                with self.subTest(doc=name, block=index + 1):
                    try:
                        ast.parse(block)
                    except SyntaxError as exc:  # pragma: no cover - failure path
                        self.fail(f"{name} block {index + 1} is not valid Python: {exc}")

    def test_every_imported_name_exists(self) -> None:
        for label, tree in parsed_blocks():
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom) or not node.module:
                    continue
                if not node.module.startswith("digital_oracle"):
                    continue
                module = __import__(node.module, fromlist=["_"])
                for alias in node.names:
                    with self.subTest(doc=label, name=alias.name):
                        self.assertTrue(
                            hasattr(module, alias.name),
                            f"{label} imports {alias.name} from {node.module}, which does not exist",
                        )

    def test_keyword_arguments_match_the_dataclasses(self) -> None:
        """Catches examples like ``ExchangeRateQuery(country=...)`` (the field is ``countries``)."""
        checked = 0
        for label, tree in parsed_blocks():
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                    continue
                target = getattr(digital_oracle, node.func.id, None)
                if not (isinstance(target, type) and dataclasses.is_dataclass(target)):
                    continue
                fields = {field.name for field in dataclasses.fields(target) if field.init}
                for keyword in node.keywords:
                    if keyword.arg is None:
                        continue
                    checked += 1
                    with self.subTest(doc=label, call=node.func.id, kwarg=keyword.arg):
                        self.assertIn(keyword.arg, fields)
        self.assertGreater(checked, 30, "expected the docs to contain many query examples")

    def test_called_methods_exist_on_the_providers(self) -> None:
        """``provider.method(...)`` where the variable was assigned from a provider class."""
        checked = 0
        for label, tree in parsed_blocks():
            bound: dict[str, type] = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                    func = node.value.func
                    target = getattr(digital_oracle, func.id, None) if isinstance(func, ast.Name) else None
                    if isinstance(target, type) and issubclass(target, SignalProvider):
                        for assigned in node.targets:
                            if isinstance(assigned, ast.Name):
                                bound[assigned.id] = target
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                    continue
                owner = node.func.value
                if isinstance(owner, ast.Name) and owner.id in bound:
                    checked += 1
                    with self.subTest(doc=label, call=f"{owner.id}.{node.func.attr}"):
                        self.assertTrue(
                            callable(getattr(bound[owner.id], node.func.attr, None)),
                            f"{bound[owner.id].__name__} has no method {node.func.attr}",
                        )
        self.assertGreater(checked, 30)


class ProviderCoverageTests(unittest.TestCase):
    def test_readmes_list_every_working_provider(self) -> None:
        for name in ("README.md", "README.zh-CN.md", "SKILL.md"):
            text = read(name)
            for provider in WORKING_PROVIDERS:
                with self.subTest(doc=name, provider=provider):
                    self.assertIn(provider, text)

    def test_provider_tables_have_one_row_per_working_provider(self) -> None:
        self.assertEqual(PROVIDER_COUNT, 34)
        for name in ("README.md", "README.zh-CN.md"):
            rows = [match.group(1) for match in PROVIDER_ROW.finditer(read(name))]
            with self.subTest(doc=name):
                self.assertEqual(set(rows), WORKING_PROVIDERS)
                self.assertEqual(len(rows), PROVIDER_COUNT, "a provider is listed twice")

    def test_provider_tables_state_the_right_dependency(self) -> None:
        """Only the two Yahoo providers may claim (or need) ``yfinance``."""
        for name in ("README.md", "README.zh-CN.md"):
            for match in PROVIDER_ROW.finditer(read(name)):
                cells = [cell.strip() for cell in match.group(0).strip().strip("|").split("|")]
                with self.subTest(doc=name, provider=match.group(1)):
                    self.assertEqual(len(cells), 5, "provider rows have five columns")
                    dependency = cells[3]
                    if match.group(1) in YFINANCE_PROVIDERS:
                        self.assertIn("yfinance", dependency)
                    else:
                        self.assertIn(dependency, ("stdlib", "标准库"))

    def test_reference_has_a_section_per_working_provider(self) -> None:
        sections = set(re.findall(r"^## (\w+Provider)\s*$", read("references/providers.md"), re.MULTILINE))
        self.assertEqual(sections, WORKING_PROVIDERS)

    def test_no_stale_provider_counts(self) -> None:
        for name in DOCS:
            text = read(name)
            for pattern in STALE_COUNT_PATTERNS:
                with self.subTest(doc=name, pattern=pattern):
                    self.assertNotRegex(text, pattern)

    def test_stale_count_patterns_catch_old_wording_only(self) -> None:
        """The guard above is only worth having if it fires on the real leftovers."""
        stale = (
            "Fourteen providers, all free",
            "Twelve of the fourteen providers run on the standard library alone",
            "12 of 14 providers are pure stdlib",
            "12 of the 14 providers have zero external dependencies",
            "**All 14 providers:**",
            "14 个数据源，全部免费",
            "14 个数据源里有 12 个只用标准库",
            "the other twelve use only the Python standard library",
            "badge/data%20providers-14-orange.svg",
            "badge/数据源-14-orange.svg",
            "pulls from 14 data sources",
            "13 providers",
            # v1.2 wording, stale since v2.0
            "Twenty-four providers, all free",
            "Twenty-two of the twenty-four providers run on the standard library alone",
            "22 of 24 providers are pure stdlib",
            "**All 24 providers:**",
            "24 个数据源里有 22 个只用标准库",
            "badge/data%20providers-24-orange.svg",
            "badge/数据源-24-orange.svg",
            "## The 24-Source Signal Atlas",
            "the other twenty-two use only the standard library",
        )
        fresh = (
            "Thirty-four providers, all free",
            "Thirty-two of the thirty-four providers run on the standard library alone",
            "32 of 34 providers are pure stdlib",
            "**All 34 providers:**",
            "34 个数据源里有 32 个只用标准库",
            "Ten new providers (14 → 24)",
            "Ten new providers (24 → 34)",
            "10 new providers",
            "badge/data%20providers-34-orange.svg",
            "## The 34-Source Signal Atlas",
            "12 signal groups, 5 derived cards",
            "n=14 offers",
            "114 sources",
            "24x7 perps and 24h volume",
            "124 providers",
        )
        def hits(text: str) -> bool:
            return any(re.search(pattern, text) for pattern in STALE_COUNT_PATTERNS)

        for text in stale:
            with self.subTest(stale=text):
                self.assertTrue(hits(text), f"stale wording not caught: {text!r}")
        for text in fresh:
            with self.subTest(fresh=text):
                self.assertFalse(hits(text), f"false positive on: {text!r}")

    def test_docs_state_the_current_counts(self) -> None:
        self.assertIn(f"data%20providers-{PROVIDER_COUNT}-", read("README.md"))
        self.assertIn(f"数据源-{PROVIDER_COUNT}-", read("README.zh-CN.md"))
        self.assertIn(f"{PROVIDER_COUNT} 个数据源", read("README.zh-CN.md"))
        skill = read("SKILL.md")
        self.assertIn(f"All {PROVIDER_COUNT} providers", skill)
        self.assertRegex(skill, rf"\b{STDLIB_COUNT} of (?:the )?{PROVIDER_COUNT}\b")
        self.assertRegex(read("references/providers.md"), rf"(?i)\b{STDLIB_COUNT}\b|thirty-two")

    def test_no_track_record_feature_is_promised(self) -> None:
        """There is no Brier-score / track-record scoreboard; the docs must not imply one."""
        for name in DOCS:
            with self.subTest(doc=name):
                self.assertNotRegex(read(name), r"(?i)brier")
                self.assertNotRegex(read(name), r"(?i)track[- ]record|leaderboard|scoreboard|战绩|打分榜")


class SkillAtlasTests(unittest.TestCase):
    """SKILL.md routes by a 34-row atlas; every row has to describe code that exists."""

    def test_atlas_has_exactly_one_row_per_working_provider(self) -> None:
        text = read("SKILL.md")
        self.assertIn(f"## The {PROVIDER_COUNT}-Source Signal Atlas", text)
        listed = [match.group(1) for match in ATLAS_ROW.finditer(text)]
        self.assertEqual(len(listed), PROVIDER_COUNT, "a provider is missing from the atlas or listed twice")
        self.assertEqual(set(listed), WORKING_PROVIDERS)

    def test_every_row_says_what_when_and_how_fresh(self) -> None:
        for provider, (tier, cells) in atlas_rows().items():
            with self.subTest(provider=provider):
                self.assertRegex(tier, r"^T[1-4](–[1-4])?$")
                self.assertEqual(len(cells), 4, "entry points | reads | reach for it when | cadence · traps")
                for label, cell in zip(("reads", "reach for it when", "cadence and traps"), cells[1:]):
                    self.assertGreater(len(cell), 40, f"the {label!r} cell is too thin to route on")

    def test_tiers_follow_the_evidence_hierarchy(self) -> None:
        rows = atlas_rows()
        for provider in ("BisProvider", "WorldBankProvider", "ZillowProvider", "ForecastCrowdProvider"):
            self.assertEqual(rows[provider][0], "T3", f"{provider} is a slow baseline")
        self.assertEqual(rows["WebSearchProvider"][0], "T4", "web text only verifies facts")
        for provider in ("PolymarketProvider", "KalshiProvider", "FedFundsFuturesProvider", "GpuSpotProvider",
                         "HyperliquidProvider", "DefiLlamaProvider", "EdgarProvider", "YFinanceProvider",
                         "GpuCloudProvider", "OpenRouterProvider", "DefiYieldsProvider", "SgeGoldProvider",
                         "ChinaFuturesProvider", "RealAssetsProvider"):
            self.assertEqual(rows[provider][0], "T1", f"{provider} is money on the line")
        for provider in ("CftcCotProvider", "NyFedProvider", "FiscalDataProvider", "USTreasuryProvider",
                         "BtcMiningProvider"):
            self.assertEqual(rows[provider][0], "T2", f"{provider} is structure and positioning")
        for tier in ("1 · Money on the line", "2 · Structure and positioning", "3 · Slow baselines", "4 · News and web"):
            self.assertIn(f"| **{tier}** |", read("SKILL.md"))

    def test_entry_points_are_real_methods(self) -> None:
        checked = 0
        for provider, (_, cells) in atlas_rows().items():
            methods = re.findall(r"`(\w+)\(\)`", cells[0])
            self.assertTrue(methods, f"{provider} lists no entry point")
            for method in methods:
                checked += 1
                with self.subTest(provider=provider, method=method):
                    self.assertTrue(
                        callable(getattr(getattr(digital_oracle, provider), method, None)),
                        f"{provider} has no method {method}",
                    )
            # Methods named anywhere else in the row belong to that provider too.
            for method in re.findall(r"`(\w+)\(\)`", " ".join(cells[1:])):
                with self.subTest(provider=provider, mentioned=method):
                    owners = (getattr(digital_oracle, provider), signals_module, *self._result_types(provider))
                    self.assertTrue(any(callable(getattr(owner, method, None)) for owner in owners),
                                    f"{method}() is not on {provider}, its results, or digital_oracle.signals")
        self.assertGreaterEqual(checked, 60)

    @staticmethod
    def _result_types(provider: str) -> tuple[type, ...]:
        return {
            "YFinanceProvider": (digital_oracle.OptionsChain,),
            "KalshiProvider": (digital_oracle.KalshiProvider,),
            "ChinaMacroProvider": (digital_oracle.ChinaMacroSnapshot,),
        }.get(provider, ())

    def test_identifiers_in_the_atlas_exist_in_code(self) -> None:
        rows = atlas_rows()

        def caps(provider: str) -> set[str]:
            return {token for token in BACKTICKED.findall(" ".join(rows[provider][1]))
                    if re.fullmatch(r"[A-Z0-9][A-Z0-9 ]+", token)}

        fred = caps("FredProvider")
        self.assertEqual(fred - set(digital_oracle.FRED_SERIES), set(), "not on the FRED whitelist")
        self.assertEqual(set(digital_oracle.FRED_SERIES) - fred, set(), "whitelisted but missing from the atlas")
        self.assertEqual(caps("CftcCotProvider"), set(digital_oracle.TFF_MARKETS))

        from digital_oracle.providers.cboe import CBOE_INDEXES
        from digital_oracle.providers.gpu_spot import VAST_MODEL_NAMES

        self.assertLessEqual(caps("CboeProvider"), set(CBOE_INDEXES))
        self.assertEqual(caps("GpuSpotProvider"), set(VAST_MODEL_NAMES))
        # Kalshi series are remote ids: the atlas may only name ones the reference documents.
        reference = read("references/providers.md")
        for series in caps("KalshiProvider"):
            with self.subTest(series=series):
                self.assertIn(f"`{series}`", reference)

    def test_known_traps_are_spelled_out(self) -> None:
        """The mistakes an agent makes when a row is vague, each pinned to the row that prevents it."""
        rows = {provider: " | ".join(cells) for provider, (_, cells) in atlas_rows().items()}
        expectations = {
            "CftcCotProvider": ("as of Tuesday, released Friday", "physical commodities only"),
            "FinraProvider": ("short-sale volume, not short interest",),
            "ChinaMacroProvider": ("`northbound_net_cny` is `None`", "not zero", "`delta_30d` can be `None`"),
            "GpuSpotProvider": ("thin spot market", "`trend n/a`", "report `n`", "`is_thin`"),
            "HyperliquidProvider": ("`trend n/a`", "`annualized_pct`", "`open_interest_usd`"),
            "FedFundsFuturesProvider": ("monthly average rate, not per-meeting odds", "`KXFED`",
                                        "never call `CMEFedWatchProvider`", "`current_effr`"),
            "KalshiProvider": ("`KXFED`", "always pass `category`", "not 50%", "`list_markets()` is one page",
                               "`list_all_markets()`", "nearest open event", "`event_ticker`", "`output.notes`"),
            "PolymarketProvider": ("**not** 0%", "100K USD"),
            "EastmoneyProvider": ("after the close", "derived"),
            "YFinanceProvider": ("0DTE", "`yfinance`", "returns an object, not a list", "`.expirations`",
                                 "bid 0 / ask 0", "`quote_warning`", "never quote an IV from an unquoted chain"),
            "YahooPriceProvider": ("`yfinance`", "`yahoo_signal()`"),
            "EdgarProvider": ("10b5-1", "`filings_failed`"),
            "FredProvider": ("3.60 = 360 bp", "`change_vs_previous`"),
            "FearGreedProvider": ("never count it as independent",),
            "WorldBankProvider": ("Never a timing signal",),
            "WebSearchProvider": ("never evidence",),
            # v2.0: real-world prices
            "GpuCloudProvider": ("List prices with no history", "`trend n/a`", "Report `n`", "`is_thin`", "`feed_stale`"),
            "OpenRouterProvider": ("List prices with no history", "`trend n/a`", "`blended_usd_per_mtok`",
                                   "weeks apart, never hours"),
            "CryptoOiProvider": ("`trend n/a`", "HTTP 451", "`coverage_note`", "Binance geo-blocked (451), aggregated OKX+Bybit",
                                 "never compare a partial total with a full one", "raises only when no venue answers"),
            "DefiYieldsProvider": ("`apy_base`", "token incentives are excluded", "dated by the fetch"),
            "BtcMiningProvider": ("read the 7-day average", "`trend n/a`", "an empty mempool, not a broken feed"),
            "SgeGoldProvider": ("`trend n/a`", "`is_time_matched`", "`leg_gap_seconds`",
                                "front-month futures, not London spot"),
            "ChinaFuturesProvider": ("`trend n/a`", "main-continuous aliases", "`errors`", "never returned as a number",
                                     "come back blank"),
            "RealAssetsProvider": ("euros per MWh, not dollars", "not a volatility level", "raises `ValueError`",
                                   "`yahoo_signal()`"),
            "ZillowProvider": ("3 to 7 weeks old by design", "not seasonally adjusted", "never a timing signal"),
            "ForecastCrowdProvider": ("never the anchor of a call", "`probability` is `None`", "not 0%", "`is_thin`"),
        }
        for provider, phrases in expectations.items():
            for phrase in phrases:
                with self.subTest(provider=provider, phrase=phrase):
                    self.assertIn(phrase, rows[provider])
        # The claims above are only true while the code keeps behaving that way.
        connect = {field.name: field for field in dataclasses.fields(digital_oracle.StockConnectFlow)}
        self.assertIn("northbound_net_cny", connect)
        self.assertEqual(digital_oracle.GpuSpotQuote(
            model="H100", venue="akash", median=1.0, p25=None, p75=None, low=1.0, high=1.0, n=3,
            n_available=1, as_of="2026-12-09", note="").is_thin, True)
        # v2.0 claims, pinned to the code that makes them true.
        from digital_oracle.providers.crypto_oi import VenueFailure, VenueOpenInterest
        from digital_oracle.providers.forecast_crowd import THIN_FORECASTERS
        from digital_oracle.providers.sge_gold import MAX_LEG_GAP_SECONDS

        okx = VenueOpenInterest("OKX", "BTC", "BTC-USDT-SWAP", 1.0, 1.0, 1.0, None, 8.0, "2026-12-09T00:00:00Z")
        bybit = VenueOpenInterest("Bybit", "BTC", "BTCUSDT", 1.0, 1.0, 1.0, None, 8.0, "2026-12-09T00:00:00Z")
        partial = digital_oracle.AggregatedOpenInterest(
            "BTC", (okx, bybit), (VenueFailure("Binance", "geo-blocked (451)", 451),))
        self.assertEqual(partial.coverage_note, "Binance geo-blocked (451), aggregated OKX+Bybit")
        self.assertEqual(THIN_FORECASTERS, 20, "the atlas says: under 20 forecasters")
        self.assertEqual(MAX_LEG_GAP_SECONDS, 30 * 60, "the atlas says: within 30 minutes")
        self.assertEqual(set(digital_oracle.CHINA_MAIN_CONTRACTS), {"EC", "LC", "LH", "RB", "HC", "I", "JM", "CU", "SC"})
        self.assertEqual(set(digital_oracle.REAL_ASSET_SYMBOLS), {"TTF=F", "BDRY", "SRUUF", "U-UN.TO", "^SKEW"})
        from digital_oracle.providers.gpu_cloud import DEFAULT_CLOUD_MODELS

        self.assertEqual(DEFAULT_CLOUD_MODELS, ("H100", "H200", "B200"))

    def test_blocked_and_legacy_providers_are_never_recommended(self) -> None:
        skill = read("SKILL.md")
        self.assertNotIn("StooqProvider", skill, "a legacy alias has no place in the routing guide")
        mentions = [line for line in skill.splitlines() if "CMEFedWatchProvider" in line]
        self.assertEqual(len(mentions), 1, "name the blocked provider once, where its replacement lives")
        self.assertIn("never call `CMEFedWatchProvider`", mentions[0])
        self.assertIn("`get_fed_rate_path()`", mentions[0])
        self.assertIn("`KXFED`", mentions[0])
        self.assertTrue(callable(digital_oracle.FedFundsFuturesProvider.get_fed_rate_path))


class SkillContractTests(unittest.TestCase):
    """The parts of SKILL.md that decide how an agent behaves, pinned to the code they describe."""

    def test_skill_stays_compact(self) -> None:
        lines = read("SKILL.md").count("\n")
        self.assertGreaterEqual(lines, 200, "the skill lost a section")
        self.assertLessEqual(lines, 360, "SKILL.md is a briefing, not a manual: move detail to references/")
        blocks = python_blocks("SKILL.md")
        self.assertLessEqual(len(blocks), 2, "signatures belong in references/providers.md")
        self.assertLessEqual(sum(block.count("\n") for block in blocks), 40)

    def test_backticked_identifiers_exist_in_code(self) -> None:
        """Zero stale references: every code-shaped name in SKILL.md resolves to something real."""
        vocabulary = code_vocabulary()
        prose = PYTHON_BLOCK.sub("", read("SKILL.md"))
        checked = 0
        for token in sorted(set(BACKTICKED.findall(prose))):
            call = re.fullmatch(r"(?:\w+\.)?(\w+)\(\)", token)
            snake = re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+", token)
            dotted = re.fullmatch(r"([a-z_]+)\.([a-z_]+)", token)
            camel = re.fullmatch(r"[A-Z][a-z]+(?:[A-Z][A-Za-z0-9]*)+", token)
            if token.startswith("digital_oracle."):
                checked += 1
                with self.subTest(module=token):
                    __import__(token)
                continue
            name = (call.group(1) if call else snake.group(0) if snake
                    else dotted.group(2) if dotted else camel.group(0) if camel else None)
            if name is None:
                continue
            checked += 1
            with self.subTest(token=token):
                self.assertIn(name, vocabulary, f"SKILL.md mentions `{token}`, which does not exist in the code")
        self.assertGreater(checked, 90, "expected SKILL.md to name its entry points in backticks")

    def test_signal_factories_are_all_listed_and_all_real(self) -> None:
        expected = signal_factories()
        self.assertEqual(len(expected), 32)
        for name in ("SKILL.md", "references/providers.md"):
            mentioned = set(re.findall(r"`(?:sig\.)?(\w+_signal)\(", read(name)))
            with self.subTest(doc=name):
                self.assertEqual(mentioned, expected)

    def test_reference_factory_signatures_match_the_code(self) -> None:
        reference = read("references/providers.md")
        for name in sorted(signal_factories()):
            parameters = inspect.signature(getattr(signals_module, name)).parameters
            match = re.search(rf"^\| `{name}\(([^`]*)\)` \|", reference, re.MULTILINE)
            with self.subTest(factory=name):
                self.assertIsNotNone(match, f"{name} has no row in the factory table")
                assert match is not None
                arguments = ast.parse(f"def documented({match.group(1)}): pass").body[0].args  # type: ignore[attr-defined]
                names = [arg.arg for arg in (*arguments.args, *arguments.kwonlyargs)]
                self.assertEqual(names, list(parameters))
                self.assertEqual(
                    [arg.arg for arg in arguments.kwonlyargs],
                    [key for key, value in parameters.items() if value.kind is value.KEYWORD_ONLY],
                    "keyword-only arguments must be documented after the *",
                )
                defaults = [*arguments.defaults, *(d for d in arguments.kw_defaults if d is not None)]
                real = [value.default for value in parameters.values() if value.default is not value.empty]
                self.assertEqual([ast.literal_eval(default) for default in defaults], real)

    def test_derived_card_builders_exist(self) -> None:
        for name in ("SKILL.md", "references/providers.md"):
            builders = set(re.findall(r"`(\w+_card)\(", read(name)))
            self.assertGreaterEqual(len(builders), 9, f"{name} should list the derived-card builders")
            for builder in builders:
                with self.subTest(doc=name, builder=builder):
                    self.assertTrue(callable(getattr(cards_module, builder, None)))

    def test_documented_commands_run(self) -> None:
        from digital_oracle import cli, smoke

        parser = cli.build_parser()
        skill = read("SKILL.md")
        commands = re.findall(r"python3 -m digital_oracle ([^`#\n]+)", skill)
        self.assertGreaterEqual(len(commands), 2)
        providers = {check.provider for check in smoke.build_checks()}
        for command in commands:
            argv = command.replace("<topic>", "gold").split()
            with self.subTest(command=command.strip()):
                args = parser.parse_args(argv)  # argparse exits on an unknown flag or command
                for name in getattr(args, "only", []):
                    self.assertIn(name, providers)
        bash = "\n".join(BASH_BLOCK.findall(skill))
        self.assertIn("uv run --no-project --with yfinance", bash)
        self.assertNotIn("pip install .", skill, "the skill runs in place; installing is the README's business")

    def test_uv_never_runs_as_a_project_inside_the_skill_folder(self) -> None:
        """The skill folder holds a pyproject.toml, so a bare ``uv run`` builds a .venv inside it."""
        sources = [*DOCS, "digital_oracle/providers/yahoo.py", "digital_oracle/providers/yfinance_provider.py"]
        seen = 0
        for name in sources:
            for line in read(name).splitlines():
                if "uv run" not in line:
                    continue
                seen += 1
                with self.subTest(file=name, line=line.strip()[:80]):
                    self.assertEqual(line.count("uv run"), line.count("uv run --no-project"))
            with self.subTest(file=name):
                self.assertNotIn("--target .deps", read(name), "do not tell the agent to install into the skill folder")
        self.assertGreaterEqual(seen, 5, "SKILL.md, both READMEs and both ImportError messages name the command")
        self.assertIn("`--no-project`", read("SKILL.md"), "say why the flag is there")

    def test_options_docs_describe_the_unquoted_chain_guard(self) -> None:
        from digital_oracle.providers.yfinance_provider import UNQUOTED_CHAIN_WARNING

        reference = " ".join(read("references/providers.md").split())
        self.assertIn(UNQUOTED_CHAIN_WARNING, reference, "the reference must quote the warning the code emits")
        for name in ("atm_quoted", "quote_warning", "is_quoted", "has_two_sided_quote"):
            with self.subTest(name=name):
                self.assertIn(name, reference)
                owner = digital_oracle.OptionContract if "is_quoted" in name or "two_sided" in name \
                    else digital_oracle.OptionsChain
                self.assertIsInstance(getattr(owner, name), property)

    def test_get_expirations_return_shape_is_spelled_out(self) -> None:
        fields = [field.name for field in dataclasses.fields(digital_oracle.OptionsExpirations)]
        self.assertEqual(fields, ["ticker", "expirations"])
        reference = read("references/providers.md")
        self.assertIn("# -> OptionsExpirations, an object, NOT a list", reference)
        self.assertIn("expirations.expirations -> (", reference)

    def test_kalshi_signal_docs_match_its_default(self) -> None:
        parameters = inspect.signature(signals_module.kalshi_signal).parameters
        self.assertEqual(parameters["prefer"].default, "nearest")
        self.assertIsNone(parameters["event_ticker"].default)
        reference = read("references/providers.md")
        for phrase in ('`prefer="nearest"`', '`event_ticker="KXFED-27MAR"`', '`prefer="volume"`', "`output.notes`",
                       "kalshi.list_all_markets(", "or the 40 around the quoted", "raises ProviderError"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, reference)
        self.assertIn('f"NOTE {note}"', "\n".join(python_blocks("SKILL.md")), "the example must print the notes")
        self.assertEqual(signals_module._KALSHI_NOTE_STRIKES, 40, "the reference states this number")

    def test_snapshot_is_an_optional_shortcut_not_a_first_step(self) -> None:
        """Design decision: the agent routes by the atlas. Presets must not become the workflow."""
        lines = read("SKILL.md").splitlines()
        mentions = [index for index, line in enumerate(lines) if re.search(r"\bsnapshot\(|snapshot <topic>", line)]
        self.assertEqual(len(mentions), 1, "snapshot(topic) gets one mention, in the shortcut note")
        note = lines[mentions[0]] + " " + lines[mentions[0] + 1]
        self.assertTrue(note.startswith("**Optional shortcut.**"))
        self.assertIn("never a required first step", note)
        for topic in digital_oracle.list_topics():
            self.assertIn(f"`{topic.id}`", note)
        self.assertNotRegex(read("SKILL.md"), r"(?m)^#+ Step \d", "no numbered, mandatory workflow")
        self.assertIn("There is no mandatory first call and no fixed playbook", read("SKILL.md"))

    def test_card_vocabulary_matches_what_the_code_prints(self) -> None:
        skill = read("SKILL.md")
        today = date(2026, 12, 9)
        stale = digital_oracle.make_card("x", "src", "Old", 1.0, "%", "2026-10-01", delta_7d=0.5, today=today)
        self.assertTrue(stale.summary_line.startswith("[STALE]"))
        flat = digital_oracle.make_card("x", "src", "Quiet", 4.997, "%", "2026-12-08", delta_7d=-0.001, today=today)
        self.assertEqual(flat.direction, "flat")
        bare = digital_oracle.make_card("x", "src", "Live quote", 3.25, "USD", "2026-12-09", today=today)
        self.assertIn("trend n/a", bare.summary_line)
        self.assertIn("as of 2026-12-09", bare.summary_line)
        result = snapshots_module.SnapshotResult(topic="t", title="T", question="Q", generated_at="now",
                                                 errors={"kalshi": "HTTP 403"})
        self.assertIn("UNAVAILABLE", result.to_prompt())
        for token in ("`[STALE]`", "`trend n/a`", "`UNAVAILABLE`", "`as of YYYY-MM-DD`",
                      f"`{cards_module.RISING}` / `{cards_module.FALLING}` / `{cards_module.FLAT}`"):
            with self.subTest(token=token):
                self.assertIn(token, skill)

    def test_data_honesty_rules_are_stated(self) -> None:
        skill = read("SKILL.md")
        for rule in (
            "## Data honesty",
            "Never fill the gap with a remembered or estimated number",
            "never present it as the current reading",
            "No trend words and no inferred direction",
            "never as zero",
            "No arithmetic by eye",
            "Use the word as printed",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, skill)

    def test_report_contract_is_complete(self) -> None:
        skill = read("SKILL.md")
        report = skill.split("## The report", 1)[1]
        for part in ("**Bottom line.**", "**Evidence table.**", "**Key divergences.**",
                     "**Falsification triggers.**", "**Gaps and caveats.**"):
            with self.subTest(part=part):
                self.assertIn(part, report)
        self.assertIn("| Signal | Reading | As of | Fresh | Tier | What it prices |", report)
        self.assertIn("| Watch | Now | Trigger | If it hits |", report)
        self.assertIn("implied probability", report)
        self.assertIn("user's language", report)
        self.assertIn("## Cross-market divergence", skill)
        self.assertIn("Don't read news. Read market prices.", skill)

    def test_references_are_linked_not_copied(self) -> None:
        skill = read("SKILL.md")
        self.assertIn("(references/providers.md)", skill)
        self.assertIn("(references/symbols.md)", skill)
        self.assertNotRegex(skill, r"Query\([a-z_]+=.*Query\([a-z_]+=.*Query\(",
                            "query-object walkthroughs belong in references/providers.md")


class PackagingTests(unittest.TestCase):
    def test_readmes_name_the_current_version(self) -> None:
        for name in ("README.md", "README.zh-CN.md"):
            with self.subTest(doc=name):
                self.assertRegex(read(name), rf"(?m)^#{{2,3}} .*v{re.escape(digital_oracle.__version__)}\b")

    def test_pyproject_version_matches_the_package(self) -> None:
        match = re.search(r'(?m)^version\s*=\s*"([^"]+)"\s*$', read("pyproject.toml"))
        self.assertIsNotNone(match, "pyproject.toml has no version")
        assert match is not None
        self.assertEqual(match.group(1), digital_oracle.__version__)

    @unittest.skipIf(tomllib is None, "tomllib needs Python 3.11+")
    def test_pyproject_declares_the_cli_and_the_optional_extra(self) -> None:
        project = tomllib.loads(read("pyproject.toml"))["project"]
        self.assertEqual(project["name"], "digital-oracle")
        self.assertEqual(project["version"], digital_oracle.__version__)
        self.assertEqual(project["scripts"]["digital-oracle"], "digital_oracle.cli:main")
        # The core promise of the docs: nothing third-party unless you ask for it.
        self.assertEqual(project.get("dependencies", []), [])
        extras = project["optional-dependencies"]
        self.assertEqual(set(extras), {"yfinance"})
        self.assertTrue(any(req.startswith("yfinance") for req in extras["yfinance"]))
        self.assertEqual(project["requires-python"], ">=3.10")

    def test_cli_entry_point_exists(self) -> None:
        from digital_oracle import cli

        self.assertTrue(callable(cli.main))
        self.assertTrue((ROOT / "digital_oracle" / "__main__.py").exists(), "python -m digital_oracle")


class CliAndTopicDocTests(unittest.TestCase):
    COMMANDS = (
        "pip install .",
        'pip install ".[yfinance]"',
        "digital-oracle topics",
        "digital-oracle snapshot",
        "digital-oracle smoke",
        "python -m digital_oracle",
    )

    def topic_ids(self) -> list[str]:
        return [topic.id for topic in digital_oracle.list_topics()]

    def test_readmes_document_the_cli(self) -> None:
        for name in ("README.md", "README.zh-CN.md"):
            text = read(name)
            for command in self.COMMANDS:
                with self.subTest(doc=name, command=command):
                    self.assertIn(command, text)

    def test_documented_cli_flags_exist(self) -> None:
        from digital_oracle import cli

        parser = cli.build_parser()
        for argv in (
            ["topics", "--json"],
            ["snapshot", "ai_bubble", "--json"],
            ["snapshot", "ai_bubble", "--prompt"],
            ["smoke", "--only", "fred", "--strict", "--json"],
            ["smoke", "--strict", "--allow-blocked", "--jobs", "4", "--check-timeout", "45", "--summary", "ledger.md"],
            ["smoke", "--list"],
        ):
            with self.subTest(argv=argv):
                parser.parse_args(argv)  # argparse exits on an unknown flag

    def test_every_smoke_command_in_the_readmes_parses(self) -> None:
        from digital_oracle import cli

        parser = cli.build_parser()
        checked = 0
        for name in ("README.md", "README.zh-CN.md"):
            for line in "\n".join(BASH_BLOCK.findall(read(name))).splitlines():
                if not line.startswith("digital-oracle "):
                    continue
                checked += 1
                with self.subTest(doc=name, command=line):
                    parser.parse_args(line.split("#")[0].split()[1:])
        self.assertGreaterEqual(checked, 16)

    def test_readmes_explain_every_smoke_status(self) -> None:
        from digital_oracle import smoke

        self.assertEqual(len(smoke.SEVERITY), 8)
        for name in ("README.md", "README.zh-CN.md"):
            text = read(name)
            for status in smoke.SEVERITY:
                with self.subTest(doc=name, status=status):
                    self.assertRegex(text, rf"(?m)^\| `{status}` \| \S")
            for flag in ("--allow-blocked", "--jobs", "--check-timeout", "--summary"):
                with self.subTest(doc=name, flag=flag):
                    self.assertIn(f"`{flag}", text)

    def test_readme_regression_counts_match_the_runner(self) -> None:
        """"N end-to-end questions, M live calls" is a claim about a script; count the script."""
        scenarios, calls = regression_scenarios()
        self.assertGreaterEqual(scenarios, 15)
        self.assertIn(f"# {scenarios} end-to-end questions, {calls} live calls", read("README.md"))
        self.assertIn(f"# {scenarios} 个端到端问题，{calls} 次在线调用", read("README.zh-CN.md"))
        for name in ("README.md", "README.zh-CN.md"):
            with self.subTest(doc=name):
                self.assertNotRegex(read(name), r"11 end-to-end questions|95 live calls|11 个端到端问题|95 次在线调用")

    def test_regression_runner_exercises_the_v12_sources(self) -> None:
        runner = read("scripts/regression_runner.py")
        used = set(re.findall(r"sig\.(\w+_signal)\(", runner))
        self.assertGreaterEqual(len(used), 18, "the card scenarios should cover nearly every signal factory")
        self.assertLessEqual(used, signal_factories(), "the runner calls a factory that does not exist")

    def test_readmes_describe_the_same_method_as_the_skill(self) -> None:
        """The old six-step playbook must not survive in the READMEs after SKILL.md dropped it."""
        english, chinese = read("README.md"), read("README.zh-CN.md")
        for phrase in ("Falsification triggers", "Key divergences", "| Signal | Reading | As of | Fresh | Tier |",
                       "signal atlas", "never a required first step"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, english)
        for phrase in ("证伪触发条件", "关键分歧", "| 信号 | 读数 | 数据日期 | 新鲜度 | 层级 |", "信号地图", "不是必须的第一步"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, chinese)
        for name, text in (("README.md", english), ("README.zh-CN.md", chinese)):
            with self.subTest(doc=name):
                self.assertNotRegex(text, r"signal menus?|信号菜单|Signals to monitor|需要盯的信号|### Layer 1|### 第一层")

    def test_readme_topic_tables_match_list_topics(self) -> None:
        expected = self.topic_ids()
        self.assertEqual(len(expected), 9)
        for name in ("README.md", "README.zh-CN.md"):
            with self.subTest(doc=name):
                self.assertEqual(TOPIC_ROW.findall(read(name)), expected)

    def test_skill_names_every_topic(self) -> None:
        skill = read("SKILL.md")
        for topic_id in self.topic_ids():
            with self.subTest(topic=topic_id):
                self.assertIn(f"`{topic_id}`", skill)

    def test_documented_card_fields_are_the_real_ones(self) -> None:
        fields = [field.name for field in dataclasses.fields(digital_oracle.SignalCard)]
        for name in ("README.md", "README.zh-CN.md"):
            text = read(name)
            for field in fields:
                if field == "max_age_days":  # an input to the stale check, not a reported value
                    continue
                with self.subTest(doc=name, field=field):
                    self.assertIn(f"`{field}`", text)


class McpDocTests(unittest.TestCase):
    """The three ways in, and the MCP server the first two lead to."""

    READMES = ("README.md", "README.zh-CN.md")
    HOSTED_URL = "https://oracle.komako.me/mcp"
    UVX = "uvx --from git+https://github.com/komako-workshop/digital-oracle digital-oracle mcp"
    SKILL_INSTALL = "npx skills add komako-workshop/digital-oracle"
    JSON_BLOCK = re.compile(r"```json\n(.*?)```", re.DOTALL)

    def install_section(self, name: str) -> str:
        text = read(name)
        heading = "## Install\n" if name == "README.md" else "## 安装\n"
        start = text.index(heading)
        return text[start:text.index("\n## ", start + 1)]

    def parser(self):
        from digital_oracle import cli

        return cli.build_parser()

    def test_install_sections_offer_the_three_ways_in_order(self) -> None:
        for name in self.READMES:
            section = self.install_section(name)
            with self.subTest(doc=name):
                positions = [section.index(needle) for needle in (
                    f"```text\n{self.HOSTED_URL}\n```",
                    f"```bash\n{self.UVX}\n```",
                    f"```bash\n{self.SKILL_INSTALL}\n```",
                )]
                self.assertEqual(positions, sorted(positions), "hosted MCP, then local MCP, then the skill")
                self.assertEqual(len(re.findall(r"(?m)^### [123]\. ", section)), 3)

    def test_hosted_endpoint_is_described_as_a_test_endpoint_opening_with_v2(self) -> None:
        """The URL is not live until the release: the docs must not promise more than that."""
        for name, phrases in (
            ("README.md", ("Opening with v2.0", "free, rate-limited test endpoint")),
            ("README.zh-CN.md", ("随 v2.0 开放", "免费、有限流的测试端点")),
        ):
            section = self.install_section(name)
            for phrase in phrases:
                with self.subTest(doc=name, phrase=phrase):
                    self.assertIn(phrase, section)

    def test_mcp_servers_json_is_valid_and_starts_the_real_command(self) -> None:
        for name in self.READMES:
            with self.subTest(doc=name):
                blocks = [json.loads(block) for block in self.JSON_BLOCK.findall(self.install_section(name))]
                configs = [block["mcpServers"] for block in blocks if "mcpServers" in block]
                self.assertEqual(len(configs), 1, "one standard mcpServers block")
                entry = configs[0]["digital-oracle"]
                self.assertEqual([entry["command"], *entry["args"]], self.UVX.split())
                # What uvx runs is `digital-oracle mcp`: the CLI must accept exactly that.
                argv = entry["args"][entry["args"].index("digital-oracle") + 1:]
                self.assertEqual(self.parser().parse_args(argv).command, "mcp")

    def test_uvx_line_names_this_repository(self) -> None:
        # PackagingTests pins the other half: the `digital-oracle` script and an empty dependency list.
        self.assertIn(f"git+https://github.com/{REPO_SLUG} digital-oracle mcp", self.UVX)

    def test_docs_name_every_tool_and_no_other(self) -> None:
        tools = set(mcp_module.tool_names())
        self.assertEqual(len(tools), 6)
        for name in (*self.READMES, "references/mcp.md"):
            text = read(name)
            with self.subTest(doc=name):
                self.assertEqual(set(re.findall(r"`(oracle_[a-z_]+)`", text)), tools)

    def test_documented_tool_arguments_are_in_the_schemas(self) -> None:
        """The reference's argument tables are read by agents and people alike: check them against tools/list."""
        server = mcp_module.OracleMcpServer(mcp_module.ServerConfig(history_db=__file__))
        schemas = {tool["name"]: tool["inputSchema"] for tool in server.tools.definitions()}
        self.assertEqual(set(schemas), set(mcp_module.tool_names()))
        reference = read("references/mcp.md")
        sections = re.split(r"(?m)^### `(oracle_[a-z_]+)`\n", reference.split("\n## Command line")[0])[1:]
        documented = dict(zip(sections[0::2], sections[1::2]))
        self.assertEqual(set(documented), set(schemas))
        for tool, body in documented.items():
            arguments = set(re.findall(r"(?m)^\| `([a-z_]+)` \| ", body))
            with self.subTest(tool=tool):
                self.assertEqual(arguments, set(schemas[tool].get("properties", {})))
                for required in schemas[tool].get("required", []):
                    self.assertRegex(body, rf"(?m)^\| `{required}` \| [a-z]+, required")

    def test_documented_mcp_flags_exist(self) -> None:
        """Every `--flag` the MCP docs mention is a real flag, and every real flag is in the reference."""
        from digital_oracle import cli

        sub = cli.build_parser()._subparsers._group_actions[0].choices["mcp"]  # type: ignore[union-attr]
        real = {option for action in sub._actions for option in action.option_strings if option.startswith("--")}
        real.discard("--help")
        reference = read("references/mcp.md")
        self.assertEqual(set(re.findall(r"(?m)^\| `(--[a-z-]+)", reference)), real)
        for name in self.READMES:
            text = read(name)
            start = text.index("## MCP Server\n" if name != "README.md" else "## MCP server\n")
            section = text[start:text.index("\n## ", start + 1)]
            with self.subTest(doc=name):
                mentioned = set(re.findall(r"(?<![\w-])(--[a-z][a-z-]+)", section))
                self.assertTrue(mentioned, "the section documents the serving flags")
                self.assertLessEqual(mentioned, real)

    def test_documented_mcp_commands_parse(self) -> None:
        checked = 0
        for name in (*self.READMES, "references/mcp.md"):
            for block in BASH_BLOCK.findall(read(name)) + re.findall(r"```ini\n(.*?)```", read(name), re.DOTALL):
                for line in block.splitlines():
                    if " mcp" not in line or "digital-oracle mcp" not in line or line.startswith(("uvx", "claude")):
                        continue
                    command = line[line.index("digital-oracle mcp"):].split("#")[0].replace("'*'", "*")
                    checked += 1
                    with self.subTest(doc=name, command=command):
                        args = self.parser().parse_args(command.split()[1:])
                        self.assertEqual(args.command, "mcp")
        self.assertGreaterEqual(checked, 8)

    def test_documented_protocol_revisions_and_paths_are_the_served_ones(self) -> None:
        for name in (*self.READMES, "references/mcp.md"):
            text = read(name)
            for version in mcp_module.SUPPORTED_PROTOCOL_VERSIONS:
                with self.subTest(doc=name, version=version):
                    self.assertIn(f"`{version}`", text)
            for needle in (f"POST {mcp_module.MCP_PATH}", f"GET {mcp_module.HEALTH_PATH}"):
                with self.subTest(doc=name, needle=needle):
                    self.assertIn(needle, text)
        self.assertTrue(self.HOSTED_URL.endswith(mcp_module.MCP_PATH))

    def test_documented_usage_log_fields_are_the_written_ones(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "usage.jsonl")
            mcp_module.UsageLog(path).record(
                tool="oracle_signal", arguments={"provider": "fred"}, ok=True, duration_ms=1.0, address="203.0.113.9",
            )
            line = Path(path).read_text(encoding="utf-8")
            written = list(json.loads(line))
        self.assertNotIn("203.0.113.9", line)
        example = json.loads(re.search(r"```json\n(\{\"ts\".*?)\n```", read("references/mcp.md")).group(1))
        self.assertEqual(list(example), written)
        for name in self.READMES:
            with self.subTest(doc=name):
                self.assertIn("、".join(f"`{key}`" for key in written) if name != "README.md"
                              else ", ".join(f"`{key}`" for key in written), read(name))

    def test_skill_points_at_the_mcp_tools_without_becoming_longer_than_its_budget(self) -> None:
        skill = read("SKILL.md")
        self.assertIn("python3 -m digital_oracle mcp", skill)
        for tool in ("oracle_snapshot", "oracle_signal", "oracle_search_predictions"):
            with self.subTest(tool=tool):
                self.assertIn(f"`{tool}`", skill)

    def test_docs_say_price_history_works_without_yfinance(self) -> None:
        """v2.0 made yfinance optional for price history; a doc that still says "needs" is stale."""
        for name in DOCS:
            for line in read(name).splitlines():
                if "YahooPriceProvider" in line:
                    with self.subTest(doc=name, line=line[:80]):
                        self.assertNotRegex(line, r"(?i)YahooPriceProvider[^.|]*\bneeds? `?yfinance|# needs yfinance")
        self.assertIn("falls back", read("README.md"))
        self.assertIn("自动改用", read("README.zh-CN.md"))


class WorkflowTests(unittest.TestCase):
    CI = ".github/workflows/ci.yml"
    SMOKE = ".github/workflows/live-smoke.yml"

    def test_workflow_files_exist(self) -> None:
        for name in (self.CI, self.SMOKE):
            with self.subTest(workflow=name):
                self.assertTrue((ROOT / name).is_file(), f"{name} is missing")

    def test_ci_runs_the_offline_suite_on_every_supported_python(self) -> None:
        text = read(self.CI)
        self.assertIn("python -m unittest discover -s tests", text)
        self.assertIn("pull_request", text)
        for version in ("3.10", "3.11", "3.12", "3.13"):
            with self.subTest(python=version):
                self.assertIn(f'"{version}"', text)
        self.assertNotRegex(text, r"\$\{\{\s*secrets\.", "the offline suite needs no secrets")

    def test_ci_starts_the_installed_mcp_server(self) -> None:
        """A packaging slip that breaks `digital-oracle mcp` must fail CI, not a user's client."""
        text = read(self.CI)
        self.assertIn("| digital-oracle mcp |", text)
        self.assertIn('"method":"initialize"', text)
        self.assertIn('"method":"tools/list"', text)

    def test_live_smoke_is_scheduled_and_keeps_its_report(self) -> None:
        text = read(self.SMOKE)
        for needle in ("schedule:", "cron:", "workflow_dispatch", "digital-oracle smoke", "--strict", "actions/upload-artifact"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        self.assertEqual(text.count("digital-oracle smoke --"), 1, "run the live smoke once and reuse its exit code")

    def smoke_command(self) -> list[str]:
        """The one ``digital-oracle smoke`` invocation in the workflow, as argv."""
        text = read(self.SMOKE)
        start = text.index("digital-oracle smoke --")
        command = text[start:text.index("\n", start)].rstrip("\\ ")
        return command.split()[1:]

    def test_live_smoke_command_is_valid_and_tolerates_the_runner_network(self) -> None:
        from digital_oracle import cli

        argv = self.smoke_command()
        args = cli.build_parser().parse_args(argv)  # argparse exits on an unknown flag
        self.assertTrue(args.strict, "a broken, stale or drifting source must turn the job red")
        self.assertTrue(args.allow_blocked, "a datacenter block must not")
        self.assertTrue(args.json)
        self.assertGreaterEqual(args.jobs, 2)
        self.assertIsNotNone(args.check_timeout)
        self.assertLessEqual(args.check_timeout, 60, "one hung endpoint must not eat the job's time budget")
        self.assertEqual(args.summary, "smoke-summary.md")

    def test_live_smoke_publishes_the_ledger_and_fails_last(self) -> None:
        text = read(self.SMOKE)
        self.assertIn('cat smoke-summary.md >> "$GITHUB_STEP_SUMMARY"', text)
        self.assertIn("${PIPESTATUS[0]}", text, "the exit code must be the smoke's, not tee's")
        self.assertIn("tee smoke-table.txt", text, "progress has to reach the log while the run is going")
        for artifact in ("smoke-report.json", "smoke-table.txt", "smoke-summary.md"):
            with self.subTest(artifact=artifact):
                self.assertIn(f"            {artifact}\n", text)
        upload = text.index("actions/upload-artifact")
        self.assertLess(text.index("id: smoke"), upload)
        self.assertLess(upload, text.index("exit 1"), "upload the report before failing the job")
        self.assertIn("if: always()", text)
        self.assertIn("steps.smoke.outputs.exit_code != '0'", text)
        timeout = re.search(r"timeout-minutes: (\d+)", text)
        assert timeout is not None
        self.assertLessEqual(int(timeout.group(1)), 30)

    def test_readme_badges_point_at_the_real_workflows(self) -> None:
        names = {}
        for path in (self.CI, self.SMOKE):
            match = re.search(r"(?m)^name: (.+)$", read(path))
            assert match is not None
            names[Path(path).name] = match.group(1).strip()
        self.assertEqual(names, {"ci.yml": "Tests (CI)", "live-smoke.yml": "Nightly Live Sources"})
        base = f"https://github.com/{REPO_SLUG}/actions/workflows"
        for doc in ("README.md", "README.zh-CN.md"):
            # Language switch, logo block, title, tagline, badges.
            head = "\n".join(read(doc).splitlines()[:22])
            for filename, label in names.items():
                badge = f"[![{label}]({base}/{filename}/badge.svg?branch=main)]({base}/{filename})"
                with self.subTest(doc=doc, workflow=filename):
                    self.assertIn(badge, head, "the badge belongs in the header, labelled like its workflow")
                    self.assertTrue((ROOT / ".github" / "workflows" / filename).is_file())
            self.assertLess(head.index("ci.yml/badge.svg"), head.index("live-smoke.yml/badge.svg"))
            self.assertLess(head.index("live-smoke.yml/badge.svg"), head.index("img.shields.io"),
                            "live status first, static badges after")


class LogoTests(unittest.TestCase):
    """The brand mark: an eye whose pupil is a green candlestick."""

    #: file → the colour of the eye outline in that variant.
    VARIANTS = {"assets/logo.svg": "#111827", "assets/logo-dark.svg": "#F0FDF4", "assets/logo-badge.svg": "#F0FDF4"}
    EYE = "M4 32C12 23.5 20.5 14 32 14C43.5 14 52 23.5 60 32C52 40.5 43.5 50 32 50C20.5 50 12 40.5 4 32Z"

    def test_every_variant_is_the_same_mark(self) -> None:
        from xml.etree import ElementTree

        for path, outline in self.VARIANTS.items():
            with self.subTest(path=path):
                text = read(path)
                root = ElementTree.fromstring(text)
                self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
                self.assertEqual(root.get("viewBox"), "0 0 64 64")
                self.assertIn(self.EYE, text)
                self.assertIn('d="M32 20V44" stroke="#22C55E"', text, "the wick is green")
                self.assertIn('fill="#22C55E" stroke="none"', text, "the candle body is green")
                self.assertIn(f'stroke="{outline}"', text)
                self.assertNotIn("currentColor", text, "an <img> has no text colour to inherit: it renders black")
                self.assertNotIn("<script", text.lower())

    def test_badge_variant_carries_its_own_background(self) -> None:
        self.assertIn('<rect width="64" height="64" rx="14" fill="#07120D"/>', read("assets/logo-badge.svg"))
        for path in ("assets/logo.svg", "assets/logo-dark.svg"):
            self.assertNotIn("#07120D", read(path), "the bare mark is transparent")

    def test_banner_svg_is_valid_and_readmes_show_it(self) -> None:
        import xml.etree.ElementTree as ET

        banner = ET.fromstring(read("assets/banner.svg"))
        self.assertEqual(banner.attrib.get("viewBox"), "0 0 1200 320")
        for doc in ("README.md", "README.zh-CN.md"):
            head = "\n".join(read(doc).splitlines()[:12])
            with self.subTest(doc=doc):
                self.assertRegex(head, r'<img src="assets/banner\.svg"[^>]* alt="[^"]+">')
                self.assertLess(head.index("assets/banner.svg"), head.index("Tests (CI)"), "banner above badges")


class LinkTests(unittest.TestCase):
    def test_relative_links_point_at_real_files(self) -> None:
        for name in DOCS:
            base = (ROOT / name).parent
            for target in RELATIVE_LINK.findall(read(name)):
                with self.subTest(doc=name, link=target):
                    self.assertTrue((base / target).exists(), f"{name} links to missing {target}")

    def test_readmes_cross_link_each_other(self) -> None:
        self.assertIn("[中文](README.zh-CN.md)", read("README.md"))
        self.assertIn("[English](README.md)", read("README.zh-CN.md"))
        self.assertFalse((ROOT / "README.en.md").exists(), "README.md is the English README now")

    def test_install_command_is_documented(self) -> None:
        for name in ("README.md", "README.zh-CN.md"):
            with self.subTest(doc=name):
                self.assertIn("npx skills add komako-workshop/digital-oracle", read(name))


if __name__ == "__main__":
    unittest.main()

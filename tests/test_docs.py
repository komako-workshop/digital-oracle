"""Keep the docs honest: an agent follows them literally, so drift is a bug.

Everything here is offline. The examples in SKILL.md, the READMEs and the
reference are parsed, and every name, keyword argument and link they use is
checked against the code that actually ships.
"""

from __future__ import annotations

import ast
import dataclasses
import re
import sys
import unittest
from pathlib import Path

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    tomllib = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import digital_oracle
from digital_oracle.providers.base import SignalProvider

DOCS = ("SKILL.md", "README.md", "README.zh-CN.md", "references/providers.md", "references/symbols.md")
PYTHON_BLOCK = re.compile(r"```python\n(.*?)```", re.DOTALL)
RELATIVE_LINK = re.compile(r"\]\((?!https?://|#|mailto:)([^)#]+)(?:#[^)]*)?\)")

#: The twenty-four providers the docs count. CMEFedWatchProvider (blocked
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

#: Counts that were true in an earlier release. Each pattern is narrow on
#: purpose: "10 new providers" or "14 → 24" must not trip it.
STALE_COUNT_PATTERNS = (
    r"(?<!\d)1[2-5] (?:data |working )?(?:providers|sources)\b",   # "14 providers", "14 data sources"
    r"(?<!\d)1[2-5] ?个(?:数据源|来源| ?[Pp]rovider)",                # "14 个数据源"
    r"(?i)\b(?:twelve|thirteen|fourteen|fifteen) (?:data |working )?(?:providers|sources)\b",
    r"(?i)\bof the (?:twelve|thirteen|fourteen|fifteen)\b",         # "Twelve of the fourteen providers"
    r"(?i)\bother (?:eleven|twelve|thirteen)\b",                    # "the other twelve use only stdlib"
    r"(?<!\d)1[0-3] of (?:the )?1[2-5]\b",                          # "12 of 14", "12 of the 14"
    r"(?i)\ball 1[2-5]\b",                                          # "All 14 providers"
    r"1[2-5] 个数据源里",                                             # "14 个数据源里有 12 个"
    r"(?:data%20providers|数据源)-1[2-5]\b",                         # shields.io badges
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
        self.assertEqual(PROVIDER_COUNT, 24)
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
        )
        fresh = (
            "Twenty-four providers, all free",
            "Twenty-two of the twenty-four providers run on the standard library alone",
            "22 of 24 providers are pure stdlib",
            "**All 24 providers:**",
            "24 个数据源里有 22 个只用标准库",
            "Ten new providers (14 → 24)",
            "10 new providers",
            "badge/data%20providers-24-orange.svg",
            "12 signal groups, 5 derived cards",
            "n=14 offers",
            "114 sources",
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
        self.assertRegex(read("references/providers.md"), rf"(?i)\b{STDLIB_COUNT}\b|twenty-two")

    def test_no_track_record_feature_is_promised(self) -> None:
        """There is no Brier-score / track-record scoreboard; the docs must not imply one."""
        for name in DOCS:
            with self.subTest(doc=name):
                self.assertNotRegex(read(name), r"(?i)brier")


class PackagingTests(unittest.TestCase):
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
            ["smoke", "--list"],
        ):
            with self.subTest(argv=argv):
                parser.parse_args(argv)  # argparse exits on an unknown flag

    def test_readme_topic_tables_match_list_topics(self) -> None:
        expected = self.topic_ids()
        self.assertEqual(len(expected), 8)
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

    def test_live_smoke_is_scheduled_and_keeps_its_report(self) -> None:
        text = read(self.SMOKE)
        for needle in ("schedule:", "cron:", "workflow_dispatch", "digital-oracle smoke", "--strict", "actions/upload-artifact"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        self.assertEqual(text.count("digital-oracle smoke --"), 1, "run the live smoke once and reuse its exit code")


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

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

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import digital_oracle
from digital_oracle.providers.base import SignalProvider

DOCS = ("SKILL.md", "README.md", "README.zh-CN.md", "references/providers.md", "references/symbols.md")
PYTHON_BLOCK = re.compile(r"```python\n(.*?)```", re.DOTALL)
RELATIVE_LINK = re.compile(r"\]\((?!https?://|#|mailto:)([^)#]+)(?:#[^)]*)?\)")

#: The fourteen providers the docs count. CMEFedWatchProvider (blocked upstream)
#: and StooqProvider (legacy alias) exist but are deliberately not counted.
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
}
UNCOUNTED_PROVIDERS = {"CMEFedWatchProvider", "StooqProvider"}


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

    def test_provider_tables_have_fourteen_rows(self) -> None:
        for name in ("README.md", "README.zh-CN.md"):
            rows = re.findall(r"^\| `(\w+Provider)` \|", read(name), re.MULTILINE)
            with self.subTest(doc=name):
                self.assertEqual(set(rows), WORKING_PROVIDERS)
                self.assertEqual(len(rows), 14)

    def test_reference_has_a_section_per_working_provider(self) -> None:
        sections = set(re.findall(r"^## (\w+Provider)\s*$", read("references/providers.md"), re.MULTILINE))
        self.assertEqual(sections, WORKING_PROVIDERS)

    def test_no_stale_provider_counts(self) -> None:
        for name in DOCS:
            with self.subTest(doc=name):
                self.assertNotRegex(read(name), r"\b1[235] (?:data )?(?:providers|sources|个数据源)")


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

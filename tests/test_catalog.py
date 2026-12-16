"""Offline tests for the provider catalogue (digital_oracle/catalog.py)."""

from __future__ import annotations

import json
import sys
import unittest
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import _v2_stubs as stubs
import digital_oracle
from digital_oracle import catalog
from digital_oracle.catalog import CatalogError, bind_arguments, compact, invoke, resolve_provider
from digital_oracle.providers._series import Observation
from digital_oracle.providers.base import SignalProvider
from digital_oracle.signals import SignalOutput, SignalSources

UNCOUNTED = {"CMEFedWatchProvider", "StooqProvider"}


def sources() -> SignalSources:
    return SignalSources(today=stubs.TODAY, **stubs.v2_providers())


class CatalogueCoverageTests(unittest.TestCase):
    def test_lists_exactly_the_thirty_four_counted_providers(self) -> None:
        exported = {
            name for name in digital_oracle.__all__
            if isinstance(getattr(digital_oracle, name), type)
            and issubclass(getattr(digital_oracle, name), SignalProvider)
            and getattr(digital_oracle, name) is not SignalProvider
        }
        listed = [entry.class_name for entry in catalog.PROVIDERS]
        self.assertEqual(len(listed), 34)
        self.assertEqual(set(listed), exported - UNCOUNTED)
        self.assertEqual(len({entry.id for entry in catalog.PROVIDERS}), 34)

    def test_every_signal_factory_belongs_to_exactly_one_provider(self) -> None:
        owned = [factory for entry in catalog.PROVIDERS for factory in entry.factories]
        self.assertEqual(sorted(owned), list(catalog.signal_factory_names()))
        self.assertEqual(len(owned), 32)

    def test_every_provider_has_actions_and_describes_them(self) -> None:
        for entry in catalog.PROVIDERS:
            with self.subTest(provider=entry.id):
                actions = catalog.list_actions(entry)
                self.assertTrue(actions)
                detail = catalog.describe_provider(entry, detail=True)
                self.assertEqual([action["action"] for action in detail["actions"]], actions)
                json.dumps(detail)  # the description must be plain JSON
                self.assertLessEqual(len(entry.what), 130, "one line, not a paragraph")
                for action in detail["actions"]:
                    for param in action["params"]:
                        self.assertTrue("required" in param or "default" in param, f"{action['action']}.{param['name']}")

    def test_every_provider_class_builds_without_arguments(self) -> None:
        """``oracle_signal`` constructs the provider itself: no constructor may need a key."""
        for entry in catalog.PROVIDERS:
            if entry.id == "yfinance":
                continue  # needs the optional package to build; covered in test_optional_dependency.py
            with self.subTest(provider=entry.id):
                self.assertIsInstance(entry.cls(), SignalProvider)

    def test_names_resolve_in_every_spelling(self) -> None:
        cases = {
            "fred": "fred", "FRED": "fred", "FredProvider": "fred", "fred_provider": "fred",
            "sec_edgar": "edgar", "sec-edgar": "edgar", "EdgarProvider": "edgar",
            "us_treasury": "treasury", "USTreasuryProvider": "treasury",
            "cftc_cot": "cftc", "fed_funds_futures": "fed_funds", "GpuCloudProvider": "gpu_cloud",
            "gpu": "gpu_spot", "china": "china_macro", "manifold": "forecast_crowd", "options": "yfinance",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(resolve_provider(name).id, expected)
        with self.assertRaises(CatalogError) as raised:
            resolve_provider("bloomberg")
        self.assertIn("polymarket", raised.exception.hint)

    def test_uncounted_providers_are_not_reachable(self) -> None:
        for name in ("stooq", "StooqProvider", "cme_fedwatch", "CMEFedWatchProvider"):
            with self.subTest(name=name), self.assertRaises(CatalogError):
                resolve_provider(name)

    def test_status_says_what_is_callable(self) -> None:
        from unittest import mock

        fred, yahoo, options = (resolve_provider(name) for name in ("fred", "yahoo", "yfinance"))
        self.assertEqual(catalog.provider_status(fred), "ready (standard library, no key)")
        with mock.patch.object(catalog, "yfinance_available", return_value=False):
            self.assertIn("ready (keyless chart endpoint", catalog.provider_status(yahoo))
            self.assertEqual(catalog.provider_status(options), "needs the optional package: pip install yfinance")
        with mock.patch.object(catalog, "yfinance_available", return_value=True):
            self.assertEqual(catalog.provider_status(yahoo), "ready (yfinance installed, no key)")
            self.assertEqual(catalog.provider_status(options), "ready (yfinance installed, no key)")


class BindingTests(unittest.TestCase):
    def test_flat_arguments_build_the_query_object(self) -> None:
        bound = bind_arguments(digital_oracle.KalshiProvider.list_markets, {"series_ticker": "KXFED", "limit": 5})
        self.assertEqual(bound, {"query": digital_oracle.KalshiMarketQuery(series_ticker="KXFED", limit=5)})

    def test_query_fields_and_plain_parameters_mix(self) -> None:
        bound = bind_arguments(digital_oracle.KalshiProvider.list_all_markets,
                               {"series_ticker": "KXFED", "max_pages": 2})
        self.assertEqual(bound["max_pages"], 2)
        self.assertEqual(bound["query"].series_ticker, "KXFED")

    def test_a_nested_query_object_is_accepted_too(self) -> None:
        bound = bind_arguments(digital_oracle.EastmoneyProvider.get_quote, {"query": {"symbol": "600519"}})
        self.assertEqual(bound["query"], digital_oracle.EastmoneyQuoteQuery(symbol="600519"))

    def test_an_optional_query_may_be_left_out(self) -> None:
        self.assertEqual(bind_arguments(digital_oracle.KalshiProvider.list_markets, {}), {})

    def test_lists_become_tuples_and_iso_strings_become_dates(self) -> None:
        bound = bind_arguments(digital_oracle.KalshiProvider.list_markets, {"tickers": ["A", "B"]})
        self.assertEqual(bound["query"].tickers, ("A", "B"))
        bound = bind_arguments(digital_oracle.FedFundsFuturesProvider.get_fed_rate_path, {"today": "2026-12-16"})
        self.assertEqual(bound["today"], date(2026, 12, 16))
        with self.assertRaises(CatalogError):
            bind_arguments(digital_oracle.FedFundsFuturesProvider.get_fed_rate_path, {"today": "tomorrow"})

    def test_a_string_date_parameter_stays_a_string(self) -> None:
        bound = bind_arguments(digital_oracle.CboeProvider.get_put_call_ratios, {"day": "2026-12-08"})
        self.assertEqual(bound["day"], "2026-12-08")

    def test_mistakes_come_back_with_what_is_accepted(self) -> None:
        with self.assertRaises(CatalogError) as unknown:
            bind_arguments(digital_oracle.KalshiProvider.get_market, {"nope": 1})
        self.assertIn("ticker", unknown.exception.hint)
        with self.assertRaises(CatalogError) as missing:
            bind_arguments(digital_oracle.KalshiProvider.get_market, {})
        self.assertIn("missing required parameter ticker", str(missing.exception))
        with self.assertRaises(CatalogError) as field_error:
            bind_arguments(digital_oracle.KalshiProvider.list_markets, {"series": "KXFED"})
        self.assertIn("series_ticker", field_error.exception.hint)
        with self.assertRaises(CatalogError) as required_field:
            bind_arguments(digital_oracle.EastmoneyProvider.get_quote, {})
        self.assertIn("query", str(required_field.exception))


class ArgumentCeilingTests(unittest.TestCase):
    """The callers are remote: one cheap call must not buy thousands of upstream requests."""

    def test_arguments_that_size_a_loop_have_a_ceiling(self) -> None:
        for name, ceiling in (("max_pages", 20), ("lookback_days", 45), ("max_workers", 8), ("limit", 500),
                              ("days", 800), ("history_days", 3700), ("filings", 40), ("anything_else", 10_000)):
            with self.subTest(argument=name):
                self.assertEqual(catalog.argument_ceiling(name), ceiling)

    def test_values_are_not_sizes(self) -> None:
        for name in ("end_ts", "start_ts", "strike", "min_volume", "period_interval", "fidelity", "current_effr"):
            with self.subTest(argument=name):
                self.assertIsNone(catalog.argument_ceiling(name))

    def test_every_integer_default_in_the_catalogue_is_under_its_ceiling(self) -> None:
        """A ceiling below a provider's own default would break the plain call."""
        checked = 0
        for entry in catalog.PROVIDERS:
            for action in catalog.describe_provider(entry, detail=True)["actions"]:
                for param in action.get("params", []):
                    rows = [param, *param.get("fields", [])]
                    for row in rows:
                        default = row.get("default")
                        if isinstance(default, bool) or not isinstance(default, int):
                            continue
                        ceiling = catalog.argument_ceiling(row["name"], entry.id)
                        checked += 1
                        with self.subTest(provider=entry.id, action=action["action"], argument=row["name"]):
                            self.assertTrue(ceiling is None or default <= ceiling, (default, ceiling))
        self.assertGreater(checked, 25)

    def test_an_oversized_loop_argument_is_refused_before_any_request(self) -> None:
        class Kalshi:
            calls = 0

            def list_all_markets(self, query: Any = None, *, max_pages: int = 10) -> list[Any]:
                Kalshi.calls += 1
                return []

        entry = resolve_provider("kalshi")
        with self.assertRaises(CatalogError) as raised:
            invoke(entry, "list_all_markets", {"max_pages": 1_000_000_000}, provider_factory=lambda e: Kalshi())
        self.assertIn("ceiling of 20", str(raised.exception))
        self.assertIn("max_pages <= 20", raised.exception.hint)
        self.assertEqual(Kalshi.calls, 0)
        invoke(entry, "list_all_markets", {"max_pages": 20}, provider_factory=lambda e: Kalshi())
        self.assertEqual(Kalshi.calls, 1)

    def test_ceilings_reach_inside_query_objects_and_are_provider_specific(self) -> None:
        def get_form4_trades(ticker: str, *, limit: int = 10) -> None: ...
        self.assertEqual(bind_arguments(get_form4_trades, {"ticker": "NVDA", "limit": 40}, scope="edgar")["limit"], 40)
        with self.assertRaises(CatalogError):
            bind_arguments(get_form4_trades, {"ticker": "NVDA", "limit": 41}, scope="edgar")
        self.assertEqual(bind_arguments(get_form4_trades, {"ticker": "NVDA", "limit": 41})["limit"], 41)
        from digital_oracle.providers.kalshi import KalshiProvider

        with self.assertRaises(CatalogError) as raised:
            bind_arguments(KalshiProvider.list_markets, {"series_ticker": "KXFED", "limit": 100_000})
        self.assertIn("limit", str(raised.exception))

    def test_lists_strings_and_numbers_are_bounded(self) -> None:
        def get_many(tickers: tuple[str, ...], day: str | None = None, weight: float = 1.0) -> None: ...
        self.assertEqual(len(bind_arguments(get_many, {"tickers": ["SPY"] * 50})["tickers"]), 50)
        for params, needle in (
            ({"tickers": ["SPY"] * 51}, "at most 50"),
            ({"tickers": [["SPY"]]}, "flat list"),
            ({"tickers": ["x" * 2001]}, "too long"),
            ({"tickers": ["SPY"], "day": "x" * 2001}, "too long"),
            ({"tickers": ["SPY"], "weight": float("inf")}, "finite"),
            ({"tickers": ["SPY"], "weight": float("nan")}, "finite"),
        ):
            with self.subTest(needle=needle):
                with self.assertRaises(CatalogError) as raised:
                    bind_arguments(get_many, params)
                self.assertIn(needle, str(raised.exception))

    def test_a_timestamp_is_passed_through_untouched(self) -> None:
        def get_candlesticks(ticker: str, *, end_ts: int | None = None, days: int = 35) -> None: ...
        bound = bind_arguments(get_candlesticks, {"ticker": "KXFED", "end_ts": 1_797_000_000, "days": 90})
        self.assertEqual(bound["end_ts"], 1_797_000_000)


class InvokeTests(unittest.TestCase):
    def test_a_signal_factory_runs_against_the_given_sources(self) -> None:
        output = invoke(resolve_provider("btc_mining"), "btc_mining_signal", sources_factory=sources)
        self.assertIsInstance(output, SignalOutput)
        self.assertTrue(output.cards)

    def test_factory_arguments_are_bound_like_method_arguments(self) -> None:
        output = invoke(resolve_provider("china_futures"), "china_futures_signal", {"codes": ["EC"]},
                        sources_factory=sources)
        self.assertEqual(len(output.cards), 1)
        with self.assertRaises(CatalogError) as raised:
            invoke(resolve_provider("china_futures"), "china_futures_signal", {"code": "EC"}, sources_factory=sources)
        self.assertIn("codes", raised.exception.hint)

    def test_a_factory_called_on_the_wrong_provider_says_where_it_lives(self) -> None:
        with self.assertRaises(CatalogError) as raised:
            invoke(resolve_provider("kalshi"), "fred_signal", {"series_id": "T10Y2Y"})
        self.assertIn('provider="fred"', raised.exception.hint)

    def test_default_actions(self) -> None:
        self.assertEqual(catalog.default_action(resolve_provider("zillow")), "zillow_signal")
        self.assertEqual(catalog.default_action(resolve_provider("fear_greed")), "fear_greed_signal")
        self.assertIsNone(catalog.default_action(resolve_provider("fred")), "fred_signal needs a series id")
        self.assertIsNone(catalog.default_action(resolve_provider("kalshi")))
        with self.assertRaises(CatalogError) as raised:
            invoke(resolve_provider("kalshi"), None)
        self.assertIn("list_markets", raised.exception.hint)

    def test_a_method_is_called_on_the_factory_built_instance(self) -> None:
        class Fake:
            def get_market(self, ticker: str) -> dict[str, str]:
                return {"ticker": ticker}

        result = invoke(resolve_provider("kalshi"), "get_market()", {"ticker": "KXFED-27MAR"},
                        provider_factory=lambda entry: Fake())
        self.assertEqual(result, {"ticker": "KXFED-27MAR"})

    def test_private_and_unknown_actions_are_refused(self) -> None:
        for action in ("_parse_market", "__init__", "describe", "http_client", "nope"):
            with self.subTest(action=action), self.assertRaises(CatalogError):
                invoke(resolve_provider("kalshi"), action, provider_factory=lambda entry: object())

    def test_arguments_are_checked_before_the_provider_is_built(self) -> None:
        built: list[str] = []

        def factory(entry: catalog.ProviderEntry) -> Any:
            built.append(entry.id)
            return object()

        with self.assertRaises(CatalogError):
            invoke(resolve_provider("kalshi"), "get_market", {}, provider_factory=factory)
        self.assertEqual(built, [])

    def test_web_fetch_guard(self) -> None:
        web = resolve_provider("web")
        with self.assertRaises(CatalogError) as closed:
            invoke(web, "fetch_page", {"query": "https://example.com"}, allow_web_fetch=False,
                   provider_factory=lambda entry: object())
        self.assertIn("web.search", closed.exception.hint)
        for url in ("http://127.0.0.1/", "http://10.0.0.5/", "http://192.168.1.1/", "gopher://example.com/",
                    "not a url", "", {"url": "http://localhost:8001/"}):
            with self.subTest(url=url), self.assertRaises(CatalogError):
                invoke(web, "fetch_page", {"query": url}, provider_factory=lambda entry: object())


@dataclass(frozen=True)
class _Quote:
    symbol: str
    bid: float | None
    ask: float | None
    raw: Mapping[str, Any] = field(default_factory=dict)
    _secret: str = "hidden"

    @property
    def mid(self) -> float | None:
        return None if self.bid is None or self.ask is None else (self.bid + self.ask) / 2.0

    @property
    def is_wide(self) -> bool:
        return (self.ask or 0.0) - (self.bid or 0.0) > 1.0

    @property
    def broken(self) -> float:
        raise RuntimeError("cannot compute")

    @property
    def history(self) -> tuple[int, ...]:
        return (1, 2, 3)


@dataclass(frozen=True)
class _Bar:
    date: str
    close: float


class CompactTests(unittest.TestCase):
    def test_dataclass_keeps_fields_and_scalar_properties_and_drops_the_raw_payload(self) -> None:
        result = compact(_Quote("GC=F", 3700.0, 3701.0, raw={"huge": "payload"}))
        self.assertEqual(result, {"symbol": "GC=F", "bid": 3700.0, "ask": 3701.0, "mid": 3700.5, "is_wide": False})

    def test_none_stays_none_it_is_never_zero(self) -> None:
        result = compact(_Quote("X", None, None))
        self.assertIsNone(result["bid"])
        self.assertIsNone(result["mid"])

    def test_observations_become_pairs(self) -> None:
        self.assertEqual(compact([Observation("2026-12-08", 4.123456789)]), [["2026-12-08", 4.123457]])

    def test_dated_lists_keep_the_newest_rows_rankings_keep_the_first(self) -> None:
        notes: list[str] = []
        series = [Observation(f"2026-11-{day:02d}", float(day)) for day in range(1, 31)]
        kept = compact({"observations": series}, max_items=5, truncated=notes)
        self.assertEqual([row[0] for row in kept["observations"]], [f"2026-11-{day:02d}" for day in range(26, 31)])
        bars = compact([_Bar(f"2026-11-{day:02d}", 1.0) for day in range(1, 31)], max_items=3, truncated=notes)
        self.assertEqual(bars[-1]["date"], "2026-11-30")
        ranking = compact(list(range(100)), max_items=4, truncated=notes)
        self.assertEqual(ranking, [0, 1, 2, 3])
        self.assertEqual(notes, [
            "result.observations: newest 5 of 30 rows", "result: newest 3 of 30 rows", "result: first 4 of 100 rows"])

    def test_a_newest_first_list_keeps_its_head_because_that_is_where_the_newest_rows_are(self) -> None:
        """Treasury curves and FINRA days arrive newest first: keeping the tail would return the oldest rows."""
        notes: list[str] = []
        newest_first = [_Bar(f"2026-11-{day:02d}", float(day)) for day in range(30, 0, -1)]
        kept = compact(newest_first, max_items=3, truncated=notes)
        self.assertEqual([row["date"] for row in kept], ["2026-11-30", "2026-11-29", "2026-11-28"])
        self.assertEqual(notes, ["result: newest 3 of 30 rows"])
        observations = [Observation(f"2026-11-{day:02d}", float(day)) for day in range(30, 0, -1)]
        self.assertEqual(compact(observations, max_items=2)[0][0], "2026-11-30")

    def test_floats_are_rounded_and_non_finite_values_are_not_numbers(self) -> None:
        self.assertEqual(compact(0.123456789123), 0.1234568)
        self.assertEqual(compact(1234567.891), 1234568.0)
        self.assertIsNone(compact(float("nan")))
        self.assertIsNone(compact(float("inf")))
        self.assertEqual(compact(0.0), 0.0)

    def test_everything_else_becomes_plain_json(self) -> None:
        result = compact({1: date(2026, 12, 9), "set": {3}, "tuple": (1, "a"), "object": object(), "raw": {"x": 1}})
        self.assertEqual(result["1"], "2026-12-09")
        self.assertEqual(result["set"], [3])
        self.assertEqual(result["tuple"], [1, "a"])
        self.assertIsInstance(result["object"], str)
        self.assertNotIn("raw", result)
        json.dumps(result)

    def test_signal_output_becomes_card_lines(self) -> None:
        output = invoke(resolve_provider("btc_mining"), "btc_mining_signal", sources_factory=sources)
        result = compact(output)
        self.assertEqual(set(result), {"cards", "notes"})
        self.assertTrue(all(isinstance(line, str) for line in result["cards"]))

    def test_real_provider_results_compact_to_json(self) -> None:
        for name, method in (("gpu_cloud", "get_quotes"), ("crypto_oi", "get_many"), ("zillow", "get_rent_index"),
                             ("sge_gold", "get_premium"), ("openrouter", "get_token_prices")):
            with self.subTest(provider=name):
                fake = stubs.v2_providers()[name]
                result = compact(getattr(fake, method)(), max_items=5)
                self.assertLess(len(json.dumps(result)), 6000)


if __name__ == "__main__":
    unittest.main()

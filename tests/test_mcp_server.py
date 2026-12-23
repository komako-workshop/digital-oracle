"""Offline tests for the MCP server (digital_oracle/mcp_server.py).

Nothing here touches the network: the snapshot runner, the signal sources, the
providers and the prediction search are all replaced through the seams
``OracleTools`` exposes. The HTTP tests bind a real socket on loopback (port 0)
and speak to it with ``http.client``; the stdio tests drive both the in-process
loop and a real ``python -m digital_oracle mcp`` subprocess.
"""

from __future__ import annotations

import http.client
import io
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import _v2_stubs as stubs
from digital_oracle import catalog, cli, mcp_server
from digital_oracle._version import __version__
from digital_oracle.cards import make_card
from digital_oracle.mcp_server import (
    LATEST_PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    OracleMcpServer,
    RateLimiter,
    ServerConfig,
    UsageLog,
    divergence_hints,
    make_http_server,
    origin_allowed,
    redact,
    serve_stdio,
    summarize_arguments,
    tool_names,
)
from digital_oracle.predictions import PredictionMarket, PredictionSearch
from digital_oracle.providers.base import MissingDependencyError
from digital_oracle.signals import SignalSources
from digital_oracle.snapshots import SnapshotResult, list_topics

TODAY = date(2026, 12, 9)
LIVE_TOOLS = ["oracle_list_topics", "oracle_snapshot", "oracle_list_providers", "oracle_signal",
              "oracle_search_predictions"]


# ── fakes ────────────────────────────────────────────────────────


def gold_snapshot(topic: str = "gold", **_: Any) -> SnapshotResult:
    result = SnapshotResult(
        topic="gold", title="Gold", question="What is driving gold, and is the move crowded?",
        generated_at="2026-12-09T08:00:00Z",
    )
    result.cards = [
        make_card("yahoo_gcf", "Yahoo GC=F", "Gold futures (front month)", 3716.4, "USD", "2026-12-08",
                  delta_7d=80.7, delta_30d=169.9, today=TODAY),
        make_card("hl_perp_gold", "Hyperliquid", "Gold perpetual (24x7) mark price", 3691.1, "USD",
                  "2026-12-09", max_age_days=1, today=TODAY),
        make_card("cftc_cot_gold", "CFTC COT", "Gold managed money net", 98851.0, "contracts", "2026-10-01",
                  delta_7d=6557.0, max_age_days=13, today=TODAY),
    ]
    result.derived_cards = [
        make_card("real_yield_10y", "FRED DFII10", "10Y TIPS real yield", 2.78, "%", "2026-12-08",
                  delta_7d=0.11, today=TODAY),
    ]
    result.errors = {"shanghai_gold": "HttpClientError: request failed (HTTP 503)"}
    result.notes = ["GPU spot caveat: thin market."]
    result.elapsed_seconds = 4.2
    return result


def empty_snapshot(topic: str = "gold", **_: Any) -> SnapshotResult:
    result = SnapshotResult(topic="gold", title="Gold", question="?", generated_at="2026-12-09T08:00:00Z")
    result.errors = {"gold": "TimeoutError: task 'gold' did not complete within 5s"}
    return result


def market(venue: str, title: str, probability: float | None, volume: float, *, thin: bool = False) -> PredictionMarket:
    unit = {"polymarket": "USD", "kalshi": "contracts", "manifold": "mana"}[venue]
    return PredictionMarket(
        venue=venue, stake="play-money" if venue == "manifold" else "real-money", id=f"{venue}-1", title=title,
        probability=probability, volume=volume, volume_unit=unit, closes="2027-12-31",
        url=f"https://example.invalid/{venue}", thin=thin,
    )


def fake_search(query: str, *, limit: int = 5, **_: Any) -> PredictionSearch:
    return PredictionSearch(
        query=query,
        markets=(
            market("polymarket", "US recession by end of 2027?", 0.34, 73_364.0, thin=True),
            market("kalshi", "Will there be a recession in 2027?", 0.275, 2_654_938.0),
        ),
        errors={"manifold": "HttpClientError: request failed (HTTP 503)"},
    )


class FakePolymarket:
    """Stands in for a provider class: one method taking plain arguments."""

    def search_events(self, text: str, *, limit: int = 10, include_closed: bool = False) -> list[dict[str, Any]]:
        return [{"title": f"{text} #{index}", "raw": {"big": "payload"}} for index in range(limit)]


def build(config: ServerConfig | None = None, **seams: Any) -> OracleMcpServer:
    """A server whose live dependencies are all offline fakes."""
    server = OracleMcpServer(config or ServerConfig(cache_ttl=0))
    tools = server.tools
    tools.snapshot_fn = seams.get("snapshot_fn", gold_snapshot)
    tools.sources_factory = seams.get("sources_factory", lambda: SignalSources(today=TODAY, **stubs.v2_providers()))
    tools.provider_factory = seams.get("provider_factory", lambda entry: FakePolymarket())
    tools.search_fn = seams.get("search_fn", fake_search)
    return server


def request(method: str, params: dict[str, Any] | None = None, *, id: Any = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def call(server: OracleMcpServer, name: str, arguments: dict[str, Any] | None = None) -> tuple[dict[str, Any], bool]:
    """``tools/call`` through the JSON-RPC layer → (decoded payload, isError)."""
    response = server.handle_message(request("tools/call", {"name": name, "arguments": arguments or {}}))
    assert response is not None and "result" in response, response
    result = response["result"]
    assert [item["type"] for item in result["content"]] == ["text"]
    return json.loads(result["content"][0]["text"]), result["isError"]


def make_history_db(path: str, *, days: int = 40) -> None:
    """A store shaped like the hosted collector's: runs, series_points, prediction_books."""
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE runs(id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, ok INTEGER);
        CREATE TABLE series_points(id INTEGER PRIMARY KEY, run_id INTEGER, metric_id TEXT, ts TEXT,
                                   value REAL, unit TEXT, source TEXT);
        CREATE TABLE prediction_books(id INTEGER PRIMARY KEY, run_id INTEGER, venue TEXT, market_id TEXT,
                                      title TEXT, yes_bid REAL, yes_ask REAL, probability REAL, volume REAL);
        """
    )
    # A minute ahead, so "the last 10 days" never loses its edge point when the
    # clock ticks over between seeding and querying.
    now = datetime.now(timezone.utc) + timedelta(minutes=1)
    for index in range(days):
        stamp = (now - timedelta(days=days - 1 - index)).strftime("%Y-%m-%dT%H:%M:%SZ")
        run = index + 1
        connection.execute("INSERT INTO runs VALUES(?,?,?,1)", (run, stamp, stamp))
        for metric, value, unit in (("yahoo_gcf", 3700.0 + index, "USD"), ("fred_t10y2y", 0.5 + index * 0.01, "pp")):
            connection.execute(
                "INSERT INTO series_points(run_id, metric_id, ts, value, unit, source) VALUES(?,?,?,?,?,?)",
                (run, metric, stamp, value, unit, "test"),
            )
        connection.execute(
            "INSERT INTO prediction_books(run_id, venue, market_id, title, yes_bid, yes_ask, probability, volume)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (run, "kalshi", "KXRECSSNBER-27", "Will there be a recession in 2027?",
             0.20 + index * 0.001, 0.22 + index * 0.001, 0.21 + index * 0.001, 1000.0 + index),
        )
    connection.commit()
    connection.close()


# ── JSON-RPC and the MCP lifecycle ───────────────────────────────


class ProtocolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = build()

    def test_initialize_negotiates_every_supported_revision(self) -> None:
        self.assertEqual(SUPPORTED_PROTOCOL_VERSIONS, ("2024-11-05", "2025-03-26", "2025-06-18"))
        for version in SUPPORTED_PROTOCOL_VERSIONS:
            with self.subTest(version=version):
                response = self.server.handle_message(request("initialize", {
                    "protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "t", "version": "0"},
                }))
                result = response["result"]
                self.assertEqual(result["protocolVersion"], version)
                self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
                self.assertEqual(result["serverInfo"]["name"], "digital-oracle")
                self.assertEqual(result["serverInfo"]["version"], __version__)
                self.assertIn("oracle_snapshot", result["instructions"])

    def test_initialize_answers_an_unknown_revision_with_the_latest(self) -> None:
        for version in ("2099-01-01", None, 20250618):
            with self.subTest(version=version):
                response = self.server.handle_message(request("initialize", {"protocolVersion": version}))
                self.assertEqual(response["result"]["protocolVersion"], LATEST_PROTOCOL_VERSION)

    def test_response_echoes_the_request_id_and_version(self) -> None:
        for request_id in (7, "abc", 0):
            with self.subTest(id=request_id):
                response = self.server.handle_message(request("ping", id=request_id))
                self.assertEqual(response, {"jsonrpc": "2.0", "id": request_id, "result": {}})

    def test_notifications_get_no_answer(self) -> None:
        for method in ("notifications/initialized", "notifications/cancelled", "notifications/unknown"):
            with self.subTest(method=method):
                self.assertIsNone(self.server.handle_message({"jsonrpc": "2.0", "method": method}))

    def test_a_stray_response_is_ignored(self) -> None:
        self.assertIsNone(self.server.handle_message({"jsonrpc": "2.0", "id": 9, "result": {}}))

    def test_unknown_method_is_method_not_found(self) -> None:
        response = self.server.handle_message(request("sampling/createMessage"))
        self.assertEqual(response["error"]["code"], mcp_server.METHOD_NOT_FOUND)
        self.assertEqual(response["id"], 1)

    def test_malformed_messages_are_invalid_requests(self) -> None:
        cases = (
            "not an object",
            {"jsonrpc": "2.0", "id": 1},
            {"jsonrpc": "1.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": 1, "method": 5},
            {"jsonrpc": "2.0", "id": {"a": 1}, "method": "ping"},
        )
        for message in cases:
            with self.subTest(message=message):
                response = self.server.handle_message(message)
                self.assertEqual(response["error"]["code"], mcp_server.INVALID_REQUEST)

    def test_params_must_be_an_object(self) -> None:
        response = self.server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": [1]})
        self.assertEqual(response["error"]["code"], mcp_server.INVALID_PARAMS)

    def test_batches_are_answered_in_order_and_skip_notifications(self) -> None:
        responses = self.server.handle_payload([
            request("ping", id=1),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            request("tools/list", id=2),
        ])
        self.assertEqual([response["id"] for response in responses], [1, 2])
        self.assertIsNone(self.server.handle_payload([{"jsonrpc": "2.0", "method": "notifications/initialized"}]))
        self.assertEqual(self.server.handle_payload([])["error"]["code"], mcp_server.INVALID_REQUEST)

    def test_optional_listings_answer_empty_instead_of_failing(self) -> None:
        for method, key in (("resources/list", "resources"), ("prompts/list", "prompts"),
                            ("resources/templates/list", "resourceTemplates")):
            with self.subTest(method=method):
                self.assertEqual(self.server.handle_message(request(method))["result"], {key: []})

    def test_an_internal_error_never_escapes_or_leaks(self) -> None:
        def explode() -> list[dict[str, Any]]:
            raise RuntimeError("secret detail /etc/passwd")

        self.server.tools.definitions = explode  # type: ignore[method-assign]
        stderr = io.StringIO()
        saved, sys.stderr = sys.stderr, stderr
        try:
            response = self.server.handle_message(request("tools/list"))
        finally:
            sys.stderr = saved
        self.assertEqual(response["error"], {"code": mcp_server.INTERNAL_ERROR, "message": "internal error"})
        self.assertIn("secret detail", stderr.getvalue(), "the detail goes to the operator's log, not the client")


class ToolListTests(unittest.TestCase):
    def test_five_tools_without_a_history_database(self) -> None:
        tools = build().handle_message(request("tools/list"))["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], LIVE_TOOLS)

    def test_every_definition_is_a_valid_tool(self) -> None:
        for tool in build().tools.definitions():
            with self.subTest(tool=tool["name"]):
                self.assertRegex(tool["name"], r"^oracle_[a-z_]+$")
                self.assertGreater(len(tool["description"]), 60)
                schema = tool["inputSchema"]
                self.assertEqual(schema["type"], "object")
                self.assertIsInstance(schema["properties"], dict)
                self.assertLessEqual(set(schema.get("required", [])), set(schema["properties"]))
                self.assertTrue(tool["annotations"]["readOnlyHint"])
                self.assertFalse(tool["annotations"]["destructiveHint"])

    def test_the_listing_stays_small(self) -> None:
        """Tool definitions are paid for in every conversation: keep them under ~1.5k tokens."""
        text = json.dumps(build().tools.definitions())
        self.assertLess(len(text), 6500)

    def test_schemas_name_the_real_topics_and_providers(self) -> None:
        tools = {tool["name"]: tool for tool in build().tools.definitions()}
        topic_text = tools["oracle_snapshot"]["inputSchema"]["properties"]["topic"]["description"]
        for topic in list_topics():
            self.assertIn(topic.id, topic_text)
        provider_text = tools["oracle_signal"]["inputSchema"]["properties"]["provider"]["description"]
        for entry in catalog.PROVIDERS:
            self.assertIn(entry.id, provider_text)
        self.assertEqual(tools["oracle_snapshot"]["inputSchema"]["required"], ["topic"])
        self.assertEqual(tools["oracle_search_predictions"]["inputSchema"]["required"], ["query"])

    def test_tool_names_lists_all_six(self) -> None:
        self.assertEqual(tool_names(), (*LIVE_TOOLS, "oracle_history"))

    def test_unknown_tool_is_a_protocol_error(self) -> None:
        response = build().handle_message(request("tools/call", {"name": "oracle_nope", "arguments": {}}))
        self.assertEqual(response["error"]["code"], mcp_server.INVALID_PARAMS)
        self.assertIn("Unknown tool", response["error"]["message"])

    def test_arguments_must_be_an_object(self) -> None:
        response = build().handle_message(request("tools/call", {"name": "oracle_snapshot", "arguments": "gold"}))
        self.assertEqual(response["error"]["code"], mcp_server.INVALID_PARAMS)


# ── the tools ────────────────────────────────────────────────────


class TopicToolTests(unittest.TestCase):
    def test_list_topics_covers_all_nine_with_their_signals(self) -> None:
        payload, is_error = call(build(), "oracle_list_topics")
        self.assertFalse(is_error)
        self.assertEqual([topic["id"] for topic in payload["topics"]], [topic.id for topic in list_topics()])
        self.assertEqual(len(payload["topics"]), 9)
        self.assertTrue(payload["summary_line"].startswith("9 preset topics"))
        gold = next(topic for topic in payload["topics"] if topic["id"] == "gold")
        self.assertIn("shanghai_gold", gold["signals"])
        self.assertIn("xau", gold["aliases"])
        self.assertGreater(gold["derived_cards"], 0)

    def test_snapshot_returns_card_lines_and_what_failed(self) -> None:
        seen: dict[str, Any] = {}

        def runner(topic: str, **kwargs: Any) -> SnapshotResult:
            seen.update(topic=topic, **kwargs)
            return gold_snapshot()

        payload, is_error = call(build(snapshot_fn=runner), "oracle_snapshot", {"topic": "XAU"})
        self.assertFalse(is_error)
        self.assertEqual(seen["topic"], "gold", "aliases resolve before the snapshot runs")
        self.assertIsInstance(seen["sources"], SignalSources)
        self.assertLess(seen["timeout_seconds"], 60.0, "the snapshot's own deadline sits inside the tool's")
        self.assertEqual(list(payload)[0], "summary_line")
        self.assertIn("Gold: 3 signal cards, 1 derived, 1 stale, 1 unavailable, 1 divergence hint ", payload["summary_line"])
        self.assertEqual(len(payload["cards"]), 3)
        self.assertTrue(all(isinstance(line, str) for line in payload["cards"]))
        self.assertTrue(payload["cards"][0].startswith("Gold futures (front month): $3,716.4 (as of 2026-12-08"))
        self.assertIn("trend n/a", payload["cards"][1])
        self.assertTrue(payload["cards"][2].startswith("[STALE]"))
        self.assertEqual(len(payload["derived"]), 1)
        self.assertEqual(payload["unavailable"], {"shanghai_gold": "HttpClientError: request failed (HTTP 503)"})
        self.assertEqual(payload["notes"], ["GPU spot caveat: thin market."])
        self.assertEqual(len(payload["divergences"]), 1)
        self.assertIn("ignores carry", payload["divergences"][0])

    def test_snapshot_full_detail_returns_the_numbers(self) -> None:
        payload, _ = call(build(), "oracle_snapshot", {"topic": "gold", "detail": "full"})
        card = payload["cards"][0]
        self.assertEqual(card["id"], "yahoo_gcf")
        self.assertEqual(card["latest"], 3716.4)
        self.assertEqual(card["direction"], "rising")
        self.assertNotIn("max_age_days", card)

    def test_unknown_topic_is_a_tool_error_with_the_choices(self) -> None:
        payload, is_error = call(build(), "oracle_snapshot", {"topic": "weather"})
        self.assertTrue(is_error)
        self.assertIn("unknown topic", payload["error"])
        self.assertIn("energy_shipping", payload["hint"])

    def test_missing_and_mistyped_arguments_are_tool_errors(self) -> None:
        for arguments in ({}, {"topic": 5}, {"topic": "gold", "detail": "everything"}):
            with self.subTest(arguments=arguments):
                payload, is_error = call(build(), "oracle_snapshot", arguments)
                self.assertTrue(is_error)
                self.assertTrue(payload["summary_line"].startswith("Error:"))

    def test_a_snapshot_with_nothing_fetched_is_an_error_not_an_empty_deck(self) -> None:
        payload, is_error = call(build(snapshot_fn=empty_snapshot), "oracle_snapshot", {"topic": "gold"})
        self.assertTrue(is_error)
        self.assertIn("could be fetched", payload["error"])
        self.assertIn("gold", payload["unavailable"])
        self.assertIn("do not estimate", payload["hint"])

    def test_a_crashing_snapshot_is_reported_not_raised(self) -> None:
        def runner(topic: str, **_: Any) -> SnapshotResult:
            raise RuntimeError("upstream exploded")

        payload, is_error = call(build(snapshot_fn=runner), "oracle_snapshot", {"topic": "gold"})
        self.assertTrue(is_error)
        self.assertIn("upstream exploded", payload["error"])

    def test_a_hung_call_is_cut_at_the_tool_timeout(self) -> None:
        release = threading.Event()

        def runner(topic: str, **_: Any) -> SnapshotResult:
            release.wait(10)
            return gold_snapshot()

        server = build(ServerConfig(cache_ttl=0, tool_timeout=0.05), snapshot_fn=runner)
        server.tools._bounded = lambda label, fn, extra=0.0: mcp_server.OracleTools._bounded(  # type: ignore[method-assign]
            server.tools, label, fn, extra=0.0)
        try:
            payload, is_error = call(server, "oracle_snapshot", {"topic": "gold"})
        finally:
            release.set()
        self.assertTrue(is_error)
        self.assertIn("did not finish within", payload["error"])


class SnapshotDocTests(unittest.TestCase):
    def test_the_reference_names_the_keys_the_snapshot_really_returns(self) -> None:
        payload, _ = call(build(), "oracle_snapshot", {"topic": "gold"})
        reference = (ROOT / "references" / "mcp.md").read_text(encoding="utf-8")
        section = reference.split("### `oracle_snapshot`")[1].split("### `oracle_list_providers`")[0]
        documented = re.findall(r"(?m)^- `(\w+)`:", section)
        self.assertEqual(documented, ["cards", "derived", "divergences", "unavailable", "notes"])
        for key in documented:
            with self.subTest(key=key):
                self.assertIn(key, payload)


class DivergenceTests(unittest.TestCase):
    def card(self, card_id: str, delta: float | None, *, as_of: str = "2026-12-08", unit: str = "USD") -> Any:
        return make_card(card_id, "src", card_id, 100.0, unit, as_of, delta_7d=delta, today=TODAY)

    def test_reports_a_pair_moving_against_its_usual_relationship(self) -> None:
        hints = divergence_hints([self.card("yahoo_gcf", 5.0), self.card("real_yield_10y", 0.2, unit="%")])
        self.assertEqual(len(hints), 1)
        self.assertIn("usually move opposite", hints[0])
        self.assertIn("ignores carry", hints[0])

    def test_the_reading_depends_on_which_way_the_pair_broke(self) -> None:
        up = divergence_hints([self.card("cboe_vix", 3.0, unit="pts"), self.card("hy_oas", -0.2, unit="%")])
        down = divergence_hints([self.card("cboe_vix", -3.0, unit="pts"), self.card("hy_oas", 0.2, unit="%")])
        self.assertIn("positioning scare", up[0])
        self.assertIn("complacency", down[0])

    def test_silent_when_the_pair_behaves_or_cannot_be_judged(self) -> None:
        normal = [self.card("yahoo_gcf", 5.0), self.card("real_yield_10y", -0.2, unit="%")]
        flat = [self.card("yahoo_gcf", 0.0), self.card("real_yield_10y", 0.2, unit="%")]
        no_trend = [self.card("yahoo_gcf", None), self.card("real_yield_10y", 0.2, unit="%")]
        stale = [self.card("yahoo_gcf", 5.0, as_of="2026-10-01"), self.card("real_yield_10y", 0.2, unit="%")]
        alone = [self.card("yahoo_gcf", 5.0)]
        for cards in (normal, flat, no_trend, stale, alone, []):
            self.assertEqual(divergence_hints(cards), [])

    def test_every_check_names_card_ids_the_signal_layer_can_produce(self) -> None:
        from digital_oracle import cards as cards_module
        from digital_oracle import signals as signals_module

        source = Path(signals_module.__file__).read_text() + Path(cards_module.__file__).read_text()
        yahoo = {"yahoo_gcf": "GC=F", "yahoo_gspc": "^GSPC", "yahoo_btc_usd": "BTC-USD", "yahoo_fxi": "FXI",
                 "yahoo_ura": "URA"}
        snapshots_source = Path(ROOT / "digital_oracle" / "snapshots.py").read_text()
        for first, second, normal, *_ in mcp_server._DIVERGENCE_CHECKS:
            self.assertIn(normal, ("together", "opposite"))
            for card_id in (first, second):
                with self.subTest(card=card_id):
                    if card_id in yahoo:
                        self.assertIn(f'"{yahoo[card_id]}"', snapshots_source)
                    elif card_id == "real_uranium":
                        self.assertEqual(stubs.FakeRealAssets().get_series("SRUUF").info.key, "uranium")
                    elif card_id == "cboe_vix":
                        self.assertIn('f"cboe_{symbol.lower()}"', source)
                    else:
                        self.assertIn(f'"{card_id}"', source)


class ProviderToolTests(unittest.TestCase):
    def test_list_providers_names_all_thirty_four(self) -> None:
        payload, is_error = call(build(), "oracle_list_providers")
        self.assertFalse(is_error)
        self.assertEqual(len(payload["providers"]), 34)
        self.assertTrue(payload["summary_line"].startswith("34 keyless providers"))
        ids = [row["id"] for row in payload["providers"]]
        self.assertEqual(len(set(ids)), 34)
        for row in payload["providers"]:
            with self.subTest(provider=row["id"]):
                self.assertTrue(row["actions"], "every provider has at least one action")
                self.assertTrue(row["what"])
                self.assertRegex(row["status"], r"^(ready|needs the optional package)")

    def test_one_provider_shows_parameters_and_query_fields(self) -> None:
        payload, _ = call(build(), "oracle_list_providers", {"provider": "KalshiProvider"})
        self.assertEqual(payload["id"], "kalshi")
        actions = {action["action"]: action for action in payload["actions"]}
        self.assertEqual(actions["kalshi_signal"]["kind"], "signal cards")
        query = actions["list_markets"]["params"][0]
        self.assertIn("series_ticker", [field["name"] for field in query["fields"]])
        required = [param["name"] for param in actions["get_market"]["params"] if param.get("required")]
        self.assertEqual(required, ["ticker"])

    def test_unknown_provider_lists_the_choices(self) -> None:
        payload, is_error = call(build(), "oracle_list_providers", {"provider": "bloomberg"})
        self.assertTrue(is_error)
        self.assertIn("fred", payload["hint"])

    def test_signal_factory_returns_cards(self) -> None:
        payload, is_error = call(build(), "oracle_signal", {"provider": "btc_mining", "action": "btc_mining_signal"})
        self.assertFalse(is_error, payload)
        self.assertEqual(payload["provider"], "btc_mining")
        self.assertTrue(payload["cards"])
        self.assertTrue(all("as of" in line for line in payload["cards"]))
        self.assertIn("signal card", payload["summary_line"])

    def test_signal_uses_the_default_action_when_none_is_given(self) -> None:
        payload, is_error = call(build(), "oracle_signal", {"provider": "zillow"})
        self.assertFalse(is_error, payload)
        self.assertEqual(payload["action"], "zillow_signal")

    def test_signal_factory_takes_arguments(self) -> None:
        payload, is_error = call(build(), "oracle_signal", {
            "provider": "china_futures", "action": "china_futures_signal", "params": {"codes": ["EC", "LC"]},
        })
        self.assertFalse(is_error, payload)
        self.assertEqual(len(payload["cards"]), 2)

    def test_provider_method_result_is_compacted(self) -> None:
        payload, is_error = call(build(), "oracle_signal", {
            "provider": "polymarket", "action": "search_events", "params": {"text": "recession", "limit": 50},
            "max_items": 4,
        })
        self.assertFalse(is_error, payload)
        self.assertEqual(len(payload["result"]), 4)
        self.assertNotIn("raw", payload["result"][0], "upstream payloads are dropped")
        self.assertEqual(payload["truncated"], ["result: first 4 of 50 rows"])
        self.assertIn("raise max_items", payload["summary_line"])

    def test_bad_action_and_bad_parameters_come_back_with_a_hint(self) -> None:
        cases = (
            ({"provider": "polymarket", "action": "delete_everything"}, "search_events"),
            ({"provider": "polymarket", "action": "search_events", "params": {"nope": 1}}, "text"),
            ({"provider": "polymarket", "action": "search_events"}, "search_events("),
            ({"provider": "polymarket", "action": "fred_signal"}, 'provider="fred"'),
            ({"provider": "polymarket"}, "search_events"),
        )
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                payload, is_error = call(build(), "oracle_signal", arguments)
                self.assertTrue(is_error)
                self.assertIn(expected, payload["hint"])
        payload, is_error = call(build(), "oracle_signal", {"provider": "fred", "params": "T10Y2Y"})
        self.assertTrue(is_error)
        self.assertIn("params must be an object", payload["error"])

    def test_an_upstream_failure_is_an_answer_not_a_crash(self) -> None:
        class Down:
            def search_events(self, text: str, *, limit: int = 10, include_closed: bool = False) -> Any:
                raise ConnectionError("request failed (HTTP 503)")

        server = build(provider_factory=lambda entry: Down())
        payload, is_error = call(server, "oracle_signal", {
            "provider": "polymarket", "action": "search_events", "params": {"text": "x"},
        })
        self.assertTrue(is_error)
        self.assertIn("HTTP 503", payload["error"])
        self.assertIn("do not estimate", payload["hint"])
        self.assertEqual(call(server, "oracle_list_topics")[1], False, "the server keeps serving")

    def test_a_missing_optional_package_degrades_with_the_install_command(self) -> None:
        def factory(entry: catalog.ProviderEntry) -> Any:
            raise MissingDependencyError("yfinance is not installed", package="yfinance",
                                         install_hint="pip install yfinance")

        payload, is_error = call(build(provider_factory=factory), "oracle_signal", {
            "provider": "yfinance", "action": "get_expirations", "params": {"ticker": "SPY"},
        })
        self.assertTrue(is_error)
        self.assertIn("optional package yfinance is not installed", payload["summary_line"])
        self.assertIn("pip install yfinance", payload["hint"])
        self.assertIn("--with yfinance", payload["hint"])

    def test_web_fetch_is_closed_on_a_public_server_and_never_reaches_private_addresses(self) -> None:
        fetched: list[str] = []

        class Web:
            def fetch_page(self, query: Any) -> dict[str, str]:
                fetched.append(str(query))
                return {"text": "page"}

        closed = build(ServerConfig(cache_ttl=0, allow_web_fetch=False), provider_factory=lambda entry: Web())
        payload, is_error = call(closed, "oracle_signal", {
            "provider": "web", "action": "fetch_page", "params": {"query": "https://example.com/"},
        })
        self.assertTrue(is_error)
        self.assertIn("disabled on this server", payload["error"])

        opened = build(ServerConfig(cache_ttl=0, allow_web_fetch=True), provider_factory=lambda entry: Web())
        for url in ("http://127.0.0.1:8001/v1/catalog", "http://169.254.169.254/latest/meta-data/",
                    "file:///etc/passwd", "http://localhost/admin", "http://[::1]/", "ftp://example.com/x"):
            with self.subTest(url=url):
                payload, is_error = call(opened, "oracle_signal", {
                    "provider": "web", "action": "fetch_page", "params": {"query": url},
                })
                self.assertTrue(is_error)
                self.assertIn("public http(s)", payload["error"])
        self.assertEqual(fetched, [], "nothing was fetched")

    def test_identical_live_calls_are_answered_from_the_cache(self) -> None:
        calls: list[str] = []

        def runner(topic: str, **_: Any) -> SnapshotResult:
            calls.append(topic)
            return gold_snapshot()

        server = build(ServerConfig(cache_ttl=60), snapshot_fn=runner)
        first, _ = call(server, "oracle_snapshot", {"topic": "gold"})
        second, _ = call(server, "oracle_snapshot", {"topic": "xau"})
        self.assertEqual(calls, ["gold"])
        self.assertNotIn("cache_age_seconds", first)
        self.assertEqual(second["cache_age_seconds"], 0)
        self.assertEqual(second["cards"], first["cards"])

    def _burst(self, runner: Any, count: int = 6) -> tuple[Any, list[tuple[Any, bool]]]:
        server = build(ServerConfig(cache_ttl=60), snapshot_fn=runner)
        answers: list[tuple[Any, bool]] = []
        threads = [
            threading.Thread(target=lambda: answers.append(call(server, "oracle_snapshot", {"topic": "gold"})))
            for _ in range(count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        return server, answers

    def test_identical_calls_in_flight_share_one_fetch(self) -> None:
        runs: list[str] = []

        def runner(topic: str, **_: Any) -> SnapshotResult:
            runs.append(topic)
            time.sleep(0.3)
            return gold_snapshot()

        server, answers = self._burst(runner)
        self.assertEqual(len(runs), 1)
        self.assertEqual([is_error for _, is_error in answers], [False] * 6)
        self.assertEqual({len(payload["cards"]) for payload, _ in answers}, {3})
        self.assertEqual(server.tools._inflight, {})

    def test_a_shared_failure_reaches_every_waiter_and_is_retried_next_time(self) -> None:
        runs: list[str] = []

        def runner(topic: str, **_: Any) -> SnapshotResult:
            runs.append(topic)
            time.sleep(0.3)
            raise RuntimeError("upstream exploded")

        server, answers = self._burst(runner)
        self.assertEqual(len(runs), 1)
        self.assertEqual([is_error for _, is_error in answers], [True] * 6)
        call(server, "oracle_snapshot", {"topic": "gold"})
        self.assertEqual(len(runs), 2)

    def test_failures_are_never_cached(self) -> None:
        runs: list[int] = []

        def runner(topic: str, **_: Any) -> SnapshotResult:
            runs.append(1)
            return empty_snapshot() if len(runs) == 1 else gold_snapshot()

        server = build(ServerConfig(cache_ttl=60), snapshot_fn=runner)
        self.assertTrue(call(server, "oracle_snapshot", {"topic": "gold"})[1])
        self.assertFalse(call(server, "oracle_snapshot", {"topic": "gold"})[1])
        self.assertEqual(len(runs), 2)


class PredictionToolTests(unittest.TestCase):
    def test_venues_come_back_side_by_side(self) -> None:
        payload, is_error = call(build(), "oracle_search_predictions", {"query": "US recession", "limit": 3})
        self.assertFalse(is_error)
        self.assertEqual(list(payload["markets"]), ["polymarket", "kalshi"])
        self.assertEqual(payload["markets"]["polymarket"][0]["probability_pct"], 34.0)
        self.assertEqual(payload["markets"]["kalshi"][0]["volume_unit"], "contracts")
        self.assertEqual(payload["spread_pp"], 6.5)
        self.assertEqual(payload["stake"]["manifold"], "play-money")
        self.assertIn("manifold", payload["unavailable"])
        self.assertIn("polymarket 34.0% [thin] · kalshi 27.5% · manifold unavailable", payload["summary_line"])
        self.assertIn("may not be the same question", payload["summary_line"])

    def test_query_is_required_and_bounded(self) -> None:
        for arguments in ({}, {"query": ""}, {"query": "x" * 201}):
            with self.subTest(arguments=str(arguments)[:40]):
                self.assertTrue(call(build(), "oracle_search_predictions", arguments)[1])

    def test_limit_is_clamped(self) -> None:
        seen: list[int] = []

        def search(query: str, *, limit: int = 5, **_: Any) -> PredictionSearch:
            seen.append(limit)
            return fake_search(query)

        server = build(search_fn=search)
        call(server, "oracle_search_predictions", {"query": "a", "limit": 500})
        call(server, "oracle_search_predictions", {"query": "b", "limit": 0})
        self.assertEqual(seen, [20, 1])

    def test_all_venues_down_is_an_error(self) -> None:
        def search(query: str, **_: Any) -> PredictionSearch:
            return PredictionSearch(query=query, markets=(), errors={"polymarket": "down", "kalshi": "down"})

        payload, is_error = call(build(search_fn=search), "oracle_search_predictions", {"query": "x"})
        self.assertTrue(is_error)
        self.assertEqual(payload["unavailable"], {"polymarket": "down", "kalshi": "down"})


# ── history ──────────────────────────────────────────────────────


class HistoryToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "prices.sqlite")

    def test_tool_is_listed_only_while_the_database_exists(self) -> None:
        server = build(ServerConfig(cache_ttl=0, history_db=self.path))
        names = lambda: [tool["name"] for tool in server.tools.definitions()]  # noqa: E731
        self.assertEqual(names(), LIVE_TOOLS)
        make_history_db(self.path)
        self.assertEqual(names(), [*LIVE_TOOLS, "oracle_history"], "it appears without a restart")
        os.remove(self.path)
        self.assertEqual(names(), LIVE_TOOLS)

    def test_without_a_database_the_tool_explains_itself(self) -> None:
        payload, is_error = call(build(), "oracle_history", {"action": "status"})
        self.assertTrue(is_error)
        self.assertIn("not enabled on this server", payload["error"])
        self.assertIn("oracle_snapshot", payload["hint"])
        configured = build(ServerConfig(cache_ttl=0, history_db=self.path))
        payload, is_error = call(configured, "oracle_history")
        self.assertTrue(is_error)
        self.assertIn("not present yet", payload["error"])

    def test_status_metrics_series_and_books(self) -> None:
        make_history_db(self.path)
        server = build(ServerConfig(cache_ttl=0, history_db=self.path))

        status, is_error = call(server, "oracle_history")
        self.assertFalse(is_error, status)
        self.assertEqual(set(status["tables"]), {"runs", "series_points", "prediction_books"})
        self.assertEqual(status["tables"]["series_points"]["rows"], 80)
        self.assertEqual(status["missing_tables"], [])
        self.assertIn("metric_id", status["tables"]["series_points"]["columns"])

        metrics, _ = call(server, "oracle_history", {"action": "metrics"})
        self.assertEqual([row["metric_id"] for row in metrics["metrics"]], ["fred_t10y2y", "yahoo_gcf"])
        self.assertEqual(metrics["metrics"][1]["latest"], 3739.0)
        self.assertEqual(metrics["metrics"][1]["unit"], "USD")
        filtered, _ = call(server, "oracle_history", {"action": "metrics", "metric_id": "gcf"})
        self.assertEqual([row["metric_id"] for row in filtered["metrics"]], ["yahoo_gcf"])

        series, is_error = call(server, "oracle_history", {"action": "series", "metric_id": "yahoo_gcf",
                                                           "days": 10, "limit": 5})
        self.assertFalse(is_error, series)
        self.assertEqual(series["points_total"], 11)
        self.assertEqual(len(series["points"]), 5)
        self.assertEqual(series["points"][-1][1], 3739.0)
        self.assertEqual(series["points"][0][1], 3729.0)
        self.assertEqual((series["first"], series["last"], series["change"]), (3729.0, 3739.0, 10.0))
        self.assertIn("5 of 11 points shown", series["note"])
        self.assertIn("yahoo_gcf: 11 points over 10d", series["summary_line"])

        listing, _ = call(server, "oracle_history", {"action": "books"})
        self.assertEqual(listing["markets"][0]["market_id"], "KXRECSSNBER-27")
        self.assertEqual(listing["markets"][0]["rows"], 40)

        books, is_error = call(server, "oracle_history", {"action": "books", "market_id": "KXRECSSNBER-27",
                                                          "days": 5, "limit": 3})
        self.assertFalse(is_error, books)
        self.assertEqual(books["rows_total"], 6)
        self.assertEqual(len(books["rows"]), 3)
        self.assertEqual(books["constant"]["venue"], "kalshi")
        self.assertIn("probability", books["columns"])
        self.assertIn("run_time", books["columns"], "a table with no time column is dated through its run")
        self.assertAlmostEqual(books["rows"][-1][books["columns"].index("probability")], 0.249)

    def test_unknown_ids_and_actions_come_back_with_a_hint(self) -> None:
        make_history_db(self.path)
        server = build(ServerConfig(cache_ttl=0, history_db=self.path))
        for arguments, expected in (
            ({"action": "series", "metric_id": "nope"}, 'action="metrics"'),
            ({"action": "series"}, ""),
            ({"action": "books", "market_id": "nope"}, 'action="books"'),
            ({"action": "drop"}, "status, metrics, series, books"),
        ):
            with self.subTest(arguments=arguments):
                payload, is_error = call(server, "oracle_history", arguments)
                self.assertTrue(is_error)
                self.assertIn(expected, payload.get("hint", ""))

    def test_identifiers_are_parameters_not_sql(self) -> None:
        make_history_db(self.path)
        server = build(ServerConfig(cache_ttl=0, history_db=self.path))
        for hostile in ("x'; DROP TABLE runs; --", '" OR 1=1 --', "%"):
            with self.subTest(value=hostile):
                payload, is_error = call(server, "oracle_history", {"action": "series", "metric_id": hostile})
                self.assertTrue(is_error)
                self.assertIn("no metric", payload["error"])
        status, _ = call(server, "oracle_history")
        self.assertEqual(status["tables"]["runs"]["rows"], 40)

    def test_a_corrupt_file_is_reported_not_raised(self) -> None:
        Path(self.path).write_bytes(b"this is not a sqlite database" * 50)
        server = build(ServerConfig(cache_ttl=0, history_db=self.path))
        payload, is_error = call(server, "oracle_history")
        self.assertTrue(is_error)
        self.assertEqual(call(server, "oracle_list_topics")[1], False)


# ── rate limiting, redaction, the usage log ──────────────────────


class RateLimiterTests(unittest.TestCase):
    def test_allows_the_budget_then_refuses_with_a_wait(self) -> None:
        now = [1000.0]
        limiter = RateLimiter(3, clock=lambda: now[0])
        self.assertEqual([limiter.allow("a")[0] for _ in range(3)], [True, True, True])
        allowed, retry_after = limiter.allow("a")
        self.assertFalse(allowed)
        self.assertGreater(retry_after, 3500)
        self.assertEqual(limiter.remaining("a"), 0)
        self.assertEqual(limiter.allow("b"), (True, 0), "each address has its own budget")

    def test_the_window_slides(self) -> None:
        now = [0.0]
        limiter = RateLimiter(2, clock=lambda: now[0])
        limiter.allow("a")
        now[0] = 1800.0
        limiter.allow("a")
        self.assertFalse(limiter.allow("a")[0])
        now[0] = 3601.0
        self.assertTrue(limiter.allow("a")[0], "the first call has left the window")
        self.assertFalse(limiter.allow("a")[0])

    def test_a_refused_call_is_not_counted_and_cost_is_respected(self) -> None:
        now = [0.0]
        limiter = RateLimiter(3, clock=lambda: now[0])
        self.assertFalse(limiter.allow("a", 4)[0])
        self.assertEqual(limiter.remaining("a"), 3)
        self.assertTrue(limiter.allow("a", 3)[0])
        self.assertEqual(limiter.remaining("a"), 0)

    def test_zero_means_unlimited(self) -> None:
        limiter = RateLimiter(0)
        self.assertTrue(all(limiter.allow("a")[0] for _ in range(1000)))
        self.assertIsNone(limiter.remaining("a"))


class RedactionTests(unittest.TestCase):
    def test_free_text_loses_addresses_numbers_and_tokens(self) -> None:
        text = redact("mail me at jane.doe@example.com or +1 415 555 0100, key sk-ant-REDACTED")
        self.assertNotIn("jane.doe", text)
        self.assertNotIn("555", text)
        self.assertNotIn("sk-ant", text)
        self.assertIn("<email>", text)
        self.assertIn("<number>", text)
        self.assertIn("<token>", text)
        self.assertLessEqual(len(redact("word " * 100)), 80)
        for secret in ("ghp_abcdefgh12345678", "Bearer abc.def.ghi", "AKIA" + "ABCDEFGHIJKLMNOP", "x" * 40):
            with self.subTest(secret=secret):
                self.assertEqual(redact(f"query {secret}"), "query <token>")

    def test_ordinary_queries_survive(self) -> None:
        self.assertEqual(redact("US recession 2027"), "US recession 2027")
        self.assertEqual(redact("  Fed   rate cut  "), "Fed rate cut")

    def test_summary_keeps_choices_and_drops_parameter_values(self) -> None:
        summary = summarize_arguments({
            "provider": "web", "action": "fetch_page", "max_items": 10,
            "params": {"url": "https://intranet.example/secret?token=abc", "max_chars": 500},
        })
        self.assertEqual(summary, "provider=web action=fetch_page max_items=10 params=max_chars,url")
        self.assertNotIn("intranet", summary)
        self.assertEqual(summarize_arguments({"topic": "gold", "detail": "full"}), "topic=gold detail=full")
        self.assertEqual(summarize_arguments({}), "")
        self.assertEqual(summarize_arguments({"topic": ["not", "a", "string"], "days": True}), "")


class UsageLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "usage.jsonl")

    def lines(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in Path(self.path).read_text().splitlines()]

    def test_one_line_per_call_with_exactly_the_documented_fields(self) -> None:
        server = build(ServerConfig(cache_ttl=0, usage_log=self.path))
        server.handle_message(request("tools/call", {"name": "oracle_snapshot", "arguments": {"topic": "gold"}}),
                              address="203.0.113.7")
        server.handle_message(request("tools/call", {"name": "oracle_snapshot", "arguments": {"topic": "weather"}}),
                              address="203.0.113.7")
        server.handle_message(request("tools/list"), address="203.0.113.7")
        records = self.lines()
        self.assertEqual(len(records), 2, "only tool calls are logged")
        for record in records:
            self.assertEqual(list(record), ["ts", "tool", "args_summary", "ok", "duration_ms", "ip_hash"])
            self.assertRegex(record["ts"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
            self.assertIsInstance(record["duration_ms"], int)
        self.assertEqual([record["ok"] for record in records], [True, False])
        self.assertEqual(records[0]["tool"], "oracle_snapshot")
        self.assertEqual(records[0]["args_summary"], "topic=gold")

    def test_the_address_is_hashed_never_written(self) -> None:
        server = build(ServerConfig(cache_ttl=0, usage_log=self.path))
        for address in ("203.0.113.7", "203.0.113.7", "198.51.100.9"):
            server.handle_message(request("tools/call", {"name": "oracle_list_topics", "arguments": {}}),
                                  address=address)
        raw = Path(self.path).read_text()
        self.assertNotIn("203.0.113.7", raw)
        self.assertNotIn("198.51.100.9", raw)
        first, second, third = (record["ip_hash"] for record in self.lines())
        self.assertRegex(first, r"^[0-9a-f]{16}$")
        self.assertEqual(first, second, "one client keeps one hash within a run")
        self.assertNotEqual(first, third)

    def test_the_hash_is_salted_per_process_unless_a_salt_is_given(self) -> None:
        self.assertNotEqual(UsageLog(self.path).ip_hash("203.0.113.7"), UsageLog(self.path).ip_hash("203.0.113.7"))
        self.assertEqual(UsageLog(self.path, salt="s").ip_hash("203.0.113.7"),
                         UsageLog(self.path, salt="s").ip_hash("203.0.113.7"))
        self.assertIsNone(UsageLog(self.path).ip_hash(None))

    def test_personal_data_in_a_query_is_masked(self) -> None:
        server = build(ServerConfig(cache_ttl=0, usage_log=self.path))
        server.handle_message(request("tools/call", {
            "name": "oracle_search_predictions",
            "arguments": {"query": "will jane.doe@example.com win, call 4155550100", "limit": 3},
        }))
        record = self.lines()[0]
        self.assertNotIn("jane.doe", record["args_summary"])
        self.assertNotIn("4155550100", record["args_summary"])
        self.assertIn("<email>", record["args_summary"])
        self.assertIsNone(record["ip_hash"], "stdio has no client address")

    def test_an_unwritable_log_never_fails_the_call(self) -> None:
        server = build(ServerConfig(cache_ttl=0, usage_log=os.path.join(self.tmp.name, "missing", "usage.jsonl")))
        saved, sys.stderr = sys.stderr, io.StringIO()
        try:
            payload, is_error = call(server, "oracle_list_topics")
        finally:
            sys.stderr = saved
        self.assertFalse(is_error)


# ── stdio transport ──────────────────────────────────────────────


    def test_a_call_cannot_hide_from_the_log_by_breaking_the_record(self) -> None:
        server = build(ServerConfig(cache_ttl=0, usage_log=self.path))
        for arguments in ({"days": 10**400}, {"detail": "\ud800"}, {"limit": float("1e308") * 10},
                          {"query": "\udfff" * 20}, {"params": {"\ud800": 1}}):
            with self.subTest(arguments=str(arguments)[:30]):
                response = server.handle_message(
                    request("tools/call", {"name": "oracle_list_topics", "arguments": arguments}),
                    address="203.0.113.7")
                self.assertIn("result", response, "the caller still gets an answer")
        records = self.lines()
        self.assertEqual(len(records), 5, "every call is on record")
        self.assertEqual({record["tool"] for record in records}, {"oracle_list_topics"})
        self.assertIn("days=out-of-range", records[0]["args_summary"])

    def test_history_numbers_out_of_range_are_clamped_not_crashed(self) -> None:
        self.assertEqual(mcp_server._number({"days": 10**400}, "days", 30, low=0.01, high=3650), 3650.0)
        self.assertEqual(mcp_server._number({"days": -(10**400)}, "days", 30, low=0.01, high=3650), 0.01)
        with self.assertRaises(mcp_server.ToolError):
            mcp_server._number({"days": float("nan")}, "days", 30, low=0.01, high=3650)


def run_stdio(server: OracleMcpServer, *lines: Any) -> list[dict[str, Any]]:
    data = b"".join(
        (line if isinstance(line, bytes) else json.dumps(line).encode("utf-8")) + b"\n" for line in lines
    )
    stdout = io.BytesIO()
    serve_stdio(server, io.BytesIO(data), stdout)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


class StdioTests(unittest.TestCase):
    def test_full_session_initialize_list_call(self) -> None:
        responses = run_stdio(
            build(),
            request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                   "clientInfo": {"name": "test", "version": "0"}}, id=1),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            request("tools/list", id=2),
            request("tools/call", {"name": "oracle_list_topics", "arguments": {}}, id=3),
            request("tools/call", {"name": "oracle_snapshot", "arguments": {"topic": "gold"}}, id=4),
        )
        by_id = {response["id"]: response for response in responses}
        self.assertEqual(set(by_id), {1, 2, 3, 4}, "the notification got no answer")
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual([tool["name"] for tool in by_id[2]["result"]["tools"]], LIVE_TOOLS)
        topics = json.loads(by_id[3]["result"]["content"][0]["text"])
        self.assertEqual(len(topics["topics"]), 9)
        snapshot = json.loads(by_id[4]["result"]["content"][0]["text"])
        self.assertFalse(by_id[4]["result"]["isError"])
        self.assertEqual(len(snapshot["cards"]), 3)

    def test_every_output_line_is_one_compact_json_message(self) -> None:
        stdout = io.BytesIO()
        data = json.dumps(request("tools/call", {"name": "oracle_list_topics", "arguments": {}})).encode() + b"\n"
        serve_stdio(build(), io.BytesIO(data), stdout)
        raw = stdout.getvalue()
        self.assertTrue(raw.endswith(b"\n"))
        self.assertEqual(raw.count(b"\n"), 1, "a message must not contain an embedded newline")
        self.assertEqual(json.loads(raw)["jsonrpc"], "2.0")

    def test_garbage_gets_a_parse_error_and_the_loop_survives(self) -> None:
        responses = run_stdio(build(), b"{not json", b"", b"\xff\xfe", request("ping", id=5))
        self.assertEqual([response.get("id") for response in responses], [None, None, 5])
        self.assertEqual(responses[0]["error"]["code"], mcp_server.PARSE_ERROR)
        self.assertEqual(responses[2]["result"], {})

    def test_a_slow_tool_call_does_not_block_a_ping(self) -> None:
        release = threading.Event()
        order: list[Any] = []

        def runner(topic: str, **_: Any) -> SnapshotResult:
            release.wait(5)
            return gold_snapshot()

        server = build(snapshot_fn=runner)
        original = server.handle_payload

        def tracking(payload: Any, **kwargs: Any) -> Any:
            response = original(payload, **kwargs)
            order.append(payload.get("id"))
            if payload.get("method") == "ping":
                release.set()
            return response

        server.handle_payload = tracking  # type: ignore[method-assign]
        responses = run_stdio(
            server,
            request("tools/call", {"name": "oracle_snapshot", "arguments": {"topic": "gold"}}, id=1),
            request("ping", id=2),
        )
        self.assertEqual(order, [2, 1], "the ping was answered while the snapshot was still running")
        self.assertEqual({response["id"] for response in responses}, {1, 2})

    def test_non_ascii_survives_the_round_trip(self) -> None:
        def search(query: str, **_: Any) -> PredictionSearch:
            return PredictionSearch(query=query, markets=(market("polymarket", "美国会衰退吗？", 0.3, 2e6),))

        responses = run_stdio(build(search_fn=search), request(
            "tools/call", {"name": "oracle_search_predictions", "arguments": {"query": "美国 衰退"}}))
        payload = json.loads(responses[0]["result"]["content"][0]["text"])
        self.assertEqual(payload["markets"]["polymarket"][0]["title"], "美国会衰退吗？")

    def test_real_process_speaks_only_protocol_on_stdout(self) -> None:
        """``python -m digital_oracle mcp`` end to end, with tools that need no network."""
        messages = [
            request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                   "clientInfo": {"name": "test", "version": "0"}}, id=1),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            request("tools/list", id=2),
            request("tools/call", {"name": "oracle_list_topics", "arguments": {}}, id=3),
            request("tools/call", {"name": "oracle_list_providers", "arguments": {}}, id=4),
            request("tools/call", {"name": "oracle_history", "arguments": {}}, id=5),
        ]
        completed = subprocess.run(
            [sys.executable, "-m", "digital_oracle", "mcp"],
            input="".join(json.dumps(message) + "\n" for message in messages),
            capture_output=True, text=True, cwd=str(ROOT), timeout=60,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = {message["id"]: message for message in map(json.loads, completed.stdout.splitlines())}
        self.assertEqual(set(responses), {1, 2, 3, 4, 5})
        self.assertEqual(responses[1]["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(responses[1]["result"]["serverInfo"], {
            "name": "digital-oracle", "title": "Digital Oracle", "version": __version__})
        self.assertEqual(len(responses[2]["result"]["tools"]), 5)
        providers = json.loads(responses[4]["result"]["content"][0]["text"])
        self.assertEqual(len(providers["providers"]), 34)
        self.assertTrue(responses[5]["result"]["isError"])


# ── Streamable HTTP transport ────────────────────────────────────


class HttpServerCase(unittest.TestCase):
    """Starts the HTTP server on a free loopback port for each test."""

    config = ServerConfig(cache_ttl=0)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mcp = build(self.make_config())
        self.httpd = make_http_server(self.mcp, "127.0.0.1", 0)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def make_config(self) -> ServerConfig:
        return ServerConfig(cache_ttl=0)

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)

    def http(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None,
             ) -> tuple[int, dict[str, str], Any]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            sent = {"Accept": "application/json, text/event-stream", **(headers or {})}
            data = None
            if body is not None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
                sent.setdefault("Content-Type", "application/json")
            connection.request(method, path, body=data, headers=sent)
            response = connection.getresponse()
            raw = response.read()
            parsed = json.loads(raw) if raw else None
            return response.status, {key.lower(): value for key, value in response.getheaders()}, parsed
        finally:
            connection.close()

    def rpc(self, method: str, params: dict[str, Any] | None = None, *, id: Any = 1,
            headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], Any]:
        return self.http("POST", "/mcp", request(method, params, id=id), headers)


class HttpTransportTests(HttpServerCase):
    def test_initialize_list_and_call_over_post(self) -> None:
        status, headers, body = self.rpc("initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("application/json"))
        self.assertEqual(body["result"]["protocolVersion"], "2025-03-26")
        self.assertNotIn("mcp-session-id", headers, "the server is stateless")

        status, _, body = self.http("POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((status, body), (202, None), "a notification is accepted with no body")

        status, _, body = self.rpc("tools/list", id=2, headers={"MCP-Protocol-Version": "2025-03-26"})
        self.assertEqual(status, 200)
        self.assertEqual([tool["name"] for tool in body["result"]["tools"]], LIVE_TOOLS)

        status, _, body = self.rpc("tools/call", {"name": "oracle_snapshot", "arguments": {"topic": "gold"}}, id=3)
        self.assertEqual(status, 200)
        self.assertEqual(body["id"], 3)
        payload = json.loads(body["result"]["content"][0]["text"])
        self.assertEqual(len(payload["cards"]), 3)
        self.assertFalse(body["result"]["isError"])

    def test_health(self) -> None:
        status, headers, body = self.http("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["version"], __version__)
        self.assertEqual(body["transport"], "streamable-http")
        self.assertEqual(body["endpoint"], "/mcp")
        self.assertEqual(body["tools"], LIVE_TOOLS)
        self.assertEqual(body["providers"], 34)
        self.assertEqual(body["protocol_versions"], list(SUPPORTED_PROTOCOL_VERSIONS))
        self.assertEqual(body["history"], {"configured": False, "available": False, "age_seconds": None})
        self.assertEqual(body["calls_in_flight"], 0)
        self.assertIn("memory_mb", body)
        self.assertIsNone(body["rate_limit_per_hour"])
        self.assertEqual(headers["cache-control"], "no-store")

    def test_get_and_delete_on_the_endpoint_are_405(self) -> None:
        for method in ("GET", "DELETE"):
            with self.subTest(method=method):
                status, headers, _ = self.http(method, "/mcp")
                self.assertEqual(status, 405, "no SSE stream and no sessions on a stateless server")
                self.assertIn("POST", headers["allow"])

    def test_trailing_slash_root_and_unknown_paths(self) -> None:
        self.assertEqual(self.http("POST", "/mcp/", request("ping"))[0], 200)
        status, _, body = self.http("GET", "/")
        self.assertEqual((status, body["mcp_endpoint"]), (200, "/mcp"))
        self.assertEqual(self.http("GET", "/nope")[0], 404)
        self.assertEqual(self.http("POST", "/nope", request("ping"))[0], 404)

    def test_bad_bodies_are_rejected_with_json_rpc_errors(self) -> None:
        status, _, body = self.http("POST", "/mcp", b"{not json")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], mcp_server.PARSE_ERROR)
        self.assertIsNone(body["id"])
        # Refused on the declared length alone: the body is never read.
        status, headers, body = self.http("POST", "/mcp", b"{}", {
            "Content-Length": str(mcp_server.MAX_BODY_BYTES + 1)})
        self.assertEqual(status, 413)
        self.assertEqual(headers.get("connection"), "close")
        self.assertEqual(body["error"]["code"], mcp_server.INVALID_REQUEST)

    def test_protocol_version_header(self) -> None:
        for version in SUPPORTED_PROTOCOL_VERSIONS:
            self.assertEqual(self.rpc("ping", headers={"MCP-Protocol-Version": version})[0], 200)
        status, _, body = self.rpc("ping", headers={"MCP-Protocol-Version": "1999-01-01"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["data"]["supported"], list(SUPPORTED_PROTOCOL_VERSIONS))
        self.assertEqual(self.rpc("ping")[0], 200, "a missing header is fine")

    def test_batch_over_http(self) -> None:
        status, _, body = self.http("POST", "/mcp", [request("ping", id=1), request("tools/list", id=2)])
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in body], [1, 2])

    def test_json_rpc_errors_travel_as_http_200(self) -> None:
        status, _, body = self.rpc("no/such/method")
        self.assertEqual(status, 200)
        self.assertEqual(body["error"]["code"], mcp_server.METHOD_NOT_FOUND)

    def test_keep_alive_serves_several_requests_on_one_connection(self) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            for request_id in (1, 2, 3):
                connection.request("POST", "/mcp", body=json.dumps(request("ping", id=request_id)),
                                   headers={"Content-Type": "application/json"})
                response = connection.getresponse()
                self.assertEqual(json.loads(response.read())["id"], request_id)
        finally:
            connection.close()

    def test_concurrent_calls(self) -> None:
        results: list[int] = []

        def worker(index: int) -> None:
            status, _, body = self.rpc("tools/call", {"name": "oracle_list_topics", "arguments": {}}, id=index)
            if status == 200 and body["id"] == index:
                results.append(index)

        threads = [threading.Thread(target=worker, args=(index,)) for index in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        self.assertEqual(sorted(results), list(range(12)))

    def test_too_many_calls_in_flight_get_503(self) -> None:
        self.mcp._running = self.mcp.config.max_concurrent  # as if that many calls were in flight
        try:
            status, headers, body = self.rpc("tools/call", {"name": "oracle_list_topics", "arguments": {}})
        finally:
            self.mcp._running = 0
        self.assertEqual(status, 503)
        self.assertEqual(headers["retry-after"], "2")
        self.assertEqual(body["error"]["code"], mcp_server.SERVER_BUSY)
        self.assertEqual(self.rpc("tools/call", {"name": "oracle_list_topics", "arguments": {}})[0], 200)


class HttpAbuseTests(HttpServerCase):
    """Requests built to cost the server more than they cost the sender."""

    def make_config(self) -> ServerConfig:
        return ServerConfig(cache_ttl=0, rate_limit_per_hour=30, client_ip_header="X-Real-IP")

    def raw(self, data: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as connection:
            connection.sendall(data)
            connection.settimeout(5)
            chunks = []
            try:
                while chunk := connection.recv(65536):
                    chunks.append(chunk)
            except socket.timeout:
                self.fail("the server left the connection open")
        return b"".join(chunks)

    def test_a_batch_over_the_cap_is_refused_whole(self) -> None:
        batch = [request("tools/list", id=index) for index in range(mcp_server.MAX_BATCH + 1)]
        status, _, body = self.http("POST", "/mcp", batch)
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], mcp_server.INVALID_REQUEST)
        self.assertIn("at most 20", body["error"]["message"])
        status, _, body = self.http("POST", "/mcp", batch[:mcp_server.MAX_BATCH])
        self.assertEqual((status, len(body)), (200, 20))

    def test_every_message_of_a_batch_is_charged(self) -> None:
        """30 calls/hour gives 600 requests/hour: thirty batches of twenty use them up, not thirty of them."""
        batch = [request("ping", id=index) for index in range(20)]
        headers = {"X-Real-IP": "203.0.113.50"}
        statuses = [self.http("POST", "/mcp", batch, headers)[0] for _ in range(31)]
        self.assertEqual(statuses[:30], [200] * 30)
        self.assertEqual(statuses[30], 429)
        self.assertEqual(self.http("POST", "/mcp", request("ping"), {"X-Real-IP": "203.0.113.51"})[0], 200)

    def test_bodies_that_break_a_parser_get_400_and_the_server_keeps_serving(self) -> None:
        for body in (b"[" * 200_000, b'{"jsonrpc":"2.0","id":NaN,"method":"ping"}',
                     b'{"jsonrpc":"2.0","id":Infinity,"method":"ping"}', b"\xff\xfe"):
            with self.subTest(body=body[:24]):
                status, _, answer = self.http("POST", "/mcp", body)
                self.assertEqual(status, 400)
                self.assertEqual(answer["error"]["code"], mcp_server.PARSE_ERROR)
        self.assertEqual(self.rpc("ping")[0], 200)

    def test_an_id_that_cannot_be_echoed_as_json_is_refused(self) -> None:
        status, _, body = self.http("POST", "/mcp", b'{"jsonrpc":"2.0","id":1e999,"method":"ping"}')
        self.assertEqual(status, 200)
        self.assertEqual((body["id"], body["error"]["code"]), (None, mcp_server.INVALID_REQUEST))

    def test_a_lone_surrogate_comes_back_as_valid_json(self) -> None:
        status, _, body = self.http("POST", "/mcp", b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}')
        self.assertEqual(status, 200)
        self.assertEqual(body["id"], "\ud800")
        self.assertEqual(body["result"], {})

    def test_oversized_arguments_are_refused_before_the_tool_runs(self) -> None:
        status, _, body = self.rpc("tools/call", {"name": "oracle_signal", "arguments": {
            "provider": "finra", "action": "get_many", "params": {"tickers": ["SPY"] * 3000}}})
        self.assertEqual(status, 200)
        self.assertEqual(body["error"]["code"], mcp_server.INVALID_PARAMS)
        self.assertIn("arguments too large", body["error"]["message"])

    def test_a_refusal_before_the_body_is_read_closes_the_connection(self) -> None:
        """Otherwise the unread body would be parsed as a second request, under headers the sender chose."""
        smuggled = json.dumps(request("tools/call", {"name": "oracle_list_topics", "arguments": {}})).encode()
        inner = (b"POST /mcp HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nX-Real-IP: 198.51.100.66\r\n"
                 b"Content-Length: " + str(len(smuggled)).encode() + b"\r\n\r\n" + smuggled)
        for first_line, extra, expected in (
            (b"POST /nope HTTP/1.1", b"", b"404"),
            (b"POST /mcp HTTP/1.1", b"Origin: https://evil.example\r\n", b"403"),
            (b"POST /mcp HTTP/1.1", b"MCP-Protocol-Version: 1999-01-01\r\n", b"400"),
        ):
            with self.subTest(expected=expected):
                answer = self.raw(first_line + b"\r\nHost: x\r\n" + extra
                                  + b"Content-Length: " + str(len(inner)).encode() + b"\r\n\r\n" + inner)
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1, "exactly one response")
                self.assertTrue(answer.startswith(b"HTTP/1.1 " + expected))
                self.assertIn(b"connection: close", answer.lower())
        self.assertEqual(self.httpd.call_limiter.remaining("198.51.100.66"), 30, "the smuggled call never ran")

    def test_keep_alive_still_works_for_ordinary_requests(self) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            for index in range(3):
                connection.request("POST", "/mcp", body=json.dumps(request("ping", id=index)),
                                   headers={"Content-Type": "application/json"})
                response = connection.getresponse()
                self.assertEqual(json.loads(response.read())["id"], index)
                self.assertNotEqual((response.getheader("Connection") or "").lower(), "close")
        finally:
            connection.close()

    def test_the_proxy_header_is_read_from_its_last_line(self) -> None:
        """A client can send its own X-Real-IP line; the proxy's is the last one."""
        def tool(claimed: str) -> int:
            connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            try:
                body = json.dumps(request("tools/call", {"name": "oracle_list_topics", "arguments": {}}))
                connection.putrequest("POST", "/mcp")
                connection.putheader("Content-Type", "application/json")
                connection.putheader("Content-Length", str(len(body)))
                connection.putheader("X-Real-IP", claimed)
                connection.putheader("X-Real-IP", "203.0.113.77")
                connection.endheaders(body.encode())
                response = connection.getresponse()
                response.read()
                return response.status
            finally:
                connection.close()

        self.assertEqual([tool(f"10.0.0.{index}") for index in range(3)], [200, 200, 200])
        self.assertEqual(self.httpd.call_limiter.remaining("203.0.113.77"), 27)

    def test_an_ipv6_subscriber_is_one_client_not_two_to_the_sixty_fourth(self) -> None:
        for address in ("2001:db8:1:2::1", "2001:db8:1:2::2", "2001:db8:1:2:ffff:ffff:ffff:ffff"):
            status, _, _ = self.rpc("tools/call", {"name": "oracle_list_topics", "arguments": {}},
                                    headers={"X-Real-IP": address})
            self.assertEqual(status, 200)
        self.assertEqual(self.httpd.call_limiter.remaining(mcp_server.rate_key("2001:db8:1:2::9")), 27)
        self.assertEqual(self.httpd.call_limiter.remaining(mcp_server.rate_key("2001:db8:1:3::1")), 30)


class RateKeyTests(unittest.TestCase):
    def test_keys(self) -> None:
        for address, key in (
            ("203.0.113.7", "203.0.113.7"),
            (" 203.0.113.7 ", "203.0.113.7"),
            ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
            ("::ffff:203.0.113.7", "203.0.113.7"),
            ("not an address", "not an address"),
            ("x" * 200, "x" * 64),
        ):
            with self.subTest(address=address):
                self.assertEqual(mcp_server.rate_key(address), key)


class WireFormatTests(unittest.TestCase):
    def test_encoding_is_always_valid_json_and_utf8(self) -> None:
        data = mcp_server.encode_message({"a": float("nan"), "b": [float("inf"), 1.5], "c": "\ud800", "d": "金"})
        self.assertEqual(json.loads(data.decode("utf-8")), {"a": None, "b": [None, 1.5], "c": "\ud800", "d": "金"})
        self.assertIn("金".encode("utf-8"), data, "ordinary text is not escaped")

    def test_decoding_refuses_what_json_does_not_define(self) -> None:
        for data in (b"NaN", b"[Infinity]", b'{"a":-Infinity}', b"[" * 100_000, b"\xff", b""):
            with self.subTest(data=data[:16]):
                with self.assertRaises(ValueError):
                    mcp_server.decode_message(data)
        self.assertEqual(mcp_server.decode_message(b'{"a":[1,2.5,null]}'), {"a": [1, 2.5, None]})


class RunawayCallTests(unittest.TestCase):
    """A call that outlives its timeout still holds a thread: it has to keep counting."""

    def test_a_timed_out_call_occupies_its_slot_until_it_really_ends(self) -> None:
        release = threading.Event()

        class Slow:
            def search_events(self, text: str, *, limit: int = 10, include_closed: bool = False) -> Any:
                release.wait(10)
                return []

        server = build(ServerConfig(cache_ttl=0, tool_timeout=0.05, max_concurrent=1),
                       provider_factory=lambda entry: Slow())
        self.addCleanup(release.set)
        slow = {"provider": "polymarket", "action": "search_events", "params": {"text": "x"}}
        payload, is_error = call(server, "oracle_signal", slow)
        self.assertTrue(is_error)
        self.assertIn("did not finish within 0.05s", payload["error"])
        self.assertEqual(server.tools.stragglers, 1)
        with self.assertRaises(mcp_server._TooBusy):
            server.handle_message(request("tools/call", {"name": "oracle_list_topics", "arguments": {}}))
        self.assertIsNotNone(server.handle_message(request("tools/list")), "only tool calls wait for a slot")
        release.set()
        deadline = time.monotonic() + 5
        while server.tools.stragglers and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(server.tools.stragglers, 0)
        self.assertFalse(call(server, "oracle_list_topics")[1])

    def test_an_oversized_loop_argument_never_reaches_the_provider(self) -> None:
        reached: list[int] = []

        class Kalshi:
            def list_all_markets(self, query: Any = None, *, max_pages: int = 10) -> list[Any]:
                reached.append(max_pages)
                return []

        payload, is_error = call(build(provider_factory=lambda entry: Kalshi()), "oracle_signal", {
            "provider": "kalshi", "action": "list_all_markets", "params": {"max_pages": 10**9}})
        self.assertTrue(is_error)
        self.assertIn("ceiling of 20", payload["error"])
        self.assertEqual(reached, [])

    def test_an_error_inside_a_bounded_call_is_reported_as_itself(self) -> None:
        tools = build(ServerConfig(cache_ttl=0, tool_timeout=5)).tools

        def boom() -> None:
            raise KeyError("missing")

        with self.assertRaises(KeyError):
            tools._bounded("x", boom)
        self.assertEqual(tools._bounded("x", lambda: 7), 7)
        self.assertEqual(tools.stragglers, 0)


class HttpCorsTests(HttpServerCase):
    def test_native_clients_send_no_origin_and_always_pass(self) -> None:
        status, headers, _ = self.rpc("ping")
        self.assertEqual(status, 200)
        self.assertNotIn("access-control-allow-origin", headers)

    def test_loopback_pages_are_allowed_by_default(self) -> None:
        for origin in ("http://localhost:6274", "http://127.0.0.1:3000", "http://[::1]:5173"):
            with self.subTest(origin=origin):
                status, headers, _ = self.rpc("ping", headers={"Origin": origin})
                self.assertEqual(status, 200)
                self.assertEqual(headers["access-control-allow-origin"], origin)
                self.assertEqual(headers["vary"], "Origin")

    def test_a_remote_page_is_refused_by_default(self) -> None:
        """DNS rebinding: a website must not reach a local server just because it resolves to loopback."""
        for origin in ("https://evil.example", "http://localhost.evil.example", "null"):
            with self.subTest(origin=origin):
                status, headers, body = self.rpc("tools/call", {"name": "oracle_list_topics", "arguments": {}},
                                                 headers={"Origin": origin})
                self.assertEqual(status, 403)
                self.assertNotIn("access-control-allow-origin", headers)
                self.assertIn("--allow-origin", body["hint"])
        self.assertEqual(self.http("OPTIONS", "/mcp", headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.http("GET", "/health", headers={"Origin": "https://evil.example"})[0], 403)

    def test_preflight(self) -> None:
        status, headers, body = self.http("OPTIONS", "/mcp", headers={
            "Origin": "http://localhost:6274", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type, mcp-protocol-version",
        })
        self.assertEqual((status, body), (204, None))
        self.assertIn("POST", headers["access-control-allow-methods"])
        allowed = headers["access-control-allow-headers"].lower()
        for name in ("content-type", "accept", "mcp-protocol-version", "mcp-session-id", "authorization"):
            self.assertIn(name, allowed)
        self.assertEqual(headers["access-control-max-age"], "86400")

    def test_origin_rules(self) -> None:
        self.assertTrue(origin_allowed(None, ()))
        self.assertTrue(origin_allowed("", ()))
        self.assertTrue(origin_allowed("http://localhost:1", ()))
        self.assertFalse(origin_allowed("https://claude.ai", ()))
        self.assertTrue(origin_allowed("https://claude.ai", ("*",)))
        self.assertTrue(origin_allowed("https://Claude.ai/", ("https://claude.ai",)))
        self.assertFalse(origin_allowed("https://evil.example", ("https://claude.ai",)))
        self.assertFalse(origin_allowed("http://localhost:1", ("https://claude.ai",)),
                         "an explicit list replaces the loopback default")


class HttpOpenCorsTests(HttpServerCase):
    def make_config(self) -> ServerConfig:
        return ServerConfig(cache_ttl=0, allow_origins=("*",))

    def test_a_public_endpoint_answers_any_origin(self) -> None:
        status, headers, _ = self.rpc("ping", headers={"Origin": "https://app.example"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["access-control-allow-origin"], "*")
        status, headers, _ = self.http("OPTIONS", "/mcp", headers={"Origin": "https://app.example"})
        self.assertEqual(status, 204)
        self.assertEqual(headers["access-control-allow-origin"], "*")


class HttpRateLimitTests(HttpServerCase):
    def make_config(self) -> ServerConfig:
        return ServerConfig(cache_ttl=0, rate_limit_per_hour=2, client_ip_header="X-Real-IP",
                            usage_log=os.path.join(self.tmp.name, "usage.jsonl"))

    def tool(self, address: str | None = None, *, id: Any = 1) -> tuple[int, dict[str, str], Any]:
        headers = {"X-Real-IP": address} if address else {}
        return self.rpc("tools/call", {"name": "oracle_list_topics", "arguments": {}}, id=id, headers=headers)

    def test_the_third_call_in_an_hour_is_429(self) -> None:
        first, second = self.tool("203.0.113.7"), self.tool("203.0.113.7")
        self.assertEqual((first[0], second[0]), (200, 200))
        self.assertEqual(first[1]["x-ratelimit-limit"], "2")
        self.assertEqual((first[1]["x-ratelimit-remaining"], second[1]["x-ratelimit-remaining"]), ("1", "0"))
        status, headers, body = self.tool("203.0.113.7", id=9)
        self.assertEqual(status, 429)
        self.assertGreater(int(headers["retry-after"]), 3000)
        self.assertEqual(body["id"], 9)
        self.assertEqual(body["error"]["code"], mcp_server.RATE_LIMITED)
        self.assertEqual(body["error"]["data"]["limit_per_hour"], 2)
        self.assertIn("2 tool calls per hour", body["error"]["message"])

    def test_each_address_has_its_own_budget(self) -> None:
        for _ in range(2):
            self.assertEqual(self.tool("203.0.113.7")[0], 200)
        self.assertEqual(self.tool("203.0.113.7")[0], 429)
        self.assertEqual(self.tool("198.51.100.9")[0], 200)
        self.assertEqual(self.tool()[0], 200, "without the header the socket address is used")

    def test_the_handshake_is_not_charged(self) -> None:
        for _ in range(10):
            self.assertEqual(self.rpc("initialize", {"protocolVersion": "2025-03-26"},
                                      headers={"X-Real-IP": "203.0.113.7"})[0], 200)
            self.assertEqual(self.rpc("tools/list", headers={"X-Real-IP": "203.0.113.7"})[0], 200)
        self.assertEqual(self.tool("203.0.113.7")[0], 200)
        self.assertEqual(self.http("GET", "/health")[2]["rate_limit_per_hour"], 2)

    def test_a_batch_costs_one_per_tool_call(self) -> None:
        batch = [request("tools/call", {"name": "oracle_list_topics", "arguments": {}}, id=index) for index in range(3)]
        status, _, body = self.http("POST", "/mcp", batch, {"X-Real-IP": "203.0.113.7"})
        self.assertEqual(status, 429, "three calls do not fit a budget of two")
        self.assertEqual(self.tool("203.0.113.7")[0], 200, "the refused batch was not charged")

    def test_the_forwarded_chain_is_read_from_its_trusted_end(self) -> None:
        self.mcp.config.client_ip_header = "X-Forwarded-For"
        spoofed = lambda claim: self.rpc(  # noqa: E731
            "tools/call", {"name": "oracle_list_topics", "arguments": {}},
            headers={"X-Forwarded-For": f"{claim}, 203.0.113.7"})
        self.assertEqual([spoofed("1.1.1.1")[0], spoofed("2.2.2.2")[0], spoofed("3.3.3.3")[0]], [200, 200, 429],
                         "changing the client-supplied hop does not buy a new budget")

    def test_usage_log_records_hashes_for_http_clients(self) -> None:
        self.tool("203.0.113.7")
        self.tool("198.51.100.9")
        raw = Path(self.mcp.config.usage_log).read_text()
        self.assertNotIn("203.0.113.7", raw)
        self.assertNotIn("198.51.100.9", raw)
        records = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual(len(records), 2)
        self.assertEqual({tuple(record) for record in records},
                         {("ts", "tool", "args_summary", "ok", "duration_ms", "ip_hash")})
        self.assertNotEqual(records[0]["ip_hash"], records[1]["ip_hash"])


class HttpHistoryTests(HttpServerCase):
    def make_config(self) -> ServerConfig:
        path = os.path.join(self.tmp.name, "prices.sqlite")
        make_history_db(path)
        return ServerConfig(cache_ttl=0, history_db=path)

    def test_history_is_exposed_and_queryable_over_http(self) -> None:
        history = self.http("GET", "/health")[2]["history"]
        self.assertEqual((history["configured"], history["available"]), (True, True))
        self.assertLess(history["age_seconds"], 3600)
        tools = self.rpc("tools/list")[2]["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools][-1], "oracle_history")
        _, _, body = self.rpc("tools/call", {"name": "oracle_history", "arguments": {
            "action": "series", "metric_id": "fred_t10y2y", "days": 7}})
        payload = json.loads(body["result"]["content"][0]["text"])
        self.assertFalse(body["result"]["isError"])
        self.assertEqual(payload["points_total"], 8)
        self.assertEqual(payload["unit"], "pp")

    def test_the_database_is_opened_read_only(self) -> None:
        from digital_oracle.history import HistoryStore

        connection = HistoryStore(self.mcp.config.history_db)._connect()
        try:
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("DELETE FROM runs")
        finally:
            connection.close()


# ── command line ─────────────────────────────────────────────────


class CliTests(unittest.TestCase):
    def test_mcp_subcommand_defaults_to_stdio(self) -> None:
        args = cli.build_parser().parse_args(["mcp"])
        self.assertEqual(args.transport, "stdio")
        config = mcp_server.config_from_args(args)
        self.assertEqual(config.rate_limit_per_hour, 0)
        self.assertIsNone(config.history_db)
        self.assertTrue(config.allow_web_fetch, "a local agent may fetch pages")
        self.assertEqual(config.allow_origins, ())

    def test_the_hosted_command_line_parses(self) -> None:
        args = cli.build_parser().parse_args([
            "mcp", "--transport", "http", "--host", "127.0.0.1", "--port", "8010",
            "--history-db", "/var/lib/oracle-history/prices.sqlite", "--rate-limit-per-hour", "60",
            "--usage-log", "/var/log/oracle-mcp-usage.jsonl", "--allow-origin", "*",
            "--client-ip-header", "X-Real-IP",
        ])
        config = mcp_server.config_from_args(args)
        self.assertEqual((args.host, args.port), ("127.0.0.1", 8010))
        self.assertEqual(config.transport, "http")
        self.assertEqual(config.history_db, "/var/lib/oracle-history/prices.sqlite")
        self.assertEqual(config.rate_limit_per_hour, 60)
        self.assertEqual(config.usage_log, "/var/log/oracle-mcp-usage.jsonl")
        self.assertEqual(config.allow_origins, ("*",))
        self.assertEqual(config.client_ip_header, "X-Real-IP")
        self.assertFalse(config.allow_web_fetch, "a public server does not fetch caller-supplied URLs")

    def test_help_lists_the_subcommand(self) -> None:
        self.assertIn("mcp", cli.build_parser().format_help())

    def test_importing_the_server_pulls_in_no_third_party_package(self) -> None:
        code = (
            "import sys; import digital_oracle.mcp_server; "
            "stdlib = sys.stdlib_module_names; "
            "extra = sorted({name.split('.')[0] for name in sys.modules} - set(stdlib) - {'digital_oracle'}); "
            "print(','.join(name for name in extra if not name.startswith('_')))"
        )
        completed = subprocess.run([sys.executable, "-S", "-c", code], capture_output=True, text=True,
                                   cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "", "the MCP server must run on the standard library alone")


if __name__ == "__main__":
    unittest.main()

"""A Model Context Protocol server for Digital Oracle, in the standard library.

    digital-oracle mcp                                   stdio, for a local agent
    digital-oracle mcp --transport http --port 8010      Streamable HTTP: POST /mcp, GET /health

No SDK and no third-party package: MCP is JSON-RPC 2.0, and this module speaks
it directly with ``json``, ``sys``, ``http.server`` and ``threading``. Protocol
revisions ``2024-11-05``, ``2025-03-26`` and ``2025-06-18`` are accepted.

Six tools, each answering in compact JSON that starts with a ``summary_line``:

* ``oracle_list_topics``         the nine preset topic snapshots and what each covers
* ``oracle_snapshot``            one topic's full cross-market deck, gathered in parallel
* ``oracle_list_providers``      the thirty-four keyless sources and how to call them
* ``oracle_signal``              one provider method or signal factory, by name
* ``oracle_search_predictions``  Polymarket, Kalshi and Manifold odds side by side
* ``oracle_history``             price history from a SQLite store, when one is mounted

The HTTP transport is stateless (no session id, plain JSON responses, no SSE
stream), which is what lets it sit behind any reverse proxy. It adds what a
public endpoint needs: CORS with origin validation, a per-address hourly limit
on tool calls, and an optional usage log that never records an address.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import ipaddress
import json
import math
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, BinaryIO, Callable, Mapping, Sequence

from . import catalog
from ._version import __version__
from .cards import FALLING, RISING, SignalCard
from .catalog import CatalogError
from .history import HistoryError, HistoryStore
from .providers.base import MissingDependencyError
from .signals import SignalSources

__all__ = [
    "LATEST_PROTOCOL_VERSION",
    "OracleMcpServer",
    "OracleTools",
    "RateLimiter",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "ServerConfig",
    "UsageLog",
    "add_arguments",
    "divergence_hints",
    "make_http_server",
    "run",
    "serve_http",
    "serve_stdio",
    "tool_names",
]

SERVER_NAME = "digital-oracle"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[-1]
#: What an HTTP request without an ``MCP-Protocol-Version`` header is taken to speak.
DEFAULT_HTTP_PROTOCOL_VERSION = "2025-03-26"

MCP_PATH = "/mcp"
HEALTH_PATH = "/health"
MAX_BODY_BYTES = 1_048_576
#: A tool answer larger than this is re-rendered with shorter lists.
MAX_RESULT_CHARS = 48_000
#: Most messages in one JSON-RPC batch. (Revision 2025-06-18 dropped batching; older clients may still send one.)
MAX_BATCH = 20
#: Largest ``arguments`` object of a tools/call, serialized. Real calls are a few hundred characters.
MAX_ARGUMENT_CHARS = 8_000

# JSON-RPC 2.0 error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
#: Implementation-defined server error: the hourly tool-call budget is spent.
RATE_LIMITED = -32029
#: Implementation-defined server error: too many tool calls in flight.
SERVER_BUSY = -32030

INSTRUCTIONS = (
    "Digital Oracle reads market prices instead of news: 34 keyless sources "
    "(prediction markets, rates, credit, volatility, positioning, crypto leverage, "
    "compute, energy, freight, gold, rent). Start with oracle_snapshot(topic) when a "
    "preset topic fits (oracle_list_topics lists them); use oracle_signal for one "
    "source and oracle_search_predictions to compare event odds across venues. "
    "Every number carries its data date. [STALE] marks a reading older than its "
    "source normally publishes; 'trend n/a' means there is no history to call a "
    "direction from; anything under 'unavailable' could not be fetched and must be "
    "reported as missing, never estimated."
)


# ── configuration ────────────────────────────────────────────────


@dataclass
class ServerConfig:
    transport: str = "stdio"
    #: SQLite history store; ``oracle_history`` is listed only while the file exists.
    history_db: str | None = None
    #: Tool calls per client address per hour over HTTP. ``0`` = unlimited.
    rate_limit_per_hour: int = 0
    #: JSON Lines file, one record per tool call. ``None`` = no log.
    usage_log: str | None = None
    #: Browser origins allowed over HTTP. Empty = loopback pages only; ``("*",)`` = any.
    allow_origins: tuple[str, ...] = ()
    #: Header a trusted reverse proxy sets to the client address (``X-Real-IP`` …).
    client_ip_header: str | None = None
    #: Seconds an identical live call is answered from memory. ``0`` = never.
    cache_ttl: float = 60.0
    #: Wall-clock cap for one tool call.
    tool_timeout: float = 60.0
    #: ``web.fetch_page`` fetches a caller-supplied URL: off by default over HTTP.
    allow_web_fetch: bool = True
    #: Tool calls running at once over HTTP before new ones get 503.
    max_concurrent: int = 16
    verbose: bool = False


# ── wire format ──────────────────────────────────────────────────


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def decode_message(data: bytes) -> Any:
    """Bytes → JSON. Raises ``ValueError`` for anything that is not strict JSON.

    ``NaN`` and ``Infinity`` are refused (they could not be echoed back as
    valid JSON), and so is nesting deep enough to exhaust the parser.
    """
    try:
        return json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except RecursionError as exc:
        raise ValueError("nesting too deep") from exc


def _finite(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): _finite(inner) for key, inner in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(inner) for inner in value]
    return value


def encode_message(message: Any) -> bytes:
    """JSON → bytes that are always valid JSON and valid UTF-8.

    A non-finite float becomes ``null``; a lone surrogate (which JSON can carry
    and UTF-8 cannot) is written as its ``\\uXXXX`` escape.
    """
    try:
        text = json.dumps(message, ensure_ascii=False, separators=(",", ":"), default=str, allow_nan=False)
    except ValueError:
        text = json.dumps(_finite(message), ensure_ascii=False, separators=(",", ":"), default=str)
    return text.encode("utf-8", "backslashreplace")


def rate_key(address: str) -> str:
    """The key an address is budgeted under: itself for IPv4, its /64 for IPv6.

    One subscriber is typically handed a whole IPv6 /64, so counting single
    addresses there would give them an unlimited budget.
    """
    try:
        parsed = ipaddress.ip_address(address.strip())
    except ValueError:
        return address[:64]
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network(f"{parsed}/64", strict=False).network_address) + "/64"
    return str(parsed)


# ── rate limiting and the usage log ──────────────────────────────


class RateLimiter:
    """A sliding one-hour window per key. ``limit <= 0`` allows everything."""

    def __init__(self, limit: int, *, window_seconds: float = 3600.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = int(limit)
        self.window = float(window_seconds)
        self._clock = clock
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._next_prune = 0.0

    def allow(self, key: str, cost: int = 1) -> tuple[bool, int]:
        """``(allowed, retry_after_seconds)``; an allowed call is counted."""
        if self.limit <= 0 or cost <= 0:
            return True, 0
        now = self._clock()
        with self._lock:
            events = self._events.setdefault(key, deque())
            while events and events[0] <= now - self.window:
                events.popleft()
            if len(events) + cost > self.limit:
                oldest = events[0] if events else now
                return False, max(1, int(oldest + self.window - now) + 1)
            events.extend([now] * cost)
            if len(self._events) > 10_000 and now >= self._next_prune:
                # At most once a minute: with that many live clients a sweep per call would be the cost.
                self._next_prune = now + 60.0
                self._prune(now)
            return True, 0

    def remaining(self, key: str) -> int | None:
        if self.limit <= 0:
            return None
        now = self._clock()
        with self._lock:
            events = self._events.get(key, ())
            return max(0, self.limit - sum(1 for stamp in events if stamp > now - self.window))

    def _prune(self, now: float) -> None:
        """Caller holds the lock. Drops keys with nothing left in the window."""
        for key in [key for key, events in self._events.items() if not events or events[-1] <= now - self.window]:
            del self._events[key]


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_LONG_NUMBER = re.compile(r"\d[\d\s-]{6,}\d")
_LONG_TOKEN = re.compile(r"\S{32,}")
#: Credentials people paste by accident, recognisable by their prefix.
_KEY_SHAPED = re.compile(
    r"\b(?:sk|pk|rk)[-_][\w-]{8,}|\bgh[pousr]_\w{8,}|\bxox[abprs]-[\w-]{8,}|\bAKIA[0-9A-Z]{12,}|\bBearer\s+\S+",
    re.IGNORECASE,
)


def redact(text: str, *, limit: int = 80) -> str:
    """Free text made safe to log: no addresses, long numbers or key-shaped tokens."""
    cleaned = " ".join(str(text).split())
    cleaned = _EMAIL.sub("<email>", cleaned)
    cleaned = _KEY_SHAPED.sub("<token>", cleaned)
    cleaned = _LONG_TOKEN.sub("<token>", cleaned)
    cleaned = _LONG_NUMBER.sub("<number>", cleaned)
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def summarize_arguments(arguments: Mapping[str, Any]) -> str:
    """What a call asked for, without its content: names of choices, never payloads."""
    parts: list[str] = []
    for key in ("topic", "provider", "action", "metric_id", "market_id", "detail"):
        value = arguments.get(key)
        if isinstance(value, str) and value:
            parts.append(f"{key}={redact(value, limit=48)}")
    for key in ("days", "limit", "max_items"):
        value = arguments.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            parts.append(f"{key}={value:g}" if abs(value) < 1e12 else f"{key}=out-of-range")
    query = arguments.get("query")
    if isinstance(query, str) and query:
        parts.append(f'query="{redact(query)}"')
    params = arguments.get("params")
    if isinstance(params, Mapping) and params:
        # Keys only: a parameter value can be a URL or free text.
        parts.append("params=" + ",".join(sorted(redact(str(key), limit=24) for key in params)[:12]))
    return " ".join(parts)


class UsageLog:
    """Append-only JSON Lines usage record.

    One line per tool call: ``{ts, tool, args_summary, ok, duration_ms, ip_hash}``.
    The client address is never written. ``ip_hash`` is a salted SHA-256
    prefix: the salt is random per process unless ``ORACLE_MCP_LOG_SALT`` is
    set, so by default a hash cannot be linked across restarts or reversed by
    enumerating the IPv4 space.
    """

    def __init__(self, path: str, *, salt: str | None = None) -> None:
        self.path = path
        self._salt = salt or os.environ.get("ORACLE_MCP_LOG_SALT") or secrets.token_hex(16)
        self._lock = threading.Lock()

    def ip_hash(self, address: str | None) -> str | None:
        if not address:
            return None
        return hashlib.sha256(f"{self._salt}:{address}".encode("utf-8", "backslashreplace")).hexdigest()[:16]

    def record(self, *, tool: str, arguments: Mapping[str, Any], ok: bool,
               duration_ms: float, address: str | None) -> None:
        # Nothing here may fail the caller's request or let a call go unrecorded:
        # not a full disk, and not an argument crafted to break the summary.
        try:
            try:
                summary = summarize_arguments(arguments)
            except Exception:  # noqa: BLE001
                summary = "unsummarizable"
            entry = {
                "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "tool": redact(tool, limit=48),
                "args_summary": summary,
                "ok": bool(ok),
                "duration_ms": int(round(duration_ms)),
                "ip_hash": self.ip_hash(address),
            }
            line = encode_message(entry) + b"\n"
            with self._lock, open(self.path, "ab") as handle:
                handle.write(line)
        except Exception as exc:  # noqa: BLE001
            print(f"digital-oracle mcp: cannot write the usage log: {_error_text(exc)}", file=sys.stderr)


# ── divergence hints ─────────────────────────────────────────────

#: (card a, card b, how the pair normally moves, reading when a rises against the
#: relationship, reading when a falls against it).
_DIVERGENCE_CHECKS: tuple[tuple[str, str, str, str, str], ...] = (
    ("yahoo_gcf", "real_yield_10y", "opposite",
     "gold rising with real yields is a buyer who ignores carry: central banks, or fear",
     "gold is falling despite a lower real yield, its usual tailwind: something other than rates is "
     "selling it; check positioning and the dollar"),
    ("cboe_vix", "hy_oas", "together",
     "vol up with calm credit is a positioning scare, not a credit event",
     "credit widening under a falling VIX is complacency: trust credit"),
    ("yahoo_gspc", "hyg_ief", "together",
     "equities rising while the credit proxy weakens: credit usually leads equities",
     "equities falling with firm credit: an equity or positioning move, not a credit event"),
    ("yahoo_btc_usd", "stablecoin_supply", "together",
     "a rally without net stablecoin mint is leverage, and fragile",
     "stablecoins are being minted into a falling price: cash arriving that is not deployed yet"),
    ("yahoo_fxi", "china_cgb_10y", "together",
     "China equities rising while the bond market prices weaker growth: locals and foreigners are "
     "pricing different risks",
     "China equities falling while yields rise: locals and foreigners are pricing different risks"),
    ("yahoo_ura", "real_uranium", "together",
     "miners rising without the metal is a narrative bid",
     "the metal is firm while the miners sell: equity risk-off, not a uranium story"),
)


def divergence_hints(cards: Sequence[SignalCard]) -> list[str]:
    """Pairs of cards moving against their usual relationship, from the cards' own directions.

    Deterministic and deliberately narrow: a pair is reported only when both
    cards are fresh and both have a direction outside the noise band. It
    points at a gap; whether the two markets price the same thing is for the
    reader to check.
    """
    by_id = {card.id: card for card in cards}
    hints: list[str] = []
    for first, second, normal, a_rising, a_falling in _DIVERGENCE_CHECKS:
        a, b = by_id.get(first), by_id.get(second)
        if a is None or b is None or a.stale or b.stale:
            continue
        if a.direction not in (RISING, FALLING) or b.direction not in (RISING, FALLING):
            continue
        together = a.direction == b.direction
        if together == (normal == "together"):
            continue
        meaning = a_rising if a.direction == RISING else a_falling
        hints.append(
            f"{a.title} {a.direction} while {b.title} {b.direction} "
            f"(they usually move {normal}): {meaning}."
        )
    return hints


# ── tools ────────────────────────────────────────────────────────


class ToolError(Exception):
    """A call that failed in a way the model can act on. Rendered with ``isError``."""

    def __init__(self, message: str, *, hint: str = "", extra: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.hint = hint
        self.extra = dict(extra or {})


def _text(arguments: Mapping[str, Any], key: str, *, required: bool = False, default: str = "") -> str:
    value = arguments.get(key)
    if value is None or value == "":
        if required:
            raise ToolError(f"{key} is required")
        return default
    if not isinstance(value, str):
        raise ToolError(f"{key} must be a string")
    return value.strip()


def _number(arguments: Mapping[str, Any], key: str, default: float, *, low: float, high: float) -> float:
    value = arguments.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolError(f"{key} must be a number")
    if value != value:  # NaN
        raise ToolError(f"{key} must be a number")
    return float(max(low, min(high, value)))  # clamp first: float() of a huge int overflows


def _error_text(exc: BaseException) -> str:
    text = " ".join(f"{type(exc).__name__}: {exc}".split())
    return text if len(text) <= 300 else text[:299] + "…"


_SCHEMA_EMPTY: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}

_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True}


class OracleTools:
    """The six tools. Every live dependency is an attribute, so tests replace them."""

    def __init__(self, config: ServerConfig | None = None) -> None:
        self.config = config or ServerConfig()
        self.history = HistoryStore(self.config.history_db) if self.config.history_db else None
        # Replaceable seams (tests inject fakes; nothing here touches the network at import).
        self.snapshot_fn: Callable[..., Any] | None = None
        self.sources_factory: Callable[[], SignalSources] = SignalSources
        self.provider_factory: Callable[[catalog.ProviderEntry], Any] | None = None
        self.search_fn: Callable[..., Any] | None = None
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._cache_lock = threading.Lock()
        #: Builds under way, by cache key: identical calls wait for the first one's answer.
        self._inflight: dict[str, concurrent.futures.Future[dict[str, Any]]] = {}
        self._stragglers = 0
        self._straggler_lock = threading.Lock()

    # ── catalogue of tools ───────────────────────────────────────

    @property
    def history_enabled(self) -> bool:
        return self.history is not None and self.history.available

    def definitions(self) -> list[dict[str, Any]]:
        from .snapshots import list_topics

        topic_ids = [topic.id for topic in list_topics()]
        provider_ids = [entry.id for entry in catalog.PROVIDERS]
        tools: list[dict[str, Any]] = [
            {
                "name": "oracle_list_topics",
                "title": "List topic snapshots",
                "description": "List the preset topic snapshots (recession, fed_rates, gold, btc_crypto, "
                               "ai_bubble, china_macro, us_equities, geopolitics, energy_shipping) with the "
                               "question each answers and the signals it gathers. No network call.",
                "inputSchema": _SCHEMA_EMPTY,
            },
            {
                "name": "oracle_snapshot",
                "title": "Topic snapshot",
                "description": "Gather one topic's cross-market signals live, in parallel, and return "
                               "deterministic signal cards: value, data date, 7d/30d change, direction, "
                               "staleness. Includes derived cross-market cards, divergence hints and the "
                               "signals that could not be fetched. Takes 5-40 s.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "topic": {
                            "type": "string",
                            "description": "Topic id or alias (btc, ai-bubble, china, fed, oil …). Ids: "
                                           + ", ".join(topic_ids),
                        },
                        "detail": {
                            "type": "string", "enum": ["lines", "full"], "default": "lines",
                            "description": "lines: one summary line per card (default, smallest). "
                                           "full: each card as an object with its numbers.",
                        },
                    },
                    "required": ["topic"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "oracle_list_providers",
                "title": "List data sources",
                "description": "List the 34 keyless data sources with what each reads, whether it is "
                               "callable here, and its actions. Pass provider for one source's actions "
                               "with their parameters. No network call.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "provider": {
                            "type": "string",
                            "description": "Optional provider id for full parameter detail, e.g. kalshi.",
                        },
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "oracle_signal",
                "title": "Call one data source",
                "description": "Call one provider method or signal factory. Actions ending in _signal "
                               "return ready signal cards; other actions return the provider's data, "
                               "compacted. Example: provider=fred, action=fred_signal, "
                               "params={\"series_id\":\"T10Y2Y\"}. Use oracle_list_providers(provider) "
                               "for the actions and parameters.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "provider": {"type": "string", "description": "One of: " + ", ".join(provider_ids)},
                        "action": {
                            "type": "string",
                            "description": "Method or signal factory name. Optional when the provider has "
                                           "a default signal that needs no arguments.",
                        },
                        "params": {
                            "type": "object",
                            "description": "Arguments of the action, flat. Query-object fields go here "
                                           "directly, e.g. {\"series_ticker\":\"KXFED\",\"limit\":5}.",
                            "additionalProperties": True,
                        },
                        "max_items": {
                            "type": "integer", "minimum": 1, "maximum": 500, "default": 30,
                            "description": "Longest list returned; dated series keep their newest rows.",
                        },
                    },
                    "required": ["provider"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "oracle_search_predictions",
                "title": "Compare prediction markets",
                "description": "Search Polymarket and Kalshi (real money) and Manifold (play money) in "
                               "parallel for contracts matching a query and return their odds side by "
                               "side. The top matches may not be the same question: compare titles, "
                               "deadlines and rules before reading a gap.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Keywords, e.g. 'US recession 2027'."},
                        "limit": {
                            "type": "integer", "minimum": 1, "maximum": 20, "default": 5,
                            "description": "Matches per venue.",
                        },
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
        ]
        if self.history_enabled:
            tools.append(
                {
                    "name": "oracle_history",
                    "title": "Price history",
                    "description": "Query the recorded price history. action=status: tables and time "
                                   "span. metrics: the metric ids tracked. series: one metric_id over "
                                   "the last days. books: prediction markets tracked, or one market_id "
                                   "over the last days.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "action": {
                                "type": "string", "enum": ["status", "metrics", "series", "books"],
                                "default": "status",
                            },
                            "metric_id": {"type": "string", "description": "For series; for metrics, a substring filter "
                                                                         "on id, label, category and source."},
                            "market_id": {"type": "string", "description": "For books: one market's rows."},
                            "days": {"type": "number", "minimum": 0.01, "maximum": 3650, "default": 30},
                            "limit": {
                                "type": "integer", "minimum": 2, "maximum": 2000, "default": 200,
                                "description": "Most points or rows returned (evenly thinned).",
                            },
                        },
                        "additionalProperties": False,
                    },
                }
            )
        for tool in tools:
            tool["annotations"] = dict(_READ_ONLY, title=tool["title"])
        return tools

    # ── dispatch ─────────────────────────────────────────────────

    def knows(self, name: str) -> bool:
        return name in _TOOL_NAMES

    def call(self, name: str, arguments: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
        """Run a tool. Returns ``(payload, is_error)``; never raises for a tool-level failure."""
        handler = getattr(self, f"_tool_{name.removeprefix('oracle_')}", None)
        try:
            if handler is None or not self.knows(name):
                raise ToolError(f"unknown tool {name!r}", hint="tools: " + ", ".join(tool_names()))
            return handler(arguments), False
        except ToolError as exc:
            payload: dict[str, Any] = {"summary_line": f"Error: {exc}", "error": str(exc)}
            if exc.hint:
                payload["hint"] = exc.hint
            payload.update(exc.extra)
            return payload, True
        except (CatalogError, HistoryError) as exc:
            payload = {"summary_line": f"Error: {exc}", "error": str(exc)}
            if exc.hint:
                payload["hint"] = exc.hint
            return payload, True
        except MissingDependencyError as exc:
            hint = exc.install_hint or "pip install yfinance"
            return {
                "summary_line": f"Unavailable here: the optional package {exc.package or 'yfinance'} is not installed.",
                "error": " ".join(str(exc).split()),
                "hint": f"{hint} in the server's environment (with uvx: add --with {exc.package or 'yfinance'}). "
                        "Every other provider works without it.",
            }, True
        except Exception as exc:  # noqa: BLE001 — an upstream failure is an answer, not a crash
            return {
                "summary_line": f"Unavailable: {_error_text(exc)}",
                "error": _error_text(exc),
                "hint": "the source did not answer; report it as unavailable, do not estimate it",
            }, True

    def _bounded(self, label: str, fn: Callable[[], Any], *, extra: float = 0.0) -> Any:
        """Run ``fn`` with the tool's wall-clock cap.

        Python cannot stop a thread, so a call that outlives the cap keeps
        running after its caller has been answered. It is counted in
        :attr:`stragglers` until it really ends, and the server counts those
        against ``--max-concurrent``: abandoned work cannot pile up unseen.
        """
        timeout = self.config.tool_timeout + extra
        if timeout <= 0:
            return fn()
        box: dict[str, Any] = {}
        state = {"done": False, "abandoned": False}

        def work() -> None:
            try:
                box["result"] = fn()
            except BaseException as exc:  # noqa: BLE001 — handed to the caller below
                box["error"] = exc
            finally:
                with self._straggler_lock:
                    state["done"] = True
                    if state["abandoned"]:
                        self._stragglers -= 1

        worker = threading.Thread(target=work, name=f"digital-oracle-{label}", daemon=True)
        worker.start()
        worker.join(timeout)
        with self._straggler_lock:
            if not state["done"]:
                state["abandoned"] = True
                self._stragglers += 1
        if state["abandoned"]:
            raise ToolError(
                f"{label} did not finish within {timeout:g}s",
                hint="the upstream is slow; retry, or ask for less",
            )
        if "error" in box:
            raise box["error"]
        return box["result"]

    @property
    def stragglers(self) -> int:
        """Timed-out calls whose worker thread is still running."""
        with self._straggler_lock:
            return self._stragglers

    def _cached(self, key: Sequence[Any], build: Callable[[], dict[str, Any]],
                *, keep: Callable[[dict[str, Any]], bool] = lambda payload: True) -> dict[str, Any]:
        ttl = self.config.cache_ttl
        if ttl <= 0:
            return build()
        token = hashlib.sha256(
            json.dumps(key, sort_keys=True, default=str).encode("utf-8", "backslashreplace")
        ).hexdigest()
        now = time.monotonic()
        with self._cache_lock:
            entry = self._cache.get(token)
            if entry is not None and entry[0] > now:
                return dict(entry[1], cache_age_seconds=int(now - (entry[0] - ttl)))
            pending = self._inflight.get(token)
            if pending is None:
                mine: concurrent.futures.Future[dict[str, Any]] = concurrent.futures.Future()
                self._inflight[token] = mine
        if pending is not None:
            # The first caller's build is bounded by the tool timeout, so this wait ends.
            return dict(pending.result(), cache_age_seconds=0)
        try:
            payload = build()
            self._remember(token, ttl, payload, keep)
        except BaseException as exc:
            mine.set_exception(exc)
            raise
        else:
            mine.set_result(payload)
        finally:
            with self._cache_lock:
                self._inflight.pop(token, None)
        return payload

    def _remember(self, token: str, ttl: float, payload: dict[str, Any],
                  keep: Callable[[dict[str, Any]], bool]) -> None:
        if keep(payload):
            with self._cache_lock:
                if len(self._cache) >= 256:
                    expired = [k for k, (deadline, _) in self._cache.items() if deadline <= time.monotonic()]
                    for stale in expired or [min(self._cache, key=lambda k: self._cache[k][0])]:
                        del self._cache[stale]
                self._cache[token] = (time.monotonic() + ttl, payload)

    # ── the tools themselves ─────────────────────────────────────

    def _tool_list_topics(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        from .snapshots import _TOPIC_ALIASES, list_topics

        aliases: dict[str, list[str]] = {}
        for alias, topic_id in _TOPIC_ALIASES.items():
            aliases.setdefault(topic_id, []).append(alias)
        topics = [
            {
                "id": topic.id,
                "title": topic.title,
                "question": topic.question,
                "covers": topic.description,
                "signals": list(topic.signal_names),
                "derived_cards": len(topic.derived),
                "aliases": aliases.get(topic.id, []),
            }
            for topic in list_topics()
        ]
        return {
            "summary_line": f"{len(topics)} preset topics: " + ", ".join(topic["id"] for topic in topics)
                            + ". Call oracle_snapshot with one of them.",
            "topics": topics,
        }

    def _tool_snapshot(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        from .snapshots import TOPICS, resolve_topic, snapshot

        name = _text(arguments, "topic", required=True)
        detail = _text(arguments, "detail", default="lines").lower()
        if detail not in ("lines", "full"):
            raise ToolError("detail must be 'lines' or 'full'")
        try:
            topic = resolve_topic(name)
        except ValueError as exc:
            raise ToolError(f"unknown topic {name!r}", hint="topics: " + ", ".join(TOPICS)) from exc
        runner = self.snapshot_fn or snapshot

        def build() -> dict[str, Any]:
            # The snapshot keeps its own deadline a little inside the tool's, so
            # slow signals are reported as unavailable instead of losing the lot.
            inner = max(5.0, self.config.tool_timeout - 5.0) if self.config.tool_timeout > 0 else 75.0
            result = self._bounded(
                "snapshot",
                lambda: runner(topic.id, sources=self.sources_factory(), timeout_seconds=inner),
                extra=5.0,
            )
            return self._snapshot_payload(result, detail)

        payload = self._cached(("snapshot", topic.id, detail), build, keep=lambda p: bool(p.get("cards") or p.get("derived")))
        if not payload.get("cards") and not payload.get("derived"):
            raise ToolError(
                f"no signal of topic {topic.id!r} could be fetched",
                hint="report the topic as unavailable; do not estimate its readings",
                extra={"unavailable": payload.get("unavailable", {})},
            )
        return payload

    @staticmethod
    def _snapshot_payload(result: Any, detail: str) -> dict[str, Any]:
        cards, derived = list(result.cards), list(result.derived_cards)
        stale = sum(1 for card in (*cards, *derived) if card.stale)
        hints = divergence_hints([*cards, *derived])

        def render(card: SignalCard) -> Any:
            if detail != "full":
                return card.summary_line
            row = card.to_dict()
            row.pop("max_age_days", None)
            return row

        notes = [note if len(note) <= 700 else note[:699] + "…" for note in result.notes][:24]
        payload: dict[str, Any] = {
            "summary_line": (
                f"{result.title}: {len(cards)} signal cards, {len(derived)} derived, {stale} stale, "
                f"{len(result.errors)} unavailable, {len(hints)} divergence hint{'' if len(hints) == 1 else 's'} "
                f"(generated {result.generated_at} in {result.elapsed_seconds:.1f}s)"
            ),
            "topic": result.topic,
            "question": result.question,
            "generated_at": result.generated_at,
            "cards": [render(card) for card in cards],
            "derived": [render(card) for card in derived],
            "divergences": hints,
            "unavailable": dict(result.errors),
        }
        if notes:
            payload["notes"] = notes
        return payload

    def _tool_list_providers(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        wanted = _text(arguments, "provider")
        if wanted:
            entry = catalog.resolve_provider(wanted)
            row = catalog.describe_provider(entry, detail=True)
            default = catalog.default_action(entry)
            if default:
                row["default_action"] = default
            row["summary_line"] = (
                f"{entry.id} ({entry.source}): {len(row['actions'])} actions; {row['status']}"
            )
            return {"summary_line": row.pop("summary_line"), **row}
        rows = [catalog.describe_provider(entry) for entry in catalog.PROVIDERS]
        ready = sum(1 for row in rows if row["status"].startswith("ready"))
        return {
            "summary_line": f"{len(rows)} keyless providers, {ready} callable here. "
                            "Call oracle_signal(provider, action, params); "
                            "oracle_list_providers(provider) shows one provider's parameters.",
            "providers": rows,
        }

    def _tool_signal(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        entry = catalog.resolve_provider(_text(arguments, "provider", required=True))
        action = _text(arguments, "action") or catalog.default_action(entry) or ""
        params = arguments.get("params") or {}
        if not isinstance(params, Mapping):
            raise ToolError("params must be an object", hint='e.g. {"series_id": "T10Y2Y"}')
        max_items = int(_number(arguments, "max_items", 30, low=1, high=500))

        def build() -> dict[str, Any]:
            raw = self._bounded(
                f"{entry.id}.{action or 'call'}",
                lambda: catalog.invoke(
                    entry, action, params,
                    provider_factory=self.provider_factory,
                    sources_factory=self.sources_factory,
                    allow_web_fetch=self.config.allow_web_fetch,
                ),
            )
            return self._signal_payload(entry, action, raw, max_items)

        return self._cached(("signal", entry.id, action, params, max_items), build)

    @staticmethod
    def _signal_payload(entry: catalog.ProviderEntry, action: str, raw: Any, max_items: int) -> dict[str, Any]:
        from .signals import SignalOutput

        label = f"{entry.id}.{action}"
        if isinstance(raw, SignalOutput):
            cards = [card.summary_line for card in raw.cards]
            notes = [note if len(note) <= 900 else note[:899] + "…" for note in raw.notes]
            payload: dict[str, Any] = {
                "summary_line": f"{label}: {len(cards)} signal card{'' if len(cards) == 1 else 's'}"
                                + (f", {len(notes)} note{'' if len(notes) == 1 else 's'}" if notes else ""),
                "provider": entry.id,
                "action": action,
                "cards": cards,
            }
            if notes:
                payload["notes"] = notes
            return payload
        limit = max_items
        while True:
            truncated: list[str] = []
            result = catalog.compact(raw, max_items=limit, truncated=truncated)
            payload = {"provider": entry.id, "action": action, "result": result}
            if truncated:
                payload["truncated"] = truncated[:12]
            size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str))
            if size <= MAX_RESULT_CHARS or limit <= 3:
                break
            limit = max(3, limit // 2)
        if raw is None:
            summary = f"{label}: the source returned nothing"
        elif isinstance(result, list):
            summary = f"{label}: {len(result)} rows"
        elif isinstance(result, dict):
            summary = f"{label}: " + ", ".join(list(result)[:8]) + (" …" if len(result) > 8 else "")
        else:
            summary = f"{label}: {result}"
        if truncated:
            summary += " (lists trimmed; raise max_items for more)"
        note = getattr(raw, "quote_warning", None)
        metadata = getattr(raw, "metadata", None)
        if isinstance(metadata, Mapping) and metadata.get("note"):
            note = metadata["note"]
        ordered: dict[str, Any] = {"summary_line": summary}
        if note:
            ordered["note"] = note
        ordered.update(payload)
        return ordered

    def _tool_search_predictions(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        from .predictions import search_predictions

        query = _text(arguments, "query", required=True)
        if len(query) > 200:
            raise ToolError("query is too long", hint="use a few keywords")
        limit = int(_number(arguments, "limit", 5, low=1, high=20))
        searcher = self.search_fn or search_predictions

        def build() -> dict[str, Any]:
            inner = max(5.0, self.config.tool_timeout - 5.0) if self.config.tool_timeout > 0 else 40.0
            found = self._bounded(
                "search", lambda: searcher(query, limit=limit, timeout_seconds=inner), extra=5.0
            )
            venues: dict[str, list[dict[str, Any]]] = {}
            for market in found.markets:
                venues.setdefault(market.venue, []).append(
                    {
                        "title": market.title,
                        "probability_pct": market.probability_pct,
                        "volume": None if market.volume is None else round(market.volume),
                        "volume_unit": market.volume_unit,
                        "closes": market.closes,
                        "thin": market.thin,
                        "id": market.id,
                        "url": market.url,
                    }
                )
            best = {}
            for venue in ("polymarket", "kalshi", "manifold"):
                top = found.best(venue)
                if top is not None:
                    best[venue] = top.line
            payload: dict[str, Any] = {
                "summary_line": found.summary_line,
                "query": found.query,
                "best_match": best,
                "spread_pp": found.spread_pp,
                "stake": {"polymarket": "real-money", "kalshi": "real-money", "manifold": "play-money"},
                "markets": venues,
            }
            if found.errors:
                payload["unavailable"] = dict(found.errors)
            return payload

        payload = self._cached(("search", query.lower(), limit), build, keep=lambda p: bool(p.get("markets")))
        if not payload.get("markets") and payload.get("unavailable"):
            raise ToolError(
                "no prediction venue answered",
                hint="report the odds as unavailable; do not estimate them",
                extra={"unavailable": payload["unavailable"]},
            )
        return payload

    def _tool_history(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if self.history is None:
            raise ToolError(
                "price history is not enabled on this server",
                hint="it needs a history database (--history-db PATH). Use oracle_snapshot or "
                     "oracle_signal for live readings; many cards already carry 7d and 30d changes",
            )
        if not self.history.available:
            raise ToolError(
                "the history database is configured but not present yet",
                hint="use oracle_snapshot or oracle_signal for live readings",
            )
        action = _text(arguments, "action", default="status").lower()
        days = _number(arguments, "days", 30, low=0.01, high=3650)
        limit = int(_number(arguments, "limit", 200, low=2, high=2000))
        history = self.history
        if action == "status":
            read: Callable[[], dict[str, Any]] = history.status
        elif action == "metrics":
            contains = _text(arguments, "metric_id") or None
            read = lambda: history.metrics(limit=limit, contains=contains)  # noqa: E731
        elif action == "series":
            metric_id = _text(arguments, "metric_id", required=True)
            read = lambda: history.series(metric_id, days=days, limit=limit)  # noqa: E731
        elif action == "books":
            market_id = _text(arguments, "market_id") or None
            read = lambda: history.books(market_id, days=days, limit=limit)  # noqa: E731
        else:
            raise ToolError(f"unknown action {action!r}", hint="actions: status, metrics, series, books")
        try:
            return self._bounded(f"oracle_history.{action}", read)
        except sqlite3.OperationalError as exc:
            if "interrupt" in str(exc).lower():
                raise ToolError(
                    "the history query took too long and was stopped",
                    hint="narrow days, or name one metric_id / market_id",
                ) from exc
            raise


_TOOL_NAMES = (
    "oracle_list_topics",
    "oracle_snapshot",
    "oracle_list_providers",
    "oracle_signal",
    "oracle_search_predictions",
    "oracle_history",
)


def tool_names() -> tuple[str, ...]:
    """Every tool the server can expose (``oracle_history`` only with a history database)."""
    return _TOOL_NAMES


# ── JSON-RPC / MCP core ──────────────────────────────────────────


class _TooBusy(Exception):
    pass


def _rpc_error(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _rpc_result(request_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _is_request(message: Any) -> bool:
    return isinstance(message, Mapping) and "method" in message and "id" in message


def count_tool_calls(payload: Any) -> int:
    messages = payload if isinstance(payload, list) else [payload]
    return sum(1 for message in messages if _is_request(message) and message.get("method") == "tools/call")


class OracleMcpServer:
    """Transport-independent MCP endpoint: JSON-RPC messages in, JSON-RPC messages out."""

    def __init__(self, config: ServerConfig | None = None, *, tools: OracleTools | None = None) -> None:
        self.config = config or ServerConfig()
        self.tools = tools or OracleTools(self.config)
        self.usage_log = UsageLog(self.config.usage_log) if self.config.usage_log else None
        self.started = time.monotonic()
        self._running = 0
        self._running_lock = threading.Lock()

    # ── messages ─────────────────────────────────────────────────

    def handle_payload(self, payload: Any, *, address: str | None = None) -> Any:
        """One decoded JSON-RPC payload (a message, or a batch). ``None`` = nothing to send back."""
        if isinstance(payload, list):
            if not payload:
                return _rpc_error(None, INVALID_REQUEST, "empty batch")
            if len(payload) > MAX_BATCH:
                return _rpc_error(None, INVALID_REQUEST, f"batch too large: at most {MAX_BATCH} messages")
            responses = [self.handle_message(message, address=address) for message in payload]
            responses = [response for response in responses if response is not None]
            return responses or None
        return self.handle_message(payload, address=address)

    def handle_message(self, message: Any, *, address: str | None = None) -> dict[str, Any] | None:
        if not isinstance(message, Mapping):
            return _rpc_error(None, INVALID_REQUEST, "a JSON-RPC message must be an object")
        if "method" not in message:
            # A response to a request this server never sent (it sends none): ignore.
            if "result" in message or "error" in message:
                return None
            return _rpc_error(message.get("id"), INVALID_REQUEST, "missing method")
        method, has_id = message.get("method"), "id" in message
        request_id = message.get("id")
        if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
            return _rpc_error(request_id, INVALID_REQUEST, 'expected "jsonrpc": "2.0" and a string method') if has_id else None
        if has_id and (isinstance(request_id, bool) or not isinstance(request_id, (str, int, float))
                       or (isinstance(request_id, float) and not math.isfinite(request_id))
                       or (isinstance(request_id, str) and len(request_id) > 256)):
            return _rpc_error(None, INVALID_REQUEST, "id must be a string or a finite number")
        params = message.get("params")
        if params is None:
            params = {}
        if not has_id:
            return None  # notifications (initialized, cancelled, …) need no answer
        if not isinstance(params, Mapping):
            return _rpc_error(request_id, INVALID_PARAMS, "params must be an object")
        try:
            return _rpc_result(request_id, self._dispatch(method, params, address))
        except _RpcFailure as failure:
            return _rpc_error(request_id, failure.code, failure.message, failure.data)
        except _TooBusy:
            raise  # the transport answers this one itself (HTTP 503)
        except Exception as exc:  # noqa: BLE001 — the transport must always get an answer
            print(f"digital-oracle mcp: internal error in {method}: {_error_text(exc)}", file=sys.stderr)
            return _rpc_error(request_id, INTERNAL_ERROR, "internal error")

    def _dispatch(self, method: str, params: Mapping[str, Any], address: str | None) -> Any:
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
            return {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "title": "Digital Oracle", "version": __version__},
                "instructions": INSTRUCTIONS,
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self.tools.definitions()}
        if method == "tools/call":
            return self._call_tool(params, address)
        # Not advertised, but some clients ask anyway: an empty list is kinder than an error.
        if method == "resources/list":
            return {"resources": []}
        if method == "resources/templates/list":
            return {"resourceTemplates": []}
        if method == "prompts/list":
            return {"prompts": []}
        raise _RpcFailure(METHOD_NOT_FOUND, f"method not found: {method}")

    def _call_tool(self, params: Mapping[str, Any], address: str | None) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or not name:
            raise _RpcFailure(INVALID_PARAMS, "tools/call needs a tool name")
        if not self.tools.knows(name):
            raise _RpcFailure(INVALID_PARAMS, f"Unknown tool: {name}")
        if not isinstance(arguments, Mapping):
            raise _RpcFailure(INVALID_PARAMS, "arguments must be an object")
        try:
            oversized = len(json.dumps(arguments, default=str)) > MAX_ARGUMENT_CHARS
        except (TypeError, ValueError, RecursionError):
            oversized = True
        if oversized:
            raise _RpcFailure(INVALID_PARAMS, f"arguments too large: at most {MAX_ARGUMENT_CHARS} characters of JSON")
        with self._running_lock:
            # A call that timed out may still hold a thread and a socket: it counts until it ends.
            if self._running + self.tools.stragglers >= max(1, self.config.max_concurrent):
                raise _TooBusy()
            self._running += 1
        started = time.monotonic()
        ok = False
        try:
            payload, is_error = self.tools.call(name, arguments)
            ok = not is_error
        finally:
            with self._running_lock:
                self._running -= 1
            if self.usage_log is not None:
                self.usage_log.record(
                    tool=name, arguments=arguments, ok=ok,
                    duration_ms=(time.monotonic() - started) * 1000.0, address=address,
                )
        text = json.dumps(_finite(payload), ensure_ascii=False, separators=(",", ":"), default=str)
        return {"content": [{"type": "text", "text": text}], "isError": is_error}

    # ── status ───────────────────────────────────────────────────

    def health(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "name": SERVER_NAME,
            "version": __version__,
            "transport": "streamable-http" if self.config.transport == "http" else self.config.transport,
            "endpoint": MCP_PATH,
            "protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
            "tools": [tool["name"] for tool in self.tools.definitions()],
            "providers": len(catalog.PROVIDERS),
            "history": {"configured": self.tools.history is not None, "available": self.tools.history_enabled,
                        "age_seconds": self.tools.history.age_seconds() if self.tools.history else None},
            "rate_limit_per_hour": self.config.rate_limit_per_hour or None,
            "uptime_seconds": int(time.monotonic() - self.started),
            "calls_in_flight": self._running + self.tools.stragglers,
            "memory_mb": _resident_mb(),
        }


class _RpcFailure(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


# ── stdio transport ──────────────────────────────────────────────


def serve_stdio(server: OracleMcpServer, stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> int:
    """Newline-delimited JSON-RPC on stdin / stdout until stdin closes.

    Tool calls run on worker threads so a slow snapshot does not hold up a
    ``ping``. Nothing but protocol messages ever reaches stdout: while serving,
    ``sys.stdout`` is pointed at stderr in case anything in the process prints.
    """
    reader = stdin if stdin is not None else sys.stdin.buffer
    writer = stdout if stdout is not None else sys.stdout.buffer
    write_lock = threading.Lock()
    redirected = stdout is None
    saved_stdout = sys.stdout
    if redirected:
        sys.stdout = sys.stderr

    def send(response: Any) -> None:
        if response is None:
            return
        data = encode_message(response) + b"\n"
        with write_lock:
            try:
                writer.write(data)
                writer.flush()
            except (BrokenPipeError, ValueError):
                pass  # the client went away; stdin will close next

    def work(payload: Any) -> None:
        try:
            send(server.handle_payload(payload))
        except _TooBusy:
            send(_rpc_error(payload.get("id") if isinstance(payload, Mapping) else None,
                            SERVER_BUSY, "too many tool calls in flight; retry shortly"))

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="digital-oracle-mcp")
    try:
        for raw in iter(reader.readline, b""):
            line = raw.strip()
            if not line:
                continue
            try:
                payload = decode_message(line)
            except ValueError:  # includes UnicodeDecodeError
                send(_rpc_error(None, PARSE_ERROR, "parse error: each line must be one JSON-RPC message"))
                continue
            if count_tool_calls(payload):
                pool.submit(work, payload)
            else:
                work(payload)
    except KeyboardInterrupt:
        pass
    finally:
        pool.shutdown(wait=True)
        if redirected:
            sys.stdout = saved_stdout
    return 0


# ── Streamable HTTP transport ────────────────────────────────────

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
_ALLOWED_REQUEST_HEADERS = (
    "Content-Type, Accept, Authorization, Mcp-Session-Id, MCP-Protocol-Version, Last-Event-ID"
)


def _origin_host(origin: str) -> str:
    match = re.match(r"^[a-z][a-z0-9+.-]*://(\[[^\]]+\]|[^/:]+)", origin.strip().lower())
    return match.group(1) if match else ""


def origin_allowed(origin: str | None, allow_origins: Sequence[str]) -> bool:
    """No ``Origin`` (a native client) always passes. A browser page must be allowed.

    With nothing configured only loopback pages pass, which is what stops a
    remote website from reaching a local server through DNS rebinding.
    """
    if not origin:
        return True
    if "*" in allow_origins:
        return True
    cleaned = origin.strip().rstrip("/").lower()
    if cleaned in {item.strip().rstrip("/").lower() for item in allow_origins}:
        return True
    return not allow_origins and _origin_host(cleaned) in _LOOPBACK_HOSTS


def _resident_mb() -> int | None:
    """Resident memory of this process, where /proc exists (Linux)."""
    try:
        with open("/proc/self/status", encoding="ascii", errors="replace") as status:
            for line in status:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


class _McpHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, address: tuple[str, int], mcp: OracleMcpServer) -> None:
        self.mcp = mcp
        limit = mcp.config.rate_limit_per_hour
        #: Tool calls: the budget the operator sets.
        self.call_limiter = RateLimiter(limit)
        #: Every POST: a wide ceiling so a handshake loop cannot run free either.
        self.request_limiter = RateLimiter(max(limit * 20, 600) if limit > 0 else 0)
        super().__init__(address, _McpRequestHandler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        # A caller that hung up before its answer is routine, not a traceback.
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class _McpRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"digital-oracle-mcp/{__version__}"
    sys_version = ""
    timeout = 30  # seconds a connection may sit idle or dribble a request in
    server: _McpHttpServer

    # ── plumbing ─────────────────────────────────────────────────

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 — the base class's name
        if self.server.mcp.config.verbose:
            print(f"digital-oracle mcp: {format % args}", file=sys.stderr)

    def _path(self) -> str:
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        return path.rstrip("/") or "/"

    def _client_address(self) -> str:
        header = self.server.mcp.config.client_ip_header
        if header:
            # The last value is the one the trusted proxy wrote; anything before it (an earlier
            # element, or an earlier header line the client sent itself) is only the client's claim.
            value = ",".join(self.headers.get_all(header) or [])
            candidate = value.split(",")[-1].strip()
            if candidate:
                return candidate[:64]
        return str(self.client_address[0])

    def _cors_headers(self) -> list[tuple[str, str]]:
        origin = self.headers.get("Origin")
        allow = self.server.mcp.config.allow_origins
        if not origin or not origin_allowed(origin, allow):
            return []
        return [
            ("Access-Control-Allow-Origin", "*" if "*" in allow else origin),
            ("Vary", "Origin"),
            ("Access-Control-Allow-Methods", "POST, GET, OPTIONS"),
            ("Access-Control-Allow-Headers", _ALLOWED_REQUEST_HEADERS),
            ("Access-Control-Expose-Headers", "Mcp-Session-Id, Retry-After"),
            ("Access-Control-Max-Age", "86400"),
        ]

    def _send(self, status: int, body: Any = None, *, headers: Sequence[tuple[str, str]] = ()) -> None:
        data = b"" if body is None else encode_message(body)
        self.send_response(status)
        if self.close_connection:
            self.send_header("Connection", "close")
        if body is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (*self._cors_headers(), *headers):
            self.send_header(name, value)
        self.end_headers()
        if data and self.command != "HEAD":
            self.wfile.write(data)

    def _reject_origin(self) -> bool:
        if origin_allowed(self.headers.get("Origin"), self.server.mcp.config.allow_origins):
            return False
        self._send(HTTPStatus.FORBIDDEN, {
            "error": "origin not allowed",
            "hint": "start the server with --allow-origin for this origin (or '*' for a public endpoint)",
        })
        return True

    # ── methods ──────────────────────────────────────────────────

    def do_OPTIONS(self) -> None:  # noqa: N802 — http.server's naming
        if self._reject_origin():
            return
        self._send(HTTPStatus.NO_CONTENT, headers=[("Allow", "POST, GET, OPTIONS")])

    def do_GET(self) -> None:  # noqa: N802
        if self._reject_origin():
            return
        path = self._path()
        if path == HEALTH_PATH:
            self._send(HTTPStatus.OK, self.server.mcp.health())
        elif path == MCP_PATH:
            # Stateless server: there is no server-to-client stream to open.
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, {
                "error": "this endpoint offers no SSE stream; send JSON-RPC with POST",
            }, headers=[("Allow", "POST, OPTIONS")])
        elif path == "/":
            self._send(HTTPStatus.OK, {
                "name": SERVER_NAME, "version": __version__,
                "mcp_endpoint": MCP_PATH, "health": HEALTH_PATH,
                "docs": "https://github.com/komako-workshop/digital-oracle",
            })
        else:
            self._send(HTTPStatus.NOT_FOUND, {"error": "not found", "mcp_endpoint": MCP_PATH})

    do_HEAD = do_GET  # noqa: N815

    def do_DELETE(self) -> None:  # noqa: N802
        # No sessions to terminate.
        self._send(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "sessions are not used"},
                   headers=[("Allow", "POST, OPTIONS")])

    def do_POST(self) -> None:  # noqa: N802
        # Until the body has been read, whatever is left on the stream would be parsed as the
        # next request: every refusal before that point closes the connection.
        keep_alive = not self.close_connection
        self.close_connection = True
        if self._reject_origin():
            return
        if self._path() != MCP_PATH:
            self._send(HTTPStatus.NOT_FOUND, {"error": "not found", "mcp_endpoint": MCP_PATH})
            return
        version = self.headers.get("MCP-Protocol-Version")
        if version and version not in SUPPORTED_PROTOCOL_VERSIONS:
            self._send(HTTPStatus.BAD_REQUEST, _rpc_error(
                None, INVALID_REQUEST, f"unsupported MCP-Protocol-Version: {version[:40]}",
                {"supported": list(SUPPORTED_PROTOCOL_VERSIONS)},
            ))
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send(HTTPStatus.LENGTH_REQUIRED, _rpc_error(None, INVALID_REQUEST, "Content-Length is required"))
            return
        if length < 0 or length > MAX_BODY_BYTES:
            self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                       _rpc_error(None, INVALID_REQUEST, f"request body over {MAX_BODY_BYTES} bytes"))
            return
        body = self.rfile.read(length)
        self.close_connection = not keep_alive
        try:
            payload = decode_message(body)
        except ValueError:  # includes UnicodeDecodeError
            self._send(HTTPStatus.BAD_REQUEST, _rpc_error(None, PARSE_ERROR, "parse error: the body must be JSON"))
            return
        if isinstance(payload, list) and len(payload) > MAX_BATCH:
            self._send(HTTPStatus.BAD_REQUEST,
                       _rpc_error(None, INVALID_REQUEST, f"batch too large: at most {MAX_BATCH} messages"))
            return

        address = self._client_address()
        budget = rate_key(address)
        first_id = next(
            (message.get("id") for message in (payload if isinstance(payload, list) else [payload])
             if _is_request(message)), None,
        )
        # Every message is charged, so a batch buys nothing a run of single requests would not.
        allowed, retry_after = self.server.request_limiter.allow(
            budget, len(payload) if isinstance(payload, list) else 1)
        calls = count_tool_calls(payload)
        if allowed and calls:
            allowed, retry_after = self.server.call_limiter.allow(budget, calls)
        if not allowed:
            limit = self.server.mcp.config.rate_limit_per_hour
            self._send(
                HTTPStatus.TOO_MANY_REQUESTS,
                _rpc_error(first_id, RATE_LIMITED,
                           f"rate limit reached: {limit} tool calls per hour; retry in {retry_after}s",
                           {"retry_after_seconds": retry_after, "limit_per_hour": limit}),
                headers=[("Retry-After", str(retry_after))],
            )
            return
        try:
            response = self.server.mcp.handle_payload(payload, address=address)
        except _TooBusy:
            self._send(
                HTTPStatus.SERVICE_UNAVAILABLE,
                _rpc_error(first_id, SERVER_BUSY, "too many tool calls in flight; retry shortly"),
                headers=[("Retry-After", "2")],
            )
            return
        if response is None:
            self._send(HTTPStatus.ACCEPTED)  # notifications and responses only: nothing to say
            return
        extra: list[tuple[str, str]] = []
        remaining = self.server.call_limiter.remaining(budget)
        if remaining is not None:
            extra = [("X-RateLimit-Limit", str(self.server.mcp.config.rate_limit_per_hour)),
                     ("X-RateLimit-Remaining", str(remaining))]
        self._send(HTTPStatus.OK, response, headers=extra)


def make_http_server(server: OracleMcpServer, host: str = "127.0.0.1", port: int = 8010) -> ThreadingHTTPServer:
    """Bind the Streamable HTTP server (``port=0`` picks a free port). Call ``serve_forever()`` on it."""
    server.config.transport = "http"
    return _McpHttpServer((host, port), server)


def serve_http(server: OracleMcpServer, host: str = "127.0.0.1", port: int = 8010) -> int:
    httpd = make_http_server(server, host, port)
    bound_host, bound_port = httpd.server_address[0], httpd.server_address[1]
    config = server.config
    print(
        f"digital-oracle mcp {__version__}: Streamable HTTP on http://{bound_host}:{bound_port}{MCP_PATH} "
        f"(health: {HEALTH_PATH}; rate limit: {config.rate_limit_per_hour or 'off'}/h; "
        f"history: {'on' if server.tools.history_enabled else 'off'}; "
        f"origins: {', '.join(config.allow_origins) or 'loopback only'})",
        file=sys.stderr,
    )
    if bound_host not in ("127.0.0.1", "::1", "localhost") and not config.rate_limit_per_hour:
        print("digital-oracle mcp: listening beyond loopback with no --rate-limit-per-hour set", file=sys.stderr)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


# ── command line ─────────────────────────────────────────────────


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--transport", choices=("stdio", "http"), default="stdio",
        help="stdio for a local agent (default); http for Streamable HTTP (POST /mcp, GET /health)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="http: address to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8010, help="http: port to bind (default: 8010)")
    parser.add_argument(
        "--history-db", metavar="PATH", default=None,
        help="SQLite price-history store, opened read-only; enables the oracle_history tool while the file exists",
    )
    parser.add_argument(
        "--rate-limit-per-hour", type=int, default=0, metavar="N",
        help="http: tool calls allowed per client address per hour; over it the answer is HTTP 429 (default: 0, unlimited)",
    )
    parser.add_argument(
        "--usage-log", metavar="PATH", default=None,
        help="append one JSON line per tool call: ts, tool, args_summary, ok, duration_ms, ip_hash (never the address)",
    )
    parser.add_argument(
        "--allow-origin", action="append", default=[], metavar="ORIGIN",
        help="http: browser origin allowed to call the server; repeatable, '*' for any. "
             "Default: loopback pages only. Clients that send no Origin are never affected",
    )
    parser.add_argument(
        "--client-ip-header", metavar="NAME", default=None,
        help="http: header your reverse proxy sets to the client address (X-Real-IP, CF-Connecting-IP, "
             "X-Forwarded-For). Only behind a proxy you control",
    )
    parser.add_argument(
        "--cache-ttl", type=float, default=60.0, metavar="SECONDS",
        help="answer an identical live call from memory for this long (default: 60; 0 disables)",
    )
    parser.add_argument(
        "--tool-timeout", type=float, default=60.0, metavar="SECONDS",
        help="wall-clock cap for one tool call (default: 60)",
    )
    parser.add_argument(
        "--max-concurrent", type=int, default=16, metavar="N",
        help="http: tool calls running at once before new ones get HTTP 503 (default: 16)",
    )
    parser.add_argument(
        "--allow-web-fetch", action="store_true",
        help="http: let oracle_signal call web.fetch_page on a caller-supplied URL (always on over stdio, "
             "off by default over http). The first URL must be a public address, but redirects are "
             "followed unchecked: leave this off on a public endpoint",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="http: log each request to stderr")


def config_from_args(args: argparse.Namespace) -> ServerConfig:
    return ServerConfig(
        transport=args.transport,
        history_db=args.history_db,
        rate_limit_per_hour=max(0, args.rate_limit_per_hour),
        usage_log=args.usage_log,
        allow_origins=tuple(args.allow_origin or ()),
        client_ip_header=args.client_ip_header,
        cache_ttl=max(0.0, args.cache_ttl),
        tool_timeout=max(0.0, args.tool_timeout),
        allow_web_fetch=True if args.transport == "stdio" else bool(args.allow_web_fetch),
        max_concurrent=max(1, args.max_concurrent),
        verbose=bool(args.verbose),
    )


def run(args: argparse.Namespace) -> int:
    """Entry point of ``digital-oracle mcp``."""
    config = config_from_args(args)
    server = OracleMcpServer(config)
    if config.history_db and not server.tools.history_enabled:
        print(
            f"digital-oracle mcp: history database {config.history_db} not found; "
            "oracle_history stays hidden until it exists",
            file=sys.stderr,
        )
    if config.transport == "http":
        return serve_http(server, args.host, args.port)
    return serve_stdio(server)

"""The provider catalogue: one addressable entry per keyless source.

The Python API is built for code: ``KalshiProvider().list_markets(KalshiMarketQuery(...))``.
An agent talking to the MCP server has only names and JSON, so this module is
the bridge between the two:

* :data:`PROVIDERS` lists the thirty-four sources under short ids (``fred``,
  ``kalshi``, ``gpu_cloud`` …) with what each one reads and which signal
  factories belong to it.
* :func:`describe_provider` reflects a provider's public methods into
  JSON-friendly signatures, so the catalogue can never drift from the code.
* :func:`invoke` calls a method or a signal factory from plain JSON
  arguments, building query dataclasses on the way in.
* :func:`compact` turns whatever comes back (dataclasses, tuples of
  observations, nested mappings) into small JSON: raw upstream payloads
  dropped, long lists trimmed, floats rounded.

Standard library only, like everything else in the core.
"""

from __future__ import annotations

import dataclasses
import inspect
import ipaddress
import math
import re
import socket
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlparse

from . import providers as _providers
from . import signals as _signals
from .providers._series import Observation
from .providers.base import MissingDependencyError, SignalProvider
from .providers.yfinance_provider import YFINANCE_INSTALL_HINT, yfinance_available
from .signals import SignalOutput, SignalSources

__all__ = [
    "PROVIDERS",
    "CatalogError",
    "ProviderEntry",
    "compact",
    "describe_provider",
    "invoke",
    "list_actions",
    "provider_status",
    "resolve_provider",
    "signal_factory_names",
]


class CatalogError(ValueError):
    """A request the catalogue cannot serve; ``hint`` says how to fix the call."""

    def __init__(self, message: str, *, hint: str = "") -> None:
        super().__init__(message)
        self.hint = hint


@dataclass(frozen=True)
class ProviderEntry:
    #: Short id an agent passes as ``provider``.
    id: str
    #: The class exported from ``digital_oracle``.
    class_name: str
    source: str
    #: One line: what the source reads.
    what: str
    #: Signal factories (``digital_oracle.signals``) that return cards from this source.
    factories: tuple[str, ...] = ()
    #: Optional third-party package, when one is involved.
    optional_package: str = ""
    aliases: tuple[str, ...] = ()

    @property
    def cls(self) -> type[SignalProvider]:
        return getattr(_providers, self.class_name)


def _entry(
    id: str, class_name: str, source: str, what: str, *factories: str,
    optional_package: str = "", aliases: Sequence[str] = (),
) -> ProviderEntry:
    return ProviderEntry(id, class_name, source, what, tuple(factories), optional_package, tuple(aliases))


#: The thirty-four counted providers, in the order of the README matrix.
PROVIDERS: tuple[ProviderEntry, ...] = (
    _entry("polymarket", "PolymarketProvider", "Polymarket",
           "Real-money event odds: probabilities, order books, text search, 7d/30d probability trend",
           "polymarket_signal"),
    _entry("kalshi", "KalshiProvider", "Kalshi",
           "US-regulated event contracts: Fed path, recession, CPI, index ranges; strike ladders and trend",
           "kalshi_signal"),
    _entry("yahoo", "YahooPriceProvider", "Yahoo Finance",
           "OHLCV history for stocks, ETFs, FX, futures and indices; daily-close cards for any symbol",
           "yahoo_signal", optional_package="yfinance", aliases=("yahoo_price", "prices")),
    _entry("yfinance", "YFinanceProvider", "Yahoo Finance options",
           "US options chains: implied volatility, Greeks, put/call ratio, max pain, implied move",
           optional_package="yfinance", aliases=("options",)),
    _entry("deribit", "DeribitProvider", "Deribit",
           "Crypto futures term structure and basis, option chains with mark IV, order books"),
    _entry("treasury", "USTreasuryProvider", "US Treasury",
           "Nominal and real yield curves by maturity, fiscal exchange rates",
           aliases=("us_treasury", "ustreasury")),
    _entry("cftc", "CftcCotProvider", "CFTC",
           "Positioning: COT managed money in commodities; TFF leveraged funds vs asset managers in financial futures",
           "cftc_cot_signal", "cftc_tff_signal", aliases=("cftc_cot", "cot")),
    _entry("coingecko", "CoinGeckoProvider", "CoinGecko",
           "Crypto spot prices, market caps, global market cap and BTC dominance"),
    _entry("edgar", "EdgarProvider", "SEC EDGAR",
           "Insider Form 4 trades in dollars (buys, sales, 10b5-1 share), filing cadence, full-text filing search",
           "form4_signal", aliases=("sec_edgar", "sec")),
    _entry("bis", "BisProvider", "BIS",
           "Central bank policy rates and the credit-to-GDP gap, by country"),
    _entry("worldbank", "WorldBankProvider", "World Bank",
           "Annual development indicators: GDP, inflation, trade, population",
           aliases=("world_bank",)),
    _entry("fear_greed", "FearGreedProvider", "CNN",
           "Fear & Greed index (0-100 composite of seven market gauges) with week and month ago",
           "fear_greed_signal"),
    _entry("eastmoney", "EastmoneyProvider", "Eastmoney + Tencent",
           "China A-share quotes, OHLCV, order-size fund flow, sector rotation"),
    _entry("web", "WebSearchProvider", "DuckDuckGo",
           "Web search and page text, for facts with no structured source (verification only, never evidence)",
           aliases=("web_search", "search")),
    _entry("fred", "FredProvider", "FRED (St. Louis Fed)",
           "Curated market-priced macro series: credit OAS, breakevens, real yields, 2s10s, SOFR, NFCI, GDPNow",
           "fred_signal"),
    _entry("cboe", "CboeProvider", "Cboe",
           "VIX family history, VIX/VIX3M term structure, put/call ratios, VX futures curve",
           "cboe_volatility_signal", "cboe_put_call_signal", "cboe_vx_futures_signal"),
    _entry("nyfed", "NyFedProvider", "New York Fed",
           "SOFR, EFFR and other reference rates; ON RRP and Standing Repo Facility usage",
           "nyfed_liquidity_signal", aliases=("ny_fed",)),
    _entry("fiscal_data", "FiscalDataProvider", "US Treasury FiscalData + TreasuryDirect",
           "Treasury General Account balance; note and bond auction demand (bid-to-cover, bidder shares)",
           "tga_signal", "auction_signal", aliases=("fiscal", "fiscaldata")),
    _entry("hyperliquid", "HyperliquidProvider", "Hyperliquid",
           "Predicted funding across venues, perp open interest, 24x7 stock and commodity perps",
           "hyperliquid_funding_signal", "hyperliquid_perp_signal"),
    _entry("defillama", "DefiLlamaProvider", "DefiLlama",
           "Stablecoin supply with mint/burn, largest stablecoins, DeFi TVL by chain",
           "stablecoin_signal", "defi_tvl_signal"),
    _entry("gpu_spot", "GpuSpotProvider", "Vast.ai + Akash",
           "GPU spot rental asks (H100, H200, A100, RTX 4090/5090): median, spread, sample size",
           "gpu_spot_signal", aliases=("gpu",)),
    _entry("china_macro", "ChinaMacroProvider", "ChinaMoney + Sina + Eastmoney + Yahoo",
           "China 10Y/1Y bond yields, USD/CNY fixing, CNH-CNY spread, iron ore and rebar, margin balance",
           "china_macro_signal", aliases=("china",)),
    _entry("finra", "FinraProvider", "FINRA Reg SHO",
           "Daily short-sale volume and ratio for any US ticker (off-exchange volume, not short interest)",
           "finra_short_signal"),
    _entry("fed_funds", "FedFundsFuturesProvider", "CBOT 30-day fed funds futures",
           "Market-implied Fed path: implied rate per contract month, moves priced, 7d/30d repricing",
           "fed_path_signal", aliases=("fed_funds_futures", "fed_path")),
    _entry("openrouter", "OpenRouterProvider", "OpenRouter",
           "Frontier LLM list prices per million tokens: median, floor, flagship tier",
           "token_price_signal", aliases=("token_prices",)),
    _entry("gpu_cloud", "GpuCloudProvider", "UnitedCompute",
           "On-demand GPU prices across dozens of clouds (H100, H200, B200 …): cheapest, median, quartiles",
           "gpu_cloud_signal"),
    _entry("crypto_oi", "CryptoOiProvider", "OKX + Bybit + Binance",
           "BTC/ETH/SOL perp open interest and OI-weighted funding over the venues reachable from here",
           "crypto_oi_signal"),
    _entry("defi_yields", "DefiYieldsProvider", "DefiLlama yields",
           "Aave v3 and Compound v3 USDC/USDT supply APY: the on-chain dollar rate",
           "defi_yield_signal"),
    _entry("btc_mining", "BtcMiningProvider", "mempool.space",
           "Bitcoin hashrate (7-day average), next difficulty adjustment, recommended fees",
           "btc_mining_signal"),
    _entry("sge_gold", "SgeGoldProvider", "Eastmoney (SGE) + Yahoo",
           "Shanghai Au99.99 spot and its premium over COMEX gold, legs matched in time",
           "shanghai_gold_signal", aliases=("shanghai_gold",)),
    _entry("china_futures", "ChinaFuturesProvider", "Eastmoney",
           "China main-contract futures: container freight, lithium, hogs, rebar, iron ore, copper, crude",
           "china_futures_signal"),
    _entry("real_assets", "RealAssetsProvider", "Yahoo chart API",
           "TTF gas, the dry-bulk ETF, the physical uranium trust and CBOE SKEW with 7d/30d change",
           "real_asset_signal"),
    _entry("zillow", "ZillowProvider", "Zillow Research",
           "National rent index (ZORI) and home-value index (ZHVI) with month and year rates",
           "zillow_signal"),
    _entry("forecast_crowd", "ForecastCrowdProvider", "Manifold + Metaculus",
           "Crowd forecasts (play money and reputation) to set against real-money odds",
           "crowd_forecast_signal", aliases=("crowd", "manifold", "metaculus")),
)

_BY_ID = {entry.id: entry for entry in PROVIDERS}
_ALIASES: dict[str, str] = {}
for _entry_ in PROVIDERS:
    for _name in (_entry_.id, _entry_.class_name, _entry_.class_name.removesuffix("Provider"),
                  getattr(_entry_.cls, "provider_id", ""), *_entry_.aliases):
        if isinstance(_name, str) and _name:
            _ALIASES.setdefault(re.sub(r"[^a-z0-9]", "", _name.lower()), _entry_.id)


def signal_factory_names() -> tuple[str, ...]:
    """Every signal factory in ``digital_oracle.signals``, sorted."""
    return tuple(sorted(name for name in _signals.__all__ if name.endswith("_signal")))


_FACTORY_OWNER = {factory: entry.id for entry in PROVIDERS for factory in entry.factories}


def resolve_provider(name: str) -> ProviderEntry:
    """``"fred"``, ``"FredProvider"``, ``"sec-edgar"`` and ``"us_treasury"`` all resolve."""
    key = re.sub(r"[^a-z0-9]", "", str(name or "").lower())
    found = _ALIASES.get(key) or _ALIASES.get(key.removesuffix("provider"))
    if found is None:
        raise CatalogError(
            f"unknown provider {name!r}",
            hint="choose one of: " + ", ".join(entry.id for entry in PROVIDERS),
        )
    return _BY_ID[found]


def provider_status(entry: ProviderEntry) -> str:
    """One phrase: can this source be called here, right now, and with what."""
    if entry.optional_package != "yfinance":
        return "ready (standard library, no key)"
    if yfinance_available():
        return "ready (yfinance installed, no key)"
    if entry.id == "yahoo":
        return f"ready (keyless chart endpoint via the standard library; optional: {YFINANCE_INSTALL_HINT})"
    return f"needs the optional package: {YFINANCE_INSTALL_HINT}"


# ── reflection ───────────────────────────────────────────────────


def _public_methods(cls: type) -> dict[str, Callable[..., Any]]:
    return {
        name: member
        for name, member in inspect.getmembers(cls, inspect.isfunction)
        if not name.startswith("_") and name != "describe"
    }


def list_actions(entry: ProviderEntry) -> list[str]:
    """Method names first, then the signal factories that return cards."""
    return [*_public_methods(entry.cls), *entry.factories]


def _annotation_text(annotation: Any) -> str:
    if annotation is inspect.Parameter.empty:
        return ""
    text = annotation if isinstance(annotation, str) else getattr(annotation, "__name__", str(annotation))
    return str(text).replace("typing.", "")


def _query_class(annotation: Any, namespace: Mapping[str, Any]) -> type | None:
    """The dataclass named in an annotation such as ``'KalshiMarketQuery | None'``."""
    if dataclasses.is_dataclass(annotation) and isinstance(annotation, type):
        return annotation
    for token in re.findall(r"[A-Za-z_]\w*", _annotation_text(annotation)):
        candidate = namespace.get(token) or getattr(_providers, token, None)
        if isinstance(candidate, type) and dataclasses.is_dataclass(candidate):
            return candidate
    return None


def _default_text(default: Any) -> Any:
    if default is inspect.Parameter.empty:
        return None
    if isinstance(default, (str, int, float, bool)) or default is None:
        return default
    if isinstance(default, (tuple, list)):
        return list(default)
    return repr(default)


def _dataclass_fields(cls: type) -> list[dict[str, Any]]:
    rows = []
    for field in dataclasses.fields(cls):
        if not field.init:
            continue
        required = field.default is dataclasses.MISSING and field.default_factory is dataclasses.MISSING
        row: dict[str, Any] = {"name": field.name, "type": _annotation_text(field.type)}
        if required:
            row["required"] = True
        elif field.default is not dataclasses.MISSING:
            row["default"] = _default_text(field.default)
        rows.append(row)
    return rows


def _describe_callable(name: str, fn: Callable[..., Any], *, kind: str) -> dict[str, Any]:
    signature = inspect.signature(fn)
    namespace = getattr(inspect.getmodule(fn), "__dict__", {})
    params: list[dict[str, Any]] = []
    for parameter in signature.parameters.values():
        if parameter.name == "self":
            continue
        row: dict[str, Any] = {"name": parameter.name, "type": _annotation_text(parameter.annotation)}
        if parameter.default is inspect.Parameter.empty:
            row["required"] = True
        else:
            row["default"] = _default_text(parameter.default)
        query = _query_class(parameter.annotation, namespace)
        if query is not None:
            # A query object is written flat: {"series_ticker": "KXFED"}, not {"query": {...}}.
            row["fields"] = _dataclass_fields(query)
        params.append(row)
    doc = (inspect.getdoc(fn) or "").strip().split("\n\n", 1)[0]
    described: dict[str, Any] = {"action": name, "kind": kind, "params": params}
    if doc:
        described["doc"] = " ".join(doc.split())[:240]
    return described


def describe_provider(entry: ProviderEntry, *, detail: bool = False) -> dict[str, Any]:
    """The catalogue row. ``detail`` adds every action's parameters."""
    row: dict[str, Any] = {
        "id": entry.id,
        "class": entry.class_name,
        "source": entry.source,
        "what": entry.what,
        "status": provider_status(entry),
    }
    if not detail:
        row["actions"] = list_actions(entry)
        return row
    actions = [
        _describe_callable(name, fn, kind="method") for name, fn in _public_methods(entry.cls).items()
    ]
    actions += [
        _describe_callable(name, getattr(_signals, name), kind="signal cards") for name in entry.factories
    ]
    row["actions"] = actions
    return row


# ── calling ──────────────────────────────────────────────────────


#: Longest list a caller may pass (tickers, series ids, coins …): each item is a request upstream.
MAX_LIST_ITEMS = 50
#: Longest string argument. Symbols, slugs, queries and URLs are all far shorter.
MAX_TEXT_CHARS = 2000

#: Ceilings for integer arguments that size a loop, a page count or a fan-out,
#: by the end of the argument's name; the first match wins. ``None`` marks a
#: value (a timestamp, a strike, a bar width) that is passed through untouched.
#: Anything unrecognised gets :data:`DEFAULT_CEILING`. The callers of this
#: module are remote: one cheap call must not buy thousands of upstream requests.
ARGUMENT_CEILINGS: tuple[tuple[str, int | None], ...] = (
    ("_ts", None), ("timestamp", None), ("strike", None), ("price", None), ("volume", None),
    ("amount", None), ("interval", None), ("fidelity", None), ("year", None), ("effr", None),
    ("lookback_days", 45),
    ("pages", 20), ("page", 1000),
    ("workers", 8),
    ("filings", 40), ("markets", 50), ("per_family", 50), ("depth", 200), ("top", 200),
    ("history_days", 3700),
    ("days", 800), ("weeks", 520), ("months", 120),
    ("limit", 500), ("size", 500), ("count", 500),
)
DEFAULT_CEILING = 10_000

#: Tighter ceilings where one unit is one more request to a rate-limited source
#: (SEC EDGAR fetches a document per filing), keyed ``provider.argument``.
PROVIDER_CEILINGS: dict[str, int] = {"edgar.limit": 40, "edgar.filings": 40}


def argument_ceiling(name: str, scope: str = "") -> int | None:
    """The largest integer accepted for an argument called ``name`` (``None``: no ceiling).

    ``scope`` is the provider id, for the few ceilings that are provider-specific.
    """
    lowered = name.lower()
    if scope and f"{scope}.{lowered}" in PROVIDER_CEILINGS:
        return PROVIDER_CEILINGS[f"{scope}.{lowered}"]
    for suffix, ceiling in ARGUMENT_CEILINGS:
        if lowered.endswith(suffix) or lowered == suffix.lstrip("_"):
            return ceiling
    return DEFAULT_CEILING


def _check_size(name: str, value: Any, scope: str = "") -> None:
    """Refuse an argument sized to turn one call into a flood. Says what the ceiling is."""
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, int):
        ceiling = argument_ceiling(name, scope)
        if ceiling is not None and abs(value) > ceiling:
            raise CatalogError(f"{name}={value if abs(value) < 10**12 else 'that'} is over the ceiling of {ceiling}",
                               hint=f"use {name} <= {ceiling}")
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise CatalogError(f"{name} must be a finite number")
    elif isinstance(value, str):
        if len(value) > MAX_TEXT_CHARS:
            raise CatalogError(f"{name} is too long ({len(value)} characters; at most {MAX_TEXT_CHARS})")
    elif isinstance(value, (list, tuple)):
        if len(value) > MAX_LIST_ITEMS:
            raise CatalogError(f"{name} has {len(value)} items; at most {MAX_LIST_ITEMS} per call",
                               hint="split the list across calls")
        for item in value:
            if isinstance(item, (list, tuple, Mapping)):
                raise CatalogError(f"{name} must be a flat list")
            if isinstance(item, str) and len(item) > MAX_TEXT_CHARS:
                raise CatalogError(f"an item of {name} is too long (at most {MAX_TEXT_CHARS} characters)")
            if isinstance(item, float) and not math.isfinite(item):
                raise CatalogError(f"{name} must hold finite numbers")
            if isinstance(item, int) and not isinstance(item, bool) and abs(item) > 10**15:
                raise CatalogError(f"an item of {name} is out of range")


def _coerce_value(value: Any, annotation: Any, name: str = "", scope: str = "") -> Any:
    """JSON has no tuples and no dates; the providers expect both."""
    _check_size(name or "value", value, scope)
    text = _annotation_text(annotation)
    if isinstance(value, list):
        return tuple(_coerce_value(item, "") for item in value)
    if isinstance(value, str) and re.search(r"\bdate\b", text) and "str" not in text:
        try:
            return date.fromisoformat(value[:10])
        except ValueError as exc:
            raise CatalogError(f"expected an ISO date (YYYY-MM-DD), got {value!r}") from exc
    return value


def _build_query(cls: type, values: Mapping[str, Any], scope: str = "") -> Any:
    fields = {field.name: field for field in dataclasses.fields(cls) if field.init}
    unknown = sorted(set(values) - set(fields))
    if unknown:
        raise CatalogError(
            f"{cls.__name__} has no field {', '.join(unknown)}",
            hint="fields: " + ", ".join(fields),
        )
    try:
        return cls(**{key: _coerce_value(value, fields[key].type, key, scope) for key, value in values.items()})
    except TypeError as exc:
        raise CatalogError(f"cannot build {cls.__name__}: {exc}", hint="fields: " + ", ".join(fields)) from exc


def bind_arguments(fn: Callable[..., Any], params: Mapping[str, Any], *, scope: str = "") -> dict[str, Any]:
    """JSON arguments → keyword arguments for ``fn``.

    A parameter typed as a query dataclass may be given as an object under its
    own name, or — the usual case — flat: the keys that are not parameters of
    ``fn`` become the fields of the query. Arguments that size a loop or a
    fan-out are held to :data:`ARGUMENT_CEILINGS`; ``scope`` is the provider id.
    """
    signature = inspect.signature(fn)
    namespace = getattr(inspect.getmodule(fn), "__dict__", {})
    parameters = {name: p for name, p in signature.parameters.items() if name != "self"}
    remaining = dict(params)
    bound: dict[str, Any] = {}
    query_params: list[tuple[str, type]] = []
    for name, parameter in parameters.items():
        query = _query_class(parameter.annotation, namespace)
        if query is not None:
            query_params.append((name, query))
        if name not in remaining:
            continue
        value = remaining.pop(name)
        if query is not None and isinstance(value, Mapping):
            bound[name] = _build_query(query, value, scope)
        else:
            bound[name] = _coerce_value(value, parameter.annotation, name, scope)
    if remaining:
        open_queries = [(name, query) for name, query in query_params if name not in bound]
        if len(open_queries) == 1:
            name, query = open_queries[0]
            bound[name] = _build_query(query, remaining, scope)
            remaining = {}
    if remaining:
        accepted = [name for name in parameters] + [
            f"{field['name']} ({query.__name__})"
            for _, query in query_params
            for field in _dataclass_fields(query)
        ]
        raise CatalogError(
            f"unknown parameter {', '.join(sorted(remaining))}",
            hint="accepted: " + (", ".join(accepted) or "(none)"),
        )
    missing = [
        name for name, parameter in parameters.items()
        if name not in bound and parameter.default is inspect.Parameter.empty
        and parameter.kind not in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD)
    ]
    if missing:
        raise CatalogError(
            f"missing required parameter {', '.join(missing)}",
            hint="signature: " + _signature_text(fn),
        )
    return bound


def _signature_text(fn: Callable[..., Any]) -> str:
    parameters = [str(p) for name, p in inspect.signature(fn).parameters.items() if name != "self"]
    return f"{fn.__name__}({', '.join(parameters)})"


#: Address ranges a fetched page must not resolve to (the server may be public).
def _is_public_http_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        except ValueError:
            return False
        if not address.is_global:
            return False
    return bool(infos)


def default_action(entry: ProviderEntry) -> str | None:
    """The action used when the caller names none: a factory that needs no arguments."""
    for name in entry.factories:
        required = [
            p for p in inspect.signature(getattr(_signals, name)).parameters.values()
            if p.default is inspect.Parameter.empty
        ]
        if not required:
            return name
    methods = _public_methods(entry.cls)
    for name, fn in methods.items():
        required = [
            p for key, p in inspect.signature(fn).parameters.items()
            if key != "self" and p.default is inspect.Parameter.empty
        ]
        if not required and len(methods) == 1:
            return name
    return None


def invoke(
    entry: ProviderEntry,
    action: str | None,
    params: Mapping[str, Any] | None = None,
    *,
    provider_factory: Callable[[ProviderEntry], Any] | None = None,
    sources_factory: Callable[[], SignalSources] = SignalSources,
    allow_web_fetch: bool = True,
) -> Any:
    """Run one provider method or signal factory and return its raw result.

    A signal factory returns a :class:`SignalOutput`; a method returns whatever
    the provider returns. Bad names and arguments raise :class:`CatalogError`
    with a hint; upstream failures propagate unchanged.
    """
    arguments = dict(params or {})
    name = (action or "").strip() or default_action(entry)
    if not name:
        raise CatalogError(
            f"provider {entry.id!r} needs an action",
            hint="actions: " + ", ".join(list_actions(entry)),
        )
    name = name.removesuffix("()")
    if name in _FACTORY_OWNER or name in signal_factory_names():
        factory = getattr(_signals, name)
        owner = _FACTORY_OWNER.get(name)
        if owner is not None and owner != entry.id:
            raise CatalogError(
                f"{name} belongs to provider {owner!r}, not {entry.id!r}",
                hint=f'call it with provider="{owner}"',
            )
        signal = factory(**bind_arguments(factory, arguments, scope=entry.id))
        output = signal(sources_factory())
        if not isinstance(output, SignalOutput):
            raise CatalogError(f"{name} returned no signal output")
        return output
    methods = _public_methods(entry.cls)
    if name not in methods:
        raise CatalogError(
            f"provider {entry.id!r} has no action {name!r}",
            hint="actions: " + ", ".join(list_actions(entry)),
        )
    if entry.id == "web" and name == "fetch_page":
        target = arguments.get("url") or arguments.get("query")
        if isinstance(target, Mapping):
            target = target.get("url")
        if not allow_web_fetch:
            raise CatalogError(
                "web.fetch_page is disabled on this server",
                hint="use web.search here, or fetch the page with your own browsing tool",
            )
        if not isinstance(target, str) or not _is_public_http_url(target):
            raise CatalogError(
                "web.fetch_page only fetches public http(s) addresses",
                hint="pass a full public URL as params.url",
            )
    bound = bind_arguments(methods[name], arguments, scope=entry.id)
    try:
        instance = provider_factory(entry) if provider_factory is not None else entry.cls()
    except MissingDependencyError:
        raise
    return getattr(instance, name)(**bound)


# ── compaction ───────────────────────────────────────────────────

#: Fields that carry the upstream payload verbatim; never worth the tokens.
_DROPPED_FIELDS = frozenset({"raw", "raw_symbol"})


def _round(value: float) -> float | None:
    if math.isnan(value) or math.isinf(value):
        return None
    if value == 0 or abs(value) >= 1e15:
        return value
    return float(f"{value:.7g}")


def _scalar_properties(value: Any) -> dict[str, Any]:
    """Computed fields (``yes_probability``, ``atm_iv``, ``coverage_note`` …) worth reporting."""
    found: dict[str, Any] = {}
    for name, member in inspect.getmembers(type(value), lambda m: isinstance(m, property)):
        if name.startswith("_"):
            continue
        try:
            result = getattr(value, name)
        except Exception:  # noqa: BLE001 — a property that cannot compute is simply absent
            continue
        if result is None or isinstance(result, (bool, int, float, str)):
            found[name] = result
    return found


_DATE_KEYS = ("date", "end_ts", "timestamp")


def _is_dated(item: Any) -> bool:
    return isinstance(item, Observation) or (
        dataclasses.is_dataclass(item) and any(hasattr(item, key) for key in _DATE_KEYS)
    )


def _date_key(item: Any) -> Any:
    for key in _DATE_KEYS:
        value = getattr(item, key, None)
        if value is not None:
            return value.isoformat() if isinstance(value, (datetime, date)) else value
    return None


def _newest_first(items: Sequence[Any]) -> bool:
    """Whether a dated list runs newest → oldest (Treasury curves, FINRA days) and not the usual way."""
    first, last = _date_key(items[0]), _date_key(items[-1])
    try:
        return first is not None and last is not None and first > last
    except TypeError:
        return False


def compact(
    value: Any,
    *,
    max_items: int = 30,
    truncated: list[str] | None = None,
    _path: str = "result",
    _depth: int = 0,
) -> Any:
    """Reduce a provider result to small, plain JSON.

    Lists longer than ``max_items`` keep their newest rows when they are dated
    (observations, bars, candles: the tail) and their first rows otherwise (a
    ranking: the head). Each cut is described in ``truncated``.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return _round(value)
    if _depth > 9:
        return str(value)[:200]
    if isinstance(value, Observation):
        return [value.date, _round(value.value) if isinstance(value.value, float) else value.value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return compact(value.value, max_items=max_items, truncated=truncated, _path=_path, _depth=_depth + 1)
    if isinstance(value, SignalOutput):
        return {
            "cards": [card.summary_line for card in value.cards],
            "notes": list(value.notes),
        }
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        out: dict[str, Any] = {}
        for field in dataclasses.fields(value):
            if field.name in _DROPPED_FIELDS or field.name.startswith("_"):
                continue
            out[field.name] = compact(
                getattr(value, field.name), max_items=max_items, truncated=truncated,
                _path=f"{_path}.{field.name}", _depth=_depth + 1,
            )
        for name, result in _scalar_properties(value).items():
            if name not in out:
                out[name] = _round(result) if isinstance(result, float) else result
        return out
    if isinstance(value, Mapping):
        return {
            str(key): compact(inner, max_items=max_items, truncated=truncated,
                              _path=f"{_path}.{key}", _depth=_depth + 1)
            for key, inner in value.items()
            if str(key) not in _DROPPED_FIELDS
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
        if len(items) > max_items:
            dated = _is_dated(items[-1]) and _is_dated(items[0])
            # Newest rows are the tail of an oldest-first series and the head of a newest-first one.
            keep_tail = dated and not _newest_first(items)
            if truncated is not None:
                truncated.append(
                    f"{_path}: {'newest' if dated else 'first'} {max_items} of {len(items)} rows"
                )
            items = items[-max_items:] if keep_tail else items[:max_items]
        return [
            compact(item, max_items=max_items, truncated=truncated, _path=f"{_path}[]", _depth=_depth + 1)
            for item in items
        ]
    return str(value)[:500]

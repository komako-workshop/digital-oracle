from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from .http import JsonHttpClient, TextHttpClient, UrllibJsonClient


class SnapshotMissError(LookupError):
    pass


def _normalize_value(value: object) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {
            str(key): _normalize_value(inner_value)
            for key, inner_value in sorted(value.items(), key=lambda item: str(item[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_normalize_value(item) for item in value]
    return str(value)


def _normalize_params(params: Mapping[str, object] | None) -> dict[str, Any]:
    if not params:
        return {}
    return {
        str(key): _normalize_value(value)
        for key, value in sorted(params.items(), key=lambda item: str(item[0]))
    }


def _request_key(
    kind: str,
    url: str,
    params: Mapping[str, object] | None,
    body: object = None,
) -> str:
    normalized = {
        "kind": kind,
        "url": url,
        "params": _normalize_params(params),
    }
    # Only POSTs carry a body; leaving the key out keeps GET snapshots recorded
    # by earlier versions addressable.
    if body is not None:
        normalized["body"] = _normalize_value(body)
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"))


def _snapshot_filename(
    kind: str,
    url: str,
    params: Mapping[str, object] | None,
    body: object = None,
) -> str:
    parsed = urlparse(url)
    tail = Path(parsed.path).name or "root"
    safe_tail = "".join(character if character.isalnum() else "_" for character in tail).strip("_") or "root"
    digest = hashlib.sha1(_request_key(kind, url, params, body).encode("utf-8")).hexdigest()[:12]
    return f"{kind}__{safe_tail}__{digest}.json"


@dataclass(frozen=True)
class SnapshotEnvelope:
    kind: str
    request: dict[str, Any]
    response: Any
    captured_at: str

    def to_json(self) -> str:
        return json.dumps(
            {
                "kind": self.kind,
                "request": self.request,
                "response": self.response,
                "captured_at": self.captured_at,
            },
            ensure_ascii=True,
            indent=2,
            sort_keys=True,
        )


class RecordingHttpClient:
    def __init__(
        self,
        snapshot_dir: str | Path,
        *,
        json_client: JsonHttpClient | None = None,
        text_client: TextHttpClient | None = None,
    ):
        default_client = UrllibJsonClient()
        self.snapshot_dir = Path(snapshot_dir)
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self.json_client = json_client or default_client
        self.text_client = text_client or default_client

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        payload = self.json_client.get_json(url, params=params)
        self._write_snapshot(kind="json", url=url, params=params, response=payload)
        return payload

    def get_text(self, url: str, *, params: Mapping[str, object] | None = None) -> str:
        payload = self.text_client.get_text(url, params=params)
        self._write_snapshot(kind="text", url=url, params=params, response=payload)
        return payload

    def post_json(
        self, url: str, payload: object, *, params: Mapping[str, object] | None = None
    ) -> Any:
        response = self.json_client.post_json(url, payload, params=params)  # type: ignore[attr-defined]
        self._write_snapshot(kind="post", url=url, params=params, response=response, body=payload)
        return response

    def _write_snapshot(
        self,
        *,
        kind: str,
        url: str,
        params: Mapping[str, object] | None,
        response: Any,
        body: object = None,
    ) -> None:
        request: dict[str, Any] = {
            "url": url,
            "params": _normalize_params(params),
        }
        if body is not None:
            request["body"] = _normalize_value(body)
        envelope = SnapshotEnvelope(
            kind=kind,
            request=request,
            response=response,
            captured_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        )
        path = self.snapshot_dir / _snapshot_filename(kind, url, params, body)
        path.write_text(envelope.to_json())


class ReplayHttpClient:
    def __init__(self, snapshot_dir: str | Path):
        self.snapshot_dir = Path(snapshot_dir)
        self.snapshots: dict[str, Any] = {}
        self._load_snapshots()

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        key = _request_key("json", url, params)
        if key not in self.snapshots:
            raise SnapshotMissError(f"missing json snapshot for {url} {dict(_normalize_params(params))}")
        return self.snapshots[key]

    def get_text(self, url: str, *, params: Mapping[str, object] | None = None) -> str:
        key = _request_key("text", url, params)
        if key not in self.snapshots:
            raise SnapshotMissError(f"missing text snapshot for {url} {dict(_normalize_params(params))}")
        response = self.snapshots[key]
        if not isinstance(response, str):
            raise SnapshotMissError(f"snapshot for {url} is not a text payload")
        return response

    def post_json(
        self, url: str, payload: object, *, params: Mapping[str, object] | None = None
    ) -> Any:
        key = _request_key("post", url, params, payload)
        if key not in self.snapshots:
            raise SnapshotMissError(f"missing post snapshot for {url} {_normalize_value(payload)}")
        return self.snapshots[key]

    def _load_snapshots(self) -> None:
        if not self.snapshot_dir.exists():
            return
        for path in sorted(self.snapshot_dir.rglob("*.json")):
            try:
                payload = json.loads(path.read_text())
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, Mapping):
                continue
            kind = payload.get("kind")
            request = payload.get("request")
            if not isinstance(kind, str) or not isinstance(request, Mapping):
                continue
            url = request.get("url")
            params = request.get("params")
            if not isinstance(url, str):
                continue
            if params is not None and not isinstance(params, Mapping):
                continue
            key = _request_key(
                kind, url, params if isinstance(params, Mapping) else None, request.get("body")
            )
            self.snapshots[key] = payload.get("response")


# ════════════════════════════════════════════════════════════════
# Preset topic snapshots (v1.2)
#
# Above: recording and replaying raw HTTP payloads. Below: a different kind of
# snapshot — one call that gathers a curated set of market signals for a
# question ("is a recession priced?") and returns them as deterministic cards.
# ════════════════════════════════════════════════════════════════

import time as _time
from dataclasses import field as _field
from datetime import date as _date
from typing import Callable, Sequence

from . import cards as _cards
from . import signals as _signals
from .cards import SignalCard, format_cards_for_prompt
from .concurrent import gather
from .providers._series import Observation
from .signals import SignalFn, SignalOutput, SignalSources

SeriesMap = Mapping[str, Sequence[Observation]]
DerivedFn = Callable[[SeriesMap, "_date | None"], "SignalCard | None"]


def _series(series: SeriesMap, key: str) -> Sequence[Observation]:
    return series.get(key) or ()


def _derive_2s10s(series: SeriesMap, today: _date | None) -> SignalCard | None:
    return _cards.curve_2s10s_card(_series(series, "fred:T10Y2Y"), today=today)


def _derive_breakeven(series: SeriesMap, today: _date | None) -> SignalCard | None:
    return _cards.breakeven_inflation_card(_series(series, "fred:T10YIE"), today=today)


def _derive_real_yield(series: SeriesMap, today: _date | None) -> SignalCard | None:
    return _cards.real_yield_card(_series(series, "fred:DFII10"), today=today)


def _derive_hy_oas(series: SeriesMap, today: _date | None) -> SignalCard | None:
    return _cards.hy_oas_card(_series(series, "fred:BAMLH0A0HYM2"), today=today)


def _derive_vix_term(series: SeriesMap, today: _date | None) -> SignalCard | None:
    return _cards.vix_term_structure_card(
        _series(series, "cboe:VIX"), _series(series, "cboe:VIX3M"), today=today
    )


def _derive_copper_gold(series: SeriesMap, today: _date | None) -> SignalCard | None:
    return _cards.copper_gold_card(_series(series, "yahoo:HG=F"), _series(series, "yahoo:GC=F"), today=today)


def _derive_gold_silver(series: SeriesMap, today: _date | None) -> SignalCard | None:
    return _cards.gold_silver_card(_series(series, "yahoo:GC=F"), _series(series, "yahoo:SI=F"), today=today)


def _derive_hyg_ief(series: SeriesMap, today: _date | None) -> SignalCard | None:
    return _cards.hyg_ief_card(_series(series, "yahoo:HYG"), _series(series, "yahoo:IEF"), today=today)


def _derive_cn_us_spread(series: SeriesMap, today: _date | None) -> SignalCard | None:
    return _cards.cn_us_10y_spread_card(
        _series(series, "china:cgb10y"), _series(series, "fred:DGS10"), today=today
    )


def _derive_net_liquidity(series: SeriesMap, today: _date | None) -> SignalCard | None:
    return _cards.net_liquidity_card(
        _series(series, "treasury:tga"),
        _series(series, "nyfed:rrp"),
        _series(series, "fred:WALCL") or None,
        today=today,
    )


def _derive_brent_wti(series: SeriesMap, today: _date | None) -> SignalCard | None:
    brent, wti = _series(series, "yahoo:BZ=F"), _series(series, "yahoo:CL=F")
    spread = _cards.combine_series([brent, wti], lambda top, bottom: top - bottom)
    if not spread:
        return None
    return _cards.series_card(
        "brent_wti_spread", "Yahoo BZ=F/CL=F", "Brent minus WTI spread", spread, "USD", today=today,
        deadband=0.25,
        context="seaborne crude over landlocked US crude: widening = a supply shock outside the US "
                "or export bottlenecks, narrowing = US barrels clearing freely",
    )


def _derive_defi_sofr(series: SeriesMap, today: _date | None) -> SignalCard | None:
    return _cards.defi_sofr_spread_card(
        _series(series, "defi:stable_apy"), _series(series, "fred:SOFR"), today=today
    )


@dataclass(frozen=True)
class Topic:
    id: str
    title: str
    question: str
    description: str
    signals: Mapping[str, SignalFn]
    derived: tuple[DerivedFn, ...] = ()

    @property
    def signal_names(self) -> tuple[str, ...]:
        return tuple(self.signals)


def _price(symbol: str, title: str, **kwargs: Any) -> SignalFn:
    return _signals.yahoo_signal(symbol, title, **kwargs)


def _input(symbol: str) -> SignalFn:
    """A Yahoo series fetched only as an input to a derived ratio card."""
    return _signals.yahoo_signal(symbol, symbol, card=False)


def _real(symbol: str) -> SignalFn:
    """A whitelisted real-asset proxy (TTF gas, dry bulk, uranium, SKEW)."""
    return _signals.real_asset_signal(symbol)


def _build_topics() -> dict[str, Topic]:
    fred = _signals.fred_signal
    topics = [
        Topic(
            id="recession",
            title="US recession risk",
            question="Is a US recession being priced?",
            description="Curve slope, credit spreads, the Sahm rule, GDPNow, financial conditions, "
                        "copper/gold, dry-bulk freight, Zillow rents and home values, and the recession "
                        "contract set against the crowd forecast.",
            signals={
                "curve": fred("T10Y2Y", card=False),
                "hy_oas": fred("BAMLH0A0HYM2", card=False),
                "ig_oas": fred("BAMLC0A0CM"),
                "sahm": fred("SAHMREALTIME"),
                "gdpnow": fred("GDPNOW"),
                "nfci": fred("NFCI"),
                "volatility": _signals.cboe_volatility_signal(indexes=("VIX",)),
                "copper": _input("HG=F"),
                "gold": _input("GC=F"),
                "hyg": _input("HYG"),
                "ief": _input("IEF"),
                "polymarket": _signals.polymarket_signal("US recession", label="Recession market", max_markets=2),
                "crowd": _signals.crowd_forecast_signal("US recession", label="Recession crowd forecast"),
                "housing": _signals.zillow_signal(),
                "dry_bulk": _real("BDRY"),
            },
            derived=(_derive_2s10s, _derive_hy_oas, _derive_vix_term, _derive_copper_gold, _derive_hyg_ief),
        ),
        Topic(
            id="fed_rates",
            title="Fed policy path",
            question="What is the market pricing for the Fed?",
            description="Fed funds futures path, overnight rates, the 2-year yield, breakevens, real "
                        "yields, 2Y auction demand, Treasury positioning, Zillow asking rents (shelter "
                        "inflation ahead of the CPI) and the Kalshi Fed market.",
            signals={
                "fed_path": _signals.fed_path_signal(),
                "liquidity": _signals.nyfed_liquidity_signal(),
                "ust_2y": fred("DGS2"),
                "curve": fred("T10Y2Y", card=False),
                "breakeven": fred("T10YIE", card=False),
                "forward_inflation": fred("T5YIFR"),
                "real_yield": fred("DFII10", card=False),
                "auction_2y": _signals.auction_signal("2Y"),
                "positioning_2y": _signals.cftc_tff_signal("ZT"),
                "kalshi": _signals.kalshi_signal("KXFED", label="Kalshi Fed funds"),
                "polymarket": _signals.polymarket_signal("Fed decision", label="Fed market", max_markets=2),
                "rents": _signals.zillow_signal(home_values=False),
            },
            derived=(_derive_2s10s, _derive_breakeven, _derive_real_yield),
        ),
        Topic(
            id="gold",
            title="Gold",
            question="What is driving gold, and is the move crowded?",
            description="Gold and silver prices, the Shanghai premium over COMEX, real yields, "
                        "breakevens, speculative positioning, the dollar and the 24x7 gold perpetual.",
            signals={
                "gold": _price("GC=F", "Gold futures (front month)"),
                "silver": _price("SI=F", "Silver futures (front month)"),
                "copper": _input("HG=F"),
                "real_yield": fred("DFII10", card=False),
                "breakeven": fred("T10YIE", card=False),
                "cot_gold": _signals.cftc_cot_signal("GOLD"),
                "dollar_positioning": _signals.cftc_tff_signal("DX"),
                "gold_perp": _signals.hyperliquid_perp_signal("GOLD", title="Gold perpetual (24x7) mark price"),
                "shanghai_gold": _signals.shanghai_gold_signal(),
            },
            derived=(_derive_real_yield, _derive_breakeven, _derive_gold_silver, _derive_copper_gold),
        ),
        Topic(
            id="btc_crypto",
            title="Bitcoin & crypto",
            question="Is leverage or real money driving crypto?",
            description="BTC price, cross-exchange funding, aggregated perp open interest (OKX, Bybit, "
                        "Binance), on-chain dollar lending rates against SOFR, hashrate and fees, "
                        "stablecoin mint/burn, DeFi TVL, CME positioning and dollar liquidity.",
            signals={
                "btc": _price("BTC-USD", "Bitcoin spot"),
                "funding": _signals.hyperliquid_funding_signal(("BTC", "ETH", "SOL")),
                "btc_perp": _signals.hyperliquid_perp_signal("BTC", title="BTC perpetual mark price"),
                "stablecoins": _signals.stablecoin_signal(),
                "tvl": _signals.defi_tvl_signal(),
                "cme_positioning": _signals.cftc_tff_signal("BTC"),
                "liquidity": _signals.nyfed_liquidity_signal(),
                "tga": _signals.tga_signal(),
                "fed_assets": fred("WALCL", card=False),
                "polymarket": _signals.polymarket_signal("What price will Bitcoin hit", label="Bitcoin market", max_markets=2),
                "perp_oi": _signals.crypto_oi_signal(("BTC", "ETH", "SOL")),
                "defi_rates": _signals.defi_yield_signal(),
                "sofr": fred("SOFR", card=False),
                "mining": _signals.btc_mining_signal(),
            },
            derived=(_derive_net_liquidity, _derive_defi_sofr),
        ),
        Topic(
            id="ai_bubble",
            title="AI bubble",
            question="Is AI a bubble? What do the prices of compute and of a token say?",
            description="Live GPU rental prices on the spot marketplaces (H100 / A100 / RTX 4090) and "
                        "across clouds (H100 / H200 / B200), frontier LLM token prices, NVDA price and "
                        "24x7 perp, short-sale pressure, insider selling, Nasdaq positioning and credit spreads.",
            signals={
                "gpu_spot": _signals.gpu_spot_signal(),
                "gpu_cloud": _signals.gpu_cloud_signal(),
                "token_prices": _signals.token_price_signal(),
                "nvda": _price("NVDA", "NVIDIA share price"),
                "smh": _price("SMH", "Semiconductor ETF (SMH)"),
                "nvda_perp": _signals.hyperliquid_perp_signal("NVDA", title="NVDA perpetual (24x7) mark price"),
                "nvda_short": _signals.finra_short_signal("NVDA"),
                "nvda_insiders": _signals.form4_signal("NVDA"),
                "nasdaq_positioning": _signals.cftc_tff_signal("NQ"),
                "volatility": _signals.cboe_volatility_signal(indexes=("VIX", "SKEW")),
                "hy_oas": fred("BAMLH0A0HYM2", card=False),
                "polymarket": _signals.polymarket_signal("AI bubble", label="AI market"),
            },
            derived=(_derive_vix_term, _derive_hy_oas),
        ),
        Topic(
            id="china_macro",
            title="China macro",
            question="What are China's own markets saying about growth and the yuan?",
            description="CGB yields, the yuan fixing and CNH/CNY spread, iron ore and rebar, the main "
                        "contracts for container freight, lithium, hogs and Shanghai copper, the Shanghai "
                        "gold premium, margin leverage, copper and the CN-US yield gap.",
            signals={
                "china": _signals.china_macro_signal(),
                "china_futures": _signals.china_futures_signal(("EC", "LC", "LH", "RB", "CU")),
                "shanghai_gold": _signals.shanghai_gold_signal(),
                "ust_10y": fred("DGS10"),
                "copper": _price("HG=F", "Copper futures (front month)"),
                "china_etf": _price("FXI", "China large-cap ETF (FXI)"),
                "hang_seng": _price("^HSI", "Hang Seng index", unit="pts"),
            },
            derived=(_derive_cn_us_spread,),
        ),
        Topic(
            id="us_equities",
            title="US equities",
            question="How stretched is US equity risk?",
            description="S&P 500 level, VIX family and term structure, put/call, VIX futures, "
                        "S&P and Nasdaq positioning, Fear & Greed, credit and liquidity.",
            signals={
                "spx": _price("^GSPC", "S&P 500 index", unit="pts"),
                "volatility": _signals.cboe_volatility_signal(indexes=("VIX", "SKEW", "VVIX")),
                "put_call": _signals.cboe_put_call_signal(),
                "vx_futures": _signals.cboe_vx_futures_signal(),
                "sp500_positioning": _signals.cftc_tff_signal("ES"),
                "nasdaq_positioning": _signals.cftc_tff_signal("NQ"),
                "fear_greed": _signals.fear_greed_signal(),
                "spy_short": _signals.finra_short_signal("SPY"),
                "hy_oas": fred("BAMLH0A0HYM2", card=False),
                "nfci": fred("NFCI"),
                "hyg": _input("HYG"),
                "ief": _input("IEF"),
                "liquidity": _signals.nyfed_liquidity_signal(),
                "tga": _signals.tga_signal(),
                "fed_assets": fred("WALCL", card=False),
            },
            derived=(_derive_vix_term, _derive_hy_oas, _derive_hyg_ief, _derive_net_liquidity),
        ),
        Topic(
            id="geopolitics",
            title="Geopolitical risk",
            question="Is geopolitical risk being priced, or just talked about?",
            description="Oil, European gas, gold, defense stocks, tail-risk pricing, dollar and yen "
                        "positioning, and the conflict contracts on Polymarket.",
            signals={
                "brent": _price("BZ=F", "Brent crude futures (front month)"),
                "ttf_gas": _real("TTF=F"),
                "gold": _price("GC=F", "Gold futures (front month)"),
                "silver": _input("SI=F"),
                "copper": _input("HG=F"),
                "defense": _price("ITA", "US aerospace & defense ETF (ITA)"),
                "volatility": _signals.cboe_volatility_signal(indexes=("VIX", "SKEW")),
                "dollar_positioning": _signals.cftc_tff_signal("DX"),
                "yen_positioning": _signals.cftc_tff_signal("6J"),
                "polymarket_ceasefire": _signals.polymarket_signal("ceasefire", label="Conflict market"),
                "polymarket_taiwan": _signals.polymarket_signal("China Taiwan", label="Taiwan market"),
            },
            derived=(_derive_vix_term, _derive_gold_silver, _derive_copper_gold),
        ),
        Topic(
            id="energy_shipping",
            title="Energy, shipping & nuclear",
            question="What are energy, freight and uranium pricing: supply shock, demand, or calm?",
            description="Brent and WTI, European (TTF) and US gas, dry-bulk freight, the Shanghai "
                        "container-freight and crude contracts, physical uranium, crude positioning and "
                        "tail-risk pricing.",
            signals={
                "brent": _price("BZ=F", "Brent crude futures (front month)"),
                "wti": _price("CL=F", "WTI crude futures (front month)"),
                "ttf_gas": _real("TTF=F"),
                "henry_hub": _price("NG=F", "Henry Hub natural gas futures (front month)", unit="USD/MMBtu"),
                "dry_bulk": _real("BDRY"),
                "china_freight": _signals.china_futures_signal(("EC", "SC")),
                "uranium": _real("SRUUF"),
                "uranium_miners": _price("URA", "Uranium miners ETF (URA)"),
                "tankers": _price("BWET", "Crude tanker freight futures ETF (BWET)"),
                "skew": _real("^SKEW"),
                "volatility": _signals.cboe_volatility_signal(indexes=("VIX",)),
                "crude_positioning": _signals.cftc_cot_signal("CRUDE OIL"),
            },
            derived=(_derive_vix_term, _derive_brent_wti),
        ),
    ]
    return {topic.id: topic for topic in topics}


TOPICS: dict[str, Topic] = _build_topics()

_TOPIC_ALIASES = {
    "fed": "fed_rates", "rates": "fed_rates", "fomc": "fed_rates",
    "btc": "btc_crypto", "bitcoin": "btc_crypto", "crypto": "btc_crypto",
    "ai": "ai_bubble", "aibubble": "ai_bubble",
    "china": "china_macro", "cn": "china_macro",
    "equities": "us_equities", "stocks": "us_equities", "spx": "us_equities", "sp500": "us_equities",
    "geopolitical": "geopolitics", "war": "geopolitics",
    "xau": "gold",
    "energy": "energy_shipping", "shipping": "energy_shipping", "freight": "energy_shipping",
    "oil": "energy_shipping", "gas": "energy_shipping", "uranium": "energy_shipping",
    "nuclear": "energy_shipping", "energyshipping": "energy_shipping",
}


def list_topics() -> list[Topic]:
    """Every preset topic, in a stable order."""
    return list(TOPICS.values())


def resolve_topic(topic: str) -> Topic:
    """Look a topic up by id or alias (``"btc"`` → ``btc_crypto``, ``"ai-bubble"`` → ``ai_bubble``)."""
    cleaned = topic.strip().lower().replace("-", "_").replace(" ", "_")
    key = cleaned if cleaned in TOPICS else _TOPIC_ALIASES.get(cleaned.replace("_", ""), cleaned)
    if key not in TOPICS:
        raise ValueError(f"unknown topic {topic!r}; choose one of: {', '.join(TOPICS)}")
    return TOPICS[key]


@dataclass
class SnapshotResult:
    """What ``snapshot(topic)`` returns: cards, derived cards and what went wrong."""

    topic: str
    title: str
    question: str
    generated_at: str
    cards: list[SignalCard] = _field(default_factory=list)
    derived_cards: list[SignalCard] = _field(default_factory=list)
    #: Signal label → error message, for every signal that could not be fetched.
    errors: dict[str, str] = _field(default_factory=dict)
    notes: list[str] = _field(default_factory=list)
    elapsed_seconds: float = 0.0

    @property
    def all_cards(self) -> list[SignalCard]:
        return [*self.cards, *self.derived_cards]

    @property
    def stale_cards(self) -> list[SignalCard]:
        return [card for card in self.all_cards if card.stale]

    def card(self, card_id: str) -> SignalCard | None:
        for card in self.all_cards:
            if card.id == card_id:
                return card
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic": self.topic,
            "title": self.title,
            "question": self.question,
            "generated_at": self.generated_at,
            "elapsed_seconds": round(self.elapsed_seconds, 2),
            "cards": [card.to_dict() for card in self.cards],
            "derived_cards": [card.to_dict() for card in self.derived_cards],
            "errors": dict(self.errors),
            "notes": list(self.notes),
        }

    def to_prompt(self) -> str:
        """Cards only, formatted for pasting into a model prompt."""
        sections = [format_cards_for_prompt(self.cards)]
        if self.derived_cards:
            sections.append(
                "DERIVED CROSS-MARKET CARDS\n" + format_cards_for_prompt(self.derived_cards, header=False)
            )
        if self.errors:
            sections.append(
                "UNAVAILABLE (do not guess these): " + "; ".join(f"{k} ({v})" for k, v in self.errors.items())
            )
        return "\n\n".join(sections)

    def to_markdown(self) -> str:
        stale = len(self.stale_cards)
        lines = [
            f"# Digital Oracle snapshot: {self.title}",
            "",
            f"**{self.question}**",
            "",
            f"Generated {self.generated_at} in {self.elapsed_seconds:.1f}s · "
            f"{len(self.cards)} signal cards · {len(self.derived_cards)} derived · "
            f"{stale} stale · {len(self.errors)} unavailable",
            "",
            "Every number below was computed in code with its data date attached. "
            "`[STALE]` marks a value older than its source normally publishes; "
            "`flat` means the change is inside the noise band.",
            "",
            "## Signal cards",
            "",
        ]
        lines += [f"- {card.summary_line}" for card in self.cards] or ["- (none)"]
        if self.derived_cards:
            lines += ["", "## Derived cross-market cards", ""]
            lines += [f"- {card.summary_line}" for card in self.derived_cards]
        if self.errors:
            lines += ["", "## Unavailable signals", ""]
            lines += [f"- `{label}`: {message}" for label, message in self.errors.items()]
        if self.notes:
            lines += ["", "## Notes", ""]
            lines += [f"- {note}" for note in self.notes]
        return "\n".join(lines) + "\n"


def _error_text(exc: BaseException) -> str:
    text = " ".join(f"{type(exc).__name__}: {exc}".split())
    return text if len(text) <= 220 else text[:219] + "…"


def snapshot(
    topic: str,
    *,
    sources: SignalSources | None = None,
    timeout_seconds: float | None = 75.0,
    max_workers: int = 12,
    today: _date | None = None,
) -> SnapshotResult:
    """Gather a preset topic's signals in parallel and return deterministic cards.

    ``topic`` is one of :func:`list_topics` (``recession``, ``fed_rates``,
    ``gold``, ``btc_crypto``, ``ai_bubble``, ``china_macro``, ``us_equities``,
    ``geopolitics``, ``energy_shipping``). A signal that fails or times out never fails the
    snapshot: it is listed in ``errors`` and the rest is returned. Derived
    cards are computed from whatever input series did arrive.

    ``sources`` lets a caller reuse providers (and their caches) across
    snapshots, or inject fakes. ``today`` pins the staleness reference date.
    """
    playbook = resolve_topic(topic)
    active = sources or SignalSources(today=today)
    if today is not None and active.today is None:
        active.today = today
    reference_day = active.today

    started = _time.monotonic()
    outcome = gather(
        {label: (lambda fn=fn: fn(active)) for label, fn in playbook.signals.items()},
        max_workers=max_workers,
        timeout_seconds=timeout_seconds,
    )

    result = SnapshotResult(
        topic=playbook.id,
        title=playbook.title,
        question=playbook.question,
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    merged: dict[str, Sequence[Observation]] = {}
    seen_ids: set[str] = set()
    # Iterate in playbook order, not completion order, so output is stable.
    for label in playbook.signals:
        if label in outcome.errors:
            result.errors[label] = _error_text(outcome.errors[label])
            continue
        output = outcome.results.get(label)
        if not isinstance(output, SignalOutput):
            result.errors[label] = "signal returned no output"
            continue
        for card in output.cards:
            if card.id not in seen_ids:
                seen_ids.add(card.id)
                result.cards.append(card)
        merged.update(output.series)
        for note in output.notes:
            if note not in result.notes:
                result.notes.append(note)

    for build in playbook.derived:
        try:
            card = build(merged, reference_day)
        except Exception as exc:  # noqa: BLE001 — a derived card is never fatal
            result.errors[f"derived:{getattr(build, '__name__', 'card').lstrip('_')}"] = _error_text(exc)
            continue
        if card is not None and card.id not in seen_ids:
            seen_ids.add(card.id)
            result.derived_cards.append(card)

    result.elapsed_seconds = _time.monotonic() - started
    return result

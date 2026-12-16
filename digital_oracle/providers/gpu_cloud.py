"""Multi-cloud GPU rental prices: the on-demand rate card across dozens of clouds.

:mod:`gpu_spot` reads two open marketplaces (Vast.ai, Akash): a thin, fast
spot market. This provider reads the other half of the picture. UnitedCompute
tracks the published on-demand price of some 80 GPU models across about 65
clouds — neoclouds, marketplaces and hyperscalers — and serves it as keyless
JSON. For one model that is a distribution over *providers*: the cheapest
cloud, the median cloud, and how many have stock.

Set against the spot marketplaces it answers a sharper question than either
alone: is the gap between the peer-to-peer floor and the cloud rate card
closing (a glut reaching list prices) or widening (spot dumping while
contracts hold)?

Caveats, repeated on every result: these are **list prices**, one row per
provider and tier, not volume-weighted; reserved and enterprise pricing is not
in them; and the feed has no history, so a card is a level, never a trend.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.concurrent import gather
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float, _coerce_int
from ._series import percentile
from .base import ProviderError, ProviderParseError, SignalProvider

UNITED_COMPUTE_GPUS_URL = "https://unitedcompute.ai/api/v1/gpus"
UNITED_COMPUTE_OFFERS_URL = "https://unitedcompute.ai/api/v1/offers"

GPU_CLOUD_TTL_SECONDS = 300.0

CLOUD_CAVEAT = (
    "On-demand list prices, one row per provider and tier: not volume-weighted, no reserved "
    "or enterprise pricing, no history. Judge the level against the number of clouds in stock."
)

#: Canonical model → UnitedCompute GPU id. The SXM form factor is the
#: datacenter build the big clusters are made of.
CLOUD_GPU_IDS: dict[str, str] = {
    "H100": "h100-sxm-80gb",
    "H200": "h200-sxm-141gb",
    "B200": "b200-sxm-180gb",
    "A100": "a100-sxm-80gb",
    "RTX 4090": "rtx-4090-24gb",
    "RTX 5090": "rtx-5090-32gb",
}

DEFAULT_CLOUD_MODELS: tuple[str, ...] = ("H100", "H200", "B200")


@dataclass(frozen=True)
class GpuCloudOffer:
    provider_id: str
    provider_name: str
    cloud_type: str  # "datacenter" | "community"
    price_per_gpu_hour: float
    in_stock: bool


@dataclass(frozen=True)
class GpuCloudQuote:
    """On-demand price distribution for one GPU model across clouds."""

    model: str  # canonical: "H100"
    gpu_id: str  # "h100-sxm-80gb"
    gpu_name: str  # "H100 SXM"
    vram_gb: int | None
    median: float | None  # USD per GPU-hour
    low: float | None
    high: float | None
    p25: float | None
    p75: float | None
    n: int  # in-stock on-demand offers behind the quote
    providers: int  # distinct clouds among them
    cheapest_provider: str
    datacenter_median: float | None
    community_low: float | None
    as_of: str  # the feed's own ``updated_at``
    feed_stale: bool = False  # UnitedCompute's own flag
    offers: tuple[GpuCloudOffer, ...] = ()

    @property
    def is_thin(self) -> bool:
        """Fewer than 5 clouds in stock: treat the level as indicative only."""
        return self.providers < 5

    @property
    def spread_pct(self) -> float | None:
        """How far the median cloud sits above the cheapest one, in percent."""
        if not self.low or self.median is None:
            return None
        return (self.median / self.low - 1.0) * 100.0


@dataclass(frozen=True)
class GpuCloudSummary:
    """One row of the feed's index: a GPU model and its cheapest prices."""

    gpu_id: str
    name: str
    vram_gb: int | None
    gpu_class: str
    cheapest: float | None
    cheapest_provider_id: str
    cheapest_datacenter: float | None
    cheapest_community: float | None
    cheapest_spot: float | None
    offers_in_stock: int
    offers_total: int
    providers_in_stock: int


@dataclass(frozen=True)
class GpuCloudSnapshot:
    as_of: str
    quotes: tuple[GpuCloudQuote, ...]
    errors: tuple[tuple[str, str], ...] = ()
    caveat: str = CLOUD_CAVEAT

    def quote(self, model: str) -> GpuCloudQuote | None:
        wanted = canonical_cloud_model(model)
        for quote in self.quotes:
            if quote.model == wanted:
                return quote
        return None


def canonical_cloud_model(model: str) -> str:
    """``"h100"`` / ``"H100 SXM"`` / ``"h100-sxm-80gb"`` → ``"H100"``."""
    cleaned = " ".join(model.strip().upper().replace("-", " ").split())
    compact = cleaned.replace(" ", "")
    for name, gpu_id in CLOUD_GPU_IDS.items():
        if compact in (name.replace(" ", ""), gpu_id.upper().replace("-", "")):
            return name
    for name in CLOUD_GPU_IDS:
        if compact.startswith(name.replace(" ", "")) and "SXM" in compact:
            return name
    if compact in ("4090", "5090"):
        return f"RTX {compact}"
    return cleaned


def _payload_list(payload: Any, key: str) -> list[Any]:
    if not isinstance(payload, Mapping) or not isinstance(payload.get(key), list):
        raise ProviderParseError(f"expected UnitedCompute payload.{key} to be a list")
    return payload[key]


def summarize_cloud_offers(payload: Any, *, model: str, gpu_id: str) -> GpuCloudQuote | None:
    """In-stock on-demand offers for ``gpu_id`` → a per-GPU price distribution."""
    offers: list[GpuCloudOffer] = []
    gpu_name, vram = "", None
    for raw in _payload_list(payload, "offers"):
        if not isinstance(raw, Mapping) or raw.get("gpu_id") != gpu_id:
            continue
        if raw.get("pricing") not in (None, "on_demand") or raw.get("in_stock") is False:
            continue
        if str(raw.get("currency") or "USD").upper() != "USD":
            continue
        price = _coerce_float(raw.get("price_per_hour"))
        count = _coerce_float(raw.get("gpu_count")) or 1.0
        if price is None or price <= 0 or count <= 0:
            continue
        gpu_name = gpu_name or str(raw.get("gpu_name") or "")
        vram = vram if vram is not None else _coerce_int(raw.get("vram_gb"))
        offers.append(
            GpuCloudOffer(
                provider_id=str(raw.get("provider_id") or ""),
                provider_name=str(raw.get("provider_name") or raw.get("provider_id") or ""),
                cloud_type=str(raw.get("cloud_type") or ""),
                price_per_gpu_hour=price / count,
                in_stock=True,
            )
        )
    if not offers:
        return None
    offers.sort(key=lambda offer: offer.price_per_gpu_hour)
    prices = [offer.price_per_gpu_hour for offer in offers]
    datacenter = sorted(o.price_per_gpu_hour for o in offers if o.cloud_type == "datacenter")
    community = sorted(o.price_per_gpu_hour for o in offers if o.cloud_type == "community")
    updated = payload.get("updated_at") if isinstance(payload, Mapping) else None
    return GpuCloudQuote(
        model=model,
        gpu_id=gpu_id,
        gpu_name=gpu_name or model,
        vram_gb=vram,
        median=percentile(prices, 0.5),
        low=prices[0],
        high=prices[-1],
        p25=percentile(prices, 0.25),
        p75=percentile(prices, 0.75),
        n=len(offers),
        providers=len({offer.provider_id for offer in offers}),
        cheapest_provider=offers[0].provider_name,
        datacenter_median=percentile(datacenter, 0.5),
        community_low=community[0] if community else None,
        as_of=updated if isinstance(updated, str) else "",
        feed_stale=bool(payload.get("stale")) if isinstance(payload, Mapping) else False,
        offers=tuple(offers),
    )


def parse_gpu_index(payload: Any) -> list[GpuCloudSummary]:
    rows: list[GpuCloudSummary] = []
    for raw in _payload_list(payload, "gpus"):
        if not isinstance(raw, Mapping) or not isinstance(raw.get("id"), str):
            continue
        rows.append(
            GpuCloudSummary(
                gpu_id=raw["id"],
                name=str(raw.get("name") or raw["id"]),
                vram_gb=_coerce_int(raw.get("vram_gb")),
                gpu_class=str(raw.get("class") or ""),
                cheapest=_coerce_float(raw.get("cheapest_price_per_hour")),
                cheapest_provider_id=str(raw.get("cheapest_provider_id") or ""),
                cheapest_datacenter=_coerce_float(raw.get("cheapest_datacenter_price_per_hour")),
                cheapest_community=_coerce_float(raw.get("cheapest_community_price_per_hour")),
                cheapest_spot=_coerce_float(raw.get("cheapest_spot_price_per_hour")),
                offers_in_stock=_coerce_int(raw.get("offers_in_stock")) or 0,
                offers_total=_coerce_int(raw.get("offers_total")) or 0,
                providers_in_stock=_coerce_int(raw.get("providers_in_stock")) or 0,
            )
        )
    if not rows:
        raise ProviderParseError("UnitedCompute GPU index carries no rows")
    return rows


class GpuCloudProvider(SignalProvider):
    provider_id = "gpu_cloud"
    display_name = "Multi-cloud GPU on-demand prices (UnitedCompute)"
    capabilities = ("gpu_cloud_prices",)

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient()
        self.cache = cache if cache is not None else TTLCache()

    def list_gpus(self) -> list[GpuCloudSummary]:
        """Every GPU model the feed tracks, with its cheapest prices and stock."""
        payload = self.cache.get_or_call(
            ("gpu_cloud", "index"),
            GPU_CLOUD_TTL_SECONDS,
            lambda: self.http_client.get_json(UNITED_COMPUTE_GPUS_URL),
        )
        return parse_gpu_index(payload)

    def get_quote(self, model: str = "H100") -> GpuCloudQuote:
        """Min / median / quartiles of the on-demand price per GPU-hour across clouds."""
        canonical = canonical_cloud_model(model)
        gpu_id = CLOUD_GPU_IDS.get(canonical)
        if gpu_id is None:
            # Anything else has to be a literal feed id ("l40s-48gb").
            gpu_id = model.strip().lower()
        payload = self.cache.get_or_call(
            ("gpu_cloud", "offers", gpu_id),
            GPU_CLOUD_TTL_SECONDS,
            lambda: self.http_client.get_json(UNITED_COMPUTE_OFFERS_URL, params={"gpu": gpu_id}),
        )
        quote = summarize_cloud_offers(payload, model=canonical, gpu_id=gpu_id)
        if quote is None:
            raise ProviderError(f"UnitedCompute lists no in-stock on-demand {canonical} offer right now")
        if not quote.as_of:
            raise ProviderParseError("UnitedCompute payload carries no updated_at timestamp")
        return quote

    def get_quotes(self, models: Sequence[str] = DEFAULT_CLOUD_MODELS) -> GpuCloudSnapshot:
        """Quotes for several models, fetched in parallel.

        A model with no stock or a failed request lands in ``errors``; the
        snapshot only raises when nothing at all could be quoted.
        """
        canonical = list(dict.fromkeys(canonical_cloud_model(model) for model in models))
        outcome = gather(
            {model: (lambda model=model: self.get_quote(model)) for model in canonical},
            max_workers=4,
        )
        quotes = tuple(outcome.results[model] for model in canonical if model in outcome.results)
        errors = tuple(
            (label, f"{type(exc).__name__}: {exc}") for label, exc in outcome.errors.items()
        )
        if not quotes:
            detail = "; ".join(f"{label}: {message}" for label, message in errors)
            raise ProviderError(f"no multi-cloud GPU quotes available ({detail})")
        return GpuCloudSnapshot(as_of=max(quote.as_of for quote in quotes), quotes=quotes, errors=errors)

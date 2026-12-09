"""Live GPU rental prices: the spot market for AI compute.

"Is AI a bubble?" has a price. If demand for compute really outruns supply,
an H100-hour gets more expensive; if capacity was overbuilt, it gets cheaper.
Two open marketplaces publish live asks without an API key:

* **Vast.ai** — a peer-to-peer marketplace; every rentable machine is an offer
  with an hourly price, so the distribution (p25 / median / p75) is observable.
* **Akash** — a decentralized cloud; publishes min / median / max per model.

Caveat, repeated on every result: these are *thin spot markets*. A few dozen
machines set the H100 quote, hyperscaler contract pricing is not visible here,
and a single host repricing can move the median. Read the level against the
sample size ``n``, and read changes over weeks, not hours.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.concurrent import gather
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._series import percentile
from .base import ProviderError, ProviderParseError, SignalProvider

VAST_BUNDLES_URL = "https://console.vast.ai/api/v0/bundles/"
AKASH_GPU_PRICES_URL = "https://console-api.akash.network/v1/gpu-prices"

GPU_SPOT_TTL_SECONDS = 300.0

SPOT_CAVEAT = (
    "Thin spot market: a few dozen listed machines set each quote, hyperscaler "
    "contract pricing is not included, and one host repricing can move the median. "
    "Judge the level against n and the trend over weeks."
)

#: Canonical model → the names Vast.ai lists it under (form-factor variants).
VAST_MODEL_NAMES: dict[str, tuple[str, ...]] = {
    "H100": ("H100 SXM", "H100 NVL", "H100 PCIE"),
    "H200": ("H200", "H200 NVL"),
    "A100": ("A100 SXM4", "A100 PCIE", "A100X"),
    "RTX 4090": ("RTX 4090",),
    "RTX 5090": ("RTX 5090",),
}

#: Canonical model → Akash's model slug.
AKASH_MODEL_NAMES: dict[str, str] = {
    "H100": "h100",
    "H200": "h200",
    "A100": "a100",
    "RTX 4090": "rtx4090",
    "RTX 5090": "rtx5090",
}

DEFAULT_MODELS: tuple[str, ...] = ("H100", "A100", "RTX 4090")


@dataclass(frozen=True)
class GpuSpotQuote:
    model: str  # canonical: "H100", "A100", "RTX 4090"
    venue: str  # "vast.ai" | "akash"
    median: float | None  # USD per GPU-hour
    p25: float | None
    p75: float | None
    low: float | None
    high: float | None
    n: int  # offers (Vast.ai) or listed GPUs (Akash) behind the quote
    as_of: str  # UTC timestamp of the fetch — spot quotes are live
    n_available: int | None = None  # Akash: GPUs currently free
    note: str = ""

    @property
    def is_thin(self) -> bool:
        """Fewer than 10 samples: treat the level as indicative only."""
        return self.n < 10


@dataclass(frozen=True)
class GpuSpotSnapshot:
    as_of: str
    quotes: tuple[GpuSpotQuote, ...]
    errors: tuple[tuple[str, str], ...] = ()
    caveat: str = SPOT_CAVEAT

    def quote(self, model: str, venue: str | None = None) -> GpuSpotQuote | None:
        wanted_model = canonical_model(model)
        wanted_venue = venue.strip().lower() if venue else None
        for quote in self.quotes:
            if quote.model != wanted_model:
                continue
            if wanted_venue is None or quote.venue.lower().startswith(wanted_venue):
                return quote
        return None


def canonical_model(model: str) -> str:
    cleaned = " ".join(model.strip().upper().replace("-", " ").split())
    compact = cleaned.replace(" ", "")
    for name in VAST_MODEL_NAMES:
        if compact == name.replace(" ", ""):
            return name
    if compact in ("4090", "5090"):
        return f"RTX {compact}"
    return cleaned


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def summarize_vast_offers(
    offers: Sequence[Mapping[str, Any]],
    *,
    model: str,
    as_of: str,
    include_unverified: bool = False,
) -> GpuSpotQuote | None:
    """Per-GPU hourly price distribution over rentable on-demand offers."""
    prices: list[float] = []
    skipped = 0
    for offer in offers:
        if not isinstance(offer, Mapping):
            continue
        total = _coerce_float(offer.get("dph_total"))
        gpus = _coerce_float(offer.get("num_gpus"))
        if total is None or not gpus or total <= 0:
            continue
        if not include_unverified and offer.get("verification") != "verified":
            skipped += 1
            continue
        prices.append(total / gpus)
    if not prices:
        return None
    prices.sort()
    note = "verified hosts only" if not include_unverified else "verified and unverified hosts"
    if skipped:
        note += f"; {skipped} unverified offers excluded"
    return GpuSpotQuote(
        model=model,
        venue="vast.ai",
        median=percentile(prices, 0.5),
        p25=percentile(prices, 0.25),
        p75=percentile(prices, 0.75),
        low=prices[0],
        high=prices[-1],
        n=len(prices),
        as_of=as_of,
        note=note,
    )


def summarize_akash_models(payload: Any, *, model: str, as_of: str) -> GpuSpotQuote | None:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("models"), list):
        raise ProviderParseError("expected Akash payload.models to be a list")
    slug = AKASH_MODEL_NAMES.get(model, model.replace(" ", "").lower())
    variants = []
    for raw in payload["models"]:
        if not isinstance(raw, Mapping) or str(raw.get("model") or "").lower() != slug:
            continue
        price = raw.get("price")
        availability = raw.get("availability")
        if not isinstance(price, Mapping) or not isinstance(availability, Mapping):
            continue
        median = _coerce_float(price.get("med"))
        total = _coerce_float(availability.get("total")) or 0.0
        if median is None or median <= 0:
            continue
        variants.append((total, raw, price, availability))
    if not variants:
        return None
    # A model can be listed per memory size (A100 40Gi / 80Gi); quote the
    # variant with the most capacity and say which one it was.
    variants.sort(key=lambda item: item[0], reverse=True)
    total, raw, price, availability = variants[0]
    available = _coerce_float(availability.get("available"))
    return GpuSpotQuote(
        model=model,
        venue="akash",
        median=_coerce_float(price.get("med")),
        p25=None,
        p75=None,
        low=_coerce_float(price.get("min")),
        high=_coerce_float(price.get("max")),
        n=int(total),
        as_of=as_of,
        n_available=int(available) if available is not None else None,
        note=f"{raw.get('ram') or '?'} {raw.get('interface') or ''}".strip() + "; n = listed GPUs",
    )


class GpuSpotProvider(SignalProvider):
    provider_id = "gpu_spot"
    display_name = "GPU Spot Rental Prices (Vast.ai, Akash)"
    capabilities = ("gpu_rental_prices",)

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
        include_unverified: bool = False,
    ) -> None:
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient()
        self.cache = cache if cache is not None else TTLCache()
        #: Vast.ai lets anyone list a machine; unverified hosts post prices
        #: nobody can actually rent at, so they are excluded by default.
        self.include_unverified = include_unverified

    def get_vast_quote(self, model: str = "H100") -> GpuSpotQuote:
        """Median / p25 / p75 on-demand price per GPU-hour on Vast.ai."""
        canonical = canonical_model(model)
        names = VAST_MODEL_NAMES.get(canonical, (canonical,))
        query = {
            "gpu_name": {"in": list(names)},
            "rentable": {"eq": True},
            "type": "on-demand",
            "limit": 1000,
        }
        payload = self.cache.get_or_call(
            ("vast", canonical),
            GPU_SPOT_TTL_SECONDS,
            lambda: self.http_client.get_json(VAST_BUNDLES_URL, params={"q": json.dumps(query)}),
        )
        if not isinstance(payload, Mapping) or not isinstance(payload.get("offers"), list):
            raise ProviderParseError("expected Vast.ai payload.offers to be a list")
        quote = summarize_vast_offers(
            payload["offers"],
            model=canonical,
            as_of=_now_iso(),
            include_unverified=self.include_unverified,
        )
        if quote is None:
            raise ProviderError(f"Vast.ai lists no rentable {canonical} offers right now")
        return quote

    def get_akash_quote(self, model: str = "H100") -> GpuSpotQuote:
        """Min / median / max price per GPU-hour on Akash."""
        canonical = canonical_model(model)
        payload = self.cache.get_or_call(
            ("akash",), GPU_SPOT_TTL_SECONDS, lambda: self.http_client.get_json(AKASH_GPU_PRICES_URL)
        )
        quote = summarize_akash_models(payload, model=canonical, as_of=_now_iso())
        if quote is None:
            raise ProviderError(f"Akash lists no priced {canonical} capacity right now")
        return quote

    def get_spot_prices(self, models: Sequence[str] = DEFAULT_MODELS) -> GpuSpotSnapshot:
        """Quotes for each model on both venues, fetched in parallel.

        A venue that fails or has no listing for a model lands in ``errors``;
        the snapshot only raises when nothing at all could be quoted.
        """
        canonical = [canonical_model(model) for model in models]
        tasks = {}
        for model in canonical:
            tasks[f"vast.ai:{model}"] = lambda model=model: self.get_vast_quote(model)
            tasks[f"akash:{model}"] = lambda model=model: self.get_akash_quote(model)
        outcome = gather(tasks, max_workers=6)
        quotes = tuple(outcome.results[label] for label in tasks if label in outcome.results)
        errors = tuple(
            (label, f"{type(exc).__name__}: {exc}") for label, exc in outcome.errors.items()
        )
        if not quotes:
            detail = "; ".join(f"{label}: {message}" for label, message in errors)
            raise ProviderError(f"no GPU spot quotes available ({detail})")
        return GpuSpotSnapshot(as_of=_now_iso(), quotes=quotes, errors=errors)

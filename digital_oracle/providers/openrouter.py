"""OpenRouter: the list price of intelligence, per million tokens.

"Is AI a bubble?" has a second price besides the GPU-hour: what a model
vendor can charge for a token. If inference is a commodity racing to marginal
cost, list prices fall release after release; if frontier capability keeps
pricing power, the top of the range holds while only the bottom collapses.

OpenRouter publishes one catalogue with every vendor's per-token price, no API
key needed. This provider reduces it to the labs that set the market (GPT,
Claude, Gemini, DeepSeek, Llama, Grok, Mistral, Qwen): the newest priced text
models of each, in USD per million tokens.

Caveats, repeated on every result:

* These are **list prices**. Enterprise discounts, batch tiers and prompt
  caching are not in them.
* There is **no history**: the catalogue is a live table. A card built from it
  is a level, never a trend. Compare two fetches weeks apart, not hours.
* A "blended" price assumes three input tokens per output token, the usual
  convention for comparing models; real workloads differ.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float, _coerce_int
from ._series import percentile, utc_date_from_epoch
from .base import ProviderError, ProviderParseError, SignalProvider

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
MULTIMODAL_PRICES_URL = "https://open.scenepond.ai/en/benchmarks/ai-video-api-pricing.json"

OPENROUTER_TTL_SECONDS = 900.0

#: Input tokens per output token in the blended price.
BLEND_INPUT_WEIGHT = 3.0

PRICE_CAVEAT = (
    "List prices from one aggregator: enterprise discounts, batch tiers and prompt caching "
    "are not included, and there is no history. Read the level, and compare fetches weeks apart."
)

MEDIA_PRICE_CAVEAT = (
    "Starting list tariffs (USD per second for video, USD per image for image) from one "
    "multimodal gateway: higher resolutions, longer clips and audio options cost more, "
    "and there is no history."
)

_MEDIA_UNITS: dict[str, str] = {
    "video": "second",
    "image": "image",
}

#: OpenRouter vendor slug → (family label, model-name prefixes that belong to it).
#: The prefix keeps side products out: ``google/gemma-*`` is not Gemini.
FRONTIER_FAMILIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "openai": ("GPT", ("gpt-",)),
    "anthropic": ("Claude", ("claude-",)),
    "google": ("Gemini", ("gemini-",)),
    "deepseek": ("DeepSeek", ("deepseek-",)),
    "meta-llama": ("Llama", ("llama-",)),
    "x-ai": ("Grok", ("grok-",)),
    "mistralai": ("Mistral", ("mistral-", "magistral-", "codestral-", "devstral-")),
    "qwen": ("Qwen", ("qwen",)),
}

DEFAULT_PER_FAMILY = 5

#: Safety classifiers and embedding models are priced per token too, but they
#: are not what "the price of intelligence" means.
NON_GENERATIVE_MARKERS: tuple[str, ...] = ("-guard", "guard-", "embed", "moderation")


@dataclass(frozen=True)
class TokenPrice:
    """One model's list price, in USD per million tokens."""

    model_id: str  # "anthropic/claude-opus-5.5"
    name: str
    family: str  # "Claude"
    input_usd_per_mtok: float
    output_usd_per_mtok: float
    created: str | None  # ISO date the model was listed
    context_length: int | None = None

    @property
    def blended_usd_per_mtok(self) -> float:
        """Three input tokens for every output token."""
        return (
            self.input_usd_per_mtok * BLEND_INPUT_WEIGHT + self.output_usd_per_mtok
        ) / (BLEND_INPUT_WEIGHT + 1.0)


def _median(values: Sequence[float]) -> float | None:
    return percentile(sorted(values), 0.5)


@dataclass(frozen=True)
class TokenPriceSnapshot:
    """The newest priced text models of each frontier lab, newest first per lab."""

    as_of: str
    models: tuple[TokenPrice, ...]
    #: Every model OpenRouter lists, and how many of them carry a usable price.
    catalog_size: int = 0
    priced_count: int = 0
    caveat: str = PRICE_CAVEAT

    @property
    def families(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(model.family for model in self.models))

    def by_family(self, family: str) -> tuple[TokenPrice, ...]:
        wanted = family.strip().lower()
        return tuple(model for model in self.models if model.family.lower() == wanted)

    @property
    def median_input(self) -> float | None:
        return _median([model.input_usd_per_mtok for model in self.models])

    @property
    def median_output(self) -> float | None:
        return _median([model.output_usd_per_mtok for model in self.models])

    @property
    def median_blended(self) -> float | None:
        return _median([model.blended_usd_per_mtok for model in self.models])

    @property
    def cheapest(self) -> TokenPrice | None:
        return min(self.models, key=lambda model: model.blended_usd_per_mtok, default=None)

    @property
    def priciest(self) -> TokenPrice | None:
        return max(self.models, key=lambda model: model.blended_usd_per_mtok, default=None)

    @property
    def flagships(self) -> tuple[TokenPrice, ...]:
        """Each lab's most expensive recent model: what top-tier capability costs."""
        return tuple(
            max(self.by_family(family), key=lambda model: model.blended_usd_per_mtok)
            for family in self.families
        )

    @property
    def flagship_median_blended(self) -> float | None:
        return _median([model.blended_usd_per_mtok for model in self.flagships])


def _family_of(model_id: str) -> str | None:
    vendor, _, slug = model_id.partition("/")
    family = FRONTIER_FAMILIES.get(vendor)
    if family is None or not slug.startswith(family[1]):
        return None
    return family[0]


def _is_text_model(raw: Mapping[str, Any]) -> bool:
    architecture = raw.get("architecture")
    if not isinstance(architecture, Mapping):
        return True
    outputs = architecture.get("output_modalities")
    if not isinstance(outputs, list) or not outputs:
        return True
    # Image, audio and video generators bill by the asset, not by the token.
    return list(outputs) == ["text"]


def parse_model(raw: Any) -> TokenPrice | None:
    """One catalogue row → a price, or ``None`` when it is not a priced text model.

    Skipped on purpose: aliases (``~vendor/…-latest``), tier variants
    (``…:batch``, ``…:free``), free and negative-priced routes, safety
    classifiers and embedding models, and models that emit images, audio or
    video.
    """
    if not isinstance(raw, Mapping):
        return None
    model_id = raw.get("id")
    if not isinstance(model_id, str) or "/" not in model_id:
        return None
    if model_id.startswith("~") or ":" in model_id:
        return None
    if any(marker in model_id for marker in NON_GENERATIVE_MARKERS):
        return None
    pricing = raw.get("pricing")
    if not isinstance(pricing, Mapping) or not _is_text_model(raw):
        return None
    prompt = _coerce_float(pricing.get("prompt"))
    completion = _coerce_float(pricing.get("completion"))
    if prompt is None or completion is None or prompt <= 0 or completion <= 0:
        return None
    created = _coerce_float(raw.get("created"))
    return TokenPrice(
        model_id=model_id,
        name=str(raw.get("name") or model_id),
        family=_family_of(model_id) or "",
        input_usd_per_mtok=prompt * 1_000_000.0,
        output_usd_per_mtok=completion * 1_000_000.0,
        created=utc_date_from_epoch(created) if created else None,
        context_length=_coerce_int(raw.get("context_length")),
    )


def parse_models(payload: Any) -> tuple[list[TokenPrice], int]:
    """``(priced text models, catalogue size)`` from the ``/models`` payload."""
    if not isinstance(payload, Mapping) or not isinstance(payload.get("data"), list):
        raise ProviderParseError("expected OpenRouter payload.data to be a list")
    rows = payload["data"]
    priced = [price for price in map(parse_model, rows) if price is not None]
    return priced, len(rows)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class MediaPrice:
    """One video or image generator's starting list tariff, in USD per second or image."""

    model_id: str
    name: str
    developer: str
    category: str
    task_type: str
    unit: str
    usd_per_unit: float
    native_audio: bool = False


@dataclass(frozen=True)
class MediaPriceSnapshot:
    """Starting list tariffs for asset-billed video (per second) or image (per image) models."""

    as_of: str
    category: str
    unit: str
    models: tuple[MediaPrice, ...]
    caveat: str = MEDIA_PRICE_CAVEAT

    @property
    def developers(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(model.developer for model in self.models))

    @property
    def median_usd_per_unit(self) -> float | None:
        return _median([model.usd_per_unit for model in self.models])

    @property
    def cheapest(self) -> MediaPrice | None:
        return min(self.models, key=lambda model: model.usd_per_unit, default=None)

    @property
    def priciest(self) -> MediaPrice | None:
        return max(self.models, key=lambda model: model.usd_per_unit, default=None)


def _parse_media_prices(payload: Any, category: str) -> MediaPriceSnapshot:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("liveModelTariffs"), list):
        raise ProviderParseError("expected multimodal tariff payload.liveModelTariffs to be a list")
    updated_at = payload.get("updatedAt")
    if not isinstance(updated_at, str) or not updated_at.strip():
        raise ProviderParseError("missing or invalid multimodal tariff updatedAt timestamp")
    expected_unit = _MEDIA_UNITS[category]
    parsed: list[MediaPrice] = []
    for raw in payload["liveModelTariffs"]:
        if not isinstance(raw, Mapping):
            raise ProviderParseError("expected each multimodal tariff row to be an object")
        if raw.get("category") != category:
            continue
        model_id = raw.get("modelId")
        developer = raw.get("developer")
        task_type = raw.get("taskType")
        unit = raw.get("unit")
        native_audio = raw.get("nativeAudio")
        usd = _coerce_float(raw.get("startingUsd"))
        if (
            not isinstance(model_id, str)
            or not model_id.strip()
            or not isinstance(developer, str)
            or not developer.strip()
            or not isinstance(task_type, str)
            or not task_type.strip()
            or unit != expected_unit
            or not isinstance(native_audio, bool)
            or usd is None
            or usd <= 0
        ):
            raise ProviderParseError(f"invalid {category} tariff row in multimodal feed")
        name = raw.get("displayName")
        parsed.append(
            MediaPrice(
                model_id=model_id.strip(),
                name=name.strip() if isinstance(name, str) and name.strip() else model_id.strip(),
                developer=developer.strip(),
                category=category,
                task_type=task_type.strip(),
                unit=expected_unit,
                usd_per_unit=usd,
                native_audio=native_audio,
            )
        )
    if not parsed:
        raise ProviderError(f"no priced {category} models in multimodal tariff feed")
    parsed.sort(key=lambda item: (item.usd_per_unit, item.model_id))
    return MediaPriceSnapshot(
        as_of=updated_at.strip(),
        category=category,
        unit=expected_unit,
        models=tuple(parsed),
    )


class OpenRouterProvider(SignalProvider):
    provider_id = "openrouter"
    display_name = "OpenRouter (LLM token list prices)"
    capabilities = ("llm_token_prices", "multimodal_media_prices")

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient()
        self.cache = cache if cache is not None else TTLCache()

    def _catalogue(self) -> tuple[list[TokenPrice], int]:
        payload = self.cache.get_or_call(
            ("openrouter", "models"),
            OPENROUTER_TTL_SECONDS,
            lambda: self.http_client.get_json(OPENROUTER_MODELS_URL),
        )
        return parse_models(payload)

    def list_models(self, family: str | None = None) -> list[TokenPrice]:
        """Every priced text model, newest first; ``family`` keeps one lab (``"Claude"``)."""
        priced, _ = self._catalogue()
        if family is not None:
            wanted = family.strip().lower()
            priced = [model for model in priced if model.family.lower() == wanted]
        return sorted(priced, key=lambda model: model.created or "", reverse=True)

    def get_token_prices(
        self,
        families: Sequence[str] | None = None,
        *,
        per_family: int = DEFAULT_PER_FAMILY,
    ) -> TokenPriceSnapshot:
        """The ``per_family`` newest priced text models of each frontier lab.

        ``families`` narrows the labs by label (``("GPT", "Claude")``). Raises
        :class:`ProviderError` when no lab has a priced model left — a
        catalogue that changed shape must not come back as an empty success.
        """
        priced, catalog_size = self._catalogue()
        known = [label for label, _ in FRONTIER_FAMILIES.values()]
        if families is None:
            wanted = known
        else:
            lookup = {label.lower(): label for label in known}
            unknown = [name for name in families if name.strip().lower() not in lookup]
            if unknown:
                raise ValueError(f"unknown model family {unknown[0]!r}; choose from: {', '.join(known)}")
            wanted = [lookup[name.strip().lower()] for name in families]
        selected: list[TokenPrice] = []
        for label in wanted:
            members = [model for model in priced if model.family == label]
            members.sort(key=lambda model: (model.created or "", model.model_id), reverse=True)
            selected.extend(members[: max(1, per_family)])
        if not selected:
            raise ProviderError("OpenRouter lists no priced text model for the requested labs")
        return TokenPriceSnapshot(
            as_of=_now_iso(),
            models=tuple(selected),
            catalog_size=catalog_size,
            priced_count=len(priced),
        )

    def get_media_prices(self, *, category: str = "video") -> MediaPriceSnapshot:
        """Read starting asset-billed video (per second) or image (per image) tariffs independently of OpenRouter."""
        if category not in _MEDIA_UNITS:
            raise ValueError("expected category 'video' or 'image'")
        payload = self.cache.get_or_call(
            ("scenepond", "multimodal_tariffs"),
            OPENROUTER_TTL_SECONDS,
            lambda: self.http_client.get_json(MULTIMODAL_PRICES_URL),
        )
        return _parse_media_prices(payload, category)

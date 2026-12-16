"""Crowd and expert forecasts: the opinion layer to set against real money.

Polymarket and Kalshi show what people will *pay* to be right. Forecasting
communities show what calibrated forecasters *believe* with nothing but
reputation at stake. The two usually agree. When they do not, it is one of
the more useful gaps there is: either the money knows something, or a thin
contract is being pushed around while the crowd holds still.

Two keyless sources:

* **Manifold** — play-money markets (mana). Broad, fast to list a question,
  and every binary market has a live probability. Thin: a dozen traders can
  set a price.
* **Metaculus** — a forecasting community with a long calibration record.
  Its public API lists questions, forecaster counts and dates, but **the
  community prediction is withheld from anonymous clients**: the
  ``aggregations`` block arrives empty. A question found here therefore has
  ``probability`` ``None`` unless Metaculus chooses to publish it. That is
  "not published", never zero, and no number is invented to fill it.

Neither is money on the line, so neither anchors a call. Use them as a second
opinion on a priced contract, and check the two questions resolve on the same
terms before reading a gap.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.concurrent import gather
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float, _coerce_int
from .base import ProviderError, ProviderParseError, SignalProvider

MANIFOLD_SEARCH_URL = "https://api.manifold.markets/v0/search-markets"
METACULUS_POSTS_URL = "https://www.metaculus.com/api/posts/"

FORECAST_TTL_SECONDS = 300.0

#: Below this many forecasters a crowd number is one or two people's opinion.
THIN_FORECASTERS = 20

METACULUS_WITHHELD_NOTE = (
    "Metaculus withholds the community prediction from anonymous API clients: "
    "the question exists, its probability is not published here"
)


@dataclass(frozen=True)
class CrowdForecast:
    source: str  # "manifold" | "metaculus"
    question_id: str
    title: str
    url: str
    #: Probability of "yes", 0-1. ``None`` when the source does not publish one.
    probability: float | None
    forecasters: int | None  # unique traders (Manifold) or forecasters (Metaculus)
    volume: float | None  # Manifold: mana traded. Play money, not dollars
    close_date: str | None  # ISO date
    updated_at: str | None  # ISO date of the last trade or forecast, when known
    resolved: bool
    kind: str  # "binary", "multiple_choice", "numeric", "date", "group" …

    @property
    def is_binary(self) -> bool:
        return self.kind == "binary"

    @property
    def is_thin(self) -> bool:
        return self.forecasters is None or self.forecasters < THIN_FORECASTERS


@dataclass(frozen=True)
class CrowdForecastResult:
    query: str
    forecasts: tuple[CrowdForecast, ...]
    #: source → why it returned nothing.
    errors: dict[str, str] = field(default_factory=dict)

    def from_source(self, source: str) -> tuple[CrowdForecast, ...]:
        wanted = source.strip().lower()
        return tuple(forecast for forecast in self.forecasts if forecast.source == wanted)

    @property
    def priced(self) -> tuple[CrowdForecast, ...]:
        """Open binary questions that carry a probability, most forecasters first."""
        rows = [f for f in self.forecasts if f.is_binary and not f.resolved and f.probability is not None]
        return tuple(sorted(rows, key=lambda f: f.forecasters or 0, reverse=True))

    @property
    def unpriced(self) -> tuple[CrowdForecast, ...]:
        """Open questions found without a published probability (Metaculus, anonymously)."""
        return tuple(f for f in self.forecasts if not f.resolved and f.probability is None)


def _date_from_millis(value: object) -> str | None:
    millis = _coerce_float(value)
    if not millis or millis <= 0:
        return None
    try:
        return datetime.fromtimestamp(millis / 1000.0, tz=timezone.utc).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None  # Manifold uses year-9999 close times for "never"


def _iso_date(value: object) -> str | None:
    return value[:10] if isinstance(value, str) and len(value) >= 10 else None


def parse_manifold_markets(payload: Any) -> list[CrowdForecast]:
    if not isinstance(payload, list):
        raise ProviderParseError("expected Manifold search payload to be a list")
    forecasts: list[CrowdForecast] = []
    for raw in payload:
        if not isinstance(raw, Mapping) or not raw.get("id"):
            continue
        kind = str(raw.get("outcomeType") or "").lower()
        probability = _coerce_float(raw.get("probability")) if kind == "binary" else None
        if probability is not None and not 0.0 <= probability <= 1.0:
            probability = None
        forecasts.append(
            CrowdForecast(
                source="manifold",
                question_id=str(raw["id"]),
                title=str(raw.get("question") or ""),
                url=str(raw.get("url") or ""),
                probability=probability,
                forecasters=_coerce_int(raw.get("uniqueBettorCount")),
                volume=_coerce_float(raw.get("volume")),
                close_date=_date_from_millis(raw.get("closeTime")),
                updated_at=_date_from_millis(raw.get("lastBetTime") or raw.get("lastUpdatedTime")),
                resolved=bool(raw.get("isResolved")),
                kind=kind or "unknown",
            )
        )
    return forecasts


def _metaculus_probability(question: Mapping[str, Any]) -> float | None:
    """The community prediction of a binary question, when the payload carries one."""
    aggregations = question.get("aggregations")
    if not isinstance(aggregations, Mapping):
        return None
    for method in ("recency_weighted", "unweighted", "metaculus_prediction"):
        block = aggregations.get(method)
        latest = block.get("latest") if isinstance(block, Mapping) else None
        centers = latest.get("centers") if isinstance(latest, Mapping) else None
        if isinstance(centers, list) and centers:
            value = _coerce_float(centers[0])
            if value is not None and 0.0 <= value <= 1.0:
                return value
    return None


def parse_metaculus_posts(payload: Any) -> list[CrowdForecast]:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("results"), list):
        raise ProviderParseError("expected Metaculus payload.results to be a list")
    forecasts: list[CrowdForecast] = []
    for raw in payload["results"]:
        if not isinstance(raw, Mapping) or raw.get("id") is None:
            continue
        question = raw.get("question")
        if isinstance(question, Mapping):
            kind = str(question.get("type") or "unknown")
            probability = _metaculus_probability(question) if kind == "binary" else None
        else:
            # A post can bundle several questions (one per year, say): there is
            # no single probability to report for it.
            kind, probability = ("group" if raw.get("group_of_questions") else "unknown"), None
        post_id = str(raw["id"])
        forecasts.append(
            CrowdForecast(
                source="metaculus",
                question_id=post_id,
                title=str(raw.get("title") or ""),
                url=f"https://www.metaculus.com/questions/{post_id}/",
                probability=probability,
                forecasters=_coerce_int(raw.get("nr_forecasters")),
                volume=None,
                close_date=_iso_date(raw.get("scheduled_close_time")),
                updated_at=None,
                resolved=bool(raw.get("resolved")),
                kind=kind,
            )
        )
    return forecasts


class ForecastCrowdProvider(SignalProvider):
    provider_id = "forecast_crowd"
    display_name = "Crowd forecasts (Manifold, Metaculus)"
    capabilities = ("crowd_forecasts",)

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient(retry_attempts=2)
        self.cache = cache if cache is not None else TTLCache()

    def _get(self, url: str, params: Mapping[str, object]) -> Any:
        key = ("forecast_crowd", url, tuple(sorted(params.items())))
        return self.cache.get_or_call(
            key, FORECAST_TTL_SECONDS, lambda: self.http_client.get_json(url, params=params)
        )

    @staticmethod
    def _clean(query: str) -> str:
        cleaned = " ".join(query.split())
        if not cleaned:
            raise ValueError("query is required")
        return cleaned

    def search_manifold(self, query: str, *, limit: int = 5) -> list[CrowdForecast]:
        """Manifold markets matching ``query``. Binary ones carry a play-money probability."""
        payload = self._get(MANIFOLD_SEARCH_URL, {"term": self._clean(query), "limit": max(1, limit)})
        return parse_manifold_markets(payload)

    def search_metaculus(self, query: str, *, limit: int = 5) -> list[CrowdForecast]:
        """Metaculus questions matching ``query``. ``probability`` is usually ``None``: see the module note."""
        payload = self._get(METACULUS_POSTS_URL, {"search": self._clean(query), "limit": max(1, limit)})
        return parse_metaculus_posts(payload)

    def search(
        self, query: str, *, limit: int = 5, sources: Sequence[str] = ("manifold", "metaculus")
    ) -> CrowdForecastResult:
        """Both communities in parallel. One that fails lands in ``errors``.

        Raises :class:`ProviderError` only when every source failed; a source
        that answered with no match is an empty result, not an error.
        """
        cleaned = self._clean(query)
        searchers = {"manifold": self.search_manifold, "metaculus": self.search_metaculus}
        unknown = [name for name in sources if name not in searchers]
        if unknown:
            raise ValueError(f"unknown forecast source {unknown[0]!r}; choose from: manifold, metaculus")
        outcome = gather(
            {name: (lambda name=name: searchers[name](cleaned, limit=limit)) for name in sources},
            max_workers=2,
        )
        errors = {label: f"{type(exc).__name__}: {exc}" for label, exc in outcome.errors.items()}
        if not outcome.results:
            detail = "; ".join(f"{label}: {message}" for label, message in errors.items())
            raise ProviderError(f"no forecast source answered ({detail})")
        forecasts = tuple(f for name in sources for f in outcome.results.get(name, ()))
        return CrowdForecastResult(query=cleaned, forecasts=forecasts, errors=errors)

"""Bitcoin's physical layer: hashrate, the next difficulty adjustment, fees.

Miners are the one group in crypto with a hard cost base, so what they do is a
price signal with no leverage in it:

* **Hashrate** — machines switched on. It follows the bitcoin price with a lag
  and falls when mining stops paying (miner capitulation, the classic
  late-drawdown signal).
* **Next difficulty adjustment** — the network retargets every 2016 blocks.
  A large expected cut means hashrate has just left; a large rise means new
  machines arrived faster than the last retarget assumed.
* **Fees** — what a transaction pays to be mined soon, in sat/vB. One sat/vB
  is an empty mempool: nobody is competing for block space.

All three come from mempool.space, keyless.

Daily hashrate is an *estimate from block times* and jumps around by 10% or
more from one day to the next, so the headline series is a 7-day average; the
raw daily prints are kept alongside.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

from digital_oracle.cache import TTLCache
from digital_oracle.concurrent import gather
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float, _coerce_int
from ._series import (
    Observation,
    delta_over_days,
    pct_change,
    sorted_observations,
    utc_date_from_epoch,
    utc_iso_from_epoch,
)
from .base import ProviderError, ProviderParseError, SignalProvider

MEMPOOL_API_URL = "https://mempool.space/api/v1"
MEMPOOL_HASHRATE_URL = f"{MEMPOOL_API_URL}/mining/hashrate"
MEMPOOL_FEES_URL = f"{MEMPOOL_API_URL}/fees/recommended"
MEMPOOL_DIFFICULTY_URL = f"{MEMPOOL_API_URL}/difficulty-adjustment"

HASHRATE_TTL_SECONDS = 1800.0
LIVE_TTL_SECONDS = 60.0

#: Windows mempool.space serves. ``1m`` is 30 daily points — one short of a
#: 30-day change — so the default is three months.
HASHRATE_WINDOWS: tuple[str, ...] = ("1m", "3m", "6m", "1y", "2y", "3y")
DEFAULT_HASHRATE_WINDOW = "3m"

HASHES_PER_EXAHASH = 1e18
SMOOTHING_DAYS = 7


@dataclass(frozen=True)
class BtcHashrate:
    """Network hashrate in EH/s, oldest observation first."""

    #: 7-day average of the daily estimates: the series to read.
    observations: tuple[Observation, ...]
    #: The raw daily estimates the average is built from.
    daily: tuple[Observation, ...]
    current_ehs: float | None  # mempool.space's own current estimate
    current_difficulty: float | None

    @property
    def as_of(self) -> str:
        return self.observations[-1].date

    @property
    def latest_ehs(self) -> float:
        return self.observations[-1].value

    @property
    def delta_7d(self) -> float | None:
        return delta_over_days(self.observations, 7)

    @property
    def delta_30d(self) -> float | None:
        return delta_over_days(self.observations, 30)

    @property
    def pct_7d(self) -> float | None:
        delta = self.delta_7d
        return None if delta is None else pct_change(self.latest_ehs, self.latest_ehs - delta)

    @property
    def pct_30d(self) -> float | None:
        delta = self.delta_30d
        return None if delta is None else pct_change(self.latest_ehs, self.latest_ehs - delta)


@dataclass(frozen=True)
class BtcDifficultyAdjustment:
    change_pct: float  # expected change at the next retarget, percent
    progress_pct: float | None  # how far through the 2016-block epoch
    remaining_blocks: int | None
    estimated_retarget_date: str | None  # ISO date
    previous_change_pct: float | None
    avg_block_seconds: float | None
    as_of: str  # UTC timestamp of the fetch — a live estimate


@dataclass(frozen=True)
class BtcFees:
    """Recommended fee rates, in sat/vB."""

    fastest: float  # next block
    half_hour: float | None
    hour: float | None
    economy: float | None
    minimum: float | None
    as_of: str

    @property
    def is_empty_mempool(self) -> bool:
        """The fastest tier costs no more than the relay floor: no competition for block space."""
        floor = self.minimum if self.minimum is not None else 1.0
        return self.fastest <= max(floor, 1.0)


@dataclass(frozen=True)
class BtcMiningSnapshot:
    hashrate: BtcHashrate | None = None
    difficulty: BtcDifficultyAdjustment | None = None
    fees: BtcFees | None = None
    errors: dict[str, str] = field(default_factory=dict)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _trailing_average(rows: tuple[Observation, ...], window: int) -> tuple[Observation, ...]:
    """Mean of each row and the ``window - 1`` before it; rows without a full window are dropped."""
    averaged: list[Observation] = []
    for index in range(window - 1, len(rows)):
        chunk = rows[index - window + 1 : index + 1]
        averaged.append(Observation(rows[index].date, sum(row.value for row in chunk) / window))
    return tuple(averaged)


def parse_hashrate(payload: Any) -> BtcHashrate:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("hashrates"), list):
        raise ProviderParseError("expected mempool.space payload.hashrates to be a list")
    rows: list[Observation] = []
    for raw in payload["hashrates"]:
        if not isinstance(raw, Mapping):
            continue
        stamp = _coerce_float(raw.get("timestamp"))
        hashes = _coerce_float(raw.get("avgHashrate"))
        if stamp is None or hashes is None or hashes <= 0:
            continue
        rows.append(Observation(utc_date_from_epoch(stamp), hashes / HASHES_PER_EXAHASH))
    daily = sorted_observations(rows)
    if not daily:
        raise ProviderParseError("mempool.space hashrate history carries no rows")
    # With too little history to average, the daily estimates are all there is.
    smoothed = _trailing_average(daily, SMOOTHING_DAYS) or daily
    current = _coerce_float(payload.get("currentHashrate"))
    return BtcHashrate(
        observations=smoothed,
        daily=daily,
        current_ehs=current / HASHES_PER_EXAHASH if current else None,
        current_difficulty=_coerce_float(payload.get("currentDifficulty")),
    )


def parse_difficulty_adjustment(payload: Any, *, as_of: str) -> BtcDifficultyAdjustment:
    if not isinstance(payload, Mapping):
        raise ProviderParseError("expected mempool.space difficulty adjustment to be an object")
    change = _coerce_float(payload.get("difficultyChange"))
    if change is None:
        raise ProviderParseError("mempool.space difficulty adjustment is missing difficultyChange")
    retarget = _coerce_float(payload.get("estimatedRetargetDate"))
    block_ms = _coerce_float(payload.get("timeAvg"))
    return BtcDifficultyAdjustment(
        change_pct=change,
        progress_pct=_coerce_float(payload.get("progressPercent")),
        remaining_blocks=_coerce_int(payload.get("remainingBlocks")),
        estimated_retarget_date=utc_iso_from_epoch(retarget / 1000.0)[:10] if retarget else None,
        previous_change_pct=_coerce_float(payload.get("previousRetarget")),
        avg_block_seconds=block_ms / 1000.0 if block_ms else None,
        as_of=as_of,
    )


def parse_fees(payload: Any, *, as_of: str) -> BtcFees:
    if not isinstance(payload, Mapping):
        raise ProviderParseError("expected mempool.space recommended fees to be an object")
    fastest = _coerce_float(payload.get("fastestFee"))
    if fastest is None or fastest <= 0:
        raise ProviderParseError("mempool.space recommended fees are missing fastestFee")
    return BtcFees(
        fastest=fastest,
        half_hour=_coerce_float(payload.get("halfHourFee")),
        hour=_coerce_float(payload.get("hourFee")),
        economy=_coerce_float(payload.get("economyFee")),
        minimum=_coerce_float(payload.get("minimumFee")),
        as_of=as_of,
    )


class BtcMiningProvider(SignalProvider):
    provider_id = "btc_mining"
    display_name = "Bitcoin hashrate, difficulty & fees (mempool.space)"
    capabilities = ("btc_hashrate", "btc_difficulty", "btc_fees")

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient()
        self.cache = cache if cache is not None else TTLCache()

    def _get(self, url: str, ttl: float) -> Any:
        return self.cache.get_or_call(("btc_mining", url), ttl, lambda: self.http_client.get_json(url))

    def get_hashrate(self, window: str = DEFAULT_HASHRATE_WINDOW) -> BtcHashrate:
        """Network hashrate as a 7-day average in EH/s, with 7d / 30d changes."""
        if window not in HASHRATE_WINDOWS:
            raise ValueError(f"window must be one of {HASHRATE_WINDOWS}, got {window!r}")
        return parse_hashrate(self._get(f"{MEMPOOL_HASHRATE_URL}/{window}", HASHRATE_TTL_SECONDS))

    def get_difficulty_adjustment(self) -> BtcDifficultyAdjustment:
        """The expected change at the next 2016-block retarget, and how far away it is."""
        return parse_difficulty_adjustment(
            self._get(MEMPOOL_DIFFICULTY_URL, LIVE_TTL_SECONDS), as_of=_now_iso()
        )

    def get_fees(self) -> BtcFees:
        """Recommended fee rates in sat/vB, from next-block to economy."""
        return parse_fees(self._get(MEMPOOL_FEES_URL, LIVE_TTL_SECONDS), as_of=_now_iso())

    def get_snapshot(self) -> BtcMiningSnapshot:
        """All three readings in parallel; a part that fails lands in ``errors``."""
        outcome = gather(
            {
                "hashrate": self.get_hashrate,
                "difficulty": self.get_difficulty_adjustment,
                "fees": self.get_fees,
            },
            max_workers=3,
        )
        errors = {label: f"{type(exc).__name__}: {exc}" for label, exc in outcome.errors.items()}
        if not outcome.results:
            detail = "; ".join(f"{label}: {message}" for label, message in errors.items())
            raise ProviderError(f"mempool.space returned nothing ({detail})")
        return BtcMiningSnapshot(
            hashrate=outcome.results.get("hashrate"),
            difficulty=outcome.results.get("difficulty"),
            fees=outcome.results.get("fees"),
            errors=errors,
        )

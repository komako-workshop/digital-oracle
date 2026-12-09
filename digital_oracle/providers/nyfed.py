"""NY Fed Markets API: the plumbing of US dollar liquidity.

Where the Fed's balance sheet meets the money market:

* **ON RRP** (overnight reverse repo) — cash that money funds park at the Fed.
  A draining RRP is liquidity flowing back into markets; an empty one means the
  buffer is gone and reserves start to bite.
* **SRF** (standing repo facility) — banks borrowing cash from the Fed against
  collateral. Normally near zero; real usage means private repo is stressed.
* **EFFR / SOFR** — the overnight unsecured and secured rates, with the
  percentile distribution and volume behind each print.

No API key. All amounts are US dollars.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Mapping, TypeVar

from digital_oracle.cache import TTLCache
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._series import Observation, delta_over_days, parse_iso_date, sorted_observations
from .base import ProviderParseError, SignalProvider

NYFED_API_URL = "https://markets.newyorkfed.org/api"
NYFED_TTL_SECONDS = 600.0

_Parsed = TypeVar("_Parsed")

#: Reference rates and the URL segment each lives under.
_RATE_PATHS = {
    "EFFR": "unsecured/effr",
    "OBFR": "unsecured/obfr",
    "SOFR": "secured/sofr",
    "TGCR": "secured/tgcr",
    "BGCR": "secured/bgcr",
}


@dataclass(frozen=True)
class NyFedRate:
    rate_type: str  # "EFFR", "SOFR", ...
    date: str
    rate: float
    percentile_1: float | None
    percentile_25: float | None
    percentile_75: float | None
    percentile_99: float | None
    volume_usd_bn: float | None
    target_from: float | None = None
    target_to: float | None = None

    @property
    def spread_to_target_ceiling_bp(self) -> float | None:
        """Rate minus the top of the Fed's target range, in basis points."""
        if self.target_to is None:
            return None
        return round((self.rate - self.target_to) * 100.0, 4)

    @property
    def tail_spread_bp(self) -> float | None:
        """99th percentile minus the median print: how stressed the worst borrowers are."""
        if self.percentile_99 is None:
            return None
        return round((self.percentile_99 - self.rate) * 100.0, 4)


@dataclass(frozen=True)
class NyFedOperation:
    date: str
    operation_type: str  # "Reverse Repo" | "Repo"
    accepted_usd: float
    submitted_usd: float | None
    counterparties: int | None
    rate: float | None  # award rate (RRP) or minimum bid rate (SRF)


@dataclass(frozen=True)
class NyFedFacilityUsage:
    """Daily accepted amount at a Fed facility, oldest first."""

    facility: str  # "ON RRP" | "SRF"
    operations: tuple[NyFedOperation, ...]
    daily_totals: tuple[Observation, ...]

    @property
    def latest_date(self) -> str:
        return self.daily_totals[-1].date

    @property
    def latest_usd(self) -> float:
        return self.daily_totals[-1].value

    @property
    def delta_7d(self) -> float | None:
        return delta_over_days(self.daily_totals, 7)

    @property
    def delta_30d(self) -> float | None:
        return delta_over_days(self.daily_totals, 30)

    @property
    def peak_usd(self) -> float:
        return max(row.value for row in self.daily_totals)

    @property
    def latest_rate(self) -> float | None:
        for operation in reversed(self.operations):
            if operation.rate is not None:
                return operation.rate
        return None

    @property
    def latest_counterparties(self) -> int | None:
        latest = self.latest_date
        counts = [op.counterparties for op in self.operations if op.date == latest and op.counterparties is not None]
        return sum(counts) if counts else None


def _parse_rate(raw: Mapping[str, Any]) -> NyFedRate | None:
    rate = _coerce_float(raw.get("percentRate"))
    day = parse_iso_date(raw.get("effectiveDate"))
    rate_type = raw.get("type")
    if rate is None or day is None or not isinstance(rate_type, str):
        return None
    return NyFedRate(
        rate_type=rate_type,
        date=day.isoformat(),
        rate=rate,
        percentile_1=_coerce_float(raw.get("percentPercentile1")),
        percentile_25=_coerce_float(raw.get("percentPercentile25")),
        percentile_75=_coerce_float(raw.get("percentPercentile75")),
        percentile_99=_coerce_float(raw.get("percentPercentile99")),
        volume_usd_bn=_coerce_float(raw.get("volumeInBillions")),
        target_from=_coerce_float(raw.get("targetRateFrom")),
        target_to=_coerce_float(raw.get("targetRateTo")),
    )


def _rate_rows(payload: Any) -> list[NyFedRate]:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("refRates"), list):
        raise ProviderParseError("expected NY Fed payload.refRates to be a list")
    rows = []
    for raw in payload["refRates"]:
        if isinstance(raw, Mapping):
            parsed = _parse_rate(raw)
            if parsed is not None:
                rows.append(parsed)
    return rows


def _parse_operations(payload: Any) -> list[NyFedOperation]:
    if not isinstance(payload, Mapping):
        raise ProviderParseError("expected NY Fed repo payload to be an object")
    repo = payload.get("repo")
    if not isinstance(repo, Mapping) or not isinstance(repo.get("operations"), list):
        raise ProviderParseError("expected NY Fed payload.repo.operations to be a list")
    operations: list[NyFedOperation] = []
    for raw in repo["operations"]:
        if not isinstance(raw, Mapping):
            continue
        day = parse_iso_date(raw.get("operationDate"))
        accepted = _coerce_float(raw.get("totalAmtAccepted"))
        if day is None or accepted is None:
            continue
        # Only overnight operations describe the standing facilities.
        term = raw.get("term")
        if isinstance(term, str) and term.strip().lower() != "overnight":
            continue
        rate: float | None = None
        details = raw.get("details")
        if isinstance(details, list):
            for detail in details:
                if not isinstance(detail, Mapping):
                    continue
                # ``is None`` rather than ``or``: a 0.00% award rate (the ON RRP
                # rate through mid-2021) is a real rate, not a missing one.
                rate = _coerce_float(detail.get("percentAwardRate"))
                if rate is None:
                    rate = _coerce_float(detail.get("percentOfferingRate"))
                if rate is not None:
                    break
        counterparties = _coerce_float(raw.get("acceptedCpty"))
        operations.append(
            NyFedOperation(
                date=day.isoformat(),
                operation_type=str(raw.get("operationType") or ""),
                accepted_usd=accepted,
                submitted_usd=_coerce_float(raw.get("totalAmtSubmitted")),
                counterparties=int(counterparties) if counterparties is not None else None,
                rate=rate,
            )
        )
    operations.sort(key=lambda operation: operation.date)
    return operations


class NyFedProvider(SignalProvider):
    provider_id = "nyfed"
    display_name = "NY Fed Markets (repo & reference rates)"
    capabilities = ("reverse_repo", "standing_repo", "reference_rates")

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient()
        self.cache = cache if cache is not None else TTLCache()

    def _get(
        self,
        path: str,
        parse: Callable[[Any], _Parsed],
        params: Mapping[str, object] | None = None,
    ) -> _Parsed:
        """Fetch ``path`` and cache what ``parse`` makes of it.

        ``parse`` runs inside the cached call, so an empty or malformed answer
        raises there and is never stored: the next call asks upstream again
        instead of replaying a bad response for the ten-minute TTL.
        """
        key = ("nyfed", path, tuple(sorted((params or {}).items())))
        return self.cache.get_or_call(
            key,
            NYFED_TTL_SECONDS,
            lambda: parse(self.http_client.get_json(f"{NYFED_API_URL}/{path}", params=params)),
        )

    # ── reference rates ──────────────────────────────────────────

    def get_reference_rates(self) -> dict[str, NyFedRate]:
        """Latest EFFR, OBFR, SOFR, TGCR and BGCR, keyed by rate type."""

        def parse(payload: Any) -> dict[str, NyFedRate]:
            rates = {row.rate_type: row for row in _rate_rows(payload)}
            if "SOFR" not in rates and "EFFR" not in rates:
                raise ProviderParseError("NY Fed latest rates carry neither SOFR nor EFFR")
            return rates

        # A copy, so a caller editing the dict cannot change the cached answer.
        return dict(self._get("rates/all/latest.json", parse))

    def get_rate_history(self, rate_type: str = "SOFR", *, days: int = 45) -> list[NyFedRate]:
        """Daily prints of one reference rate, oldest first."""
        cleaned = rate_type.strip().upper()
        path = _RATE_PATHS.get(cleaned)
        if path is None:
            raise ValueError(f"unknown reference rate {rate_type!r}; use one of {', '.join(_RATE_PATHS)}")
        end = date.today()
        start = end - timedelta(days=max(1, days))

        def parse(payload: Any) -> tuple[NyFedRate, ...]:
            rows = _rate_rows(payload)
            if not rows:
                raise ProviderParseError(f"NY Fed returned no {cleaned} prints since {start.isoformat()}")
            rows.sort(key=lambda row: row.date)
            return tuple(rows)

        return list(
            self._get(
                f"rates/{path}/search.json",
                parse,
                {"startDate": start.isoformat(), "endDate": end.isoformat()},
            )
        )

    # ── facilities ───────────────────────────────────────────────

    def _facility(self, facility: str, operation_type: str, days: int) -> NyFedFacilityUsage:
        end = date.today()
        start = end - timedelta(days=max(7, days))

        def parse(payload: Any) -> NyFedFacilityUsage:
            operations = [
                operation
                for operation in _parse_operations(payload)
                if operation.operation_type.lower() == operation_type.lower()
            ]
            if not operations:
                raise ProviderParseError(
                    f"NY Fed returned no {operation_type} operations since {start.isoformat()}"
                )
            totals: dict[str, float] = {}
            for operation in operations:
                totals[operation.date] = totals.get(operation.date, 0.0) + operation.accepted_usd
            return NyFedFacilityUsage(
                facility=facility,
                operations=tuple(operations),
                daily_totals=sorted_observations(Observation(day, total) for day, total in totals.items()),
            )

        return self._get(
            "rp/results/search.json",
            parse,
            {
                "startDate": start.isoformat(),
                "endDate": end.isoformat(),
                "operationTypes": operation_type,
            },
        )

    def get_reverse_repo(self, *, days: int = 45) -> NyFedFacilityUsage:
        """Overnight reverse repo (ON RRP) take-up per day, in dollars."""
        return self._facility("ON RRP", "Reverse Repo", days)

    def get_standing_repo(self, *, days: int = 45) -> NyFedFacilityUsage:
        """Standing repo facility (SRF) borrowing per day, in dollars.

        The SRF runs two operations a day (morning and afternoon); they are
        summed into one daily total.
        """
        return self._facility("SRF", "Repo", days)

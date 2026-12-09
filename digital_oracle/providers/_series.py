"""Dated observations and the delta arithmetic every v1.2 provider shares.

A signal is only useful with its date attached and with a sense of where it
came from, so each new provider returns ``Observation`` rows (oldest first) and
derives its 7d / 30d / 90d changes through the same helper. Keeping this in one
place means "30 days ago" has one definition across FRED, CBOE, the NY Fed,
DefiLlama and China data.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Sequence


@dataclass(frozen=True)
class Observation:
    """One dated value. ``date`` is ISO ``YYYY-MM-DD``."""

    date: str
    value: float


def parse_iso_date(text: object) -> date | None:
    """``YYYY-MM-DD`` (anything after the tenth character is ignored) → ``date``."""
    if not isinstance(text, str) or len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def parse_us_date(text: object) -> str | None:
    """``MM/DD/YYYY`` → ISO date string (CBOE and TreasuryDirect CSV style)."""
    if not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text.strip(), "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None


def utc_date_from_epoch(seconds: float, *, offset_seconds: float = 0.0) -> str:
    """Epoch seconds → ISO date, optionally shifted into an exchange's local day."""
    moment = datetime.fromtimestamp(seconds + offset_seconds, tz=timezone.utc)
    return moment.date().isoformat()


def utc_iso_from_epoch(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sorted_observations(rows: Iterable[Observation]) -> tuple[Observation, ...]:
    """Oldest first, one row per date (a later duplicate wins)."""
    by_date: dict[str, Observation] = {}
    for row in rows:
        by_date[row.date] = row
    return tuple(by_date[key] for key in sorted(by_date))


def value_on_or_before(
    observations: Sequence[Observation], target: date
) -> Observation | None:
    """Latest observation dated on or before ``target`` (observations oldest first)."""
    found: Observation | None = None
    for row in observations:
        row_date = parse_iso_date(row.date)
        if row_date is None:
            continue
        if row_date <= target:
            found = row
        else:
            break
    return found


def delta_over_days(
    observations: Sequence[Observation],
    days: int,
    *,
    max_gap_days: int | None = None,
) -> float | None:
    """Change from the observation ``days`` before the latest one to the latest.

    The reference is the last observation on or before ``latest - days``. It is
    rejected (``None``) when it lies more than ``max_gap_days`` further back —
    by default half the window again, at least 5 days — so a quarterly series
    never reports last quarter's value as its "7-day change", and a feed with a
    hole in it does not silently stretch the window.
    """
    if len(observations) < 2:
        return None
    latest = observations[-1]
    latest_date = parse_iso_date(latest.date)
    if latest_date is None:
        return None
    target = latest_date - timedelta(days=days)
    reference = value_on_or_before(observations[:-1], target)
    if reference is None:
        return None
    reference_date = parse_iso_date(reference.date)
    if reference_date is None:
        return None
    tolerance = max_gap_days if max_gap_days is not None else max(5, days // 2)
    if (target - reference_date).days > tolerance:
        return None
    return round(latest.value - reference.value, 10)


def pct_change(new: float | None, old: float | None) -> float | None:
    """Percent change from ``old`` to ``new`` (``None`` when undefined)."""
    if new is None or old is None or old == 0:
        return None
    return (new / old - 1.0) * 100.0


def age_in_days(as_of: object, *, today: date | None = None) -> int | None:
    """Whole days between ``as_of`` (ISO date or timestamp) and today (UTC)."""
    parsed = parse_iso_date(as_of)
    if parsed is None:
        return None
    reference = today or datetime.now(timezone.utc).date()
    return (reference - parsed).days


def percentile(sorted_values: Sequence[float], fraction: float) -> float | None:
    """Linear-interpolated percentile of an already sorted sequence."""
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = min(max(fraction, 0.0), 1.0) * (len(sorted_values) - 1)
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = position - lower
    return float(sorted_values[lower]) * (1.0 - weight) + float(sorted_values[upper]) * weight

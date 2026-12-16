"""Zillow's national rent and home-value indexes: shelter inflation, months early.

Shelter is the largest component of the US CPI and the slowest: the official
rent measures average over leases signed months ago. Zillow's Observed Rent
Index (ZORI) tracks *asking* rents on new listings, so its year-over-year rate
turns well before CPI shelter does — by roughly six to twelve months. The
Home Value Index (ZHVI) does the same for house prices.

Both are public CSV files, no key. They hold one row per metro area and one
column per month, and the first data row is the national total. Only that row
is needed, so the provider reads just the head of the file with an HTTP range
request: a few kilobytes instead of 1 MB (ZORI) or 4.5 MB (ZHVI). A client
that cannot do range reads falls back to the whole file.

Traps:

* **Monthly, published mid-month for the month before.** A reading is 2–6
  weeks old by design and has no 7-day change.
* The ZORI file here is smoothed but **not seasonally adjusted**: rents rise
  every spring. Read the year-over-year rate; the month-over-month one mostly
  shows the season. ZHVI is smoothed and seasonally adjusted.
* Columns are month-end dates (``2026-10-31``); the index level is dollars.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from typing import Any

from digital_oracle.cache import TTLCache
from digital_oracle.http import TextHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._series import Observation, delta_over_days, parse_iso_date, pct_change, sorted_observations
from .base import ProviderError, ProviderParseError, SignalProvider

ZILLOW_CSV_ROOT = "https://files.zillowstatic.com/research/public_csvs"
ZORI_URL = f"{ZILLOW_CSV_ROOT}/zori/Metro_zori_uc_sfrcondomfr_sm_month.csv"
ZHVI_URL = f"{ZILLOW_CSV_ROOT}/zhvi/Metro_zhvi_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv"

ZILLOW_TTL_SECONDS = 6 * 3600.0

#: Enough for the header and the national row of either file, with years to spare.
PREFIX_BYTES = 96 * 1024

NATIONAL_REGION = "United States"

#: Months compared for the year-over-year rate.
YOY_MONTHS = 12


@dataclass(frozen=True)
class ZillowMetric:
    key: str  # "zori" | "zhvi"
    title: str
    url: str
    seasonally_adjusted: bool
    note: str


ZILLOW_METRICS: dict[str, ZillowMetric] = {
    "zori": ZillowMetric(
        "zori", "US typical asking rent (Zillow ZORI)", ZORI_URL, False,
        "asking rents on new listings: leads CPI shelter by roughly 6-12 months; "
        "not seasonally adjusted, so read the year-over-year rate",
    ),
    "zhvi": ZillowMetric(
        "zhvi", "US typical home value (Zillow ZHVI)", ZHVI_URL, True,
        "typical value of the middle third of homes, smoothed and seasonally adjusted; "
        "leads the Case-Shiller index by about two months",
    ),
}


@dataclass(frozen=True)
class ZillowSeries:
    """One national monthly index, oldest observation first, in dollars."""

    metric: ZillowMetric
    region: str
    observations: tuple[Observation, ...]

    @property
    def as_of(self) -> str:
        return self.observations[-1].date

    @property
    def latest_value(self) -> float:
        return self.observations[-1].value

    def _months_back(self, months: int, *, end: int = -1) -> Observation | None:
        index = len(self.observations) + end - months
        return self.observations[index] if index >= 0 else None

    @property
    def mom_pct(self) -> float | None:
        previous = self._months_back(1)
        return None if previous is None else pct_change(self.latest_value, previous.value)

    @property
    def yoy_pct(self) -> float | None:
        previous = self._months_back(YOY_MONTHS)
        return None if previous is None else pct_change(self.latest_value, previous.value)

    @property
    def yoy_series(self) -> tuple[Observation, ...]:
        """The year-over-year rate for every month that has a year of history behind it."""
        rows = self.observations
        return tuple(
            Observation(rows[index].date, pct_change(rows[index].value, rows[index - YOY_MONTHS].value) or 0.0)
            for index in range(YOY_MONTHS, len(rows))
            if rows[index - YOY_MONTHS].value
        )

    @property
    def yoy_change_1m(self) -> float | None:
        """This month's year-over-year rate minus last month's, in percentage points."""
        series = self.yoy_series
        return None if len(series) < 2 else series[-1].value - series[-2].value

    @property
    def delta_30d(self) -> float | None:
        """Change in the level from the previous month, in dollars."""
        return delta_over_days(self.observations, 30)


def parse_national_row(text: str, *, region: str = NATIONAL_REGION) -> tuple[Observation, ...] | None:
    """Monthly observations for ``region`` from the head of a Zillow CSV.

    ``text`` may be cut off mid-file: only complete lines are read. Returns
    ``None`` when the region's row is not (wholly) inside ``text``, so the
    caller can fetch more; raises when the header itself is not a Zillow one.
    """
    complete, newline, _ = text.rpartition("\n")
    if not newline:
        return None
    rows = csv.reader(io.StringIO(complete))
    header = next(rows, None)
    if not header or "RegionName" not in header:
        raise ProviderParseError("Zillow CSV has no RegionName column")
    name_index = header.index("RegionName")
    date_columns = [
        (index, column) for index, column in enumerate(header) if parse_iso_date(column) is not None
    ]
    if not date_columns:
        raise ProviderParseError("Zillow CSV header carries no month columns")
    for row in rows:
        if len(row) <= name_index or row[name_index] != region:
            continue
        observations = [
            Observation(column, value)
            for index, column in date_columns
            if index < len(row) and (value := _coerce_float(row[index])) is not None and value > 0
        ]
        if len(row) < len(header):
            return None  # the row was cut by the byte limit
        return sorted_observations(observations)
    return None


class ZillowProvider(SignalProvider):
    provider_id = "zillow"
    display_name = "Zillow US rent (ZORI) & home value (ZHVI) indexes"
    capabilities = ("us_rent_index", "us_home_value_index")

    def __init__(
        self,
        http_client: TextHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
        prefix_bytes: int = PREFIX_BYTES,
    ) -> None:
        self.http_client: Any = http_client or UrllibJsonClient(timeout_seconds=45.0)
        self.cache = cache if cache is not None else TTLCache()
        self.prefix_bytes = prefix_bytes

    def _national_row(self, metric: ZillowMetric) -> tuple[Observation, ...]:
        read_prefix = getattr(self.http_client, "get_text_prefix", None)
        if callable(read_prefix) and self.prefix_bytes > 0:
            observations = parse_national_row(read_prefix(metric.url, max_bytes=self.prefix_bytes))
            if observations:
                return observations
        # No range support, or the national row was not in the head: read it all.
        observations = parse_national_row(self.http_client.get_text(metric.url) + "\n")
        if not observations:
            raise ProviderParseError(f"Zillow {metric.key.upper()} file has no {NATIONAL_REGION!r} row")
        return observations

    def get_series(self, metric: str) -> ZillowSeries:
        """The national monthly series for ``"zori"`` (rent) or ``"zhvi"`` (home value)."""
        info = ZILLOW_METRICS.get(metric.strip().lower())
        if info is None:
            raise ValueError(f"unknown Zillow metric {metric!r}; choose from: {', '.join(ZILLOW_METRICS)}")
        observations = self.cache.get_or_call(
            ("zillow", info.key), ZILLOW_TTL_SECONDS, lambda: self._national_row(info)
        )
        if len(observations) < 2:
            raise ProviderError(f"Zillow {info.key.upper()} national row has fewer than two months")
        return ZillowSeries(metric=info, region=NATIONAL_REGION, observations=observations)

    def get_rent_index(self) -> ZillowSeries:
        """ZORI: the typical US asking rent, monthly, with MoM and YoY rates."""
        return self.get_series("zori")

    def get_home_value_index(self) -> ZillowSeries:
        """ZHVI: the typical US home value, monthly, with MoM and YoY rates."""
        return self.get_series("zhvi")

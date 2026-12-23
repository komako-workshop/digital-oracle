"""FRED market-pricing and liquidity series, without an API key.

FRED's official API needs a key, but the CSV behind every chart on the site
(``fredgraph.csv?id=<SERIES>``) does not. This provider reads that CSV for a
curated whitelist of series that are *prices or flows set by money*: credit
spreads, breakevens, real yields, funding rates, financial conditions. Lagging
survey statistics (CPI, payrolls, sentiment polls) are deliberately left out —
they are opinions about the past, not positions on the future.

One series per request: asking for several ids at once makes FRED answer with
a ZIP archive instead of CSV.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, timedelta
from io import StringIO
from typing import Protocol, Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.concurrent import gather
from digital_oracle.http import TextHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._series import Observation, delta_over_days, parse_iso_date, sorted_observations
from .base import ProviderParseError, SignalProvider

FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"

#: FRED republishes daily series the next business day and its CSV is cached
#: at the edge, so a short TTL costs nothing in freshness.
FRED_TTL_SECONDS = 900.0

#: How many days without a new observation each cadence tolerates before the
#: series is called stale (weekends, holidays and publication lag included).
#: Monthly series are dated by the first day of the month they describe and are
#: published in the following month, so the newest one is normally up to ~70
#: days old (November, dated 11-01, stands until early January).
MAX_AGE_DAYS = {"daily": 6, "weekly": 13, "monthly": 75, "quarterly": 125}


class FredHttpClient(TextHttpClient, Protocol):
    pass


@dataclass(frozen=True)
class FredSeriesInfo:
    series_id: str
    title: str
    unit: str
    frequency: str  # "daily" | "weekly" | "monthly" | "quarterly"
    category: str
    note: str = ""

    @property
    def max_age_days(self) -> int:
        return MAX_AGE_DAYS.get(self.frequency, 6)


def _info(series_id: str, title: str, unit: str, frequency: str, category: str, note: str = "") -> FredSeriesInfo:
    return FredSeriesInfo(series_id, title, unit, frequency, category, note)


#: The curated whitelist. Everything here is a market price, a market-implied
#: expectation or a liquidity quantity.
FRED_SERIES: dict[str, FredSeriesInfo] = {
    info.series_id: info
    for info in (
        _info("BAMLH0A0HYM2", "US High Yield OAS", "%", "daily", "credit",
              "ICE BofA option-adjusted spread of junk bonds over Treasuries; widening = credit stress"),
        _info("BAMLC0A0CM", "US Investment Grade OAS", "%", "daily", "credit",
              "ICE BofA option-adjusted spread of IG corporates over Treasuries"),
        _info("T10YIE", "10Y Breakeven Inflation", "%", "daily", "inflation",
              "inflation rate that equalizes 10Y nominal and TIPS returns"),
        _info("T5YIFR", "5Y5Y Forward Inflation Expectation", "%", "daily", "inflation",
              "market-implied average inflation for the five years starting in five years"),
        _info("DFII10", "10Y TIPS Real Yield", "%", "daily", "rates",
              "real cost of money; the main driver of gold and long-duration assets"),
        _info("T10Y2Y", "10Y-2Y Treasury Spread", "%", "daily", "rates",
              "curve slope; negative = inverted, re-steepening after inversion precedes recessions"),
        _info("SOFR", "Secured Overnight Financing Rate", "%", "daily", "funding",
              "overnight Treasury repo rate; spikes above the Fed range = dollar funding stress"),
        _info("NFCI", "Chicago Fed National Financial Conditions Index", "index", "weekly", "conditions",
              "0 = average conditions; positive = tighter than average"),
        _info("MORTGAGE30US", "30Y Fixed Mortgage Rate", "%", "weekly", "housing",
              "Freddie Mac weekly survey of rates lenders actually quoted"),
        _info("GDPNOW", "Atlanta Fed GDPNow", "% SAAR", "quarterly", "growth",
              "model nowcast of current-quarter real GDP growth; dated by quarter start"),
        _info("SAHMREALTIME", "Sahm Rule Recession Indicator", "pp", "monthly", "growth",
              "3-month average unemployment rate minus its 12-month low; >= 0.50 has marked every recession start"),
        # Supporting series for derived cards (CN-US spread, 2s10s legs, net liquidity).
        _info("DGS10", "10Y Treasury Yield", "%", "daily", "rates",
              "constant-maturity 10-year Treasury yield"),
        _info("DGS2", "2Y Treasury Yield", "%", "daily", "rates",
              "constant-maturity 2-year Treasury yield; the market's read on the Fed path"),
        _info("WALCL", "Fed Total Assets", "USD mn", "weekly", "liquidity",
              "Federal Reserve balance sheet (H.4.1, Wednesday level)"),
    )
}


@dataclass(frozen=True)
class FredSeries:
    series_id: str
    title: str
    unit: str
    frequency: str
    category: str
    note: str
    observations: tuple[Observation, ...]  # oldest first, missing rows dropped

    @property
    def latest(self) -> Observation:
        return self.observations[-1]

    @property
    def latest_value(self) -> float:
        return self.observations[-1].value

    @property
    def latest_date(self) -> str:
        return self.observations[-1].date

    @property
    def previous(self) -> Observation | None:
        return self.observations[-2] if len(self.observations) >= 2 else None

    @property
    def change_vs_previous(self) -> float | None:
        """Change against the prior observation, whatever the cadence."""
        previous = self.previous
        return None if previous is None else self.latest_value - previous.value

    @property
    def delta_7d(self) -> float | None:
        return delta_over_days(self.observations, 7)

    @property
    def delta_30d(self) -> float | None:
        return delta_over_days(self.observations, 30)

    @property
    def delta_90d(self) -> float | None:
        return delta_over_days(self.observations, 90)

    @property
    def max_age_days(self) -> int:
        return MAX_AGE_DAYS.get(self.frequency, 6)

    def history(self, limit: int | None = None) -> tuple[Observation, ...]:
        if limit is None or limit <= 0:
            return self.observations
        return self.observations[-limit:]


def parse_fred_csv(text: str, *, series_id: str) -> tuple[Observation, ...]:
    """Parse ``fredgraph.csv``. Missing observations are ``"."`` or empty."""
    if not isinstance(text, str) or not text.strip():
        raise ProviderParseError(f"empty FRED response for {series_id}")
    try:
        # Materialise first: a binary answer (several ids at once come back as
        # a ZIP) makes the csv module raise on Python 3.10 ("line contains NUL").
        table = list(csv.reader(StringIO(text.lstrip("﻿"))))
    except csv.Error as exc:
        raise ProviderParseError(f"unexpected FRED response for {series_id}: not CSV ({exc})") from exc
    if not table:  # pragma: no cover - guarded by the emptiness check
        raise ProviderParseError(f"empty FRED response for {series_id}")
    reader = iter(table)
    header = next(reader)
    if len(header) < 2 or "date" not in header[0].strip().lower():
        # A wrong id (or several ids at once) answers with HTML or a ZIP.
        raise ProviderParseError(
            f"unexpected FRED response for {series_id}: header {header[:2]!r}"
        )

    rows: list[Observation] = []
    for row in reader:
        if len(row) < 2:
            continue
        observed = parse_iso_date(row[0].strip())
        raw = row[1].strip()
        if observed is None or raw in ("", "."):
            continue
        value = _coerce_float(raw)
        if value is None:
            continue
        rows.append(Observation(observed.isoformat(), value))
    if not rows:
        raise ProviderParseError(f"FRED series {series_id} has no observations in the window")
    return sorted_observations(rows)


class FredProvider(SignalProvider):
    provider_id = "fred"
    display_name = "FRED (keyless CSV)"
    capabilities = ("credit_spreads", "inflation_expectations", "real_yields", "financial_conditions")

    def __init__(
        self,
        http_client: FredHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
        cache_ttl_seconds: float = FRED_TTL_SECONDS,
    ) -> None:
        self.http_client: FredHttpClient = http_client or UrllibJsonClient()
        self.cache = cache if cache is not None else TTLCache()
        self.cache_ttl_seconds = cache_ttl_seconds

    def list_series(self) -> list[FredSeriesInfo]:
        """The curated whitelist, in declaration order."""
        return list(FRED_SERIES.values())

    def get_series(
        self,
        series_id: str,
        *,
        history_days: int = 400,
        allow_unlisted: bool = False,
    ) -> FredSeries:
        """Latest value, date, 7d/30d/90d deltas and history for one series.

        ``series_id`` must be on the whitelist unless ``allow_unlisted`` is set;
        the guard exists so an agent cannot quietly pull survey statistics and
        present them as market pricing.
        """
        cleaned = series_id.strip().upper()
        if not cleaned or not cleaned.replace("_", "").isalnum():
            raise ValueError(f"invalid FRED series id: {series_id!r}")
        info = FRED_SERIES.get(cleaned)
        if info is None:
            if not allow_unlisted:
                raise ValueError(
                    f"{cleaned} is not on the curated FRED whitelist "
                    f"({', '.join(FRED_SERIES)}); pass allow_unlisted=True to fetch it anyway"
                )
            info = FredSeriesInfo(cleaned, cleaned, "", "daily", "unlisted")

        days = max(120, history_days)
        start = (date.today() - timedelta(days=days)).isoformat()

        def fetch() -> tuple[Observation, ...]:
            text = self.http_client.get_text(FRED_CSV_URL, params={"id": cleaned, "cosd": start})
            return parse_fred_csv(text, series_id=cleaned)

        observations = self.cache.get_or_call(
            ("fred", cleaned, start), self.cache_ttl_seconds, fetch
        )
        return FredSeries(
            series_id=info.series_id,
            title=info.title,
            unit=info.unit,
            frequency=info.frequency,
            category=info.category,
            note=info.note,
            observations=observations,
        )

    def get_many(
        self,
        series_ids: Sequence[str] | None = None,
        *,
        history_days: int = 400,
        max_workers: int = 6,
    ) -> dict[str, FredSeries]:
        """Fetch several series in parallel (one request each).

        Series that fail are left out of the result rather than failing the
        batch; ask :meth:`get_series` directly when the error matters.
        """
        ids = [sid.strip().upper() for sid in (series_ids or FRED_SERIES)]
        outcome = gather(
            {sid: (lambda sid=sid: self.get_series(sid, history_days=history_days)) for sid in ids},
            max_workers=max_workers,
        )
        return {sid: outcome.results[sid] for sid in ids if sid in outcome.results}

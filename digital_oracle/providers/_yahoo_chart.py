"""Stdlib access to Yahoo Finance's public chart endpoint.

``YahooPriceProvider`` needs the third-party ``yfinance`` package. The v1.2
signal layer only needs daily closes for a handful of symbols (Fed funds
futures, ``CNH=X``, ``HG=F`` …), and the chart endpoint serves those as plain
JSON without a key, cookie or crumb — so this helper keeps the new providers
dependency-free.

Yahoo throttles browser-looking User-Agents on this endpoint (HTTP 429) while
answering a plain client string, so the default ``UrllibJsonClient`` headers
are deliberately left alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import quote

from digital_oracle.http import JsonHttpClient

from ._coerce import _coerce_float
from ._series import (
    Observation,
    delta_over_days,
    sorted_observations,
    utc_date_from_epoch,
    utc_iso_from_epoch,
)
from .base import ProviderParseError

YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart"


@dataclass(frozen=True)
class YahooChartSeries:
    """Daily closes for one Yahoo symbol, oldest first."""

    symbol: str
    price: float | None
    market_time: str | None
    currency: str | None
    instrument_type: str | None
    short_name: str | None
    observations: tuple[Observation, ...]

    @property
    def latest(self) -> Observation | None:
        return self.observations[-1] if self.observations else None

    @property
    def latest_value(self) -> float | None:
        if self.price is not None:
            return self.price
        return self.observations[-1].value if self.observations else None

    @property
    def latest_date(self) -> str | None:
        return self.observations[-1].date if self.observations else None

    def delta(self, days: int) -> float | None:
        return delta_over_days(self.observations, days)

    def pct_delta(self, days: int) -> float | None:
        change = self.delta(days)
        if change is None or not self.observations:
            return None
        base = self.observations[-1].value - change
        if base == 0:
            return None
        return change / base * 100.0


def parse_chart(payload: Any, *, symbol: str) -> YahooChartSeries:
    if not isinstance(payload, Mapping):
        raise ProviderParseError("expected Yahoo chart payload to be an object")
    chart = payload.get("chart")
    if not isinstance(chart, Mapping):
        raise ProviderParseError("expected Yahoo chart payload.chart to be an object")
    results = chart.get("result")
    if not isinstance(results, list) or not results or not isinstance(results[0], Mapping):
        error = chart.get("error")
        raise ProviderParseError(f"Yahoo chart returned no result for {symbol}: {error}")
    result = results[0]
    meta = result.get("meta") if isinstance(result.get("meta"), Mapping) else {}
    offset = _coerce_float(meta.get("gmtoffset")) or 0.0

    timestamps = result.get("timestamp") or []
    closes: list[object] = []
    indicators = result.get("indicators")
    if isinstance(indicators, Mapping):
        quotes = indicators.get("quote")
        if isinstance(quotes, list) and quotes and isinstance(quotes[0], Mapping):
            closes = list(quotes[0].get("close") or [])

    rows: list[Observation] = []
    for stamp, close in zip(timestamps, closes):
        seconds = _coerce_float(stamp)
        value = _coerce_float(close)
        if seconds is None or value is None:
            continue
        rows.append(Observation(utc_date_from_epoch(seconds, offset_seconds=offset), value))

    market_seconds = _coerce_float(meta.get("regularMarketTime"))
    return YahooChartSeries(
        symbol=str(meta.get("symbol") or symbol),
        price=_coerce_float(meta.get("regularMarketPrice")),
        market_time=utc_iso_from_epoch(market_seconds) if market_seconds else None,
        currency=meta.get("currency") if isinstance(meta.get("currency"), str) else None,
        instrument_type=(
            meta.get("instrumentType") if isinstance(meta.get("instrumentType"), str) else None
        ),
        short_name=meta.get("shortName") if isinstance(meta.get("shortName"), str) else None,
        observations=sorted_observations(rows),
    )


def fetch_chart(
    http_client: JsonHttpClient,
    symbol: str,
    *,
    range_: str = "3mo",
    interval: str = "1d",
) -> YahooChartSeries:
    """Fetch daily closes for ``symbol`` (``GC=F``, ``^VIX3M``, ``ZQH27.CBT`` …)."""
    cleaned = symbol.strip()
    if not cleaned:
        raise ValueError("symbol is required")
    payload = http_client.get_json(
        f"{YAHOO_CHART_URL}/{quote(cleaned, safe='=.-')}",
        params={"range": range_, "interval": interval},
    )
    series = parse_chart(payload, symbol=cleaned)
    if not series.observations and series.price is None:
        raise ProviderParseError(f"Yahoo chart for {cleaned} carries no prices")
    return series

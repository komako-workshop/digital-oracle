"""Stdlib access to Yahoo Finance's public chart endpoint.

``YahooPriceProvider`` prefers the third-party ``yfinance`` package. The v1.2
signal layer only needs daily closes for a handful of symbols (Fed funds
futures, ``CNH=X``, ``HG=F`` …), and the chart endpoint serves those as plain
JSON without a key, cookie or crumb — so this helper keeps the new providers
dependency-free. ``fetch_chart_bars`` returns full OHLCV rows from the same
endpoint: it is what ``YahooPriceProvider`` falls back to when ``yfinance``
is not installed.

Yahoo throttles browser-looking User-Agents on this endpoint (HTTP 429) while
answering a plain client string, so the default ``UrllibJsonClient`` headers
are deliberately left alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable, Mapping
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


def _exchange_day(meta: Mapping[str, Any]) -> Callable[[float], str]:
    """Epoch seconds → the exchange's calendar day (ISO), for one chart's ``meta``.

    Yahoo stamps daily futures and FX bars, and every weekly and monthly bar,
    at local midnight. ``gmtoffset`` is the exchange's offset *today*, so
    applying it to a bar from the other side of a daylight-saving change puts
    that bar on the previous day (a Monday gold bar dated Sunday). The zone
    name gives each bar its own offset. Where the interpreter has no time-zone
    database (some Windows and minimal container installs) the fixed offset is
    the fallback, which is exact for every bar in the current DST period.
    """
    offset = _coerce_float(meta.get("gmtoffset")) or 0.0
    name = meta.get("exchangeTimezoneName")
    zone = None
    if isinstance(name, str) and name:
        try:
            from zoneinfo import ZoneInfo

            zone = ZoneInfo(name)
        except Exception:  # noqa: BLE001 — unknown zone or no tz database: use the offset
            zone = None
    if zone is None:
        return lambda seconds: utc_date_from_epoch(seconds, offset_seconds=offset)
    return lambda seconds: datetime.fromtimestamp(seconds, zone).date().isoformat()


def _same_period(first: str, second: str, granularity: str) -> bool:
    """Whether two ISO days fall in the same week (``1wk``) or month (``1mo``)."""
    a, b = date.fromisoformat(first), date.fromisoformat(second)
    if granularity == "1wk":
        return a.isocalendar()[:2] == b.isocalendar()[:2]
    if granularity == "1mo":
        return (a.year, a.month) == (b.year, b.month)
    return False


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
    day_of = _exchange_day(meta)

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
        rows.append(Observation(day_of(seconds), value))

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


def parse_chart_bars(payload: Any, *, symbol: str, adjust: bool = True) -> list[dict[str, Any]]:
    """Daily / weekly / monthly OHLCV rows from a chart payload, oldest first.

    Each row is ``{"Date", "Open", "High", "Low", "Close", "Volume"}``, the
    shape ``YahooPriceProvider`` already consumes. A bar with no close (a
    holiday placeholder) is dropped. With ``adjust`` the prices are scaled by
    ``adjclose / close`` when Yahoo sends an adjusted close, which is what
    ``yfinance`` does by default, so both backends return the same series.

    On weekly and monthly charts Yahoo sends the session in progress as a
    separate last row; it is folded into the bar of its week or month (open
    kept, high and low widened, close replaced, volume added), again as
    ``yfinance`` does, so the current period is one bar and not two.
    """
    if not isinstance(payload, Mapping):
        raise ProviderParseError("expected Yahoo chart payload to be an object")
    chart = payload.get("chart")
    if not isinstance(chart, Mapping):
        raise ProviderParseError("expected Yahoo chart payload.chart to be an object")
    results = chart.get("result")
    if not isinstance(results, list) or not results or not isinstance(results[0], Mapping):
        raise ProviderParseError(f"Yahoo chart returned no result for {symbol}: {chart.get('error')}")
    result = results[0]
    meta = result.get("meta") if isinstance(result.get("meta"), Mapping) else {}
    day_of = _exchange_day(meta)
    timestamps = result.get("timestamp") or []
    indicators = result.get("indicators") if isinstance(result.get("indicators"), Mapping) else {}
    quotes = indicators.get("quote")
    quote_block = quotes[0] if isinstance(quotes, list) and quotes and isinstance(quotes[0], Mapping) else {}
    adjusted_blocks = indicators.get("adjclose")
    adjusted_block = (
        adjusted_blocks[0]
        if isinstance(adjusted_blocks, list) and adjusted_blocks and isinstance(adjusted_blocks[0], Mapping)
        else {}
    )

    def column(block: Mapping[str, Any], name: str) -> list[object]:
        values = block.get(name)
        return list(values) if isinstance(values, list) else []

    opens, highs, lows, closes, volumes = (
        column(quote_block, name) for name in ("open", "high", "low", "close", "volume")
    )
    adjusted = column(adjusted_block, "adjclose")

    def at(values: list[object], index: int) -> float | None:
        return _coerce_float(values[index]) if index < len(values) else None

    rows: dict[str, dict[str, Any]] = {}
    for index, stamp in enumerate(timestamps):
        seconds = _coerce_float(stamp)
        close = at(closes, index)
        if seconds is None or close is None:
            continue
        factor = 1.0
        adjusted_close = at(adjusted, index)
        if adjust and adjusted_close is not None and close:
            factor = adjusted_close / close
        open_, high, low = at(opens, index), at(highs, index), at(lows, index)
        day = day_of(seconds)
        rows[day] = {  # a later duplicate of the same day (the live bar) wins
            "Date": day,
            "Open": None if open_ is None else open_ * factor,
            "High": None if high is None else high * factor,
            "Low": None if low is None else low * factor,
            "Close": close * factor,
            "Volume": at(volumes, index),
        }
    bars = [rows[day] for day in sorted(rows)]
    granularity = str(meta.get("dataGranularity") or "")
    if len(bars) >= 2 and _same_period(bars[-2]["Date"], bars[-1]["Date"], granularity):
        live = bars.pop()
        period = bars[-1]

        def widest(pick: Callable[..., float], name: str) -> float | None:
            values = [bar[name] for bar in (period, live) if bar[name] is not None]
            return pick(values) if values else None

        period["High"], period["Low"] = widest(max, "High"), widest(min, "Low")
        if period["Open"] is None:
            period["Open"] = live["Open"]
        period["Close"] = live["Close"]
        if live["Volume"] is not None:
            period["Volume"] = (period["Volume"] or 0.0) + live["Volume"]
    return bars


def fetch_chart_bars(
    http_client: JsonHttpClient,
    symbol: str,
    *,
    range_: str = "3mo",
    interval: str = "1d",
    adjust: bool = True,
) -> list[dict[str, Any]]:
    """OHLCV rows for ``symbol`` over ``range_`` (``1mo`` … ``max``) at ``interval`` (``1d``/``1wk``/``1mo``)."""
    cleaned = symbol.strip()
    if not cleaned:
        raise ValueError("symbol is required")
    payload = http_client.get_json(
        f"{YAHOO_CHART_URL}/{quote(cleaned, safe='=.-')}",
        params={"range": range_, "interval": interval},
    )
    return parse_chart_bars(payload, symbol=cleaned, adjust=adjust)

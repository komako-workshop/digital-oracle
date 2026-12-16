"""Yahoo Finance price history provider.

Uses ``yfinance`` when it is installed (``pip install yfinance``). Without it
the provider does not fail: it falls back to Yahoo's keyless chart endpoint
through the standard library (``_yahoo_chart.fetch_chart_bars``) and says so
in ``PriceHistory.metadata``.

Replaces the Stooq provider with Yahoo Finance as the data source for
OHLCV price history.  Supports stocks, ETFs, futures, forex and indices.
"""

from __future__ import annotations

import importlib
import math
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Protocol

from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._yahoo_chart import fetch_chart_bars
from .base import MissingDependencyError, ProviderError, ProviderParseError, SignalProvider
from .prices import PriceBar, PriceHistory, PriceHistoryQuery

#: ``PriceHistory.metadata["note"]`` when the standard-library fallback served the bars.
YFINANCE_FALLBACK_NOTE = (
    "yfinance is not installed: bars come from Yahoo's keyless chart endpoint "
    "(standard library). Optional: pip install yfinance"
)

# Map PriceHistoryQuery interval codes to yfinance interval strings
_INTERVAL_MAP = {"d": "1d", "w": "1wk", "m": "1mo"}


def _limit_to_period(limit: int | None, interval: str) -> str:
    """Convert a bar *limit* into a yfinance ``period`` string.

    yfinance uses period strings like ``"1mo"``, ``"6mo"`` etc. rather than
    explicit row counts, so we approximate conservatively.
    """
    if limit is None or limit <= 0:
        return "max"

    if interval in ("w", "1wk"):
        days = limit * 7
    elif interval in ("m", "1mo"):
        days = limit * 31
    else:
        days = limit

    # Add generous padding so we never under-fetch
    days = int(days * 1.5) + 10

    if days <= 7:
        return "5d"
    if days <= 30:
        return "1mo"
    if days <= 90:
        return "3mo"
    if days <= 180:
        return "6mo"
    if days <= 365:
        return "1y"
    if days <= 730:
        return "2y"
    if days <= 1825:
        return "5y"
    if days <= 3650:
        return "10y"
    return "max"


# ---------------------------------------------------------------------------
# Fetcher protocol (for testability)
# ---------------------------------------------------------------------------


class PriceFetcher(Protocol):
    """Abstracts raw price data retrieval so tests can supply a fake."""

    def fetch_history(
        self,
        symbol: str,
        *,
        period: str,
        interval: str,
    ) -> list[dict[str, Any]]: ...


class _YFinancePriceFetcher:
    """Default fetcher backed by the *yfinance* library."""

    def __init__(self) -> None:
        try:
            self._yf = importlib.import_module("yfinance")
            return
        except ImportError:
            pass

        # Fall back to a repo-local .deps install if the global environment
        # does not have yfinance available.
        _deps = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), os.pardir, os.pardir, ".deps"
        )
        if os.path.isdir(_deps) and _deps not in sys.path:
            sys.path.insert(0, _deps)

        try:
            self._yf = importlib.import_module("yfinance")
        except ImportError:
            raise MissingDependencyError(
                "yfinance is not installed. Install it: pip install yfinance\n"
                "(or run the script with:  uv run --no-project --with yfinance python3 <script.py>).\n"
                "YahooPriceProvider() itself does not need it: it falls back to the keyless chart endpoint.",
                package="yfinance",
                install_hint="pip install yfinance",
            )

    def fetch_history(
        self,
        symbol: str,
        *,
        period: str,
        interval: str,
    ) -> list[dict[str, Any]]:
        t = self._yf.Ticker(symbol)
        df = t.history(period=period, interval=interval)

        rows: list[dict[str, Any]] = []
        for idx, row in df.iterrows():
            d: dict[str, Any] = {"Date": idx}
            for col in df.columns:
                val = row[col]
                if isinstance(val, float) and math.isnan(val):
                    val = None
                d[col] = val
            rows.append(d)
        return rows


class _ChartPriceFetcher:
    """Standard-library fetcher: Yahoo's keyless chart endpoint, no ``yfinance``.

    Same rows as :class:`_YFinancePriceFetcher` (dividend- and split-adjusted
    OHLCV), so the provider above it cannot tell the two apart.
    """

    backend = "yahoo-chart"

    def __init__(self, http_client: JsonHttpClient | None = None) -> None:
        self._http = http_client or UrllibJsonClient(retry_attempts=2)

    def fetch_history(
        self,
        symbol: str,
        *,
        period: str,
        interval: str,
    ) -> list[dict[str, Any]]:
        return fetch_chart_bars(self._http, symbol, range_=period, interval=interval)


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------


class YahooPriceProvider(SignalProvider):
    """Yahoo Finance OHLCV price history provider.

    Drop-in replacement for StooqProvider.  Uses Yahoo Finance symbols
    (e.g. ``GC=F`` for gold, ``CL=F`` for crude oil, ``SPY`` for S&P 500
    ETF, ``EURUSD=X`` for EUR/USD forex).

    ``yfinance`` is optional. When it is missing the provider reads Yahoo's
    keyless chart endpoint with the standard library instead of raising:
    ``backend`` is then ``"yahoo-chart"`` and every ``PriceHistory.metadata``
    carries the note. ``http_client`` is only used by that fallback.
    """

    provider_id = "yahoo"
    display_name = "Yahoo Finance Prices"
    capabilities = ("price_history",)

    def __init__(
        self,
        *,
        fetcher: PriceFetcher | None = None,
        http_client: JsonHttpClient | None = None,
    ) -> None:
        #: ``"yfinance"``, ``"yahoo-chart"`` (the stdlib fallback) or ``"custom"``.
        self.backend: str = "custom"
        #: Set when the fallback is active; ``None`` otherwise.
        self.fallback_note: str | None = None
        if fetcher is None:
            try:
                fetcher = _YFinancePriceFetcher()
                self.backend = "yfinance"
            except ImportError:
                fetcher = _ChartPriceFetcher(http_client)
                self.backend = "yahoo-chart"
                self.fallback_note = YFINANCE_FALLBACK_NOTE
        else:
            self.backend = str(getattr(fetcher, "backend", "custom"))
        self._fetcher: PriceFetcher = fetcher

    def get_history(self, query: PriceHistoryQuery) -> PriceHistory:
        interval = query.interval.lower().strip()
        yf_interval = _INTERVAL_MAP.get(interval)
        if yf_interval is None:
            raise ValueError(
                f"unsupported interval: {query.interval!r} (use 'd', 'w', or 'm')"
            )

        symbol = query.symbol.strip()
        period = _limit_to_period(query.limit, interval)

        raw_rows = self._fetcher.fetch_history(
            symbol, period=period, interval=yf_interval
        )

        bars: list[PriceBar] = []
        for row in raw_rows:
            dt = row.get("Date")
            if dt is None:
                continue

            # Format date as YYYY-MM-DD string
            date_str = dt.strftime("%Y-%m-%d") if hasattr(dt, "strftime") else str(dt)[:10]

            if query.start_date and date_str < query.start_date:
                continue
            if query.end_date and date_str > query.end_date:
                continue

            open_price = row.get("Open")
            high_price = row.get("High")
            low_price = row.get("Low")
            close_price = row.get("Close")

            if any(v is None for v in (open_price, high_price, low_price, close_price)):
                continue

            volume_raw = row.get("Volume")
            volume = float(volume_raw) if volume_raw is not None else None

            bars.append(
                PriceBar(
                    date=date_str,
                    open=float(open_price),
                    high=float(high_price),
                    low=float(low_price),
                    close=float(close_price),
                    volume=volume,
                )
            )

        if query.limit is not None and query.limit >= 0:
            bars = bars[-query.limit:]

        metadata: dict[str, object] = {"backend": self.backend}
        if self.fallback_note:
            metadata["note"] = self.fallback_note
        return PriceHistory(
            symbol=symbol,
            raw_symbol=query.symbol,
            interval=interval,
            provider_id=self.provider_id,
            bars=tuple(bars),
            metadata=metadata,
        )

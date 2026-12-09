"""Market-implied Fed path from 30-day Fed funds futures.

CME FedWatch blocks automated clients, but FedWatch is only arithmetic on top
of Fed funds futures prices, and those are public. Each monthly contract (CBOT
``ZQ``) settles at ``100 − average effective Fed funds rate for that month``,
so ``100 − price`` is the average policy rate the market is pricing for that
month. Walking the strip gives the implied rate path and how many 25bp cuts or
hikes are priced by each date.

What this deliberately does not do is split a month into per-meeting
probabilities: that needs the FOMC calendar and an assumption about the
intra-month step. The monthly average is the raw, assumption-free number.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from digital_oracle.cache import TTLCache
from digital_oracle.concurrent import gather
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._yahoo_chart import YahooChartSeries, fetch_chart
from .base import ProviderError, SignalProvider

#: Futures month codes, January to December.
MONTH_CODES = "FGHJKMNQUVXZ"

FED_FUNDS_TTL_SECONDS = 300.0


@dataclass(frozen=True)
class FedRatePathPoint:
    month: str  # contract month, "2027-03"
    symbol: str  # Yahoo symbol, "ZQH27.CBT"
    price: float
    as_of: str | None  # date of the price
    delta_7d_bp: float | None = None  # change in the implied rate
    delta_30d_bp: float | None = None

    @property
    def implied_rate(self) -> float:
        """Average effective Fed funds rate priced for the month, in percent."""
        return round(100.0 - self.price, 4)


@dataclass(frozen=True)
class FedRatePath:
    as_of: str | None
    anchor_rate: float  # the rate the path is measured against, percent
    anchor_source: str  # "effr" (supplied) or "front_month" (derived)
    points: tuple[FedRatePathPoint, ...]  # nearest month first
    skipped_symbols: tuple[str, ...] = ()

    def change_bp(self, point: FedRatePathPoint) -> float:
        """Implied rate for ``point`` minus the anchor, in basis points."""
        return round((point.implied_rate - self.anchor_rate) * 100.0, 2)

    def moves_priced(self, point: FedRatePathPoint, *, step_bp: float = 25.0) -> float:
        """25bp moves priced by ``point``: negative = cuts, positive = hikes."""
        return round(self.change_bp(point) / step_bp, 2)

    def point_for(self, month: str) -> FedRatePathPoint | None:
        for point in self.points:
            if point.month == month:
                return point
        return None

    def point_at(self, months_ahead: int) -> FedRatePathPoint | None:
        """The contract ``months_ahead`` months after the front one (clamped to the strip)."""
        if not self.points:
            return None
        return self.points[min(max(months_ahead, 0), len(self.points) - 1)]

    @property
    def terminal(self) -> FedRatePathPoint | None:
        """The furthest listed contract."""
        return self.points[-1] if self.points else None

    @property
    def trough(self) -> FedRatePathPoint | None:
        """The month with the lowest implied rate — where the market sees the cycle bottom."""
        return min(self.points, key=lambda point: point.implied_rate) if self.points else None

    @property
    def peak(self) -> FedRatePathPoint | None:
        return max(self.points, key=lambda point: point.implied_rate) if self.points else None

    @property
    def total_change_bp(self) -> float | None:
        terminal = self.terminal
        return None if terminal is None else self.change_bp(terminal)


def contract_months(start: date, count: int) -> list[tuple[str, str]]:
    """``count`` consecutive contract months from ``start``: [("2026-12", "ZQZ26.CBT"), ...].

    Symbols are derived from the calendar, never hardcoded, so the strip rolls
    forward on its own.
    """
    months: list[tuple[str, str]] = []
    year, month = start.year, start.month
    for _ in range(max(1, count)):
        code = MONTH_CODES[month - 1]
        months.append((f"{year:04d}-{month:02d}", f"ZQ{code}{year % 100:02d}.CBT"))
        month += 1
        if month > 12:
            month, year = 1, year + 1
    return months


def _bp(delta_price: float | None) -> float | None:
    # A higher price is a lower implied rate.
    return None if delta_price is None else round(-delta_price * 100.0, 2)


def _point(month: str, symbol: str, chart: YahooChartSeries) -> FedRatePathPoint | None:
    price = chart.latest_value
    if price is None or not 80.0 < price <= 100.5:
        return None
    return FedRatePathPoint(
        month=month,
        symbol=symbol,
        price=price,
        as_of=chart.latest_date or (chart.market_time[:10] if chart.market_time else None),
        delta_7d_bp=_bp(chart.delta(7)),
        delta_30d_bp=_bp(chart.delta(30)),
    )


class FedFundsFuturesProvider(SignalProvider):
    provider_id = "fed_funds_futures"
    display_name = "Fed Funds Futures Implied Rate Path"
    capabilities = ("fed_rate_path",)

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient(retry_attempts=2)
        self.cache = cache if cache is not None else TTLCache()

    def get_fed_rate_path(
        self,
        *,
        months: int = 14,
        current_effr: float | None = None,
        today: date | None = None,
    ) -> FedRatePath:
        """The implied policy-rate path, one point per listed contract month.

        ``months`` is how far ahead to look; contracts that are not listed yet
        (or have expired) are skipped, so the strip is whatever is actually
        trading. ``current_effr`` anchors "cuts priced" to today's effective
        rate (pass the NY Fed EFFR print); without it the front-month contract
        is the anchor, which blends the days of the month already realized.
        """
        start = today or date.today()
        wanted = contract_months(start, max(2, min(months, 36)))

        def load(symbol: str) -> YahooChartSeries:
            return self.cache.get_or_call(
                ("zq", symbol),
                FED_FUNDS_TTL_SECONDS,
                lambda: fetch_chart(self.http_client, symbol, range_="3mo"),
            )

        outcome = gather(
            {symbol: (lambda symbol=symbol: load(symbol)) for _, symbol in wanted},
            max_workers=6,
        )
        points: list[FedRatePathPoint] = []
        skipped: list[str] = []
        for month, symbol in wanted:
            chart = outcome.results.get(symbol)
            point = _point(month, symbol, chart) if chart is not None else None
            if point is None:
                skipped.append(symbol)
            else:
                points.append(point)
        if not points:
            first_error = next(iter(outcome.errors.values()), None)
            raise ProviderError(
                f"no Fed funds futures contract could be priced "
                f"({len(wanted)} months tried from {wanted[0][0]}): {first_error}"
            )
        if current_effr is not None:
            anchor, source = float(current_effr), "effr"
        else:
            anchor, source = points[0].implied_rate, "front_month"
        dates = [point.as_of for point in points if point.as_of]
        return FedRatePath(
            as_of=max(dates) if dates else None,
            anchor_rate=anchor,
            anchor_source=source,
            points=tuple(points),
            skipped_symbols=tuple(skipped),
        )


def get_fed_rate_path(
    *,
    months: int = 14,
    current_effr: float | None = None,
    http_client: JsonHttpClient | None = None,
) -> FedRatePath:
    """Shortcut for ``FedFundsFuturesProvider().get_fed_rate_path(...)``."""
    return FedFundsFuturesProvider(http_client).get_fed_rate_path(
        months=months, current_effr=current_effr
    )

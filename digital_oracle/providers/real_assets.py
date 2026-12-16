"""Real-asset and tail-risk proxies: gas, dry bulk, uranium, crash insurance.

Four prices that sit outside the usual macro dashboard and each answer a
question nothing else here does:

* ``TTF=F`` — Dutch TTF natural gas, Europe's gas benchmark. The price of
  European energy security, and the first thing to move on a supply shock.
* ``BDRY`` — an ETF holding dry-bulk freight futures (Capesize, Panamax,
  Supramax). The tradable stand-in for the Baltic Dry: iron ore, coal and
  grain actually moving.
* ``SRUUF`` / ``U-UN.TO`` — the Sprott Physical Uranium Trust, which holds
  U3O8 and nothing else. The closest thing to a uranium spot price that
  trades every day: the nuclear build-out, priced.
* ``^SKEW`` — the CBOE SKEW index: what the options market pays for
  protection against a crash, as opposed to ordinary volatility.

All of them come from Yahoo's keyless chart endpoint through the standard
library, with daily history, so each has real 7-day and 30-day changes.

The list is a whitelist on purpose, like the FRED one: every symbol carries
its unit, what it prices and how to misread it. Other symbols raise
``ValueError``; use ``yahoo_signal()`` for an arbitrary ticker.

Traps: ``BDRY`` and the uranium trust are *funds*, so they carry roll cost and
a premium or discount to net asset value on top of the commodity. ``TTF=F`` is
quoted in euros per megawatt-hour, not dollars. ``SRUUF`` trades over the
counter in the US and is thinner than the Toronto line.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.concurrent import gather
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._series import Observation, delta_over_days, pct_change
from ._yahoo_chart import fetch_chart
from .base import ProviderError, ProviderParseError, SignalProvider

REAL_ASSETS_TTL_SECONDS = 300.0


@dataclass(frozen=True)
class RealAssetInfo:
    symbol: str  # Yahoo symbol
    key: str  # short id used in card ids: "ttf"
    title: str
    unit: str
    note: str  # what it prices, and the trap
    max_age_days: int = 5


REAL_ASSET_SYMBOLS: dict[str, RealAssetInfo] = {
    info.symbol: info
    for info in (
        RealAssetInfo(
            "TTF=F", "ttf", "Dutch TTF natural gas futures (front month)", "EUR/MWh",
            "Europe's gas benchmark: energy-security and supply-shock pricing; euros per MWh, not dollars",
        ),
        RealAssetInfo(
            "BDRY", "dry_bulk", "Dry bulk freight futures ETF (BDRY)", "USD",
            "holds Capesize / Panamax / Supramax freight futures: a tradable Baltic Dry proxy; "
            "a fund, so roll cost is in the price",
        ),
        RealAssetInfo(
            "SRUUF", "uranium", "Sprott Physical Uranium Trust (SRUUF)", "USD",
            "holds physical U3O8 only: a daily uranium spot proxy; trades at a premium or discount to NAV",
        ),
        RealAssetInfo(
            "U-UN.TO", "uranium_cad", "Sprott Physical Uranium Trust (Toronto, CAD)", "CAD",
            "the primary, more liquid line of the uranium trust; quoted in Canadian dollars",
        ),
        RealAssetInfo(
            "^SKEW", "skew", "CBOE SKEW index", "pts",
            "price of S&P 500 crash protection: ~115 calm, above 140 heavy tail hedging; not a volatility level",
        ),
    )
}

DEFAULT_REAL_ASSETS: tuple[str, ...] = ("TTF=F", "BDRY", "SRUUF", "^SKEW")


@dataclass(frozen=True)
class RealAssetSeries:
    """Daily closes for one whitelisted symbol, oldest first."""

    info: RealAssetInfo
    observations: tuple[Observation, ...]
    price: float | None  # the live quote, when Yahoo carries one
    currency: str | None

    @property
    def symbol(self) -> str:
        return self.info.symbol

    @property
    def title(self) -> str:
        return self.info.title

    @property
    def unit(self) -> str:
        return self.info.unit

    @property
    def as_of(self) -> str:
        return self.observations[-1].date

    @property
    def latest_value(self) -> float:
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
        return None if delta is None else pct_change(self.latest_value, self.latest_value - delta)

    @property
    def pct_30d(self) -> float | None:
        delta = self.delta_30d
        return None if delta is None else pct_change(self.latest_value, self.latest_value - delta)


def resolve_real_asset(symbol: str) -> RealAssetInfo:
    """Look a symbol up by Yahoo ticker or short key (``"TTF=F"`` / ``"ttf"``)."""
    cleaned = symbol.strip()
    for info in REAL_ASSET_SYMBOLS.values():
        if cleaned.upper() == info.symbol.upper() or cleaned.lower() == info.key:
            return info
    raise ValueError(
        f"{symbol!r} is not a whitelisted real-asset symbol; choose from: "
        f"{', '.join(REAL_ASSET_SYMBOLS)} (use yahoo_signal() for any other ticker)"
    )


class RealAssetsProvider(SignalProvider):
    provider_id = "real_assets"
    display_name = "Real-asset & tail-risk proxies (TTF gas, dry bulk, uranium, SKEW)"
    capabilities = ("energy_prices", "freight_proxy", "uranium_proxy", "tail_risk")

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        # Yahoo throttles browser-looking clients on this endpoint; the plain
        # default User-Agent is what it answers.
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient(retry_attempts=2)
        self.cache = cache if cache is not None else TTLCache()

    def get_series(self, symbol: str) -> RealAssetSeries:
        """Three months of daily closes for one whitelisted symbol."""
        info = resolve_real_asset(symbol)
        chart = self.cache.get_or_call(
            ("real_assets", info.symbol),
            REAL_ASSETS_TTL_SECONDS,
            lambda: fetch_chart(self.http_client, info.symbol, range_="3mo"),
        )
        if not chart.observations:
            raise ProviderParseError(f"Yahoo chart for {info.symbol} carries no daily closes")
        return RealAssetSeries(
            info=info, observations=chart.observations, price=chart.price, currency=chart.currency
        )

    def get_many(self, symbols: Sequence[str] = DEFAULT_REAL_ASSETS) -> dict[str, RealAssetSeries]:
        """Several symbols in parallel, keyed by Yahoo symbol; failures are left out.

        Raises :class:`ProviderError` only when none of them could be fetched.
        """
        infos = [resolve_real_asset(symbol) for symbol in dict.fromkeys(symbols)]
        outcome = gather(
            {info.symbol: (lambda info=info: self.get_series(info.symbol)) for info in infos},
            max_workers=4,
        )
        if not outcome.results:
            detail = "; ".join(f"{label}: {type(exc).__name__}: {exc}" for label, exc in outcome.errors.items())
            raise ProviderError(f"no real-asset series available ({detail})")
        return {info.symbol: outcome.results[info.symbol] for info in infos if info.symbol in outcome.results}

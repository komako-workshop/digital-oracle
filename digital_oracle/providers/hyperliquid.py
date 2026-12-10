"""Hyperliquid: cross-exchange funding rates and round-the-clock perpetuals.

Two things the regulated venues cannot give a keyless client:

* ``predictedFundings`` returns the next funding rate on **Binance, Bybit and
  Hyperliquid** for every coin in one call. Binance and Bybit geo-block US and
  several Asian networks, so this is the only reliable way to compare what
  longs are paying on each venue.
* ``metaAndAssetCtxs`` returns mark price, funding and open interest for every
  perpetual — crypto on the main exchange, and on the HIP-3 builder exchanges
  (``xyz``) **stocks, indices and commodities that trade 24x7** (NVDA, TSLA,
  GOLD …). When a US stock gaps on weekend news, this is where the price shows
  up first.

Every request is a JSON POST to one ``/info`` endpoint; no key, no signing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.http import UrllibJsonClient

from ._coerce import _coerce_float
from ._series import utc_iso_from_epoch
from .base import ProviderError, ProviderParseError, SignalProvider

HYPERLIQUID_INFO_URL = "https://api.hyperliquid.xyz/info"
HYPERLIQUID_TTL_SECONDS = 60.0

#: Builder-deployed exchange that lists equities, indices, FX and commodities.
STOCK_DEX = "xyz"

HOURS_PER_YEAR = 24 * 365

_VENUE_NAMES = {"BinPerp": "Binance", "BybitPerp": "Bybit", "HlPerp": "Hyperliquid"}


class HyperliquidHttpClient(Protocol):
    def post_json(
        self, url: str, payload: object, *, params: Mapping[str, object] | None = None
    ) -> Any: ...


@dataclass(frozen=True)
class VenueFunding:
    venue: str  # "Binance" | "Bybit" | "Hyperliquid"
    funding_rate: float  # per funding interval, as a fraction (0.0001 = 1bp)
    interval_hours: float
    next_funding_time: str | None

    @property
    def hourly_rate(self) -> float:
        return self.funding_rate / self.interval_hours if self.interval_hours else 0.0

    @property
    def annualized_pct(self) -> float:
        """Funding as an annualized percentage: what longs pay shorts per year."""
        return self.hourly_rate * HOURS_PER_YEAR * 100.0


@dataclass(frozen=True)
class FundingComparison:
    coin: str
    venues: tuple[VenueFunding, ...]

    def venue(self, name: str) -> VenueFunding | None:
        wanted = name.strip().lower()
        for venue in self.venues:
            if venue.venue.lower() == wanted:
                return venue
        return None

    @property
    def average_annualized_pct(self) -> float | None:
        if not self.venues:
            return None
        return sum(venue.annualized_pct for venue in self.venues) / len(self.venues)

    @property
    def max_spread_annualized_pct(self) -> float | None:
        """Widest gap between venues — a funding-arbitrage / dislocation gauge."""
        if len(self.venues) < 2:
            return None
        rates = [venue.annualized_pct for venue in self.venues]
        return max(rates) - min(rates)


@dataclass(frozen=True)
class HyperliquidAsset:
    name: str  # "BTC" or "xyz:NVDA"
    dex: str  # "" for the main exchange
    mark_price: float | None
    oracle_price: float | None
    mid_price: float | None
    prev_day_price: float | None
    funding_rate: float | None  # hourly, as a fraction
    open_interest: float | None  # in contracts (units of the underlying)
    day_notional_volume_usd: float | None
    premium: float | None
    max_leverage: float | None
    is_delisted: bool = False

    @property
    def symbol(self) -> str:
        """Name without the exchange prefix (``xyz:NVDA`` → ``NVDA``)."""
        return self.name.split(":", 1)[-1]

    @property
    def funding_annualized_pct(self) -> float | None:
        if self.funding_rate is None:
            return None
        return self.funding_rate * HOURS_PER_YEAR * 100.0

    @property
    def open_interest_usd(self) -> float | None:
        if self.open_interest is None or self.mark_price is None:
            return None
        return self.open_interest * self.mark_price

    @property
    def change_24h_pct(self) -> float | None:
        if self.mark_price is None or not self.prev_day_price:
            return None
        return (self.mark_price / self.prev_day_price - 1.0) * 100.0


def _parse_venue(raw: object) -> VenueFunding | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    name, detail = raw
    if not isinstance(name, str) or not isinstance(detail, Mapping):
        return None  # a venue that does not list the coin is reported as null
    rate = _coerce_float(detail.get("fundingRate"))
    if rate is None:
        return None
    interval = _coerce_float(detail.get("fundingIntervalHours")) or (1.0 if name == "HlPerp" else 8.0)
    next_time = _coerce_float(detail.get("nextFundingTime"))
    return VenueFunding(
        venue=_VENUE_NAMES.get(name, name),
        funding_rate=rate,
        interval_hours=interval,
        next_funding_time=utc_iso_from_epoch(next_time / 1000.0) if next_time else None,
    )


def parse_predicted_fundings(payload: Any) -> dict[str, FundingComparison]:
    if not isinstance(payload, list):
        raise ProviderParseError("expected Hyperliquid predictedFundings to be a list")
    comparisons: dict[str, FundingComparison] = {}
    for entry in payload:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            continue
        coin, venues = entry
        if not isinstance(coin, str) or not isinstance(venues, list):
            continue
        parsed = tuple(v for v in (_parse_venue(raw) for raw in venues) if v is not None)
        if parsed:
            comparisons[coin] = FundingComparison(coin=coin, venues=parsed)
    if not comparisons:
        raise ProviderParseError("Hyperliquid predictedFundings carries no funding rates")
    return comparisons


def parse_asset_contexts(payload: Any, *, dex: str = "") -> list[HyperliquidAsset]:
    if (
        not isinstance(payload, list)
        or len(payload) != 2
        or not isinstance(payload[0], Mapping)
        or not isinstance(payload[1], list)
    ):
        raise ProviderParseError("expected Hyperliquid metaAndAssetCtxs to be [meta, contexts]")
    universe = payload[0].get("universe")
    contexts = payload[1]
    if not isinstance(universe, list):
        raise ProviderParseError("expected Hyperliquid meta.universe to be a list")
    assets: list[HyperliquidAsset] = []
    for meta, context in zip(universe, contexts):
        if not isinstance(meta, Mapping) or not isinstance(context, Mapping):
            continue
        name = meta.get("name")
        if not isinstance(name, str) or not name:
            continue
        assets.append(
            HyperliquidAsset(
                name=name,
                dex=dex,
                mark_price=_coerce_float(context.get("markPx")),
                oracle_price=_coerce_float(context.get("oraclePx")),
                mid_price=_coerce_float(context.get("midPx")),
                prev_day_price=_coerce_float(context.get("prevDayPx")),
                funding_rate=_coerce_float(context.get("funding")),
                open_interest=_coerce_float(context.get("openInterest")),
                day_notional_volume_usd=_coerce_float(context.get("dayNtlVlm")),
                premium=_coerce_float(context.get("premium")),
                max_leverage=_coerce_float(meta.get("maxLeverage")),
                is_delisted=bool(meta.get("isDelisted")),
            )
        )
    if not assets:
        raise ProviderParseError("Hyperliquid metaAndAssetCtxs carries no assets")
    return assets


class HyperliquidProvider(SignalProvider):
    provider_id = "hyperliquid"
    display_name = "Hyperliquid (funding & 24x7 perps)"
    capabilities = ("funding_rates", "open_interest", "stock_perpetuals")

    def __init__(
        self,
        http_client: HyperliquidHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: HyperliquidHttpClient = http_client or UrllibJsonClient()
        self.cache = cache if cache is not None else TTLCache()

    def _info(self, payload: Mapping[str, object]) -> Any:
        key = ("hyperliquid", tuple(sorted(payload.items())))
        return self.cache.get_or_call(
            key,
            HYPERLIQUID_TTL_SECONDS,
            lambda: self.http_client.post_json(HYPERLIQUID_INFO_URL, dict(payload)),
        )

    def get_predicted_fundings(
        self, coins: Sequence[str] = ("BTC", "ETH", "SOL")
    ) -> list[FundingComparison]:
        """Next funding rate per coin on Binance, Bybit and Hyperliquid.

        Positive funding = longs pay shorts = leveraged demand to be long.
        Pass ``coins=()`` for every coin Hyperliquid lists.
        """
        everything = parse_predicted_fundings(self._info({"type": "predictedFundings"}))
        if not coins:
            return list(everything.values())
        by_upper = {key.upper(): value for key, value in everything.items()}
        missing = [coin for coin in coins if coin.strip().upper() not in by_upper]
        found = [by_upper[coin.strip().upper()] for coin in coins if coin.strip().upper() in by_upper]
        if not found:
            raise ProviderError(f"Hyperliquid lists none of: {', '.join(missing)}")
        return found

    def list_assets(self, dex: str = "") -> list[HyperliquidAsset]:
        """Every perpetual on one exchange: ``""`` (crypto) or ``"xyz"`` (stocks, commodities)."""
        payload: dict[str, object] = {"type": "metaAndAssetCtxs"}
        cleaned = dex.strip()
        if cleaned:
            payload["dex"] = cleaned
        return parse_asset_contexts(self._info(payload), dex=cleaned)

    def get_asset(self, name: str) -> HyperliquidAsset:
        """One perpetual by name: ``BTC``, ``NVDA`` or the explicit ``xyz:NVDA``.

        A bare name is looked up on the crypto exchange first and then on the
        stock exchange, so ``get_asset("NVDA")`` finds ``xyz:NVDA``.
        """
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("asset name is required")
        if ":" in cleaned:
            dex, _, symbol = cleaned.partition(":")
            searches = [(dex.lower(), f"{dex.lower()}:{symbol.upper()}")]
        else:
            searches = [("", cleaned.upper()), (STOCK_DEX, f"{STOCK_DEX}:{cleaned.upper()}")]
        for dex, wanted in searches:
            for asset in self.list_assets(dex):
                if asset.name.upper() == wanted.upper() and not asset.is_delisted:
                    return asset
        raise ProviderError(f"Hyperliquid has no live perpetual named {name!r}")

    def get_assets(self, names: Sequence[str]) -> list[HyperliquidAsset]:
        """Several perpetuals; names that do not exist are skipped."""
        found: list[HyperliquidAsset] = []
        for name in names:
            try:
                found.append(self.get_asset(name))
            except ProviderError:
                continue
        if not found:
            raise ProviderError(f"Hyperliquid lists none of: {', '.join(names)}")
        return found

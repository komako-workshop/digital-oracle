"""DefiLlama: stablecoin supply flows and on-chain TVL.

Stablecoin supply is the cleanest measure of dollars entering or leaving
crypto: a stablecoin is minted when fiat comes in and burned when it leaves.
Net mint over 7 and 30 days is "dry powder" arriving; net burn is capital
going home. TVL measures how much of that capital is actually put to work in
DeFi protocols.

No API key. Amounts are US dollars.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from digital_oracle.cache import TTLCache
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._series import (
    Observation,
    delta_over_days,
    pct_change,
    sorted_observations,
    utc_date_from_epoch,
)
from .base import ProviderParseError, SignalProvider

STABLECOINS_URL = "https://stablecoins.llama.fi/stablecoins"
STABLECOIN_CHART_URL = "https://stablecoins.llama.fi/stablecoincharts/all"
CHAIN_TVL_HISTORY_URL = "https://api.llama.fi/v2/historicalChainTvl"
CHAINS_URL = "https://api.llama.fi/v2/chains"

DEFILLAMA_TTL_SECONDS = 1800.0

#: Days of history kept from the full supply chart (it goes back to 2017).
HISTORY_DAYS = 400


@dataclass(frozen=True)
class StablecoinAsset:
    symbol: str
    name: str
    peg_type: str
    circulating_usd: float
    delta_1d: float | None
    delta_7d: float | None
    delta_30d: float | None


@dataclass(frozen=True)
class StablecoinSupply:
    """Total USD-pegged stablecoin supply, oldest observation first."""

    observations: tuple[Observation, ...]
    top_assets: tuple[StablecoinAsset, ...] = ()

    @property
    def as_of(self) -> str:
        return self.observations[-1].date

    @property
    def total_usd(self) -> float:
        return self.observations[-1].value

    @property
    def delta_1d(self) -> float | None:
        return delta_over_days(self.observations, 1, max_gap_days=2)

    @property
    def delta_7d(self) -> float | None:
        """Net mint (+) or burn (−) over 7 days, in dollars."""
        return delta_over_days(self.observations, 7)

    @property
    def delta_30d(self) -> float | None:
        return delta_over_days(self.observations, 30)

    @property
    def pct_7d(self) -> float | None:
        delta = self.delta_7d
        return None if delta is None else pct_change(self.total_usd, self.total_usd - delta)

    @property
    def pct_30d(self) -> float | None:
        delta = self.delta_30d
        return None if delta is None else pct_change(self.total_usd, self.total_usd - delta)

    def asset(self, symbol: str) -> StablecoinAsset | None:
        wanted = symbol.strip().upper()
        for asset in self.top_assets:
            if asset.symbol.upper() == wanted:
                return asset
        return None


@dataclass(frozen=True)
class ChainTvl:
    chain: str  # "all" for the cross-chain total
    observations: tuple[Observation, ...]

    @property
    def as_of(self) -> str:
        return self.observations[-1].date

    @property
    def tvl_usd(self) -> float:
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
        return None if delta is None else pct_change(self.tvl_usd, self.tvl_usd - delta)

    @property
    def pct_30d(self) -> float | None:
        delta = self.delta_30d
        return None if delta is None else pct_change(self.tvl_usd, self.tvl_usd - delta)


@dataclass(frozen=True)
class ChainTvlRow:
    name: str
    tvl_usd: float
    token_symbol: str | None


def _pegged_usd(value: object) -> float | None:
    if isinstance(value, Mapping):
        return _coerce_float(value.get("peggedUSD"))
    return None


def parse_supply_chart(payload: Any, *, keep_days: int = HISTORY_DAYS) -> tuple[Observation, ...]:
    if not isinstance(payload, list):
        raise ProviderParseError("expected DefiLlama stablecoin chart to be a list")
    rows: list[Observation] = []
    for raw in payload[-max(2, keep_days):]:
        if not isinstance(raw, Mapping):
            continue
        stamp = _coerce_float(raw.get("date"))
        # ``totalCirculatingUSD`` marks supply to market; fall back to units.
        total = _pegged_usd(raw.get("totalCirculatingUSD")) or _pegged_usd(raw.get("totalCirculating"))
        if stamp is None or total is None or total <= 0:
            continue
        rows.append(Observation(utc_date_from_epoch(stamp), total))
    if not rows:
        raise ProviderParseError("DefiLlama stablecoin chart carries no supply rows")
    return sorted_observations(rows)


def _asset_delta(current: float, previous: float | None) -> float | None:
    return None if previous is None else current - previous


def parse_stablecoin_assets(payload: Any, *, limit: int = 10) -> tuple[StablecoinAsset, ...]:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("peggedAssets"), list):
        raise ProviderParseError("expected DefiLlama payload.peggedAssets to be a list")
    assets: list[StablecoinAsset] = []
    for raw in payload["peggedAssets"]:
        if not isinstance(raw, Mapping) or raw.get("pegType") != "peggedUSD":
            continue
        current = _pegged_usd(raw.get("circulating"))
        if current is None or current <= 0:
            continue
        assets.append(
            StablecoinAsset(
                symbol=str(raw.get("symbol") or ""),
                name=str(raw.get("name") or ""),
                peg_type="peggedUSD",
                circulating_usd=current,
                delta_1d=_asset_delta(current, _pegged_usd(raw.get("circulatingPrevDay"))),
                delta_7d=_asset_delta(current, _pegged_usd(raw.get("circulatingPrevWeek"))),
                delta_30d=_asset_delta(current, _pegged_usd(raw.get("circulatingPrevMonth"))),
            )
        )
    assets.sort(key=lambda asset: asset.circulating_usd, reverse=True)
    return tuple(assets[: max(1, limit)])


def parse_tvl_history(payload: Any, *, keep_days: int = HISTORY_DAYS) -> tuple[Observation, ...]:
    if not isinstance(payload, list):
        raise ProviderParseError("expected DefiLlama TVL history to be a list")
    rows: list[Observation] = []
    for raw in payload[-max(2, keep_days):]:
        if not isinstance(raw, Mapping):
            continue
        stamp = _coerce_float(raw.get("date"))
        tvl = _coerce_float(raw.get("tvl"))
        if stamp is None or tvl is None:
            continue
        rows.append(Observation(utc_date_from_epoch(stamp), tvl))
    if not rows:
        raise ProviderParseError("DefiLlama TVL history carries no rows")
    return sorted_observations(rows)


class DefiLlamaProvider(SignalProvider):
    provider_id = "defillama"
    display_name = "DefiLlama (stablecoin flows & TVL)"
    capabilities = ("stablecoin_supply", "chain_tvl")

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient()
        self.cache = cache if cache is not None else TTLCache()

    def _get(self, url: str, params: Mapping[str, object] | None = None) -> Any:
        key = ("defillama", url, tuple(sorted((params or {}).items())))
        return self.cache.get_or_call(
            key, DEFILLAMA_TTL_SECONDS, lambda: self.http_client.get_json(url, params=params)
        )

    def get_stablecoin_supply(self, *, include_assets: bool = True, top: int = 8) -> StablecoinSupply:
        """Total USD stablecoin supply with 7d / 30d net mint or burn.

        ``include_assets`` adds the per-coin breakdown (USDT, USDC …) at the
        cost of a second, ~600 KB request; a failure there does not fail the
        call — the total is what matters.
        """
        observations = parse_supply_chart(self._get(STABLECOIN_CHART_URL))
        assets: tuple[StablecoinAsset, ...] = ()
        if include_assets:
            try:
                assets = parse_stablecoin_assets(
                    self._get(STABLECOINS_URL, {"includePrices": "false"}), limit=top
                )
            except Exception:  # noqa: BLE001 — the breakdown is optional detail
                assets = ()
        return StablecoinSupply(observations=observations, top_assets=assets)

    def get_chain_tvl(self, chain: str | None = None) -> ChainTvl:
        """DeFi total value locked, across all chains or for one (``"Ethereum"``)."""
        cleaned = (chain or "").strip()
        url = f"{CHAIN_TVL_HISTORY_URL}/{cleaned}" if cleaned else CHAIN_TVL_HISTORY_URL
        return ChainTvl(chain=cleaned or "all", observations=parse_tvl_history(self._get(url)))

    def list_chains(self, *, limit: int = 10) -> list[ChainTvlRow]:
        """Chains ranked by current TVL."""
        payload = self._get(CHAINS_URL)
        if not isinstance(payload, list):
            raise ProviderParseError("expected DefiLlama chains payload to be a list")
        rows: list[ChainTvlRow] = []
        for raw in payload:
            if not isinstance(raw, Mapping):
                continue
            tvl = _coerce_float(raw.get("tvl"))
            name = raw.get("name")
            if tvl is None or not isinstance(name, str):
                continue
            symbol = raw.get("tokenSymbol")
            rows.append(ChainTvlRow(name=name, tvl_usd=tvl, token_symbol=symbol if isinstance(symbol, str) else None))
        if not rows:
            raise ProviderParseError("DefiLlama chains payload carries no rows")
        rows.sort(key=lambda row: row.tvl_usd, reverse=True)
        return rows[: max(1, limit)]

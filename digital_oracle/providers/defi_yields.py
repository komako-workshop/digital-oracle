"""On-chain dollar lending rates: what a stablecoin earns in Aave and Compound.

The supply rate on USDC and USDT in the two largest money markets is DeFi's
overnight rate. It is set by utilization alone: when traders borrow dollars to
lever up, the rate climbs above Treasury bills; when they deleverage, it falls
back under them. Set against SOFR it measures how much the crypto market is
paying for leverage *on-chain*, with no exchange in the middle.

DefiLlama's yields API publishes every pool it tracks in one keyless call.
This provider keeps the main Ethereum markets of ``aave-v3`` and
``compound-v3`` for ``USDC`` and ``USDT`` and reports the **base** supply APY:
the organic rate paid by borrowers, without token incentives.

Traps:

* The payload has no timestamp. Rates are refreshed about hourly, so the
  result is dated by the fetch.
* ``apyPct7D`` / ``apyPct30D`` are DefiLlama's own changes in percentage
  points. They are quoted as given, not recomputed.
* A project lists several pools per coin (Aave's Prime, Horizon and Umbrella
  markets, Compound's ETH-collateral comet). The main market is the pool with
  no ``poolMeta`` label and the most deposits; the others are ignored.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping, Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from .base import ProviderError, ProviderParseError, SignalProvider

YIELD_POOLS_URL = "https://yields.llama.fi/pools"

DEFI_YIELDS_TTL_SECONDS = 1800.0

DEFAULT_PROJECTS: tuple[str, ...] = ("aave-v3", "compound-v3")
DEFAULT_SYMBOLS: tuple[str, ...] = ("USDC", "USDT")
DEFAULT_CHAIN = "Ethereum"

#: A market with less than this deposited is a side pool, not the money market.
MIN_POOL_TVL_USD = 1_000_000.0


@dataclass(frozen=True)
class LendingPool:
    project: str  # "aave-v3"
    chain: str
    symbol: str  # "USDC"
    pool_id: str
    tvl_usd: float
    apy_base: float  # organic supply APY, percent
    apy_reward: float | None  # token incentives on top, percent
    apy_change_1d: float | None  # percentage points
    apy_change_7d: float | None
    apy_change_30d: float | None
    apy_mean_30d: float | None

    @property
    def label(self) -> str:
        return f"{self.project} {self.symbol}"


@dataclass(frozen=True)
class StablecoinLendingRates:
    """Main-market stablecoin supply rates, largest pool first."""

    as_of: str
    chain: str
    pools: tuple[LendingPool, ...]

    @property
    def total_tvl_usd(self) -> float:
        return sum(pool.tvl_usd for pool in self.pools)

    def _weighted(self, values: Sequence[tuple[float | None, float]]) -> float | None:
        pairs = [(value, weight) for value, weight in values if value is not None and weight > 0]
        total = sum(weight for _, weight in pairs)
        if not pairs or total <= 0:
            return None
        return sum(value * weight for value, weight in pairs) / total

    @property
    def weighted_apy(self) -> float | None:
        """Supply APY weighted by deposits: the rate the marginal on-chain dollar earns."""
        return self._weighted([(pool.apy_base, pool.tvl_usd) for pool in self.pools])

    @property
    def weighted_change_7d(self) -> float | None:
        """Deposit-weighted 7-day change, in percentage points (``None`` unless every pool has one)."""
        if any(pool.apy_change_7d is None for pool in self.pools):
            return None
        return self._weighted([(pool.apy_change_7d, pool.tvl_usd) for pool in self.pools])

    @property
    def weighted_change_30d(self) -> float | None:
        if any(pool.apy_change_30d is None for pool in self.pools):
            return None
        return self._weighted([(pool.apy_change_30d, pool.tvl_usd) for pool in self.pools])

    def pool(self, project: str, symbol: str) -> LendingPool | None:
        for pool in self.pools:
            if pool.project == project.strip().lower() and pool.symbol == symbol.strip().upper():
                return pool
        return None


def select_lending_pools(
    payload: Any,
    *,
    projects: Sequence[str] = DEFAULT_PROJECTS,
    symbols: Sequence[str] = DEFAULT_SYMBOLS,
    chain: str = DEFAULT_CHAIN,
) -> tuple[LendingPool, ...]:
    """The main market per (project, symbol): no ``poolMeta`` label, most deposits."""
    if not isinstance(payload, Mapping) or not isinstance(payload.get("data"), list):
        raise ProviderParseError("expected DefiLlama yields payload.data to be a list")
    wanted_projects = {project.strip().lower() for project in projects}
    wanted_symbols = {symbol.strip().upper() for symbol in symbols}
    best: dict[tuple[str, str], tuple[tuple[bool, float], LendingPool]] = {}
    for raw in payload["data"]:
        if not isinstance(raw, Mapping) or raw.get("chain") != chain:
            continue
        project, symbol = raw.get("project"), raw.get("symbol")
        if project not in wanted_projects or symbol not in wanted_symbols:
            continue
        apy_base = _coerce_float(raw.get("apyBase"))
        tvl = _coerce_float(raw.get("tvlUsd"))
        if apy_base is None or tvl is None or tvl < MIN_POOL_TVL_USD:
            continue
        pool = LendingPool(
            project=str(project),
            chain=chain,
            symbol=str(symbol),
            pool_id=str(raw.get("pool") or ""),
            tvl_usd=tvl,
            apy_base=apy_base,
            apy_reward=_coerce_float(raw.get("apyReward")),
            apy_change_1d=_coerce_float(raw.get("apyPct1D")),
            apy_change_7d=_coerce_float(raw.get("apyPct7D")),
            apy_change_30d=_coerce_float(raw.get("apyPct30D")),
            apy_mean_30d=_coerce_float(raw.get("apyMean30d")),
        )
        rank = (not raw.get("poolMeta"), tvl)  # an unlabelled pool beats any labelled one
        key = (pool.project, pool.symbol)
        if key not in best or rank > best[key][0]:
            best[key] = (rank, pool)
    pools = [pool for _, pool in best.values()]
    pools.sort(key=lambda pool: pool.tvl_usd, reverse=True)
    return tuple(pools)


AAVE_RESERVE_URL = "https://www.bitpont.com/api/v1/read/aave.reserve"
# Chain id, Aave v3 pool and native USDC. A symbol alone also matches bridged assets.
_USDC_RESERVES = {
    "ethereum": (1, "0x87870bca3f3fd6335c3f4ce8392d69350b4fa4e2", "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"),
    "base": (8453, "0xa238dd80c259a72e81d7e4664a9801593f98d1c5", "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"),
}


@dataclass(frozen=True)
class AaveUsdcReserve:
    """One block of reserve data from Bitpont. Amounts are in USDC, APY in percent."""

    network: str
    block: int
    block_timestamp_ms: int
    liquidity_usdc: Decimal
    total_supply_usdc: Decimal
    supply_apy_pct: float
    paused: bool
    frozen: bool


def _parse_reserve(payload: Any, network: str) -> AaveUsdcReserve:
    if not isinstance(payload, dict) or payload.get("resource") != "aave.reserve":
        raise ProviderParseError("Expected a Bitpont Aave reserve response")
    if payload.get("state") != "available" or payload.get("freshness") != "observed":
        raise ProviderError("No complete observed reserve snapshot")
    data = payload.get("data")
    chain, pool, asset = _USDC_RESERVES[network]
    if (not isinstance(data, dict) or data.get("chainId") != chain
            or str(data.get("pool")).lower() != pool or str(data.get("asset")).lower() != asset
            or data.get("decimals") != 6):
        raise ProviderParseError("Unexpected Aave pool or USDC contract")

    def amount(key: str) -> Decimal:
        raw = data.get(key)
        if not isinstance(raw, str) or not raw.isascii() or not raw.isdigit():
            raise ProviderParseError(f"Invalid USDC {key}")
        return Decimal(raw + "e-6")

    apy = _coerce_float(data.get("apy"))
    timestamp = data.get("blockTimestampMs")
    try:
        block = int(data["block"], 16)
    except (KeyError, ValueError, TypeError) as exc:
        raise ProviderParseError("Invalid Aave block number") from exc
    if (block <= 0 or type(timestamp) is not int or timestamp <= 0 or apy is None
            or not all(isinstance(data.get(k), bool) for k in ("active", "paused", "frozen"))):
        raise ProviderParseError("Missing or invalid Aave reserve metadata")
    if not data["active"]:
        raise ProviderError("Inactive USDC reserve")
    return AaveUsdcReserve(network, block, timestamp, amount("liquidity"), amount("totalSupply"),
                           apy, data["paused"], data["frozen"])


class DefiYieldsProvider(SignalProvider):
    provider_id = "defi_yields"
    display_name = "DeFi stablecoin lending rates (DefiLlama yields: Aave v3, Compound v3)"
    capabilities = ("stablecoin_lending_rates", "aave_usdc_reserve")

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        # The pools file is about 10 MB: give it room.
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient(timeout_seconds=45.0)
        self.cache = cache if cache is not None else TTLCache()

    def _pools_payload(self, projects: Sequence[str], symbols: Sequence[str]) -> Any:
        """The pools file cut down to the coins and projects this provider reads.

        The whole file parses into ~100 MB of objects, which several concurrent
        calls cannot afford. The defaults are always kept, so asking for a
        subset or another chain reuses the same download.
        """
        kept_projects = frozenset(p.strip().lower() for p in (*DEFAULT_PROJECTS, *projects))
        kept_symbols = frozenset(s.strip().upper() for s in (*DEFAULT_SYMBOLS, *symbols))

        def prune(raw: dict[str, Any]) -> Any:
            # The envelope and nested objects have no "project": they pass through.
            if "project" in raw and (raw["project"] not in kept_projects or raw.get("symbol") not in kept_symbols):
                return None
            return raw

        def fetch() -> Any:
            fetch_pruned = getattr(self.http_client, "get_json_pruned", None)
            if fetch_pruned is None:
                return self.http_client.get_json(YIELD_POOLS_URL)
            return fetch_pruned(YIELD_POOLS_URL, object_hook=prune)

        return self.cache.get_or_call(
            ("defi_yields", "pools", kept_projects, kept_symbols), DEFI_YIELDS_TTL_SECONDS, fetch
        )

    def get_stablecoin_lending_rates(
        self,
        *,
        projects: Sequence[str] = DEFAULT_PROJECTS,
        symbols: Sequence[str] = DEFAULT_SYMBOLS,
        chain: str = DEFAULT_CHAIN,
    ) -> StablecoinLendingRates:
        """Base supply APY of the main stablecoin markets, largest first.

        Raises :class:`ProviderError` when none of the requested markets is in
        the payload, so a renamed project never reads as "rates are zero".
        """
        payload = self._pools_payload(projects, symbols)
        pools = select_lending_pools(payload, projects=projects, symbols=symbols, chain=chain)
        if not pools:
            raise ProviderError(
                f"DefiLlama lists no {'/'.join(symbols)} market for {', '.join(projects)} on {chain}"
            )
        return StablecoinLendingRates(
            as_of=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            chain=chain,
            pools=pools,
        )

    def get_aave_usdc_reserve(self, *, network: str = "ethereum") -> AaveUsdcReserve:
        """Read a Bitpont reserve snapshot independently of the DefiLlama rates."""
        if network not in _USDC_RESERVES:
            raise ValueError("Expected ethereum or base")

        def fetch() -> AaveUsdcReserve:
            payload = self.http_client.get_json(AAVE_RESERVE_URL, params={"network": network})
            return _parse_reserve(payload, network)

        return self.cache.get_or_call(("bitpont", "aave.reserve", network), 60.0, fetch)

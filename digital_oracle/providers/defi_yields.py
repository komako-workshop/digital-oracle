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


class DefiYieldsProvider(SignalProvider):
    provider_id = "defi_yields"
    display_name = "DeFi stablecoin lending rates (DefiLlama yields: Aave v3, Compound v3)"
    capabilities = ("stablecoin_lending_rates",)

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

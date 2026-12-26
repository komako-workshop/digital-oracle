from __future__ import annotations

import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from _fake_http import RoutedClient, http_error
from digital_oracle.http import HttpClientError, UrllibJsonClient
from digital_oracle.providers.base import ProviderError, ProviderParseError

from digital_oracle.providers.defi_yields import (
    AAVE_RESERVE_URL,
    YIELD_POOLS_URL,
    DefiYieldsProvider,
    select_lending_pools,
)


def pool(project: str, symbol: str, tvl: Any, apy: Any, *, chain: str = "Ethereum", meta: Any = None,
         d7: Any = 0.1, d30: Any = -0.2, **extra: Any) -> dict[str, Any]:
    return {
        "chain": chain, "project": project, "symbol": symbol, "tvlUsd": tvl, "apyBase": apy,
        "apyReward": None, "apy": apy, "pool": f"{project}-{symbol}-{chain}-{meta}", "apyPct1D": 0.01,
        "apyPct7D": d7, "apyPct30D": d30, "stablecoin": True, "poolMeta": meta, "apyMean30d": 3.0, **extra,
    }


PAYLOAD = {"status": "success", "data": [
    pool("aave-v3", "USDC", 300e6, 4.0),
    pool("aave-v3", "USDC", 900e6, 9.0, meta="Horizon"),          # bigger, but a labelled side market
    pool("aave-v3", "USDT", 500e6, 3.0),
    pool("compound-v3", "USDC", 200e6, 2.0, apyReward=0.4),
    pool("compound-v3", "USDC", 50e6, 7.0),                       # a smaller unlabelled comet
    pool("compound-v3", "USDT", 500_000, 8.0),                    # under the size floor
    pool("aave-v3", "USDC", 800e6, 6.0, chain="Arbitrum"),        # another chain
    pool("aave-v3", "DAI", 100e6, 5.0),                           # another coin
    pool("morpho-blue", "USDC", 700e6, 5.5),                      # another project
    pool("aave-v3", "USDT", 600e6, None),                         # no base rate
    "garbage",
]}


class SelectLendingPoolsTests(unittest.TestCase):
    def test_main_market_per_project_and_coin_largest_first(self) -> None:
        pools = select_lending_pools(PAYLOAD)
        self.assertEqual([p.label for p in pools], ["aave-v3 USDT", "aave-v3 USDC", "compound-v3 USDC"])
        self.assertEqual([p.apy_base for p in pools], [3.0, 4.0, 2.0])
        self.assertEqual(pools[2].apy_reward, 0.4)
        self.assertEqual((pools[0].apy_change_1d, pools[0].apy_change_7d, pools[0].apy_change_30d), (0.01, 0.1, -0.2))
        self.assertEqual(pools[0].apy_mean_30d, 3.0)

    def test_a_labelled_pool_is_used_only_when_it_is_the_only_one(self) -> None:
        payload = {"data": [pool("aave-v3", "USDC", 900e6, 9.0, meta="Horizon")]}
        self.assertEqual([p.apy_base for p in select_lending_pools(payload)], [9.0])

    def test_filters(self) -> None:
        pools = select_lending_pools(PAYLOAD, projects=("Aave-V3 ",), symbols=("usdc",), chain="Arbitrum")
        self.assertEqual([(p.chain, p.apy_base) for p in pools], [("Arbitrum", 6.0)])
        self.assertEqual(select_lending_pools(PAYLOAD, projects=("spark",)), ())

    def test_bad_shape_raises(self) -> None:
        for payload in (None, [], {"data": None}, {"status": "error"}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    select_lending_pools(payload)


class DefiYieldsProviderTests(unittest.TestCase):
    def test_weighted_rate_and_changes(self) -> None:
        client = RoutedClient({YIELD_POOLS_URL: PAYLOAD})
        rates = DefiYieldsProvider(client).get_stablecoin_lending_rates()
        self.assertAlmostEqual(rates.total_tvl_usd, 1000e6)
        self.assertAlmostEqual(rates.weighted_apy, (3.0 * 500 + 4.0 * 300 + 2.0 * 200) / 1000)
        self.assertAlmostEqual(rates.weighted_change_7d, 0.1)
        self.assertAlmostEqual(rates.weighted_change_30d, -0.2)
        self.assertEqual(rates.chain, "Ethereum")
        self.assertRegex(rates.as_of, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(rates.pool("Aave-v3", "usdt").apy_base, 3.0)
        self.assertIsNone(rates.pool("compound-v3", "USDT"))

    def test_a_missing_change_field_withholds_the_weighted_change(self) -> None:
        payload = {"data": [pool("aave-v3", "USDC", 300e6, 4.0, d7=None), pool("aave-v3", "USDT", 500e6, 3.0)]}
        rates = DefiYieldsProvider(RoutedClient({YIELD_POOLS_URL: payload})).get_stablecoin_lending_rates()
        self.assertIsNone(rates.weighted_change_7d, "a partial average would misstate the move")
        self.assertAlmostEqual(rates.weighted_change_30d, -0.2)
        self.assertAlmostEqual(rates.weighted_apy, (4.0 * 300 + 3.0 * 500) / 800)

    def test_no_matching_market_is_an_error_not_a_zero(self) -> None:
        client = RoutedClient({YIELD_POOLS_URL: {"data": [pool("morpho-blue", "USDC", 700e6, 5.5)]}})
        with self.assertRaisesRegex(ProviderError, "no USDC/USDT market for aave-v3, compound-v3 on Ethereum"):
            DefiYieldsProvider(client).get_stablecoin_lending_rates()

    def test_transport_failure_and_schema_drift_propagate(self) -> None:
        with self.assertRaises(HttpClientError):
            DefiYieldsProvider(RoutedClient({YIELD_POOLS_URL: http_error(None)})).get_stablecoin_lending_rates()
        with self.assertRaises(ProviderParseError):
            DefiYieldsProvider(RoutedClient({YIELD_POOLS_URL: {"pools": []}})).get_stablecoin_lending_rates()

    def test_the_ten_megabyte_payload_is_fetched_once(self) -> None:
        client = RoutedClient({YIELD_POOLS_URL: PAYLOAD})
        provider = DefiYieldsProvider(client)
        provider.get_stablecoin_lending_rates()
        provider.get_stablecoin_lending_rates(symbols=("USDC",))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(provider.describe().provider_id, "defi_yields")

    def test_pruning_while_parsing_changes_nothing_but_memory(self) -> None:
        class Client(UrllibJsonClient):
            calls = 0

            def _fetch(self, url: str, **_: Any) -> tuple[bytes, str | None]:
                Client.calls += 1
                return json.dumps(PAYLOAD).encode(), "utf-8"

        pruned = DefiYieldsProvider(Client())
        whole = DefiYieldsProvider(RoutedClient({YIELD_POOLS_URL: PAYLOAD}))
        for options in ({}, {"symbols": ("USDC",)}, {"chain": "Arbitrum"}):
            with self.subTest(options=options):
                self.assertEqual(pruned.get_stablecoin_lending_rates(**options).pools,
                                 whole.get_stablecoin_lending_rates(**options).pools)
        self.assertEqual(Client.calls, 1)
        rows = [row for row in pruned._pools_payload((), ())["data"] if isinstance(row, dict)]
        self.assertFalse([row for row in rows if row["symbol"] == "DAI" or row["project"] == "morpho-blue"])
        # Something outside the defaults is still found.
        self.assertEqual(pruned.get_stablecoin_lending_rates(projects=("morpho-blue",)).pools[0].apy_base, 5.5)


class AaveReserveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.row = {
            "chainId": 8453, "pool": "0xa238dd80c259a72e81d7e4664a9801593f98d1c5",
            "asset": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "decimals": 6,
            "block": "0x20", "blockTimestampMs": 1700000000000, "apy": 3.25,
            "liquidity": "0", "totalSupply": "1234567890123456789",
            "active": True, "paused": True, "frozen": False,
        }
        self.payload = {"resource": "aave.reserve", "state": "available",
                        "freshness": "observed", "data": self.row}
        self.client = RoutedClient({AAVE_RESERVE_URL: self.payload, YIELD_POOLS_URL: PAYLOAD})
        self.provider = DefiYieldsProvider(self.client)

    def test_exact_units_zero_liquidity_and_network_cache(self) -> None:
        reserve = self.provider.get_aave_usdc_reserve(network="base")
        self.assertEqual(reserve.total_supply_usdc, Decimal("1234567890123.456789"))
        self.assertEqual(reserve.liquidity_usdc, 0)
        self.assertTrue(reserve.paused)
        self.assertFalse(reserve.frozen)
        self.assertEqual((reserve.block, reserve.supply_apy_pct), (32, 3.25))
        self.assertEqual(self.provider.get_aave_usdc_reserve(network="base"), reserve)
        self.assertEqual(self.client.calls, [(AAVE_RESERVE_URL, {"network": "base"})])
        with self.assertRaises(ProviderParseError):
            self.provider.get_aave_usdc_reserve(network="ethereum")

    def test_incomplete_or_wrong_market_never_becomes_a_zero(self) -> None:
        for key, value in (("liquidity", None), ("decimals", 18), ("asset", "USDC"),
                           ("pool", "other"), ("block", None), ("apy", "NaN"),
                           ("paused", "false"), ("active", False)):
            with self.subTest(key=key), self.assertRaises(ProviderError):
                self.payload["data"] = {**self.row, key: value}
                self.provider.get_aave_usdc_reserve(network="base")
        self.payload["data"] = self.row
        for key, value in (("state", "partial"), ("freshness", "unknown")):
            with self.subTest(key=key), self.assertRaises(ProviderError):
                self.client.routes[AAVE_RESERVE_URL] = {**self.payload, key: value}
                self.provider.get_aave_usdc_reserve(network="base")

    def test_no_extra_requests_for_existing_callers(self) -> None:
        with self.assertRaises(ValueError):
            self.provider.get_aave_usdc_reserve(network="unknown")
        self.provider.get_stablecoin_lending_rates()
        self.assertEqual(self.client.calls, [(YIELD_POOLS_URL, {})])


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderParseError
from digital_oracle.providers.defillama import (
    CHAIN_TVL_HISTORY_URL,
    CHAINS_URL,
    STABLECOIN_CHART_URL,
    STABLECOINS_URL,
    DefiLlamaProvider,
    parse_stablecoin_assets,
    parse_supply_chart,
    parse_tvl_history,
)

DAY = 86400
LAST_EPOCH = 1796774400  # 2026-12-09 00:00 UTC


def supply_chart(days: int = 40, *, start: float = 250e9, step: float = 1e9) -> list[dict[str, Any]]:
    """``days`` daily rows ending 2026-12-09, supply rising ``step`` a day."""
    rows = []
    for index in range(days):
        total = start + step * index
        rows.append(
            {
                # DefiLlama ships the epoch as a string.
                "date": str(LAST_EPOCH - (days - 1 - index) * DAY),
                "totalCirculating": {"peggedUSD": total + 5e8, "peggedEUR": 1e8},
                "totalCirculatingUSD": {"peggedUSD": total, "peggedEUR": 1.1e8},
            }
        )
    return rows


STABLECOINS = {
    "peggedAssets": [
        {
            "id": "2", "name": "USD Coin", "symbol": "USDC", "pegType": "peggedUSD",
            "circulating": {"peggedUSD": 69.6e9},
            "circulatingPrevDay": {"peggedUSD": 69.5e9},
            "circulatingPrevWeek": {"peggedUSD": 68.8e9},
            "circulatingPrevMonth": {"peggedUSD": 71.0e9},
        },
        {
            "id": "1", "name": "Tether", "symbol": "USDT", "pegType": "peggedUSD",
            "circulating": {"peggedUSD": 172.3e9},
            "circulatingPrevDay": {"peggedUSD": 171.8e9},
            "circulatingPrevWeek": {"peggedUSD": 173.3e9},
            "circulatingPrevMonth": {"peggedUSD": 177.0e9},
        },
        {
            "id": "50", "name": "Euro Coin", "symbol": "EURC", "pegType": "peggedEUR",
            "circulating": {"peggedEUR": 300e9},
        },
        {
            "id": "9", "name": "Dead Dollar", "symbol": "DEAD", "pegType": "peggedUSD",
            "circulating": {"peggedUSD": 0},
        },
        {
            "id": "7", "name": "New Dollar", "symbol": "NEWUSD", "pegType": "peggedUSD",
            "circulating": {"peggedUSD": 1e9},
        },
    ]
}

TVL_HISTORY = [
    {"date": LAST_EPOCH - (39 - index) * DAY, "tvl": 80e9 - 0.5e9 * index} for index in range(40)
]

CHAINS = [
    {"name": "Solana", "tvl": 4.36e9, "tokenSymbol": "SOL"},
    {"name": "Ethereum", "tvl": 32.9e9, "tokenSymbol": "ETH"},
    {"name": "Arc", "tvl": 0.57e9, "tokenSymbol": None},
    {"name": "Tron", "tvl": 3.84e9, "tokenSymbol": "TRX"},
    {"name": None, "tvl": 1.0},
    "garbage",
]


class FakeJsonClient:
    def __init__(self, routes: Mapping[str, Any]) -> None:
        self.routes = dict(routes)
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, params))
        if url not in self.routes:
            raise HttpClientError(f"request failed (HTTP 404 Not Found): {url}", status=404, url=url)
        value = self.routes[url]
        if isinstance(value, Exception):
            raise value
        return value


class ParseSupplyChartTests(unittest.TestCase):
    def test_epoch_strings_become_iso_dates(self) -> None:
        rows = parse_supply_chart(supply_chart(3))
        self.assertEqual([row.date for row in rows], ["2026-12-07", "2026-12-08", "2026-12-09"])

    def test_usd_marked_supply_is_preferred(self) -> None:
        rows = parse_supply_chart(supply_chart(3))
        self.assertAlmostEqual(rows[-1].value, 252e9)  # not the 252.5e9 unit count

    def test_falls_back_to_unit_supply(self) -> None:
        payload = [{"date": str(LAST_EPOCH), "totalCirculating": {"peggedUSD": 5e9}}]
        self.assertAlmostEqual(parse_supply_chart(payload)[0].value, 5e9)

    def test_zero_and_missing_rows_are_skipped(self) -> None:
        payload = supply_chart(3)
        payload.append({"date": str(LAST_EPOCH + DAY), "totalCirculatingUSD": {"peggedUSD": 0}})
        payload.append({"date": str(LAST_EPOCH + 2 * DAY)})
        payload.append({"totalCirculatingUSD": {"peggedUSD": 9e9}})
        payload.append("garbage")
        rows = parse_supply_chart(payload)
        self.assertEqual(rows[-1].date, "2026-12-09")
        self.assertEqual(len(rows), 3)

    def test_keep_days_trims_old_history(self) -> None:
        self.assertEqual(len(parse_supply_chart(supply_chart(40), keep_days=10)), 10)

    def test_malformed_payloads(self) -> None:
        for payload in ({"error": "x"}, [], [{"date": "x"}]):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_supply_chart(payload)


class StablecoinSupplyTests(unittest.TestCase):
    def provider(self, **overrides: Any) -> tuple[DefiLlamaProvider, FakeJsonClient]:
        routes = {STABLECOIN_CHART_URL: supply_chart(40), STABLECOINS_URL: STABLECOINS}
        routes.update(overrides)
        client = FakeJsonClient(routes)
        return DefiLlamaProvider(client), client

    def test_total_and_net_flows(self) -> None:
        provider, _ = self.provider()
        supply = provider.get_stablecoin_supply()
        self.assertEqual(supply.as_of, "2026-12-09")
        self.assertAlmostEqual(supply.total_usd, 289e9)
        self.assertAlmostEqual(supply.delta_1d, 1e9)
        self.assertAlmostEqual(supply.delta_7d, 7e9)
        self.assertAlmostEqual(supply.delta_30d, 30e9)

    def test_percent_flows(self) -> None:
        provider, _ = self.provider()
        supply = provider.get_stablecoin_supply()
        self.assertAlmostEqual(supply.pct_7d, (289 / 282 - 1) * 100)
        self.assertAlmostEqual(supply.pct_30d, (289 / 259 - 1) * 100)

    def test_net_burn_is_negative(self) -> None:
        provider, _ = self.provider(**{STABLECOIN_CHART_URL: supply_chart(40, start=300e9, step=-0.5e9)})
        supply = provider.get_stablecoin_supply(include_assets=False)
        self.assertAlmostEqual(supply.delta_7d, -3.5e9)
        self.assertLess(supply.pct_30d, 0)

    def test_short_history_has_no_30d_flow(self) -> None:
        provider, _ = self.provider(**{STABLECOIN_CHART_URL: supply_chart(10)})
        supply = provider.get_stablecoin_supply(include_assets=False)
        self.assertAlmostEqual(supply.delta_7d, 7e9)
        self.assertIsNone(supply.delta_30d)
        self.assertIsNone(supply.pct_30d)

    def test_breakdown_only_usd_pegs_sorted_by_size(self) -> None:
        provider, _ = self.provider()
        supply = provider.get_stablecoin_supply()
        self.assertEqual([a.symbol for a in supply.top_assets], ["USDT", "USDC", "NEWUSD"])
        self.assertIsNone(supply.asset("EURC"))
        self.assertIsNone(supply.asset("DEAD"))

    def test_breakdown_deltas(self) -> None:
        provider, _ = self.provider()
        usdt = provider.get_stablecoin_supply().asset("usdt")
        self.assertAlmostEqual(usdt.delta_1d, 0.5e9)
        self.assertAlmostEqual(usdt.delta_7d, -1.0e9)
        self.assertAlmostEqual(usdt.delta_30d, -4.7e9)

    def test_asset_without_history_has_none_deltas(self) -> None:
        provider, _ = self.provider()
        fresh = provider.get_stablecoin_supply().asset("NEWUSD")
        self.assertIsNone(fresh.delta_1d)
        self.assertIsNone(fresh.delta_7d)
        self.assertIsNone(fresh.delta_30d)

    def test_top_limits_the_breakdown(self) -> None:
        provider, _ = self.provider()
        self.assertEqual(len(provider.get_stablecoin_supply(top=1).top_assets), 1)

    def test_breakdown_failure_does_not_fail_the_total(self) -> None:
        provider, _ = self.provider(
            **{STABLECOINS_URL: HttpClientError("request failed (HTTP 502)", status=502)}
        )
        supply = provider.get_stablecoin_supply()
        self.assertAlmostEqual(supply.total_usd, 289e9)
        self.assertEqual(supply.top_assets, ())

    def test_malformed_breakdown_does_not_fail_the_total(self) -> None:
        provider, _ = self.provider(**{STABLECOINS_URL: {"unexpected": True}})
        self.assertEqual(provider.get_stablecoin_supply().top_assets, ())

    def test_include_assets_false_makes_one_request(self) -> None:
        provider, client = self.provider()
        provider.get_stablecoin_supply(include_assets=False)
        self.assertEqual([url for url, _ in client.calls], [STABLECOIN_CHART_URL])

    def test_breakdown_request_skips_prices(self) -> None:
        provider, client = self.provider()
        provider.get_stablecoin_supply()
        self.assertEqual(client.calls[1], (STABLECOINS_URL, {"includePrices": "false"}))

    def test_responses_are_cached(self) -> None:
        provider, client = self.provider()
        provider.get_stablecoin_supply()
        provider.get_stablecoin_supply()
        self.assertEqual(len(client.calls), 2)

    def test_chart_failure_propagates(self) -> None:
        provider, _ = self.provider(**{STABLECOIN_CHART_URL: {"error": "down"}})
        with self.assertRaises(ProviderParseError):
            provider.get_stablecoin_supply()

    def test_parse_assets_rejects_malformed_payload(self) -> None:
        with self.assertRaises(ProviderParseError):
            parse_stablecoin_assets([1, 2, 3])


class ChainTvlTests(unittest.TestCase):
    def test_all_chains_url_and_deltas(self) -> None:
        client = FakeJsonClient({CHAIN_TVL_HISTORY_URL: TVL_HISTORY})
        tvl = DefiLlamaProvider(client).get_chain_tvl()
        self.assertEqual(client.calls[0][0], CHAIN_TVL_HISTORY_URL)
        self.assertEqual(tvl.chain, "all")
        self.assertEqual(tvl.as_of, "2026-12-09")
        self.assertAlmostEqual(tvl.tvl_usd, 60.5e9)
        self.assertAlmostEqual(tvl.delta_7d, -3.5e9)
        self.assertAlmostEqual(tvl.delta_30d, -15e9)
        self.assertAlmostEqual(tvl.pct_7d, (60.5 / 64.0 - 1) * 100)
        self.assertAlmostEqual(tvl.pct_30d, (60.5 / 75.5 - 1) * 100)

    def test_single_chain_url(self) -> None:
        url = f"{CHAIN_TVL_HISTORY_URL}/Ethereum"
        client = FakeJsonClient({url: TVL_HISTORY})
        tvl = DefiLlamaProvider(client).get_chain_tvl(" Ethereum ")
        self.assertEqual(client.calls[0][0], url)
        self.assertEqual(tvl.chain, "Ethereum")

    def test_tvl_history_parse_errors(self) -> None:
        for payload in ({"x": 1}, [], [{"date": None, "tvl": 1}]):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_tvl_history(payload)

    def test_list_chains_sorted_and_limited(self) -> None:
        client = FakeJsonClient({CHAINS_URL: CHAINS})
        rows = DefiLlamaProvider(client).list_chains(limit=3)
        self.assertEqual([row.name for row in rows], ["Ethereum", "Solana", "Tron"])
        self.assertEqual(rows[0].token_symbol, "ETH")

    def test_list_chains_keeps_rows_without_token(self) -> None:
        client = FakeJsonClient({CHAINS_URL: CHAINS})
        rows = DefiLlamaProvider(client).list_chains(limit=10)
        self.assertEqual(len(rows), 4)
        self.assertIsNone(rows[-1].token_symbol)

    def test_list_chains_malformed(self) -> None:
        for payload in ({"chains": []}, [], [{"name": "x"}]):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    DefiLlamaProvider(FakeJsonClient({CHAINS_URL: payload})).list_chains()


if __name__ == "__main__":
    unittest.main()

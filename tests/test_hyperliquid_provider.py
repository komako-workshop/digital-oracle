from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.providers.base import ProviderError, ProviderParseError
from digital_oracle.providers.hyperliquid import (
    HOURS_PER_YEAR,
    HYPERLIQUID_INFO_URL,
    FundingComparison,
    HyperliquidProvider,
    VenueFunding,
    parse_asset_contexts,
    parse_predicted_fundings,
)

PREDICTED_FUNDINGS = [
    [
        "BTC",
        [
            ["BinPerp", {"fundingRate": "-0.00000168", "nextFundingTime": 1796860800000, "fundingIntervalHours": 8}],
            ["HlPerp", {"fundingRate": "0.0000125", "nextFundingTime": 1796846400000, "fundingIntervalHours": 1}],
            ["BybitPerp", {"fundingRate": "0.00000694", "nextFundingTime": 1796860800000, "fundingIntervalHours": 8}],
        ],
    ],
    [
        "ETH",
        [
            ["BinPerp", {"fundingRate": "0.0001", "nextFundingTime": 1796860800000, "fundingIntervalHours": 8}],
            ["HlPerp", {"fundingRate": "0.0000125", "nextFundingTime": 1796846400000, "fundingIntervalHours": 1}],
            # Bybit does not list it: the venue arrives as null.
            ["BybitPerp", None],
        ],
    ],
    [
        "0G",
        [
            ["BinPerp", {"fundingRate": "-0.00001791", "nextFundingTime": 1796860800000, "fundingIntervalHours": 4}],
            ["HlPerp", {"fundingRate": "-0.0000710589", "nextFundingTime": 1796846400000, "fundingIntervalHours": 1}],
        ],
    ],
    ["DEAD", [["BinPerp", None], ["HlPerp", None]]],
]

MAIN_CTXS = [
    {
        "universe": [
            {"szDecimals": 5, "name": "BTC", "maxLeverage": 40, "marginTableId": 56},
            {"szDecimals": 1, "name": "MATIC", "maxLeverage": 20, "marginTableId": 20, "isDelisted": True},
            {"szDecimals": 4, "name": "ETH", "maxLeverage": 25, "marginTableId": 55},
        ]
    },
    [
        {
            "funding": "0.0000125",
            "openInterest": "43059.0",
            "prevDayPx": "47720.0",
            "dayNtlVlm": "4251986748.53",
            "premium": "-0.0003780234",
            "oraclePx": "49996.9",
            "markPx": "50000.0",
            "midPx": "49977.5",
        },
        {
            "funding": "0.0",
            "openInterest": "0.0",
            "prevDayPx": "0.5",
            "dayNtlVlm": "0.0",
            "premium": None,
            "oraclePx": "0.5",
            "markPx": "0.5",
            "midPx": None,
        },
        {
            "funding": "-0.0000061206",
            "openInterest": "752000.0",
            "prevDayPx": "1440.0",
            "dayNtlVlm": "1114356822.71",
            "premium": "0.0001",
            "oraclePx": "1485.0",
            "markPx": "1485.1",
            "midPx": "1485.2",
        },
    ],
]

XYZ_CTXS = [
    {
        "universe": [
            {"szDecimals": 3, "name": "xyz:TSLA", "maxLeverage": 20},
            {"szDecimals": 3, "name": "xyz:NVDA", "maxLeverage": 10},
            {"szDecimals": 4, "name": "xyz:GOLD", "maxLeverage": 25},
        ]
    },
    [
        {"funding": "-0.0000040403", "openInterest": "119800.446", "prevDayPx": "364.31", "dayNtlVlm": "33302653.05", "markPx": "353.02", "oraclePx": "353.15"},
        {"funding": "0.00000625", "openInterest": "2810685.23", "prevDayPx": "130.9", "dayNtlVlm": "340059404.36", "markPx": "131.32", "oraclePx": "131.26"},
        {"funding": "0.00000625", "openInterest": "59705.889", "prevDayPx": "3765.3", "dayNtlVlm": "71812856.05", "markPx": "3799.2", "oraclePx": "3799.2"},
    ],
]


class FakePostClient:
    """Answers the ``/info`` POST by request type (and builder exchange)."""

    def __init__(self, *, fundings: Any = None, main: Any = None, xyz: Any = None) -> None:
        self.fundings = PREDICTED_FUNDINGS if fundings is None else fundings
        self.main = MAIN_CTXS if main is None else main
        self.xyz = XYZ_CTXS if xyz is None else xyz
        self.calls: list[tuple[str, Any]] = []

    def post_json(self, url: str, payload: object, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, payload))
        assert isinstance(payload, dict)
        if payload.get("type") == "predictedFundings":
            return self.fundings
        if payload.get("type") == "metaAndAssetCtxs":
            return self.xyz if payload.get("dex") == "xyz" else self.main
        raise AssertionError(f"unexpected payload {payload!r}")


class ParsePredictedFundingsTests(unittest.TestCase):
    def test_venue_names_are_mapped_to_exchanges(self) -> None:
        parsed = parse_predicted_fundings(PREDICTED_FUNDINGS)
        self.assertEqual([v.venue for v in parsed["BTC"].venues], ["Binance", "Hyperliquid", "Bybit"])

    def test_null_venue_is_skipped(self) -> None:
        parsed = parse_predicted_fundings(PREDICTED_FUNDINGS)
        self.assertEqual([v.venue for v in parsed["ETH"].venues], ["Binance", "Hyperliquid"])
        self.assertIsNone(parsed["ETH"].venue("Bybit"))

    def test_coin_with_no_venue_at_all_is_dropped(self) -> None:
        self.assertNotIn("DEAD", parse_predicted_fundings(PREDICTED_FUNDINGS))

    def test_interval_hours_come_from_the_payload(self) -> None:
        parsed = parse_predicted_fundings(PREDICTED_FUNDINGS)
        self.assertEqual(parsed["0G"].venue("binance").interval_hours, 4.0)
        self.assertEqual(parsed["BTC"].venue("Binance").interval_hours, 8.0)
        self.assertEqual(parsed["BTC"].venue("Hyperliquid").interval_hours, 1.0)

    def test_missing_interval_defaults_by_venue(self) -> None:
        parsed = parse_predicted_fundings(
            [["X", [["HlPerp", {"fundingRate": "0.00001"}], ["BinPerp", {"fundingRate": "0.00001"}]]]]
        )
        self.assertEqual(parsed["X"].venue("Hyperliquid").interval_hours, 1.0)
        self.assertEqual(parsed["X"].venue("Binance").interval_hours, 8.0)
        self.assertIsNone(parsed["X"].venue("Binance").next_funding_time)

    def test_annualized_pct_normalizes_the_interval(self) -> None:
        hourly = VenueFunding("Hyperliquid", 0.0000125, 1.0, None)
        eight_hour = VenueFunding("Binance", 0.0001, 8.0, None)
        self.assertAlmostEqual(hourly.annualized_pct, 0.0000125 * HOURS_PER_YEAR * 100)
        self.assertAlmostEqual(hourly.annualized_pct, 10.95)
        # 1bp per 8h is the same pace as 0.125bp per hour.
        self.assertAlmostEqual(eight_hour.annualized_pct, 10.95)
        self.assertAlmostEqual(eight_hour.hourly_rate, 0.0000125)

    def test_next_funding_time_is_iso_utc(self) -> None:
        parsed = parse_predicted_fundings(PREDICTED_FUNDINGS)
        stamp = parsed["BTC"].venue("Binance").next_funding_time
        self.assertRegex(stamp, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_average_and_max_spread(self) -> None:
        comparison = FundingComparison(
            "BTC",
            (
                VenueFunding("Binance", 0.0001, 8.0, None),  # 10.95%
                VenueFunding("Hyperliquid", 0.000025, 1.0, None),  # 21.9%
                VenueFunding("Bybit", -0.0001, 8.0, None),  # -10.95%
            ),
        )
        self.assertAlmostEqual(comparison.average_annualized_pct, 7.3)
        self.assertAlmostEqual(comparison.max_spread_annualized_pct, 32.85)

    def test_single_venue_has_no_spread(self) -> None:
        comparison = FundingComparison("X", (VenueFunding("Binance", 0.0001, 8.0, None),))
        self.assertIsNone(comparison.max_spread_annualized_pct)
        self.assertIsNone(FundingComparison("Y", ()).average_annualized_pct)

    def test_non_list_payload_is_a_parse_error(self) -> None:
        with self.assertRaises(ProviderParseError):
            parse_predicted_fundings({"error": "nope"})

    def test_payload_without_any_rate_is_a_parse_error(self) -> None:
        with self.assertRaises(ProviderParseError):
            parse_predicted_fundings([["DEAD", [["BinPerp", None]]], "garbage"])


class GetPredictedFundingsTests(unittest.TestCase):
    def test_posts_the_request_type_to_the_info_endpoint(self) -> None:
        client = FakePostClient()
        HyperliquidProvider(client).get_predicted_fundings()
        self.assertEqual(client.calls, [(HYPERLIQUID_INFO_URL, {"type": "predictedFundings"})])

    def test_filters_and_orders_by_requested_coins(self) -> None:
        provider = HyperliquidProvider(FakePostClient())
        result = provider.get_predicted_fundings(("eth", " BTC "))
        self.assertEqual([c.coin for c in result], ["ETH", "BTC"])

    def test_unknown_coins_are_skipped_when_some_exist(self) -> None:
        provider = HyperliquidProvider(FakePostClient())
        self.assertEqual([c.coin for c in provider.get_predicted_fundings(("BTC", "NOPE"))], ["BTC"])

    def test_empty_coins_returns_everything(self) -> None:
        provider = HyperliquidProvider(FakePostClient())
        self.assertEqual({c.coin for c in provider.get_predicted_fundings(())}, {"BTC", "ETH", "0G"})

    def test_none_found_raises(self) -> None:
        provider = HyperliquidProvider(FakePostClient())
        with self.assertRaises(ProviderError) as ctx:
            provider.get_predicted_fundings(("NOPE", "NADA"))
        self.assertIn("NOPE", str(ctx.exception))

    def test_repeated_calls_share_one_post(self) -> None:
        client = FakePostClient()
        provider = HyperliquidProvider(client)
        provider.get_predicted_fundings(("BTC",))
        provider.get_predicted_fundings(("ETH",))
        self.assertEqual(len(client.calls), 1)

    def test_mixed_case_k_prefixed_perps_resolve_case_insensitively(self) -> None:
        fundings = [
            *PREDICTED_FUNDINGS,
            [
                "kPEPE",
                [
                    ["BinPerp", None],
                    [
                        "HlPerp",
                        {
                            "fundingRate": "0.000025",
                            "nextFundingTime": 1796846400000,
                            "fundingIntervalHours": 1,
                        },
                    ],
                ],
            ],
            [
                "kBONK",
                [
                    [
                        "HlPerp",
                        {
                            "fundingRate": "0.000015",
                            "nextFundingTime": 1796846400000,
                            "fundingIntervalHours": 1,
                        },
                    ],
                ],
            ],
        ]
        provider = HyperliquidProvider(FakePostClient(fundings=fundings))
        self.assertEqual([c.coin for c in provider.get_predicted_fundings(("kPEPE",))], ["kPEPE"])
        self.assertEqual(
            [c.coin for c in provider.get_predicted_fundings(("KPEPE", " kbonk "))],
            ["kPEPE", "kBONK"],
        )
        self.assertEqual(
            [c.coin for c in provider.get_predicted_fundings(("BTC", "kPEPE"))],
            ["BTC", "kPEPE"],
        )


class ParseAssetContextsTests(unittest.TestCase):
    def test_derived_metrics(self) -> None:
        btc = parse_asset_contexts(MAIN_CTXS)[0]
        self.assertEqual(btc.name, "BTC")
        self.assertEqual(btc.symbol, "BTC")
        self.assertEqual(btc.dex, "")
        self.assertAlmostEqual(btc.open_interest_usd, 43059.0 * 50000.0)
        self.assertAlmostEqual(btc.change_24h_pct, (50000.0 / 47720.0 - 1) * 100)
        self.assertAlmostEqual(btc.funding_annualized_pct, 10.95)
        self.assertEqual(btc.max_leverage, 40.0)
        self.assertAlmostEqual(btc.day_notional_volume_usd, 4251986748.53)

    def test_delisted_flag(self) -> None:
        assets = {a.name: a for a in parse_asset_contexts(MAIN_CTXS)}
        self.assertTrue(assets["MATIC"].is_delisted)
        self.assertFalse(assets["BTC"].is_delisted)

    def test_missing_fields_become_none(self) -> None:
        assets = parse_asset_contexts([{"universe": [{"name": "NEW"}]}, [{}]])
        asset = assets[0]
        self.assertIsNone(asset.mark_price)
        self.assertIsNone(asset.open_interest_usd)
        self.assertIsNone(asset.change_24h_pct)
        self.assertIsNone(asset.funding_annualized_pct)

    def test_builder_exchange_symbol_drops_the_prefix(self) -> None:
        nvda = parse_asset_contexts(XYZ_CTXS, dex="xyz")[1]
        self.assertEqual(nvda.name, "xyz:NVDA")
        self.assertEqual(nvda.symbol, "NVDA")
        self.assertEqual(nvda.dex, "xyz")

    def test_malformed_payloads(self) -> None:
        for payload in ({"universe": []}, [MAIN_CTXS[0]], [{"universe": "x"}, []], [{"universe": []}, []], "nope"):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_asset_contexts(payload)


class AssetLookupTests(unittest.TestCase):
    def test_list_assets_for_builder_exchange_sends_dex(self) -> None:
        client = FakePostClient()
        assets = HyperliquidProvider(client).list_assets("xyz")
        self.assertEqual(client.calls, [(HYPERLIQUID_INFO_URL, {"type": "metaAndAssetCtxs", "dex": "xyz"})])
        self.assertEqual([a.symbol for a in assets], ["TSLA", "NVDA", "GOLD"])

    def test_list_assets_main_exchange_omits_dex(self) -> None:
        client = FakePostClient()
        HyperliquidProvider(client).list_assets()
        self.assertEqual(client.calls[0][1], {"type": "metaAndAssetCtxs"})

    def test_bare_crypto_name_resolves_on_main_exchange(self) -> None:
        client = FakePostClient()
        asset = HyperliquidProvider(client).get_asset("btc")
        self.assertEqual(asset.name, "BTC")
        self.assertEqual(len(client.calls), 1)

    def test_bare_stock_name_falls_through_to_xyz(self) -> None:
        client = FakePostClient()
        asset = HyperliquidProvider(client).get_asset("NVDA")
        self.assertEqual(asset.name, "xyz:NVDA")
        self.assertAlmostEqual(asset.mark_price, 131.32)
        self.assertEqual([call[1].get("dex") for call in client.calls], [None, "xyz"])

    def test_explicit_prefixed_name_only_queries_that_exchange(self) -> None:
        client = FakePostClient()
        asset = HyperliquidProvider(client).get_asset("XYZ:tsla")
        self.assertEqual(asset.name, "xyz:TSLA")
        self.assertEqual([call[1].get("dex") for call in client.calls], ["xyz"])

    def test_delisted_asset_is_not_returned(self) -> None:
        with self.assertRaises(ProviderError):
            HyperliquidProvider(FakePostClient()).get_asset("MATIC")

    def test_unknown_asset_raises(self) -> None:
        with self.assertRaises(ProviderError):
            HyperliquidProvider(FakePostClient()).get_asset("NOPE")

    def test_empty_name_is_a_value_error(self) -> None:
        with self.assertRaises(ValueError):
            HyperliquidProvider(FakePostClient()).get_asset("  ")

    def test_get_assets_skips_unknown_names(self) -> None:
        assets = HyperliquidProvider(FakePostClient()).get_assets(("NVDA", "NOPE", "GOLD", "BTC"))
        self.assertEqual([a.symbol for a in assets], ["NVDA", "GOLD", "BTC"])

    def test_get_assets_with_nothing_found_raises(self) -> None:
        with self.assertRaises(ProviderError):
            HyperliquidProvider(FakePostClient()).get_assets(("NOPE", "MATIC"))

    def test_lookups_reuse_the_cached_universe(self) -> None:
        client = FakePostClient()
        provider = HyperliquidProvider(client)
        provider.get_assets(("NVDA", "TSLA", "GOLD"))
        provider.get_asset("BTC")
        # One POST per exchange, however many assets are looked up.
        self.assertEqual(len(client.calls), 2)

    def test_malformed_universe_surfaces_as_parse_error(self) -> None:
        provider = HyperliquidProvider(FakePostClient(main={"error": "rate limited"}))
        with self.assertRaises(ProviderParseError):
            provider.get_asset("BTC")


if __name__ == "__main__":
    unittest.main()

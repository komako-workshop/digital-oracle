"""Offline tests for the ten v2.0 signal factories: provider results → signal cards.

Providers are the stubs in ``tests/_v2_stubs.py``; every run pins ``today``.
"""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import _v2_stubs as stubs
from _v2_stubs import TODAY, YESTERDAY, Boom
from digital_oracle import signals
from digital_oracle.cards import (
    FALLING,
    FLAT,
    MAX_SUMMARY_CHARS,
    RISING,
    UNKNOWN,
    SignalCard,
    defi_sofr_spread_card,
    forecast_gap_card,
    make_card,
)
from digital_oracle.providers._series import Observation
from digital_oracle.providers.btc_mining import BtcMiningSnapshot
from digital_oracle.providers.china_futures import ChinaFuturesBoard
from digital_oracle.providers.forecast_crowd import METACULUS_WITHHELD_NOTE
from digital_oracle.signals import SignalOutput, SignalSources


def sources(today: date | None = TODAY, **overrides) -> SignalSources:
    providers = stubs.v2_providers()
    providers.update(overrides)
    return SignalSources(today=today, **providers)


def by_id(output: SignalOutput) -> dict[str, SignalCard]:
    return {card.id: card for card in output.cards}


class ProviderSlotTests(unittest.TestCase):
    def test_v2_slots_build_the_real_providers_lazily(self) -> None:
        expected = {
            "openrouter": "OpenRouterProvider", "gpu_cloud": "GpuCloudProvider", "crypto_oi": "CryptoOiProvider",
            "defi_yields": "DefiYieldsProvider", "btc_mining": "BtcMiningProvider", "sge_gold": "SgeGoldProvider",
            "china_futures": "ChinaFuturesProvider", "real_assets": "RealAssetsProvider", "zillow": "ZillowProvider",
            "forecast_crowd": "ForecastCrowdProvider",
        }
        built = SignalSources(today=TODAY)
        for slot, class_name in expected.items():
            with self.subTest(slot=slot):
                self.assertIn(slot, signals._PROVIDER_FACTORIES)
                provider = getattr(built, slot)  # constructing a provider never touches the network
                self.assertEqual(type(provider).__name__, class_name)
                self.assertIs(getattr(built, slot), provider)


class TokenPriceSignalTests(unittest.TestCase):
    def test_median_floor_and_flagship_cards(self) -> None:
        fake = stubs.FakeOpenRouter()
        output = signals.token_price_signal(per_family=3)(sources(openrouter=fake))
        cards = by_id(output)
        self.assertEqual(list(cards), ["openrouter_frontier_median", "openrouter_frontier_floor", "openrouter_flagship_median"])
        self.assertEqual(fake.calls, [3])
        self.assertAlmostEqual(cards["openrouter_frontier_median"].latest, 2.0)   # of 0.3, 0.7, 2, 4, 10
        self.assertAlmostEqual(cards["openrouter_frontier_floor"].latest, 0.3)
        self.assertAlmostEqual(cards["openrouter_flagship_median"].latest, 4.0)   # GPT 4, Claude 10, DeepSeek 0.3
        for card in cards.values():
            self.assertEqual((card.unit, card.source, card.as_of), ("USD/1M tok", "OpenRouter", YESTERDAY))
            self.assertEqual(card.direction, UNKNOWN, "a live table has no trend")
            self.assertIsNone(card.delta_7d)
        self.assertIn("median input $1.00 / output $5.00", cards["openrouter_frontier_median"].context)
        self.assertIn("n=5 models from 3 labs", cards["openrouter_frontier_median"].context)
        self.assertIn("deepseek/deepseek-v4", cards["openrouter_frontier_floor"].context)
        self.assertIn("GPT $4.00, Claude $10.00, DeepSeek $0.30", cards["openrouter_flagship_median"].context)

    def test_notes_list_every_lab_and_the_caveat(self) -> None:
        notes = signals.token_price_signal()(sources()).notes
        self.assertEqual(len(notes), 4)
        self.assertTrue(notes[0].startswith("OpenRouter GPT: openai/gpt-6 $2 in / $10 out (listed 2026-11-01)"))
        self.assertTrue(notes[-1].startswith("Token price caveat: List prices"))

    def test_model_without_a_listing_date(self) -> None:
        snapshot = stubs.token_snapshot([stubs.token("x-ai/grok-5", "Grok", 3.0, 15.0, created=None)])
        output = signals.token_price_signal()(sources(openrouter=stubs.FakeOpenRouter(snapshot)))
        self.assertAlmostEqual(by_id(output)["openrouter_frontier_median"].latest, 6.0)
        self.assertNotIn("listed", output.notes[0])

    def test_a_day_old_table_is_stale_and_failures_propagate(self) -> None:
        old = stubs.token_snapshot(as_of="2026-12-05T00:00:00Z")
        output = signals.token_price_signal()(sources(openrouter=stubs.FakeOpenRouter(old)))
        self.assertTrue(all(card.stale for card in output.cards))
        with self.assertRaises(Boom):
            signals.token_price_signal()(sources(openrouter=stubs.FakeOpenRouter(fail=True)))


class GpuCloudSignalTests(unittest.TestCase):
    def test_median_and_min_cards_per_model(self) -> None:
        fake = stubs.FakeGpuCloud()
        output = signals.gpu_cloud_signal()(sources(gpu_cloud=fake))
        cards = by_id(output)
        self.assertEqual(list(cards), ["gpu_cloud_h100_median", "gpu_cloud_h100_min", "gpu_cloud_h200_median",
                                       "gpu_cloud_h200_min", "gpu_cloud_b200_median", "gpu_cloud_b200_min"])
        self.assertEqual(fake.calls, [("H100", "H200", "B200")])
        self.assertEqual((cards["gpu_cloud_h100_median"].latest, cards["gpu_cloud_h100_min"].latest), (3.99, 1.74))
        self.assertEqual((cards["gpu_cloud_b200_median"].latest, cards["gpu_cloud_b200_min"].latest), (9.17, 6.25))
        median = cards["gpu_cloud_h100_median"]
        self.assertEqual((median.unit, median.source, median.as_of), ("USD/GPU-hr", "UnitedCompute", YESTERDAY))
        self.assertIn("H100 SXM 80GB", median.title)
        self.assertIn("min $1.74 (Vast.ai)", median.context)
        self.assertIn("n=17 in-stock offers from 16 clouds", median.context)
        self.assertIn("datacenter median $4.25; community floor $1.74", cards["gpu_cloud_h100_min"].context)
        self.assertNotIn("THIN", median.context)
        self.assertEqual(len(output.notes), 1)
        self.assertTrue(output.notes[0].startswith("GPU cloud caveat: On-demand list prices"))

    def test_floor_false_and_a_single_model(self) -> None:
        output = signals.gpu_cloud_signal(("h100",), floor=False)(sources())
        self.assertEqual([card.id for card in output.cards], ["gpu_cloud_h100_median"])

    def test_thin_and_stale_feed_are_flagged(self) -> None:
        quote = stubs.cloud_quote("H100", n=3, providers=3, feed_stale=True, datacenter_median=None, community_low=None, vram=None)
        output = signals.gpu_cloud_signal(("H100",))(sources(gpu_cloud=stubs.FakeGpuCloud([quote])))
        cards = by_id(output)
        self.assertIn("THIN SAMPLE, indicative only", cards["gpu_cloud_h100_median"].context)
        self.assertIn("feed flagged stale by its source", cards["gpu_cloud_h100_min"].context)
        self.assertNotIn("datacenter median", cards["gpu_cloud_h100_min"].context)
        self.assertTrue(cards["gpu_cloud_h100_median"].title.startswith("H100 SXM multi-cloud"))

    def test_missing_models_are_reported_in_notes(self) -> None:
        fake = stubs.FakeGpuCloud([stubs.cloud_quote("H100")], errors=(("B200", "ProviderError: no in-stock on-demand B200 offer"),))
        output = signals.gpu_cloud_signal()(sources(gpu_cloud=fake))
        self.assertEqual(len(output.cards), 2)
        self.assertEqual(output.notes[0], "GPU cloud B200: ProviderError: no in-stock on-demand B200 offer")
        with self.assertRaises(Boom):
            signals.gpu_cloud_signal()(sources(gpu_cloud=stubs.FakeGpuCloud(fail=True)))


class CryptoOiSignalTests(unittest.TestCase):
    def test_all_venues(self) -> None:
        fake = stubs.FakeCryptoOi()
        output = signals.crypto_oi_signal()(sources(crypto_oi=fake))
        cards = by_id(output)
        self.assertEqual(list(cards), ["crypto_oi_btc", "crypto_oi_funding_btc", "crypto_oi_eth",
                                       "crypto_oi_funding_eth", "crypto_oi_sol", "crypto_oi_funding_sol"])
        self.assertEqual(fake.calls, [("BTC", "ETH", "SOL")])
        oi = cards["crypto_oi_btc"]
        self.assertAlmostEqual(oi.latest, 200_000 * 40_000.0)
        self.assertEqual((oi.unit, oi.source, oi.as_of), ("USD", "OKX / Bybit / Binance", TODAY.isoformat()))
        self.assertTrue(oi.context.startswith("aggregated OKX+Bybit+Binance (all 3 venues); 200,000 BTC; OKX $1.2B, Bybit $2.8B, Binance $4.0B"))
        funding = cards["crypto_oi_funding_btc"]
        self.assertAlmostEqual(funding.latest, 0.0001 * 3 * 365 * 100)
        self.assertEqual(funding.unit, "% ann.")
        self.assertIn("OKX +10.9%, Bybit +10.9%, Binance +10.9%", funding.context)
        self.assertEqual(output.notes, [], "full coverage needs no warning")

    def test_binance_451_is_named_on_every_card_and_once_in_the_notes(self) -> None:
        output = signals.crypto_oi_signal()(sources(crypto_oi=stubs.FakeCryptoOi(blocked=stubs.BINANCE_451)))
        self.assertEqual(len(output.cards), 6)
        for card in output.cards:
            self.assertTrue(card.context.startswith("Binance geo-blocked (451), aggregated OKX+Bybit"), card.context)
            self.assertLessEqual(len(card.summary_line), MAX_SUMMARY_CHARS)
        self.assertAlmostEqual(by_id(output)["crypto_oi_btc"].latest, 100_000 * 40_000.0)
        self.assertNotIn("Binance $", by_id(output)["crypto_oi_btc"].context)
        self.assertEqual(output.notes, [
            "Crypto OI (BTC, ETH, SOL): Binance geo-blocked (451), aggregated OKX+Bybit. "
            "A total over fewer venues is not comparable with a full one."
        ])

    def test_unreachable_venues_degrade_to_what_answered(self) -> None:
        blocked = (("OKX", "unreachable", None), ("Bybit", "unreachable", None))
        output = signals.crypto_oi_signal(("BTC",))(sources(crypto_oi=stubs.FakeCryptoOi(blocked=blocked)))
        card = by_id(output)["crypto_oi_btc"]
        self.assertTrue(card.context.startswith("OKX unreachable, Bybit unreachable, aggregated Binance; 100,000 BTC; Binance $4.0B"))
        self.assertEqual(len(output.notes), 1)

    def test_no_funding_means_no_funding_card(self) -> None:
        output = signals.crypto_oi_signal(("BTC",))(sources(crypto_oi=stubs.FakeCryptoOi(funding=None)))
        self.assertEqual([card.id for card in output.cards], ["crypto_oi_btc"])

    def test_every_venue_down_fails_the_signal(self) -> None:
        with self.assertRaises(Boom):
            signals.crypto_oi_signal()(sources(crypto_oi=stubs.FakeCryptoOi(fail=True)))


class DefiYieldSignalTests(unittest.TestCase):
    def test_weighted_card_pool_cards_and_series(self) -> None:
        output = signals.defi_yield_signal()(sources())
        cards = by_id(output)
        self.assertEqual(list(cards), ["defi_stable_supply_apy", "defi_apy_aave_v3_usdt", "defi_apy_aave_v3_usdc",
                                       "defi_apy_compound_v3_usdc"])
        weighted = cards["defi_stable_supply_apy"]
        self.assertAlmostEqual(weighted.latest, 3.1)
        self.assertEqual((weighted.unit, weighted.source, weighted.as_of), ("%", "DefiLlama yields", TODAY.isoformat()))
        self.assertAlmostEqual(weighted.delta_7d, 0.2)
        self.assertAlmostEqual(weighted.delta_30d, -0.5)
        self.assertEqual(weighted.direction, RISING)
        self.assertIn("aave-v3 USDT 3.00%, aave-v3 USDC 4.00%, compound-v3 USDC 2.00%; deposits $1.0B", weighted.context)
        self.assertIn("plus 0.40% token incentives", cards["defi_apy_compound_v3_usdc"].context)
        self.assertNotIn("token incentives;", cards["defi_apy_aave_v3_usdc"].context.replace("incentives excluded", ""))
        self.assertEqual(list(output.series), ["defi:stable_apy"])
        self.assertEqual(output.series["defi:stable_apy"][-1].date, TODAY.isoformat())
        self.assertAlmostEqual(output.series["defi:stable_apy"][-1].value, 3.1)

    def test_pool_without_change_fields_has_no_trend(self) -> None:
        rates = stubs.lending_rates([stubs.lending_pool("aave-v3", "USDC", 300e6, 4.0, d7=None, d30=None)])
        cards = by_id(signals.defi_yield_signal()(sources(defi_yields=stubs.FakeDefiYields(rates))))
        self.assertEqual(cards["defi_apy_aave_v3_usdc"].direction, UNKNOWN)
        self.assertIsNone(cards["defi_stable_supply_apy"].delta_7d)

    def test_small_move_is_flat_and_failure_propagates(self) -> None:
        rates = stubs.lending_rates([stubs.lending_pool("aave-v3", "USDC", 300e6, 4.0, d7=0.05, d30=0.02)])
        cards = by_id(signals.defi_yield_signal()(sources(defi_yields=stubs.FakeDefiYields(rates))))
        self.assertEqual(cards["defi_stable_supply_apy"].direction, FLAT)
        with self.assertRaises(Boom):
            signals.defi_yield_signal()(sources(defi_yields=stubs.FakeDefiYields(fail=True)))


class BtcMiningSignalTests(unittest.TestCase):
    def test_three_cards(self) -> None:
        output = signals.btc_mining_signal()(sources())
        cards = by_id(output)
        self.assertEqual(list(cards), ["btc_hashrate", "btc_difficulty_next", "btc_fee_fastest"])
        hashrate = cards["btc_hashrate"]
        self.assertEqual((hashrate.latest, hashrate.unit, hashrate.as_of), (939.0, "EH/s", YESTERDAY))
        self.assertEqual((hashrate.delta_7d, hashrate.delta_30d, hashrate.direction), (7.0, 30.0, RISING))
        self.assertIn("current estimate 987 EH/s", hashrate.context)
        difficulty = cards["btc_difficulty_next"]
        self.assertEqual((difficulty.latest, difficulty.unit), (5.8, "%"))
        self.assertIn("retarget in 1,450 blocks (~2026-12-25); epoch 28% done; previous -7.18%", difficulty.context)
        fee = cards["btc_fee_fastest"]
        self.assertEqual((fee.latest, fee.unit), (4.0, "sat/vB"))
        self.assertIn("30min 3, 1h 2, economy 1, floor 1; light demand", fee.context)
        self.assertEqual(list(output.series), ["btc:hashrate"])
        self.assertEqual(output.notes, [])

    def test_fee_regimes(self) -> None:
        def fee_context(fastest: float) -> str:
            snapshot = BtcMiningSnapshot(fees=stubs.fees(fastest))
            return by_id(signals.btc_mining_signal()(sources(btc_mining=stubs.FakeBtcMining(snapshot))))["btc_fee_fastest"].context

        self.assertIn("EMPTY MEMPOOL", fee_context(1.0))
        self.assertIn("light demand", fee_context(9.0))
        self.assertIn("blocks are contested", fee_context(60.0))

    def test_falling_hashrate_and_sparse_difficulty(self) -> None:
        snapshot = BtcMiningSnapshot(
            hashrate=stubs.hashrate([1000.0 - 2 * index for index in range(40)]),
            difficulty=stubs.difficulty(-6.2, remaining_blocks=None, progress_pct=None, previous_change_pct=None),
        )
        cards = by_id(signals.btc_mining_signal()(sources(btc_mining=stubs.FakeBtcMining(snapshot))))
        self.assertEqual(cards["btc_hashrate"].direction, FALLING)
        self.assertEqual(cards["btc_difficulty_next"].latest, -6.2)
        self.assertTrue(cards["btc_difficulty_next"].context.startswith("positive = hashrate arrived"))

    def test_partial_outage_is_a_note_and_total_outage_an_error(self) -> None:
        snapshot = BtcMiningSnapshot(fees=stubs.fees(), errors={"hashrate": "HttpClientError: timed out"})
        output = signals.btc_mining_signal()(sources(btc_mining=stubs.FakeBtcMining(snapshot)))
        self.assertEqual([card.id for card in output.cards], ["btc_fee_fastest"])
        self.assertEqual(output.notes, ["Bitcoin mining hashrate unavailable: HttpClientError: timed out"])
        empty = BtcMiningSnapshot(errors={"fees": "x"})
        with self.assertRaisesRegex(RuntimeError, "Bitcoin mining fees unavailable"):
            signals.btc_mining_signal()(sources(btc_mining=stubs.FakeBtcMining(empty)))
        with self.assertRaises(Boom):
            signals.btc_mining_signal()(sources(btc_mining=stubs.FakeBtcMining(fail=True)))


class ShanghaiGoldSignalTests(unittest.TestCase):
    def cards(self, **kwargs) -> tuple[dict[str, SignalCard], list[str]]:
        output = signals.shanghai_gold_signal()(sources(sge_gold=stubs.FakeSgeGold(stubs.gold_premium(**kwargs))))
        return by_id(output), output.notes

    def test_three_cards_in_percent_and_dollars(self) -> None:
        cards, notes = self.cards(pct=0.5)
        self.assertEqual(list(cards), ["sge_au9999", "shanghai_gold_premium", "shanghai_gold_premium_usd"])
        self.assertAlmostEqual(cards["sge_au9999"].latest, 4020.0 * 7.0 / 31.1034768)
        self.assertEqual((cards["sge_au9999"].unit, cards["sge_au9999"].as_of), ("CNY/g", YESTERDAY))
        self.assertIn("= $4,020.00/oz at USD/CNY 7.0000", cards["sge_au9999"].context)
        pct, usd = cards["shanghai_gold_premium"], cards["shanghai_gold_premium_usd"]
        self.assertAlmostEqual(pct.latest, 0.5)
        self.assertAlmostEqual(usd.latest, 20.0)
        self.assertEqual((pct.unit, usd.unit), ("%", "USD/oz"))
        self.assertTrue(pct.context.startswith("+20.00 USD/oz; modest premium"))
        self.assertIn("legs matched within 10 min of the Shanghai print", pct.context)
        self.assertTrue(usd.context.startswith("+0.500%; legs matched"))
        self.assertIn("0.500%", pct.summary_line)
        self.assertEqual(notes, [])

    def test_regimes(self) -> None:
        for pct, marker in ((-1.2, "DISCOUNT"), (0.0, "at parity"), (0.29, "at parity"), (0.6, "modest premium"),
                            (2.5, "ELEVATED premium")):
            with self.subTest(pct=pct):
                cards, _ = self.cards(pct=pct)
                self.assertIn(marker, cards["shanghai_gold_premium"].context)
        cards, _ = self.cards(pct=-1.2)
        self.assertTrue(cards["shanghai_gold_premium"].context.startswith("-48.00 USD/oz"))

    def test_unmatched_legs_are_flagged_on_the_cards_and_in_a_note(self) -> None:
        cards, notes = self.cards(gap_seconds=3 * 3600.0)
        self.assertIn("LEGS 3.0h APART: indicative only", cards["shanghai_gold_premium"].context)
        self.assertEqual(len(notes), 1)
        self.assertIn("the legs are 3.0h apart", notes[0])

    def test_stale_after_a_long_holiday_and_failure(self) -> None:
        cards, _ = self.cards(as_of="2026-12-01")
        self.assertTrue(all(card.stale for card in cards.values()))
        with self.assertRaises(Boom):
            signals.shanghai_gold_signal()(sources(sge_gold=stubs.FakeSgeGold(fail=True)))


class ChinaFuturesSignalTests(unittest.TestCase):
    def test_default_contracts(self) -> None:
        fake = stubs.FakeChinaFutures()
        output = signals.china_futures_signal()(sources(china_futures=fake))
        cards = by_id(output)
        self.assertEqual(list(cards), ["cn_fut_ec", "cn_fut_lc", "cn_fut_lh", "cn_fut_rb"])
        self.assertEqual(fake.calls, [("EC", "LC", "LH", "RB")])
        ec = cards["cn_fut_ec"]
        self.assertEqual((ec.latest, ec.unit, ec.source, ec.as_of), (3672.5, "pts", "Eastmoney INE", YESTERDAY))
        self.assertIn("(EC)", ec.title)
        self.assertTrue(ec.context.startswith("vs prev settle +2.00%; OI 52,000 (d/d +2,000); volume 41,250"))
        self.assertEqual(ec.direction, UNKNOWN, "one quote is a level, not a trend")
        self.assertEqual((cards["cn_fut_lc"].source, cards["cn_fut_lh"].source, cards["cn_fut_rb"].source),
                         ("Eastmoney GFEX", "Eastmoney DCE", "Eastmoney SHFE"))
        self.assertEqual(output.notes, [])

    def test_dropped_products_are_notes_not_numbers(self) -> None:
        fake = stubs.FakeChinaFutures(blank=("EC", "LH"))
        output = signals.china_futures_signal(("EC", "LH", "CU"))(sources(china_futures=fake))
        self.assertEqual([card.id for card in output.cards], ["cn_fut_cu"])
        self.assertEqual(len(output.notes), 2)
        self.assertTrue(output.notes[0].startswith("China futures EC dropped: ProviderError: EC is blank right now"))

    def test_missing_settle_and_open_interest(self) -> None:
        class Sparse:
            def get_quotes(self, codes):
                quote = replace(stubs.main_quote("RB", 2961.0, open_interest=None), prev_settle=None)
                return ChinaFuturesBoard(quotes=(quote,))

        card = by_id(signals.china_futures_signal(("RB",))(sources(china_futures=Sparse())))["cn_fut_rb"]
        self.assertTrue(card.context.startswith("volume 41,250; construction steel"))

    def test_failure_propagates(self) -> None:
        with self.assertRaises(Boom):
            signals.china_futures_signal()(sources(china_futures=stubs.FakeChinaFutures(fail=True)))


class RealAssetSignalTests(unittest.TestCase):
    def test_one_card_per_whitelisted_symbol(self) -> None:
        expected = {"TTF=F": ("real_ttf", "EUR/MWh"), "BDRY": ("real_dry_bulk", "USD"), "SRUUF": ("real_uranium", "USD"),
                    "U-UN.TO": ("real_uranium_cad", "CAD"), "^SKEW": ("real_skew", "pts")}
        for symbol, (card_id, unit) in expected.items():
            with self.subTest(symbol=symbol):
                output = signals.real_asset_signal(symbol)(sources())
                (card,) = output.cards
                self.assertEqual((card.id, card.unit, card.source), (card_id, unit, f"Yahoo {symbol}"))
                self.assertEqual((card.latest, card.delta_7d, card.delta_30d, card.direction), (89.0, 7.0, 30.0, RISING))
                self.assertEqual(card.as_of, YESTERDAY)
                self.assertEqual(list(output.series), [f"yahoo:{symbol}"])
                self.assertEqual(len(output.series[f"yahoo:{symbol}"]), 40)

    def test_context_carries_the_trap(self) -> None:
        (card,) = signals.real_asset_signal("ttf")(sources()).cards
        self.assertTrue(card.context.startswith("7d +8.5%; 30d +50.8%; Europe's gas benchmark"))
        self.assertIn("euros per MWh, not dollars", card.context)
        (skew,) = signals.real_asset_signal("^SKEW")(sources()).cards
        self.assertIn("not a volatility level", skew.context)

    def test_short_history_and_errors(self) -> None:
        fake = stubs.FakeRealAssets({"BDRY": [13.0, 13.5]}, fail=("SRUUF",))
        (card,) = signals.real_asset_signal("BDRY")(sources(real_assets=fake)).cards
        self.assertEqual((card.latest, card.direction), (13.5, UNKNOWN))
        with self.assertRaises(Boom):
            signals.real_asset_signal("SRUUF")(sources(real_assets=fake))
        with self.assertRaises(ValueError):
            signals.real_asset_signal("AAPL")(sources(real_assets=fake))


class ZillowSignalTests(unittest.TestCase):
    def test_rent_and_home_value_cards(self) -> None:
        output = signals.zillow_signal()(sources())
        cards = by_id(output)
        self.assertEqual(list(cards), ["zillow_zori_yoy", "zillow_zori", "zillow_zhvi_yoy", "zillow_zhvi"])
        yoy = cards["zillow_zori_yoy"]
        self.assertAlmostEqual(yoy.latest, (1940 / 1820 - 1) * 100)
        self.assertEqual((yoy.unit, yoy.source, yoy.as_of), ("%", "Zillow ZORI", "2026-10-31"))
        self.assertAlmostEqual(yoy.delta_30d, (1940 / 1820 - 1930 / 1810) * 100)
        self.assertIn("level $1,940; MoM +0.52% (NOT seasonally adjusted)", yoy.context)
        level = cards["zillow_zori"]
        self.assertEqual((level.latest, level.unit, level.delta_30d), (1940.0, "USD", 10.0))
        self.assertTrue(level.context.startswith("YoY +6.59%; MoM +0.52%"))
        self.assertIn("(seasonally adjusted)", cards["zillow_zhvi"].context)
        self.assertFalse(any(card.stale for card in cards.values()), "39 days old is normal for a monthly index")
        self.assertEqual(list(output.series), ["zillow:zori", "zillow:zori_yoy", "zillow:zhvi", "zillow:zhvi_yoy"])
        self.assertEqual(len(output.series["zillow:zori_yoy"]), 3)

    def test_rent_only(self) -> None:
        fake = stubs.FakeZillow()
        output = signals.zillow_signal(home_values=False)(sources(zillow=fake))
        self.assertEqual([card.id for card in output.cards], ["zillow_zori_yoy", "zillow_zori"])
        self.assertEqual(fake.calls, ["zori"])

    def test_under_a_year_of_history_keeps_the_level_card_only(self) -> None:
        fake = stubs.FakeZillow(rent=stubs.zillow_series("zori", [1900.0, 1910.0, 1920.0]))
        output = signals.zillow_signal(home_values=False)(sources(zillow=fake))
        self.assertEqual([card.id for card in output.cards], ["zillow_zori"])
        self.assertTrue(output.cards[0].context.startswith("MoM +0.52%"))

    def test_one_file_down_is_a_note_both_down_an_error(self) -> None:
        output = signals.zillow_signal()(sources(zillow=stubs.FakeZillow(fail=("zhvi",))))
        self.assertEqual([card.id for card in output.cards], ["zillow_zori_yoy", "zillow_zori"])
        self.assertEqual(output.notes, ["Zillow ZHVI unavailable: Boom: zhvi down"])
        with self.assertRaisesRegex(RuntimeError, "Zillow ZORI unavailable.*Zillow ZHVI unavailable"):
            signals.zillow_signal()(sources(zillow=stubs.FakeZillow(fail=("zori", "zhvi"))))

    def test_a_missed_release_goes_stale(self) -> None:
        output = signals.zillow_signal()(sources(today=date(2027, 2, 1)))
        self.assertTrue(all(card.stale for card in output.cards))


class CrowdForecastSignalTests(unittest.TestCase):
    def test_priced_manifold_markets_become_cards(self) -> None:
        fake = stubs.FakeForecastCrowd()
        output = signals.crowd_forecast_signal("US recession", label="Recession")(sources(forecast_crowd=fake))
        cards = by_id(output)
        self.assertEqual(list(cards), ["manifold_m1", "manifold_m2"])
        self.assertEqual(fake.calls, [("US recession", 8)])
        first = cards["manifold_m1"]
        self.assertAlmostEqual(first.latest, 27.0)
        self.assertEqual((first.unit, first.source, first.as_of), ("%", "Manifold", YESTERDAY))
        self.assertTrue(first.title.startswith("Recession: US recession in 2027?"))
        self.assertIn("240 forecasters; volume 9,000 mana; closes 2027-12-31", first.context)
        self.assertIn("NOT real money", first.context)
        self.assertNotIn("THIN", first.context)
        self.assertIn("17 forecasters; THIN, indicative only", cards["manifold_m2"].context)

    def test_metaculus_question_is_listed_without_a_number(self) -> None:
        output = signals.crowd_forecast_signal("US recession")(sources())
        self.assertFalse(any(card.id.startswith("metaculus") for card in output.cards))
        self.assertEqual(len(output.notes), 1)
        self.assertTrue(output.notes[0].startswith(METACULUS_WITHHELD_NOTE))
        self.assertIn("Will the US enter a recession before 2028? (412 forecasters)", output.notes[0])

    def test_metaculus_probability_is_used_when_published(self) -> None:
        published = (stubs.forecast("31001", 0.35, source="metaculus", forecasters=412),)
        output = signals.crowd_forecast_signal("US recession")(sources(forecast_crowd=stubs.FakeForecastCrowd(published)))
        (card,) = output.cards
        self.assertEqual((card.id, card.source, card.as_of), ("metaculus_31001", "Metaculus", TODAY.isoformat()))
        self.assertAlmostEqual(card.latest, 35.0)
        self.assertIn("community forecast, NOT real money", card.context)
        self.assertEqual(output.notes, [])

    def test_decided_markets_yield_to_undecided_ones_and_max_markets_caps(self) -> None:
        forecasts = (stubs.forecast("sure", 0.99, forecasters=900), stubs.forecast("open", 0.45, forecasters=50),
                     stubs.forecast("open2", 0.55, forecasters=30), stubs.forecast("done", 0.5, resolved=True),
                     stubs.forecast("multi", None, kind="multiple_choice"))
        fake = stubs.FakeForecastCrowd(forecasts)
        output = signals.crowd_forecast_signal("q", max_markets=1)(sources(forecast_crowd=fake))
        self.assertEqual([card.id for card in output.cards], ["manifold_open"])
        only_decided = stubs.FakeForecastCrowd(forecasts[:1])
        output = signals.crowd_forecast_signal("q")(sources(forecast_crowd=only_decided))
        self.assertEqual([card.id for card in output.cards], ["manifold_sure"])

    def test_source_errors_are_notes(self) -> None:
        fake = stubs.FakeForecastCrowd(stubs.DEFAULT_FORECASTS[:1], errors={"metaculus": "HttpClientError: HTTP 403"})
        output = signals.crowd_forecast_signal("q")(sources(forecast_crowd=fake))
        self.assertEqual(output.notes, ["Crowd forecast source metaculus unavailable: HttpClientError: HTTP 403"])

    def test_nothing_priced_is_an_error_that_says_why(self) -> None:
        withheld = stubs.FakeForecastCrowd(stubs.DEFAULT_FORECASTS[2:])
        with self.assertRaisesRegex(RuntimeError, "no open crowd forecast with a published probability matches 'q'") as caught:
            signals.crowd_forecast_signal("q")(sources(forecast_crowd=withheld))
        self.assertIn("Metaculus withholds", str(caught.exception))
        with self.assertRaisesRegex(RuntimeError, "matches 'zzz'$"):
            signals.crowd_forecast_signal("zzz")(sources(forecast_crowd=stubs.FakeForecastCrowd(())))
        with self.assertRaises(Boom):
            signals.crowd_forecast_signal("q")(sources(forecast_crowd=stubs.FakeForecastCrowd(fail=True)))


class DerivedCardTests(unittest.TestCase):
    def pct_card(self, card_id: str, value: float, *, as_of: str = YESTERDAY, unit: str = "%") -> SignalCard:
        return make_card(card_id, "Test", f"Title {card_id}", value, unit, as_of, today=TODAY)

    def test_defi_minus_sofr(self) -> None:
        sofr = tuple(Observation(f"2026-12-0{day}", 4.3) for day in range(1, 9))
        defi = (Observation(TODAY.isoformat(), 6.5),)  # one live print, dated by the run
        card = defi_sofr_spread_card(defi, sofr, today=TODAY)
        assert card is not None
        self.assertEqual((card.id, card.unit, card.as_of), ("defi_sofr_spread", "pp", TODAY.isoformat()))
        self.assertAlmostEqual(card.latest, 2.2)
        self.assertTrue(card.context.startswith("above the risk-free rate"))
        self.assertIn("DeFi supply APY 6.50% vs SOFR 4.30%", card.context)
        self.assertLessEqual(len(card.summary_line), MAX_SUMMARY_CHARS)
        cases = ((3.0, "BELOW the risk-free rate"), (4.8, "in line with"), (9.9, "far above the risk-free rate"))
        for apy, marker in cases:
            with self.subTest(apy=apy):
                other = defi_sofr_spread_card((Observation(TODAY.isoformat(), apy),), sofr, today=TODAY)
                assert other is not None
                self.assertTrue(other.context.startswith(marker), other.context)

    def test_defi_minus_sofr_needs_both_legs_close_in_time(self) -> None:
        defi = (Observation(TODAY.isoformat(), 6.5),)
        self.assertIsNone(defi_sofr_spread_card(defi, (), today=TODAY))
        self.assertIsNone(defi_sofr_spread_card((), (Observation(YESTERDAY, 4.3),), today=TODAY))
        month_old = (Observation("2026-11-01", 4.3),)
        self.assertIsNone(defi_sofr_spread_card(defi, month_old, today=TODAY), "a month-old SOFR is not today's")

    def test_align_series_remembers_a_leg_printed_while_another_was_missing(self) -> None:
        """The DeFi rate is one print dated today; SOFR's last print is yesterday. Either leg order must join."""
        from digital_oracle.cards import align_series

        today_only = (Observation("2026-12-09", 1.0),)
        yesterday_only = (Observation("2026-12-08", 2.0),)
        self.assertEqual(align_series([today_only, yesterday_only]), [("2026-12-09", (1.0, 2.0))])
        self.assertEqual(align_series([yesterday_only, today_only]), [("2026-12-09", (2.0, 1.0))])

    def test_market_minus_crowd(self) -> None:
        card = forecast_gap_card(self.pct_card("kalshi", 31.0), self.pct_card("manifold", 27.0), today=TODAY)
        assert card is not None
        self.assertEqual((card.id, card.unit), ("market_vs_crowd", "pp"))
        self.assertAlmostEqual(card.latest, 4.0)
        named = forecast_gap_card(self.pct_card("a", 10.0), self.pct_card("b", 40.0), card_id="recession_gap",
                                  title="Recession: Kalshi minus Manifold", today=TODAY)
        assert named is not None
        self.assertEqual((named.id, named.title), ("recession_gap", "Recession: Kalshi minus Manifold"))
        self.assertAlmostEqual(named.latest, -30.0)

    def test_gap_needs_two_probabilities(self) -> None:
        with self.assertRaises(ValueError):
            forecast_gap_card(self.pct_card("a", 10.0), self.pct_card("b", 3.2, unit="USD"), today=TODAY)

    def test_stale_leg_makes_the_derived_card_stale(self) -> None:
        card = forecast_gap_card(self.pct_card("a", 10.0), self.pct_card("b", 40.0, as_of="2026-10-01"), today=TODAY)
        assert card is not None
        self.assertTrue(card.stale)


class CrossCuttingV2Tests(unittest.TestCase):
    SIGNALS = {
        "token_price": lambda: signals.token_price_signal(),
        "gpu_cloud": lambda: signals.gpu_cloud_signal(),
        "crypto_oi": lambda: signals.crypto_oi_signal(),
        "defi_yield": lambda: signals.defi_yield_signal(),
        "btc_mining": lambda: signals.btc_mining_signal(),
        "shanghai_gold": lambda: signals.shanghai_gold_signal(),
        "china_futures": lambda: signals.china_futures_signal(),
        "real_asset": lambda: signals.real_asset_signal("TTF=F"),
        "zillow": lambda: signals.zillow_signal(),
        "crowd_forecast": lambda: signals.crowd_forecast_signal("US recession"),
    }

    def test_cards_are_well_formed_fresh_and_unique(self) -> None:
        seen: set[str] = set()
        for name, build in self.SIGNALS.items():
            with self.subTest(signal=name):
                output = build()(sources())
                self.assertTrue(output.cards)
                for card in output.cards:
                    self.assertRegex(card.as_of or "", r"^\d{4}-\d{2}-\d{2}$")
                    self.assertIn(card.source, card.summary_line)
                    self.assertIn(card.direction, {RISING, FALLING, FLAT, UNKNOWN})
                    self.assertLessEqual(len(card.summary_line), MAX_SUMMARY_CHARS)
                    self.assertFalse(card.stale, card.summary_line)
                    self.assertNotIn(card.id, seen)
                    seen.add(card.id)
        self.assertEqual(len(seen), 36)

    def test_no_card_claims_a_trend_it_cannot_have(self) -> None:
        """Live tables with no history must read ``trend n/a``, never ``flat``."""
        no_history = ("token_price", "gpu_cloud", "crypto_oi", "shanghai_gold", "china_futures", "crowd_forecast")
        for name in no_history:
            with self.subTest(signal=name):
                for card in self.SIGNALS[name]()(sources()).cards:
                    self.assertEqual(card.direction, UNKNOWN)
                    self.assertIn("trend n/a", card.summary_line)

    def test_three_months_later_everything_dated_is_stale(self) -> None:
        run_dated = {"crypto_oi", "defi_yield"}  # stamped with the run date: live quotes with no source timestamp
        for name, build in self.SIGNALS.items():
            if name in run_dated:
                continue
            with self.subTest(signal=name):
                output = build()(sources(today=TODAY + timedelta(days=90)))
                self.assertTrue(all(card.summary_line.startswith("[STALE] ") for card in output.cards))


if __name__ == "__main__":
    unittest.main()

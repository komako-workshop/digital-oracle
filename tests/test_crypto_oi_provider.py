from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from _fake_http import RoutedClient, http_error
from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderError, ProviderParseError

from digital_oracle.providers.crypto_oi import (
    BINANCE_OPEN_INTEREST_URL,
    BINANCE_PREMIUM_INDEX_URL,
    BYBIT_TICKERS_URL,
    OKX_FUNDING_RATE_URL,
    OKX_OPEN_INTEREST_URL,
    VENUES,
    AggregatedOpenInterest,
    CryptoOiProvider,
    VenueFailure,
    VenueOpenInterest,
    describe_failure,
    normalize_coin,
    parse_binance,
    parse_bybit,
    parse_okx,
)

# Real payload shapes, captured 2026-12-16 (OKX from a US address, Bybit and
# Binance from a Philippine one); the numbers are rounded for the arithmetic.
OKX_OI = {"code": "0", "msg": "", "data": [{
    "instId": "BTC-USDT-SWAP", "instType": "SWAP", "oi": "3000000", "oiCcy": "30000",
    "oiUsd": "1320000000", "ts": "1797380459199"}]}
OKX_FUNDING = {"code": "0", "msg": "", "data": [{
    "instId": "BTC-USDT-SWAP", "fundingRate": "0.0001", "fundingTime": "1797408000000",
    "prevFundingTime": "1797379200000", "nextFundingTime": "1797436800000", "ts": "1797380422716"}]}
BYBIT_TICKERS = {"retCode": 0, "retMsg": "OK", "time": 1797380481972, "result": {"category": "linear", "list": [{
    "symbol": "BTCUSDT", "lastPrice": "44319.00", "markPrice": "44000.00", "openInterest": "70000",
    "openInterestValue": "3080000000", "fundingRate": "0.00005", "nextFundingTime": "1797408000000",
    "fundingIntervalHour": "8"}]}}
BINANCE_OI = {"symbol": "BTCUSDT", "openInterest": "100000", "time": 1797380212900}
BINANCE_PREMIUM = {"symbol": "BTCUSDT", "markPrice": "44000.00", "lastFundingRate": "0.0002", "time": 1797380218001}

ANNUAL_8H = 3 * 365 * 100.0  # one 8-hour rate → percent a year


def routes(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        OKX_OPEN_INTEREST_URL: OKX_OI,
        OKX_FUNDING_RATE_URL: OKX_FUNDING,
        BYBIT_TICKERS_URL: BYBIT_TICKERS,
        BINANCE_OPEN_INTEREST_URL: BINANCE_OI,
        BINANCE_PREMIUM_INDEX_URL: BINANCE_PREMIUM,
    }
    names = {"okx_oi": OKX_OPEN_INTEREST_URL, "okx_funding": OKX_FUNDING_RATE_URL, "bybit": BYBIT_TICKERS_URL,
             "binance_oi": BINANCE_OPEN_INTEREST_URL, "binance_premium": BINANCE_PREMIUM_INDEX_URL}
    for name, value in overrides.items():
        base[names[name]] = value
    return base


class ParseVenueTests(unittest.TestCase):
    def test_okx(self) -> None:
        row = parse_okx(OKX_OI, OKX_FUNDING, coin="BTC")
        self.assertEqual((row.venue, row.symbol), ("OKX", "BTC-USDT-SWAP"))
        self.assertAlmostEqual(row.open_interest, 30_000.0)
        self.assertAlmostEqual(row.open_interest_usd, 1.32e9)
        self.assertAlmostEqual(row.mark_price, 44_000.0)
        self.assertAlmostEqual(row.funding_interval_hours, 8.0)
        self.assertAlmostEqual(row.funding_annualized_pct, 0.0001 * ANNUAL_8H)
        self.assertEqual(row.as_of, "2026-12-16T00:20:59Z")

    def test_okx_funding_interval_comes_from_the_settlement_gap(self) -> None:
        four_hourly = {"code": "0", "data": [{"fundingRate": "0.0001", "fundingTime": "1797393600000",
                                               "prevFundingTime": "1797379200000"}]}
        row = parse_okx(OKX_OI, four_hourly, coin="BTC")
        self.assertAlmostEqual(row.funding_interval_hours, 4.0)
        self.assertAlmostEqual(row.funding_annualized_pct, 0.0001 * 6 * 365 * 100.0)

    def test_okx_without_a_funding_leg_still_reports_open_interest(self) -> None:
        for funding in (None, {"code": "0", "data": []}, {"code": "0", "data": [{}]}):
            with self.subTest(funding=funding):
                row = parse_okx(OKX_OI, funding, coin="BTC")
                self.assertAlmostEqual(row.open_interest_usd, 1.32e9)
                self.assertIsNone(row.funding_rate)
                self.assertIsNone(row.funding_annualized_pct)

    def test_okx_errors_and_missing_fields(self) -> None:
        with self.assertRaisesRegex(ProviderParseError, "OKX error 51001"):
            parse_okx({"code": "51001", "msg": "Instrument ID does not exist", "data": []}, None, coin="XYZ")
        with self.assertRaisesRegex(ProviderParseError, "no rows"):
            parse_okx({"code": "0", "data": []}, OKX_FUNDING, coin="BTC")
        with self.assertRaisesRegex(ProviderParseError, "oiCcy / oiUsd"):
            parse_okx({"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "oi": "1"}]}, OKX_FUNDING, coin="BTC")
        with self.assertRaises(ProviderParseError):
            parse_okx("<html>blocked</html>", OKX_FUNDING, coin="BTC")

    def test_bybit(self) -> None:
        row = parse_bybit(BYBIT_TICKERS, coin="BTC")
        self.assertEqual((row.venue, row.symbol), ("Bybit", "BTCUSDT"))
        self.assertAlmostEqual(row.open_interest, 70_000.0)
        self.assertAlmostEqual(row.open_interest_usd, 3.08e9)
        self.assertAlmostEqual(row.funding_annualized_pct, 0.00005 * ANNUAL_8H)
        self.assertEqual(row.as_of, "2026-12-16T00:21:21Z")

    def test_bybit_missing_fields(self) -> None:
        ticker = dict(BYBIT_TICKERS["result"]["list"][0])
        del ticker["openInterestValue"], ticker["fundingRate"], ticker["fundingIntervalHour"]
        row = parse_bybit({"retCode": 0, "result": {"list": [ticker]}}, coin="BTC")
        self.assertAlmostEqual(row.open_interest_usd, 70_000 * 44_000.0, msg="falls back to coins x mark")
        self.assertIsNone(row.funding_annualized_pct)
        self.assertAlmostEqual(row.funding_interval_hours, 8.0)
        with self.assertRaisesRegex(ProviderParseError, "Bybit error 10001"):
            parse_bybit({"retCode": 10001, "retMsg": "params error", "result": {}}, coin="XYZ")
        with self.assertRaisesRegex(ProviderParseError, "no rows"):
            parse_bybit({"retCode": 0, "result": {"list": []}}, coin="BTC")
        with self.assertRaisesRegex(ProviderParseError, "missing openInterest"):
            parse_bybit({"retCode": 0, "result": {"list": [{"symbol": "BTCUSDT"}]}}, coin="BTC")

    def test_binance(self) -> None:
        row = parse_binance(BINANCE_OI, BINANCE_PREMIUM, coin="BTC")
        self.assertEqual((row.venue, row.symbol), ("Binance", "BTCUSDT"))
        self.assertAlmostEqual(row.open_interest_usd, 100_000 * 44_000.0)
        self.assertAlmostEqual(row.funding_annualized_pct, 0.0002 * ANNUAL_8H)

    def test_binance_geo_fence_served_as_a_200_body_is_not_a_quote(self) -> None:
        fence = {"code": 0, "msg": "Service unavailable from a restricted location according to 'b. Eligibility'"}
        with self.assertRaisesRegex(ProviderParseError, "restricted location"):
            parse_binance(fence, fence, coin="BTC")
        with self.assertRaisesRegex(ProviderParseError, "markPrice"):
            parse_binance(BINANCE_OI, {"symbol": "BTCUSDT"}, coin="BTC")
        with self.assertRaises(ProviderParseError):
            parse_binance(None, BINANCE_PREMIUM, coin="BTC")

    def test_normalize_coin(self) -> None:
        for raw in ("btc", " BTC ", "BTCUSDT", "BTC-USDT-SWAP", "btc-usdt", "BTC-PERP"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_coin(raw), "BTC")
        with self.assertRaises(ValueError):
            normalize_coin("BTC/USD?x=1")


class DescribeFailureTests(unittest.TestCase):
    def test_reasons(self) -> None:
        cases = [
            (http_error(451), "geo-blocked (451)", True),
            (http_error(403), "geo-blocked (403)", True),
            (http_error(429), "rate-limited (429)", False),
            (http_error(500), "failed (HTTP 500)", False),
            (http_error(None), "unreachable", False),
            (ProviderParseError("bad"), "returned an unreadable payload", False),
            (TimeoutError("slow"), "unreachable", False),
        ]
        for exc, reason, geo in cases:
            with self.subTest(reason=reason):
                failure = describe_failure("Binance", exc)
                self.assertEqual(failure.reason, reason)
                self.assertEqual(failure.is_geo_block, geo)
                self.assertEqual(failure.describe(), f"Binance {reason}")


class AggregateTests(unittest.TestCase):
    def provider(self, **overrides: Any) -> tuple[CryptoOiProvider, RoutedClient]:
        client = RoutedClient(routes(**overrides))
        return CryptoOiProvider(client), client

    def test_all_three_venues(self) -> None:
        provider, client = self.provider()
        aggregate = provider.get_open_interest("btc")
        self.assertEqual(aggregate.venue_names, VENUES)
        self.assertAlmostEqual(aggregate.total_open_interest, 200_000.0)
        self.assertAlmostEqual(aggregate.total_open_interest_usd, 1.32e9 + 3.08e9 + 4.4e9)
        weighted = (0.0001 * 1.32 + 0.00005 * 3.08 + 0.0002 * 4.4) / 8.8 * ANNUAL_8H
        self.assertAlmostEqual(aggregate.weighted_funding_annualized_pct, weighted)
        self.assertFalse(aggregate.is_partial)
        self.assertEqual(aggregate.coverage_note, "aggregated OKX+Bybit+Binance (all 3 venues)")
        self.assertEqual(aggregate.as_of, "2026-12-16T00:21:21Z")
        self.assertEqual(aggregate.venue("bybit").symbol, "BTCUSDT")
        self.assertIn((OKX_OPEN_INTEREST_URL, {"instType": "SWAP", "instId": "BTC-USDT-SWAP"}), client.calls)
        self.assertIn((BYBIT_TICKERS_URL, {"category": "linear", "symbol": "BTCUSDT"}), client.calls)
        self.assertIn((BINANCE_PREMIUM_INDEX_URL, {"symbol": "BTCUSDT"}), client.calls)

    def test_binance_451_degrades_to_okx_plus_bybit(self) -> None:
        """A US address: Binance answers HTTP 451. The aggregate must say so, not crash."""
        provider, _ = self.provider(binance_oi=http_error(451), binance_premium=http_error(451))
        aggregate = provider.get_open_interest("BTC")
        self.assertEqual(aggregate.venue_names, ("OKX", "Bybit"))
        self.assertEqual(aggregate.coverage_note, "Binance geo-blocked (451), aggregated OKX+Bybit")
        self.assertTrue(aggregate.is_partial)
        self.assertAlmostEqual(aggregate.total_open_interest_usd, 1.32e9 + 3.08e9)
        self.assertAlmostEqual(aggregate.total_open_interest, 100_000.0)
        weighted = (0.0001 * 1.32 + 0.00005 * 3.08) / 4.4 * ANNUAL_8H
        self.assertAlmostEqual(aggregate.weighted_funding_annualized_pct, weighted)
        failure = aggregate.failures[0]
        self.assertEqual((failure.venue, failure.status, failure.is_geo_block), ("Binance", 451, True))
        self.assertIsNone(aggregate.venue("Binance"))

    def test_us_address_binance_451_and_bybit_403_leaves_okx(self) -> None:
        provider, _ = self.provider(binance_oi=http_error(451), bybit=http_error(403))
        aggregate = provider.get_open_interest("BTC")
        self.assertEqual(aggregate.coverage_note,
                         "Bybit geo-blocked (403), Binance geo-blocked (451), aggregated OKX")
        self.assertAlmostEqual(aggregate.total_open_interest_usd, 1.32e9)

    def test_timeouts_degrade_the_same_way(self) -> None:
        """A Philippine line: OKX and Bybit never answer. Binance carries the aggregate."""
        provider, _ = self.provider(okx_oi=http_error(None), bybit=http_error(None))
        aggregate = provider.get_open_interest("BTC")
        self.assertEqual(aggregate.coverage_note, "OKX unreachable, Bybit unreachable, aggregated Binance")
        self.assertAlmostEqual(aggregate.weighted_funding_annualized_pct, 0.0002 * ANNUAL_8H)

    def test_other_single_venue_failures_are_named(self) -> None:
        provider, _ = self.provider(bybit=http_error(429), okx_oi={"code": "0", "data": []})
        aggregate = provider.get_open_interest("BTC")
        self.assertEqual(aggregate.coverage_note,
                         "OKX returned an unreadable payload, Bybit rate-limited (429), aggregated Binance")

    def test_okx_funding_endpoint_down_keeps_okx_open_interest(self) -> None:
        provider, _ = self.provider(okx_funding=http_error(503))
        aggregate = provider.get_open_interest("BTC")
        self.assertEqual(aggregate.venue_names, VENUES)
        self.assertIsNone(aggregate.venue("OKX").funding_rate)
        weighted = (0.00005 * 3.08 + 0.0002 * 4.4) / 7.48 * ANNUAL_8H
        self.assertAlmostEqual(aggregate.weighted_funding_annualized_pct, weighted)

    def test_every_venue_down_raises_and_keeps_the_status_in_the_chain(self) -> None:
        provider, _ = self.provider(okx_oi=http_error(451), bybit=http_error(451), binance_oi=http_error(451))
        with self.assertRaisesRegex(ProviderError, "no venue returned BTC open interest") as caught:
            provider.get_open_interest("BTC")
        self.assertIn("Binance geo-blocked (451)", str(caught.exception))
        self.assertEqual(getattr(caught.exception.__cause__, "status", None), 451)
        with self.assertRaises(ProviderError):
            provider.get_many(("BTC", "ETH"))

    def test_a_blocked_venue_is_not_asked_again_for_the_next_coin(self) -> None:
        provider, client = self.provider(binance_oi=http_error(451), binance_premium=http_error(451))
        results = provider.get_many(("BTC", "ETH", "SOL"))
        self.assertEqual(list(results), ["BTC", "ETH", "SOL"])
        for aggregate in results.values():
            self.assertEqual(aggregate.coverage_note, "Binance geo-blocked (451), aggregated OKX+Bybit")
        self.assertEqual(client.urls().count(BINANCE_OPEN_INTEREST_URL), 1)
        self.assertEqual(client.urls().count(BYBIT_TICKERS_URL), 3)

    def test_a_bad_payload_for_one_coin_does_not_take_the_venue_out(self) -> None:
        def bybit(params: dict[str, object]) -> Any:
            return {"retCode": 0, "result": {"list": []}} if params["symbol"] == "BTCUSDT" else BYBIT_TICKERS

        provider, _ = self.provider(bybit=bybit)
        results = provider.get_many(("BTC", "ETH"))
        self.assertEqual(results["BTC"].venue_names, ("OKX", "Binance"))
        self.assertEqual(results["ETH"].venue_names, VENUES)

    def test_get_many_leaves_out_a_coin_no_venue_lists(self) -> None:
        def okx(params: dict[str, object]) -> Any:
            return OKX_OI if params["instId"] == "BTC-USDT-SWAP" else {"code": "51001", "msg": "no such", "data": []}

        def bybit(params: dict[str, object]) -> Any:
            return BYBIT_TICKERS if params["symbol"] == "BTCUSDT" else {"retCode": 10001, "retMsg": "bad"}

        def binance(params: dict[str, object]) -> Any:
            return BINANCE_OI if params["symbol"] == "BTCUSDT" else http_error(400)

        provider, _ = self.provider(okx_oi=okx, bybit=bybit, binance_oi=binance)
        self.assertEqual(list(provider.get_many(("BTC", "NOPE"))), ["BTC"])

    def test_get_venue_raises_what_the_venue_threw(self) -> None:
        provider, _ = self.provider(binance_oi=http_error(451))
        with self.assertRaises(HttpClientError) as caught:
            provider.get_venue("binance", "BTC")
        self.assertEqual(caught.exception.status, 451)
        self.assertAlmostEqual(provider.get_venue("OKX").open_interest, 30_000.0)
        with self.assertRaisesRegex(ValueError, "unknown venue"):
            provider.get_venue("ftx")

    def test_venues_can_be_restricted(self) -> None:
        client = RoutedClient(routes())
        aggregate = CryptoOiProvider(client, venues=("okx",)).get_open_interest("BTC")
        self.assertEqual(aggregate.coverage_note, "aggregated OKX (all 1 venues)")
        self.assertNotIn(BYBIT_TICKERS_URL, client.urls())
        with self.assertRaisesRegex(ValueError, "unknown venue"):
            CryptoOiProvider(client, venues=("ftx",))

    def test_aggregate_without_funding_or_usd(self) -> None:
        venue = VenueOpenInterest("OKX", "BTC", "BTC-USDT-SWAP", 1.0, 0.0, None, None, 8.0, "2026-12-16T00:00:00Z")
        aggregate = AggregatedOpenInterest("BTC", (venue,), (VenueFailure("Bybit", "unreachable"),))
        self.assertIsNone(aggregate.weighted_funding_annualized_pct)
        self.assertEqual(aggregate.coverage_note, "Bybit unreachable, aggregated OKX")

    def test_metadata(self) -> None:
        meta = CryptoOiProvider(RoutedClient()).describe()
        self.assertEqual(meta.provider_id, "crypto_oi")
        self.assertEqual(VENUES, ("OKX", "Bybit", "Binance"))


if __name__ == "__main__":
    unittest.main()

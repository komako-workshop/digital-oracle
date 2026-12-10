"""Tests for YFinanceProvider (options chain + Black-Scholes Greeks)."""

from __future__ import annotations

import json
import math
import unittest
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from digital_oracle.providers.yfinance_provider import (
    MIN_PLAUSIBLE_IV,
    UNQUOTED_CHAIN_WARNING,
    OptionContract,
    OptionGreeks,
    OptionsChain,
    OptionsChainQuery,
    OptionsExpirations,
    YFinanceProvider,
    _ChainRows,
    _norm_cdf,
    _norm_pdf,
    black_scholes_greeks,
)


# ---------------------------------------------------------------------------
# Fake fetcher for testing (no yfinance / pandas needed)
# ---------------------------------------------------------------------------

_FAKE_CALLS = [
    {
        "contractSymbol": "AAPL260417C00130000",
        "strike": 130.0,
        "lastPrice": 22.50,
        "bid": 22.00,
        "ask": 23.00,
        "volume": 800,
        "openInterest": 3000,
        "impliedVolatility": 0.32,
        "inTheMoney": True,
    },
    {
        "contractSymbol": "AAPL260417C00140000",
        "strike": 140.0,
        "lastPrice": 13.20,
        "bid": 13.00,
        "ask": 13.40,
        "volume": 1500,
        "openInterest": 5000,
        "impliedVolatility": 0.28,
        "inTheMoney": True,
    },
    {
        "contractSymbol": "AAPL260417C00150000",
        "strike": 150.0,
        "lastPrice": 5.20,
        "bid": 5.00,
        "ask": 5.40,
        "volume": 3000,
        "openInterest": 8000,
        "impliedVolatility": 0.25,
        "inTheMoney": False,
    },
    {
        "contractSymbol": "AAPL260417C00160000",
        "strike": 160.0,
        "lastPrice": 1.80,
        "bid": 1.60,
        "ask": 2.00,
        "volume": 2000,
        "openInterest": 6000,
        "impliedVolatility": 0.30,
        "inTheMoney": False,
    },
    {
        "contractSymbol": "AAPL260417C00170000",
        "strike": 170.0,
        "lastPrice": 0.45,
        "bid": 0.30,
        "ask": 0.60,
        "volume": 500,
        "openInterest": 2000,
        "impliedVolatility": 0.35,
        "inTheMoney": False,
    },
]

_FAKE_PUTS = [
    {
        "contractSymbol": "AAPL260417P00130000",
        "strike": 130.0,
        "lastPrice": 0.30,
        "bid": 0.20,
        "ask": 0.40,
        "volume": 400,
        "openInterest": 1500,
        "impliedVolatility": 0.34,
        "inTheMoney": False,
    },
    {
        "contractSymbol": "AAPL260417P00140000",
        "strike": 140.0,
        "lastPrice": 1.10,
        "bid": 1.00,
        "ask": 1.20,
        "volume": 1200,
        "openInterest": 4000,
        "impliedVolatility": 0.30,
        "inTheMoney": False,
    },
    {
        "contractSymbol": "AAPL260417P00150000",
        "strike": 150.0,
        "lastPrice": 3.40,
        "bid": 3.20,
        "ask": 3.60,
        "volume": 2500,
        "openInterest": 7000,
        "impliedVolatility": 0.26,
        "inTheMoney": True,
    },
    {
        "contractSymbol": "AAPL260417P00160000",
        "strike": 160.0,
        "lastPrice": 9.50,
        "bid": 9.20,
        "ask": 9.80,
        "volume": 1800,
        "openInterest": 5500,
        "impliedVolatility": 0.28,
        "inTheMoney": True,
    },
    {
        "contractSymbol": "AAPL260417P00170000",
        "strike": 170.0,
        "lastPrice": 19.00,
        "bid": 18.50,
        "ask": 19.50,
        "volume": 300,
        "openInterest": 1000,
        "impliedVolatility": 0.33,
        "inTheMoney": True,
    },
]


# Greeks are only computed while time-to-expiry is positive, so any test that
# asserts on them has to price an expiry that is still in the future *when the
# suite runs* — a hardcoded date silently stops exercising that branch.
FUTURE_EXPIRATION = (date.today() + timedelta(days=90)).isoformat()


class FakeOptionsFetcher:
    """Fake fetcher that returns predetermined data without yfinance."""

    def __init__(
        self,
        *,
        expirations: tuple[str, ...] = ("2026-04-17", "2026-05-15", "2026-06-19"),
        underlying_price: float | None = 150.0,
        calls: list[dict[str, Any]] | None = None,
        puts: list[dict[str, Any]] | None = None,
    ):
        self.expirations = expirations
        self.underlying_price = underlying_price
        self.calls = calls if calls is not None else list(_FAKE_CALLS)
        self.puts = puts if puts is not None else list(_FAKE_PUTS)
        self.fetch_calls: list[tuple[str, str | None]] = []

    def fetch_expirations(self, ticker: str) -> tuple[str, ...]:
        return self.expirations

    def fetch_chain(self, ticker: str, expiration: str) -> _ChainRows:
        self.fetch_calls.append((ticker, expiration))
        return _ChainRows(calls=self.calls, puts=self.puts)

    def fetch_underlying_price(self, ticker: str) -> float | None:
        return self.underlying_price


# ---------------------------------------------------------------------------
# Black-Scholes unit tests
# ---------------------------------------------------------------------------


class NormFunctionsTests(unittest.TestCase):
    def test_norm_cdf_zero(self) -> None:
        self.assertAlmostEqual(_norm_cdf(0.0), 0.5, places=10)

    def test_norm_cdf_large_positive(self) -> None:
        self.assertAlmostEqual(_norm_cdf(6.0), 1.0, places=6)

    def test_norm_cdf_large_negative(self) -> None:
        self.assertAlmostEqual(_norm_cdf(-6.0), 0.0, places=6)

    def test_norm_cdf_symmetry(self) -> None:
        self.assertAlmostEqual(_norm_cdf(1.0) + _norm_cdf(-1.0), 1.0, places=10)

    def test_norm_pdf_zero(self) -> None:
        expected = 1.0 / math.sqrt(2.0 * math.pi)
        self.assertAlmostEqual(_norm_pdf(0.0), expected, places=10)

    def test_norm_pdf_symmetry(self) -> None:
        self.assertAlmostEqual(_norm_pdf(1.5), _norm_pdf(-1.5), places=10)


class BlackScholesGreeksTests(unittest.TestCase):
    """Test Black-Scholes Greeks against known values."""

    def test_atm_call_delta_near_half(self) -> None:
        """ATM call delta should be approximately 0.5."""
        g = black_scholes_greeks(S=100, K=100, T=1.0, r=0.0, sigma=0.20, option_type="call")
        self.assertIsNotNone(g)
        assert g is not None
        self.assertAlmostEqual(g.delta, 0.5, delta=0.06)

    def test_atm_put_delta_near_minus_half(self) -> None:
        """ATM put delta should be approximately -0.5."""
        g = black_scholes_greeks(S=100, K=100, T=1.0, r=0.0, sigma=0.20, option_type="put")
        self.assertIsNotNone(g)
        assert g is not None
        self.assertAlmostEqual(g.delta, -0.5, delta=0.06)

    def test_call_put_delta_parity(self) -> None:
        """Call delta - put delta should be approximately 1."""
        gc = black_scholes_greeks(S=100, K=100, T=0.5, r=0.05, sigma=0.25, option_type="call")
        gp = black_scholes_greeks(S=100, K=100, T=0.5, r=0.05, sigma=0.25, option_type="put")
        self.assertIsNotNone(gc)
        self.assertIsNotNone(gp)
        assert gc is not None and gp is not None
        self.assertAlmostEqual(gc.delta - gp.delta, 1.0, places=5)

    def test_gamma_same_for_call_and_put(self) -> None:
        """Gamma is the same for calls and puts at the same strike."""
        gc = black_scholes_greeks(S=100, K=110, T=0.25, r=0.03, sigma=0.30, option_type="call")
        gp = black_scholes_greeks(S=100, K=110, T=0.25, r=0.03, sigma=0.30, option_type="put")
        self.assertIsNotNone(gc)
        self.assertIsNotNone(gp)
        assert gc is not None and gp is not None
        self.assertAlmostEqual(gc.gamma, gp.gamma, places=8)

    def test_vega_same_for_call_and_put(self) -> None:
        gc = black_scholes_greeks(S=100, K=105, T=0.5, r=0.04, sigma=0.20, option_type="call")
        gp = black_scholes_greeks(S=100, K=105, T=0.5, r=0.04, sigma=0.20, option_type="put")
        self.assertIsNotNone(gc)
        self.assertIsNotNone(gp)
        assert gc is not None and gp is not None
        self.assertAlmostEqual(gc.vega, gp.vega, places=8)

    def test_theta_is_negative_for_call(self) -> None:
        g = black_scholes_greeks(S=100, K=100, T=0.5, r=0.05, sigma=0.25, option_type="call")
        self.assertIsNotNone(g)
        assert g is not None
        self.assertLess(g.theta, 0)

    def test_deep_itm_call_delta_near_one(self) -> None:
        g = black_scholes_greeks(S=200, K=100, T=0.5, r=0.05, sigma=0.20, option_type="call")
        self.assertIsNotNone(g)
        assert g is not None
        self.assertAlmostEqual(g.delta, 1.0, delta=0.01)

    def test_deep_otm_call_delta_near_zero(self) -> None:
        g = black_scholes_greeks(S=50, K=100, T=0.1, r=0.05, sigma=0.20, option_type="call")
        self.assertIsNotNone(g)
        assert g is not None
        self.assertAlmostEqual(g.delta, 0.0, delta=0.01)

    def test_invalid_inputs_return_none(self) -> None:
        self.assertIsNone(black_scholes_greeks(S=100, K=100, T=0, r=0.05, sigma=0.2, option_type="call"))
        self.assertIsNone(black_scholes_greeks(S=100, K=100, T=0.5, r=0.05, sigma=0, option_type="call"))
        self.assertIsNone(black_scholes_greeks(S=0, K=100, T=0.5, r=0.05, sigma=0.2, option_type="call"))
        self.assertIsNone(black_scholes_greeks(S=100, K=0, T=0.5, r=0.05, sigma=0.2, option_type="call"))

    def test_known_values(self) -> None:
        """Cross-check against pre-computed Black-Scholes values.

        S=100, K=100, T=1, r=0.05, sigma=0.20
        Expected (from standard BS tables):
          call delta ≈ 0.6368
          gamma ≈ 0.01876
          call theta ≈ -0.01746/day
          vega ≈ 0.3752 (per 1%)
        """
        g = black_scholes_greeks(S=100, K=100, T=1.0, r=0.05, sigma=0.20, option_type="call")
        self.assertIsNotNone(g)
        assert g is not None
        self.assertAlmostEqual(g.delta, 0.6368, delta=0.005)
        self.assertAlmostEqual(g.gamma, 0.01876, delta=0.001)
        self.assertAlmostEqual(g.vega, 0.3752, delta=0.005)
        # theta is per calendar day
        self.assertAlmostEqual(g.theta, -0.01746, delta=0.002)


# ---------------------------------------------------------------------------
# Provider tests
# ---------------------------------------------------------------------------


class YFinanceProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeOptionsFetcher()
        self.provider = YFinanceProvider(fetcher=self.fake)

    def test_get_expirations(self) -> None:
        result = self.provider.get_expirations("aapl")
        self.assertEqual(result.ticker, "AAPL")
        self.assertEqual(result.expirations, ("2026-04-17", "2026-05-15", "2026-06-19"))

    def test_get_chain_parses_all_contracts(self) -> None:
        chain = self.provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration="2026-04-17", compute_greeks=False)
        )
        self.assertEqual(chain.ticker, "AAPL")
        self.assertEqual(chain.expiration, "2026-04-17")
        self.assertEqual(len(chain.calls), 5)
        self.assertEqual(len(chain.puts), 5)
        self.assertEqual(chain.underlying_price, 150.0)

    def test_contract_fields_parsed(self) -> None:
        chain = self.provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration="2026-04-17", compute_greeks=False)
        )
        c = chain.calls[0]
        self.assertEqual(c.contract_symbol, "AAPL260417C00130000")
        self.assertEqual(c.option_type, "call")
        self.assertEqual(c.strike, 130.0)
        self.assertEqual(c.last_price, 22.50)
        self.assertEqual(c.bid, 22.00)
        self.assertEqual(c.ask, 23.00)
        self.assertAlmostEqual(c.mid, 22.50)
        self.assertEqual(c.volume, 800)
        self.assertEqual(c.open_interest, 3000)
        self.assertAlmostEqual(c.implied_volatility, 0.32)
        self.assertTrue(c.in_the_money)

    def test_default_expiration_uses_nearest(self) -> None:
        chain = self.provider.get_chain(
            OptionsChainQuery(ticker="AAPL", compute_greeks=False)
        )
        self.assertEqual(chain.expiration, "2026-04-17")

    def test_greeks_computed_when_enabled(self) -> None:
        chain = self.provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION, compute_greeks=True)
        )
        # All contracts should have Greeks (they all have IV)
        for c in chain.calls:
            self.assertIsNotNone(c.greeks, f"Greeks missing for call {c.strike}")
        for p in chain.puts:
            self.assertIsNotNone(p.greeks, f"Greeks missing for put {p.strike}")

    def test_greeks_skipped_when_disabled(self) -> None:
        chain = self.provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration="2026-04-17", compute_greeks=False)
        )
        for c in chain.calls:
            self.assertIsNone(c.greeks)
        for p in chain.puts:
            self.assertIsNone(p.greeks)

    def test_greeks_none_when_iv_missing(self) -> None:
        self.fake.calls = [{"strike": 150.0, "contractSymbol": "X", "impliedVolatility": None}]
        self.fake.puts = []
        chain = self.provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration="2026-04-17", compute_greeks=True)
        )
        self.assertEqual(len(chain.calls), 1)
        self.assertIsNone(chain.calls[0].greeks)

    def test_greeks_none_when_underlying_missing(self) -> None:
        self.fake.underlying_price = None
        chain = self.provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration="2026-04-17", compute_greeks=True)
        )
        for c in chain.calls:
            self.assertIsNone(c.greeks)

    def test_call_delta_positive_put_delta_negative(self) -> None:
        chain = self.provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration="2026-04-17")
        )
        for c in chain.calls:
            if c.greeks:
                self.assertGreater(c.greeks.delta, 0, f"Call delta should be positive at {c.strike}")
        for p in chain.puts:
            if p.greeks:
                self.assertLess(p.greeks.delta, 0, f"Put delta should be negative at {p.strike}")

    def test_ticker_normalised_to_uppercase(self) -> None:
        chain = self.provider.get_chain(
            OptionsChainQuery(ticker="aapl", expiration="2026-04-17", compute_greeks=False)
        )
        self.assertEqual(chain.ticker, "AAPL")

    def test_no_expirations_raises(self) -> None:
        self.fake.expirations = ()
        with self.assertRaises(Exception):
            self.provider.get_chain(OptionsChainQuery(ticker="AAPL"))

    def test_nan_values_treated_as_none(self) -> None:
        """NaN values from yfinance DataFrames should become None."""
        self.fake.calls = [
            {
                "contractSymbol": "X",
                "strike": 150.0,
                "volume": float("nan"),
                "openInterest": float("nan"),
                "impliedVolatility": float("nan"),
                "bid": float("nan"),
                "ask": float("nan"),
                "lastPrice": float("nan"),
            }
        ]
        self.fake.puts = []
        chain = self.provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration="2026-04-17", compute_greeks=False)
        )
        c = chain.calls[0]
        self.assertIsNone(c.volume)
        self.assertIsNone(c.open_interest)
        self.assertIsNone(c.implied_volatility)
        self.assertIsNone(c.bid)
        self.assertIsNone(c.ask)
        self.assertIsNone(c.mid)

    def test_missing_strike_skips_row(self) -> None:
        self.fake.calls = [{"contractSymbol": "X"}, {"contractSymbol": "Y", "strike": 150.0}]
        self.fake.puts = []
        chain = self.provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration="2026-04-17", compute_greeks=False)
        )
        self.assertEqual(len(chain.calls), 1)
        self.assertEqual(chain.calls[0].strike, 150.0)

    def test_describe(self) -> None:
        meta = self.provider.describe()
        self.assertEqual(meta.provider_id, "yfinance")
        self.assertEqual(meta.display_name, "Yahoo Finance Options")
        self.assertIn("options_chain", meta.capabilities)
        self.assertIn("greeks", meta.capabilities)


# ---------------------------------------------------------------------------
# OptionsChain helper tests
# ---------------------------------------------------------------------------


class OptionsChainHelpersTests(unittest.TestCase):
    def setUp(self) -> None:
        fake = FakeOptionsFetcher()
        provider = YFinanceProvider(fetcher=fake)
        self.chain = provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration="2026-04-17", compute_greeks=False)
        )

    def test_atm_strike(self) -> None:
        # Underlying is 150.0, so ATM strike should be 150.0
        self.assertEqual(self.chain.atm_strike, 150.0)

    def test_atm_call(self) -> None:
        c = self.chain.atm_call
        self.assertIsNotNone(c)
        assert c is not None
        self.assertEqual(c.strike, 150.0)
        self.assertEqual(c.option_type, "call")

    def test_atm_put(self) -> None:
        p = self.chain.atm_put
        self.assertIsNotNone(p)
        assert p is not None
        self.assertEqual(p.strike, 150.0)
        self.assertEqual(p.option_type, "put")

    def test_atm_iv(self) -> None:
        iv = self.chain.atm_iv
        self.assertIsNotNone(iv)
        assert iv is not None
        # ATM call IV = 0.25, ATM put IV = 0.26, average = 0.255
        self.assertAlmostEqual(iv, 0.255)

    def test_implied_move(self) -> None:
        move = self.chain.implied_move()
        self.assertIsNotNone(move)
        assert move is not None
        # ATM call mid = 5.20, ATM put mid = 3.40 → straddle = 8.60
        # move = 8.60 / 150.0 ≈ 0.0573
        self.assertAlmostEqual(move, 8.6 / 150.0, delta=0.001)

    def test_put_call_volume_ratio(self) -> None:
        ratio = self.chain.put_call_volume_ratio
        self.assertIsNotNone(ratio)
        assert ratio is not None
        call_vol = 800 + 1500 + 3000 + 2000 + 500  # 7800
        put_vol = 400 + 1200 + 2500 + 1800 + 300  # 6200
        self.assertAlmostEqual(ratio, put_vol / call_vol, places=4)

    def test_put_call_oi_ratio(self) -> None:
        ratio = self.chain.put_call_oi_ratio
        self.assertIsNotNone(ratio)
        assert ratio is not None
        call_oi = 3000 + 5000 + 8000 + 6000 + 2000  # 24000
        put_oi = 1500 + 4000 + 7000 + 5500 + 1000  # 19000
        self.assertAlmostEqual(ratio, put_oi / call_oi, places=4)

    def test_total_volume(self) -> None:
        self.assertEqual(self.chain.total_volume, 7800 + 6200)

    def test_total_open_interest(self) -> None:
        self.assertEqual(self.chain.total_open_interest, 24000 + 19000)

    def test_max_pain(self) -> None:
        mp = self.chain.max_pain()
        self.assertIsNotNone(mp)
        assert mp is not None
        # Max pain should be one of the strikes
        all_strikes = {c.strike for c in self.chain.calls} | {p.strike for p in self.chain.puts}
        self.assertIn(mp, all_strikes)

    def test_atm_strike_none_when_no_underlying(self) -> None:
        chain = OptionsChain(
            ticker="X", expiration="2026-04-17", underlying_price=None, calls=(), puts=()
        )
        self.assertIsNone(chain.atm_strike)

    def test_put_call_volume_ratio_none_when_zero_call_volume(self) -> None:
        chain = OptionsChain(
            ticker="X",
            expiration="2026-04-17",
            underlying_price=100.0,
            calls=(
                OptionContract(
                    contract_symbol="X", option_type="call", expiration="2026-04-17",
                    strike=100.0, volume=0,
                ),
            ),
            puts=(
                OptionContract(
                    contract_symbol="Y", option_type="put", expiration="2026-04-17",
                    strike=100.0, volume=500,
                ),
            ),
        )
        self.assertIsNone(chain.put_call_volume_ratio)

    def test_max_pain_none_when_empty(self) -> None:
        chain = OptionsChain(
            ticker="X", expiration="2026-04-17", underlying_price=100.0, calls=(), puts=()
        )
        self.assertIsNone(chain.max_pain())

    def test_implied_move_none_when_missing_data(self) -> None:
        chain = OptionsChain(
            ticker="X", expiration="2026-04-17", underlying_price=None, calls=(), puts=()
        )
        self.assertIsNone(chain.implied_move())


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


class EdgeCaseTests(unittest.TestCase):
    def test_empty_chain(self) -> None:
        fake = FakeOptionsFetcher(calls=[], puts=[])
        provider = YFinanceProvider(fetcher=fake)
        chain = provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration="2026-04-17", compute_greeks=False)
        )
        self.assertEqual(len(chain.calls), 0)
        self.assertEqual(len(chain.puts), 0)
        self.assertEqual(chain.total_volume, 0)
        self.assertEqual(chain.total_open_interest, 0)

    def test_mid_price_computed(self) -> None:
        fake = FakeOptionsFetcher(
            calls=[{"strike": 100.0, "contractSymbol": "X", "bid": 2.0, "ask": 3.0}],
            puts=[],
        )
        provider = YFinanceProvider(fetcher=fake)
        chain = provider.get_chain(
            OptionsChainQuery(ticker="TEST", expiration="2026-04-17", compute_greeks=False)
        )
        self.assertAlmostEqual(chain.calls[0].mid, 2.5)

    def test_mid_none_when_bid_or_ask_missing(self) -> None:
        fake = FakeOptionsFetcher(
            calls=[{"strike": 100.0, "contractSymbol": "X", "bid": 2.0}],
            puts=[],
        )
        provider = YFinanceProvider(fetcher=fake)
        chain = provider.get_chain(
            OptionsChainQuery(ticker="TEST", expiration="2026-04-17", compute_greeks=False)
        )
        self.assertIsNone(chain.calls[0].mid)

    def test_risk_free_rate_passed_to_greeks(self) -> None:
        """Changing risk-free rate should change Greeks."""
        fake = FakeOptionsFetcher()
        provider = YFinanceProvider(fetcher=fake)

        chain1 = provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION, risk_free_rate=0.01)
        )
        chain2 = provider.get_chain(
            OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION, risk_free_rate=0.10)
        )
        # ATM call delta should differ between the two rates
        g1 = chain1.calls[2].greeks  # 150 strike
        g2 = chain2.calls[2].greeks
        self.assertIsNotNone(g1)
        self.assertIsNotNone(g2)
        assert g1 is not None and g2 is not None
        self.assertNotAlmostEqual(g1.delta, g2.delta, places=3)


# ---------------------------------------------------------------------------
# Unquoted chains: before the US open Yahoo zeroes every bid and ask
# ---------------------------------------------------------------------------


def _unquoted(rows: list[dict[str, Any]], *, iv: float) -> list[dict[str, Any]]:
    """The same contracts as Yahoo serves them pre-market: last trade, volume and
    open interest intact, bid 0 / ask 0, and a solver-bracket "implied volatility"."""
    return [{**row, "bid": 0.0, "ask": 0.0, "impliedVolatility": iv} for row in rows]


#: The ATM "IV" a bare-install run reported before the open: 1/128 + 1e-05, i.e. 0.78%.
SOLVER_BRACKET_IV = 0.007822500000000001


class PreMarketUnquotedChainTests(unittest.TestCase):
    """A chain with no quotes must say so — never an IV of 0.78% and an expected move of 0."""

    def setUp(self) -> None:
        fake = FakeOptionsFetcher(
            calls=_unquoted(_FAKE_CALLS, iv=SOLVER_BRACKET_IV),
            puts=_unquoted(_FAKE_PUTS, iv=SOLVER_BRACKET_IV),
        )
        self.chain = YFinanceProvider(fetcher=fake).get_chain(
            OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION)
        )

    def test_atm_iv_is_unavailable_not_a_fraction_of_a_percent(self) -> None:
        self.assertIsNone(self.chain.atm_iv)

    def test_expected_move_is_unavailable_not_zero(self) -> None:
        move = self.chain.implied_move()
        self.assertIsNone(move)
        self.assertNotEqual(move, 0.0)

    def test_chain_is_flagged_with_the_reason(self) -> None:
        self.assertFalse(self.chain.atm_quoted)
        self.assertEqual(self.chain.quote_warning, UNQUOTED_CHAIN_WARNING)
        self.assertEqual(
            UNQUOTED_CHAIN_WARNING,
            "Options chain has zero bid/ask quotes (pre-market or illiquid); "
            "retry during regular US market hours",
        )

    def test_no_contract_carries_a_made_up_number(self) -> None:
        for contract in (*self.chain.calls, *self.chain.puts):
            with self.subTest(contract=contract.contract_symbol):
                self.assertFalse(contract.is_quoted)
                self.assertFalse(contract.has_two_sided_quote)
                self.assertIsNone(contract.mid, "a 0/0 quote has no midpoint")
                self.assertIsNone(contract.implied_volatility)
                self.assertIsNone(contract.greeks, "Greeks from a solver-bracket IV are noise")
                # What Yahoo did report is still there.
                self.assertEqual((contract.bid, contract.ask), (0.0, 0.0))
                self.assertIsNotNone(contract.last_price)

    def test_last_trade_does_not_stand_in_for_a_quote(self) -> None:
        """The old fallback priced the straddle off yesterday's last trades."""
        self.assertIsNotNone(self.chain.atm_call.last_price)  # type: ignore[union-attr]
        self.assertIsNotNone(self.chain.atm_put.last_price)  # type: ignore[union-attr]
        self.assertIsNone(self.chain.implied_move())

    def test_positioning_fields_survive(self) -> None:
        """Volume and open interest are yesterday's facts, valid without a quote."""
        self.assertAlmostEqual(self.chain.put_call_volume_ratio, 6200 / 7800, places=4)
        self.assertAlmostEqual(self.chain.put_call_oi_ratio, 19000 / 24000, places=4)
        self.assertEqual(self.chain.total_open_interest, 43000)
        self.assertEqual(self.chain.atm_strike, 150.0)
        self.assertIn(self.chain.max_pain(), {130.0, 140.0, 150.0, 160.0, 170.0})

    def test_every_solver_bracket_value_is_rejected(self) -> None:
        for iv in (1e-05, 0.007822500000000001, 0.03126, 0.06251, 0.12501, 0.25001, 0.50001):
            with self.subTest(iv=iv):
                fake = FakeOptionsFetcher(calls=_unquoted(_FAKE_CALLS, iv=iv), puts=_unquoted(_FAKE_PUTS, iv=iv))
                chain = YFinanceProvider(fetcher=fake).get_chain(
                    OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION)
                )
                self.assertIsNone(chain.atm_iv)
                self.assertIsNone(chain.implied_move())
                self.assertEqual(chain.quote_warning, UNQUOTED_CHAIN_WARNING)

    def test_missing_quotes_count_as_unquoted(self) -> None:
        rows = [{key: value for key, value in row.items() if key not in ("bid", "ask")} for row in _FAKE_CALLS]
        nan_rows = [{**row, "bid": float("nan"), "ask": float("nan")} for row in _FAKE_PUTS]
        chain = YFinanceProvider(fetcher=FakeOptionsFetcher(calls=rows, puts=nan_rows)).get_chain(
            OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION)
        )
        self.assertIsNone(chain.atm_iv)
        self.assertIsNone(chain.implied_move())
        self.assertEqual(chain.quote_warning, UNQUOTED_CHAIN_WARNING)
        self.assertTrue(all(contract.implied_volatility is None for contract in (*chain.calls, *chain.puts)))


class QuotedChainTests(unittest.TestCase):
    """Regular-hours quotes are untouched by the guard."""

    def setUp(self) -> None:
        self.chain = YFinanceProvider(fetcher=FakeOptionsFetcher()).get_chain(
            OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION)
        )

    def test_quoted_chain_has_no_warning(self) -> None:
        self.assertTrue(self.chain.atm_quoted)
        self.assertIsNone(self.chain.quote_warning)

    def test_numbers_are_the_same_as_before(self) -> None:
        self.assertAlmostEqual(self.chain.atm_iv, 0.255)
        self.assertAlmostEqual(self.chain.implied_move(), 8.6 / 150.0, delta=0.001)
        for contract in (*self.chain.calls, *self.chain.puts):
            with self.subTest(contract=contract.contract_symbol):
                self.assertTrue(contract.is_quoted)
                self.assertTrue(contract.has_two_sided_quote)
                self.assertIsNotNone(contract.mid)
                self.assertIsNotNone(contract.implied_volatility)
                self.assertIsNotNone(contract.greeks)

    def test_empty_chain_has_nothing_to_warn_about(self) -> None:
        chain = OptionsChain(ticker="X", expiration="2026-04-17", underlying_price=100.0, calls=(), puts=())
        self.assertIsNone(chain.quote_warning)
        self.assertFalse(chain.atm_quoted)
        self.assertIsNone(chain.atm_iv)

    def test_one_sided_quote_keeps_its_midpoint_and_iv(self) -> None:
        """A far out-of-the-money contract offered at 0.08 with no bid is a real, if thin, quote."""
        fake = FakeOptionsFetcher(
            calls=[*_FAKE_CALLS, {"contractSymbol": "FAR", "strike": 200.0, "bid": 0.0, "ask": 0.08,
                                  "impliedVolatility": 0.41, "lastPrice": 0.02}],
        )
        chain = YFinanceProvider(fetcher=fake).get_chain(OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION))
        far = chain.calls[-1]
        self.assertTrue(far.is_quoted)
        self.assertFalse(far.has_two_sided_quote)
        self.assertAlmostEqual(far.mid, 0.04)
        self.assertAlmostEqual(far.implied_volatility, 0.41)
        self.assertIsNotNone(far.greeks)
        self.assertIsNone(chain.quote_warning)  # the ATM is still two-sided

    def test_solver_floor_iv_on_a_quoted_contract_is_dropped(self) -> None:
        """Deep in-the-money contracts quoted below intrinsic value come back with IV 1e-05."""
        fake = FakeOptionsFetcher(
            calls=[{"contractSymbol": "DEEP", "strike": 100.0, "bid": 49.0, "ask": 49.6,
                    "impliedVolatility": 1.0000000000000003e-05}, *_FAKE_CALLS],
        )
        chain = YFinanceProvider(fetcher=fake).get_chain(OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION))
        deep = chain.calls[0]
        self.assertLess(1.0000000000000003e-05, MIN_PLAUSIBLE_IV)
        self.assertTrue(deep.has_two_sided_quote)
        self.assertAlmostEqual(deep.mid, 49.3)
        self.assertIsNone(deep.implied_volatility)
        self.assertIsNone(deep.greeks)
        self.assertAlmostEqual(chain.atm_iv, 0.255)  # the ATM reading is unaffected

    def test_low_but_real_iv_is_kept(self) -> None:
        fake = FakeOptionsFetcher(
            calls=[{"contractSymbol": "CALM", "strike": 150.0, "bid": 1.0, "ask": 1.1, "impliedVolatility": 0.012}],
            puts=[{"contractSymbol": "CALM-P", "strike": 150.0, "bid": 1.0, "ask": 1.1, "impliedVolatility": 0.014}],
        )
        chain = YFinanceProvider(fetcher=fake).get_chain(OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION))
        self.assertAlmostEqual(chain.atm_iv, 0.013)
        self.assertIsNone(chain.quote_warning)


class PartlyQuotedChainTests(unittest.TestCase):
    """The insidious case: one ATM leg quoted, the other 0/0 — the average looks plausible."""

    def chain_with(self, *, call: dict[str, Any], put: dict[str, Any] | None) -> OptionsChain:
        base = {"strike": 150.0, "lastPrice": 4.0, "volume": 10, "openInterest": 100}
        fake = FakeOptionsFetcher(
            calls=[{**base, "contractSymbol": "C", **call}],
            puts=[] if put is None else [{**base, "contractSymbol": "P", **put}],
        )
        return YFinanceProvider(fetcher=fake).get_chain(OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION))

    def test_unquoted_put_blocks_the_atm_reading(self) -> None:
        chain = self.chain_with(call={"bid": 5.0, "ask": 5.4, "impliedVolatility": 0.25},
                                put={"bid": 0.0, "ask": 0.0, "impliedVolatility": 1e-05})
        self.assertFalse(chain.atm_quoted)
        self.assertIsNone(chain.atm_iv, "half of 25% is not the ATM IV")
        self.assertIsNone(chain.implied_move(), "a call alone is not a straddle")
        self.assertEqual(
            chain.quote_warning,
            "ATM strike 150 has no two-sided bid/ask quote (call bid 5.0 / ask 5.4, put bid 0.0 / ask 0.0; "
            "pre-market or illiquid); retry during regular US market hours",
        )
        # The quoted leg keeps its own numbers.
        self.assertAlmostEqual(chain.atm_call.implied_volatility, 0.25)  # type: ignore[union-attr]
        self.assertIsNotNone(chain.atm_call.greeks)  # type: ignore[union-attr]

    def test_one_sided_atm_quote_blocks_it_too(self) -> None:
        chain = self.chain_with(call={"bid": 0.0, "ask": 12.0, "impliedVolatility": 0.99},
                                put={"bid": 3.2, "ask": 3.6, "impliedVolatility": 0.26})
        self.assertIsNone(chain.atm_iv)
        self.assertIsNone(chain.implied_move())
        self.assertIn("call bid 0.0 / ask 12.0", chain.quote_warning or "")

    def test_crossed_quote_is_not_a_quote(self) -> None:
        chain = self.chain_with(call={"bid": 5.0, "ask": 0.01, "impliedVolatility": 0.25},
                                put={"bid": 3.2, "ask": 3.6, "impliedVolatility": 0.26})
        self.assertFalse(chain.atm_call.has_two_sided_quote)  # type: ignore[union-attr]
        self.assertIsNone(chain.atm_iv)
        self.assertIsNone(chain.implied_move())
        self.assertIn("call bid 5.0 / ask 0.01", chain.quote_warning or "")

    def test_locked_quote_still_counts(self) -> None:
        chain = self.chain_with(call={"bid": 5.2, "ask": 5.2, "impliedVolatility": 0.25},
                                put={"bid": 3.4, "ask": 3.4, "impliedVolatility": 0.27})
        self.assertAlmostEqual(chain.atm_iv, 0.26)
        self.assertAlmostEqual(chain.implied_move(), 8.6 / 150.0)

    def test_hand_built_chain_is_priced_off_bid_and_ask(self) -> None:
        """Contracts built without ``mid`` still have a straddle when both legs are quoted."""
        def leg(option_type: str, bid: float, ask: float) -> OptionContract:
            return OptionContract(contract_symbol=option_type, option_type=option_type, expiration="2026-04-17",
                                  strike=100.0, bid=bid, ask=ask, implied_volatility=0.2)
        chain = OptionsChain(ticker="X", expiration="2026-04-17", underlying_price=100.0,
                             calls=(leg("call", 2.0, 2.2),), puts=(leg("put", 1.8, 2.0),))
        self.assertAlmostEqual(chain.implied_move(), 0.04)
        self.assertIsNone(chain.quote_warning)

    def test_missing_quote_fields_are_named_in_the_warning(self) -> None:
        chain = self.chain_with(call={"bid": 5.0, "ask": 5.4, "impliedVolatility": 0.25},
                                put={"impliedVolatility": 0.26})
        self.assertIn("put bid n/a / ask n/a", chain.quote_warning or "")

    def test_calls_only_chain_reads_the_call(self) -> None:
        chain = self.chain_with(call={"bid": 5.0, "ask": 5.4, "impliedVolatility": 0.25}, put=None)
        self.assertTrue(chain.atm_quoted)
        self.assertAlmostEqual(chain.atm_iv, 0.25)
        self.assertIsNone(chain.implied_move())  # no put, no straddle
        self.assertIsNone(chain.quote_warning)

    def test_unknown_underlying_has_no_atm_to_warn_about(self) -> None:
        fake = FakeOptionsFetcher(underlying_price=None)
        chain = YFinanceProvider(fetcher=fake).get_chain(OptionsChainQuery(ticker="AAPL", expiration=FUTURE_EXPIRATION))
        self.assertIsNone(chain.atm_iv)
        self.assertIsNone(chain.quote_warning)


class RealPreMarketPayloadTests(unittest.TestCase):
    """NVDA as Yahoo served it at 07:47 ET: the ATM put and its neighbour arrive 0/0."""

    @classmethod
    def setUpClass(cls) -> None:
        payload = json.loads(
            (Path(__file__).resolve().parent / "fixtures" / "yfinance_nvda_premarket.json").read_text()
        )
        fake = FakeOptionsFetcher(
            expirations=(payload["expiration"],), underlying_price=payload["underlying"],
            calls=payload["calls"], puts=payload["puts"],
        )
        cls.payload = payload
        cls.chain = YFinanceProvider(fetcher=fake).get_chain(
            OptionsChainQuery(ticker="NVDA", expiration=FUTURE_EXPIRATION)
        )

    def test_fixture_is_the_trap_it_claims_to_be(self) -> None:
        put = next(row for row in self.payload["puts"] if row["strike"] == 135.0)
        call = next(row for row in self.payload["calls"] if row["strike"] == 135.0)
        self.assertEqual((put["bid"], put["ask"]), (0.0, 0.0))
        self.assertLess(put["impliedVolatility"], MIN_PLAUSIBLE_IV)
        # What v1.2.0 reported: an "ATM IV" of ~33% and a move from the call alone.
        self.assertAlmostEqual((call["impliedVolatility"] + put["impliedVolatility"]) / 2, 0.327, places=3)

    def test_atm_reading_is_withheld(self) -> None:
        self.assertEqual(self.chain.atm_strike, 135.0)
        self.assertFalse(self.chain.atm_quoted)
        self.assertIsNone(self.chain.atm_iv)
        self.assertIsNone(self.chain.implied_move())
        self.assertEqual(
            self.chain.quote_warning,
            "ATM strike 135 has no two-sided bid/ask quote (call bid 3.85 / ask 8.25, put bid 0.0 / ask 0.0; "
            "pre-market or illiquid); retry during regular US market hours",
        )

    def test_unquoted_contracts_lose_their_artefacts_only(self) -> None:
        by_strike = {contract.strike: contract for contract in self.chain.puts}
        for strike in (90.0, 130.0, 135.0):
            with self.subTest(strike=strike):
                self.assertFalse(by_strike[strike].is_quoted)
                self.assertIsNone(by_strike[strike].implied_volatility)
                self.assertIsNone(by_strike[strike].greeks)
                self.assertIsNotNone(by_strike[strike].open_interest)
        self.assertAlmostEqual(by_strike[140.0].implied_volatility, 0.738, places=3)
        self.assertIsNotNone(by_strike[140.0].greeks)
        self.assertEqual(self.chain.total_open_interest, sum(
            row["openInterest"] for row in (*self.payload["calls"], *self.payload["puts"])
        ))


if __name__ == "__main__":
    unittest.main()

"""Offline tests for digital_oracle/signals.py: provider results → signal cards.

Every provider is a hand-built stub injected through ``SignalSources(fred=...)``,
and every run pins ``today`` so staleness never depends on the real clock.
"""

from __future__ import annotations

import calendar
import re
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(ROOT), str(ROOT / "tests")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from _v2_stubs import v2_providers

from digital_oracle import signals
from digital_oracle.cards import FALLING, FLAT, MAX_SUMMARY_CHARS, RISING, UNKNOWN, SignalCard
from digital_oracle.http import UrllibJsonClient
from digital_oracle.providers._series import Observation
from digital_oracle.providers.cboe import CboeIndexSeries, CboePutCallRatios, CboeVxContract, CboeVxCurve
from digital_oracle.providers.cftc import CftcCotReport, CftcFinancialPositioning, CftcFinancialReport
from digital_oracle.providers.china_macro import (
    ChinaBondYields,
    ChinaFuturesQuote,
    ChinaMacroSnapshot,
    ChinaMarginBalance,
    CnhCnySpread,
    CnyFixing,
    StockConnectFlow,
)
from digital_oracle.providers.defillama import ChainTvl, StablecoinAsset, StablecoinSupply
from digital_oracle.providers.edgar import EdgarForm4Summary, EdgarForm4Trade
from digital_oracle.providers.fear_greed import FearGreedSnapshot
from digital_oracle.providers.fed_funds import FedRatePath, FedRatePathPoint, contract_months
from digital_oracle.providers.finra import FinraShortVolume
from digital_oracle.providers.fiscal_data import TgaBalance, TreasuryAuction, TreasuryAuctionDemand
from digital_oracle.providers.fred import FredSeries
from digital_oracle.providers.gpu_spot import DEFAULT_MODELS, GpuSpotQuote, GpuSpotSnapshot
from digital_oracle.providers.hyperliquid import FundingComparison, HyperliquidAsset, VenueFunding
from digital_oracle.providers.kalshi import KalshiCandle, KalshiMarket, KalshiPriceHistory
from digital_oracle.providers.nyfed import NyFedFacilityUsage, NyFedOperation, NyFedRate
from digital_oracle.providers.polymarket import (
    OutcomeQuote,
    PolymarketEvent,
    PolymarketMarket,
    PolymarketPriceHistory,
    PolymarketPricePoint,
)
from digital_oracle.signals import SignalOutput, SignalSources

TODAY = date(2026, 12, 9)
YESTERDAY = "2026-12-08"


# ── series builders ──────────────────────────────────────────────


def daily(values, *, end: date = TODAY, step: int = 1) -> tuple[Observation, ...]:
    count = len(values)
    return tuple(
        Observation((end - timedelta(days=(count - 1 - index) * step)).isoformat(), float(value))
        for index, value in enumerate(values)
    )


def ramp(start: float, stop: float, days: int = 40, *, end: date = TODAY) -> tuple[Observation, ...]:
    step = (stop - start) / (days - 1)
    return daily([start + step * index for index in range(days)], end=end)


def constant(value: float, days: int = 40, *, end: date = TODAY) -> tuple[Observation, ...]:
    return daily([value] * days, end=end)


class Boom(RuntimeError):
    """What a stub raises when told to fail."""


# ── stub providers ───────────────────────────────────────────────


class FakeFred:
    def __init__(self, series: dict[str, FredSeries] | None = None, *, fail: tuple[str, ...] = ()) -> None:
        self.series = dict(series or {})
        self.fail = set(fail)
        self.calls: list[str] = []

    def get_series(self, series_id: str) -> FredSeries:
        self.calls.append(series_id)
        if series_id in self.fail:
            raise Boom(f"{series_id} down")
        if series_id in self.series:
            return self.series[series_id]
        return fred_series(series_id)


def fred_series(series_id: str, observations=None, *, unit: str = "%", frequency: str = "daily",
                title: str | None = None, note: str | None = None) -> FredSeries:
    return FredSeries(
        series_id=series_id,
        title=title or f"{series_id} title",
        unit=unit,
        frequency=frequency,
        category="test",
        note=f"note for {series_id}" if note is None else note,
        observations=observations if observations is not None else ramp(3.0, 3.6),
    )


def chart_payload(symbol: str, closes, *, end: date = TODAY) -> dict:
    count = len(closes)
    stamps = [
        calendar.timegm((end - timedelta(days=count - 1 - index)).timetuple()) + 16 * 3600
        for index in range(count)
    ]
    return {
        "chart": {
            "result": [
                {
                    "meta": {
                        "symbol": symbol,
                        "regularMarketPrice": closes[-1] if closes else None,
                        "regularMarketTime": stamps[-1] if stamps else None,
                        "gmtoffset": 0,
                        "currency": "USD",
                        "instrumentType": "EQUITY",
                    },
                    "timestamp": stamps,
                    "indicators": {"quote": [{"close": list(closes)}]},
                }
            ],
            "error": None,
        }
    }


class FakeYahooClient:
    """Stands in for the JSON client ``SignalSources.yahoo`` hands to ``fetch_chart``."""

    def __init__(self, closes: dict[str, list[float]] | None = None, *, default: list[float] | None = None,
                 end: date = TODAY) -> None:
        self.closes = dict(closes or {})
        self.default = default
        self.end = end
        self.calls: list[tuple[str, dict]] = []

    def get_json(self, url: str, params=None, **_kwargs):
        symbol = unquote(url.rsplit("/", 1)[-1])
        self.calls.append((symbol, dict(params or {})))
        closes = self.closes.get(symbol, self.default)
        if closes is None:
            raise Boom(f"no chart for {symbol}")
        return chart_payload(symbol, closes, end=self.end)


class FakeCboe:
    def __init__(self, *, levels: dict[str, tuple[Observation, ...]] | None = None, fail: tuple[str, ...] = (),
                 source: str = "cboe", put_call: CboePutCallRatios | None = None,
                 vx: CboeVxCurve | None = None) -> None:
        self.levels = levels or {
            "VIX": constant(18.0),
            "VIX3M": constant(20.0),
            "SKEW": ramp(130.0, 145.0),
            "VVIX": constant(95.0),
        }
        self.fail = set(fail)
        self.source = source
        self.put_call = put_call
        self.vx = vx
        self.calls: list[str] = []

    def get_index_history(self, symbol: str) -> CboeIndexSeries:
        self.calls.append(symbol)
        if symbol in self.fail or symbol not in self.levels:
            raise Boom(f"{symbol} down")
        return CboeIndexSeries(symbol=symbol, description=f"{symbol} description", source=self.source,
                               observations=self.levels[symbol])

    def get_put_call_ratios(self) -> CboePutCallRatios:
        return self.put_call or CboePutCallRatios(
            date=YESTERDAY, total=0.95, index=1.10, equity=0.62, etp=1.2, vix=0.4, spx=1.3
        )

    def get_vx_futures(self) -> CboeVxCurve:
        return self.vx or vx_curve(20.0, 21.0)


def vx_curve(*settles: float) -> CboeVxCurve:
    symbols = ["VX/Z6", "VX/F7", "VX/G7"]
    expirations = ["2026-12-16", "2027-01-20", "2027-02-17"]
    return CboeVxCurve(
        date=YESTERDAY,
        contracts=tuple(
            CboeVxContract(symbol=symbols[index], expiration=expirations[index], settle=settle)
            for index, settle in enumerate(settles)
        ),
    )


def nyfed_rate(rate_type: str, rate: float, *, day: str = YESTERDAY, volume: float = 95.0,
               p99: float | None = None, target: tuple[float, float] | None = None) -> NyFedRate:
    return NyFedRate(
        rate_type=rate_type, date=day, rate=rate, percentile_1=rate - 0.03, percentile_25=rate - 0.01,
        percentile_75=rate + 0.01, percentile_99=p99, volume_usd_bn=volume,
        target_from=target[0] if target else None, target_to=target[1] if target else None,
    )


def facility(name: str, totals: tuple[Observation, ...], *, rate: float | None = 3.5,
             counterparties: int | None = 12) -> NyFedFacilityUsage:
    last = totals[-1]
    return NyFedFacilityUsage(
        facility=name,
        operations=(
            NyFedOperation(date=last.date, operation_type=name, accepted_usd=last.value,
                           submitted_usd=last.value, counterparties=counterparties, rate=rate),
        ),
        daily_totals=totals,
    )


class FakeNyFed:
    def __init__(self, *, fail: tuple[str, ...] = (), effr: float | None = 3.63, sofr: float | None = 3.66) -> None:
        self.fail = set(fail)
        self.effr = effr
        self.sofr = sofr
        self.reference_calls = 0

    def _maybe_fail(self, name: str) -> None:
        if name in self.fail:
            raise Boom(f"{name} down")

    def get_reverse_repo(self) -> NyFedFacilityUsage:
        self._maybe_fail("rrp")
        return facility("Reverse Repo", ramp(5.0e9, 2.0e9))

    def get_standing_repo(self) -> NyFedFacilityUsage:
        self._maybe_fail("srf")
        return facility("Repo", daily([0.0] * 38 + [6.0e9, 0.0]), rate=3.75, counterparties=None)

    def get_reference_rates(self) -> dict[str, NyFedRate]:
        self.reference_calls += 1
        self._maybe_fail("rates")
        rates: dict[str, NyFedRate] = {}
        if self.effr is not None:
            rates["EFFR"] = nyfed_rate("EFFR", self.effr, target=(3.50, 3.75))
        if self.sofr is not None:
            rates["SOFR"] = nyfed_rate("SOFR", self.sofr, volume=2900.0, p99=3.75)
        return rates

    def get_rate_history(self, rate_type: str) -> list[NyFedRate]:
        self._maybe_fail("history")
        end = date.fromisoformat(YESTERDAY)
        return [nyfed_rate(rate_type, row.value, day=row.date) for row in ramp(3.60, self.sofr or 3.66, end=end)]


def auction(day: str, bid_to_cover: float | None, *, high_yield: float | None = 4.117,
            reopening: bool = False, indirect: float | None = 0.71, dealer: float | None = 0.10) -> TreasuryAuction:
    return TreasuryAuction(
        cusip="91282CXX1", security_type="Note", kind="note", term="10-Year", original_term="10-Year",
        auction_date=day, issue_date=day, high_yield=high_yield, bid_to_cover=bid_to_cover,
        offering_amount_usd=42e9, is_reopening=reopening, indirect_share=indirect, direct_share=0.19,
        dealer_share=dealer,
    )


class FakeFiscal:
    def __init__(self, *, tga: tuple[Observation, ...] | None = None,
                 auctions: tuple[TreasuryAuction, ...] | None = None, fail: tuple[str, ...] = ()) -> None:
        self.tga = tga if tga is not None else ramp(1000e9, 886e9, end=date.fromisoformat(YESTERDAY))
        self.auctions = auctions
        self.fail = set(fail)
        self.terms: list[str] = []

    def get_tga_balance(self) -> TgaBalance:
        if "tga" in self.fail:
            raise Boom("tga down")
        return TgaBalance(observations=self.tga)

    def get_auction_demand(self, term: str) -> TreasuryAuctionDemand:
        self.terms.append(term)
        if "auction" in self.fail:
            raise Boom("auction down")
        label = {"2Y": "2-Year", "10Y": "10-Year", "30Y": "30-Year"}.get(term.upper(), term)
        auctions = self.auctions or (
            auction("2026-11-24", 2.58), auction("2026-10-27", 2.48), auction("2026-09-29", 2.52)
        )
        return TreasuryAuctionDemand(term=label, auctions=auctions)


def rate_path(implied: list[float], *, anchor: float | None, start: date = TODAY, as_of: str = YESTERDAY,
              delta_7d_bp: float | None = -5.0, delta_30d_bp: float | None = -12.0) -> FedRatePath:
    points = tuple(
        FedRatePathPoint(month=month, symbol=symbol, price=round(100.0 - rate, 4), as_of=as_of,
                         delta_7d_bp=delta_7d_bp, delta_30d_bp=delta_30d_bp)
        for (month, symbol), rate in zip(contract_months(start, len(implied)), implied)
    )
    return FedRatePath(
        as_of=as_of,
        anchor_rate=anchor if anchor is not None else points[0].implied_rate,
        anchor_source="effr" if anchor is not None else "front_month",
        points=points,
    )


CUT_PATH = [3.63, 3.55, 3.46, 3.38, 3.30, 3.21, 3.13, 3.09, 3.05, 3.00, 2.96, 2.92, 2.88, 2.88]
HIKE_PATH = [3.63, 3.70, 3.80, 3.88, 3.95, 4.05, 4.13, 4.13, 4.13, 4.13, 4.13, 4.13, 4.13, 4.13]


class FakeFedFunds:
    def __init__(self, implied: list[float] | None = None, **path_kwargs) -> None:
        self.implied = implied or CUT_PATH
        self.path_kwargs = path_kwargs
        self.calls: list[dict] = []

    def get_fed_rate_path(self, *, months: int = 14, current_effr: float | None = None,
                          today: date | None = None) -> FedRatePath:
        self.calls.append({"current_effr": current_effr, "today": today})
        return rate_path(self.implied, anchor=current_effr, **self.path_kwargs)


def tff_report(day: str, lev_long: int, lev_short: int, *, market: str = "NQ", open_interest: int = 300_000,
               lev_change: int | None = None, am_change: int | None = None,
               contract_name: str = "NASDAQ-100 Consolidated") -> CftcFinancialReport:
    return CftcFinancialReport(
        market=market, contract_name=contract_name, market_name=f"{contract_name} - CME", report_date=day,
        open_interest=open_interest, dealer_long=10_000, dealer_short=40_000, asset_mgr_long=120_000,
        asset_mgr_short=30_000, lev_money_long=lev_long, lev_money_short=lev_short, other_long=5_000,
        other_short=6_000, asset_mgr_net_change=am_change, lev_money_net_change=lev_change,
    )


def tff_positioning(market: str = "NQ", *, lev_change: int | None = -5_000,
                    contract_name: str = "NASDAQ-100 Consolidated", weeks: int = 6) -> CftcFinancialPositioning:
    latest = date(2026, 12, 1)
    reports = [
        tff_report((latest - timedelta(days=7 * index)).isoformat(), 50_000 + 2_000 * index, 80_000,
                   market=market, lev_change=lev_change if index == 0 else None,
                   am_change=1_200 if index == 0 else None, contract_name=contract_name)
        for index in range(weeks)
    ]
    return CftcFinancialPositioning(market=market, contract_name=contract_name, reports=tuple(reports))


def cot_report(day: str, mm_long: int, mm_short: int, *, open_interest: int = 500_000) -> CftcCotReport:
    return CftcCotReport(
        market_name="GOLD - COMMODITY EXCHANGE INC.", report_date=day, commodity="GOLD", prod_long=20_000,
        prod_short=60_000, swap_long=30_000, swap_short=150_000, swap_spread=10_000, mm_long=mm_long,
        mm_short=mm_short, mm_spread=40_000, other_long=70_000, other_short=20_000, other_spread=15_000,
        open_interest=open_interest,
    )


class FakeCftc:
    def __init__(self, *, positioning: CftcFinancialPositioning | None = None,
                 reports: list[CftcCotReport] | None = None) -> None:
        self.positioning = positioning
        self.reports = reports
        self.tff_calls: list[tuple[str, int]] = []
        self.cot_queries: list = []

    def get_financial_positioning(self, market: str, *, weeks: int = 6) -> CftcFinancialPositioning:
        self.tff_calls.append((market, weeks))
        return self.positioning or tff_positioning(market)

    def list_reports(self, query) -> list[CftcCotReport]:
        self.cot_queries.append(query)
        if self.reports is not None:
            return self.reports
        latest = date(2026, 12, 1)
        return [
            cot_report((latest - timedelta(days=7 * index)).isoformat(), 200_000 - 4_000 * index, 40_000)
            for index in range(6)
        ]


def perp(name: str, *, dex: str = "", mark: float = 180.0, prev: float | None = 175.0,
         funding: float | None = 0.00001, open_interest: float | None = 1_000_000.0,
         volume: float | None = 5e8) -> HyperliquidAsset:
    return HyperliquidAsset(
        name=name, dex=dex, mark_price=mark, oracle_price=mark, mid_price=mark, prev_day_price=prev,
        funding_rate=funding, open_interest=open_interest, day_notional_volume_usd=volume, premium=0.0,
        max_leverage=10,
    )


class FakeHyperliquid:
    def __init__(self, *, assets: dict[str, HyperliquidAsset] | None = None) -> None:
        self.assets = assets or {}
        self.funding_calls: list[tuple[str, ...]] = []
        self.asset_calls: list[str] = []

    def get_predicted_fundings(self, coins=("BTC", "ETH", "SOL")) -> list[FundingComparison]:
        self.funding_calls.append(tuple(coins))
        return [
            FundingComparison(
                coin=coin,
                venues=(
                    VenueFunding(venue="HlPerp", funding_rate=0.00001, interval_hours=1, next_funding_time=0),
                    VenueFunding(venue="BinPerp", funding_rate=0.00016, interval_hours=8, next_funding_time=0),
                ),
            )
            for coin in coins
        ]

    def get_asset(self, name: str) -> HyperliquidAsset:
        self.asset_calls.append(name)
        if name in self.assets:
            return self.assets[name]
        if name in {"NVDA", "GOLD"}:
            return perp(f"xyz:{name}", dex="xyz")
        return perp(name, mark=100_000.0, prev=98_000.0)


class FakeDefiLlama:
    def __init__(self, *, supply: StablecoinSupply | None = None, tvl: tuple[Observation, ...] | None = None) -> None:
        self.supply = supply
        self.tvl = tvl
        self.chains: list[str | None] = []

    def get_stablecoin_supply(self) -> StablecoinSupply:
        return self.supply or StablecoinSupply(
            observations=ramp(300e9, 310e9),
            top_assets=(
                StablecoinAsset("USDT", "Tether", "peggedUSD", 190e9, 1e8, 1.5e9, 4e9),
                StablecoinAsset("USDC", "USD Coin", "peggedUSD", 75e9, None, None, None),
                StablecoinAsset("DAI", "Dai", "peggedUSD", 5e9, 0.0, 0.0, 0.0),
            ),
        )

    def get_chain_tvl(self, chain: str | None = None) -> ChainTvl:
        self.chains.append(chain)
        return ChainTvl(chain=chain or "all", observations=self.tvl or ramp(100e9, 90e9))


def gpu_quote(model: str, venue: str, median: float, n: int, **overrides) -> GpuSpotQuote:
    params = dict(p25=None, p75=None, low=None, high=None, as_of="2026-12-09T10:00:00Z", n_available=None,
                  note="verified hosts only" if venue == "vast.ai" else "provider list price")
    if venue == "vast.ai":
        params.update(p25=median * 0.9, p75=median * 1.1)
    else:
        params.update(low=median * 0.8, high=median * 1.3, n_available=2)
    params.update(overrides)
    return GpuSpotQuote(model=model, venue=venue, median=median, n=n, **params)


class FakeGpu:
    def __init__(self, snapshot: GpuSpotSnapshot | None = None) -> None:
        self.snapshot = snapshot
        self.calls: list[tuple[str, ...]] = []

    def get_spot_prices(self, models=DEFAULT_MODELS) -> GpuSpotSnapshot:
        self.calls.append(tuple(models))
        return self.snapshot or GpuSpotSnapshot(
            as_of="2026-12-09T10:00:00Z",
            quotes=(
                gpu_quote("H100", "vast.ai", 1.87, 16),
                gpu_quote("H100", "akash", 1.40, 6),
                gpu_quote("A100", "vast.ai", 0.85, 40),
                gpu_quote("RTX 4090", "vast.ai", 0.34, 120),
            ),
            errors=(("akash A100", "no listings"),),
        )


def china_snapshot(**overrides) -> ChinaMacroSnapshot:
    params = dict(
        bond_yields=ChinaBondYields(ten_year=ramp(1.70, 1.5454), one_year=constant(1.20)),
        fixing=CnyFixing(observations=ramp(7.0900, 7.08123)),
        cnh_spread=CnhCnySpread(as_of="2026-12-09", usd_cnh=7.2650, usd_cny=7.2600),
        futures=(
            ChinaFuturesQuote(code="I0", name="Iron ore", unit="CNY/t", last=800.0, open=795.0, high=805.0,
                              low=790.0, prev_settle=790.0, open_interest=500_000.0, volume=250_000.0,
                              date="2026-12-09", time="15:00:00"),
            ChinaFuturesQuote(code="RB0", name="Rebar", unit="CNY/t", last=3100.0, open=3110.0, high=3120.0,
                              low=3090.0, prev_settle=None, open_interest=None, volume=None,
                              date="2026-12-09", time="15:00:00"),
        ),
        margin=ChinaMarginBalance(observations=ramp(1.80e12, 1.90e12, end=date.fromisoformat(YESTERDAY)),
                                  share_of_float_pct=2.41, net_buy_cny=5.2e9),
        stock_connect=StockConnectFlow(northbound_net_cny=None, southbound_net_cny=3.2e9),
        errors={},
    )
    params.update(overrides)
    return ChinaMacroSnapshot(**params)


class FakeChina:
    def __init__(self, snapshot: ChinaMacroSnapshot | None = None) -> None:
        self.snapshot = snapshot

    def get_snapshot(self) -> ChinaMacroSnapshot:
        return self.snapshot or china_snapshot()


def short_rows(ratios: list[float], *, symbol: str = "NVDA") -> list[FinraShortVolume]:
    """Newest first, one row per calendar day ending yesterday."""
    end = date.fromisoformat(YESTERDAY)
    return [
        FinraShortVolume(symbol=symbol, date=(end - timedelta(days=index)).isoformat(),
                         short_volume=ratio * 1e6, short_exempt_volume=1e4, total_volume=100e6, markets="B,Q,N")
        for index, ratio in enumerate(ratios)
    ]


class FakeFinra:
    def __init__(self, rows: list[FinraShortVolume] | None = None) -> None:
        self.rows = rows
        self.calls: list[tuple[str, int]] = []

    def get_short_volume_history(self, ticker: str, *, days: int = 5) -> list[FinraShortVolume]:
        self.calls.append((ticker, days))
        return self.rows if self.rows is not None else short_rows([60.0, 55.0, 52.0, 51.0, 50.0], symbol=ticker)


def form4_trade(code: str, shares: float, price: float, *, filed: str = "2026-12-01",
                planned: bool = False) -> EdgarForm4Trade:
    return EdgarForm4Trade(
        filing_date=filed, transaction_date=filed, owner_name="Jane Insider", owner_role="Director",
        security_title="Common Stock", code=code, acquired_or_disposed="A" if code == "P" else "D",
        shares=shares, price=price, shares_owned_after=1_000_000.0, is_10b5_1=planned,
        accession_number="0001-26-000001",
    )


class FakeEdgar:
    def __init__(self, trades: tuple[EdgarForm4Trade, ...] | None = None) -> None:
        self.trades = trades
        self.calls: list[tuple[str, int]] = []

    def get_form4_trades(self, ticker: str, *, limit: int = 10) -> EdgarForm4Summary:
        self.calls.append((ticker, limit))
        trades = self.trades if self.trades is not None else (
            form4_trade("S", 10_000, 180.0, filed="2026-12-01", planned=True),
            form4_trade("S", 5_000, 200.0, filed="2026-11-20"),
            form4_trade("P", 1_000, 150.0, filed="2026-11-10"),
        )
        return EdgarForm4Summary(ticker=ticker.upper(), company_name="Test Corp", cik="0000000001",
                                 trades=trades, filings_parsed=limit)


def poly_market(market_id: str, slug: str, probability: float | None, volume: float | None, *,
                closed: bool = False, token: str | None = "auto", question: str | None = None,
                end_date: str | None = "2027-12-31T00:00:00Z") -> PolymarketMarket:
    outcomes = []
    if probability is not None:
        token_id = f"tok-{market_id}" if token == "auto" else token
        outcomes = [OutcomeQuote("Yes", probability, token_id), OutcomeQuote("No", 1.0 - probability, None)]
    return PolymarketMarket(
        id=market_id, slug=slug, question=question if question is not None else f"Will {slug} happen?",
        condition_id=f"cond-{market_id}", active=not closed, closed=closed, accepting_orders=not closed,
        start_date="2026-01-01T00:00:00Z", end_date=end_date, volume=volume, volume_24hr=1_000.0,
        liquidity=10_000.0, best_bid=None, best_ask=None, last_trade_price=probability, outcomes=outcomes,
    )


def poly_event(*markets: PolymarketMarket, slug: str | None = None) -> PolymarketEvent:
    first = markets[0] if markets else None
    return PolymarketEvent(
        id=f"ev-{first.id}" if first else "ev-empty", slug=slug or (first.slug if first else "empty"),
        title=f"Event {first.slug}" if first else "Empty event", description="", active=True, closed=False,
        start_date=None, end_date=None, liquidity=None, volume=None, volume_24hr=None, open_interest=None,
        markets=list(markets),
    )


def price_history(token: str, start: float, stop: float, *, end: date = TODAY) -> PolymarketPriceHistory:
    return PolymarketPriceHistory(
        token_id=token, interval="max",
        points=tuple(PolymarketPricePoint(timestamp=index, date=row.date, price=row.value)
                     for index, row in enumerate(ramp(start, stop, end=end))),
    )


class FakePolymarket:
    def __init__(self, events: list[PolymarketEvent] | None = None, *, history_fails: bool = False,
                 histories: dict[str, PolymarketPriceHistory] | None = None) -> None:
        self.events = events if events is not None else [
            poly_event(poly_market("101", "live-question", 0.32, 500_000.0))
        ]
        self.history_fails = history_fails
        self.histories = histories or {}
        self.searches: list[tuple[str, int]] = []
        self.history_calls: list[str] = []

    def search_events(self, query: str, *, limit: int = 8) -> list[PolymarketEvent]:
        self.searches.append((query, limit))
        return self.events

    def get_price_history(self, token: str) -> PolymarketPriceHistory:
        self.history_calls.append(token)
        if self.history_fails:
            raise Boom("clob down")
        return self.histories.get(token) or price_history(token, 0.20, 0.32)


def kalshi_market(ticker: str, bid: float | None, ask: float | None, volume: float | None, *,
                  last: float | None = None, title: str = "Fed funds upper bound above 3.50%?",
                  event: str = "KXFED-27JAN", close: str | None = None, strike: float | None = None,
                  sub: str = "") -> KalshiMarket:
    return KalshiMarket(
        ticker=ticker, event_ticker=event, status="active", market_type="binary", title=title,
        subtitle="", yes_sub_title=sub, no_sub_title="", yes_bid=bid, yes_ask=ask, no_bid=None, no_ask=None,
        last_price=last, volume=volume, volume_24h=None, open_interest=None, liquidity=None,
        strike_type=None, floor_strike=strike, open_time=None, close_time=close, expiration_time=None,
        rules_primary=None, rules_secondary=None,
    )


def fed_meeting(event: str, close: str, strikes: dict[float, tuple[float, float]]) -> list[KalshiMarket]:
    """One FOMC meeting: ``{strike: (yes probability, volume)}`` → its ladder of "Above X%" markets."""
    return [
        kalshi_market(f"{event}-T{strike:.2f}", probability - 0.01, probability + 0.01, volume, event=event,
                      close=close, strike=strike, sub=f"Above {strike:.2f}%",
                      title=f"Fed funds upper bound above {strike:.2f}% after the {event[-5:]} meeting?")
        for strike, (probability, volume) in strikes.items()
    ]


def fed_series() -> list[KalshiMarket]:
    """Three meetings in the order Kalshi lists them: farthest first, the most volume a year out."""
    return [
        *fed_meeting("KXFED-27DEC", "2027-12-08T18:55:00Z", {3.00: (0.80, 400_000.0), 3.50: (0.45, 900_000.0)}),
        *fed_meeting("KXFED-27MAR", "2027-03-17T17:55:00Z", {4.00: (0.90, 30_000.0), 4.25: (0.55, 60_000.0)}),
        *fed_meeting("KXFED-27JAN", "2027-01-27T18:55:00Z", {
            3.75: (0.985, 50_000.0), 4.00: (0.98, 70_000.0), 4.25: (0.70, 9_000.0), 4.50: (0.04, 300.0),
            4.75: (0.015, 100.0),
        }),
    ]


class FakeKalshi:
    def __init__(self, markets: list[KalshiMarket] | None = None, *, history_fails: bool = False) -> None:
        self.markets = markets if markets is not None else [
            kalshi_market("KXFED-27JAN-T3.25", 0.20, 0.24, 9_000.0),
            kalshi_market("KXFED-27JAN-T3.50", 0.60, 0.64, 25_000.0),
            kalshi_market("KXFED-27JAN-T4.00", 0.0, 1.0, 90_000.0),  # no real quote
        ]
        self.history_fails = history_fails
        self.queries: list = []
        self.candle_calls: list[tuple[str, str]] = []

    def list_all_markets(self, query) -> list[KalshiMarket]:
        self.queries.append(query)
        return [market for market in self.markets
                if query.event_ticker is None or market.event_ticker == query.event_ticker]

    def get_candlesticks(self, ticker: str, *, series_ticker: str) -> KalshiPriceHistory:
        self.candle_calls.append((ticker, series_ticker))
        if self.history_fails:
            raise Boom("candles down")
        rows = ramp(0.70, 0.62, end=date.fromisoformat(YESTERDAY))
        return KalshiPriceHistory(
            ticker=ticker, series_ticker=series_ticker, period_minutes=1440,
            candles=tuple(
                KalshiCandle(end_ts=index, date=row.date, probability=row.value, close=row.value,
                             yes_bid=None, yes_ask=None, volume=10.0, open_interest=100.0)
                for index, row in enumerate(rows)
            ),
        )


class FakeFearGreed:
    def __init__(self, snapshot: FearGreedSnapshot | None = None) -> None:
        self.snapshot = snapshot

    def get_index(self) -> FearGreedSnapshot:
        return self.snapshot or fear_greed(62.0)


def fear_greed(score: float, *, week: float | None = 55.0, month: float | None = 40.0,
               timestamp: object = "2026-12-08T23:59:00+00:00", rating: str = "greed") -> FearGreedSnapshot:
    return FearGreedSnapshot(score=score, rating=rating, timestamp=timestamp, previous_close=60.0,
                             one_week_ago=week, one_month_ago=month, one_year_ago=30.0)


def offline_sources(today: date | None = TODAY, **overrides) -> SignalSources:
    """A ``SignalSources`` whose every provider is a stub — nothing can reach the network."""
    providers = dict(
        fred=FakeFred(),
        cboe=FakeCboe(),
        nyfed=FakeNyFed(),
        fiscal=FakeFiscal(),
        hyperliquid=FakeHyperliquid(),
        defillama=FakeDefiLlama(),
        gpu=FakeGpu(),
        china=FakeChina(),
        finra=FakeFinra(),
        edgar=FakeEdgar(),
        fed_funds=FakeFedFunds(),
        cftc=FakeCftc(),
        polymarket=FakePolymarket(),
        kalshi=FakeKalshi(),
        fear_greed=FakeFearGreed(),
        yahoo_client=FakeYahooClient(default=[100.0 + index for index in range(40)]),
        **v2_providers(),
    )
    providers.update(overrides)
    return SignalSources(today=today, **providers)


def only_card(output: SignalOutput) -> SignalCard:
    assert len(output.cards) == 1, [card.id for card in output.cards]
    return output.cards[0]


def by_id(output: SignalOutput) -> dict[str, SignalCard]:
    return {card.id: card for card in output.cards}


# ── SignalSources ────────────────────────────────────────────────


class SignalSourcesTests(unittest.TestCase):
    def test_nothing_is_built_until_it_is_asked_for(self) -> None:
        built: list[str] = []
        factories = {name: (lambda name=name: built.append(name) or object()) for name in signals._PROVIDER_FACTORIES}
        with mock.patch.dict(signals._PROVIDER_FACTORIES, factories):
            sources = SignalSources(today=TODAY)
            self.assertEqual(built, [])
            first = sources.fred
            self.assertEqual(built, ["fred"])
            self.assertIs(sources.fred, first)  # built once, then shared
            self.assertEqual(built, ["fred"])
            sources.cboe
            self.assertEqual(built, ["fred", "cboe"])

    def test_injected_provider_is_used_as_is(self) -> None:
        fake = FakeFred()
        with mock.patch.dict(signals._PROVIDER_FACTORIES, {"fred": mock.Mock(side_effect=AssertionError)}):
            sources = SignalSources(fred=fake)
            self.assertIs(sources.fred, fake)

    def test_unknown_provider_name_is_a_type_error(self) -> None:
        with self.assertRaises(TypeError) as caught:
            SignalSources(fredd=object(), bogus=object())
        self.assertIn("bogus", str(caught.exception))
        self.assertIn("fredd", str(caught.exception))

    def test_unknown_attribute_is_an_attribute_error(self) -> None:
        sources = SignalSources()
        with self.assertRaises(AttributeError):
            sources.not_a_provider
        self.assertFalse(hasattr(sources, "bloomberg"))

    def test_every_documented_provider_slot_exists(self) -> None:
        self.assertEqual(
            set(signals._PROVIDER_FACTORIES),
            {"fred", "cboe", "nyfed", "fiscal", "hyperliquid", "defillama", "gpu", "china", "finra", "edgar",
             "fed_funds", "cftc", "polymarket", "kalshi", "fear_greed",
             # v2.0: real-world prices
             "openrouter", "gpu_cloud", "crypto_oi", "defi_yields", "btc_mining", "sge_gold", "china_futures",
             "real_assets", "zillow", "forecast_crowd"},
        )

    def test_default_yahoo_client_is_the_stdlib_client(self) -> None:
        sources = SignalSources()
        self.assertIsInstance(sources.yahoo_client, UrllibJsonClient)
        self.assertIs(sources.yahoo_client, sources.yahoo_client)

    def test_current_date_is_pinned_by_today(self) -> None:
        self.assertEqual(SignalSources(today=TODAY).current_date(), TODAY)
        self.assertIsInstance(SignalSources().current_date(), date)
        self.assertIsNone(SignalSources().today)

    def test_yahoo_is_fetched_once_per_symbol_and_range(self) -> None:
        client = FakeYahooClient({"GC=F": [4000.0, 4010.0], "SI=F": [50.0, 51.0]})
        sources = SignalSources(today=TODAY, yahoo_client=client)
        first = sources.yahoo("GC=F")
        self.assertIs(sources.yahoo("GC=F"), first)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0], ("GC=F", {"range": "3mo", "interval": "1d"}))
        sources.yahoo("SI=F")
        sources.yahoo("GC=F", range_="1y")
        self.assertEqual([call[0] for call in client.calls], ["GC=F", "SI=F", "GC=F"])
        self.assertEqual(client.calls[2][1]["range"], "1y")
        self.assertEqual(first.observations[-1], Observation(TODAY.isoformat(), 4010.0))

    def test_yahoo_failure_is_not_cached(self) -> None:
        client = FakeYahooClient()
        sources = SignalSources(today=TODAY, yahoo_client=client)
        for _ in range(2):
            with self.assertRaises(Boom):
                sources.yahoo("NOPE")
        self.assertEqual(len(client.calls), 2)

    def test_signal_output_add_ignores_none(self) -> None:
        output = SignalOutput()
        output.add(None)
        self.assertEqual(output.cards, [])
        self.assertEqual(output.series, {})
        self.assertEqual(output.notes, [])
        self.assertIsNot(SignalOutput().cards, output.cards)

    def test_every_exported_factory_is_callable(self) -> None:
        for name in signals.__all__:
            with self.subTest(name=name):
                self.assertTrue(hasattr(signals, name))
        factories = [name for name in signals.__all__ if name.endswith("_signal")]
        self.assertGreaterEqual(len(factories), 22)


# ── FRED & Yahoo ─────────────────────────────────────────────────


class FredSignalTests(unittest.TestCase):
    def test_card_and_series_key(self) -> None:
        fred = FakeFred({"T10Y2Y": fred_series("T10Y2Y", ramp(0.74, 0.18), unit="pp", title="10Y minus 2Y")})
        output = signals.fred_signal("T10Y2Y")(offline_sources(fred=fred))
        card = only_card(output)
        self.assertEqual(fred.calls, ["T10Y2Y"])
        self.assertEqual(card.id, "fred_t10y2y")
        self.assertEqual(card.source, "FRED T10Y2Y")
        self.assertEqual(card.title, "10Y minus 2Y")
        self.assertEqual(card.unit, "pp")
        self.assertAlmostEqual(card.latest, 0.18)
        self.assertEqual(card.as_of, TODAY.isoformat())
        self.assertEqual(card.direction, FALLING)
        self.assertEqual(card.context, "note for T10Y2Y")
        self.assertEqual(list(output.series), ["fred:T10Y2Y"])
        self.assertEqual(len(output.series["fred:T10Y2Y"]), 40)

    def test_card_false_fetches_only_the_input_series(self) -> None:
        output = signals.fred_signal("BAMLH0A0HYM2", card=False)(offline_sources())
        self.assertEqual(output.cards, [])
        self.assertIn("fred:BAMLH0A0HYM2", output.series)

    def test_walcl_is_scaled_from_millions_to_dollars(self) -> None:
        weekly = daily([6_650_000.0, 6_680_000.0, 6_700_000.0], step=7)
        fred = FakeFred({"WALCL": fred_series("WALCL", weekly, unit="USD mn", frequency="weekly")})
        output = signals.fred_signal("WALCL")(offline_sources(fred=fred))
        card = only_card(output)
        self.assertEqual(card.unit, "USD")
        self.assertAlmostEqual(card.latest, 6.7e12)
        self.assertAlmostEqual(card.delta_7d, 20e9)
        self.assertIn("$6.70T", card.summary_line)
        self.assertAlmostEqual(output.series["fred:WALCL"][0].value, 6.65e12)
        self.assertEqual(card.max_age_days, 13)

    def test_staleness_budget_follows_the_series_frequency(self) -> None:
        monthly = (Observation("2026-09-01", 0.10), Observation("2026-10-01", 0.20), Observation("2026-11-01", 0.33))
        fred = FakeFred({
            "SAHMREALTIME": fred_series("SAHMREALTIME", monthly, unit="pp", frequency="monthly"),
            "DGS2": fred_series("DGS2", monthly, frequency="daily"),
        })
        sources = offline_sources(fred=fred)
        sahm = only_card(signals.fred_signal("SAHMREALTIME")(sources))
        dgs2 = only_card(signals.fred_signal("DGS2")(sources))
        self.assertFalse(sahm.stale)
        self.assertEqual(sahm.max_age_days, 75)
        self.assertTrue(dgs2.stale)
        self.assertTrue(dgs2.summary_line.startswith("[STALE]"))

    def test_empty_series_gives_no_card_but_keeps_the_key(self) -> None:
        fred = FakeFred({"NFCI": fred_series("NFCI", ())})
        output = signals.fred_signal("NFCI")(offline_sources(fred=fred))
        self.assertEqual(output.cards, [])
        self.assertEqual(output.series["fred:NFCI"], ())

    def test_provider_error_propagates(self) -> None:
        with self.assertRaises(Boom):
            signals.fred_signal("DGS10")(offline_sources(fred=FakeFred(fail=("DGS10",))))


class YahooSignalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = FakeYahooClient({
            "NVDA": [100.0 + index for index in range(40)],
            "GC=F": [4000.0] * 40,
            "^GSPC": [7000.0] * 40,
            "BTC-USD": [100_000.0] * 40,
            "EMPTY": [],
        })
        self.sources = offline_sources(yahoo_client=self.client)

    def test_price_card(self) -> None:
        output = signals.yahoo_signal("NVDA", "NVIDIA share price", note="AI bellwether")(self.sources)
        card = only_card(output)
        self.assertEqual(card.id, "yahoo_nvda")
        self.assertEqual(card.source, "Yahoo NVDA")
        self.assertEqual(card.title, "NVIDIA share price")
        self.assertEqual(card.unit, "USD")
        self.assertEqual(card.latest, 139.0)
        self.assertEqual(card.delta_7d, 7.0)
        self.assertEqual(card.delta_30d, 30.0)
        self.assertEqual(card.direction, RISING)
        self.assertEqual(card.context, "7d +5.3%; 30d +27.5%; AI bellwether")
        self.assertEqual(card.as_of, TODAY.isoformat())
        self.assertEqual(card.max_age_days, 4)
        self.assertIn("$139.0", card.summary_line)

    def test_series_is_stored_under_the_symbol(self) -> None:
        output = signals.yahoo_signal("GC=F", "Gold")(self.sources)
        self.assertEqual(list(output.series), ["yahoo:GC=F"])
        self.assertEqual(output.series["yahoo:GC=F"][-1], Observation(TODAY.isoformat(), 4000.0))

    def test_card_ids_are_cleaned(self) -> None:
        expected = {"GC=F": "yahoo_gcf", "^GSPC": "yahoo_gspc", "BTC-USD": "yahoo_btc_usd"}
        for symbol, card_id in expected.items():
            with self.subTest(symbol=symbol):
                self.assertEqual(only_card(signals.yahoo_signal(symbol, symbol)(self.sources)).id, card_id)

    def test_unit_override(self) -> None:
        card = only_card(signals.yahoo_signal("^GSPC", "S&P 500 index", unit="pts")(self.sources))
        self.assertEqual(card.unit, "pts")
        self.assertIn("7,000 pts", card.summary_line)
        self.assertEqual(card.direction, FLAT)

    def test_card_false_is_an_input_only(self) -> None:
        output = signals.yahoo_signal("GC=F", "GC=F", card=False)(self.sources)
        self.assertEqual(output.cards, [])
        self.assertEqual(len(output.series["yahoo:GC=F"]), 40)

    def test_two_signals_on_one_symbol_share_one_download(self) -> None:
        signals.yahoo_signal("GC=F", "Gold")(self.sources)
        signals.yahoo_signal("GC=F", "GC=F", card=False)(self.sources)
        self.assertEqual([call[0] for call in self.client.calls], ["GC=F"])

    def test_stale_price_is_flagged(self) -> None:
        client = FakeYahooClient({"ITA": [200.0] * 10}, end=TODAY - timedelta(days=9))
        card = only_card(signals.yahoo_signal("ITA", "Defense ETF")(offline_sources(yahoo_client=client)))
        self.assertTrue(card.stale)

    def test_missing_symbol_propagates(self) -> None:
        with self.assertRaises(Boom):
            signals.yahoo_signal("NOPE", "Nope")(self.sources)


# ── CBOE ─────────────────────────────────────────────────────────


class CboeSignalTests(unittest.TestCase):
    def test_vix3m_is_always_loaded_for_the_term_structure(self) -> None:
        cboe = FakeCboe()
        output = signals.cboe_volatility_signal(indexes=("VIX",))(offline_sources(cboe=cboe))
        self.assertEqual(cboe.calls, ["VIX", "VIX3M"])
        self.assertEqual([card.id for card in output.cards], ["cboe_vix"])
        self.assertEqual(set(output.series), {"cboe:VIX", "cboe:VIX3M"})
        self.assertEqual(output.notes, [])

    def test_vix_is_loaded_even_when_not_requested(self) -> None:
        cboe = FakeCboe()
        output = signals.cboe_volatility_signal(indexes=("SKEW",))(offline_sources(cboe=cboe))
        self.assertEqual(cboe.calls, ["SKEW", "VIX", "VIX3M"])
        self.assertEqual([card.id for card in output.cards], ["cboe_skew"])
        self.assertIn("cboe:VIX", output.series)

    def test_default_indexes(self) -> None:
        cboe = FakeCboe()
        output = signals.cboe_volatility_signal()(offline_sources(cboe=cboe))
        cards = by_id(output)
        self.assertEqual(list(cards), ["cboe_vix", "cboe_skew", "cboe_vvix"])
        self.assertEqual(cboe.calls, ["VIX", "SKEW", "VVIX", "VIX3M"])
        vix = cards["cboe_vix"]
        self.assertEqual((vix.source, vix.title, vix.unit, vix.latest), ("CBOE", "VIX", "pts", 18.0))
        self.assertEqual(vix.direction, FLAT)
        self.assertIn("complacent", vix.context)
        self.assertEqual(cards["cboe_skew"].direction, RISING)
        self.assertIn("tail-risk", cards["cboe_skew"].context)

    def test_one_failing_index_becomes_a_note(self) -> None:
        output = signals.cboe_volatility_signal()(offline_sources(cboe=FakeCboe(fail=("SKEW",))))
        self.assertEqual([card.id for card in output.cards], ["cboe_vix", "cboe_vvix"])
        self.assertEqual(output.notes, ["CBOE SKEW unavailable: Boom: SKEW down"])
        self.assertNotIn("cboe:SKEW", output.series)

    def test_vix3m_failure_keeps_the_cards(self) -> None:
        output = signals.cboe_volatility_signal(indexes=("VIX",))(offline_sources(cboe=FakeCboe(fail=("VIX3M",))))
        self.assertEqual([card.id for card in output.cards], ["cboe_vix"])
        self.assertEqual(list(output.series), ["cboe:VIX"])
        self.assertEqual(len(output.notes), 1)

    def test_everything_failing_raises(self) -> None:
        cboe = FakeCboe(fail=("VIX", "VIX3M", "SKEW", "VVIX"))
        with self.assertRaises(RuntimeError) as caught:
            signals.cboe_volatility_signal()(offline_sources(cboe=cboe))
        self.assertIn("CBOE VIX unavailable", str(caught.exception))
        self.assertIn("CBOE VIX3M unavailable", str(caught.exception))

    def test_yahoo_fallback_is_named_as_the_source(self) -> None:
        output = signals.cboe_volatility_signal(indexes=("VIX",))(offline_sources(cboe=FakeCboe(source="yahoo")))
        self.assertEqual(only_card(output).source, "Yahoo (CBOE fallback)")

    def test_series_is_capped_at_400_rows(self) -> None:
        cboe = FakeCboe(levels={"VIX": constant(18.0, days=500), "VIX3M": constant(20.0, days=10)})
        output = signals.cboe_volatility_signal(indexes=("VIX",))(offline_sources(cboe=cboe))
        self.assertEqual(len(output.series["cboe:VIX"]), 400)
        self.assertEqual(output.series["cboe:VIX"][-1].date, TODAY.isoformat())

    def test_put_call_card(self) -> None:
        card = only_card(signals.cboe_put_call_signal()(offline_sources()))
        self.assertEqual(card.id, "cboe_equity_put_call")
        self.assertEqual((card.latest, card.unit, card.as_of), (0.62, "x", YESTERDAY))
        self.assertEqual(card.direction, UNKNOWN)
        self.assertTrue(card.context.startswith("total 0.95; index 1.10; equity P/C"))
        self.assertIn("0.620x", card.summary_line)
        self.assertIn("trend n/a", card.summary_line)

    def test_put_call_without_total_or_index(self) -> None:
        ratios = CboePutCallRatios(date=YESTERDAY, total=None, index=None, equity=0.9, etp=None, vix=None, spx=None)
        card = only_card(signals.cboe_put_call_signal()(offline_sources(cboe=FakeCboe(put_call=ratios))))
        self.assertTrue(card.context.startswith("equity P/C"))

    def test_vx_futures_contango(self) -> None:
        card = only_card(signals.cboe_vx_futures_signal()(offline_sources()))
        self.assertEqual(card.id, "cboe_vx_m1_m2")
        self.assertAlmostEqual(card.latest, 5.0)
        self.assertEqual(card.unit, "%")
        self.assertEqual(card.as_of, YESTERDAY)
        self.assertTrue(
            card.context.startswith("contango: M1 VX/Z6 20.00 (exp 2026-12-16) vs M2 VX/F7 21.00")
        )

    def test_vx_futures_backwardation(self) -> None:
        cboe = FakeCboe(vx=vx_curve(25.0, 22.0, 21.0))
        card = only_card(signals.cboe_vx_futures_signal()(offline_sources(cboe=cboe)))
        self.assertAlmostEqual(card.latest, -12.0)
        self.assertTrue(card.context.startswith("backwardation"))

    def test_vx_futures_needs_two_contracts(self) -> None:
        with self.assertRaises(RuntimeError):
            signals.cboe_vx_futures_signal()(offline_sources(cboe=FakeCboe(vx=vx_curve(20.0))))


# ── NY Fed, Treasury, Fed path ───────────────────────────────────


class NyFedAndTreasurySignalTests(unittest.TestCase):
    def test_all_four_liquidity_cards(self) -> None:
        output = signals.nyfed_liquidity_signal()(offline_sources())
        cards = by_id(output)
        self.assertEqual(list(cards), ["nyfed_on_rrp", "nyfed_srf", "nyfed_effr", "nyfed_sofr"])
        self.assertEqual(output.notes, [])
        rrp = cards["nyfed_on_rrp"]
        self.assertEqual((rrp.unit, rrp.latest, rrp.direction), ("USD", 2.0e9, FALLING))
        self.assertTrue(rrp.context.startswith("award rate 3.50%; 12 counterparties;"))
        self.assertIn("$2.0B", rrp.summary_line)
        self.assertIn("45d peak $6.0B", cards["nyfed_srf"].context)
        effr = cards["nyfed_effr"]
        self.assertEqual((effr.latest, effr.as_of), (3.63, YESTERDAY))
        self.assertEqual(effr.context, "target range 3.50-3.75%; volume $95B")
        sofr = cards["nyfed_sofr"]
        self.assertAlmostEqual(sofr.latest, 3.66)
        self.assertTrue(sofr.context.startswith("SOFR-EFFR +3bp; 99th pct 3.75%; volume $2,900B;"))
        self.assertIsNotNone(sofr.delta_7d)

    def test_series_for_the_derived_cards(self) -> None:
        output = signals.nyfed_liquidity_signal()(offline_sources())
        self.assertEqual(set(output.series), {"nyfed:rrp", "nyfed:effr"})
        self.assertEqual(len(output.series["nyfed:rrp"]), 40)
        self.assertEqual(output.series["nyfed:effr"], (Observation(YESTERDAY, 3.63),))

    def test_one_failing_sub_fetch_is_a_note(self) -> None:
        output = signals.nyfed_liquidity_signal()(offline_sources(nyfed=FakeNyFed(fail=("rrp",))))
        self.assertEqual([card.id for card in output.cards], ["nyfed_srf", "nyfed_effr", "nyfed_sofr"])
        self.assertEqual(output.notes, ["ON RRP unavailable: Boom: rrp down"])
        self.assertNotIn("nyfed:rrp", output.series)

    def test_two_failing_sub_fetches_still_return_the_third(self) -> None:
        output = signals.nyfed_liquidity_signal()(offline_sources(nyfed=FakeNyFed(fail=("srf", "rates"))))
        self.assertEqual([card.id for card in output.cards], ["nyfed_on_rrp"])
        self.assertEqual(
            output.notes,
            ["SRF unavailable: Boom: srf down", "reference rates unavailable: Boom: rates down"],
        )

    def test_sofr_history_failure_keeps_effr(self) -> None:
        output = signals.nyfed_liquidity_signal()(offline_sources(nyfed=FakeNyFed(fail=("history",))))
        self.assertEqual([card.id for card in output.cards], ["nyfed_on_rrp", "nyfed_srf", "nyfed_effr"])
        self.assertEqual(output.notes, ["reference rates unavailable: Boom: history down"])

    def test_everything_failing_raises(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            signals.nyfed_liquidity_signal()(offline_sources(nyfed=FakeNyFed(fail=("rrp", "srf", "rates"))))
        self.assertIn("ON RRP unavailable", str(caught.exception))

    def test_missing_effr_drops_only_that_card(self) -> None:
        output = signals.nyfed_liquidity_signal()(offline_sources(nyfed=FakeNyFed(effr=None)))
        cards = by_id(output)
        self.assertNotIn("nyfed_effr", cards)
        self.assertNotIn("SOFR-EFFR", cards["nyfed_sofr"].context)
        self.assertNotIn("nyfed:effr", output.series)

    def test_tga_signal(self) -> None:
        output = signals.tga_signal()(offline_sources())
        card = only_card(output)
        self.assertEqual(card.id, "treasury_tga")
        self.assertEqual(card.source, "Treasury DTS")
        self.assertEqual(card.unit, "USD")
        self.assertAlmostEqual(card.latest, 886e9)
        self.assertEqual(card.as_of, YESTERDAY)
        self.assertEqual(card.direction, FALLING)
        self.assertIn("$886.0B", card.summary_line)
        self.assertEqual(len(output.series["treasury:tga"]), 40)

    def test_auction_signal(self) -> None:
        fiscal = FakeFiscal()
        card = only_card(signals.auction_signal("10Y")(offline_sources(fiscal=fiscal)))
        self.assertEqual(fiscal.terms, ["10Y"])
        self.assertEqual(card.id, "auction_10y")
        self.assertEqual(card.source, "TreasuryDirect")
        self.assertEqual(card.title, "10-Year Treasury auction bid-to-cover")
        self.assertEqual((card.latest, card.unit, card.as_of), (2.58, "x", "2026-11-24"))
        self.assertEqual(card.max_age_days, 50)
        self.assertFalse(card.stale)
        self.assertEqual(card.direction, UNKNOWN)
        self.assertEqual(
            card.context,
            "high yield 4.117%; vs prior auctions avg 2.50x; change vs previous +0.10; indirect 71%; "
            "dealers left with 10%",
        )

    def test_auction_reopening_and_single_auction(self) -> None:
        fiscal = FakeFiscal(auctions=(auction("2026-11-24", 2.3, reopening=True, indirect=None, dealer=None),))
        card = only_card(signals.auction_signal("2Y")(offline_sources(fiscal=fiscal)))
        self.assertEqual(card.id, "auction_2y")
        self.assertEqual(card.context, "high yield 4.117%; reopening")

    def test_old_auction_is_stale(self) -> None:
        fiscal = FakeFiscal(auctions=(auction("2026-09-01", 2.4),))
        self.assertTrue(only_card(signals.auction_signal("30Y")(offline_sources(fiscal=fiscal))).stale)


class FedPathSignalTests(unittest.TestCase):
    def test_cuts_priced_against_the_effr_anchor(self) -> None:
        fed_funds = FakeFedFunds(CUT_PATH)
        output = signals.fed_path_signal()(offline_sources(fed_funds=fed_funds))
        self.assertEqual(fed_funds.calls, [{"current_effr": 3.63, "today": TODAY}])
        self.assertEqual([card.id for card in output.cards],
                         ["fed_path_2027-03", "fed_path_2027-06", "fed_path_2027-12"])
        three, six, twelve = output.cards
        self.assertAlmostEqual(three.latest, 3.38)
        self.assertEqual(three.unit, "%")
        self.assertEqual(three.source, "Fed funds futures ZQH27.CBT")
        self.assertEqual(three.title, "Implied Fed funds rate, 2027-03")
        self.assertTrue(three.context.startswith("-25bp vs EFFR 3.63% = 1.0 cuts priced (25bp steps);"))
        self.assertTrue(six.context.startswith("-50bp vs EFFR 3.63% = 2.0 cuts priced"))
        self.assertTrue(twelve.context.startswith("-75bp vs EFFR 3.63% = 3.0 cuts priced"))

    def test_hikes_priced(self) -> None:
        output = signals.fed_path_signal()(offline_sources(fed_funds=FakeFedFunds(HIKE_PATH)))
        three, six, _twelve = output.cards
        self.assertTrue(three.context.startswith("+25bp vs EFFR 3.63% = 1.0 hikes priced"))
        self.assertTrue(six.context.startswith("+50bp vs EFFR 3.63% = 2.0 hikes priced"))
        self.assertNotIn("cuts priced", six.context)

    def test_small_gap_is_no_move(self) -> None:
        flat_path = [3.63, 3.62, 3.61, 3.60] + [3.58] * 10
        output = signals.fed_path_signal(horizons=(3,))(offline_sources(fed_funds=FakeFedFunds(flat_path)))
        self.assertIn("= no move priced", only_card(output).context)

    def test_changes_are_converted_from_basis_points(self) -> None:
        card = signals.fed_path_signal(horizons=(3,))(offline_sources()).cards[0]
        self.assertAlmostEqual(card.delta_7d, -0.05)
        self.assertAlmostEqual(card.delta_30d, -0.12)
        self.assertEqual(card.direction, FALLING)
        self.assertIn("7d -0.050pp", card.summary_line)

    def test_one_basis_point_is_flat(self) -> None:
        fed_funds = FakeFedFunds(delta_7d_bp=1.0, delta_30d_bp=None)
        card = signals.fed_path_signal(horizons=(6,))(offline_sources(fed_funds=fed_funds)).cards[0]
        self.assertEqual(card.direction, FLAT)
        self.assertIsNone(card.delta_30d)

    def test_works_without_the_ny_fed_anchor(self) -> None:
        fed_funds = FakeFedFunds(CUT_PATH)
        sources = offline_sources(fed_funds=fed_funds, nyfed=FakeNyFed(fail=("rates",)))
        output = signals.fed_path_signal()(sources)
        self.assertEqual(fed_funds.calls[0]["current_effr"], None)
        self.assertEqual(len(output.cards), 3)
        self.assertTrue(output.cards[0].context.startswith("-25bp vs front-month 3.63% = 1.0 cuts priced"))

    def test_missing_effr_row_also_falls_back(self) -> None:
        fed_funds = FakeFedFunds()
        signals.fed_path_signal()(offline_sources(fed_funds=fed_funds, nyfed=FakeNyFed(effr=None)))
        self.assertIsNone(fed_funds.calls[0]["current_effr"])

    def test_horizons_past_the_strip_do_not_duplicate_cards(self) -> None:
        output = signals.fed_path_signal()(offline_sources(fed_funds=FakeFedFunds([3.63, 3.55, 3.46, 3.38])))
        self.assertEqual([card.id for card in output.cards], ["fed_path_2027-03"])

    def test_strip_note(self) -> None:
        output = signals.fed_path_signal()(offline_sources())
        self.assertEqual(
            output.notes,
            ["Fed funds strip: 14 contracts 2026-12..2028-01; low 2.88% in 2027-12, high 3.63% in 2026-12."],
        )

    def test_stale_strip_is_flagged(self) -> None:
        fed_funds = FakeFedFunds(as_of="2026-11-27")
        card = signals.fed_path_signal(horizons=(3,))(offline_sources(fed_funds=fed_funds)).cards[0]
        self.assertTrue(card.stale)


# ── CFTC ─────────────────────────────────────────────────────────


class CftcSignalTests(unittest.TestCase):
    def test_tff_card_uses_the_readable_market_name(self) -> None:
        cftc = FakeCftc()
        card = only_card(signals.cftc_tff_signal("NQ")(offline_sources(cftc=cftc)))
        self.assertEqual(cftc.tff_calls, [("NQ", 6)])
        self.assertEqual(card.id, "cftc_tff_nq")
        self.assertEqual(card.source, "CFTC TFF")
        self.assertEqual(card.title, "E-mini Nasdaq-100 futures: leveraged funds net")
        self.assertEqual((card.latest, card.unit, card.as_of), (-30_000.0, "contracts", "2026-12-01"))
        self.assertIn("-30,000 contracts", card.summary_line)

    def test_weekly_change_is_the_7d_delta(self) -> None:
        card = only_card(signals.cftc_tff_signal("NQ")(offline_sources()))
        self.assertEqual(card.delta_7d, -5_000.0)  # the change CFTC publishes
        self.assertEqual(card.delta_30d, -8_000.0)  # latest net minus the report four weeks back
        self.assertEqual(card.direction, FALLING)
        self.assertIn("7d -5,000 contracts", card.summary_line)
        self.assertIn("30d -8,000 contracts", card.summary_line)

    def test_weekly_change_is_computed_when_not_published(self) -> None:
        cftc = FakeCftc(positioning=tff_positioning("ES", lev_change=None))
        card = only_card(signals.cftc_tff_signal("ES")(offline_sources(cftc=cftc)))
        self.assertEqual(card.delta_7d, -2_000.0)
        self.assertEqual(card.title, "E-mini S&P 500 futures: leveraged funds net")

    def test_deadband_scales_with_open_interest(self) -> None:
        cftc = FakeCftc(positioning=tff_positioning("NQ", lev_change=500))  # 0.2% of 300k OI = 600
        self.assertEqual(only_card(signals.cftc_tff_signal("NQ")(offline_sources(cftc=cftc))).direction, FLAT)
        cftc = FakeCftc(positioning=tff_positioning("NQ", lev_change=700))
        self.assertEqual(only_card(signals.cftc_tff_signal("NQ")(offline_sources(cftc=cftc))).direction, RISING)

    def test_context_and_staleness(self) -> None:
        card = only_card(signals.cftc_tff_signal("NQ")(offline_sources()))
        self.assertTrue(card.context.startswith("asset managers net +90,000 (1w +1,200); OI 300,000;"))
        self.assertEqual(card.max_age_days, 13)
        self.assertFalse(card.stale)
        late = only_card(signals.cftc_tff_signal("NQ")(offline_sources(today=date(2026, 12, 20))))
        self.assertTrue(late.stale)

    def test_unlisted_market_falls_back_to_the_contract_name(self) -> None:
        cftc = FakeCftc(positioning=tff_positioning("ZZ", contract_name="Mystery Contract"))
        card = only_card(signals.cftc_tff_signal("ZZ")(offline_sources(cftc=cftc)))
        self.assertEqual(card.title, "Mystery Contract futures: leveraged funds net")
        self.assertEqual(card.id, "cftc_tff_zz")

    def test_short_history_has_no_30d_change(self) -> None:
        cftc = FakeCftc(positioning=tff_positioning("NQ", weeks=3))
        card = only_card(signals.cftc_tff_signal("NQ")(offline_sources(cftc=cftc)))
        self.assertIsNone(card.delta_30d)
        self.assertEqual(card.delta_7d, -5_000.0)

    def test_cot_card(self) -> None:
        cftc = FakeCftc()
        card = only_card(signals.cftc_cot_signal("GOLD")(offline_sources(cftc=cftc)))
        query = cftc.cot_queries[0]
        self.assertEqual((query.commodity_name, query.limit), ("GOLD", 6))
        self.assertEqual(card.id, "cftc_cot_gold")
        self.assertEqual(card.source, "CFTC COT")
        self.assertEqual(card.title, "Gold managed money net")
        self.assertEqual(card.latest, 160_000.0)
        self.assertEqual(card.delta_7d, 4_000.0)
        self.assertEqual(card.delta_30d, 16_000.0)
        self.assertEqual(card.direction, RISING)  # 4,000 > 0.2% of 500k OI
        self.assertTrue(card.context.startswith("long 200,000 / short 40,000; OI 500,000;"))
        self.assertIn("160,000 contracts", card.summary_line)

    def test_cot_multi_word_commodity_id(self) -> None:
        card = only_card(signals.cftc_cot_signal("CRUDE OIL")(offline_sources()))
        self.assertEqual(card.id, "cftc_cot_crude_oil")
        self.assertEqual(card.title, "Crude Oil managed money net")

    def test_cot_single_report_has_no_trend(self) -> None:
        cftc = FakeCftc(reports=[cot_report("2026-12-01", 200_000, 40_000)])
        card = only_card(signals.cftc_cot_signal("GOLD")(offline_sources(cftc=cftc)))
        self.assertIsNone(card.delta_7d)
        self.assertIsNone(card.delta_30d)
        self.assertEqual(card.direction, UNKNOWN)

    def test_cot_without_reports_raises(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            signals.cftc_cot_signal("GOLD")(offline_sources(cftc=FakeCftc(reports=[])))
        self.assertIn("GOLD", str(caught.exception))


# ── crypto ───────────────────────────────────────────────────────


class CryptoSignalTests(unittest.TestCase):
    def test_funding_cards(self) -> None:
        hyperliquid = FakeHyperliquid()
        output = signals.hyperliquid_funding_signal(("BTC", "ETH"))(offline_sources(hyperliquid=hyperliquid))
        self.assertEqual(hyperliquid.funding_calls, [("BTC", "ETH")])
        self.assertEqual([card.id for card in output.cards], ["funding_btc", "funding_eth"])
        btc = output.cards[0]
        # 0.001%/h and 0.016%/8h = 8.76% and 17.52% annualized.
        self.assertAlmostEqual(btc.latest, 13.14)
        self.assertEqual(btc.unit, "% ann.")
        self.assertEqual(btc.title, "BTC perp funding, cross-venue average")
        self.assertEqual(btc.as_of, TODAY.isoformat())
        self.assertFalse(btc.stale)
        self.assertEqual(btc.direction, UNKNOWN)
        self.assertTrue(btc.context.startswith("HlPerp +8.8%, BinPerp +17.5%; positive = longs pay shorts"))

    def test_funding_default_coins(self) -> None:
        hyperliquid = FakeHyperliquid()
        output = signals.hyperliquid_funding_signal()(offline_sources(hyperliquid=hyperliquid))
        self.assertEqual(hyperliquid.funding_calls, [("BTC", "ETH", "SOL")])
        self.assertEqual(len(output.cards), 3)

    def test_stock_perp_card(self) -> None:
        hyperliquid = FakeHyperliquid()
        signal = signals.hyperliquid_perp_signal("NVDA", title="NVDA perpetual (24x7) mark price")
        card = only_card(signal(offline_sources(hyperliquid=hyperliquid)))
        self.assertEqual(hyperliquid.asset_calls, ["NVDA"])
        self.assertEqual(card.id, "hl_perp_nvda")
        self.assertEqual(card.title, "NVDA perpetual (24x7) mark price")
        self.assertEqual((card.latest, card.unit, card.as_of), (180.0, "USD", TODAY.isoformat()))
        self.assertEqual(
            card.context,
            "24h +2.9%; funding +8.8% ann.; OI $180.0M; 24h volume $500.0M; "
            "trades 24x7, prices weekend and overnight news before the cash market opens",
        )

    def test_crypto_perp_card_has_a_default_title_and_no_24x7_note(self) -> None:
        card = only_card(signals.hyperliquid_perp_signal("BTC")(offline_sources()))
        self.assertEqual(card.id, "hl_perp_btc")
        self.assertEqual(card.title, "BTC perpetual mark price")
        self.assertNotIn("24x7", card.context)
        self.assertIn("$100,000", card.summary_line)

    def test_perp_with_missing_fields(self) -> None:
        asset = perp("xyz:GOLD", dex="xyz", mark=4000.0, prev=None, funding=None, open_interest=None, volume=None)
        hyperliquid = FakeHyperliquid(assets={"GOLD": asset})
        card = only_card(signals.hyperliquid_perp_signal("GOLD")(offline_sources(hyperliquid=hyperliquid)))
        self.assertEqual(card.id, "hl_perp_gold")
        self.assertTrue(card.context.startswith("trades 24x7"))

    def test_stablecoin_supply_card(self) -> None:
        card = only_card(signals.stablecoin_signal()(offline_sources()))
        self.assertEqual(card.id, "stablecoin_supply")
        self.assertEqual(card.source, "DefiLlama")
        self.assertAlmostEqual(card.latest, 310e9)
        self.assertEqual(card.unit, "USD")
        self.assertEqual(card.direction, RISING)
        self.assertEqual(card.max_age_days, 3)
        self.assertTrue(card.context.startswith("30d +2.5%; USDT $190.0B (7d +$1.5B), USDC $75.0B;"))
        self.assertNotIn("DAI", card.context)  # only the two largest are listed

    def test_stablecoin_supply_moving_less_than_a_tenth_of_a_percent_is_flat(self) -> None:
        supply = StablecoinSupply(observations=daily([310.0e9] * 39 + [310.2e9]))
        card = only_card(signals.stablecoin_signal()(offline_sources(defillama=FakeDefiLlama(supply=supply))))
        self.assertAlmostEqual(card.delta_7d, 0.2e9)
        self.assertEqual(card.direction, FLAT)

    def test_tvl_all_chains(self) -> None:
        defillama = FakeDefiLlama()
        card = only_card(signals.defi_tvl_signal()(offline_sources(defillama=defillama)))
        self.assertEqual(defillama.chains, [None])
        self.assertEqual(card.id, "defi_tvl_all")
        self.assertEqual(card.title, "DeFi TVL (all chains)")
        self.assertEqual(card.direction, FALLING)
        self.assertTrue(card.context.startswith("7d -2.0%; 30d -7.9%;"))
        self.assertIn("$90.0B", card.summary_line)

    def test_tvl_single_chain(self) -> None:
        defillama = FakeDefiLlama()
        card = only_card(signals.defi_tvl_signal("Ethereum")(offline_sources(defillama=defillama)))
        self.assertEqual(defillama.chains, ["Ethereum"])
        self.assertEqual(card.id, "defi_tvl_ethereum")
        self.assertEqual(card.title, "DeFi TVL (Ethereum)")


# ── GPU spot ─────────────────────────────────────────────────────


class GpuSpotSignalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gpu = FakeGpu()
        self.output = signals.gpu_spot_signal()(offline_sources(gpu=self.gpu))
        self.cards = by_id(self.output)

    def test_one_card_per_model_and_venue(self) -> None:
        self.assertEqual(self.gpu.calls, [DEFAULT_MODELS])
        self.assertEqual(
            list(self.cards),
            ["gpu_h100_vastai", "gpu_h100_akash", "gpu_a100_vastai", "gpu_rtx4090_vastai"],
        )

    def test_h100_vast_card(self) -> None:
        card = self.cards["gpu_h100_vastai"]
        self.assertEqual(card.source, "vast.ai")
        self.assertEqual(card.title, "H100 spot rental, median")
        self.assertEqual((card.latest, card.unit), (1.87, "USD/GPU-hr"))
        self.assertEqual(card.as_of, "2026-12-09")
        self.assertFalse(card.stale)
        self.assertEqual(card.direction, UNKNOWN)
        self.assertIn("1.87 USD/GPU-hr", card.summary_line)
        self.assertIn("p25 $1.68 / p75 $2.06", card.context)

    def test_sample_size_is_always_stated(self) -> None:
        self.assertIn("n=16 offers (verified hosts only)", self.cards["gpu_h100_vastai"].context)
        self.assertIn("n=120 offers", self.cards["gpu_rtx4090_vastai"].context)
        self.assertIn("n=6 GPUs listed, 2 free (provider list price)", self.cards["gpu_h100_akash"].context)
        for card in self.output.cards:
            with self.subTest(card=card.id):
                self.assertRegex(card.context, r"n=\d+")
                self.assertIn("n=", card.summary_line)

    def test_thin_sample_wording(self) -> None:
        self.assertIn("THIN SAMPLE, indicative only", self.cards["gpu_h100_akash"].context)
        self.assertNotIn("THIN SAMPLE", self.cards["gpu_h100_vastai"].context)
        self.assertIn("thin spot market, excludes hyperscaler contracts", self.cards["gpu_h100_vastai"].context)

    def test_akash_shows_min_and_max(self) -> None:
        self.assertIn("min $1.12 / max $1.82", self.cards["gpu_h100_akash"].context)
        self.assertNotIn("p25", self.cards["gpu_h100_akash"].context)

    def test_caveat_and_errors_become_notes(self) -> None:
        self.assertEqual(self.output.notes[0], "GPU spot akash A100: no listings")
        self.assertTrue(self.output.notes[-1].startswith("GPU spot caveat: Thin spot market"))
        self.assertIn("hyperscaler", self.output.notes[-1])
        self.assertEqual(len(self.output.notes), 2)

    def test_models_are_passed_through(self) -> None:
        gpu = FakeGpu()
        signals.gpu_spot_signal(("H100",))(offline_sources(gpu=gpu))
        self.assertEqual(gpu.calls, [("H100",)])

    def test_no_quotes_still_reports_the_caveat(self) -> None:
        empty = GpuSpotSnapshot(as_of="2026-12-09T10:00:00Z", quotes=(), errors=(("vast.ai", "HTTP 500"),))
        output = signals.gpu_spot_signal()(offline_sources(gpu=FakeGpu(empty)))
        self.assertEqual(output.cards, [])
        self.assertEqual(output.notes[0], "GPU spot vast.ai: HTTP 500")
        self.assertTrue(output.notes[1].startswith("GPU spot caveat:"))

    def test_quote_without_spread_fields(self) -> None:
        snapshot = GpuSpotSnapshot(
            as_of="2026-12-09T10:00:00Z",
            quotes=(gpu_quote("H100", "vast.ai", 2.0, 3, p25=None, p75=None),
                    gpu_quote("A100", "akash", 1.0, 1, low=None, high=None, n_available=None)),
        )
        cards = by_id(signals.gpu_spot_signal()(offline_sources(gpu=FakeGpu(snapshot))))
        self.assertTrue(cards["gpu_h100_vastai"].context.startswith("n=3 offers"))
        self.assertTrue(cards["gpu_a100_akash"].context.startswith("n=1 GPUs listed (provider list price)"))


# ── China ────────────────────────────────────────────────────────


class ChinaMacroSignalTests(unittest.TestCase):
    def test_full_snapshot(self) -> None:
        output = signals.china_macro_signal()(offline_sources())
        cards = by_id(output)
        self.assertEqual(
            list(cards),
            ["china_cgb_10y", "china_cny_fixing", "china_cnh_cny_spread", "china_fut_i0", "china_fut_rb0",
             "china_margin_balance"],
        )
        self.assertEqual(len(output.series["china:cgb10y"]), 40)

    def test_bond_card(self) -> None:
        card = by_id(signals.china_macro_signal()(offline_sources()))["china_cgb_10y"]
        self.assertAlmostEqual(card.latest, 1.5454)
        self.assertIn(": 1.545% (", card.summary_line)
        self.assertEqual(card.direction, FALLING)
        self.assertTrue(card.context.startswith("1Y 1.20%; 10Y-1Y +0.35pp;"))
        self.assertEqual(card.source, "ChinaMoney")

    def test_fixing_card_shows_four_decimals(self) -> None:
        card = by_id(signals.china_macro_signal()(offline_sources()))["china_cny_fixing"]
        self.assertEqual(card.unit, "CNY")
        self.assertIn(": 7.0812 CNY (", card.summary_line)
        self.assertEqual(card.direction, FLAT)  # -0.0016 over 7d is inside the 50-pip band

    def test_cnh_spread_card(self) -> None:
        card = by_id(signals.china_macro_signal()(offline_sources()))["china_cnh_cny_spread"]
        self.assertEqual((card.latest, card.unit), (50.0, "pips"))
        self.assertIn(": 50 pips (", card.summary_line)
        self.assertTrue(
            card.context.startswith("USD/CNH 7.2650 vs USD/CNY 7.2600; fixing 7.0812, spot vs fixing +1788 pips;")
        )

    def test_futures_cards(self) -> None:
        cards = by_id(signals.china_macro_signal()(offline_sources()))
        iron = cards["china_fut_i0"]
        self.assertEqual((iron.title, iron.latest, iron.unit), ("Iron ore continuous", 800.0, "CNY/t"))
        self.assertTrue(iron.context.startswith("vs prev settle +1.27%; OI 500,000;"))
        self.assertTrue(cards["china_fut_rb0"].context.startswith("onshore price"))

    def test_margin_card(self) -> None:
        card = by_id(signals.china_macro_signal()(offline_sources()))["china_margin_balance"]
        self.assertAlmostEqual(card.latest, 1.90e12)
        self.assertIn("1.90T CNY", card.summary_line)
        self.assertTrue(card.context.startswith("2.41% of free float; net buy latest day +5.2B CNY;"))
        self.assertEqual(card.direction, RISING)

    def test_northbound_flow_is_reported_as_undisclosed(self) -> None:
        output = signals.china_macro_signal()(offline_sources())
        self.assertEqual(
            output.notes,
            [
                "Stock Connect southbound net buy today: +3.2B CNY.",
                "Stock Connect northbound net buying is no longer disclosed intraday (field arrives empty); skipped.",
            ],
        )

    def test_disclosed_northbound_flow_gets_no_note(self) -> None:
        snapshot = china_snapshot(stock_connect=StockConnectFlow(northbound_net_cny=1e9, southbound_net_cny=None))
        output = signals.china_macro_signal()(offline_sources(china=FakeChina(snapshot)))
        self.assertEqual(output.notes, [])

    def test_partial_errors_become_notes(self) -> None:
        snapshot = china_snapshot(margin=None, cnh_spread=None, stock_connect=None,
                                  errors={"margin": "HTTP 403", "cnh_spread": "no quote"})
        output = signals.china_macro_signal()(offline_sources(china=FakeChina(snapshot)))
        self.assertEqual(
            [card.id for card in output.cards],
            ["china_cgb_10y", "china_cny_fixing", "china_fut_i0", "china_fut_rb0"],
        )
        self.assertEqual(
            output.notes,
            ["China margin unavailable: HTTP 403", "China cnh_spread unavailable: no quote"],
        )

    def test_spread_without_a_fixing(self) -> None:
        snapshot = china_snapshot(fixing=None)
        card = by_id(signals.china_macro_signal()(offline_sources(china=FakeChina(snapshot))))["china_cnh_cny_spread"]
        self.assertNotIn("fixing 7", card.context)

    def test_everything_missing_raises(self) -> None:
        snapshot = ChinaMacroSnapshot(errors={"bond_yields": "HTTP 403", "fixing": "timeout"})
        with self.assertRaises(RuntimeError) as caught:
            signals.china_macro_signal()(offline_sources(china=FakeChina(snapshot)))
        self.assertIn("China bond_yields unavailable: HTTP 403", str(caught.exception))
        self.assertIn("China fixing unavailable: timeout", str(caught.exception))

    def test_empty_snapshot_raises_with_a_message(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            signals.china_macro_signal()(offline_sources(china=FakeChina(ChinaMacroSnapshot())))
        self.assertEqual(str(caught.exception), "no China macro data")


# ── shorts & insiders ────────────────────────────────────────────


class EquityFlowSignalTests(unittest.TestCase):
    def test_short_volume_card(self) -> None:
        finra = FakeFinra()
        card = only_card(signals.finra_short_signal("NVDA")(offline_sources(finra=finra)))
        self.assertEqual(finra.calls, [("NVDA", 5)])
        self.assertEqual(card.id, "finra_short_nvda")
        self.assertEqual(card.source, "FINRA Reg SHO")
        self.assertEqual(card.title, "NVDA short-sale volume ratio")
        self.assertEqual((card.latest, card.unit, card.as_of), (60.0, "%", YESTERDAY))
        self.assertEqual(card.delta_7d, 10.0)
        self.assertEqual(card.direction, RISING)
        self.assertTrue(card.context.startswith("5-session avg 53.6%; short 60.0M of 100.0M shares;"))
        self.assertIn("not short interest", card.context)

    def test_small_short_ratio_move_is_flat(self) -> None:
        finra = FakeFinra(short_rows([52.0, 51.0, 50.5, 50.0, 50.0]))
        card = only_card(signals.finra_short_signal("NVDA")(offline_sources(finra=finra)))
        self.assertEqual(card.delta_7d, 2.0)
        self.assertEqual(card.direction, FLAT)

    def test_fewer_than_five_sessions_has_no_trend(self) -> None:
        finra = FakeFinra(short_rows([60.0, 50.0, 40.0]))
        card = only_card(signals.finra_short_signal("NVDA")(offline_sources(finra=finra)))
        self.assertIsNone(card.delta_7d)
        self.assertEqual(card.direction, UNKNOWN)
        self.assertTrue(card.context.startswith("3-session avg 50.0%"))

    def test_symbol_with_a_slash_gets_a_clean_id(self) -> None:
        finra = FakeFinra(short_rows([45.0], symbol="BRK/B"))
        card = only_card(signals.finra_short_signal("BRK/B")(offline_sources(finra=finra)))
        self.assertEqual(card.id, "finra_short_brk_b")

    def test_form4_card(self) -> None:
        edgar = FakeEdgar()
        card = only_card(signals.form4_signal("nvda")(offline_sources(edgar=edgar)))
        self.assertEqual(edgar.calls, [("nvda", 10)])
        self.assertEqual(card.id, "form4_nvda")
        self.assertEqual(card.source, "SEC EDGAR Form 4")
        self.assertEqual(card.title, "NVDA insider open-market net (last 10 filings)")
        self.assertEqual(card.latest, 150_000.0 - 2_800_000.0)
        self.assertEqual(card.unit, "USD")
        self.assertEqual(card.as_of, "2026-12-01")
        self.assertEqual(card.max_age_days, 60)
        self.assertFalse(card.stale)
        self.assertIn(": -$2.6M (", card.summary_line)
        self.assertTrue(
            card.context.startswith("buys $150,000 in 1 lines; sales $2.8M in 2 lines; 64% of sales under 10b5-1 plans;")
        )

    def test_form4_filings_limit_is_passed_through(self) -> None:
        edgar = FakeEdgar()
        card = only_card(signals.form4_signal("NVDA", filings=4)(offline_sources(edgar=edgar)))
        self.assertEqual(edgar.calls, [("NVDA", 4)])
        self.assertIn("last 4 filings", card.title)

    def test_form4_with_only_buys(self) -> None:
        edgar = FakeEdgar((form4_trade("P", 2_000, 50.0, filed="2026-11-30"),))
        card = only_card(signals.form4_signal("XYZ")(offline_sources(edgar=edgar)))
        self.assertEqual(card.latest, 100_000.0)
        self.assertNotIn("10b5-1 plans;", card.context)
        self.assertIn("sales $0 in 0 lines", card.context)

    def test_form4_without_trades_raises_instead_of_a_zero_card(self) -> None:
        # An undated "$0 net" card would read as "insiders are neutral"; the
        # truth is that there is nothing to report, which belongs in errors.
        with self.assertRaisesRegex(RuntimeError, "no Form 4 filings parsed for XYZ"):
            signals.form4_signal("XYZ")(offline_sources(edgar=FakeEdgar(())))

    def test_funding_coin_without_venues_is_skipped(self) -> None:
        from digital_oracle.providers.hyperliquid import FundingComparison

        class NoVenueHyperliquid:
            def get_predicted_fundings(self, coins):
                return [FundingComparison(coin="BTC", venues=())]

        output = signals.hyperliquid_funding_signal(("BTC",))(offline_sources(hyperliquid=NoVenueHyperliquid()))
        self.assertEqual(output.cards, [])


# ── prediction markets ───────────────────────────────────────────


class PolymarketSignalTests(unittest.TestCase):
    def test_basic_card_with_history(self) -> None:
        polymarket = FakePolymarket()
        signal = signals.polymarket_signal("US recession", label="Recession market")
        output = signal(offline_sources(polymarket=polymarket))
        card = only_card(output)
        self.assertEqual(polymarket.searches, [("US recession", 8)])
        self.assertEqual(polymarket.history_calls, ["tok-101"])
        self.assertEqual(card.id, "polymarket_101")
        self.assertEqual(card.source, "Polymarket")
        self.assertEqual(card.title, "Recession market: Will live-question happen?")
        self.assertAlmostEqual(card.latest, 32.0)
        self.assertEqual(card.unit, "%")
        self.assertEqual(card.as_of, TODAY.isoformat())
        self.assertAlmostEqual(card.delta_7d, 0.12 / 39 * 7 * 100)
        self.assertAlmostEqual(card.delta_30d, 0.12 / 39 * 30 * 100)
        self.assertEqual(card.direction, RISING)
        self.assertTrue(card.context.startswith("volume $500,000; ends 2027-12-31;"))
        self.assertIn("32.00%", card.summary_line)
        self.assertIn("pp", card.summary_line)
        self.assertEqual(output.notes, [])

    def test_prefers_an_undecided_contract_over_a_bigger_one_pinned_near_zero(self) -> None:
        events = [
            poly_event(poly_market("900", "pinned-low", 0.005, 9_000_000.0)),
            poly_event(poly_market("901", "pinned-high", 0.995, 8_000_000.0)),
            poly_event(poly_market("101", "undecided", 0.32, 50_000.0)),
        ]
        card = only_card(signals.polymarket_signal("q")(offline_sources(polymarket=FakePolymarket(events))))
        self.assertEqual(card.id, "polymarket_101")

    def test_undecided_band_is_3_to_97_percent_inclusive(self) -> None:
        events = [
            poly_event(poly_market("1", "edge-low", 0.03, 10.0)),
            poly_event(poly_market("2", "edge-high", 0.97, 20.0)),
            poly_event(poly_market("3", "outside", 0.029, 9e9)),
        ]
        output = signals.polymarket_signal("q", max_markets=5)(offline_sources(polymarket=FakePolymarket(events)))
        self.assertEqual([card.id for card in output.cards], ["polymarket_2", "polymarket_1"])

    def test_falls_back_to_decided_contracts_when_nothing_else_exists(self) -> None:
        events = [
            poly_event(poly_market("900", "pinned-low", 0.005, 1_000.0)),
            poly_event(poly_market("901", "pinned-high", 0.995, 8_000_000.0)),
        ]
        card = only_card(signals.polymarket_signal("q")(offline_sources(polymarket=FakePolymarket(events))))
        self.assertEqual(card.id, "polymarket_901")
        self.assertAlmostEqual(card.latest, 99.5)

    def test_max_markets_takes_the_most_traded_first(self) -> None:
        events = [
            poly_event(poly_market("1", "small", 0.40, 1_000.0)),
            poly_event(poly_market("2", "large", 0.60, 900_000.0)),
            poly_event(poly_market("3", "medium", 0.50, 50_000.0)),
        ]
        polymarket = FakePolymarket(events)
        output = signals.polymarket_signal("q", max_markets=2)(offline_sources(polymarket=polymarket))
        self.assertEqual([card.id for card in output.cards], ["polymarket_2", "polymarket_3"])
        self.assertEqual(polymarket.history_calls, ["tok-2", "tok-3"])
        one = signals.polymarket_signal("q")(offline_sources(polymarket=FakePolymarket(events)))
        self.assertEqual([card.id for card in one.cards], ["polymarket_2"])

    def test_max_markets_below_one_still_returns_one(self) -> None:
        output = signals.polymarket_signal("q", max_markets=0)(offline_sources())
        self.assertEqual(len(output.cards), 1)

    def test_sibling_markets_get_distinct_card_ids(self) -> None:
        prefix = "will-the-fed-decrease-interest-rates-by-25-bps-after-the-"
        events = [
            poly_event(poly_market("201", prefix + "january-2027-meeting", 0.40, 5e5)),
            poly_event(poly_market("202", prefix + "march-2027-meeting", 0.55, 4e5)),
        ]
        output = signals.polymarket_signal("Fed decision", max_markets=2)(
            offline_sources(polymarket=FakePolymarket(events))
        )
        ids = [card.id for card in output.cards]
        self.assertEqual(ids, ["polymarket_201", "polymarket_202"])
        self.assertEqual(len(set(ids)), 2)

    def test_id_falls_back_to_the_slug_without_a_market_id(self) -> None:
        events = [poly_event(poly_market("", "slug-only", 0.40, 5e5))]
        card = only_card(signals.polymarket_signal("q")(offline_sources(polymarket=FakePolymarket(events))))
        self.assertEqual(card.id, "polymarket_slug-only")

    def test_history_failure_still_yields_a_card(self) -> None:
        polymarket = FakePolymarket(history_fails=True)
        output = signals.polymarket_signal("q")(offline_sources(polymarket=polymarket))
        card = only_card(output)
        self.assertAlmostEqual(card.latest, 32.0)
        self.assertIsNone(card.delta_7d)
        self.assertIsNone(card.delta_30d)
        self.assertEqual(card.direction, UNKNOWN)
        self.assertEqual(card.as_of, TODAY.isoformat())
        self.assertEqual(output.notes, ["Polymarket history unavailable for live-question: Boom"])

    def test_history_date_is_the_card_date(self) -> None:
        old = price_history("tok-101", 0.30, 0.32, end=TODAY - timedelta(days=10))
        polymarket = FakePolymarket(histories={"tok-101": old})
        card = only_card(signals.polymarket_signal("q")(offline_sources(polymarket=polymarket)))
        self.assertEqual(card.as_of, (TODAY - timedelta(days=10)).isoformat())
        self.assertTrue(card.stale)

    def test_small_probability_move_is_flat(self) -> None:
        polymarket = FakePolymarket(histories={"tok-101": price_history("tok-101", 0.30, 0.32)})
        card = only_card(signals.polymarket_signal("q")(offline_sources(polymarket=polymarket)))
        self.assertLess(card.delta_7d, 1.0)  # under one percentage point a week
        self.assertEqual(card.direction, FLAT)

    def test_market_without_a_token_skips_history(self) -> None:
        polymarket = FakePolymarket([poly_event(poly_market("7", "no-token", 0.5, 1e5, token=None))])
        card = only_card(signals.polymarket_signal("q")(offline_sources(polymarket=polymarket)))
        self.assertEqual(polymarket.history_calls, [])
        self.assertEqual(card.direction, UNKNOWN)

    def test_closed_unpriced_and_empty_events_are_skipped(self) -> None:
        events = [
            poly_event(),
            poly_event(poly_market("1", "closed", 0.5, 9e9, closed=True)),
            poly_event(poly_market("2", "unpriced", None, 9e9)),
            poly_event(poly_market("3", "live", 0.5, 10.0)),
        ]
        card = only_card(signals.polymarket_signal("q")(offline_sources(polymarket=FakePolymarket(events))))
        self.assertEqual(card.id, "polymarket_3")

    def test_no_open_market_raises(self) -> None:
        for events in ([], [poly_event(poly_market("1", "closed", 0.5, 9e9, closed=True))]):
            with self.subTest(events=len(events)):
                with self.assertRaises(RuntimeError) as caught:
                    signals.polymarket_signal("AI bubble")(offline_sources(polymarket=FakePolymarket(events)))
                self.assertIn("AI bubble", str(caught.exception))

    def test_title_without_label_or_question(self) -> None:
        events = [poly_event(poly_market("5", "untitled", 0.5, 1e5, question="", end_date=None))]
        card = only_card(signals.polymarket_signal("q")(offline_sources(polymarket=FakePolymarket(events))))
        self.assertEqual(card.title, "Event untitled")
        self.assertNotIn("ends", card.context)

    def test_long_question_is_truncated_in_the_title(self) -> None:
        events = [poly_event(poly_market("5", "long", 0.5, 1e5, question="Q" * 300))]
        card = only_card(signals.polymarket_signal("q", label="L")(offline_sources(polymarket=FakePolymarket(events))))
        self.assertEqual(card.title, "L: " + "Q" * 90)
        self.assertLessEqual(len(card.summary_line), MAX_SUMMARY_CHARS)


class KalshiSignalTests(unittest.TestCase):
    def test_most_traded_priced_market(self) -> None:
        kalshi = FakeKalshi()
        output = signals.kalshi_signal("KXFED", label="Kalshi Fed funds")(offline_sources(kalshi=kalshi))
        card = only_card(output)
        query = kalshi.queries[0]
        self.assertEqual((query.series_ticker, query.event_ticker), ("KXFED", None))
        self.assertEqual(kalshi.candle_calls, [("KXFED-27JAN-T3.50", "KXFED")])
        self.assertEqual(card.id, "kalshi_kxfed-27jan-t3.50")
        self.assertEqual(card.source, "Kalshi")
        self.assertEqual(card.title, "Kalshi Fed funds: Fed funds upper bound above 3.50%?")
        self.assertAlmostEqual(card.latest, 62.0)
        self.assertEqual(card.unit, "%")
        self.assertEqual(card.as_of, YESTERDAY)
        self.assertEqual(card.direction, FALLING)
        self.assertTrue(card.context.startswith("KXFED-27JAN-T3.50; volume 25,000 contracts;"))
        self.assertEqual(len(output.notes), 1)  # the event's ladder; no history failure
        self.assertTrue(output.notes[0].startswith("Kalshi KXFED-27JAN, yes probability of all 2 priced strikes:"))

    def test_changes_are_in_percentage_points(self) -> None:
        card = only_card(signals.kalshi_signal("KXFED", label="Fed")(offline_sources()))
        self.assertAlmostEqual(card.delta_7d, -0.08 / 39 * 7 * 100)
        self.assertAlmostEqual(card.delta_30d, -0.08 / 39 * 30 * 100)

    def test_history_failure_still_yields_a_card(self) -> None:
        output = signals.kalshi_signal("KXFED", label="Fed")(offline_sources(kalshi=FakeKalshi(history_fails=True)))
        card = only_card(output)
        self.assertAlmostEqual(card.latest, 62.0)
        self.assertEqual(card.direction, UNKNOWN)
        self.assertEqual(card.as_of, TODAY.isoformat())
        self.assertEqual(output.notes[-1], "Kalshi history unavailable for KXFED-27JAN-T3.50: Boom")

    def test_last_trade_is_used_when_the_book_is_empty(self) -> None:
        kalshi = FakeKalshi([kalshi_market("KXFED-X", 0.0, 1.0, 10.0, last=0.41, title="")])
        output = signals.kalshi_signal("KXFED", label="Fed")(offline_sources(kalshi=kalshi))
        card = only_card(output)
        self.assertAlmostEqual(card.latest, 41.0)
        self.assertEqual(card.title, "Fed: KXFED-X")
        self.assertEqual(output.notes, [])  # one strike is not a ladder
        self.assertEqual(card.context, "KXFED-X; volume 10 contracts; most-traded undecided strike of nearest open "
                                       "event KXFED-27JAN; CFTC-regulated event contract")

    def test_no_priced_market_raises(self) -> None:
        for markets in ([], [kalshi_market("KXFED-X", 0.0, 1.0, 10.0)]):
            with self.subTest(markets=len(markets)):
                with self.assertRaises(RuntimeError) as caught:
                    signals.kalshi_signal("KXFED", label="Fed")(offline_sources(kalshi=FakeKalshi(markets)))
                self.assertIn("KXFED", str(caught.exception))


class KalshiNearestEventTests(unittest.TestCase):
    """A multi-meeting series must answer about the next meeting, not the busiest one a year out."""

    def run_signal(self, markets: list[KalshiMarket] | None = None, **options) -> tuple[SignalOutput, FakeKalshi]:
        kalshi = FakeKalshi(fed_series() if markets is None else markets)
        output = signals.kalshi_signal("KXFED", label="Fed", **options)(offline_sources(kalshi=kalshi))
        return output, kalshi

    def test_default_is_the_nearest_meeting_not_the_most_traded_contract(self) -> None:
        output, kalshi = self.run_signal()
        card = only_card(output)
        self.assertEqual(card.id, "kalshi_kxfed-27jan-t4.25")
        self.assertAlmostEqual(card.latest, 70.0)
        self.assertEqual(kalshi.candle_calls, [("KXFED-27JAN-T4.25", "KXFED")])
        self.assertIn("closes 2027-01-27", card.context)
        self.assertIn("most-traded undecided strike of nearest open event KXFED-27JAN", card.context)
        # December 2027 holds a hundred times the volume and is listed first: still not the answer.
        self.assertNotIn("27DEC", card.id + card.context + " ".join(output.notes))

    def test_pinned_strikes_do_not_win_on_volume(self) -> None:
        card = only_card(self.run_signal()[0])
        # 3.75% and 4.00% traded far more than 4.25%, but at 98% they carry no information.
        self.assertEqual(card.id, "kalshi_kxfed-27jan-t4.25")

    def test_all_pinned_event_falls_back_to_the_most_traded_strike(self) -> None:
        markets = fed_meeting("KXFED-27JAN", "2027-01-27T18:55:00Z", {4.00: (0.985, 70_000.0), 4.50: (0.015, 300.0)})
        card = only_card(self.run_signal(markets)[0])
        self.assertEqual(card.id, "kalshi_kxfed-27jan-t4.00")
        self.assertIn("most-traded strike of nearest open event KXFED-27JAN", card.context)
        self.assertNotIn("undecided", card.context)

    def test_card_context_says_which_event_and_where_the_ladder_is(self) -> None:
        card = only_card(self.run_signal()[0])
        self.assertEqual(
            card.context,
            "KXFED-27JAN-T4.25; volume 9,000 contracts; closes 2027-01-27; most-traded undecided strike of "
            "nearest open event KXFED-27JAN; CFTC-regulated event contract; the event's other strikes are in the notes",
        )

    def test_card_line_never_shows_half_a_probability(self) -> None:
        """The card line is cut to length. A ladder in it was cut mid-number: "Above 3.75% 9…" for 96%."""
        title = "Will the upper bound of the federal funds rate be above 4.25% following the Fed's Jan 27, 2027 meeting?"
        markets = fed_series()
        for market in markets:
            market.title = title
        kalshi = FakeKalshi(markets)
        output = signals.kalshi_signal("KXFED", label="Kalshi Fed funds")(offline_sources(kalshi=kalshi))
        line = only_card(output).summary_line
        self.assertLessEqual(len(line), MAX_SUMMARY_CHARS)
        self.assertTrue(line.endswith("…"), "this title leaves no room for the whole context")
        self.assertIn("| KXFED-27JAN-T4.25; volume 9,000 contracts; closes 2027-01-27;", line)
        self.assertEqual(re.findall(r"\d+(?:\.\d+)?%", line.split(" | ", 1)[1].split("| KXFED")[1]), [],
                         "no probability after the ticker: every one of them lives in the notes, uncut")
        self.assertIn("Above 4.25% 70%, Above 4.50% 4%", output.notes[0])

    def test_notes_carry_the_full_ladder_of_the_meeting(self) -> None:
        output, _ = self.run_signal()
        self.assertEqual(output.notes, [
            "Kalshi KXFED-27JAN (closes 2027-01-27), yes probability of all 5 priced strikes: "
            "Above 3.75% 98.5%, Above 4.00% 98%, Above 4.25% 70%, Above 4.50% 4%, Above 4.75% 1.5%."
        ])

    def test_a_full_fomc_ladder_is_complete_in_the_notes(self) -> None:
        strikes = {index * 0.25: (0.99, 1_000.0) for index in range(17)}        # 0.00% .. 4.00%
        strikes.update({4.25: (0.70, 9_000.0), 4.50: (0.04, 300.0)})
        strikes.update({4.75 + index * 0.25: (0.01, 100.0) for index in range(6)})  # 4.75% .. 6.00%
        output, _ = self.run_signal(fed_meeting("KXFED-27JAN", "2027-01-27T18:55:00Z", strikes))
        note = output.notes[0]
        self.assertIn("all 25 priced strikes: Above 0.00% 99%,", note)
        self.assertIn("Above 4.00% 99%, Above 4.25% 70%, Above 4.50% 4%, Above 4.75% 1%,", note)
        self.assertTrue(note.endswith("Above 6.00% 1%."))
        self.assertEqual(note.count("Above "), 25)

    def test_very_long_ladder_keeps_only_the_live_strikes_in_the_notes(self) -> None:
        """A daily range event lists ~190 strikes, nearly all pinned: the note names the ones that are not."""
        strikes = {float(index): (0.99, 10.0) for index in range(100)}
        strikes.update({100.0: (0.60, 500.0), 101.0: (0.30, 400.0)})
        strikes.update({float(index): (0.01, 10.0) for index in range(102, 190)})
        output, _ = self.run_signal(fed_meeting("KXBTC-26DEC10", "2026-12-10T17:00:00Z", strikes))
        self.assertEqual(only_card(output).id, "kalshi_kxbtc-26dec10-t100.00")
        self.assertEqual(output.notes, [
            "Kalshi KXBTC-26DEC10 (closes 2026-12-10), yes probability of 4 of 190 priced strikes around the "
            "quoted one: Above 99.00% 99%, Above 100.00% 60%, Above 101.00% 30%, Above 102.00% 1%."
        ])

    def test_note_never_lists_more_than_forty_strikes(self) -> None:
        strikes = {float(index): (0.50, 10.0 + (500.0 if index == 30 else 0.0)) for index in range(90)}
        output, _ = self.run_signal(fed_meeting("KXBTC-26DEC10", "2026-12-10T17:00:00Z", strikes))
        note = output.notes[0]
        self.assertIn("yes probability of 40 of 90 priced strikes around the quoted one:", note)
        self.assertEqual(note.count("Above "), 40)
        self.assertIn("Above 30.00% 50%", note)
        self.assertIn("Above 10.00% 50%", note)   # twenty below the quoted strike
        self.assertNotIn("Above 9.00% 50%", note)
        self.assertNotIn("Above 50.00% 50%", note)

    def test_explicit_event_ticker(self) -> None:
        output, kalshi = self.run_signal(event_ticker="KXFED-27MAR")
        card = only_card(output)
        self.assertEqual(kalshi.queries[0].event_ticker, "KXFED-27MAR")
        self.assertEqual(kalshi.queries[0].series_ticker, "KXFED")
        self.assertEqual(card.id, "kalshi_kxfed-27mar-t4.25")
        self.assertAlmostEqual(card.latest, 55.0)
        self.assertIn("most-traded undecided strike of event KXFED-27MAR", card.context)
        self.assertIn("Kalshi KXFED-27MAR (closes 2027-03-17)", output.notes[0])

    def test_event_ticker_is_normalised(self) -> None:
        for spelling in ("kxfed-27mar", "  KXFED-27MAR "):
            with self.subTest(event_ticker=spelling):
                output, kalshi = self.run_signal(event_ticker=spelling)
                self.assertEqual(kalshi.queries[0].event_ticker, "KXFED-27MAR")
                self.assertEqual(only_card(output).id, "kalshi_kxfed-27mar-t4.25")
        for blank in ("", "   "):  # blank means "not given": the nearest meeting, not the whole series as one event
            with self.subTest(event_ticker=blank):
                output, kalshi = self.run_signal(event_ticker=blank)
                self.assertIsNone(kalshi.queries[0].event_ticker)
                self.assertEqual(only_card(output).id, "kalshi_kxfed-27jan-t4.25")
                self.assertIn("all 5 priced strikes", output.notes[0])

    def test_prefer_volume_inside_an_event_takes_its_most_traded_strike(self) -> None:
        output, _ = self.run_signal(event_ticker="KXFED-27JAN", prefer="volume")
        card = only_card(output)
        self.assertEqual(card.id, "kalshi_kxfed-27jan-t4.00")  # 70,000 contracts, pinned at 98%
        self.assertIn("most-traded strike of event KXFED-27JAN;", card.context)

    def test_unknown_event_ticker_raises_and_names_it(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            self.run_signal(event_ticker="KXFED-26DEC")
        self.assertEqual(str(caught.exception), "event KXFED-26DEC of Kalshi series KXFED has no priced open market")

    def test_prefer_volume_keeps_the_old_behaviour(self) -> None:
        output, _ = self.run_signal(prefer="volume")
        card = only_card(output)
        self.assertEqual(card.id, "kalshi_kxfed-27dec-t3.50")
        self.assertIn("most-traded strike of the series;", card.context)
        self.assertIn("Kalshi KXFED-27DEC (closes 2027-12-08)", output.notes[0])

    def test_quoted_strike_is_always_in_its_own_note(self) -> None:
        """prefer="volume" can quote a pinned strike far from where the event is undecided."""
        strikes = {float(index): (0.99, 10.0) for index in range(30)}
        strikes[0.0] = (0.99, 900_000.0)                                    # most traded, pinned
        strikes.update({float(index): (0.50, 20.0) for index in range(30, 60)})
        output, _ = self.run_signal(fed_meeting("KXFED-27DEC", "2027-12-08T18:55:00Z", strikes), prefer="volume")
        self.assertEqual(only_card(output).id, "kalshi_kxfed-27dec-t0.00")
        note = output.notes[0]
        self.assertIn("40 of 60 priced strikes around the quoted one: Above 0.00% 99%, Above 1.00% 99%,", note)
        self.assertEqual(note.count("Above "), 40)

    def test_range_event_reads_in_strike_order_from_the_floorless_bucket_up(self) -> None:
        """A range event's lowest bucket ("or below") has a cap and no floor: it must not scramble the order."""
        close = "2026-12-10T14:00:00Z"

        def bucket(suffix: str, sub: str, probability: float, *, floor: float | None, cap: float | None) -> KalshiMarket:
            market = kalshi_market(f"KXBTC-26DEC10-{suffix}", probability - 0.01, probability + 0.01, 100.0,
                                   event="KXBTC-26DEC10", close=close, strike=floor, sub=sub)
            market.raw = {"cap_strike": cap}
            return market

        markets = [
            bucket("B48250", "$48,200 to 48,299.99", 0.56, floor=48_200.0, cap=48_299.99),
            bucket("T48300", "$48,300 or above", 0.10, floor=48_300.0, cap=None),
            bucket("T48100", "$48,099.99 or below", 0.12, floor=None, cap=48_099.99),
            bucket("B48150", "$48,100 to 48,199.99", 0.22, floor=48_100.0, cap=48_199.99),
        ]
        output, _ = self.run_signal(markets)
        self.assertEqual(only_card(output).id, "kalshi_kxbtc-26dec10-b48250")
        self.assertIn(
            "all 4 priced strikes: $48,099.99 or below 12%, $48,100 to 48,199.99 22%, "
            "$48,200 to 48,299.99 56%, $48,300 or above 10%.",
            output.notes[0],
        )

    def test_unknown_preference_is_rejected_up_front(self) -> None:
        with self.assertRaises(ValueError) as caught:
            signals.kalshi_signal("KXFED", label="Fed", prefer="farthest")
        self.assertIn("'nearest'", str(caught.exception))
        self.assertIn("'farthest'", str(caught.exception))

    def test_event_nobody_has_traded_is_passed_over(self) -> None:
        untraded = fed_meeting("KXFED-27JAN", "2027-01-27T18:55:00Z", {4.25: (0.50, 0.0)})
        traded = fed_meeting("KXFED-27MAR", "2027-03-17T17:55:00Z", {4.25: (0.55, 60_000.0)})
        self.assertEqual(only_card(self.run_signal(untraded + traded)[0]).id, "kalshi_kxfed-27mar-t4.25")
        # With nothing traded anywhere the nearest event is still the answer.
        self.assertEqual(only_card(self.run_signal(untraded)[0]).id, "kalshi_kxfed-27jan-t4.25")

    def test_event_with_no_priced_strike_is_passed_over(self) -> None:
        hollow = [kalshi_market("KXFED-27JAN-T4.25", 0.0, 1.0, 500.0, event="KXFED-27JAN",
                                close="2027-01-27T18:55:00Z", strike=4.25)]
        later = fed_meeting("KXFED-27MAR", "2027-03-17T17:55:00Z", {4.25: (0.55, 60_000.0)})
        self.assertEqual(only_card(self.run_signal(hollow + later)[0]).id, "kalshi_kxfed-27mar-t4.25")

    def test_events_without_a_close_time_go_last(self) -> None:
        undated = [kalshi_market("KXFED-X-T1", 0.40, 0.44, 99_000.0, event="KXFED-X")]
        dated = fed_meeting("KXFED-27MAR", "2027-03-17T17:55:00Z", {4.25: (0.55, 60_000.0)})
        self.assertEqual(only_card(self.run_signal(undated + dated)[0]).id, "kalshi_kxfed-27mar-t4.25")

    def test_expiration_time_stands_in_for_a_missing_close_time(self) -> None:
        early = kalshi_market("KXFED-A-T1", 0.40, 0.44, 10.0, event="KXFED-A")
        early.expiration_time = "2027-01-05T00:00:00Z"
        later = fed_meeting("KXFED-27MAR", "2027-03-17T17:55:00Z", {4.25: (0.55, 60_000.0)})
        card = only_card(self.run_signal(later + [early])[0])
        self.assertEqual(card.id, "kalshi_kxfed-a-t1")
        self.assertIn("closes 2027-01-05", card.context)

    def test_named_outcomes_are_listed_most_likely_first(self) -> None:
        outcomes = [
            kalshi_market("KXPRES-28-A", 0.20, 0.24, 500.0, event="KXPRES-28", sub="Alice", close="2028-11-07T00:00:00Z"),
            kalshi_market("KXPRES-28-B", 0.50, 0.54, 900.0, event="KXPRES-28", sub="Bob", close="2028-11-07T00:00:00Z"),
            kalshi_market("KXPRES-28-C", 0.0, 1.0, 10.0, event="KXPRES-28", last=0.05, close="2028-11-07T00:00:00Z"),
        ]
        output, _ = self.run_signal(outcomes)
        self.assertEqual(only_card(output).id, "kalshi_kxpres-28-b")
        self.assertIn("Bob 52%, Alice 22%, KXPRES-28-C 5%", output.notes[0])


class KalshiSignalPaginationTests(unittest.TestCase):
    """End to end through the real provider: a 100-row first page must not hide the next meeting."""

    def test_nearest_meeting_is_found_beyond_the_first_page(self) -> None:
        from digital_oracle.providers.kalshi import KalshiProvider

        far = [  # 100 rows of far-dated strikes fill the first page, exactly as on the live API
            {"ticker": f"KXFED-27DEC-T{index / 100:.2f}", "event_ticker": "KXFED-27DEC", "status": "active",
             "title": "far", "yes_bid_dollars": "0.4000", "yes_ask_dollars": "0.4200", "volume_fp": "900000.00",
             "floor_strike": index / 100, "close_time": "2027-12-08T18:55:00Z"}
            for index in range(100)
        ]
        near = [
            {"ticker": f"KXFED-27JAN-T{strike:.2f}", "event_ticker": "KXFED-27JAN", "status": "active",
             "title": f"Above {strike:.2f}% after the Jan 2027 meeting?", "yes_sub_title": f"Above {strike:.2f}%",
             "yes_bid_dollars": f"{probability - 0.005:.4f}", "yes_ask_dollars": f"{probability + 0.005:.4f}",
             "volume_fp": "9253.50", "floor_strike": strike, "close_time": "2027-01-27T18:55:00Z"}
            for strike, probability in ((4.00, 0.98), (4.25, 0.695), (4.50, 0.035))
        ]

        class PagedClient:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            def get_json(self, url: str, *, params=None):
                self.calls.append(dict(params or {}))
                if url.endswith("/candlesticks"):
                    return {"candlesticks": []}
                if params.get("cursor") is None:
                    return {"markets": far, "cursor": "page-2"}
                return {"markets": near, "cursor": ""}

        client = PagedClient()
        output = signals.kalshi_signal("KXFED", label="Fed")(offline_sources(kalshi=KalshiProvider(http_client=client)))
        card = only_card(output)
        self.assertEqual(card.id, "kalshi_kxfed-27jan-t4.25")
        self.assertAlmostEqual(card.latest, 69.5)
        self.assertEqual([call.get("cursor") for call in client.calls[:2]], [None, "page-2"])
        self.assertEqual([call["limit"] for call in client.calls[:2]], [1000, 1000])
        self.assertEqual(client.calls[0]["series_ticker"], "KXFED")
        self.assertIn("all 3 priced strikes: Above 4.00% 98%, Above 4.25% 69.5%, Above 4.50% 3.5%.", output.notes[0])


# ── sentiment ────────────────────────────────────────────────────


class FearGreedSignalTests(unittest.TestCase):
    def test_card(self) -> None:
        card = only_card(signals.fear_greed_signal()(offline_sources()))
        self.assertEqual(card.id, "cnn_fear_greed")
        self.assertEqual(card.source, "CNN")
        self.assertEqual((card.latest, card.unit, card.as_of), (62.0, "pts", "2026-12-08"))
        self.assertEqual((card.delta_7d, card.delta_30d), (7.0, 22.0))
        self.assertEqual(card.direction, RISING)
        self.assertTrue(card.context.startswith("greed; 0 = extreme fear"))

    def test_three_point_band(self) -> None:
        fake = FakeFearGreed(fear_greed(62.0, week=60.0))
        self.assertEqual(only_card(signals.fear_greed_signal()(offline_sources(fear_greed=fake))).direction, FLAT)
        fake = FakeFearGreed(fear_greed(30.0, week=45.0, rating="fear"))
        self.assertEqual(only_card(signals.fear_greed_signal()(offline_sources(fear_greed=fake))).direction, FALLING)

    def test_missing_comparisons(self) -> None:
        fake = FakeFearGreed(fear_greed(62.0, week=None, month=None))
        card = only_card(signals.fear_greed_signal()(offline_sources(fear_greed=fake)))
        self.assertIsNone(card.delta_7d)
        self.assertEqual(card.direction, UNKNOWN)

    def test_missing_timestamp_falls_back_to_today(self) -> None:
        fake = FakeFearGreed(fear_greed(62.0, timestamp=None))
        card = only_card(signals.fear_greed_signal()(offline_sources(fear_greed=fake)))
        self.assertEqual(card.as_of, TODAY.isoformat())


# ── cross-cutting guarantees ─────────────────────────────────────


ALL_SIGNALS = {
    "fred": lambda: signals.fred_signal("DGS10"),
    "yahoo": lambda: signals.yahoo_signal("NVDA", "NVIDIA"),
    "cboe_volatility": lambda: signals.cboe_volatility_signal(),
    "cboe_put_call": lambda: signals.cboe_put_call_signal(),
    "cboe_vx": lambda: signals.cboe_vx_futures_signal(),
    "nyfed": lambda: signals.nyfed_liquidity_signal(),
    "tga": lambda: signals.tga_signal(),
    "auction": lambda: signals.auction_signal("10Y"),
    "fed_path": lambda: signals.fed_path_signal(),
    "cftc_tff": lambda: signals.cftc_tff_signal("ES"),
    "cftc_cot": lambda: signals.cftc_cot_signal("GOLD"),
    "funding": lambda: signals.hyperliquid_funding_signal(),
    "perp": lambda: signals.hyperliquid_perp_signal("NVDA"),
    "stablecoins": lambda: signals.stablecoin_signal(),
    "tvl": lambda: signals.defi_tvl_signal(),
    "gpu": lambda: signals.gpu_spot_signal(),
    "china": lambda: signals.china_macro_signal(),
    "finra": lambda: signals.finra_short_signal("NVDA"),
    "form4": lambda: signals.form4_signal("NVDA"),
    "polymarket": lambda: signals.polymarket_signal("q"),
    "kalshi": lambda: signals.kalshi_signal("KXFED", label="Fed"),
    "fear_greed": lambda: signals.fear_greed_signal(),
    # v2.0: real-world prices (detailed tests in tests/test_signals_v2.py)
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


class CrossCuttingTests(unittest.TestCase):
    def run_all(self, today: date | None = TODAY) -> dict[str, SignalOutput]:
        sources = offline_sources(today=today)
        return {name: build()(sources) for name, build in ALL_SIGNALS.items()}

    def test_every_factory_is_covered(self) -> None:
        exported = {name for name in signals.__all__ if name.endswith("_signal")}
        self.assertEqual(len(ALL_SIGNALS), len(exported))

    def test_every_signal_returns_cards_with_dates_and_sources(self) -> None:
        for name, output in self.run_all().items():
            with self.subTest(signal=name):
                self.assertIsInstance(output, SignalOutput)
                self.assertTrue(output.cards)
                for card in output.cards:
                    self.assertIsInstance(card, SignalCard)
                    self.assertTrue(card.source)
                    self.assertRegex(card.as_of or "", r"^\d{4}-\d{2}-\d{2}$")
                    self.assertIn(f"as of {card.as_of}", card.summary_line)
                    self.assertIn(card.source, card.summary_line)
                    self.assertIn(card.direction, {RISING, FALLING, FLAT, UNKNOWN})
                    self.assertLessEqual(len(card.summary_line), MAX_SUMMARY_CHARS)
                    self.assertFalse(card.stale, card.summary_line)

    def test_card_ids_are_unique_across_all_signals(self) -> None:
        ids = [card.id for output in self.run_all().values() for card in output.cards]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 35)

    def test_runs_are_deterministic(self) -> None:
        first, second = self.run_all(), self.run_all()
        for name in ALL_SIGNALS:
            with self.subTest(signal=name):
                self.assertEqual(first[name].cards, second[name].cards)
                self.assertEqual(first[name].notes, second[name].notes)
                self.assertEqual(first[name].series, second[name].series)

    def test_a_month_later_everything_dated_is_stale(self) -> None:
        later = self.run_all(today=TODAY + timedelta(days=90))
        # stamped with the run date, so never stale by construction
        live_quotes = {"funding", "perp", "crypto_oi", "defi_yield"}
        for name, output in later.items():
            if name in live_quotes:
                continue
            with self.subTest(signal=name):
                self.assertTrue(all(card.stale for card in output.cards))
                self.assertTrue(all(card.summary_line.startswith("[STALE] ") for card in output.cards))


if __name__ == "__main__":
    unittest.main()

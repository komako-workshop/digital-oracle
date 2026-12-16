"""Stub providers for the ten v2.0 "real-world price" sources.

Each stub returns the provider's real result dataclasses, hand-built around
``TODAY``, so the signal layer is tested against the true shapes without any
HTTP. ``v2_providers()`` is the keyword set ``SignalSources`` takes.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Sequence

from digital_oracle.providers._series import Observation
from digital_oracle.providers.btc_mining import BtcDifficultyAdjustment, BtcFees, BtcHashrate, BtcMiningSnapshot
from digital_oracle.providers.china_futures import (
    CHINA_MAIN_CONTRACTS,
    BLANK_QUOTE_NOTE,
    ChinaFuturesBoard,
    MainContractQuote,
)
from digital_oracle.providers.crypto_oi import AggregatedOpenInterest, VenueFailure, VenueOpenInterest
from digital_oracle.providers.defi_yields import LendingPool, StablecoinLendingRates
from digital_oracle.providers.forecast_crowd import CrowdForecast, CrowdForecastResult
from digital_oracle.providers.gpu_cloud import GpuCloudQuote, GpuCloudSnapshot, canonical_cloud_model
from digital_oracle.providers.openrouter import TokenPrice, TokenPriceSnapshot
from digital_oracle.providers.real_assets import RealAssetSeries, resolve_real_asset
from digital_oracle.providers.sge_gold import SgeGoldQuote, ShanghaiGoldPremium
from digital_oracle.providers.zillow import ZILLOW_METRICS, ZillowSeries

TODAY = date(2026, 12, 9)
YESTERDAY = "2026-12-08"
STAMP = "2026-12-08T12:00:00Z"


class Boom(RuntimeError):
    pass


def _daily(values: Sequence[float], *, end: date = TODAY) -> tuple[Observation, ...]:
    count = len(values)
    return tuple(
        Observation((end - timedelta(days=count - 1 - index)).isoformat(), float(value))
        for index, value in enumerate(values)
    )


# ── OpenRouter ───────────────────────────────────────────────────


def token(model_id: str, family: str, price_in: float, price_out: float, created: str | None = "2026-11-01") -> TokenPrice:
    return TokenPrice(model_id, model_id.split("/")[1], family, price_in, price_out, created, 200_000)


def token_snapshot(models: Sequence[TokenPrice] | None = None, *, as_of: str = STAMP) -> TokenPriceSnapshot:
    if models is None:
        models = (
            token("openai/gpt-6", "GPT", 2.0, 10.0),            # blended 4.00
            token("openai/gpt-6-mini", "GPT", 0.4, 1.6),         # blended 0.70
            token("anthropic/claude-opus-5", "Claude", 5.0, 25.0),   # blended 10.00
            token("anthropic/claude-haiku-5", "Claude", 1.0, 5.0),   # blended 2.00
            token("deepseek/deepseek-v4", "DeepSeek", 0.2, 0.6),     # blended 0.30
        )
    return TokenPriceSnapshot(as_of=as_of, models=tuple(models), catalog_size=473, priced_count=307)


class FakeOpenRouter:
    def __init__(self, snapshot: TokenPriceSnapshot | None = None, *, fail: bool = False) -> None:
        self.snapshot = snapshot if snapshot is not None else token_snapshot()
        self.fail = fail
        self.calls: list[int] = []

    def get_token_prices(self, families: Any = None, *, per_family: int = 5) -> TokenPriceSnapshot:
        self.calls.append(per_family)
        if self.fail:
            raise Boom("openrouter down")
        return self.snapshot


# ── multi-cloud GPU ──────────────────────────────────────────────


def cloud_quote(model: str = "H100", *, median: float = 3.99, low: float = 1.74, n: int = 17, providers: int = 16,
                as_of: str = STAMP, feed_stale: bool = False, datacenter_median: float | None = 4.25,
                community_low: float | None = 1.74, vram: int | None = 80) -> GpuCloudQuote:
    return GpuCloudQuote(
        model=model, gpu_id=f"{model.lower()}-sxm", gpu_name=f"{model} SXM", vram_gb=vram, median=median, low=low,
        high=median * 3, p25=median * 0.75, p75=median * 1.5, n=n, providers=providers, cheapest_provider="Vast.ai",
        datacenter_median=datacenter_median, community_low=community_low, as_of=as_of, feed_stale=feed_stale,
    )


class FakeGpuCloud:
    def __init__(self, quotes: Sequence[GpuCloudQuote] | None = None, *, errors: Sequence[tuple[str, str]] = (),
                 fail: bool = False) -> None:
        self.quotes = tuple(quotes) if quotes is not None else (
            cloud_quote("H100"), cloud_quote("H200", median=5.0, low=3.5, n=20, providers=19),
            cloud_quote("B200", median=9.17, low=6.25, n=14, providers=13, vram=180),
        )
        self.errors = tuple(errors)
        self.fail = fail
        self.calls: list[tuple[str, ...]] = []

    def get_quotes(self, models: Sequence[str] = ("H100", "H200", "B200")) -> GpuCloudSnapshot:
        self.calls.append(tuple(models))
        if self.fail:
            raise Boom("unitedcompute down")
        wanted = [canonical_cloud_model(model) for model in models]
        quotes = tuple(quote for quote in self.quotes if quote.model in wanted)
        return GpuCloudSnapshot(as_of=max(q.as_of for q in quotes), quotes=quotes, errors=self.errors)


# ── crypto open interest ─────────────────────────────────────────


def venue_oi(venue: str, coin: str, coins: float, price: float, funding: float | None) -> VenueOpenInterest:
    return VenueOpenInterest(venue, coin, f"{coin}USDT", coins, coins * price, price, funding, 8.0, STAMP)


def aggregate(coin: str = "BTC", *, price: float = 40_000.0, blocked: Sequence[tuple[str, str, int | None]] = (),
              funding: float | None = 0.0001) -> AggregatedOpenInterest:
    """OKX 30k, Bybit 70k, Binance 100k coins; ``blocked`` is ``(venue, reason, status)``."""
    sizes = {"OKX": 30_000.0, "Bybit": 70_000.0, "Binance": 100_000.0}
    down = {name for name, _, _ in blocked}
    venues = tuple(venue_oi(name, coin, size, price, funding) for name, size in sizes.items() if name not in down)
    failures = tuple(VenueFailure(name, reason, status) for name, reason, status in blocked)
    return AggregatedOpenInterest(coin, venues, failures)


BINANCE_451 = (("Binance", "geo-blocked (451)", 451),)


class FakeCryptoOi:
    def __init__(self, *, blocked: Sequence[tuple[str, str, int | None]] = (), funding: float | None = 0.0001,
                 fail: bool = False) -> None:
        self.blocked, self.funding, self.fail = tuple(blocked), funding, fail
        self.calls: list[tuple[str, ...]] = []

    def get_many(self, coins: Sequence[str] = ("BTC", "ETH", "SOL")) -> dict[str, AggregatedOpenInterest]:
        self.calls.append(tuple(coins))
        if self.fail:
            raise Boom("no venue returned open interest")
        prices = {"BTC": 40_000.0, "ETH": 2_000.0, "SOL": 100.0}
        return {coin: aggregate(coin, price=prices.get(coin, 1.0), blocked=self.blocked, funding=self.funding)
                for coin in coins}


# ── DeFi lending rates ───────────────────────────────────────────


def lending_pool(project: str, symbol: str, tvl: float, apy: float, *, d7: float | None = 0.2,
                 d30: float | None = -0.5, reward: float | None = None) -> LendingPool:
    return LendingPool(project, "Ethereum", symbol, f"{project}-{symbol}", tvl, apy, reward, 0.01, d7, d30, apy + 0.1)


def lending_rates(pools: Sequence[LendingPool] | None = None) -> StablecoinLendingRates:
    if pools is None:
        pools = (
            lending_pool("aave-v3", "USDT", 500e6, 3.0),
            lending_pool("aave-v3", "USDC", 300e6, 4.0),
            lending_pool("compound-v3", "USDC", 200e6, 2.0, reward=0.4),
        )
    return StablecoinLendingRates(as_of=STAMP, chain="Ethereum", pools=tuple(pools))


class FakeDefiYields:
    def __init__(self, rates: StablecoinLendingRates | None = None, *, fail: bool = False) -> None:
        self.rates = rates if rates is not None else lending_rates()
        self.fail = fail

    def get_stablecoin_lending_rates(self, **_: Any) -> StablecoinLendingRates:
        if self.fail:
            raise Boom("defillama yields down")
        return self.rates


# ── bitcoin mining ───────────────────────────────────────────────


def hashrate(values: Sequence[float] | None = None, *, end: date = TODAY - timedelta(days=1)) -> BtcHashrate:
    rows = _daily(values if values is not None else [900.0 + index for index in range(40)], end=end)
    return BtcHashrate(observations=rows, daily=rows, current_ehs=987.0, current_difficulty=1.3e14)


def difficulty(change: float = 5.8, **overrides: Any) -> BtcDifficultyAdjustment:
    fields: dict[str, Any] = dict(change_pct=change, progress_pct=28.07, remaining_blocks=1450,
                                  estimated_retarget_date="2026-12-25", previous_change_pct=-7.18,
                                  avg_block_seconds=567.0, as_of=STAMP)
    fields.update(overrides)
    return BtcDifficultyAdjustment(**fields)


def fees(fastest: float = 4.0, *, minimum: float | None = 1.0) -> BtcFees:
    return BtcFees(fastest=fastest, half_hour=3.0, hour=2.0, economy=1.0, minimum=minimum, as_of=STAMP)


class FakeBtcMining:
    def __init__(self, snapshot: BtcMiningSnapshot | None = None, *, fail: bool = False) -> None:
        self.snapshot = snapshot if snapshot is not None else BtcMiningSnapshot(hashrate(), difficulty(), fees())
        self.fail = fail

    def get_snapshot(self) -> BtcMiningSnapshot:
        if self.fail:
            raise Boom("mempool.space returned nothing")
        return self.snapshot


# ── Shanghai gold ────────────────────────────────────────────────

OUNCE = 31.1034768


def gold_premium(pct: float = 0.5, *, gap_seconds: float = 600.0, as_of: str = YESTERDAY,
                 comex: float = 4000.0, usd_cny: float = 7.0) -> ShanghaiGoldPremium:
    """A premium of exactly ``pct`` percent over a ``comex`` dollar ounce."""
    last = comex * (1.0 + pct / 100.0) * usd_cny / OUNCE
    sge = SgeGoldQuote(last=last, open=last, high=last, low=last, prev_close=last / 1.0068, change_pct=0.68,
                       volume_kg=51_234.0, name="黄金9999", as_of=as_of, traded_at=f"{as_of}T07:29:58Z",
                       traded_at_epoch=1_797_000_000.0)
    return ShanghaiGoldPremium(sge=sge, usd_cny=usd_cny, comex_usd_per_oz=comex, leg_gap_seconds=gap_seconds)


class FakeSgeGold:
    def __init__(self, premium: ShanghaiGoldPremium | None = None, *, fail: bool = False) -> None:
        self.premium = premium if premium is not None else gold_premium()
        self.fail = fail

    def get_premium(self) -> ShanghaiGoldPremium:
        if self.fail:
            raise Boom("eastmoney down")
        return self.premium


# ── China futures ────────────────────────────────────────────────


def main_quote(code: str, last: float, *, settle: float | None = None, as_of: str = YESTERDAY,
               open_interest: float | None = 52_000.0, prev_open_interest: float | None = 50_000.0) -> MainContractQuote:
    contract = CHINA_MAIN_CONTRACTS[code]
    return MainContractQuote(
        code=code, secid=contract.secid, name=contract.name, local_name=f"{code}主连", exchange=contract.exchange,
        unit=contract.unit, prices=contract.prices, last=last, prev_settle=last / 1.02 if settle is None else settle,
        prev_close=last, open=last, high=last, low=last, volume=41_250.0, turnover_cny=1.5e9,
        open_interest=open_interest, prev_open_interest=prev_open_interest, as_of=as_of, traded_at=f"{as_of}T06:59:57Z",
    )


FUTURES_LEVELS = {"EC": 3672.5, "LC": 85_160.0, "LH": 8_920.0, "RB": 2_961.0, "HC": 3_122.0, "I": 630.0,
                  "JM": 1_358.5, "CU": 90_540.0, "SC": 527.6}


class FakeChinaFutures:
    def __init__(self, *, blank: Sequence[str] = (), fail: bool = False) -> None:
        self.blank, self.fail = tuple(blank), fail
        self.calls: list[tuple[str, ...]] = []

    def get_quotes(self, codes: Sequence[str] = ("EC", "LC", "LH", "RB")) -> ChinaFuturesBoard:
        self.calls.append(tuple(codes))
        if self.fail:
            raise Boom("no China futures quote available")
        quotes = tuple(main_quote(code, FUTURES_LEVELS[code]) for code in codes if code not in self.blank)
        errors = {code: f"ProviderError: {code} is blank right now: {BLANK_QUOTE_NOTE}" for code in codes if code in self.blank}
        return ChinaFuturesBoard(quotes=quotes, errors=errors)


# ── real assets ──────────────────────────────────────────────────


class FakeRealAssets:
    def __init__(self, closes: dict[str, Sequence[float]] | None = None, *, fail: Sequence[str] = (),
                 end: date = TODAY - timedelta(days=1)) -> None:
        self.closes = dict(closes or {})
        self.fail, self.end = tuple(fail), end
        self.calls: list[str] = []

    def get_series(self, symbol: str) -> RealAssetSeries:
        info = resolve_real_asset(symbol)
        self.calls.append(info.symbol)
        if info.symbol in self.fail:
            raise Boom(f"yahoo {info.symbol} down")
        closes = self.closes.get(info.symbol, [50.0 + index for index in range(40)])
        return RealAssetSeries(info=info, observations=_daily(closes, end=self.end), price=closes[-1], currency="USD")


# ── Zillow ───────────────────────────────────────────────────────


def month_ends(count: int, *, last: date = date(2026, 10, 31)) -> list[str]:
    dates, cursor = [], last
    for _ in range(count):
        dates.append(cursor.isoformat())
        cursor = cursor.replace(day=1) - timedelta(days=1)
    return dates[::-1]


def zillow_series(key: str = "zori", values: Sequence[float] | None = None) -> ZillowSeries:
    """Default: 15 months rising 10 a month to 1940 (YoY +6.59%)."""
    values = list(values) if values is not None else [1800.0 + 10 * index for index in range(15)]
    rows = tuple(Observation(day, value) for day, value in zip(month_ends(len(values)), values))
    return ZillowSeries(metric=ZILLOW_METRICS[key], region="United States", observations=rows)


class FakeZillow:
    def __init__(self, *, rent: ZillowSeries | None = None, homes: ZillowSeries | None = None,
                 fail: Sequence[str] = ()) -> None:
        self.rent = rent if rent is not None else zillow_series("zori")
        self.homes = homes if homes is not None else zillow_series("zhvi", [360_000.0 + 300 * i for i in range(15)])
        self.fail = tuple(fail)
        self.calls: list[str] = []

    def get_rent_index(self) -> ZillowSeries:
        self.calls.append("zori")
        if "zori" in self.fail:
            raise Boom("zori down")
        return self.rent

    def get_home_value_index(self) -> ZillowSeries:
        self.calls.append("zhvi")
        if "zhvi" in self.fail:
            raise Boom("zhvi down")
        return self.homes


# ── crowd forecasts ──────────────────────────────────────────────


def forecast(question_id: str, probability: float | None, *, source: str = "manifold", forecasters: int | None = 240,
             title: str = "US recession in 2027?", resolved: bool = False, kind: str = "binary",
             updated_at: str | None = YESTERDAY) -> CrowdForecast:
    return CrowdForecast(
        source=source, question_id=question_id, title=title, url=f"https://example.invalid/{question_id}",
        probability=probability, forecasters=forecasters, volume=9_000.0 if source == "manifold" else None,
        close_date="2027-12-31", updated_at=updated_at if source == "manifold" else None, resolved=resolved, kind=kind,
    )


DEFAULT_FORECASTS = (
    forecast("m1", 0.27),
    forecast("m2", 0.40, forecasters=17, title="Will NBER date a recession start in 2027?"),
    forecast("31001", None, source="metaculus", forecasters=412, title="Will the US enter a recession before 2028?"),
)


class FakeForecastCrowd:
    def __init__(self, forecasts: Sequence[CrowdForecast] = DEFAULT_FORECASTS, *, errors: dict[str, str] | None = None,
                 fail: bool = False) -> None:
        self.forecasts, self.errors, self.fail = tuple(forecasts), dict(errors or {}), fail
        self.calls: list[tuple[str, int]] = []

    def search(self, query: str, *, limit: int = 5, sources: Any = None) -> CrowdForecastResult:
        self.calls.append((query, limit))
        if self.fail:
            raise Boom("no forecast source answered")
        return CrowdForecastResult(query=query, forecasts=self.forecasts, errors=self.errors)


def v2_providers() -> dict[str, Any]:
    """Fresh stubs for every v2.0 provider slot of ``SignalSources``."""
    return dict(
        openrouter=FakeOpenRouter(),
        gpu_cloud=FakeGpuCloud(),
        crypto_oi=FakeCryptoOi(),
        defi_yields=FakeDefiYields(),
        btc_mining=FakeBtcMining(),
        sge_gold=FakeSgeGold(),
        china_futures=FakeChinaFutures(),
        real_assets=FakeRealAssets(),
        zillow=FakeZillow(),
        forecast_crowd=FakeForecastCrowd(),
    )

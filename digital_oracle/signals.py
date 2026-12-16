"""Provider results → signal cards.

Each function here fetches one coherent group of signals from a provider and
returns a :class:`SignalOutput`: the cards, plus any dated series a derived
cross-market card needs later (the VIX history for the term-structure card,
the TGA and ON RRP balances for net liquidity, and so on).

The functions are factories — ``fred_signal("T10Y2Y")`` returns the callable a
topic playbook runs — and they take a :class:`SignalSources`, which builds each
provider once and shares it, so two signals that need the same upstream file
pay for one download.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable, Sequence

from .cards import SignalCard, format_value, make_card, series_card
from .http import UrllibJsonClient
from .providers._series import Observation
from .providers._yahoo_chart import YahooChartSeries, fetch_chart
from .providers.btc_mining import BtcMiningProvider
from .providers.cboe import CboeProvider
from .providers.cftc import TFF_MARKETS, CftcCotProvider, CftcCotQuery
from .providers.china_futures import DEFAULT_CONTRACTS, ChinaFuturesProvider
from .providers.china_macro import ChinaMacroProvider
from .providers.crypto_oi import DEFAULT_COINS, CryptoOiProvider
from .providers.defi_yields import DefiYieldsProvider
from .providers.defillama import DefiLlamaProvider
from .providers.edgar import EdgarProvider
from .providers.fear_greed import FearGreedProvider
from .providers.fed_funds import FedFundsFuturesProvider
from .providers.finra import FinraProvider
from .providers.fiscal_data import FiscalDataProvider
from .providers.forecast_crowd import METACULUS_WITHHELD_NOTE, ForecastCrowdProvider
from .providers.fred import FredProvider
from .providers.gpu_cloud import DEFAULT_CLOUD_MODELS, GpuCloudProvider
from .providers.gpu_spot import DEFAULT_MODELS, GpuSpotProvider
from .providers.hyperliquid import HyperliquidProvider
from .providers._coerce import _coerce_float
from .providers.kalshi import KalshiMarket, KalshiMarketQuery, KalshiProvider
from .providers.nyfed import NyFedProvider
from .providers.openrouter import DEFAULT_PER_FAMILY, OpenRouterProvider
from .providers.polymarket import PolymarketProvider
from .providers.real_assets import RealAssetsProvider
from .providers.sge_gold import SgeGoldProvider
from .providers.zillow import ZillowProvider


@dataclass
class SignalOutput:
    cards: list[SignalCard] = field(default_factory=list)
    #: Named dated series handed to the derived-card builders.
    series: dict[str, tuple[Observation, ...]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def add(self, card: SignalCard | None) -> None:
        if card is not None:
            self.cards.append(card)


SignalFn = Callable[["SignalSources"], SignalOutput]

#: provider attribute → factory. Built lazily, once per :class:`SignalSources`.
_PROVIDER_FACTORIES: dict[str, Callable[[], Any]] = {
    "fred": FredProvider,
    "cboe": CboeProvider,
    "nyfed": NyFedProvider,
    "fiscal": FiscalDataProvider,
    "hyperliquid": HyperliquidProvider,
    "defillama": DefiLlamaProvider,
    "gpu": GpuSpotProvider,
    "china": ChinaMacroProvider,
    "finra": FinraProvider,
    "edgar": EdgarProvider,
    "fed_funds": FedFundsFuturesProvider,
    "cftc": CftcCotProvider,
    "polymarket": PolymarketProvider,
    "kalshi": KalshiProvider,
    "fear_greed": FearGreedProvider,
    # v2.0: real-world prices
    "openrouter": OpenRouterProvider,
    "gpu_cloud": GpuCloudProvider,
    "crypto_oi": CryptoOiProvider,
    "defi_yields": DefiYieldsProvider,
    "btc_mining": BtcMiningProvider,
    "sge_gold": SgeGoldProvider,
    "china_futures": ChinaFuturesProvider,
    "real_assets": RealAssetsProvider,
    "zillow": ZillowProvider,
    "forecast_crowd": ForecastCrowdProvider,
}


class SignalSources:
    """Lazily built, shared provider instances for one snapshot run.

    Pass ready-made providers as keyword arguments (``fred=my_fake``) to
    replace any of them — that is how the tests run offline. ``today`` pins the
    date used for staleness so a recorded run renders identically later.
    """

    def __init__(self, *, today: date | None = None, **providers: Any) -> None:
        unknown = set(providers) - set(_PROVIDER_FACTORIES) - {"yahoo_client"}
        if unknown:
            raise TypeError(f"unknown providers: {', '.join(sorted(unknown))}")
        self.today = today
        self._instances: dict[str, Any] = dict(providers)
        self._lock = threading.Lock()
        self._yahoo_cache: dict[tuple[str, str], YahooChartSeries] = {}

    def __getattr__(self, name: str) -> Any:
        factory = _PROVIDER_FACTORIES.get(name)
        if factory is None and name != "yahoo_client":
            raise AttributeError(name)
        with self._lock:
            if name not in self._instances:
                self._instances[name] = (
                    UrllibJsonClient(retry_attempts=2) if name == "yahoo_client" else factory()
                )
            return self._instances[name]

    def current_date(self) -> date:
        return self.today or datetime.now(timezone.utc).date()

    def yahoo(self, symbol: str, *, range_: str = "3mo") -> YahooChartSeries:
        """Daily closes for a Yahoo symbol, fetched once per snapshot."""
        key = (symbol, range_)
        with self._lock:
            cached = self._yahoo_cache.get(key)
        if cached is not None:
            return cached
        series = fetch_chart(self.yahoo_client, symbol, range_=range_)
        with self._lock:
            self._yahoo_cache[key] = series
        return series


# ── helpers ──────────────────────────────────────────────────────


def _pct_text(label: str, value: float | None) -> str:
    return f"{label} {value:+.1f}%" if value is not None else ""


def _join(*parts: str) -> str:
    return "; ".join(part for part in parts if part)


def _scaled(observations: Sequence[Observation], factor: float) -> tuple[Observation, ...]:
    return tuple(Observation(row.date, row.value * factor) for row in observations)


# ── FRED ─────────────────────────────────────────────────────────


def fred_signal(series_id: str, *, card: bool = True) -> SignalFn:
    """One whitelisted FRED series. ``card=False`` fetches it only as an input series."""

    def run(sources: SignalSources) -> SignalOutput:
        series = sources.fred.get_series(series_id)
        output = SignalOutput()
        observations = series.observations
        unit = series.unit
        if series.series_id == "WALCL":
            observations, unit = _scaled(observations, 1_000_000.0), "USD"
        output.series[f"fred:{series.series_id}"] = observations
        if card:
            output.add(
                series_card(
                    f"fred_{series.series_id.lower()}",
                    f"FRED {series.series_id}",
                    series.title,
                    observations,
                    unit,
                    max_age_days=series.max_age_days,
                    context=series.note,
                    today=sources.today,
                )
            )
        return output

    return run


# ── Yahoo prices ─────────────────────────────────────────────────


def yahoo_signal(symbol: str, title: str, *, unit: str = "USD", card: bool = True, note: str = "") -> SignalFn:
    """Daily closes for one symbol; the series is stored as ``yahoo:<SYMBOL>``."""

    def run(sources: SignalSources) -> SignalOutput:
        chart = sources.yahoo(symbol)
        output = SignalOutput()
        output.series[f"yahoo:{symbol}"] = chart.observations
        if card and chart.observations:
            context = _join(_pct_text("7d", chart.pct_delta(7)), _pct_text("30d", chart.pct_delta(30)), note)
            output.add(
                series_card(
                    f"yahoo_{symbol.lower().replace('=', '').replace('^', '').replace('-', '_')}",
                    f"Yahoo {symbol}",
                    title,
                    chart.observations,
                    unit,
                    max_age_days=4,
                    context=context,
                    today=sources.today,
                )
            )
        return output

    return run


# ── CBOE ─────────────────────────────────────────────────────────


def cboe_volatility_signal(*, indexes: Sequence[str] = ("VIX", "SKEW", "VVIX")) -> SignalFn:
    """VIX-family levels. Always loads VIX and VIX3M for the term-structure card."""
    notes = {
        "VIX": "30-day S&P 500 implied vol: <15 complacent, 15-25 normal, >30 fear",
        "VIX3M": "3-month S&P 500 implied vol",
        "SKEW": "tail-risk pricing: ~115 calm, >140 heavy crash hedging",
        "VVIX": "vol of vol: >110 means VIX options are bid, traders brace for a vol spike",
        "VIX9D": "9-day implied vol: event risk right in front of the market",
    }

    def run(sources: SignalSources) -> SignalOutput:
        output = SignalOutput()
        wanted = list(dict.fromkeys([*indexes, "VIX", "VIX3M"]))
        for symbol in wanted:
            try:
                history = sources.cboe.get_index_history(symbol)
            except Exception as exc:  # noqa: BLE001 — one index must not sink the rest
                output.notes.append(f"CBOE {symbol} unavailable: {type(exc).__name__}: {exc}")
                continue
            recent = history.observations[-400:]
            output.series[f"cboe:{symbol}"] = recent
            if symbol in indexes:
                source = "CBOE" if history.source == "cboe" else "Yahoo (CBOE fallback)"
                output.add(
                    series_card(f"cboe_{symbol.lower()}", source, symbol, recent, "pts",
                                max_age_days=5, context=notes.get(symbol, history.description),
                                today=sources.today)
                )
        if not output.series:
            raise RuntimeError("; ".join(output.notes) or "no CBOE index available")
        return output

    return run


def cboe_put_call_signal() -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        ratios = sources.cboe.get_put_call_ratios()
        output = SignalOutput()
        context = _join(
            f"total {ratios.total:.2f}" if ratios.total is not None else "",
            f"index {ratios.index:.2f}" if ratios.index is not None else "",
            "equity P/C ~0.5 = call-chasing complacency, >0.9 = fear; one-day reading, no trend",
        )
        output.add(
            make_card("cboe_equity_put_call", "CBOE", "Equity put/call ratio", ratios.equity, "x",
                      ratios.date, max_age_days=5, context=context, today=sources.today)
        )
        return output

    return run


def cboe_vx_futures_signal() -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        curve = sources.cboe.get_vx_futures()
        output = SignalOutput()
        if curve.m1 is None or curve.m2 is None:
            raise RuntimeError("VX settlement file has fewer than two monthly contracts")
        context = (
            f"{curve.state}: M1 {curve.m1.symbol} {curve.m1.settle:.2f} (exp {curve.m1.expiration}) "
            f"vs M2 {curve.m2.symbol} {curve.m2.settle:.2f}; negative = backwardation = stress"
        )
        output.add(
            make_card("cboe_vx_m1_m2", "CBOE VX futures", "VIX futures M2 over M1", curve.contango_pct,
                      "%", curve.date, max_age_days=5, deadband=0.5, context=context, today=sources.today)
        )
        return output

    return run


# ── NY Fed & Treasury ────────────────────────────────────────────


def nyfed_liquidity_signal() -> SignalFn:
    """ON RRP, SRF, SOFR and EFFR — each sub-fetch is independent."""

    def run(sources: SignalSources) -> SignalOutput:
        output = SignalOutput()
        nyfed = sources.nyfed
        try:
            rrp = nyfed.get_reverse_repo()
            output.series["nyfed:rrp"] = rrp.daily_totals
            output.add(
                series_card("nyfed_on_rrp", "NY Fed", "ON RRP usage", rrp.daily_totals, "USD",
                            max_age_days=5,
                            context=_join(
                                f"award rate {rrp.latest_rate:.2f}%" if rrp.latest_rate is not None else "",
                                f"{rrp.latest_counterparties} counterparties" if rrp.latest_counterparties is not None else "",
                                "cash parked at the Fed; near zero = the liquidity buffer is spent",
                            ),
                            today=sources.today)
            )
        except Exception as exc:  # noqa: BLE001
            output.notes.append(f"ON RRP unavailable: {type(exc).__name__}: {exc}")
        try:
            srf = nyfed.get_standing_repo()
            output.add(
                series_card("nyfed_srf", "NY Fed", "Standing repo facility usage", srf.daily_totals, "USD",
                            max_age_days=5,
                            context=f"45d peak {format_value(srf.peak_usd, 'USD')}; banks borrowing from the Fed. "
                                    "Normally ~0, sustained usage = repo stress",
                            today=sources.today)
            )
        except Exception as exc:  # noqa: BLE001
            output.notes.append(f"SRF unavailable: {type(exc).__name__}: {exc}")
        try:
            rates = nyfed.get_reference_rates()
            sofr, effr = rates.get("SOFR"), rates.get("EFFR")
            if effr is not None:
                output.series["nyfed:effr"] = (Observation(effr.date, effr.rate),)
                target = (
                    f"target range {effr.target_from:.2f}-{effr.target_to:.2f}%"
                    if effr.target_from is not None and effr.target_to is not None
                    else ""
                )
                output.add(
                    make_card("nyfed_effr", "NY Fed", "Effective Fed funds rate (EFFR)", effr.rate, "%",
                              effr.date, max_age_days=5,
                              context=_join(target, f"volume ${effr.volume_usd_bn:.0f}B" if effr.volume_usd_bn else ""),
                              today=sources.today)
                )
            if sofr is not None:
                history = [Observation(row.date, row.rate) for row in nyfed.get_rate_history("SOFR")]
                spread = (
                    f"SOFR-EFFR {(sofr.rate - effr.rate) * 100:+.0f}bp" if effr is not None else ""
                )
                tail = f"99th pct {sofr.percentile_99:.2f}%" if sofr.percentile_99 is not None else ""
                card = series_card(
                    "nyfed_sofr", "NY Fed", "SOFR", history, "%", max_age_days=5,
                    context=_join(spread, tail,
                                  f"volume ${sofr.volume_usd_bn:,.0f}B" if sofr.volume_usd_bn else "",
                                  "SOFR above EFFR / fat tail = collateral funding stress"),
                    today=sources.today,
                )
                output.add(card)
        except Exception as exc:  # noqa: BLE001
            output.notes.append(f"reference rates unavailable: {type(exc).__name__}: {exc}")
        if not output.cards:
            raise RuntimeError("; ".join(output.notes) or "NY Fed returned nothing")
        return output

    return run


def tga_signal() -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        tga = sources.fiscal.get_tga_balance()
        output = SignalOutput()
        output.series["treasury:tga"] = tga.observations
        output.add(
            series_card("treasury_tga", "Treasury DTS", "Treasury General Account (TGA)",
                        tga.observations, "USD", max_age_days=6,
                        context="government cash at the Fed: rising = liquidity drained from banks, "
                                "falling = Treasury spending cash back into the system",
                        today=sources.today)
        )
        return output

    return run


def auction_signal(term: str) -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        demand = sources.fiscal.get_auction_demand(term)
        latest = demand.latest
        average = demand.average_bid_to_cover
        output = SignalOutput()
        context = _join(
            f"high yield {latest.high_yield:.3f}%" if latest.high_yield is not None else "",
            f"vs prior auctions avg {average:.2f}x" if average is not None else "",
            f"change vs previous {demand.bid_to_cover_change:+.2f}" if demand.bid_to_cover_change is not None else "",
            f"indirect {latest.indirect_share:.0%}" if latest.indirect_share is not None else "",
            f"dealers left with {latest.dealer_share:.0%}" if latest.dealer_share is not None else "",
            "reopening" if latest.is_reopening else "",
        )
        key = demand.term.lower().replace("-year", "y")
        output.add(
            make_card(f"auction_{key}", "TreasuryDirect", f"{demand.term} Treasury auction bid-to-cover",
                      latest.bid_to_cover, "x", latest.auction_date, max_age_days=50,
                      context=context, today=sources.today)
        )
        return output

    return run


def fed_path_signal(*, horizons: Sequence[int] = (3, 6, 12)) -> SignalFn:
    """Fed funds futures implied rate at several horizons, anchored to EFFR when available."""

    def run(sources: SignalSources) -> SignalOutput:
        effr: float | None = None
        try:
            effr_rate = sources.nyfed.get_reference_rates().get("EFFR")
            effr = effr_rate.rate if effr_rate is not None else None
        except Exception:  # noqa: BLE001 — the path still works without the anchor
            effr = None
        path = sources.fed_funds.get_fed_rate_path(current_effr=effr, today=sources.today)
        output = SignalOutput()
        anchor = (
            f"vs EFFR {path.anchor_rate:.2f}%" if path.anchor_source == "effr"
            else f"vs front-month {path.anchor_rate:.2f}%"
        )
        seen: set[str] = set()
        for horizon in horizons:
            point = path.point_at(horizon)
            if point is None or point.month in seen:
                continue
            seen.add(point.month)
            moves = path.moves_priced(point)
            verdict = (
                f"{abs(moves):.1f} cuts priced" if moves <= -0.25
                else f"{moves:.1f} hikes priced" if moves >= 0.25
                else "no move priced"
            )
            output.add(
                make_card(
                    f"fed_path_{point.month}", f"Fed funds futures {point.symbol}",
                    f"Implied Fed funds rate, {point.month}", point.implied_rate, "%", point.as_of,
                    delta_7d=None if point.delta_7d_bp is None else point.delta_7d_bp / 100.0,
                    delta_30d=None if point.delta_30d_bp is None else point.delta_30d_bp / 100.0,
                    max_age_days=4,
                    context=f"{path.change_bp(point):+.0f}bp {anchor} = {verdict} (25bp steps); "
                            "100 minus futures price, monthly average rate",
                    today=sources.today,
                )
            )
        trough, peak = path.trough, path.peak
        if trough is not None and peak is not None:
            output.notes.append(
                f"Fed funds strip: {len(path.points)} contracts {path.points[0].month}..{path.points[-1].month}; "
                f"low {trough.implied_rate:.2f}% in {trough.month}, high {peak.implied_rate:.2f}% in {peak.month}."
            )
        return output

    return run


# ── CFTC positioning ─────────────────────────────────────────────


def cftc_tff_signal(market: str) -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        positioning = sources.cftc.get_financial_positioning(market, weeks=6)
        latest = positioning.latest
        output = SignalOutput()
        change_4w = positioning.lev_money_net_change(4)
        am_change = positioning.asset_mgr_net_change(1)
        context = _join(
            f"asset managers net {positioning.asset_mgr_net:+,}"
            + (f" (1w {am_change:+,})" if am_change is not None else ""),
            f"OI {latest.open_interest:,}",
            "leveraged funds = fast money (crowded shorts squeeze), asset managers = slow real money",
        )
        change_1w = positioning.lev_money_net_change(1)
        output.add(
            make_card(
                f"cftc_tff_{positioning.market.lower()}", "CFTC TFF",
                f"{TFF_MARKETS.get(positioning.market, ('', positioning.contract_name))[1]} futures: "
                "leveraged funds net", float(positioning.lev_money_net),
                "contracts", positioning.report_date,
                delta_7d=None if change_1w is None else float(change_1w),
                delta_30d=None if change_4w is None else float(change_4w),
                max_age_days=13,
                deadband=max(latest.open_interest * 0.002, 1.0),
                context=context, today=sources.today,
            )
        )
        return output

    return run


def cftc_cot_signal(commodity: str) -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        reports = sources.cftc.list_reports(CftcCotQuery(commodity_name=commodity, limit=6))
        if not reports:
            raise RuntimeError(f"no COT reports for {commodity}")
        latest = reports[0]
        output = SignalOutput()
        output.add(
            make_card(
                f"cftc_cot_{commodity.lower().replace(' ', '_')}", "CFTC COT",
                f"{commodity.title()} managed money net", float(latest.mm_net), "contracts",
                latest.report_date,
                delta_7d=float(latest.mm_net - reports[1].mm_net) if len(reports) > 1 else None,
                delta_30d=float(latest.mm_net - reports[4].mm_net) if len(reports) > 4 else None,
                max_age_days=13,
                deadband=max(latest.open_interest * 0.002, 1.0),
                context=_join(f"long {latest.mm_long:,} / short {latest.mm_short:,}",
                              f"OI {latest.open_interest:,}",
                              "speculative positioning; extremes mark crowded trades"),
                today=sources.today,
            )
        )
        return output

    return run


# ── Hyperliquid ──────────────────────────────────────────────────


def hyperliquid_funding_signal(coins: Sequence[str] = ("BTC", "ETH", "SOL")) -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        output = SignalOutput()
        today = sources.current_date().isoformat()
        for comparison in sources.hyperliquid.get_predicted_fundings(coins):
            average = comparison.average_annualized_pct
            if average is None:  # a coin listed with no venue quote: nothing to report
                continue
            venues = ", ".join(f"{venue.venue} {venue.annualized_pct:+.1f}%" for venue in comparison.venues)
            output.add(
                make_card(
                    f"funding_{comparison.coin.lower()}", "Hyperliquid predictedFundings",
                    f"{comparison.coin} perp funding, cross-venue average", average, "% ann.", today,
                    max_age_days=1,
                    context=_join(venues, "positive = longs pay shorts = leveraged long demand; live quote, no history"),
                    today=sources.today,
                )
            )
        return output

    return run


def hyperliquid_perp_signal(name: str, *, title: str | None = None) -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        asset = sources.hyperliquid.get_asset(name)
        output = SignalOutput()
        oi = asset.open_interest_usd
        funding = asset.funding_annualized_pct
        context = _join(
            f"24h {asset.change_24h_pct:+.1f}%" if asset.change_24h_pct is not None else "",
            f"funding {funding:+.1f}% ann." if funding is not None else "",
            f"OI {format_value(oi, 'USD')}" if oi is not None else "",
            f"24h volume {format_value(asset.day_notional_volume_usd, 'USD')}" if asset.day_notional_volume_usd else "",
            "trades 24x7, prices weekend and overnight news before the cash market opens" if asset.dex else "",
        )
        output.add(
            make_card(f"hl_perp_{asset.symbol.lower()}", "Hyperliquid",
                      title or f"{asset.symbol} perpetual mark price", asset.mark_price, "USD",
                      sources.current_date().isoformat(), max_age_days=1, context=context, today=sources.today)
        )
        return output

    return run


# ── DefiLlama ────────────────────────────────────────────────────


def stablecoin_signal() -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        supply = sources.defillama.get_stablecoin_supply()
        output = SignalOutput()
        breakdown = ", ".join(
            f"{asset.symbol} {format_value(asset.circulating_usd, 'USD')}"
            + (f" (7d {format_value(asset.delta_7d, 'USD', signed=True)})" if asset.delta_7d is not None else "")
            for asset in supply.top_assets[:2]
        )
        output.add(
            series_card("stablecoin_supply", "DefiLlama", "USD stablecoin supply", supply.observations,
                        "USD", max_age_days=3, deadband=supply.total_usd * 0.001,
                        context=_join(_pct_text("30d", supply.pct_30d), breakdown,
                                      "net mint = fiat entering crypto, net burn = capital leaving"),
                        today=sources.today)
        )
        return output

    return run


def defi_tvl_signal(chain: str | None = None) -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        tvl = sources.defillama.get_chain_tvl(chain)
        output = SignalOutput()
        label = "all chains" if tvl.chain == "all" else tvl.chain
        output.add(
            series_card(f"defi_tvl_{tvl.chain.lower()}", "DefiLlama", f"DeFi TVL ({label})",
                        tvl.observations, "USD", max_age_days=3,
                        context=_join(_pct_text("7d", tvl.pct_7d), _pct_text("30d", tvl.pct_30d),
                                      "capital at work on-chain; moves with token prices as well as flows"),
                        today=sources.today)
        )
        return output

    return run


# ── GPU spot ─────────────────────────────────────────────────────


def gpu_spot_signal(models: Sequence[str] = DEFAULT_MODELS) -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        snapshot = sources.gpu.get_spot_prices(models)
        output = SignalOutput()
        for quote in snapshot.quotes:
            if quote.venue == "vast.ai":
                spread = (
                    f"p25 ${quote.p25:.2f} / p75 ${quote.p75:.2f}"
                    if quote.p25 is not None and quote.p75 is not None else ""
                )
                sample = f"n={quote.n} offers ({quote.note})"
            else:
                spread = (
                    f"min ${quote.low:.2f} / max ${quote.high:.2f}"
                    if quote.low is not None and quote.high is not None else ""
                )
                free = f", {quote.n_available} free" if quote.n_available is not None else ""
                sample = f"n={quote.n} GPUs listed{free} ({quote.note})"
            thin = "THIN SAMPLE, indicative only" if quote.is_thin else "thin spot market, excludes hyperscaler contracts"
            output.add(
                make_card(
                    f"gpu_{quote.model.lower().replace(' ', '')}_{quote.venue.replace('.', '')}",
                    quote.venue, f"{quote.model} spot rental, median", quote.median, "USD/GPU-hr",
                    quote.as_of, max_age_days=1,
                    context=_join(spread, sample, thin + "; live ask, no history yet"),
                    today=sources.today,
                )
            )
        for label, message in snapshot.errors:
            output.notes.append(f"GPU spot {label}: {message}")
        output.notes.append(f"GPU spot caveat: {snapshot.caveat}")
        return output

    return run


# ── China ────────────────────────────────────────────────────────


def china_macro_signal() -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        snapshot = sources.china.get_snapshot()
        output = SignalOutput()
        bonds = snapshot.bond_yields
        if bonds is not None:
            output.series["china:cgb10y"] = bonds.ten_year
            slope = bonds.slope_10y_1y
            output.add(
                make_card("china_cgb_10y", "ChinaMoney", "China 10Y government bond yield",
                          bonds.yield_10y, "%", bonds.as_of,
                          delta_7d=bonds.delta_7d, delta_30d=bonds.delta_30d, max_age_days=10,
                          context=_join(
                              f"1Y {bonds.yield_1y:.2f}%" if bonds.yield_1y is not None else "",
                              f"10Y-1Y {slope:+.2f}pp" if slope is not None else "",
                              "falling = market prices weaker growth / deflation and more easing",
                          ),
                          today=sources.today, precision=3)
            )
        fixing = snapshot.fixing
        if fixing is not None:
            output.add(
                series_card("china_cny_fixing", "ChinaMoney / CFETS", "USD/CNY central parity (fixing)",
                            fixing.observations, "CNY", max_age_days=10, deadband=0.005,
                            context="PBoC's daily reference rate: higher = weaker yuan allowed",
                            today=sources.today, precision=4)
            )
        spread = snapshot.cnh_spread
        if spread is not None:
            gap = (
                f"fixing {fixing.usd_cny:.4f}, spot vs fixing {(spread.usd_cny - fixing.usd_cny) * 10_000:+.0f} pips"
                if fixing is not None else ""
            )
            output.add(
                make_card("china_cnh_cny_spread", "Yahoo CNH=X / CNY=X", "Offshore-onshore yuan spread (CNH - CNY)",
                          spread.spread_pips, "pips", spread.as_of, max_age_days=4, deadband=20.0, precision=0,
                          context=_join(f"USD/CNH {spread.usd_cnh:.4f} vs USD/CNY {spread.usd_cny:.4f}", gap,
                                        "positive = offshore yuan weaker = capital outflow pressure"),
                          today=sources.today)
            )
        for quote in snapshot.futures:
            change = quote.change_pct
            output.add(
                make_card(f"china_fut_{quote.code.lower()}", "Sina futures", f"{quote.name} continuous",
                          quote.last, quote.unit or "CNY", quote.date, max_age_days=10,
                          context=_join(
                              f"vs prev settle {change:+.2f}%" if change is not None else "",
                              f"OI {quote.open_interest:,.0f}" if quote.open_interest else "",
                              "onshore price of China construction and steel demand; live quote, no history",
                          ),
                          today=sources.today)
            )
        margin = snapshot.margin
        if margin is not None:
            output.add(
                series_card("china_margin_balance", "Eastmoney", "A-share margin financing balance",
                            margin.observations, "CNY", max_age_days=10,
                            context=_join(
                                f"{margin.share_of_float_pct:.2f}% of free float" if margin.share_of_float_pct is not None else "",
                                f"net buy latest day {format_value(margin.net_buy_cny, 'CNY', signed=True)}"
                                if margin.net_buy_cny is not None else "",
                                "retail leverage: rising = risk appetite, falling = deleveraging",
                            ),
                            today=sources.today)
            )
        connect = snapshot.stock_connect
        if connect is not None:
            if connect.southbound_net_cny is not None:
                output.notes.append(
                    f"Stock Connect southbound net buy today: {format_value(connect.southbound_net_cny, 'CNY', signed=True)}."
                )
            if connect.northbound_net_cny is None:
                output.notes.append(
                    "Stock Connect northbound net buying is no longer disclosed intraday (field arrives empty); skipped."
                )
        for label, message in snapshot.errors.items():
            output.notes.append(f"China {label} unavailable: {message}")
        if not output.cards:
            raise RuntimeError("; ".join(output.notes) or "no China macro data")
        return output

    return run


# ── equities: shorts & insiders ──────────────────────────────────


def finra_short_signal(ticker: str) -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        history = sources.finra.get_short_volume_history(ticker, days=5)
        latest = history[0]
        ratios = [row.short_ratio_pct for row in history if row.short_ratio_pct is not None]
        output = SignalOutput()
        average = sum(ratios) / len(ratios) if ratios else None
        oldest = history[-1].short_ratio_pct if len(history) > 1 else None
        output.add(
            make_card(
                f"finra_short_{latest.symbol.lower().replace('/', '_')}", "FINRA Reg SHO",
                f"{latest.symbol} short-sale volume ratio", latest.short_ratio_pct, "%", latest.date,
                delta_7d=(
                    round(latest.short_ratio_pct - oldest, 4)
                    if oldest is not None and latest.short_ratio_pct is not None and len(history) >= 5 else None
                ),
                max_age_days=5, deadband=3.0,
                context=_join(
                    f"{len(ratios)}-session avg {average:.1f}%" if average is not None else "",
                    f"short {latest.short_volume / 1e6:.1f}M of {latest.total_volume / 1e6:.1f}M shares",
                    "off-exchange volume only; 40-50% is normal market-making, not short interest",
                ),
                today=sources.today,
            )
        )
        return output

    return run


def form4_signal(ticker: str, *, filings: int = 10) -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        summary = sources.edgar.get_form4_trades(ticker, limit=filings)
        if summary.latest_filing_date is None:
            raise RuntimeError(f"no Form 4 filings parsed for {ticker}")
        output = SignalOutput()
        planned = summary.planned_sale_share
        output.add(
            make_card(
                f"form4_{summary.ticker.lower()}", "SEC EDGAR Form 4",
                f"{summary.ticker} insider open-market net (last {summary.filings_parsed} filings)",
                summary.net_usd, "USD", summary.latest_filing_date, max_age_days=60,
                context=_join(
                    f"buys {format_value(summary.total_buy_usd, 'USD')} in {len(summary.open_market_buys)} lines",
                    f"sales {format_value(summary.total_sell_usd, 'USD')} in {len(summary.open_market_sales)} lines",
                    f"{planned:.0%} of sales under 10b5-1 plans" if planned is not None else "",
                    "planned sales are routine; open-market BUYS are the rare, strong signal",
                ),
                today=sources.today,
            )
        )
        return output

    return run


# ── prediction markets ───────────────────────────────────────────


def polymarket_signal(query: str, *, label: str | None = None, max_markets: int = 1) -> SignalFn:
    """The most-traded Polymarket contract(s) matching ``query``, with probability trend."""

    def run(sources: SignalSources) -> SignalOutput:
        provider = sources.polymarket
        events = provider.search_events(query, limit=8)
        output = SignalOutput()
        candidates = []
        for event in events:
            market = event.primary_market()
            if market is None or market.yes_probability is None or market.closed:
                continue
            candidates.append((market.volume or 0.0, event, market))
        if not candidates:
            raise RuntimeError(f"no open Polymarket market matches {query!r}")
        # A contract pinned at 0% or 100% (a meeting days away, a deadline
        # about to lapse) carries no information however much it has traded;
        # prefer contracts the market is still undecided on.
        undecided = [item for item in candidates if 0.03 <= item[2].yes_probability <= 0.97]
        candidates = sorted(undecided or candidates, key=lambda item: item[0], reverse=True)
        for volume, event, market in candidates[: max(1, max_markets)]:
            delta_7d = delta_30d = None
            as_of = sources.current_date().isoformat()
            token = market.token_id_for("Yes")
            if token:
                try:
                    history = provider.get_price_history(token)
                    if history.latest_date:
                        as_of = history.latest_date
                    delta_7d = None if history.delta_7d is None else history.delta_7d * 100.0
                    delta_30d = None if history.delta_30d is None else history.delta_30d * 100.0
                except Exception as exc:  # noqa: BLE001 — the live price is still usable
                    output.notes.append(f"Polymarket history unavailable for {market.slug}: {type(exc).__name__}")
            title = market.question or event.title
            output.add(
                make_card(
                    # Sibling contracts share a long slug prefix, so the id uses the market id.
                    f"polymarket_{market.id or market.slug or event.slug}", "Polymarket",
                    f"{label + ': ' if label else ''}{title[:90]}", market.yes_probability * 100.0, "%",
                    as_of, delta_7d=delta_7d, delta_30d=delta_30d, max_age_days=3, deadband=1.0,
                    context=_join(f"volume {format_value(volume, 'USD')}",
                                  f"ends {market.end_date[:10]}" if market.end_date else "",
                                  "real-money probability; thin markets (<$100k) are indicative only"),
                    today=sources.today,
                )
            )
        return output

    return run


#: Probabilities outside this band are pinned: the market has made up its mind.
_UNDECIDED = (0.03, 0.97)

#: The most strikes one note lists (a daily Bitcoin range event has close to 200).
_KALSHI_NOTE_STRIKES = 40

_KALSHI_PREFERENCES = ("nearest", "volume")


def _kalshi_close(market: KalshiMarket) -> str:
    """When a market stops trading, as an ISO string ("" when Kalshi gives none)."""
    return market.close_time or market.expiration_time or ""


def _nearest_kalshi_event(priced: Sequence[KalshiMarket]) -> list[KalshiMarket]:
    """The priced markets of the open event that closes soonest.

    A series such as ``KXFED`` lists one event per meeting, more than a year
    out. Events nobody has traded yet are passed over when a traded one exists.
    Kalshi sends every close time in UTC ("…Z"), so the strings sort by time.
    """
    events: dict[str, list[KalshiMarket]] = {}
    for market in priced:
        events.setdefault(market.event_ticker, []).append(market)
    traded = [group for group in events.values() if any(market.volume for market in group)]

    def closes(group: list[KalshiMarket]) -> tuple[bool, str]:
        times = [close for close in map(_kalshi_close, group) if close]
        return (not times, min(times, default=""))  # events with no close time go last

    return min(traded or list(events.values()), key=closes)


def _kalshi_strike(market: KalshiMarket) -> float | None:
    """Where a market sits on its event's ladder.

    The lowest bucket of a range event ("$44,800 or below") has no floor, only
    a cap, so the cap stands in for it.
    """
    if market.floor_strike is not None:
        return market.floor_strike
    return _coerce_float(market.raw.get("cap_strike"))


def _kalshi_ladder(markets: Sequence[KalshiMarket]) -> list[KalshiMarket]:
    """An event's markets in reading order: by strike, else most likely first."""
    strikes = {market.ticker: _kalshi_strike(market) for market in markets}
    if all(strike is not None for strike in strikes.values()):
        # At equal strike the floor-less "or below" bucket comes first.
        return sorted(markets, key=lambda market: (strikes[market.ticker], market.floor_strike is not None, market.ticker))
    return sorted(markets, key=lambda market: (-(market.yes_probability or 0.0), market.ticker))


def _kalshi_ladder_text(markets: Sequence[KalshiMarket]) -> str:
    # Half-cent midpoints matter in the tails: 3.5% hike odds must not print as 4%.
    return ", ".join(
        f"{market.yes_sub_title or market.subtitle or market.ticker} "
        f"{f'{market.yes_probability * 100.0:.1f}'.rstrip('0').rstrip('.')}%"
        for market in markets
    )


def _kalshi_ladder_window(ladder: Sequence[KalshiMarket], chosen: KalshiMarket, width: int) -> list[KalshiMarket]:
    """At most ``width`` strikes around the quoted one: where the probability actually turns."""
    if len(ladder) <= width:
        return list(ladder)
    low, high = _UNDECIDED
    live = [index for index, market in enumerate(ladder) if low <= market.yes_probability <= high]
    center = ladder.index(chosen)
    first, last = (min(live), max(live)) if live else (center, center)
    # One pinned strike either side shows where the ladder flattens out. The
    # quoted strike is always inside, even when it is itself pinned.
    first, last = max(min(first, center) - 1, 0), min(max(last, center) + 1, len(ladder) - 1)
    if last - first + 1 > width:
        first = min(max(center - width // 2, first), last - width + 1)
        last = first + width - 1
    return list(ladder[first : last + 1])


def kalshi_signal(
    series_ticker: str,
    *,
    label: str,
    event_ticker: str | None = None,
    prefer: str = "nearest",
) -> SignalFn:
    """One open event of a Kalshi series: its most-traded undecided strike, with trend.

    A series holds one event per date — ``KXFED`` has every upcoming FOMC
    meeting, each with its own ladder of strikes. By default the card is about
    the **nearest** open event (the next meeting), never a contract a year out
    that happens to have traded more, and within it about the most-traded
    strike the market is still undecided on.

    ``event_ticker`` (``"KXFED-27MAR"``) reads that event instead of the
    nearest. ``prefer="volume"`` takes the single most-traded market — of the
    whole series, or of ``event_ticker`` when one is given — whatever its date
    and however pinned its price.

    Every open market is fetched (the listing is paginated), so no strike of
    the chosen event is missing. ``output.notes`` carries the event's ladder:
    every priced strike, or the 40 around the quoted one when there are more.
    """
    if prefer not in _KALSHI_PREFERENCES:
        raise ValueError(f"prefer must be one of {_KALSHI_PREFERENCES}, got {prefer!r}")
    wanted_event = (event_ticker or "").strip().upper() or None  # Kalshi tickers are upper case

    def run(sources: SignalSources) -> SignalOutput:
        provider = sources.kalshi
        markets = provider.list_all_markets(
            KalshiMarketQuery(series_ticker=series_ticker, event_ticker=wanted_event)
        )
        priced = [market for market in markets if market.yes_probability is not None]
        scope = f"event {wanted_event}" if wanted_event else "the series"
        if not priced:
            where = f"event {wanted_event} of Kalshi series {series_ticker}" if wanted_event else f"Kalshi series {series_ticker}"
            raise RuntimeError(f"{where} has no priced open market")
        output = SignalOutput()
        if prefer == "volume":
            market = max(priced, key=lambda item: item.volume or 0.0)
            event = [item for item in priced if item.event_ticker == market.event_ticker]
            choice = f"most-traded strike of {scope}"
        else:
            event = priced if wanted_event else _nearest_kalshi_event(priced)
            # A strike pinned at 0% or 100% says nothing however much it has
            # traded; quote one the market is still undecided on.
            low, high = _UNDECIDED
            undecided = [item for item in event if low <= item.yes_probability <= high]
            market = max(undecided or event, key=lambda item: item.volume or 0.0)
            which = "event" if wanted_event else "nearest open event"
            choice = f"most-traded {'undecided ' if undecided else ''}strike of {which} {market.event_ticker}"
        ladder = _kalshi_ladder(event)
        closes = _kalshi_close(market)[:10]
        if len(ladder) > 1:
            shown = _kalshi_ladder_window(ladder, market, _KALSHI_NOTE_STRIKES)
            listed = (
                f"all {len(ladder)} priced strikes" if len(shown) == len(ladder)
                else f"{len(shown)} of {len(ladder)} priced strikes around the quoted one"
            )
            output.notes.append(
                f"Kalshi {market.event_ticker}"
                + (f" (closes {closes})" if closes else "")
                + f", yes probability of {listed}: {_kalshi_ladder_text(shown)}."
            )
        delta_7d = delta_30d = None
        as_of = sources.current_date().isoformat()
        try:
            history = provider.get_candlesticks(market.ticker, series_ticker=series_ticker)
            if history.latest_date:
                as_of = history.latest_date
            delta_7d = None if history.delta_7d is None else history.delta_7d * 100.0
            delta_30d = None if history.delta_30d is None else history.delta_30d * 100.0
        except Exception as exc:  # noqa: BLE001
            output.notes.append(f"Kalshi history unavailable for {market.ticker}: {type(exc).__name__}")
        output.add(
            make_card(
                f"kalshi_{market.ticker.lower()}", "Kalshi",
                f"{label}: {(market.title or market.ticker)[:80]}", market.yes_probability * 100.0, "%",
                as_of, delta_7d=delta_7d, delta_30d=delta_30d, max_age_days=3, deadband=1.0,
                # The ladder is in the notes, whole: a card line is cut to
                # length, and half a number is worse than none.
                context=_join(market.ticker,
                              f"volume {market.volume:,.0f} contracts" if market.volume else "",
                              f"closes {closes}" if closes else "",
                              choice,
                              "CFTC-regulated event contract"
                              + ("; the event's other strikes are in the notes" if len(ladder) > 1 else "")),
                today=sources.today,
            )
        )
        return output

    return run


# ── sentiment ────────────────────────────────────────────────────


def fear_greed_signal() -> SignalFn:
    def run(sources: SignalSources) -> SignalOutput:
        snapshot = sources.fear_greed.get_index()
        output = SignalOutput()
        as_of = snapshot.timestamp[:10] if isinstance(snapshot.timestamp, str) else None
        output.add(
            make_card(
                "cnn_fear_greed", "CNN", "Fear & Greed index", snapshot.score, "pts",
                as_of or sources.current_date().isoformat(),
                delta_7d=None if snapshot.one_week_ago is None else snapshot.score - snapshot.one_week_ago,
                delta_30d=None if snapshot.one_month_ago is None else snapshot.score - snapshot.one_month_ago,
                max_age_days=4, deadband=3.0,
                context=f"{snapshot.rating}; 0 = extreme fear, 100 = extreme greed. Composite of 7 market gauges, "
                        "contrarian at the extremes",
                today=sources.today,
            )
        )
        return output

    return run


# ════════════════════════════════════════════════════════════════
# v2.0 — real-world prices
# ════════════════════════════════════════════════════════════════

# ── AI: token prices and multi-cloud GPU rates ───────────────────


def token_price_signal(*, per_family: int = DEFAULT_PER_FAMILY) -> SignalFn:
    """Frontier LLM list prices per million tokens: median, floor and flagship tier."""

    def run(sources: SignalSources) -> SignalOutput:
        snapshot = sources.openrouter.get_token_prices(per_family=per_family)
        output = SignalOutput()
        sample = (
            f"n={len(snapshot.models)} models from {len(snapshot.families)} labs "
            f"(of {snapshot.priced_count} priced in a catalogue of {snapshot.catalog_size})"
        )
        live = "list price, no history: a level, not a trend"
        median_in, median_out = snapshot.median_input, snapshot.median_output
        output.add(
            make_card(
                "openrouter_frontier_median", "OpenRouter",
                "Frontier LLM price, median blended (3:1 in:out)", snapshot.median_blended,
                "USD/1M tok", snapshot.as_of, max_age_days=1,
                context=_join(
                    f"median input ${median_in:.2f} / output ${median_out:.2f} per 1M tokens"
                    if median_in is not None and median_out is not None else "",
                    sample, live,
                ),
                today=sources.today,
            )
        )
        cheapest = snapshot.cheapest
        if cheapest is not None:
            output.add(
                make_card(
                    "openrouter_frontier_floor", "OpenRouter",
                    "Frontier LLM price, cheapest blended (3:1 in:out)", cheapest.blended_usd_per_mtok,
                    "USD/1M tok", snapshot.as_of, max_age_days=1,
                    context=_join(
                        f"{cheapest.model_id}: input ${cheapest.input_usd_per_mtok:.3f} / "
                        f"output ${cheapest.output_usd_per_mtok:.3f} per 1M tokens",
                        "the floor of the price war: where inference is a commodity", live,
                    ),
                    today=sources.today,
                )
            )
        flagships = snapshot.flagships
        if flagships:
            output.add(
                make_card(
                    "openrouter_flagship_median", "OpenRouter",
                    "Flagship LLM price, median blended across labs", snapshot.flagship_median_blended,
                    "USD/1M tok", snapshot.as_of, max_age_days=1,
                    context=_join(
                        ", ".join(f"{model.family} ${model.blended_usd_per_mtok:.2f}" for model in flagships),
                        "each lab's priciest recent model: pricing power at the top", live,
                    ),
                    today=sources.today,
                )
            )
        for family in snapshot.families:
            members = snapshot.by_family(family)
            output.notes.append(
                f"OpenRouter {family}: "
                + "; ".join(
                    f"{model.model_id} ${model.input_usd_per_mtok:g} in / ${model.output_usd_per_mtok:g} out"
                    + (f" (listed {model.created})" if model.created else "")
                    for model in members
                )
                + " per 1M tokens."
            )
        output.notes.append(f"Token price caveat: {snapshot.caveat}")
        return output

    return run


def gpu_cloud_signal(models: Sequence[str] = DEFAULT_CLOUD_MODELS, *, floor: bool = True) -> SignalFn:
    """Multi-cloud on-demand GPU price: the median cloud and (``floor``) the cheapest one."""

    def run(sources: SignalSources) -> SignalOutput:
        snapshot = sources.gpu_cloud.get_quotes(models)
        output = SignalOutput()
        for quote in snapshot.quotes:
            key = quote.model.lower().replace(" ", "")
            label = f"{quote.gpu_name} {quote.vram_gb}GB" if quote.vram_gb else quote.gpu_name
            sample = f"n={quote.n} in-stock offers from {quote.providers} clouds"
            thin = "THIN SAMPLE, indicative only" if quote.is_thin else ""
            stale = "feed flagged stale by its source" if quote.feed_stale else ""
            tail = "on-demand list prices, no history"
            output.add(
                make_card(
                    f"gpu_cloud_{key}_median", "UnitedCompute",
                    f"{label} multi-cloud on-demand, median", quote.median, "USD/GPU-hr",
                    quote.as_of, max_age_days=1,
                    context=_join(
                        f"min ${quote.low:.2f} ({quote.cheapest_provider}) / p25 ${quote.p25:.2f} / "
                        f"p75 ${quote.p75:.2f} / max ${quote.high:.2f}"
                        if None not in (quote.low, quote.p25, quote.p75, quote.high) else "",
                        sample, thin, stale, tail,
                    ),
                    today=sources.today,
                )
            )
            if floor:
                output.add(
                    make_card(
                        f"gpu_cloud_{key}_min", "UnitedCompute",
                        f"{label} multi-cloud on-demand, cheapest", quote.low, "USD/GPU-hr",
                        quote.as_of, max_age_days=1,
                        context=_join(
                            f"at {quote.cheapest_provider}",
                            f"datacenter median ${quote.datacenter_median:.2f}"
                            if quote.datacenter_median is not None else "",
                            f"community floor ${quote.community_low:.2f}"
                            if quote.community_low is not None else "",
                            sample, thin, stale, tail,
                        ),
                        today=sources.today,
                    )
                )
        for label, message in snapshot.errors:
            output.notes.append(f"GPU cloud {label}: {message}")
        output.notes.append(f"GPU cloud caveat: {snapshot.caveat}")
        return output

    return run


# ── crypto leverage, on-chain rates and mining ───────────────────


def crypto_oi_signal(coins: Sequence[str] = DEFAULT_COINS) -> SignalFn:
    """Perp open interest and OI-weighted funding across OKX, Bybit and Binance.

    A venue that is geo-blocked from this network is left out and named on
    every card; the signal only fails when no venue answers at all.
    """

    def run(sources: SignalSources) -> SignalOutput:
        aggregates = sources.crypto_oi.get_many(coins)
        output = SignalOutput()
        today = sources.current_date().isoformat()
        partial: dict[str, list[str]] = {}
        for coin, aggregate in aggregates.items():
            coverage = aggregate.coverage_note
            breakdown = ", ".join(
                f"{venue.venue} {format_value(venue.open_interest_usd, 'USD')}" for venue in aggregate.venues
            )
            output.add(
                make_card(
                    f"crypto_oi_{coin.lower()}", "OKX / Bybit / Binance",
                    f"{coin} perp open interest, aggregated", aggregate.total_open_interest_usd, "USD",
                    today, max_age_days=1,
                    context=_join(
                        coverage,
                        f"{aggregate.total_open_interest:,.0f} {coin}",
                        breakdown,
                        "leverage standing in the market; live quote, no history",
                    ),
                    today=sources.today,
                )
            )
            funding = aggregate.weighted_funding_annualized_pct
            if funding is not None:
                venues = ", ".join(
                    f"{venue.venue} {venue.funding_annualized_pct:+.1f}%"
                    for venue in aggregate.venues if venue.funding_annualized_pct is not None
                )
                output.add(
                    make_card(
                        f"crypto_oi_funding_{coin.lower()}", "OKX / Bybit / Binance",
                        f"{coin} perp funding, OI-weighted", funding, "% ann.", today, max_age_days=1,
                        context=_join(coverage, venues,
                                      "positive = longs pay shorts = leveraged long demand; live quote, no history"),
                        today=sources.today,
                    )
                )
            if aggregate.failures:
                partial.setdefault(coverage, []).append(coin)
        for coverage, affected in partial.items():
            output.notes.append(
                f"Crypto OI ({', '.join(affected)}): {coverage}. "
                "A total over fewer venues is not comparable with a full one."
            )
        return output

    return run


def defi_yield_signal() -> SignalFn:
    """Aave v3 / Compound v3 USDC and USDT supply APY on Ethereum, and their deposit-weighted rate."""

    def run(sources: SignalSources) -> SignalOutput:
        rates = sources.defi_yields.get_stablecoin_lending_rates()
        output = SignalOutput()
        today = sources.current_date().isoformat()
        weighted = rates.weighted_apy
        if weighted is not None:
            output.series["defi:stable_apy"] = (Observation(today, weighted),)
            output.add(
                make_card(
                    "defi_stable_supply_apy", "DefiLlama yields",
                    "DeFi stablecoin supply APY (Aave v3 + Compound v3, deposit-weighted)", weighted, "%",
                    today, delta_7d=rates.weighted_change_7d, delta_30d=rates.weighted_change_30d,
                    max_age_days=1, deadband=0.1,
                    context=_join(
                        ", ".join(f"{pool.label} {pool.apy_base:.2f}%" for pool in rates.pools),
                        f"deposits {format_value(rates.total_tvl_usd, 'USD')}",
                        "on-chain dollar rate, set by borrowing demand: rising = traders levering up",
                    ),
                    today=sources.today,
                )
            )
        for pool in rates.pools:
            output.add(
                make_card(
                    f"defi_apy_{pool.project.replace('-', '_')}_{pool.symbol.lower()}", "DefiLlama yields",
                    f"{pool.project} {pool.symbol} supply APY ({rates.chain})", pool.apy_base, "%",
                    today, delta_7d=pool.apy_change_7d, delta_30d=pool.apy_change_30d,
                    max_age_days=1, deadband=0.1,
                    context=_join(
                        f"deposits {format_value(pool.tvl_usd, 'USD')}",
                        f"30d mean {pool.apy_mean_30d:.2f}%" if pool.apy_mean_30d is not None else "",
                        f"plus {pool.apy_reward:.2f}% token incentives" if pool.apy_reward else "",
                        "base rate paid by borrowers, incentives excluded",
                    ),
                    today=sources.today,
                )
            )
        return output

    return run


def btc_mining_signal() -> SignalFn:
    """Bitcoin hashrate (7-day average), the next difficulty adjustment and the fee market."""

    def run(sources: SignalSources) -> SignalOutput:
        snapshot = sources.btc_mining.get_snapshot()
        output = SignalOutput()
        hashrate = snapshot.hashrate
        if hashrate is not None:
            output.series["btc:hashrate"] = hashrate.observations
            output.add(
                series_card(
                    "btc_hashrate", "mempool.space", "Bitcoin network hashrate (7d average)",
                    hashrate.observations, "EH/s", max_age_days=3,
                    context=_join(
                        _pct_text("7d", hashrate.pct_7d), _pct_text("30d", hashrate.pct_30d),
                        f"current estimate {hashrate.current_ehs:,.0f} EH/s" if hashrate.current_ehs else "",
                        "machines switched on: falling = mining stopped paying (miner capitulation)",
                    ),
                    today=sources.today,
                )
            )
        difficulty = snapshot.difficulty
        if difficulty is not None:
            output.add(
                make_card(
                    "btc_difficulty_next", "mempool.space", "Bitcoin next difficulty adjustment (expected)",
                    difficulty.change_pct, "%", difficulty.as_of, max_age_days=1, deadband=0.5,
                    context=_join(
                        f"retarget in {difficulty.remaining_blocks:,} blocks"
                        + (f" (~{difficulty.estimated_retarget_date})" if difficulty.estimated_retarget_date else "")
                        if difficulty.remaining_blocks is not None else "",
                        f"epoch {difficulty.progress_pct:.0f}% done" if difficulty.progress_pct is not None else "",
                        f"previous {difficulty.previous_change_pct:+.2f}%"
                        if difficulty.previous_change_pct is not None else "",
                        "positive = hashrate arrived faster than the last retarget assumed; live estimate",
                    ),
                    today=sources.today,
                )
            )
        fees = snapshot.fees
        if fees is not None:
            tiers = ", ".join(
                f"{label} {value:g}" for label, value in
                (("30min", fees.half_hour), ("1h", fees.hour), ("economy", fees.economy), ("floor", fees.minimum))
                if value is not None
            )
            output.add(
                make_card(
                    "btc_fee_fastest", "mempool.space", "Bitcoin next-block fee rate", fees.fastest,
                    "sat/vB", fees.as_of, max_age_days=1,
                    context=_join(
                        tiers,
                        "EMPTY MEMPOOL: no competition for block space" if fees.is_empty_mempool
                        else "light demand: a small premium buys the next block" if fees.fastest < 10
                        else "blocks are contested: on-chain demand is bidding for space",
                        "live quote, no history",
                    ),
                    today=sources.today,
                )
            )
        for label, message in snapshot.errors.items():
            output.notes.append(f"Bitcoin mining {label} unavailable: {message}")
        if not output.cards:
            raise RuntimeError("; ".join(output.notes) or "mempool.space returned nothing")
        return output

    return run


# ── gold in Shanghai, China futures ──────────────────────────────


def shanghai_gold_signal() -> SignalFn:
    """SGE Au99.99 and its premium over COMEX gold, in percent and USD per ounce."""

    def run(sources: SignalSources) -> SignalOutput:
        premium = sources.sge_gold.get_premium()
        sge = premium.sge
        output = SignalOutput()
        output.add(
            make_card(
                "sge_au9999", "Shanghai Gold Exchange (Eastmoney)", "SGE Au99.99 spot gold",
                sge.last, "CNY/g", sge.as_of, max_age_days=5, precision=2,
                context=_join(
                    f"vs prev close {sge.change_pct:+.2f}%" if sge.change_pct is not None else "",
                    f"= ${premium.sge_usd_per_oz:,.2f}/oz at USD/CNY {premium.usd_cny:.4f}",
                    f"last trade {sge.traded_at}",
                    "China's onshore gold price; live quote, no history",
                ),
                today=sources.today,
            )
        )
        pct = premium.premium_pct
        if pct < -0.3:
            regime = "DISCOUNT: China is not bidding for metal, the rally is someone else's"
        elif pct < 0.3:
            regime = "at parity: no pull from Chinese physical demand either way"
        elif pct < 1.0:
            regime = "modest premium: the normal pull of Chinese imports"
        else:
            regime = "ELEVATED premium: Chinese demand is outrunning import quotas"
        matching = (
            f"legs matched within {premium.leg_gap_seconds / 60.0:.0f} min of the Shanghai print"
            if premium.is_time_matched
            else f"LEGS {premium.leg_gap_seconds / 3600.0:.1f}h APART: indicative only"
        )
        legs = (
            f"SGE ${premium.sge_usd_per_oz:,.2f}/oz vs {premium.comex_symbol} "
            f"${premium.comex_usd_per_oz:,.2f}/oz at USD/CNY {premium.usd_cny:.4f}"
        )
        output.add(
            make_card(
                "shanghai_gold_premium", "SGE Au99.99 / Yahoo GC=F, CNY=X",
                "Shanghai gold premium over COMEX", pct, "%", sge.as_of, max_age_days=5, precision=3,
                context=_join(f"{premium.premium_usd:+,.2f} USD/oz", regime, matching, legs,
                              "vs front-month futures, not London spot; no history"),
                today=sources.today,
            )
        )
        output.add(
            make_card(
                "shanghai_gold_premium_usd", "SGE Au99.99 / Yahoo GC=F, CNY=X",
                "Shanghai gold premium over COMEX, per ounce", premium.premium_usd, "USD/oz",
                sge.as_of, max_age_days=5, precision=2,
                context=_join(f"{pct:+.3f}%", matching, legs, "positive = China pays more for metal; no history"),
                today=sources.today,
            )
        )
        if not premium.is_time_matched:
            output.notes.append(
                "Shanghai gold premium: no international bar within 30 minutes of the last Shanghai trade "
                f"({sge.traded_at}); the legs are {premium.leg_gap_seconds / 3600.0:.1f}h apart, so the premium is indicative."
            )
        return output

    return run


def china_futures_signal(codes: Sequence[str] = DEFAULT_CONTRACTS) -> SignalFn:
    """Main-contract China futures (freight ``EC``, lithium ``LC``, hogs ``LH``, rebar ``RB`` …)."""

    def run(sources: SignalSources) -> SignalOutput:
        board = sources.china_futures.get_quotes(codes)
        output = SignalOutput()
        for quote in board.quotes:
            change = quote.change_pct
            oi_change = quote.open_interest_change
            output.add(
                make_card(
                    f"cn_fut_{quote.code.lower()}", f"Eastmoney {quote.exchange}",
                    f"{quote.name} main contract ({quote.code})", quote.last, quote.unit, quote.as_of,
                    max_age_days=10,
                    context=_join(
                        f"vs prev settle {change:+.2f}%" if change is not None else "",
                        f"OI {quote.open_interest:,.0f}"
                        + (f" (d/d {oi_change:+,.0f})" if oi_change is not None else "")
                        if quote.open_interest is not None else "",
                        f"volume {quote.volume:,.0f}",
                        quote.prices,
                        "live quote, no history",
                    ),
                    today=sources.today,
                )
            )
        for label, message in board.errors.items():
            output.notes.append(f"China futures {label} dropped: {message}")
        return output

    return run


# ── real assets, housing, crowd forecasts ────────────────────────


def real_asset_signal(symbol: str) -> SignalFn:
    """One whitelisted real-asset proxy: ``TTF=F``, ``BDRY``, ``SRUUF``, ``U-UN.TO`` or ``^SKEW``."""

    def run(sources: SignalSources) -> SignalOutput:
        series = sources.real_assets.get_series(symbol)
        output = SignalOutput()
        output.series[f"yahoo:{series.symbol}"] = series.observations
        output.add(
            series_card(
                f"real_{series.info.key}", f"Yahoo {series.symbol}", series.title,
                series.observations, series.unit, max_age_days=series.info.max_age_days,
                context=_join(_pct_text("7d", series.pct_7d), _pct_text("30d", series.pct_30d), series.info.note),
                today=sources.today,
            )
        )
        return output

    return run


def zillow_signal(*, home_values: bool = True) -> SignalFn:
    """Zillow national rent (ZORI) and, with ``home_values``, home value (ZHVI): level and YoY rate."""

    def run(sources: SignalSources) -> SignalOutput:
        output = SignalOutput()
        fetchers = [("zori", sources.zillow.get_rent_index)]
        if home_values:
            fetchers.append(("zhvi", sources.zillow.get_home_value_index))
        for key, fetch in fetchers:
            try:
                series = fetch()
            except Exception as exc:  # noqa: BLE001 — rent and home values are independent files
                output.notes.append(f"Zillow {key.upper()} unavailable: {type(exc).__name__}: {exc}")
                continue
            yoy = series.yoy_series
            output.series[f"zillow:{key}"] = series.observations
            output.series[f"zillow:{key}_yoy"] = yoy
            mom, yoy_now = series.mom_pct, series.yoy_pct
            adjusted = "seasonally adjusted" if series.metric.seasonally_adjusted else "NOT seasonally adjusted"
            output.add(
                series_card(
                    f"zillow_{key}_yoy", f"Zillow {key.upper()}",
                    f"{series.metric.title}, year over year", yoy, "%", max_age_days=80,
                    context=_join(
                        f"level {format_value(series.latest_value, 'USD')}",
                        f"MoM {mom:+.2f}% ({adjusted})" if mom is not None else "",
                        series.metric.note,
                        "monthly: 30d change = this month's YoY rate minus last month's",
                    ),
                    today=sources.today,
                )
            )
            output.add(
                series_card(
                    f"zillow_{key}", f"Zillow {key.upper()}", series.metric.title,
                    series.observations, "USD", max_age_days=80,
                    context=_join(
                        f"YoY {yoy_now:+.2f}%" if yoy_now is not None else "",
                        f"MoM {mom:+.2f}% ({adjusted})" if mom is not None else "",
                        "monthly, published mid-month for the month before",
                    ),
                    today=sources.today,
                )
            )
        if not output.cards:
            raise RuntimeError("; ".join(output.notes) or "Zillow returned nothing")
        return output

    return run


def crowd_forecast_signal(query: str, *, label: str | None = None, max_markets: int = 2) -> SignalFn:
    """Crowd forecasts matching ``query`` (Manifold play money, Metaculus), to set against real money.

    Only open binary questions that publish a probability become cards.
    Metaculus questions arrive without one for anonymous clients: they are
    listed in the notes, never given a number.
    """

    def run(sources: SignalSources) -> SignalOutput:
        result = sources.forecast_crowd.search(query, limit=8)
        output = SignalOutput()
        priced = list(result.priced)
        low, high = _UNDECIDED
        undecided = [forecast for forecast in priced if low <= (forecast.probability or 0.0) <= high]
        for forecast in (undecided or priced)[: max(1, max_markets)]:
            source = "Manifold" if forecast.source == "manifold" else "Metaculus"
            money = "play-money (mana) market" if forecast.source == "manifold" else "community forecast"
            output.add(
                make_card(
                    f"{forecast.source}_{forecast.question_id}", source,
                    f"{label + ': ' if label else ''}{forecast.title[:90]}", forecast.probability * 100.0, "%",
                    forecast.updated_at or sources.current_date().isoformat(), max_age_days=14, deadband=1.0,
                    context=_join(
                        f"{forecast.forecasters:,} forecasters" if forecast.forecasters is not None else "",
                        "THIN, indicative only" if forecast.is_thin else "",
                        f"volume {forecast.volume:,.0f} mana" if forecast.volume else "",
                        f"closes {forecast.close_date}" if forecast.close_date else "",
                        f"{money}, NOT real money: a second opinion on a priced contract; no history",
                    ),
                    today=sources.today,
                )
            )
        withheld = [f for f in result.unpriced if f.source == "metaculus"]
        if withheld:
            listed = "; ".join(
                f"{forecast.title[:70]}"
                + (f" ({forecast.forecasters} forecasters)" if forecast.forecasters else "")
                for forecast in withheld[:3]
            )
            output.notes.append(f"{METACULUS_WITHHELD_NOTE}. Matching questions: {listed}.")
        for source, message in result.errors.items():
            output.notes.append(f"Crowd forecast source {source} unavailable: {message}")
        if not output.cards:
            raise RuntimeError(
                f"no open crowd forecast with a published probability matches {query!r}"
                + (f" ({'; '.join(output.notes)})" if output.notes else "")
            )
        return output

    return run


__all__ = [
    "SignalFn",
    "SignalOutput",
    "SignalSources",
    "auction_signal",
    "btc_mining_signal",
    "cboe_put_call_signal",
    "cboe_volatility_signal",
    "cboe_vx_futures_signal",
    "cftc_cot_signal",
    "cftc_tff_signal",
    "china_futures_signal",
    "china_macro_signal",
    "crowd_forecast_signal",
    "crypto_oi_signal",
    "defi_tvl_signal",
    "defi_yield_signal",
    "fear_greed_signal",
    "fed_path_signal",
    "finra_short_signal",
    "form4_signal",
    "fred_signal",
    "gpu_cloud_signal",
    "gpu_spot_signal",
    "hyperliquid_funding_signal",
    "hyperliquid_perp_signal",
    "kalshi_signal",
    "nyfed_liquidity_signal",
    "polymarket_signal",
    "real_asset_signal",
    "shanghai_gold_signal",
    "stablecoin_signal",
    "tga_signal",
    "token_price_signal",
    "yahoo_signal",
    "zillow_signal",
]

"""Deterministic signal cards: numbers computed in code, never by the model.

A language model handed thirty raw API payloads will misread at least one of
them: confuse a date, call a 0.001-point wiggle "rising", or quote a value
that is three weeks old as if it were live. A :class:`SignalCard` removes that
failure mode. Every card carries

* the latest value **with its data date** and a ``stale`` flag when that date
  is older than the source's normal publication cadence,
* 7-day and 30-day changes computed by one shared rule,
* a ``direction`` that only says "rising" or "falling" when the change clears
  a deadband — ``4.998% → 4.997%`` is ``flat``,
* one pre-rendered ``summary_line`` of roughly 150-250 characters, ready to
  paste into a prompt.

The second half of the module builds the *derived* cross-market cards (curve
slope, VIX term structure, copper/gold, credit proxies, CN-US spread, net
liquidity, the on-chain rate against SOFR, real money against crowd
forecasts). They are pure functions over dated observations, so the same
inputs always give the same card.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Sequence

from .providers._series import Observation, delta_over_days, parse_iso_date

RISING = "rising"
FALLING = "falling"
FLAT = "flat"
UNKNOWN = "unknown"

#: Units measured in percentage points, where the deadband is absolute.
_PERCENT_UNITS = {"%", "pp", "% SAAR", "% ann."}

#: Units that count things; rendered without decimals.
_COUNT_UNITS = {"contracts", "shares"}

#: Default deadbands. A move smaller than this is noise, not a direction.
PERCENT_DEADBAND = 0.02  # 2 basis points
BP_DEADBAND = 2.0
RELATIVE_DEADBAND = 0.005  # 0.5% of the level, for prices, ratios and amounts

#: A summary line is cut here so a list of cards stays prompt-sized.
MAX_SUMMARY_CHARS = 260


@dataclass(frozen=True)
class SignalCard:
    id: str
    source: str
    title: str
    latest: float | None
    unit: str
    as_of: str | None
    stale: bool
    delta_7d: float | None
    delta_30d: float | None
    direction: str  # "rising" | "falling" | "flat" | "unknown"
    context: str
    summary_line: str
    #: How old ``as_of`` may be before the card is flagged stale.
    max_age_days: int = 5

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


# ── formatting ───────────────────────────────────────────────────


def format_number(value: float | None, *, signed: bool = False) -> str:
    """Compact, stable rendering: ``1.23T``, ``885.7B``, ``3,402``, ``4.977``, ``0.0195``."""
    if value is None:
        return "n/a"
    sign = "+" if signed and value > 0 else ""
    magnitude = abs(value)
    if magnitude >= 1e12:
        return f"{sign}{value / 1e12:.2f}T"
    if magnitude >= 1e9:
        return f"{sign}{value / 1e9:.1f}B"
    if magnitude >= 1e6:
        return f"{sign}{value / 1e6:.1f}M"
    if magnitude >= 10_000:
        return f"{sign}{value:,.0f}"
    if magnitude >= 1_000:
        # Whole numbers (contract counts) stay whole; prices keep one decimal.
        return f"{sign}{value:,.0f}" if float(value).is_integer() else f"{sign}{value:,.1f}"
    if magnitude >= 100:
        return f"{sign}{value:.1f}"
    if magnitude >= 1:
        return f"{sign}{value:.2f}"
    if magnitude >= 0.01:
        return f"{sign}{value:.3f}"
    if magnitude == 0:
        return "0"
    return f"{sign}{value:.4f}"


def format_delta(value: float | None, unit: str, *, precision: int | None = None) -> str:
    """A signed change. Changes in a percentage are percentage *points*, never ``%``."""
    if unit == "%":
        if value is None:
            return "n/a"
        return f"{_fixed(value, precision, signed=True) if precision is not None else format_number(value, signed=True)}pp"
    return format_value(value, unit, signed=True, precision=precision)


def _fixed(value: float, precision: int, *, signed: bool = False) -> str:
    sign = "+" if signed and value > 0 else ""
    return f"{sign}{value:,.{precision}f}"


def format_value(
    value: float | None, unit: str, *, signed: bool = False, precision: int | None = None
) -> str:
    """Value with its unit. ``precision`` forces fixed decimals (FX rates, yields)."""
    if value is not None and precision is not None:
        text = _fixed(value, precision, signed=signed)
    elif value is not None and unit in _COUNT_UNITS and abs(value) < 1e6:
        text = _fixed(value, 0, signed=signed)  # counts are whole numbers
    else:
        text = format_number(value, signed=signed)
    if value is None or not unit:
        return text
    if unit == "USD":
        return f"-${text[1:]}" if text.startswith("-") else (f"+${text[1:]}" if text.startswith("+") else f"${text}")
    if unit in ("%", "x"):
        return f"{text}{unit}"
    return f"{text} {unit}"


# ── direction & freshness ────────────────────────────────────────


def default_deadband(latest: float | None, unit: str) -> float:
    """The smallest change worth calling a direction, for this unit and level."""
    if unit in _PERCENT_UNITS:
        return PERCENT_DEADBAND
    if unit == "bp":
        return BP_DEADBAND
    if latest is None:
        return 0.0
    return abs(latest) * RELATIVE_DEADBAND


def classify_direction(delta: float | None, deadband: float) -> str:
    """``flat`` inside the deadband — a 0.001-point move is never "rising"."""
    if delta is None:
        return UNKNOWN
    if abs(delta) < max(deadband, 0.0) or delta == 0:
        return FLAT
    return RISING if delta > 0 else FALLING


def is_stale(as_of: str | None, max_age_days: int, *, today: date | None = None) -> bool:
    """True when ``as_of`` is missing, unparseable or older than ``max_age_days``."""
    observed = parse_iso_date(as_of)
    if observed is None:
        return True
    reference = today or datetime.now(timezone.utc).date()
    return (reference - observed).days > max_age_days


def _summary(
    *,
    title: str,
    source: str,
    latest: float | None,
    unit: str,
    as_of: str | None,
    stale: bool,
    delta_7d: float | None,
    delta_30d: float | None,
    direction: str,
    context: str,
    precision: int | None = None,
) -> str:
    parts = [
        f"{title}: {format_value(latest, unit, precision=precision)} "
        f"(as of {as_of or 'unknown date'}, {source})"
    ]
    if delta_7d is not None:
        parts.append(f"7d {format_delta(delta_7d, unit, precision=precision)}")
    if delta_30d is not None:
        parts.append(f"30d {format_delta(delta_30d, unit, precision=precision)}")
    # With no change to measure there is no direction to report.
    parts.append("trend n/a" if direction == UNKNOWN else direction)
    line = " | ".join(parts)
    if stale:
        line = f"[STALE] {line}"
    if context:
        room = MAX_SUMMARY_CHARS - len(line) - 3
        if room >= 20:
            trimmed = context if len(context) <= room else context[: room - 1].rstrip() + "…"
            line = f"{line} | {trimmed}"
    return line


def make_card(
    card_id: str,
    source: str,
    title: str,
    latest: float | None,
    unit: str,
    as_of: str | None,
    *,
    delta_7d: float | None = None,
    delta_30d: float | None = None,
    max_age_days: int = 5,
    deadband: float | None = None,
    context: str = "",
    today: date | None = None,
    precision: int | None = None,
) -> SignalCard:
    """Build a card from already-computed numbers.

    ``direction`` comes from the 7-day change, or from the 30-day change when
    no 7-day change exists (monthly series). ``deadband`` is in the card's own
    unit; left unset it is 2bp for percentages and 0.5% of the level otherwise.
    ``precision`` fixes the decimals shown in ``summary_line`` (4 for an FX
    rate); the stored numbers are never rounded.
    """
    band = default_deadband(latest, unit) if deadband is None else deadband
    basis = delta_7d if delta_7d is not None else delta_30d
    # The 30-day window gets a proportionally wider band than the weekly one.
    direction = classify_direction(basis, band if delta_7d is not None else band * 2)
    as_of_text = as_of[:10] if isinstance(as_of, str) and len(as_of) >= 10 else as_of
    stale = is_stale(as_of_text, max_age_days, today=today)
    return SignalCard(
        id=card_id,
        source=source,
        title=title,
        latest=latest,
        unit=unit,
        as_of=as_of_text,
        stale=stale,
        delta_7d=delta_7d,
        delta_30d=delta_30d,
        direction=direction,
        context=context,
        summary_line=_summary(
            title=title,
            source=source,
            latest=latest,
            unit=unit,
            as_of=as_of_text,
            stale=stale,
            delta_7d=delta_7d,
            delta_30d=delta_30d,
            direction=direction,
            context=context,
            precision=precision,
        ),
        max_age_days=max_age_days,
    )


def series_card(
    card_id: str,
    source: str,
    title: str,
    observations: Sequence[Observation],
    unit: str,
    *,
    max_age_days: int = 5,
    deadband: float | None = None,
    context: str = "",
    today: date | None = None,
    precision: int | None = None,
) -> SignalCard | None:
    """A card straight from a dated series (oldest first). ``None`` if it is empty."""
    if not observations:
        return None
    latest = observations[-1]
    return make_card(
        card_id,
        source,
        title,
        latest.value,
        unit,
        latest.date,
        delta_7d=delta_over_days(observations, 7),
        delta_30d=delta_over_days(observations, 30),
        max_age_days=max_age_days,
        deadband=deadband,
        context=context,
        today=today,
        precision=precision,
    )


def format_cards_for_prompt(cards: Iterable[SignalCard], *, header: bool = True) -> str:
    """Render cards as one line each, with data dates and ``[STALE]`` badges.

    The output is meant to be pasted into a model prompt verbatim: every number
    was computed in code, so the model's job is to reason about the lines, not
    to recompute or re-date them.
    """
    lines = [f"- {card.summary_line}" for card in cards]
    if not lines:
        return "(no signal cards)"
    if not header:
        return "\n".join(lines)
    preamble = (
        "SIGNAL CARDS — values, dates, changes and directions are computed "
        "deterministically in code. Dates are data dates, not fetch time. "
        "[STALE] = older than the source's normal cadence; 'flat' = change inside the noise band."
    )
    return "\n".join([preamble, *lines])


# ── series alignment for derived cards ───────────────────────────


def align_series(
    legs: Sequence[Sequence[Observation]],
    *,
    max_fill_days: Sequence[int] | int = 4,
) -> list[tuple[str, tuple[float, ...]]]:
    """Join several series on date, forward-filling each leg a limited number of days.

    Markets keep different calendars (a US holiday is not a Chinese one, FRED
    lags a day, the Fed balance sheet is weekly), so a strict date intersection
    throws away most rows. Each leg may be carried forward up to its own
    ``max_fill_days``; a row exists only where every leg has a recent-enough
    value, so a leg that stopped updating ends the joined series instead of
    being silently repeated.
    """
    if not legs or any(not leg for leg in legs):
        return []
    fills = [max_fill_days] * len(legs) if isinstance(max_fill_days, int) else list(max_fill_days)
    if len(fills) != len(legs):
        raise ValueError("max_fill_days must match the number of series")
    lookups = [{row.date: row.value for row in leg} for leg in legs]
    all_dates = sorted({row.date for leg in legs for row in leg})
    last_seen: list[tuple[date, float] | None] = [None] * len(legs)
    rows: list[tuple[str, tuple[float, ...]]] = []
    for iso in all_dates:
        current = parse_iso_date(iso)
        if current is None:
            continue
        # Record every leg's print for this date before judging the row: a leg
        # that is missing today must not hide another leg's observation from
        # the dates that follow.
        for index, lookup in enumerate(lookups):
            if iso in lookup:
                last_seen[index] = (current, lookup[iso])
        values: list[float] = []
        for index in range(len(lookups)):
            seen = last_seen[index]
            if seen is None or (current - seen[0]) > timedelta(days=fills[index]):
                break
            values.append(seen[1])
        else:
            rows.append((iso, tuple(values)))
    return rows


def combine_series(
    legs: Sequence[Sequence[Observation]],
    combine,
    *,
    max_fill_days: Sequence[int] | int = 4,
) -> tuple[Observation, ...]:
    """Apply ``combine(*values)`` to each aligned row; rows it rejects (``None``) are dropped."""
    combined: list[Observation] = []
    for iso, values in align_series(legs, max_fill_days=max_fill_days):
        try:
            value = combine(*values)
        except ZeroDivisionError:
            continue
        if value is not None:
            combined.append(Observation(iso, float(value)))
    return tuple(combined)


# ── derived cross-market cards ───────────────────────────────────


def _regime(value: float, bands: Sequence[tuple[float, str]], above: str) -> str:
    """First label whose upper bound ``value`` is below; ``above`` past the last."""
    for upper, label in bands:
        if value < upper:
            return label
    return above


def curve_2s10s_card(
    spread: Sequence[Observation], *, source: str = "FRED T10Y2Y", today: date | None = None
) -> SignalCard | None:
    """10Y minus 2Y Treasury yield, in percentage points."""
    if not spread:
        return None
    level = spread[-1].value
    regime = _regime(
        level,
        ((-0.05, "INVERTED: short rates above long, the classic pre-recession shape"),
         (0.25, "flat curve: little term premium"),
         (1.0, "normally sloped")),
        "steep: market prices easing ahead or demands term premium",
    )
    lows = [row.value for row in spread[-260:]]
    context = f"{regime}; 1y range {min(lows):+.2f} to {max(lows):+.2f}pp. Re-steepening from inversion is the late-cycle warning"
    return series_card("2s10s", source, "2s10s Treasury curve slope", spread, "pp",
                       max_age_days=6, context=context, today=today)


def breakeven_inflation_card(
    breakeven: Sequence[Observation], *, source: str = "FRED T10YIE", today: date | None = None
) -> SignalCard | None:
    if not breakeven:
        return None
    regime = _regime(
        breakeven[-1].value,
        ((1.8, "below target: market prices disinflation"), (2.5, "anchored near the Fed's 2% goal")),
        "elevated: market doubts inflation returns to 2%",
    )
    return series_card("breakeven_10y", source, "10Y breakeven inflation", breakeven, "%",
                       max_age_days=6, context=f"{regime}; bond-market-implied average CPI over 10 years", today=today)


def real_yield_card(
    real_yield: Sequence[Observation], *, source: str = "FRED DFII10", today: date | None = None
) -> SignalCard | None:
    if not real_yield:
        return None
    regime = _regime(
        real_yield[-1].value,
        ((0.0, "negative: money is free in real terms, bullish gold and duration"),
         (1.0, "low"), (2.0, "positive")),
        "restrictive: highest real cost of money, headwind for gold and long-duration assets",
    )
    return series_card("real_yield_10y", source, "10Y TIPS real yield", real_yield, "%",
                       max_age_days=6, context=regime, today=today)


def hy_oas_card(
    oas: Sequence[Observation], *, source: str = "FRED BAMLH0A0HYM2", today: date | None = None
) -> SignalCard | None:
    if not oas:
        return None
    regime = _regime(
        oas[-1].value,
        ((3.5, "tight: credit market sees little default risk"), (5.0, "normal"), (8.0, "stressed")),
        "crisis-level spreads",
    )
    window = [row.value for row in oas[-260:]]
    return series_card("hy_oas", source, "US high-yield OAS", oas, "%",
                       max_age_days=6,
                       context=f"{regime}; 1y range {min(window):.2f}-{max(window):.2f}%. Widening leads equity drawdowns",
                       today=today)


def vix_term_structure_card(
    vix: Sequence[Observation],
    vix3m: Sequence[Observation],
    *,
    source: str = "CBOE",
    flat_band: float = 0.02,
    today: date | None = None,
) -> SignalCard | None:
    """VIX / VIX3M. Above 1 = backwardation = stress being paid for *now*."""
    ratio = combine_series([vix, vix3m], lambda near, far: near / far if far > 0 else None, max_fill_days=0)
    if not ratio:
        return None
    level = ratio[-1].value
    if level > 1.0 + flat_band:
        state = "BACKWARDATION: near-term vol above 3-month, acute stress"
    elif level < 1.0 - flat_band:
        state = "contango: near-term vol below 3-month, the calm default"
    else:
        state = "flat term structure: transition zone"
    near = {row.date: row.value for row in vix}
    far = {row.date: row.value for row in vix3m}
    as_of = ratio[-1].date
    context = f"{state}; VIX {near[as_of]:.2f} vs VIX3M {far[as_of]:.2f}"
    return series_card("vix_term_structure", source, "VIX / VIX3M term structure", ratio, "x",
                       max_age_days=5, deadband=0.02, context=context, today=today)


def ratio_card(
    card_id: str,
    title: str,
    numerator: Sequence[Observation],
    denominator: Sequence[Observation],
    *,
    source: str,
    scale: float = 1.0,
    unit: str = "x",
    max_age_days: int = 5,
    context: str = "",
    today: date | None = None,
) -> SignalCard | None:
    series = combine_series(
        [numerator, denominator], lambda top, bottom: top / bottom * scale if bottom else None
    )
    if not series:
        return None
    return series_card(card_id, source, title, series, unit,
                       max_age_days=max_age_days, context=context, today=today)


def copper_gold_card(
    copper: Sequence[Observation], gold: Sequence[Observation], *, source: str = "Yahoo HG=F/GC=F", today: date | None = None
) -> SignalCard | None:
    """Copper ($/lb) over gold ($/oz), x1000. Growth metal against fear metal."""
    return ratio_card(
        "copper_gold", "Copper / Gold ratio (x1000)", copper, gold, source=source, scale=1000.0,
        context="growth metal vs fear metal: rising = market prices stronger industrial demand, "
                "falling = defensive; tends to lead the 10Y yield",
        today=today,
    )


def gold_silver_card(
    gold: Sequence[Observation], silver: Sequence[Observation], *, source: str = "Yahoo GC=F/SI=F", today: date | None = None
) -> SignalCard | None:
    series = combine_series([gold, silver], lambda top, bottom: top / bottom if bottom else None)
    if not series:
        return None
    regime = _regime(
        series[-1].value,
        ((60.0, "low: silver rich, reflation / risk-on"), (80.0, "normal range")),
        "high: silver cheap to gold, defensive or deflationary pricing",
    )
    return series_card("gold_silver", source, "Gold / Silver ratio", series, "x",
                       context=f"{regime}; ounces of silver per ounce of gold", today=today)


def hyg_ief_card(
    hyg: Sequence[Observation], ief: Sequence[Observation], *, source: str = "Yahoo HYG/IEF", today: date | None = None
) -> SignalCard | None:
    """Junk-bond ETF over 7-10Y Treasury ETF: a tradable, intraday credit-risk proxy."""
    return ratio_card(
        "hyg_ief", "HYG / IEF credit proxy", hyg, ief, source=source,
        context="junk bonds vs Treasuries: falling = credit risk being sold (risk-off), "
                "rising = credit outperforming; updates intraday, unlike OAS",
        today=today,
    )


def cn_us_10y_spread_card(
    china_10y: Sequence[Observation],
    us_10y: Sequence[Observation],
    *,
    source: str = "ChinaMoney / FRED DGS10",
    today: date | None = None,
) -> SignalCard | None:
    """China 10Y minus US 10Y government yield, in percentage points."""
    series = combine_series([china_10y, us_10y], lambda china, us: china - us, max_fill_days=5)
    if not series:
        return None
    level = series[-1].value
    regime = (
        "NEGATIVE: US yields above China's, carry favors dollars and pressures the yuan"
        if level < 0
        else "positive: China yields above US, supportive for the yuan"
    )
    context = f"{regime}; CGB 10Y {china_10y[-1].value:.2f}% vs UST 10Y {us_10y[-1].value:.2f}%"
    return series_card("cn_us_10y_spread", source, "CN-US 10Y yield spread", series, "pp",
                       max_age_days=6, context=context, today=today)


def net_liquidity_card(
    tga_usd: Sequence[Observation],
    rrp_usd: Sequence[Observation],
    fed_assets_usd: Sequence[Observation] | None = None,
    *,
    today: date | None = None,
) -> SignalCard | None:
    """US dollar liquidity from the Treasury's cash pile and the Fed's reverse repo.

    With the Fed balance sheet supplied this is the standard net-liquidity
    measure, *Fed assets − TGA − ON RRP*: reserves actually available to
    markets. Without it the card reports the drain itself (*TGA + ON RRP*),
    whose direction reads the other way round — the context says which.
    """
    if not tga_usd or not rrp_usd:
        return None
    tga_latest, rrp_latest = tga_usd[-1].value, rrp_usd[-1].value
    legs_text = f"TGA {format_value(tga_latest, 'USD')} + ON RRP {format_value(rrp_latest, 'USD')}"
    if fed_assets_usd:
        series = combine_series(
            [fed_assets_usd, tga_usd, rrp_usd],
            lambda assets, tga, rrp: assets - tga - rrp,
            max_fill_days=[9, 5, 5],
        )
        if series:
            context = (
                f"Fed assets {format_value(fed_assets_usd[-1].value, 'USD')} minus {legs_text}; "
                "rising = more reserves for markets (risk-asset tailwind)"
            )
            return series_card("us_net_liquidity", "FRED WALCL / Treasury DTS / NY Fed",
                               "US net liquidity (Fed assets - TGA - ON RRP)", series, "USD",
                               max_age_days=9, context=context, today=today)
    series = combine_series([tga_usd, rrp_usd], lambda tga, rrp: tga + rrp, max_fill_days=5)
    if not series:
        return None
    context = (
        f"{legs_text}; cash held out of the banking system. Rising = liquidity DRAINED "
        "from markets, falling = liquidity released"
    )
    return series_card("us_liquidity_drain", "Treasury DTS / NY Fed",
                       "US liquidity drain (TGA + ON RRP)", series, "USD",
                       max_age_days=6, context=context, today=today)


def defi_sofr_spread_card(
    defi_apy: Sequence[Observation],
    sofr: Sequence[Observation],
    *,
    source: str = "DefiLlama yields / FRED SOFR",
    today: date | None = None,
) -> SignalCard | None:
    """On-chain stablecoin supply APY minus SOFR, in percentage points.

    What a dollar earns lent to crypto borrowers over what it earns lent
    against Treasuries. The on-chain rate is set by borrowing demand alone, so
    the spread is the price of leverage with the risk-free rate taken out.
    """
    series = combine_series([defi_apy, sofr], lambda defi, risk_free: defi - risk_free, max_fill_days=5)
    if not series:
        return None
    level = series[-1].value
    regime = _regime(
        level,
        ((-0.5, "BELOW the risk-free rate: nobody is borrowing dollars on-chain, leverage demand is dead"),
         (1.0, "in line with the risk-free rate: little on-chain leverage demand"),
         (4.0, "above the risk-free rate: traders are paying up to borrow dollars")),
        "far above the risk-free rate: a leverage boom, the late stage of a crypto rally",
    )
    context = f"{regime}; DeFi supply APY {defi_apy[-1].value:.2f}% vs SOFR {sofr[-1].value:.2f}%"
    return series_card("defi_sofr_spread", source, "DeFi stablecoin supply APY minus SOFR", series, "pp",
                       max_age_days=3, context=context, today=today)


def forecast_gap_card(
    market: SignalCard | None,
    crowd: SignalCard | None,
    *,
    card_id: str = "market_vs_crowd",
    title: str = "Real money minus crowd forecast",
    today: date | None = None,
) -> SignalCard | None:
    """Real-money probability minus a crowd forecast of the same event, in percentage points.

    Both inputs are probability cards in percent (a Polymarket or Kalshi card
    and a Manifold one). The gap is only meaningful when the two questions
    resolve on the same terms and date, which code cannot check: the context
    names both contracts so the reader can.
    """
    if market is None or crowd is None or market.latest is None or crowd.latest is None:
        return None
    if market.unit != "%" or crowd.unit != "%":
        raise ValueError("forecast_gap_card needs two probability cards in percent")
    gap = market.latest - crowd.latest
    if abs(gap) < 5.0:
        verdict = "money and crowd agree"
    elif gap > 0:
        verdict = "money prices it HIGHER than the crowd believes"
    else:
        verdict = "money prices it LOWER than the crowd believes"
    dates = [value for value in (market.as_of, crowd.as_of) if value]
    context = (
        f"{verdict}; {market.source} {market.latest:.1f}% ({market.title[:60]}) vs "
        f"{crowd.source} {crowd.latest:.1f}% ({crowd.title[:60]}). "
        "Check both resolve on the same terms before reading the gap"
    )
    return make_card(card_id, f"{market.source} / {crowd.source}", title, gap, "pp",
                     min(dates) if dates else None, max_age_days=min(market.max_age_days, crowd.max_age_days),
                     deadband=5.0, context=context, today=today)

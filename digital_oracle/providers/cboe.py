"""CBOE volatility and tail-risk pricing: VIX family, put/call ratios, VX futures.

Three keyless CBOE surfaces, each answering a different question:

* index history CSVs (``VIX``, ``VIX3M``, ``VIX9D``, ``SKEW``, ``VVIX``) — how
  much the options market charges for protection, and for *tail* protection;
* the daily market-statistics file — whether option buyers are reaching for
  puts or calls (equity put/call ratio);
* the VX futures settlement file — what volatility is priced at for each
  future month (M1/M2 term structure).

If the CBOE CDN challenges the request, index history falls back to Yahoo's
chart endpoint (``^VIX``, ``^VIX3M``, ``^SKEW`` …).
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date, timedelta
from io import StringIO
from typing import Any, Mapping, Protocol

from digital_oracle.cache import TTLCache
from digital_oracle.http import HttpClientError, JsonHttpClient, TextHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._series import Observation, delta_over_days, parse_iso_date, parse_us_date, sorted_observations
from ._yahoo_chart import fetch_chart
from .base import ProviderError, ProviderParseError, SignalProvider

CBOE_INDEX_HISTORY_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices"
CBOE_DAILY_OPTIONS_URL = "https://cdn.cboe.com/data/us/options/market_statistics/daily"
CBOE_VX_SETTLEMENT_URL = "https://www.cboe.com/us/futures/market_statistics/settlement/csv"

CBOE_TTL_SECONDS = 900.0

#: Index symbols with a daily history CSV, and what each one prices.
CBOE_INDEXES: dict[str, str] = {
    "VIX": "30-day implied volatility of the S&P 500",
    "VIX3M": "3-month implied volatility of the S&P 500",
    "VIX9D": "9-day implied volatility of the S&P 500",
    "VIX6M": "6-month implied volatility of the S&P 500",
    "VIX1Y": "1-year implied volatility of the S&P 500",
    "SKEW": "price of S&P 500 tail risk (100 = none; 150+ = heavy crash hedging)",
    "VVIX": "implied volatility of VIX options (vol of vol)",
}

#: VIX / VIX3M within this distance of 1.0 is called flat, not a regime.
TERM_STRUCTURE_FLAT_BAND = 0.02

_MONTHLY_VX = re.compile(r"^VX/[FGHJKMNQUVXZ]\d{1,2}$")


class CboeHttpClient(JsonHttpClient, TextHttpClient, Protocol):
    pass


@dataclass(frozen=True)
class CboeIndexSeries:
    symbol: str
    description: str
    source: str  # "cboe" | "yahoo"
    observations: tuple[Observation, ...]

    @property
    def latest_value(self) -> float:
        return self.observations[-1].value

    @property
    def latest_date(self) -> str:
        return self.observations[-1].date

    @property
    def delta_7d(self) -> float | None:
        return delta_over_days(self.observations, 7)

    @property
    def delta_30d(self) -> float | None:
        return delta_over_days(self.observations, 30)

    def value_on(self, iso_date: str) -> float | None:
        for row in reversed(self.observations):
            if row.date == iso_date:
                return row.value
            if row.date < iso_date:
                break
        return None


@dataclass(frozen=True)
class CboeVixTermStructure:
    as_of: str
    vix: float
    vix3m: float
    source: str
    #: VIX / VIX3M history on common dates, oldest first.
    ratio_history: tuple[Observation, ...] = ()

    @property
    def ratio(self) -> float:
        return self.vix / self.vix3m

    @property
    def spread(self) -> float:
        """VIX3M minus VIX, in vol points (positive = contango)."""
        return self.vix3m - self.vix

    @property
    def state(self) -> str:
        """``contango`` (calm: near vol below far), ``backwardation`` (stress) or ``flat``."""
        return classify_term_structure(self.ratio)

    @property
    def ratio_delta_7d(self) -> float | None:
        return delta_over_days(self.ratio_history, 7)

    @property
    def ratio_delta_30d(self) -> float | None:
        return delta_over_days(self.ratio_history, 30)


def classify_term_structure(ratio: float, *, flat_band: float = TERM_STRUCTURE_FLAT_BAND) -> str:
    if ratio > 1.0 + flat_band:
        return "backwardation"
    if ratio < 1.0 - flat_band:
        return "contango"
    return "flat"


@dataclass(frozen=True)
class CboePutCallRatios:
    date: str
    total: float | None
    index: float | None
    equity: float | None
    etp: float | None
    vix: float | None
    spx: float | None
    all_ratios: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True)
class CboeVxContract:
    symbol: str  # e.g. "VX/F7"
    expiration: str
    settle: float


@dataclass(frozen=True)
class CboeVxCurve:
    date: str
    contracts: tuple[CboeVxContract, ...]  # monthly contracts, nearest first

    @property
    def m1(self) -> CboeVxContract | None:
        return self.contracts[0] if self.contracts else None

    @property
    def m2(self) -> CboeVxContract | None:
        return self.contracts[1] if len(self.contracts) > 1 else None

    @property
    def m2_m1_spread(self) -> float | None:
        if self.m1 is None or self.m2 is None:
            return None
        return self.m2.settle - self.m1.settle

    @property
    def contango_pct(self) -> float | None:
        """M2 over M1, in percent (positive = contango, negative = backwardation)."""
        if self.m1 is None or self.m2 is None or self.m1.settle == 0:
            return None
        return (self.m2.settle / self.m1.settle - 1.0) * 100.0

    @property
    def state(self) -> str | None:
        pct = self.contango_pct
        if pct is None:
            return None
        if pct > 1.0:
            return "contango"
        if pct < -1.0:
            return "backwardation"
        return "flat"


def parse_index_csv(text: str, *, symbol: str) -> tuple[Observation, ...]:
    """Parse a CBOE history CSV (``DATE,OPEN,HIGH,LOW,CLOSE`` or ``DATE,<SYMBOL>``)."""
    if not isinstance(text, str) or not text.strip():
        raise ProviderParseError(f"empty CBOE history for {symbol}")
    try:
        reader = iter(list(csv.reader(StringIO(text.lstrip("﻿")))))
    except csv.Error as exc:  # binary / NUL bytes raise on Python 3.10
        raise ProviderParseError(f"unexpected CBOE history for {symbol}: not CSV ({exc})") from exc
    header = [cell.strip().upper() for cell in next(reader, [])]
    if not header or header[0] != "DATE" or len(header) < 2:
        raise ProviderParseError(f"unexpected CBOE history header for {symbol}: {header[:3]!r}")
    value_index = header.index("CLOSE") if "CLOSE" in header else len(header) - 1
    rows: list[Observation] = []
    for row in reader:
        if len(row) <= value_index:
            continue
        iso = parse_us_date(row[0])
        value = _coerce_float(row[value_index].strip())
        if iso is None or value is None:
            continue
        rows.append(Observation(iso, value))
    if not rows:
        raise ProviderParseError(f"CBOE history for {symbol} has no rows")
    return sorted_observations(rows)


def parse_daily_options(payload: Any, *, day: str) -> CboePutCallRatios:
    if not isinstance(payload, Mapping):
        raise ProviderParseError("expected CBOE daily statistics to be an object")
    ratios = payload.get("ratios")
    if not isinstance(ratios, list):
        raise ProviderParseError("expected CBOE daily statistics.ratios to be a list")
    found: dict[str, float] = {}
    for item in ratios:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip().upper()
        value = _coerce_float(item.get("value"))
        if name and value is not None:
            found[name] = value

    def pick(*needles: str) -> float | None:
        for name, value in found.items():
            if all(needle in name for needle in needles):
                return value
        return None

    result = CboePutCallRatios(
        date=day,
        total=pick("TOTAL PUT/CALL"),
        index=found.get("INDEX PUT/CALL RATIO"),
        equity=found.get("EQUITY PUT/CALL RATIO"),
        etp=pick("EXCHANGE TRADED PRODUCTS"),
        vix=pick("(VIX)"),
        spx=pick("SPX"),
        all_ratios=tuple(found.items()),
    )
    if result.total is None and result.equity is None:
        raise ProviderParseError("CBOE daily statistics carry no put/call ratios")
    return result


def parse_vx_settlement(text: str, *, day: str) -> CboeVxCurve:
    """Monthly VX contracts from a settlement CSV (weeklies and minis dropped)."""
    if not isinstance(text, str):
        raise ProviderParseError("expected VX settlement CSV text")
    try:
        reader = iter(list(csv.reader(StringIO(text.lstrip("﻿")))))
    except csv.Error as exc:  # binary / NUL bytes raise on Python 3.10
        raise ProviderParseError(f"unexpected VX settlement file for {day}: not CSV ({exc})") from exc
    header = [cell.strip().lower() for cell in next(reader, [])]
    if len(header) < 4 or header[0] != "product":
        raise ProviderParseError(f"unexpected VX settlement header: {header[:4]!r}")
    contracts: list[CboeVxContract] = []
    for row in reader:
        if len(row) < 4 or row[0].strip().upper() != "VX":
            continue
        symbol = row[1].strip().upper()
        if not _MONTHLY_VX.match(symbol):
            continue
        expiration = parse_iso_date(row[2].strip())
        settle = _coerce_float(row[3].strip())
        if expiration is None or settle is None or settle <= 0:
            continue
        contracts.append(CboeVxContract(symbol, expiration.isoformat(), settle))
    contracts.sort(key=lambda contract: contract.expiration)
    return CboeVxCurve(date=day, contracts=tuple(contracts))


def _not_published(exc: HttpClientError) -> bool:
    """CBOE answers 403/404 for a date it has no file for (weekend, holiday, today)."""
    return exc.status in (403, 404)


class CboeProvider(SignalProvider):
    provider_id = "cboe"
    display_name = "CBOE Volatility & Options Statistics"
    capabilities = ("volatility_index", "vix_term_structure", "put_call_ratio", "vx_futures")

    def __init__(
        self,
        http_client: CboeHttpClient | None = None,
        *,
        fallback_client: JsonHttpClient | None = None,
        cache: TTLCache | None = None,
        allow_yahoo_fallback: bool = True,
    ) -> None:
        self.http_client: CboeHttpClient = http_client or UrllibJsonClient()
        #: Used for the Yahoo fallback; defaults to the primary client.
        self.fallback_client: JsonHttpClient = fallback_client or self.http_client
        self.cache = cache if cache is not None else TTLCache()
        self.allow_yahoo_fallback = allow_yahoo_fallback

    # ── index history ────────────────────────────────────────────

    def get_index_history(self, symbol: str = "VIX") -> CboeIndexSeries:
        """Daily closes for a CBOE index (``VIX``, ``VIX3M``, ``SKEW``, ``VVIX`` …)."""
        cleaned = symbol.strip().upper().lstrip("^")
        if not cleaned or not cleaned.isalnum():
            raise ValueError(f"invalid CBOE index symbol: {symbol!r}")
        return self.cache.get_or_call(
            ("index", cleaned), CBOE_TTL_SECONDS, lambda: self._fetch_index(cleaned)
        )

    def _fetch_index(self, symbol: str) -> CboeIndexSeries:
        description = CBOE_INDEXES.get(symbol, symbol)
        try:
            text = self.http_client.get_text(f"{CBOE_INDEX_HISTORY_URL}/{symbol}_History.csv")
            return CboeIndexSeries(symbol, description, "cboe", parse_index_csv(text, symbol=symbol))
        except (HttpClientError, ProviderParseError) as primary_error:
            if not self.allow_yahoo_fallback:
                raise
            try:
                chart = fetch_chart(self.fallback_client, f"^{symbol}", range_="1y")
            except (HttpClientError, ProviderError) as fallback_error:
                raise ProviderError(
                    f"CBOE history for {symbol} failed ({primary_error}) and so did the "
                    f"Yahoo fallback ({fallback_error})"
                ) from primary_error
            if not chart.observations:
                raise ProviderParseError(f"Yahoo fallback for ^{symbol} has no history") from primary_error
            return CboeIndexSeries(symbol, description, "yahoo", chart.observations)

    def get_vix_term_structure(self) -> CboeVixTermStructure:
        """VIX vs VIX3M: contango is the calm default, backwardation is stress.

        Backwardation (VIX above VIX3M) means the market pays more for
        protection *now* than for protection later — it has historically
        appeared only in acute sell-offs.
        """
        vix = self.get_index_history("VIX")
        vix3m = self.get_index_history("VIX3M")
        far = {row.date: row.value for row in vix3m.observations}
        ratios = [
            Observation(row.date, row.value / far[row.date])
            for row in vix.observations
            if row.date in far and far[row.date] > 0
        ]
        if not ratios:
            raise ProviderParseError("VIX and VIX3M share no dates")
        as_of = ratios[-1].date
        return CboeVixTermStructure(
            as_of=as_of,
            vix=vix.value_on(as_of) or vix.latest_value,
            vix3m=far[as_of],
            source=vix.source if vix.source == vix3m.source else f"{vix.source}+{vix3m.source}",
            ratio_history=tuple(ratios[-260:]),
        )

    # ── put/call ratios ──────────────────────────────────────────

    def get_put_call_ratios(
        self, day: str | None = None, *, lookback_days: int = 7
    ) -> CboePutCallRatios:
        """Daily put/call ratios (total, index, equity, ETP, VIX, SPX).

        Without ``day`` the most recent published session is used, walking back
        up to ``lookback_days`` over weekends and holidays. The equity ratio is
        the sentiment gauge: ~0.5 is complacent, >0.9 is fearful.
        """
        start = parse_iso_date(day) if day else date.today()
        if start is None:
            raise ValueError(f"invalid date: {day!r}")
        attempts = 1 if day else max(1, lookback_days + 1)
        last_error: Exception | None = None
        for back in range(attempts):
            candidate = start - timedelta(days=back)
            if not day and candidate.weekday() >= 5:
                continue
            iso = candidate.isoformat()
            try:
                return self.cache.get_or_call(
                    ("putcall", iso), 6 * 3600.0, lambda iso=iso: self._fetch_put_call(iso)
                )
            except HttpClientError as exc:
                if not _not_published(exc):
                    raise
                last_error = exc
        raise ProviderError(
            f"no CBOE daily statistics published in the {attempts} days up to {start.isoformat()}"
        ) from last_error

    def _fetch_put_call(self, iso: str) -> CboePutCallRatios:
        payload = self.http_client.get_json(f"{CBOE_DAILY_OPTIONS_URL}/{iso}_daily_options")
        return parse_daily_options(payload, day=iso)

    # ── VX futures ───────────────────────────────────────────────

    def get_vx_futures(self, day: str | None = None, *, lookback_days: int = 7) -> CboeVxCurve:
        """Settlement prices of the monthly VIX futures, nearest expiry first.

        The file for the current session only fills in after the close, so the
        latest date carrying at least two monthly contracts is used.
        """
        start = parse_iso_date(day) if day else date.today()
        if start is None:
            raise ValueError(f"invalid date: {day!r}")
        attempts = 1 if day else max(1, lookback_days + 1)
        for back in range(attempts):
            candidate = start - timedelta(days=back)
            if not day and candidate.weekday() >= 5:
                continue
            iso = candidate.isoformat()
            try:
                curve = self.cache.get_or_call(
                    ("vx", iso), CBOE_TTL_SECONDS, lambda iso=iso: self._fetch_vx(iso)
                )
            except HttpClientError as exc:
                if not _not_published(exc):
                    raise
                continue
            if len(curve.contracts) >= 2 or day:
                return curve
        raise ProviderError(
            f"no VX settlement file with monthly contracts in the {attempts} days up to {start.isoformat()}"
        )

    def _fetch_vx(self, iso: str) -> CboeVxCurve:
        text = self.http_client.get_text(CBOE_VX_SETTLEMENT_URL, params={"dt": iso})
        return parse_vx_settlement(text, day=iso)

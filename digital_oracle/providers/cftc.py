from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Mapping, Protocol

from digital_oracle.cache import TTLCache
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_int as _coerce_int_or_none
from .base import ProviderParseError, SignalProvider

CFTC_SODA_URL = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
#: Traders in Financial Futures (futures only): who holds equity-index, rates,
#: FX, VIX and bitcoin futures — dealers, asset managers, leveraged funds.
CFTC_TFF_URL = "https://publicreporting.cftc.gov/resource/gpe5-46if.json"

#: The report is published once a week (Friday, for the prior Tuesday), so a
#: long TTL loses nothing.
TFF_TTL_SECONDS = 6 * 3600.0

#: Trading-desk shorthand → (CFTC contract market code, readable name). Codes
#: are stable identifiers; contract *names* get renamed ("UST 10Y NOTE" used to
#: be "10-YEAR U.S. TREASURY NOTES").
TFF_MARKETS: dict[str, tuple[str, str]] = {
    "ES": ("13874A", "E-mini S&P 500"),
    "NQ": ("209742", "E-mini Nasdaq-100"),
    "ZN": ("043602", "10Y Treasury Note"),
    "ZT": ("042601", "2Y Treasury Note"),
    "DX": ("098662", "US Dollar Index"),
    "6J": ("097741", "Japanese Yen"),
    "6E": ("099741", "Euro FX"),
    "VX": ("1170E1", "VIX Futures"),
    "BTC": ("133741", "Bitcoin (CME)"),
}

_TFF_ALIASES = {
    "SP500": "ES", "S&P500": "ES", "S&P 500": "ES", "SPX": "ES",
    "NASDAQ": "NQ", "NASDAQ100": "NQ", "NASDAQ-100": "NQ", "NDX": "NQ",
    "10Y": "ZN", "TY": "ZN", "UST10Y": "ZN", "2Y": "ZT", "UST2Y": "ZT",
    "DXY": "DX", "USD": "DX", "DOLLAR": "DX",
    "JPY": "6J", "YEN": "6J", "EUR": "6E", "EURO": "6E",
    "VIX": "VX", "BITCOIN": "BTC",
}

_TFF_COLUMNS = (
    "market_and_exchange_names",
    "contract_market_name",
    "cftc_contract_market_code",
    "report_date_as_yyyy_mm_dd",
    "open_interest_all",
    "dealer_positions_long_all",
    "dealer_positions_short_all",
    "asset_mgr_positions_long",
    "asset_mgr_positions_short",
    "lev_money_positions_long",
    "lev_money_positions_short",
    "other_rept_positions_long",
    "other_rept_positions_short",
    "change_in_asset_mgr_long",
    "change_in_asset_mgr_short",
    "change_in_lev_money_long",
    "change_in_lev_money_short",
)


class CftcHttpClient(JsonHttpClient, Protocol):
    pass


# Columns this provider reads. The dataset mixes naming styles (some columns end
# in ``_all``, some do not, some have a doubled underscore) — these are the names
# the API actually serves. Requesting them explicitly keeps the payload small and
# turns a future rename into an HTTP 400 instead of silently zeroed positions.
_SELECT_COLUMNS = (
    "market_and_exchange_names",
    "report_date_as_yyyy_mm_dd",
    "commodity_name",
    "open_interest_all",
    "prod_merc_positions_long",
    "prod_merc_positions_short",
    "swap_positions_long_all",
    "swap__positions_short_all",
    "swap__positions_spread_all",
    "m_money_positions_long_all",
    "m_money_positions_short_all",
    "m_money_positions_spread",
    "other_rept_positions_long",
    "other_rept_positions_short",
    "other_rept_positions_spread",
)

#: Extra weeks fetched beyond ``limit`` so holidays and late reports don't leave
#: the result short.
_WINDOW_PADDING_WEEKS = 4
#: Socrata's per-request row ceiling.
_WINDOW_ROW_LIMIT = 50000


def _coerce_int(value: object) -> int:
    """Coerce to int, defaulting to 0 for COT positioning fields."""
    return _coerce_int_or_none(value) or 0


def _position(record: Mapping[str, Any], *names: str) -> int:
    """First present column among ``names``, as an int (0 when all are absent)."""
    for name in names:
        value = _coerce_int_or_none(record.get(name))
        if value is not None:
            return value
    return 0


def _coerce_str(value: object) -> str:
    if value is None:
        return ""
    return str(value)


@dataclass(frozen=True)
class CftcCotQuery:
    commodity_name: str | None = None  # e.g. "GOLD", "CRUDE OIL", "S&P 500"
    limit: int = 10
    primary_only: bool = True  # keep only highest-OI contract per date


@dataclass(frozen=True)
class CftcCotReport:
    market_name: str
    report_date: str
    commodity: str
    # Producer/Merchant
    prod_long: int
    prod_short: int
    # Swap Dealer
    swap_long: int
    swap_short: int
    swap_spread: int
    # Managed Money (speculative)
    mm_long: int
    mm_short: int
    mm_spread: int
    # Other Reportable
    other_long: int
    other_short: int
    other_spread: int
    # Open Interest
    open_interest: int

    @property
    def mm_net(self) -> int:
        """Net speculative (managed money) position."""
        return self.mm_long - self.mm_short

    @property
    def prod_net(self) -> int:
        """Net commercial (producer/merchant) position."""
        return self.prod_long - self.prod_short


def _parse_report(record: Mapping[str, Any]) -> CftcCotReport:
    raw_date = _coerce_str(record.get("report_date_as_yyyy_mm_dd"))
    # Socrata may return ISO timestamps like "2026-03-04T00:00:00.000"
    report_date = raw_date[:10] if raw_date else ""

    # The second name in each pair is the spelling this provider used to read.
    # Those columns never existed upstream — the fields parsed as 0 — and are
    # only kept so recorded snapshots in the old shape still load.
    return CftcCotReport(
        market_name=_coerce_str(record.get("market_and_exchange_names")),
        report_date=report_date,
        commodity=_coerce_str(record.get("commodity_name")),
        prod_long=_position(record, "prod_merc_positions_long", "prod_merc_positions_long_all"),
        prod_short=_position(record, "prod_merc_positions_short", "prod_merc_positions_short_all"),
        swap_long=_position(record, "swap_positions_long_all"),
        swap_short=_position(record, "swap__positions_short_all"),
        swap_spread=_position(record, "swap__positions_spread_all"),
        mm_long=_position(record, "m_money_positions_long_all"),
        mm_short=_position(record, "m_money_positions_short_all"),
        mm_spread=_position(record, "m_money_positions_spread", "m_money_positions_spread_all"),
        other_long=_position(record, "other_rept_positions_long", "other_rept_positions_long_all"),
        other_short=_position(record, "other_rept_positions_short", "other_rept_positions_short_all"),
        other_spread=_position(record, "other_rept_positions_spread", "other_rept_positions_spread_all"),
        open_interest=_position(record, "open_interest_all"),
    )


@dataclass(frozen=True)
class CftcFinancialReport:
    """One week of the Traders in Financial Futures report for one contract."""

    market: str  # shorthand used to ask for it, e.g. "ES"
    contract_name: str
    market_name: str
    report_date: str
    open_interest: int
    dealer_long: int
    dealer_short: int
    asset_mgr_long: int
    asset_mgr_short: int
    lev_money_long: int
    lev_money_short: int
    other_long: int
    other_short: int
    #: Week-over-week change as published by the CFTC (``None`` when absent).
    asset_mgr_net_change: int | None = None
    lev_money_net_change: int | None = None

    @property
    def asset_mgr_net(self) -> int:
        """Net position of asset managers (pensions, mutual funds, insurers)."""
        return self.asset_mgr_long - self.asset_mgr_short

    @property
    def lev_money_net(self) -> int:
        """Net position of leveraged funds (hedge funds, CTAs)."""
        return self.lev_money_long - self.lev_money_short

    @property
    def dealer_net(self) -> int:
        return self.dealer_long - self.dealer_short


@dataclass(frozen=True)
class CftcFinancialPositioning:
    """Latest TFF positioning plus recent history, newest first."""

    market: str
    contract_name: str
    reports: tuple[CftcFinancialReport, ...]

    @property
    def latest(self) -> CftcFinancialReport:
        return self.reports[0]

    @property
    def report_date(self) -> str:
        return self.reports[0].report_date

    @property
    def asset_mgr_net(self) -> int:
        return self.reports[0].asset_mgr_net

    @property
    def lev_money_net(self) -> int:
        return self.reports[0].lev_money_net

    def _change(self, published: int | None, attribute: str, weeks: int) -> int | None:
        if weeks == 1 and published is not None:
            return published
        if len(self.reports) <= weeks:
            return None
        return getattr(self.reports[0], attribute) - getattr(self.reports[weeks], attribute)

    def asset_mgr_net_change(self, weeks: int = 1) -> int | None:
        return self._change(self.reports[0].asset_mgr_net_change, "asset_mgr_net", weeks)

    def lev_money_net_change(self, weeks: int = 1) -> int | None:
        return self._change(self.reports[0].lev_money_net_change, "lev_money_net", weeks)


def _net_change(record: Mapping[str, Any], long_name: str, short_name: str) -> int | None:
    long_change = _coerce_int_or_none(record.get(long_name))
    short_change = _coerce_int_or_none(record.get(short_name))
    if long_change is None or short_change is None:
        return None
    return long_change - short_change


def _parse_financial_report(record: Mapping[str, Any], *, market: str) -> CftcFinancialReport:
    raw_date = _coerce_str(record.get("report_date_as_yyyy_mm_dd"))
    return CftcFinancialReport(
        market=market,
        contract_name=_coerce_str(record.get("contract_market_name")),
        market_name=_coerce_str(record.get("market_and_exchange_names")),
        report_date=raw_date[:10] if raw_date else "",
        open_interest=_position(record, "open_interest_all"),
        dealer_long=_position(record, "dealer_positions_long_all"),
        dealer_short=_position(record, "dealer_positions_short_all"),
        asset_mgr_long=_position(record, "asset_mgr_positions_long"),
        asset_mgr_short=_position(record, "asset_mgr_positions_short"),
        lev_money_long=_position(record, "lev_money_positions_long"),
        lev_money_short=_position(record, "lev_money_positions_short"),
        other_long=_position(record, "other_rept_positions_long"),
        other_short=_position(record, "other_rept_positions_short"),
        asset_mgr_net_change=_net_change(record, "change_in_asset_mgr_long", "change_in_asset_mgr_short"),
        lev_money_net_change=_net_change(record, "change_in_lev_money_long", "change_in_lev_money_short"),
    )


def resolve_tff_market(market: str) -> tuple[str, str, str]:
    """``"es"`` / ``"S&P 500"`` / ``"13874A"`` → (shorthand, CFTC code, name)."""
    cleaned = market.strip().upper()
    if not cleaned:
        raise ValueError("market is required")
    key = _TFF_ALIASES.get(cleaned, cleaned)
    if key in TFF_MARKETS:
        code, name = TFF_MARKETS[key]
        return key, code, name
    for shorthand, (code, name) in TFF_MARKETS.items():
        if cleaned == code:
            return shorthand, code, name
    if cleaned.replace("+", "").isalnum() and any(ch.isdigit() for ch in cleaned):
        # An unlisted but well-formed CFTC contract market code.
        return cleaned, cleaned, cleaned
    raise ValueError(
        f"unknown financial futures market {market!r}; use one of {', '.join(TFF_MARKETS)} "
        "or a CFTC contract market code"
    )


@dataclass
class CftcCotProvider(SignalProvider):
    provider_id: str = "cftc_cot"
    display_name: str = "CFTC Commitments of Traders"
    capabilities: tuple[str, ...] = ("positioning", "financial_positioning")
    http_client: CftcHttpClient = field(default_factory=UrllibJsonClient)
    cache: TTLCache = field(default_factory=TTLCache, repr=False, compare=False)

    def get_financial_positioning(
        self, market: str = "ES", *, weeks: int = 8
    ) -> CftcFinancialPositioning:
        """Asset managers vs leveraged funds in a financial future (TFF report).

        ``market`` is desk shorthand — ``ES`` (S&P 500), ``NQ`` (Nasdaq-100),
        ``ZN`` (10Y Treasury), ``ZT`` (2Y), ``DX`` (dollar index), ``6J`` (yen),
        ``6E`` (euro), ``VX`` (VIX), ``BTC`` (CME bitcoin) — or a raw CFTC
        contract market code. Returns the latest ``weeks`` reports, newest first.

        Asset managers are slow, long-biased real money; leveraged funds are the
        fast money that gets squeezed. The two disagreeing is the signal.
        """
        shorthand, code, name = resolve_tff_market(market)
        limit = max(2, weeks)
        params = {
            "$select": ",".join(_TFF_COLUMNS),
            "$where": f"cftc_contract_market_code='{code}'",
            "$order": "report_date_as_yyyy_mm_dd DESC",
            "$limit": limit,
        }

        def fetch() -> tuple[CftcFinancialReport, ...]:
            # Parsed inside the cached call: an empty or malformed answer raises
            # here and is therefore never cached for the six-hour TTL.
            payload = self.http_client.get_json(CFTC_TFF_URL, params=params)
            if not isinstance(payload, list):
                raise ProviderParseError("expected CFTC TFF response to be a JSON array")
            reports: list[CftcFinancialReport] = []
            for record in payload:
                if not isinstance(record, Mapping):
                    raise ProviderParseError("expected each CFTC TFF record to be a JSON object")
                reports.append(_parse_financial_report(record, market=shorthand))
            reports = [report for report in reports if report.report_date]
            if not reports:
                raise ProviderParseError(f"CFTC TFF returned no reports for {shorthand} ({code})")
            reports.sort(key=lambda report: report.report_date, reverse=True)
            if reports[0].open_interest <= 0:
                raise ProviderParseError(f"CFTC TFF report for {shorthand} carries no open interest")
            return tuple(reports)

        reports = self.cache.get_or_call(("tff", shorthand, code, limit), TFF_TTL_SECONDS, fetch)
        return CftcFinancialPositioning(
            market=shorthand,
            contract_name=reports[0].contract_name or name,
            reports=reports,
        )

    def list_reports(self, query: CftcCotQuery | None = None) -> list[CftcCotReport]:
        """Fetch disaggregated COT reports, newest first.

        With ``primary_only`` (the default) the result is one report per report
        date — the contract with the highest open interest — for the latest
        ``limit`` dates. A commodity name usually covers several contracts
        (GOLD and MICRO GOLD; dozens for NATURAL GAS), so every contract in the
        date window is fetched before the primary is chosen; taking the first
        ``limit`` rows instead would pick among an arbitrary subset.

        With ``primary_only=False`` the raw rows are returned, ``limit`` of them.
        """
        if query is None:
            query = CftcCotQuery()

        name = query.commodity_name.strip().upper() if query.commodity_name else ""
        name_filter = None
        if name:
            escaped = name.replace("'", "''")
            name_filter = f"commodity_name like '%{escaped}%'"

        if not query.primary_only:
            params: dict[str, object] = {
                "$order": "report_date_as_yyyy_mm_dd DESC",
                "$limit": query.limit,
            }
            if name_filter:
                params["$where"] = name_filter
            return self._parse_reports(self.http_client.get_json(CFTC_SODA_URL, params=params))

        limit = max(1, query.limit)
        cutoff = date.today() - timedelta(weeks=limit + _WINDOW_PADDING_WEEKS)
        window_filter = f"report_date_as_yyyy_mm_dd >= '{cutoff.isoformat()}T00:00:00.000'"
        params = {
            "$select": ",".join(_SELECT_COLUMNS),
            "$order": "report_date_as_yyyy_mm_dd DESC",
            "$limit": _WINDOW_ROW_LIMIT,
            "$where": f"{name_filter} AND {window_filter}" if name_filter else window_filter,
        }
        reports = self._parse_reports(self.http_client.get_json(CFTC_SODA_URL, params=params))

        if not reports:
            # Nothing inside the window: publication was paused (it has been,
            # during government shutdowns) or the commodity is thinly reported.
            # Fall back to "the most recent rows, whenever they are from".
            params = {"$order": "report_date_as_yyyy_mm_dd DESC", "$limit": max(200, limit * 50)}
            if name_filter:
                params["$where"] = name_filter
            reports = self._parse_reports(self.http_client.get_json(CFTC_SODA_URL, params=params))

        # "OIL" matches CRUDE OIL, HEATING OIL, SOYBEAN OIL…; when the caller
        # named a commodity exactly, don't let a bigger neighbour win the date.
        exact = [report for report in reports if report.commodity.upper() == name]
        if exact:
            reports = exact
        return self._keep_primary(reports)[:limit]

    def _parse_reports(self, payload: Any) -> list[CftcCotReport]:
        if not isinstance(payload, list):
            raise ProviderParseError("expected CFTC SODA response to be a JSON array")

        reports: list[CftcCotReport] = []
        for record in payload:
            if not isinstance(record, Mapping):
                raise ProviderParseError("expected each CFTC record to be a JSON object")
            reports.append(_parse_report(record))
        return reports

    @staticmethod
    def _keep_primary(reports: list[CftcCotReport]) -> list[CftcCotReport]:
        """Per report date, keep only the contract with the highest open interest."""
        best: dict[str, CftcCotReport] = {}
        for report in reports:
            key = report.report_date
            if key not in best or report.open_interest > best[key].open_interest:
                best[key] = report
        return sorted(best.values(), key=lambda r: r.report_date, reverse=True)

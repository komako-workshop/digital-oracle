from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Mapping, Protocol

from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_int as _coerce_int_or_none
from .base import ProviderParseError, SignalProvider

CFTC_SODA_URL = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"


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


@dataclass
class CftcCotProvider(SignalProvider):
    provider_id: str = "cftc_cot"
    display_name: str = "CFTC Commitments of Traders"
    capabilities: tuple[str, ...] = ("positioning",)
    http_client: CftcHttpClient = field(default_factory=UrllibJsonClient)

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

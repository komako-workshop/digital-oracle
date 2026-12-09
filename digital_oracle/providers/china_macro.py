"""China macro pricing: sovereign yields, the yuan, onshore commodities, leverage.

China's official statistics arrive late and smoothed; these markets do not.

* **ChinaMoney** (CFETS, the interbank market operator) — the 10-year and
  1-year government bond yields, and the daily USD/CNY central parity
  ("fixing") the PBoC uses to steer the currency.
* **CNH vs CNY** — the offshore yuan trades freely in Hong Kong, the onshore
  one inside a managed band. Offshore weaker than onshore = capital wants out.
* **Sina futures** — iron ore and rebar on the Dalian and Shanghai exchanges:
  the real-time price of Chinese construction and steel demand.
* **Eastmoney** — margin financing balance (retail leverage in A-shares) and
  Stock Connect flows.

No API key. Everything is fetched from mainland hosts that answer worldwide,
but they are slower and flakier from outside China, so each call is
independent and :meth:`ChinaMacroProvider.get_snapshot` reports partial
results instead of failing as a whole.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Mapping, Protocol, Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.concurrent import gather
from digital_oracle.http import JsonHttpClient, TextHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._series import Observation, delta_over_days, parse_iso_date, sorted_observations
from ._yahoo_chart import fetch_chart
from .base import ProviderError, ProviderParseError, SignalProvider

CHINAMONEY_GOV_YIELD_URL = (
    "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/SddsIntrRateGovYldHis"
)
CHINAMONEY_FIXING_URL = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-ccpr/CcprHisNew"
SINA_QUOTE_URL = "https://hq.sinajs.cn/list="
EASTMONEY_DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EASTMONEY_STOCK_CONNECT_URL = "https://push2.eastmoney.com/api/qt/kamt/get"

CHINA_TTL_SECONDS = 900.0

#: ChinaMoney's firewall answers HTTP 403 to page sizes of 100 and above, so
#: history is requested as one page of 50 rows (~10 weeks of trading days).
CHINAMONEY_PAGE_SIZE = 50
CHINAMONEY_MAX_DAYS = 70

_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

#: Sina continuous-contract codes → what they are.
SINA_FUTURES: dict[str, tuple[str, str]] = {
    "I0": ("Iron Ore (DCE)", "CNY/t"),
    "RB0": ("Rebar (SHFE)", "CNY/t"),
    "HC0": ("Hot-Rolled Coil (SHFE)", "CNY/t"),
    "CU0": ("Copper (SHFE)", "CNY/t"),
    "AU0": ("Gold (SHFE)", "CNY/g"),
    "SC0": ("Crude Oil (INE)", "CNY/bbl"),
    "JM0": ("Coking Coal (DCE)", "CNY/t"),
    "M0": ("Soybean Meal (DCE)", "CNY/t"),
}

_SINA_LINE = re.compile(r'var hq_str_nf_(\w+)="([^"]*)"')


class ChinaHttpClient(JsonHttpClient, TextHttpClient, Protocol):
    pass


@dataclass(frozen=True)
class ChinaBondYields:
    """ChinaMoney government bond yields, oldest first, in percent."""

    ten_year: tuple[Observation, ...]
    one_year: tuple[Observation, ...]

    @property
    def as_of(self) -> str:
        return self.ten_year[-1].date

    @property
    def yield_10y(self) -> float:
        return self.ten_year[-1].value

    @property
    def yield_1y(self) -> float | None:
        return self.one_year[-1].value if self.one_year else None

    @property
    def delta_7d(self) -> float | None:
        return delta_over_days(self.ten_year, 7)

    @property
    def delta_30d(self) -> float | None:
        """Change over 30 days, or over the whole window when it is 25-30 days long.

        ChinaMoney serves roughly one month of history however wide a range is
        requested, so the row "30 days ago" is often a day or two out of reach.
        """
        exact = delta_over_days(self.ten_year, 30)
        if exact is not None or len(self.ten_year) < 2:
            return exact
        first, last = parse_iso_date(self.ten_year[0].date), parse_iso_date(self.ten_year[-1].date)
        if first is None or last is None or not 25 <= (last - first).days <= 30:
            return None
        return round(self.ten_year[-1].value - self.ten_year[0].value, 10)

    @property
    def slope_10y_1y(self) -> float | None:
        if not self.one_year or self.one_year[-1].date != self.ten_year[-1].date:
            return None
        return round(self.ten_year[-1].value - self.one_year[-1].value, 6)


@dataclass(frozen=True)
class CnyFixing:
    """PBoC USD/CNY central parity, oldest first."""

    observations: tuple[Observation, ...]

    @property
    def as_of(self) -> str:
        return self.observations[-1].date

    @property
    def usd_cny(self) -> float:
        return self.observations[-1].value

    @property
    def delta_7d(self) -> float | None:
        return delta_over_days(self.observations, 7)

    @property
    def delta_30d(self) -> float | None:
        return delta_over_days(self.observations, 30)


@dataclass(frozen=True)
class CnhCnySpread:
    as_of: str | None
    usd_cnh: float  # offshore
    usd_cny: float  # onshore spot
    source: str = "yahoo"

    @property
    def spread(self) -> float:
        """Offshore minus onshore. Positive = offshore yuan weaker = outflow pressure."""
        return round(self.usd_cnh - self.usd_cny, 6)

    @property
    def spread_pips(self) -> float:
        return round(self.spread * 10_000, 1)


@dataclass(frozen=True)
class ChinaFuturesQuote:
    code: str  # "I0"
    name: str
    unit: str
    last: float
    open: float | None
    high: float | None
    low: float | None
    prev_settle: float | None
    open_interest: float | None
    volume: float | None
    date: str | None
    time: str | None

    @property
    def change_pct(self) -> float | None:
        """Change against the previous settlement, in percent."""
        if not self.prev_settle:
            return None
        return (self.last / self.prev_settle - 1.0) * 100.0


@dataclass(frozen=True)
class ChinaMarginBalance:
    """A-share margin financing balance (融资余额), oldest first, in CNY."""

    observations: tuple[Observation, ...]
    #: Financing balance as a percentage of free-float market cap, latest day.
    share_of_float_pct: float | None = None
    #: Net financing purchases on the latest day (bought minus repaid), CNY.
    net_buy_cny: float | None = None

    @property
    def as_of(self) -> str:
        return self.observations[-1].date

    @property
    def balance_cny(self) -> float:
        return self.observations[-1].value

    @property
    def delta_7d(self) -> float | None:
        return delta_over_days(self.observations, 7)

    @property
    def delta_30d(self) -> float | None:
        return delta_over_days(self.observations, 30)


@dataclass(frozen=True)
class StockConnectFlow:
    """Stock Connect net buying for the current session, in CNY.

    ``northbound_net_cny`` is ``None`` whenever the exchanges do not disclose
    it: real-time northbound (foreign → A-share) net buying stopped being
    published in 2024, and the field now arrives empty or as a constant zero.
    Southbound (mainland → Hong Kong) is still live.
    """

    northbound_net_cny: float | None
    southbound_net_cny: float | None


@dataclass(frozen=True)
class ChinaMacroSnapshot:
    bond_yields: ChinaBondYields | None = None
    fixing: CnyFixing | None = None
    cnh_spread: CnhCnySpread | None = None
    futures: tuple[ChinaFuturesQuote, ...] = ()
    margin: ChinaMarginBalance | None = None
    stock_connect: StockConnectFlow | None = None
    errors: dict[str, str] = field(default_factory=dict)

    def future(self, code: str) -> ChinaFuturesQuote | None:
        wanted = code.strip().upper()
        for quote in self.futures:
            if quote.code == wanted:
                return quote
        return None


def _chinamoney_date(text: object) -> str | None:
    """ChinaMoney's English pages write dates as ``09 Dec 2026``."""
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    for pattern in ("%d %b %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(cleaned, pattern).date().isoformat()
        except ValueError:
            continue
    return None


def _records(payload: Any, *, what: str) -> list[Mapping[str, Any]]:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("records"), list):
        raise ProviderParseError(f"expected ChinaMoney {what} payload.records to be a list")
    return [record for record in payload["records"] if isinstance(record, Mapping)]


def parse_gov_yields(payload: Any) -> ChinaBondYields:
    ten: list[Observation] = []
    one: list[Observation] = []
    for record in _records(payload, what="government yield"):
        day = _chinamoney_date(record.get("dateString"))
        if day is None:
            continue
        ten_rate = _coerce_float(record.get("tenRate"))
        one_rate = _coerce_float(record.get("oneRate"))
        if ten_rate is not None:
            ten.append(Observation(day, ten_rate))
        if one_rate is not None:
            one.append(Observation(day, one_rate))
    if not ten:
        raise ProviderParseError("ChinaMoney government yield payload carries no 10Y rows")
    return ChinaBondYields(ten_year=sorted_observations(ten), one_year=sorted_observations(one))


def parse_fixing(payload: Any) -> CnyFixing:
    rows: list[Observation] = []
    for record in _records(payload, what="fixing"):
        day = parse_iso_date(record.get("date"))
        values = record.get("values")
        if day is None or not isinstance(values, list) or not values:
            continue
        value = _coerce_float(values[0])
        if value is not None:
            rows.append(Observation(day.isoformat(), value))
    if not rows:
        raise ProviderParseError("ChinaMoney fixing payload carries no USD/CNY rows")
    return CnyFixing(observations=sorted_observations(rows))


def parse_sina_futures(text: str) -> list[ChinaFuturesQuote]:
    """Parse ``var hq_str_nf_I0="…";`` lines from Sina's domestic futures feed."""
    if not isinstance(text, str):
        raise ProviderParseError("expected Sina futures response text")
    quotes: list[ChinaFuturesQuote] = []
    for code, body in _SINA_LINE.findall(text):
        cells = body.split(",")
        if len(cells) < 15:
            continue  # an unknown code answers with an empty string
        last = _coerce_float(cells[8])
        if last is None or last <= 0:
            continue
        upper = code.upper()
        name, unit = SINA_FUTURES.get(upper, (cells[0].strip() or upper, ""))
        raw_time = cells[1].strip()
        quotes.append(
            ChinaFuturesQuote(
                code=upper,
                name=name,
                unit=unit,
                last=last,
                open=_coerce_float(cells[2]),
                high=_coerce_float(cells[3]),
                low=_coerce_float(cells[4]),
                prev_settle=_coerce_float(cells[10]),
                open_interest=_coerce_float(cells[13]),
                volume=_coerce_float(cells[14]),
                date=cells[17].strip() if len(cells) > 17 and parse_iso_date(cells[17].strip()) else None,
                time=f"{raw_time[:2]}:{raw_time[2:4]}:{raw_time[4:6]}" if len(raw_time) == 6 else None,
            )
        )
    return quotes


def parse_margin_balance(payload: Any) -> ChinaMarginBalance:
    if not isinstance(payload, Mapping):
        raise ProviderParseError("expected Eastmoney margin payload to be an object")
    result = payload.get("result")
    if not isinstance(result, Mapping) or not isinstance(result.get("data"), list):
        raise ProviderParseError("expected Eastmoney margin payload.result.data to be a list")
    rows: list[Observation] = []
    latest: tuple[str, Mapping[str, Any]] | None = None
    for record in result["data"]:
        if not isinstance(record, Mapping):
            continue
        day = parse_iso_date(record.get("DIM_DATE"))
        balance = _coerce_float(record.get("RZYE"))
        if day is None or balance is None:
            continue  # a null column (holiday row, discontinued field) is skipped, not fatal
        iso = day.isoformat()
        rows.append(Observation(iso, balance))
        if latest is None or iso > latest[0]:
            latest = (iso, record)
    if not rows or latest is None:
        raise ProviderParseError("Eastmoney margin payload carries no financing balance rows")
    return ChinaMarginBalance(
        observations=sorted_observations(rows),
        share_of_float_pct=_coerce_float(latest[1].get("RZYEZB")),
        net_buy_cny=_coerce_float(latest[1].get("RZJME")),
    )


def _connect_net(data: Mapping[str, Any], *legs: str) -> float | None:
    """Sum ``netBuyAmt`` (in 10k CNY) over the legs; ``None`` when undisclosed."""
    total = 0.0
    seen = False
    for leg in legs:
        block = data.get(leg)
        if not isinstance(block, Mapping):
            continue
        amount = _coerce_float(block.get("netBuyAmt"))
        if amount is None:
            continue
        seen = True
        total += amount
    # The northbound legs still arrive, pinned at 0.0, since disclosure ended;
    # a genuine net of exactly zero across both exchanges does not happen.
    if not seen or total == 0.0:
        return None
    return total * 10_000.0


def parse_stock_connect(payload: Any) -> StockConnectFlow:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("data"), Mapping):
        raise ProviderParseError("expected Eastmoney Stock Connect payload.data to be an object")
    data = payload["data"]
    return StockConnectFlow(
        northbound_net_cny=_connect_net(data, "hk2sh", "hk2sz"),
        southbound_net_cny=_connect_net(data, "sh2hk", "sz2hk"),
    )


class ChinaMacroProvider(SignalProvider):
    provider_id = "china_macro"
    display_name = "China Macro (CGB yields, CNY, onshore futures, margin)"
    capabilities = (
        "cgb_yields",
        "cny_fixing",
        "cnh_cny_spread",
        "china_futures",
        "margin_balance",
        "stock_connect",
    )

    def __init__(
        self,
        http_client: ChinaHttpClient | None = None,
        *,
        sina_client: TextHttpClient | None = None,
        yahoo_client: JsonHttpClient | None = None,
        cache: TTLCache | None = None,
    ) -> None:
        injected = http_client is not None
        #: ChinaMoney and Eastmoney answer a browser User-Agent.
        self.http_client: ChinaHttpClient = http_client or UrllibJsonClient(
            headers={"Accept": "application/json,text/plain,*/*", "User-Agent": _BROWSER_UA},
            retry_attempts=2,
        )
        #: Sina refuses requests without a finance.sina.com.cn Referer.
        self.sina_client: TextHttpClient = sina_client or (
            http_client
            if injected
            else UrllibJsonClient(
                headers={"Referer": "https://finance.sina.com.cn", "User-Agent": _BROWSER_UA},
                retry_attempts=2,
            )
        )
        #: Yahoo throttles browser User-Agents, so it gets the plain default.
        self.yahoo_client: JsonHttpClient = yahoo_client or (
            http_client if injected else UrllibJsonClient(retry_attempts=2)
        )
        self.cache = cache if cache is not None else TTLCache()

    # ── bonds & FX ───────────────────────────────────────────────

    def get_bond_yields(self, *, days: int = 60) -> ChinaBondYields:
        """10-year and 1-year China government bond yields (ChinaMoney)."""
        end = date.today()
        start = end - timedelta(days=max(10, min(days, CHINAMONEY_MAX_DAYS)))
        params = {
            "lang": "EN",
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "pageNum": 1,
            "pageSize": CHINAMONEY_PAGE_SIZE,
        }
        payload = self.cache.get_or_call(
            ("cgb", start.isoformat(), end.isoformat()),
            CHINA_TTL_SECONDS,
            lambda: self.http_client.get_json(CHINAMONEY_GOV_YIELD_URL, params=params),
        )
        return parse_gov_yields(payload)

    def get_cny_fixing(self, *, days: int = 60) -> CnyFixing:
        """The PBoC's daily USD/CNY central parity rate."""
        end = date.today()
        start = end - timedelta(days=max(10, min(days, CHINAMONEY_MAX_DAYS)))
        params = {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "currency": "USD/CNY",
            "pageNum": 1,
            "pageSize": CHINAMONEY_PAGE_SIZE,
        }
        payload = self.cache.get_or_call(
            ("fixing", start.isoformat(), end.isoformat()),
            CHINA_TTL_SECONDS,
            lambda: self.http_client.get_json(CHINAMONEY_FIXING_URL, params=params),
        )
        return parse_fixing(payload)

    def get_cnh_spread(self) -> CnhCnySpread:
        """Offshore (CNH) vs onshore (CNY) dollar-yuan spot, from Yahoo."""
        cnh = fetch_chart(self.yahoo_client, "CNH=X", range_="5d")
        cny = fetch_chart(self.yahoo_client, "CNY=X", range_="5d")
        offshore, onshore = cnh.latest_value, cny.latest_value
        if offshore is None or onshore is None or offshore <= 0 or onshore <= 0:
            raise ProviderParseError("Yahoo returned no CNH=X / CNY=X price")
        stamps = [stamp for stamp in (cnh.market_time, cny.market_time) if stamp]
        return CnhCnySpread(
            as_of=min(stamps) if stamps else None,
            usd_cnh=offshore,
            usd_cny=onshore,
        )

    # ── commodities ──────────────────────────────────────────────

    def get_futures(self, codes: Sequence[str] = ("I0", "RB0")) -> list[ChinaFuturesQuote]:
        """Onshore continuous futures: ``I0`` iron ore, ``RB0`` rebar, ``CU0`` copper …"""
        cleaned = [code.strip().upper() for code in codes if code.strip()]
        if not cleaned or not all(code.isalnum() for code in cleaned):
            raise ValueError(f"invalid futures codes: {codes!r}")
        url = SINA_QUOTE_URL + ",".join(f"nf_{code}" for code in cleaned)
        quotes = parse_sina_futures(self.sina_client.get_text(url))
        if not quotes:
            raise ProviderError(f"Sina returned no quotes for {', '.join(cleaned)}")
        return quotes

    # ── equity leverage & flows ──────────────────────────────────

    def get_margin_balance(self, *, days: int = 45) -> ChinaMarginBalance:
        """A-share margin financing balance (Shanghai + Shenzhen + Beijing)."""
        rows = max(10, min(days, 250))
        params = {
            "reportName": "RPTA_RZRQ_LSHJ",
            "columns": "ALL",
            "source": "WEB",
            "sortColumns": "DIM_DATE",
            "sortTypes": -1,
            "pageNumber": 1,
            "pageSize": rows,
        }
        payload = self.cache.get_or_call(
            ("margin", rows),
            CHINA_TTL_SECONDS,
            lambda: self.http_client.get_json(EASTMONEY_DATACENTER_URL, params=params),
        )
        return parse_margin_balance(payload)

    def get_stock_connect(self) -> StockConnectFlow:
        """Stock Connect net buying today; northbound is ``None`` when undisclosed."""
        payload = self.http_client.get_json(
            EASTMONEY_STOCK_CONNECT_URL,
            params={"fields1": "f1,f2,f3,f4", "fields2": "f51,f52,f53,f54,f63"},
        )
        return parse_stock_connect(payload)

    # ── everything at once ───────────────────────────────────────

    def get_snapshot(self, *, timeout_seconds: float | None = 40.0) -> ChinaMacroSnapshot:
        """All of the above in parallel; failures are reported, not raised."""
        outcome = gather(
            {
                "bond_yields": self.get_bond_yields,
                "fixing": self.get_cny_fixing,
                "cnh_spread": self.get_cnh_spread,
                "futures": self.get_futures,
                "margin": self.get_margin_balance,
                "stock_connect": self.get_stock_connect,
            },
            timeout_seconds=timeout_seconds,
        )
        results = outcome.results
        return ChinaMacroSnapshot(
            bond_yields=results.get("bond_yields"),
            fixing=results.get("fixing"),
            cnh_spread=results.get("cnh_spread"),
            futures=tuple(results.get("futures") or ()),
            margin=results.get("margin"),
            stock_connect=results.get("stock_connect"),
            errors={label: f"{type(exc).__name__}: {exc}" for label, exc in outcome.errors.items()},
        )

"""China's main-contract commodity futures: the onshore price of real activity.

Chinese futures price things no Western exchange does, and in the currency and
at the port where the physical trade happens:

* ``EC`` — the container freight index for the Europe line (INE): the only
  liquid futures on box shipping rates anywhere.
* ``LC`` — lithium carbonate (GFEX): the battery supply chain's own price.
* ``LH`` — live hogs (DCE): the swing factor in China's CPI.
* ``RB`` / ``HC`` / ``I`` / ``JM`` — rebar, hot-rolled coil, iron ore, coking
  coal: construction and steel demand.
* ``CU`` / ``SC`` — Shanghai copper and INE crude: the onshore side of the
  global benchmarks.

Quotes come from Eastmoney's keyless push API. Each product is read through
its **main continuous** code (``113.rbm``, ``142.ecm``): Eastmoney rolls that
alias to the most-traded delivery month, so nothing here names a dated
contract that would expire. When neither push host answers, the same quote is
read from Eastmoney's futures quote service (``futsseapi``), which runs on
separate hosts.

A code is only as good as its last check, so the quote itself is the test: a
product that comes back with no price, or with no volume on its latest
session, is dropped and reported in ``errors``, never returned as a number.
That includes the half hour before the day session opens, when Eastmoney
blanks every product that has no night session (``EC``, ``LC``, ``LH``).

These are live quotes with no history from this endpoint: a card built from
one is a level plus the day's move against the previous settlement.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.concurrent import gather
from digital_oracle.http import HttpClientError, JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._eastmoney_quote import BEIJING_OFFSET_SECONDS, fetch_quote_fields
from ._series import pct_change, utc_date_from_epoch, utc_iso_from_epoch
from .base import ProviderError, ProviderParseError, SignalProvider

CHINA_FUTURES_TTL_SECONDS = 30.0

_QUOTE_FIELDS = (
    "f43", "f44", "f45", "f46", "f47", "f48", "f57", "f58", "f60", "f86",
    "f130", "f131", "f132", "f133", "f170",
)

#: Eastmoney's futures quote service, keyed ``<market>_<code>``. Measured
#: 2026-12-17: the push hosts answered HTTP 502 for six of the nine products
#: while this one answered all nine, with the same numbers under other names.
FUTSSE_QUOTE_URL = "https://futsseapi.eastmoney.com/static/{key}_qt"

#: Push field → the field carrying the same value in a ``futsseapi`` quote.
_FUTSSE_FIELDS = {
    "f43": "p", "f44": "h", "f45": "l", "f46": "o", "f47": "vol", "f48": "cje", "f58": "name",
    "f60": "qrspj", "f86": "utime", "f130": "zjsj", "f132": "zccl", "f133": "ccl",
}


@dataclass(frozen=True)
class MainContract:
    code: str  # product code: "EC"
    secid: str  # Eastmoney main-continuous id: "142.ecm"
    name: str
    exchange: str  # "INE" | "SHFE" | "DCE" | "GFEX"
    unit: str
    prices: str  # what the price is a price of


#: Every entry was checked live on 2026-12-16: it returned a price and volume.
CHINA_MAIN_CONTRACTS: dict[str, MainContract] = {
    contract.code: contract
    for contract in (
        MainContract("EC", "142.ecm", "Container freight index, Europe line", "INE", "pts",
                     "Shanghai-to-Europe box rates: global goods trade and Red Sea / Suez disruption"),
        MainContract("LC", "225.lcm", "Lithium carbonate", "GFEX", "CNY/t",
                     "battery-grade lithium: EV and energy-storage demand against mine supply"),
        MainContract("LH", "114.lhm", "Live hogs", "DCE", "CNY/t",
                     "pork is the swing item in China's CPI: the hog cycle leads food inflation"),
        MainContract("RB", "113.rbm", "Rebar", "SHFE", "CNY/t",
                     "construction steel: China property and infrastructure demand"),
        MainContract("HC", "113.hcm", "Hot-rolled coil", "SHFE", "CNY/t",
                     "flat steel: manufacturing, autos and export demand"),
        MainContract("I", "114.im", "Iron ore", "DCE", "CNY/t",
                     "steelmaking input: China's blast-furnace appetite"),
        MainContract("JM", "114.jmm", "Coking coal", "DCE", "CNY/t",
                     "steelmaking input: domestic coal supply policy against steel output"),
        MainContract("CU", "113.cum", "Copper", "SHFE", "CNY/t",
                     "the onshore copper price: China's industrial demand, set against COMEX / LME"),
        MainContract("SC", "142.scm", "Crude oil", "INE", "CNY/bbl",
                     "medium-sour crude delivered to China: Asian demand against Brent"),
    )
}

DEFAULT_CONTRACTS: tuple[str, ...] = ("EC", "LC", "LH", "RB")

#: Measured 2026-12-16: from about 08:30 Beijing until the 09:00 open, Eastmoney
#: wipes the row of every product that has no night session (EC, LC, LH) —
#: price, previous close and timestamp all arrive empty. Products with a night
#: session (RB, HC, I, JM, CU, SC) keep last night's quote through the gap.
BLANK_QUOTE_NOTE = (
    "Eastmoney clears a product with no night session between about 08:30 Beijing and the "
    "09:00 open; retry once the day session is trading"
)


@dataclass(frozen=True)
class MainContractQuote:
    code: str
    secid: str
    name: str  # English name from the whitelist
    local_name: str  # Eastmoney's own label: "欧线集运主连"
    exchange: str
    unit: str
    prices: str
    last: float
    prev_settle: float | None
    prev_close: float | None
    open: float | None
    high: float | None
    low: float | None
    volume: float  # contracts traded in the session
    turnover_cny: float | None
    open_interest: float | None
    prev_open_interest: float | None
    as_of: str  # trade date in Beijing, ISO
    traded_at: str  # UTC timestamp of the last trade

    @property
    def change_pct(self) -> float | None:
        """Percent change against the previous settlement, the way futures are quoted."""
        return pct_change(self.last, self.prev_settle)

    @property
    def open_interest_change(self) -> float | None:
        if self.open_interest is None or self.prev_open_interest is None:
            return None
        return self.open_interest - self.prev_open_interest


@dataclass(frozen=True)
class ChinaFuturesBoard:
    quotes: tuple[MainContractQuote, ...]
    #: product code → why it was dropped.
    errors: dict[str, str] = field(default_factory=dict)

    def quote(self, code: str) -> MainContractQuote | None:
        wanted = code.strip().upper()
        for quote in self.quotes:
            if quote.code == wanted:
                return quote
        return None


def resolve_contract(code: str) -> MainContract:
    contract = CHINA_MAIN_CONTRACTS.get(code.strip().upper())
    if contract is None:
        raise ValueError(
            f"unknown China futures product {code!r}; choose from: {', '.join(CHINA_MAIN_CONTRACTS)}"
        )
    return contract


def parse_main_contract_quote(data: Mapping[str, Any], contract: MainContract) -> MainContractQuote:
    """A quote, or :class:`ProviderParseError` when it carries no price or no trading."""
    last = _coerce_float(data.get("f43"))
    volume = _coerce_float(data.get("f47"))
    stamp = _coerce_float(data.get("f86"))
    if last is None and not stamp and _coerce_float(data.get("f60")) is None:
        # Not a dead code: the whole row is blank. See BLANK_QUOTE_NOTE.
        raise ProviderError(f"{contract.code} ({contract.secid}) is blank right now: {BLANK_QUOTE_NOTE}")
    if last is None or last <= 0:
        raise ProviderParseError(f"{contract.code} ({contract.secid}) has no last price")
    if not volume or volume <= 0:
        raise ProviderParseError(f"{contract.code} ({contract.secid}) shows no volume: not trading")
    if stamp is None or stamp <= 0:
        raise ProviderParseError(f"{contract.code} ({contract.secid}) has no trade timestamp")
    return MainContractQuote(
        code=contract.code,
        secid=contract.secid,
        name=contract.name,
        local_name=str(data.get("f58") or ""),
        exchange=contract.exchange,
        unit=contract.unit,
        prices=contract.prices,
        last=last,
        prev_settle=_coerce_float(data.get("f130")),
        prev_close=_coerce_float(data.get("f60")),
        open=_coerce_float(data.get("f46")),
        high=_coerce_float(data.get("f44")),
        low=_coerce_float(data.get("f45")),
        volume=volume,
        turnover_cny=_coerce_float(data.get("f48")),
        open_interest=_coerce_float(data.get("f132")),
        prev_open_interest=_coerce_float(data.get("f133")),
        as_of=utc_date_from_epoch(stamp, offset_seconds=BEIJING_OFFSET_SECONDS),
        traded_at=utc_iso_from_epoch(stamp),
    )


def fetch_main_contract_fields(http_client: JsonHttpClient, secid: str) -> Mapping[str, Any]:
    """The push quote for ``secid``; from ``futsseapi`` when no push host answers.

    Only a transport or HTTP failure falls through. A push host that answers
    "no such instrument" has answered, and that stands. If the fallback fails
    too, the push error is the one raised.
    """
    try:
        return fetch_quote_fields(http_client, secid, _QUOTE_FIELDS)
    except HttpClientError as push_error:
        try:
            payload = http_client.get_json(FUTSSE_QUOTE_URL.format(key=secid.replace(".", "_")))
        except HttpClientError:
            raise push_error from None
        quote = payload.get("qt") if isinstance(payload, Mapping) else None
        if not isinstance(quote, Mapping):
            raise push_error from None
        return {push: quote.get(futsse) for push, futsse in _FUTSSE_FIELDS.items()}


class ChinaFuturesProvider(SignalProvider):
    provider_id = "china_futures"
    display_name = "China main-contract futures (Eastmoney: freight, lithium, hogs, steel)"
    capabilities = ("china_futures_quotes",)

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient(retry_attempts=2)
        self.cache = cache if cache is not None else TTLCache()

    def get_quote(self, code: str) -> MainContractQuote:
        """The main contract of one product (``"EC"``, ``"LC"``, ``"LH"``, ``"RB"`` …)."""
        contract = resolve_contract(code)
        data = self.cache.get_or_call(
            ("china_futures", contract.secid),
            CHINA_FUTURES_TTL_SECONDS,
            lambda: fetch_main_contract_fields(self.http_client, contract.secid),
        )
        return parse_main_contract_quote(data, contract)

    def get_quotes(self, codes: Sequence[str] = DEFAULT_CONTRACTS) -> ChinaFuturesBoard:
        """Several products in parallel; only the ones with a real, traded price.

        A product that fails, or answers without a price or volume, is named in
        ``errors``. Raises :class:`ProviderError` only when none came back.
        """
        contracts = list({c.code: c for c in map(resolve_contract, codes)}.values())
        outcome = gather(
            {contract.code: (lambda contract=contract: self.get_quote(contract.code)) for contract in contracts},
            max_workers=6,
        )
        quotes = tuple(outcome.results[c.code] for c in contracts if c.code in outcome.results)
        errors = {label: f"{type(exc).__name__}: {exc}" for label, exc in outcome.errors.items()}
        if not quotes:
            detail = "; ".join(f"{label}: {message}" for label, message in errors.items())
            raise ProviderError(f"no China futures quote available ({detail})")
        return ChinaFuturesBoard(quotes=quotes, errors=errors)

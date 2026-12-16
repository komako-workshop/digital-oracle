"""Shanghai gold: the Au99.99 spot price and its premium over the world price.

China is the largest gold consumer and its market is fenced off: bullion comes
in only through licensed banks and import quotas. The price on the Shanghai
Gold Exchange therefore floats against the international price. When Chinese
buyers want more metal than the quotas let in, Shanghai trades at a premium;
at a discount, China is not bidding and the rally is someone else's.

This provider computes that premium directly, from three keyless quotes:

* **Au99.99** on the SGE, CNY per gram (Eastmoney ``118.AU9999``);
* **COMEX gold** front-month futures, USD per troy ounce (Yahoo ``GC=F``);
* **USD/CNY** onshore spot (Yahoo ``CNY=X``).

``premium = SGE × 31.1034768 / USDCNY − COMEX``

**The legs are matched in time.** The SGE shuts between sessions while COMEX
trades nearly around the clock, and gold moves tens of dollars in an hour, so
comparing a stale Shanghai print with a live COMEX price would manufacture a
premium out of nothing. The international legs are read from intraday bars at
the moment of the last Shanghai trade; ``leg_gap_seconds`` reports how close
the match is, and ``is_time_matched`` is false when no bar was near enough.

Two things the number is *not*: it compares against front-month **futures**,
not London spot, so it carries a small futures basis; and it uses the onshore
yuan, so it is the premium an importer faces, not an offshore arbitrageur.

Precision: Yahoo's futures feed runs about ten minutes behind, so the COMEX leg
is the last bar *at or before* the Shanghai print, typically 5-15 minutes
earlier. In a fast market that gap is worth several dollars an ounce. Read a
premium inside roughly +/-0.3% as parity, and distrust any reading taken in
the first minutes of a Shanghai session.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import quote

from digital_oracle.cache import TTLCache
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._eastmoney_quote import BEIJING_OFFSET_SECONDS, fetch_quote_fields
from ._series import utc_date_from_epoch, utc_iso_from_epoch
from ._yahoo_chart import YAHOO_CHART_URL
from .base import ProviderError, ProviderParseError, SignalProvider

SGE_AU9999_SECID = "118.AU9999"
COMEX_GOLD_SYMBOL = "GC=F"
USD_CNY_SYMBOL = "CNY=X"

GRAMS_PER_TROY_OUNCE = 31.1034768

SGE_TTL_SECONDS = 30.0
INTRADAY_TTL_SECONDS = 60.0

#: An international bar this close to the Shanghai print counts as the same moment.
MAX_LEG_GAP_SECONDS = 30 * 60

_QUOTE_FIELDS = ("f43", "f44", "f45", "f46", "f47", "f48", "f57", "f58", "f60", "f86", "f170")


@dataclass(frozen=True)
class SgeGoldQuote:
    """Au99.99 on the Shanghai Gold Exchange, CNY per gram."""

    last: float
    open: float | None
    high: float | None
    low: float | None
    prev_close: float | None
    change_pct: float | None
    volume_kg: float | None
    name: str
    as_of: str  # trade date in Beijing, ISO
    traded_at: str  # UTC timestamp of the last trade
    traded_at_epoch: float


@dataclass(frozen=True)
class ShanghaiGoldPremium:
    sge: SgeGoldQuote
    usd_cny: float
    comex_usd_per_oz: float
    #: Seconds between the Shanghai print and the international bars used
    #: (the larger of the two legs).
    leg_gap_seconds: float
    comex_symbol: str = COMEX_GOLD_SYMBOL

    @property
    def as_of(self) -> str:
        return self.sge.as_of

    @property
    def sge_usd_per_oz(self) -> float:
        return self.sge.last * GRAMS_PER_TROY_OUNCE / self.usd_cny

    @property
    def premium_usd(self) -> float:
        """Shanghai minus COMEX, USD per troy ounce. Positive = China pays more."""
        return self.sge_usd_per_oz - self.comex_usd_per_oz

    @property
    def premium_pct(self) -> float:
        return self.premium_usd / self.comex_usd_per_oz * 100.0

    @property
    def is_time_matched(self) -> bool:
        return self.leg_gap_seconds <= MAX_LEG_GAP_SECONDS


def parse_sge_quote(data: Mapping[str, Any]) -> SgeGoldQuote:
    last = _coerce_float(data.get("f43"))
    stamp = _coerce_float(data.get("f86"))
    if last is None or last <= 0:
        raise ProviderParseError("SGE Au99.99 quote carries no last price")
    if stamp is None or stamp <= 0:
        raise ProviderParseError("SGE Au99.99 quote carries no trade timestamp")
    return SgeGoldQuote(
        last=last,
        open=_coerce_float(data.get("f46")),
        high=_coerce_float(data.get("f44")),
        low=_coerce_float(data.get("f45")),
        prev_close=_coerce_float(data.get("f60")),
        change_pct=_coerce_float(data.get("f170")),
        volume_kg=_coerce_float(data.get("f47")),
        name=str(data.get("f58") or "Au99.99"),
        as_of=utc_date_from_epoch(stamp, offset_seconds=BEIJING_OFFSET_SECONDS),
        traded_at=utc_iso_from_epoch(stamp),
        traded_at_epoch=stamp,
    )


def price_at(payload: Any, epoch: float, *, symbol: str) -> tuple[float, float]:
    """``(price, seconds away)`` from a Yahoo intraday chart, at or just before ``epoch``.

    Uses the last bar that closed on or before ``epoch``; when the chart only
    starts later (or ``epoch`` is newer than every bar) the nearest bar is
    used and the distance says so.
    """
    try:
        result = payload["chart"]["result"][0]
        stamps = result.get("timestamp") or []
        closes = result["indicators"]["quote"][0].get("close") or []
        meta = result.get("meta") or {}
    except (KeyError, IndexError, TypeError) as exc:
        raise ProviderParseError(f"Yahoo intraday chart for {symbol} has an unexpected shape") from exc
    bars = [
        (float(stamp), float(close))
        for stamp, close in zip(stamps, closes)
        if _coerce_float(stamp) is not None and _coerce_float(close) is not None
    ]
    # The live quote is one more observation, newer than the last finished bar.
    live_price = _coerce_float(meta.get("regularMarketPrice")) if isinstance(meta, Mapping) else None
    live_time = _coerce_float(meta.get("regularMarketTime")) if isinstance(meta, Mapping) else None
    if live_price is not None and live_time is not None:
        bars.append((live_time, live_price))
    if not bars:
        raise ProviderParseError(f"Yahoo intraday chart for {symbol} carries no prices")
    bars.sort()
    earlier = [bar for bar in bars if bar[0] <= epoch]
    stamp, price = earlier[-1] if earlier else bars[0]
    return price, abs(epoch - stamp)


class SgeGoldProvider(SignalProvider):
    provider_id = "sge_gold"
    display_name = "Shanghai Gold Exchange Au99.99 & Shanghai premium"
    capabilities = ("sge_gold_price", "shanghai_gold_premium")

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        yahoo_client: JsonHttpClient | None = None,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient(retry_attempts=2)
        self.yahoo_client: JsonHttpClient = yahoo_client or (
            http_client if http_client is not None else UrllibJsonClient(retry_attempts=2)
        )
        self.cache = cache if cache is not None else TTLCache()

    def get_quote(self) -> SgeGoldQuote:
        """The last Au99.99 trade, CNY per gram, dated in Beijing time."""
        data = self.cache.get_or_call(
            ("sge_gold", "quote"),
            SGE_TTL_SECONDS,
            lambda: fetch_quote_fields(self.http_client, SGE_AU9999_SECID, _QUOTE_FIELDS),
        )
        return parse_sge_quote(data)

    def _intraday(self, symbol: str) -> Any:
        return self.cache.get_or_call(
            ("sge_gold", "intraday", symbol),
            INTRADAY_TTL_SECONDS,
            lambda: self.yahoo_client.get_json(
                f"{YAHOO_CHART_URL}/{quote(symbol, safe='=.-')}",
                params={"range": "5d", "interval": "15m"},
            ),
        )

    def get_premium(self) -> ShanghaiGoldPremium:
        """Shanghai's premium over COMEX, in USD per ounce and percent, legs matched in time."""
        sge = self.get_quote()
        comex, comex_gap = price_at(
            self._intraday(COMEX_GOLD_SYMBOL), sge.traded_at_epoch, symbol=COMEX_GOLD_SYMBOL
        )
        usd_cny, fx_gap = price_at(
            self._intraday(USD_CNY_SYMBOL), sge.traded_at_epoch, symbol=USD_CNY_SYMBOL
        )
        if comex <= 0 or usd_cny <= 0:
            raise ProviderError("COMEX gold or USD/CNY came back non-positive")
        return ShanghaiGoldPremium(
            sge=sge, usd_cny=usd_cny, comex_usd_per_oz=comex, leg_gap_seconds=max(comex_gap, fx_gap)
        )

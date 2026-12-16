"""Perpetual-swap open interest and funding, aggregated across the big venues.

Open interest is how much leverage is standing in the market; funding is what
it pays to stay there. Hyperliquid's own book is one venue. The bulk of crypto
leverage sits on OKX, Bybit and Binance, and each publishes open interest and
the current funding rate on a public endpoint, no key needed.

**Every venue is geo-fenced somewhere**, so one that cannot be reached is the
normal case, not an error. Measured in December 2026:

* from a US address Binance answers HTTP 451 and Bybit HTTP 403, OKX answers;
* from a Philippine address OKX and Bybit are cut off at the network (DNS
  redirect, the TLS handshake fails), Binance answers.

The aggregate is therefore built from whichever venues answered, and it always
says which ones did not and why::

    Binance geo-blocked (451), aggregated OKX+Bybit

A total over two venues is not comparable with a total over three: read
``coverage_note`` before comparing two fetches. Only when *no* venue answers
does the call raise.

USDT-margined linear perpetuals only (``BTC-USDT-SWAP`` / ``BTCUSDT``), which
is where the volume is. Funding is annualized per venue from that venue's own
interval, then weighted by open interest in dollars.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.concurrent import gather
from digital_oracle.http import HttpClientError, JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from .base import ProviderError, ProviderParseError, SignalProvider

OKX_OPEN_INTEREST_URL = "https://www.okx.com/api/v5/public/open-interest"
OKX_FUNDING_RATE_URL = "https://www.okx.com/api/v5/public/funding-rate"
BYBIT_TICKERS_URL = "https://api.bybit.com/v5/market/tickers"
BINANCE_OPEN_INTEREST_URL = "https://fapi.binance.com/fapi/v1/openInterest"
BINANCE_PREMIUM_INDEX_URL = "https://fapi.binance.com/fapi/v1/premiumIndex"

CRYPTO_OI_TTL_SECONDS = 60.0
#: How long a venue that refused this network is left alone before a retry.
VENUE_DOWN_TTL_SECONDS = 300.0

VENUES: tuple[str, ...] = ("OKX", "Bybit", "Binance")
DEFAULT_COINS: tuple[str, ...] = ("BTC", "ETH", "SOL")

DEFAULT_FUNDING_INTERVAL_HOURS = 8.0
HOURS_PER_YEAR = 24.0 * 365.0

#: HTTP statuses that mean "not from your country / not for automated clients".
GEO_BLOCK_STATUSES = frozenset({401, 403, 451})


@dataclass(frozen=True)
class VenueOpenInterest:
    venue: str  # "OKX" | "Bybit" | "Binance"
    coin: str  # "BTC"
    symbol: str  # the venue's own instrument id
    open_interest: float  # in coins
    open_interest_usd: float
    mark_price: float | None
    funding_rate: float | None  # per funding interval, as a fraction
    funding_interval_hours: float
    as_of: str  # UTC timestamp of the venue's quote

    @property
    def funding_annualized_pct(self) -> float | None:
        if self.funding_rate is None or self.funding_interval_hours <= 0:
            return None
        return self.funding_rate * (HOURS_PER_YEAR / self.funding_interval_hours) * 100.0


@dataclass(frozen=True)
class VenueFailure:
    venue: str
    reason: str  # "geo-blocked (451)" | "unreachable" | "rate-limited (429)" | …
    status: int | None = None
    detail: str = ""

    @property
    def is_geo_block(self) -> bool:
        return self.status in GEO_BLOCK_STATUSES

    def describe(self) -> str:
        return f"{self.venue} {self.reason}"


@dataclass(frozen=True)
class AggregatedOpenInterest:
    """One coin's perp open interest and funding over the venues that answered."""

    coin: str
    venues: tuple[VenueOpenInterest, ...]
    failures: tuple[VenueFailure, ...] = ()
    as_of: str = ""

    @property
    def total_open_interest(self) -> float:
        """Open interest in coins, summed over the venues that answered."""
        return sum(venue.open_interest for venue in self.venues)

    @property
    def total_open_interest_usd(self) -> float:
        return sum(venue.open_interest_usd for venue in self.venues)

    @property
    def weighted_funding_annualized_pct(self) -> float | None:
        """Annualized funding, weighted by each venue's open interest in dollars."""
        pairs = [
            (venue.funding_annualized_pct, venue.open_interest_usd)
            for venue in self.venues
            if venue.funding_annualized_pct is not None and venue.open_interest_usd > 0
        ]
        weight = sum(usd for _, usd in pairs)
        if not pairs or weight <= 0:
            return None
        return sum(rate * usd for rate, usd in pairs) / weight

    @property
    def venue_names(self) -> tuple[str, ...]:
        return tuple(venue.venue for venue in self.venues)

    @property
    def is_partial(self) -> bool:
        return bool(self.failures)

    @property
    def coverage_note(self) -> str:
        """``"Binance geo-blocked (451), aggregated OKX+Bybit"``; names every venue."""
        aggregated = "aggregated " + "+".join(self.venue_names)
        if not self.failures:
            return f"{aggregated} (all {len(self.venues)} venues)"
        return ", ".join([*(failure.describe() for failure in self.failures), aggregated])

    def venue(self, name: str) -> VenueOpenInterest | None:
        wanted = name.strip().lower()
        for venue in self.venues:
            if venue.venue.lower() == wanted:
                return venue
        return None


def normalize_coin(coin: str) -> str:
    cleaned = coin.strip().upper()
    for suffix in ("-USDT-SWAP", "-USDT", "USDT", "-PERP", "-USD"):
        if cleaned.endswith(suffix) and len(cleaned) > len(suffix):
            cleaned = cleaned[: -len(suffix)]
            break
    if not cleaned.isalnum():
        raise ValueError(f"not a coin symbol: {coin!r}")
    return cleaned


def _iso_from_millis(value: object) -> str:
    millis = _coerce_float(value)
    moment = (
        datetime.fromtimestamp(millis / 1000.0, tz=timezone.utc)
        if millis
        else datetime.now(timezone.utc)
    )
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _first_row(payload: Any, *, venue: str, path: Sequence[str]) -> Mapping[str, Any]:
    """The first object of the list found at ``path`` in a venue payload."""
    node: Any = payload
    for key in path:
        if not isinstance(node, Mapping):
            raise ProviderParseError(f"expected {venue} payload.{'.'.join(path)} to be a list")
        node = node.get(key)
    if not isinstance(node, list) or not node or not isinstance(node[0], Mapping):
        raise ProviderParseError(f"{venue} returned no rows at payload.{'.'.join(path)}")
    return node[0]


def parse_okx(oi_payload: Any, funding_payload: Any, *, coin: str) -> VenueOpenInterest:
    """OKX reports open interest in contracts, coins (``oiCcy``) and dollars (``oiUsd``)."""
    for payload in (oi_payload, funding_payload):
        if isinstance(payload, Mapping) and str(payload.get("code", "0")) != "0":
            raise ProviderParseError(f"OKX error {payload.get('code')}: {payload.get('msg')}")
    row = _first_row(oi_payload, venue="OKX", path=("data",))
    coins = _coerce_float(row.get("oiCcy"))
    usd = _coerce_float(row.get("oiUsd"))
    if coins is None or usd is None or coins <= 0 or usd <= 0:
        raise ProviderParseError("OKX open interest row is missing oiCcy / oiUsd")
    funding: float | None = None
    interval = DEFAULT_FUNDING_INTERVAL_HOURS
    try:
        funding_row = _first_row(funding_payload, venue="OKX", path=("data",))
    except ProviderParseError:
        funding_row = {}
    if funding_row:
        funding = _coerce_float(funding_row.get("fundingRate"))
        # The interval is the gap between two settlements (8h, sometimes 4h or 1h).
        start = _coerce_float(funding_row.get("prevFundingTime")) or 0.0
        end = _coerce_float(funding_row.get("fundingTime")) or 0.0
        if end > start > 0:
            interval = (end - start) / 3_600_000.0
    return VenueOpenInterest(
        venue="OKX",
        coin=coin,
        symbol=str(row.get("instId") or f"{coin}-USDT-SWAP"),
        open_interest=coins,
        open_interest_usd=usd,
        mark_price=usd / coins,
        funding_rate=funding,
        funding_interval_hours=interval,
        as_of=_iso_from_millis(row.get("ts")),
    )


def parse_bybit(tickers_payload: Any, *, coin: str) -> VenueOpenInterest:
    """Bybit's linear ticker carries open interest, its dollar value and funding in one row."""
    if isinstance(tickers_payload, Mapping) and tickers_payload.get("retCode") not in (0, None):
        raise ProviderParseError(
            f"Bybit error {tickers_payload.get('retCode')}: {tickers_payload.get('retMsg')}"
        )
    row = _first_row(tickers_payload, venue="Bybit", path=("result", "list"))
    coins = _coerce_float(row.get("openInterest"))
    mark = _coerce_float(row.get("markPrice")) or _coerce_float(row.get("lastPrice"))
    usd = _coerce_float(row.get("openInterestValue"))
    if usd is None and coins is not None and mark is not None:
        usd = coins * mark
    if coins is None or usd is None or coins <= 0 or usd <= 0:
        raise ProviderParseError("Bybit ticker row is missing openInterest / openInterestValue")
    return VenueOpenInterest(
        venue="Bybit",
        coin=coin,
        symbol=str(row.get("symbol") or f"{coin}USDT"),
        open_interest=coins,
        open_interest_usd=usd,
        mark_price=mark,
        funding_rate=_coerce_float(row.get("fundingRate")),
        funding_interval_hours=(
            _coerce_float(row.get("fundingIntervalHour")) or DEFAULT_FUNDING_INTERVAL_HOURS
        ),
        as_of=_iso_from_millis(
            tickers_payload.get("time") if isinstance(tickers_payload, Mapping) else None
        ),
    )


def parse_binance(oi_payload: Any, premium_payload: Any, *, coin: str) -> VenueOpenInterest:
    """Binance reports open interest in coins; the mark price turns it into dollars."""
    if not isinstance(oi_payload, Mapping) or not isinstance(premium_payload, Mapping):
        raise ProviderParseError("expected Binance open interest and premium index to be objects")
    coins = _coerce_float(oi_payload.get("openInterest"))
    mark = _coerce_float(premium_payload.get("markPrice"))
    if coins is None or coins <= 0:
        # A geo-fence can also arrive as HTTP 200 with {"code": …, "msg": …}.
        raise ProviderParseError(
            f"Binance open interest is missing: {oi_payload.get('msg') or 'no openInterest field'}"
        )
    if mark is None or mark <= 0:
        raise ProviderParseError("Binance premium index is missing markPrice")
    return VenueOpenInterest(
        venue="Binance",
        coin=coin,
        symbol=str(oi_payload.get("symbol") or f"{coin}USDT"),
        open_interest=coins,
        open_interest_usd=coins * mark,
        mark_price=mark,
        funding_rate=_coerce_float(premium_payload.get("lastFundingRate")),
        funding_interval_hours=DEFAULT_FUNDING_INTERVAL_HOURS,
        as_of=_iso_from_millis(oi_payload.get("time")),
    )


def describe_failure(venue: str, exc: BaseException) -> VenueFailure:
    """Turn whatever a venue threw into a short, honest reason."""
    status = exc.status if isinstance(exc, HttpClientError) else None
    detail = " ".join(f"{type(exc).__name__}: {exc}".split())[:200]
    if status in GEO_BLOCK_STATUSES:
        reason = f"geo-blocked ({status})"
    elif status == 429:
        reason = "rate-limited (429)"
    elif status is not None:
        reason = f"failed (HTTP {status})"
    elif isinstance(exc, ProviderParseError):
        reason = "returned an unreadable payload"
    else:
        # No status line at all: timeout, reset, DNS or a TLS handshake that
        # a network-level block broke.
        reason = "unreachable"
    return VenueFailure(venue=venue, reason=reason, status=status, detail=detail)


class CryptoOiProvider(SignalProvider):
    provider_id = "crypto_oi"
    display_name = "Perp open interest & funding (OKX, Bybit, Binance)"
    capabilities = ("perp_open_interest", "funding_rates")

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
        venues: Sequence[str] = VENUES,
    ) -> None:
        # A venue that fences this network off will not change its mind on a
        # retry, so fail fast and move on to the venues that do answer.
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient(
            timeout_seconds=12.0, retry_attempts=2, retry_delay_seconds=0.5
        )
        self.cache = cache if cache is not None else TTLCache()
        lookup = {name.lower(): name for name in VENUES}
        unknown = [name for name in venues if name.strip().lower() not in lookup]
        if unknown:
            raise ValueError(f"unknown venue {unknown[0]!r}; choose from: {', '.join(VENUES)}")
        self.venues: tuple[str, ...] = tuple(lookup[name.strip().lower()] for name in venues)
        #: venue → the failure that took it out, remembered for a few minutes
        #: so three coins do not each wait on the same blocked host.
        self._down: dict[str, tuple[float, VenueFailure]] = {}

    # ── one venue ────────────────────────────────────────────────

    def _get(self, url: str, params: Mapping[str, object]) -> Any:
        key = ("crypto_oi", url, tuple(sorted(params.items())))
        return self.cache.get_or_call(
            key, CRYPTO_OI_TTL_SECONDS, lambda: self.http_client.get_json(url, params=params)
        )

    def _fetch_okx(self, coin: str) -> VenueOpenInterest:
        inst = f"{coin}-USDT-SWAP"
        oi = self._get(OKX_OPEN_INTEREST_URL, {"instType": "SWAP", "instId": inst})
        try:
            funding = self._get(OKX_FUNDING_RATE_URL, {"instId": inst})
        except HttpClientError:
            funding = None  # open interest still stands without the funding leg
        return parse_okx(oi, funding, coin=coin)

    def _fetch_bybit(self, coin: str) -> VenueOpenInterest:
        return parse_bybit(
            self._get(BYBIT_TICKERS_URL, {"category": "linear", "symbol": f"{coin}USDT"}), coin=coin
        )

    def _fetch_binance(self, coin: str) -> VenueOpenInterest:
        symbol = f"{coin}USDT"
        return parse_binance(
            self._get(BINANCE_OPEN_INTEREST_URL, {"symbol": symbol}),
            self._get(BINANCE_PREMIUM_INDEX_URL, {"symbol": symbol}),
            coin=coin,
        )

    def get_venue(self, venue: str, coin: str = "BTC") -> VenueOpenInterest:
        """One venue's open interest and funding. Raises whatever the venue threw."""
        fetchers: dict[str, Callable[[str], VenueOpenInterest]] = {
            "okx": self._fetch_okx,
            "bybit": self._fetch_bybit,
            "binance": self._fetch_binance,
        }
        fetch = fetchers.get(venue.strip().lower())
        if fetch is None:
            raise ValueError(f"unknown venue {venue!r}; choose from: {', '.join(VENUES)}")
        return fetch(normalize_coin(coin))

    # ── the aggregate ────────────────────────────────────────────

    def _known_down(self, venue: str) -> VenueFailure | None:
        entry = self._down.get(venue)
        if entry is None:
            return None
        if entry[0] <= time.monotonic():
            self._down.pop(venue, None)
            return None
        return entry[1]

    def _mark_down(self, failure: VenueFailure) -> None:
        # Only a block or a dead connection is a property of the venue; a bad
        # payload for one coin says nothing about the next coin.
        if failure.is_geo_block or (failure.status is None and failure.reason == "unreachable"):
            self._down[failure.venue] = (time.monotonic() + VENUE_DOWN_TTL_SECONDS, failure)

    def get_open_interest(self, coin: str = "BTC") -> AggregatedOpenInterest:
        """Open interest and OI-weighted funding over every venue that answers.

        Never raises because one venue is geo-blocked or down: that venue is
        listed in ``failures`` and named in ``coverage_note``. Raises
        :class:`ProviderError` only when no venue at all returned data.
        """
        cleaned = normalize_coin(coin)
        failures: dict[str, VenueFailure] = {}
        tasks: dict[str, Callable[[], VenueOpenInterest]] = {}
        for venue in self.venues:
            known = self._known_down(venue)
            if known is not None:
                failures[venue] = known
            else:
                tasks[venue] = lambda venue=venue: self.get_venue(venue, cleaned)
        outcome = gather(tasks, max_workers=len(tasks)) if tasks else None
        last_error: BaseException | None = None
        if outcome is not None:
            for venue, exc in outcome.errors.items():
                failure = describe_failure(venue, exc)
                failures[venue] = failure
                self._mark_down(failure)
                last_error = exc
        answered = tuple(
            outcome.results[venue] for venue in self.venues if outcome and venue in outcome.results
        )
        ordered_failures = tuple(failures[venue] for venue in self.venues if venue in failures)
        if not answered:
            detail = "; ".join(f"{f.describe()}: {f.detail}" for f in ordered_failures)
            raise ProviderError(f"no venue returned {cleaned} open interest ({detail})") from last_error
        return AggregatedOpenInterest(
            coin=cleaned,
            venues=answered,
            failures=ordered_failures,
            as_of=max(venue.as_of for venue in answered),
        )

    def get_many(self, coins: Sequence[str] = DEFAULT_COINS) -> dict[str, AggregatedOpenInterest]:
        """Aggregates for several coins. A coin no venue lists is left out."""
        results: dict[str, AggregatedOpenInterest] = {}
        errors: list[ProviderError] = []
        for coin in coins:
            cleaned = normalize_coin(coin)
            try:
                results[cleaned] = self.get_open_interest(cleaned)
            except ProviderError as exc:
                errors.append(exc)
        if not results:
            message = "; ".join(str(exc) for exc in errors) or "no coins requested"
            raise ProviderError(message) from (errors[-1] if errors else None)
        return results

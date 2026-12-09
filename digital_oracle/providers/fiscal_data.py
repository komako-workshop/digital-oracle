"""US Treasury cash and auction demand.

* **TGA** — the Treasury General Account, the government's checking account at
  the Fed, from the Daily Treasury Statement. Cash piling up in the TGA is
  liquidity drained out of the banking system; a falling TGA releases it.
* **Auctions** — results of note and bond auctions from TreasuryDirect: the
  high yield the auction cleared at and the bid-to-cover ratio (dollars bid per
  dollar sold). A sliding bid-to-cover on the 10Y/30Y is the cleanest read on
  whether the world still wants US duration.

FiscalData also has an ``auctions_query`` dataset, but it lags by days and
omits fresh results; TreasuryDirect publishes within minutes of the auction.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._series import Observation, delta_over_days, parse_iso_date, sorted_observations
from .base import ProviderParseError, SignalProvider

DTS_CASH_BALANCE_URL = (
    "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"
    "/v1/accounting/dts/operating_cash_balance"
)
TREASURYDIRECT_AUCTIONED_URL = "https://www.treasurydirect.gov/TA_WS/securities/auctioned"

#: The Daily Treasury Statement row that carries the closing balance. Its
#: amount sits in ``open_today_bal`` — the closing columns are literally the
#: string ``"null"`` for this row.
TGA_CLOSING_ACCOUNT = "Treasury General Account (TGA) Closing Balance"

FISCAL_TTL_SECONDS = 1800.0


@dataclass(frozen=True)
class TgaBalance:
    """Closing TGA balance per day, in US dollars, oldest first."""

    observations: tuple[Observation, ...]

    @property
    def as_of(self) -> str:
        return self.observations[-1].date

    @property
    def balance_usd(self) -> float:
        return self.observations[-1].value

    @property
    def delta_1d(self) -> float | None:
        if len(self.observations) < 2:
            return None
        return self.observations[-1].value - self.observations[-2].value

    @property
    def delta_7d(self) -> float | None:
        """Weekly change in the balance."""
        return delta_over_days(self.observations, 7)

    @property
    def delta_30d(self) -> float | None:
        return delta_over_days(self.observations, 30)


@dataclass(frozen=True)
class TreasuryAuction:
    cusip: str
    security_type: str  # "Note" | "Bond" | "Bill"
    kind: str  # "Note" | "Bond" | "TIPS" | "FRN" | "Bill"
    term: str  # as auctioned, e.g. "9-Year 11-Month" for a reopening
    original_term: str  # e.g. "10-Year"
    auction_date: str
    issue_date: str
    high_yield: float | None
    bid_to_cover: float | None
    offering_amount_usd: float | None
    is_reopening: bool
    indirect_share: float | None  # foreign & real-money demand, 0-1
    direct_share: float | None
    dealer_share: float | None  # what primary dealers were left holding, 0-1


@dataclass(frozen=True)
class TreasuryAuctionDemand:
    """The latest auction of one term against the ones before it."""

    term: str
    auctions: tuple[TreasuryAuction, ...]  # newest first

    @property
    def latest(self) -> TreasuryAuction:
        return self.auctions[0]

    @property
    def previous(self) -> TreasuryAuction | None:
        return self.auctions[1] if len(self.auctions) > 1 else None

    @property
    def bid_to_cover_change(self) -> float | None:
        previous = self.previous
        if previous is None or previous.bid_to_cover is None or self.latest.bid_to_cover is None:
            return None
        return round(self.latest.bid_to_cover - previous.bid_to_cover, 6)

    @property
    def high_yield_change(self) -> float | None:
        previous = self.previous
        if previous is None or previous.high_yield is None or self.latest.high_yield is None:
            return None
        return round(self.latest.high_yield - previous.high_yield, 6)

    @property
    def average_bid_to_cover(self) -> float | None:
        """Mean bid-to-cover of the earlier auctions in the window (latest excluded)."""
        values = [a.bid_to_cover for a in self.auctions[1:] if a.bid_to_cover is not None]
        return sum(values) / len(values) if values else None


def _share(part: float | None, total: float) -> float | None:
    if part is None or total <= 0:
        return None
    return part / total


def _parse_auction(raw: Mapping[str, Any]) -> TreasuryAuction | None:
    auction_day = parse_iso_date(raw.get("auctionDate")) or parse_iso_date(
        raw.get("competitiveAuctionCloseDate")
    )
    if auction_day is None:
        return None
    issue_day = parse_iso_date(raw.get("issueDate"))
    indirect = _coerce_float(raw.get("indirectBiddersCompetitiveParAwarded"))
    direct = _coerce_float(raw.get("directBiddersCompetitiveParAwarded"))
    dealers = _coerce_float(raw.get("primaryDealersCompetitiveParAwarded"))
    competitive = sum(part for part in (indirect, direct, dealers) if part is not None)
    term = str(raw.get("securityTerm") or "")
    return TreasuryAuction(
        cusip=str(raw.get("cusip") or ""),
        security_type=str(raw.get("securityType") or ""),
        kind=str(raw.get("type") or raw.get("securityType") or ""),
        term=term,
        original_term=str(raw.get("originalSecurityTerm") or term),
        auction_date=auction_day.isoformat(),
        issue_date=issue_day.isoformat() if issue_day else "",
        high_yield=_coerce_float(raw.get("highYield")),
        bid_to_cover=_coerce_float(raw.get("bidToCoverRatio")),
        offering_amount_usd=_coerce_float(raw.get("offeringAmount")),
        is_reopening=str(raw.get("reopening") or "").strip().lower() == "yes",
        indirect_share=_share(indirect, competitive),
        direct_share=_share(direct, competitive),
        dealer_share=_share(dealers, competitive),
    )


def normalize_term(term: str) -> str:
    """``"10y"`` / ``"10Y"`` / ``"10-year"`` → ``"10-Year"``."""
    cleaned = term.strip().lower().replace(" ", "")
    for suffix in ("-year", "year", "yr", "y"):
        if cleaned.endswith(suffix):
            number = cleaned[: -len(suffix)]
            if number.isdigit():
                return f"{int(number)}-Year"
    raise ValueError(f"unrecognized Treasury term {term!r}; use e.g. '10Y' or '10-Year'")


class FiscalDataProvider(SignalProvider):
    provider_id = "fiscal_data"
    display_name = "US Treasury Cash (TGA) & Auctions"
    capabilities = ("treasury_cash_balance", "treasury_auctions")

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: JsonHttpClient = http_client or UrllibJsonClient()
        self.cache = cache if cache is not None else TTLCache()

    def get_tga_balance(self, *, days: int = 60) -> TgaBalance:
        """Closing Treasury General Account balance, with 1d/7d/30d changes."""
        rows = max(10, min(days, 400))
        params = {
            "filter": f"account_type:eq:{TGA_CLOSING_ACCOUNT}",
            "fields": "record_date,account_type,open_today_bal",
            "sort": "-record_date",
            "page[size]": rows,
        }

        def fetch() -> TgaBalance:
            # Parsed inside the cached call: an error body or a statement with
            # no closing balance raises here and is never cached for the TTL.
            payload = self.http_client.get_json(DTS_CASH_BALANCE_URL, params=params)
            if not isinstance(payload, Mapping) or not isinstance(payload.get("data"), list):
                raise ProviderParseError("expected Daily Treasury Statement payload.data to be a list")
            observations: list[Observation] = []
            for raw in payload["data"]:
                if not isinstance(raw, Mapping):
                    continue
                day = parse_iso_date(raw.get("record_date"))
                millions = _coerce_float(raw.get("open_today_bal"))
                if day is None or millions is None:
                    continue
                observations.append(Observation(day.isoformat(), millions * 1_000_000.0))
            if not observations:
                raise ProviderParseError("Daily Treasury Statement carries no TGA closing balance")
            return TgaBalance(observations=sorted_observations(observations))

        return self.cache.get_or_call(("tga", rows), FISCAL_TTL_SECONDS, fetch)

    def list_auctions(
        self,
        *,
        term: str | None = None,
        kinds: Sequence[str] = ("Note", "Bond"),
        days: int = 200,
        limit: int | None = None,
    ) -> list[TreasuryAuction]:
        """Completed auctions, newest first.

        ``kinds`` filters on what was sold: ``Note``/``Bond`` are nominal
        coupons (the default), ``TIPS``, ``FRN`` and ``Bill`` are available too.
        ``term`` matches the *original* term, so a "9-Year 11-Month" reopening
        counts as a 10-Year auction.
        """
        window = max(7, min(days, 730))

        def fetch() -> tuple[TreasuryAuction, ...]:
            # Parsed inside the cached call: an error body, or a list in which
            # no record is an auction, raises here and is never cached.
            payload = self.http_client.get_json(
                TREASURYDIRECT_AUCTIONED_URL, params={"format": "json", "days": window}
            )
            if not isinstance(payload, list):
                raise ProviderParseError("expected TreasuryDirect auctioned payload to be a list")
            parsed = [
                auction
                for auction in (_parse_auction(raw) for raw in payload if isinstance(raw, Mapping))
                if auction is not None
            ]
            if payload and not parsed:
                raise ProviderParseError(
                    f"none of the {len(payload)} TreasuryDirect records carries an auction date"
                )
            return tuple(parsed)

        # Validate the arguments before spending a request on them.
        wanted_kinds = {kind.strip().lower() for kind in kinds}
        wanted_term = normalize_term(term) if term else None
        auctions = [
            auction
            for auction in self.cache.get_or_call(("auctions", window), FISCAL_TTL_SECONDS, fetch)
            if (not wanted_kinds or auction.kind.lower() in wanted_kinds)
            and (not wanted_term or auction.original_term == wanted_term)
        ]
        auctions.sort(key=lambda auction: auction.auction_date, reverse=True)
        return auctions[:limit] if limit else auctions

    def get_auction_demand(self, term: str = "10Y", *, days: int = 200) -> TreasuryAuctionDemand:
        """Latest nominal auction of ``term`` (``2Y``, ``10Y``, ``30Y`` …) vs earlier ones."""
        normalized = normalize_term(term)
        auctions = [
            auction
            for auction in self.list_auctions(term=normalized, days=days)
            if auction.bid_to_cover is not None
        ]
        if not auctions:
            raise ProviderParseError(f"no completed {normalized} auctions in the last {days} days")
        return TreasuryAuctionDemand(term=normalized, auctions=tuple(auctions))

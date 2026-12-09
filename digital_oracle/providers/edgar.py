from __future__ import annotations

import os
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from typing import Any, Mapping

from digital_oracle._version import __version__
from digital_oracle.concurrent import gather
from digital_oracle.http import JsonHttpClient, UrllibJsonClient

from .base import ProviderError, ProviderParseError, SignalProvider

EDGAR_SUBMISSIONS_URL = "https://data.sec.gov/submissions"
EDGAR_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
EDGAR_SEARCH_URL = "https://efts.sec.gov/LATEST/search-index"
EDGAR_ARCHIVES_URL = "https://www.sec.gov/Archives/edgar/data"

#: Form 4 transaction codes that are open-market trades with real money behind
#: them. Everything else (grants "A", option exercises "M", tax withholding
#: "F", gifts "G") is compensation plumbing, not a bet.
FORM4_BUY_CODE = "P"
FORM4_SELL_CODE = "S"
DEFAULT_CONTACT_EMAIL = "digital-oracle@example.com"


@dataclass(frozen=True)
class EdgarInsiderQuery:
    ticker: str
    limit: int = 20


@dataclass(frozen=True)
class EdgarFiling:
    accession_number: str
    form_type: str
    filing_date: str
    report_date: str
    primary_document: str
    description: str


@dataclass(frozen=True)
class EdgarInsiderSummary:
    ticker: str
    company_name: str
    cik: str
    recent_form4s: tuple[EdgarFiling, ...]
    total_form4_count: int


@dataclass(frozen=True)
class EdgarSearchQuery:
    query: str
    forms: str = ""
    date_start: str = ""
    date_end: str = ""
    limit: int = 10


@dataclass(frozen=True)
class EdgarSearchHit:
    entity_name: str
    file_date: str
    form_type: str
    file_number: str
    description: str
    accession_number: str = ""
    period_ending: str = ""


@dataclass(frozen=True)
class EdgarForm4Trade:
    """One non-derivative transaction line from a Form 4."""

    filing_date: str
    transaction_date: str
    owner_name: str
    owner_role: str  # "Director", "Officer: CFO", "10% Owner" ...
    security_title: str
    code: str  # SEC transaction code: P buy, S sell, A grant, M exercise, F tax, G gift
    acquired_or_disposed: str  # "A" | "D"
    shares: float
    price: float | None
    shares_owned_after: float | None
    is_10b5_1: bool  # filed under a pre-arranged trading plan
    accession_number: str

    @property
    def value_usd(self) -> float | None:
        """Dollar amount of the line (``None`` when no price was reported)."""
        if self.price is None or self.price <= 0:
            return None
        return self.shares * self.price

    @property
    def is_open_market_buy(self) -> bool:
        return self.code == FORM4_BUY_CODE

    @property
    def is_open_market_sale(self) -> bool:
        return self.code == FORM4_SELL_CODE


@dataclass(frozen=True)
class EdgarForm4Summary:
    ticker: str
    company_name: str
    cik: str
    trades: tuple[EdgarForm4Trade, ...]  # newest filing first
    filings_parsed: int
    filings_failed: int = 0

    @property
    def open_market_buys(self) -> tuple[EdgarForm4Trade, ...]:
        return tuple(trade for trade in self.trades if trade.is_open_market_buy)

    @property
    def open_market_sales(self) -> tuple[EdgarForm4Trade, ...]:
        return tuple(trade for trade in self.trades if trade.is_open_market_sale)

    @property
    def total_buy_usd(self) -> float:
        return sum(trade.value_usd or 0.0 for trade in self.open_market_buys)

    @property
    def total_sell_usd(self) -> float:
        return sum(trade.value_usd or 0.0 for trade in self.open_market_sales)

    @property
    def net_usd(self) -> float:
        """Open-market buys minus sales. Negative = insiders are net sellers."""
        return self.total_buy_usd - self.total_sell_usd

    @property
    def planned_sale_share(self) -> float | None:
        """Share of sale dollars executed under 10b5-1 plans (scheduled, low signal)."""
        total = self.total_sell_usd
        if total <= 0:
            return None
        planned = sum(trade.value_usd or 0.0 for trade in self.open_market_sales if trade.is_10b5_1)
        return planned / total

    @property
    def latest_filing_date(self) -> str | None:
        dates = [trade.filing_date for trade in self.trades if trade.filing_date]
        return max(dates) if dates else None


def _xml_text(node: ElementTree.Element | None, path: str) -> str:
    if node is None:
        return ""
    found = node.find(path)
    if found is None or found.text is None:
        return ""
    return found.text.strip()


def _xml_number(node: ElementTree.Element | None, path: str) -> float | None:
    text = _xml_text(node, path)
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _xml_flag(node: ElementTree.Element | None, path: str) -> bool:
    return _xml_text(node, path).lower() in ("1", "true")


def _owner_role(owner: ElementTree.Element | None) -> str:
    relationship = owner.find("reportingOwnerRelationship") if owner is not None else None
    if relationship is None:
        return ""
    roles: list[str] = []
    if _xml_flag(relationship, "isDirector"):
        roles.append("Director")
    if _xml_flag(relationship, "isOfficer"):
        title = _xml_text(relationship, "officerTitle")
        roles.append(f"Officer: {title}" if title else "Officer")
    if _xml_flag(relationship, "isTenPercentOwner"):
        roles.append("10% Owner")
    if _xml_flag(relationship, "isOther"):
        roles.append(_xml_text(relationship, "otherText") or "Other")
    return ", ".join(roles)


def parse_form4_xml(
    text: str, *, filing_date: str = "", accession_number: str = ""
) -> list[EdgarForm4Trade]:
    """Non-derivative transactions (actual share trades) from one Form 4 document."""
    try:
        root = ElementTree.fromstring(text.strip())
    except ElementTree.ParseError as exc:
        raise ProviderParseError(f"Form 4 document is not valid XML: {exc}") from exc
    if root.tag != "ownershipDocument":
        raise ProviderParseError(f"expected an ownershipDocument, got <{root.tag}>")

    owner = root.find("reportingOwner")
    owner_name = _xml_text(owner, "reportingOwnerId/rptOwnerName")
    role = _owner_role(owner)
    planned = _xml_flag(root, "aff10b5One")

    trades: list[EdgarForm4Trade] = []
    for line in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        shares = _xml_number(line, "transactionAmounts/transactionShares/value")
        if shares is None or shares <= 0:
            continue
        trades.append(
            EdgarForm4Trade(
                filing_date=filing_date,
                transaction_date=_xml_text(line, "transactionDate/value")[:10],
                owner_name=owner_name,
                owner_role=role,
                security_title=_xml_text(line, "securityTitle/value"),
                code=_xml_text(line, "transactionCoding/transactionCode").upper(),
                acquired_or_disposed=_xml_text(
                    line, "transactionAmounts/transactionAcquiredDisposedCode/value"
                ).upper(),
                shares=shares,
                price=_xml_number(line, "transactionAmounts/transactionPricePerShare/value"),
                shares_owned_after=_xml_number(
                    line, "postTransactionAmounts/sharesOwnedFollowingTransaction/value"
                ),
                is_10b5_1=planned,
                accession_number=accession_number,
            )
        )
    return trades


def _first(value: object) -> str:
    """EDGAR full-text search ships most fields as single-element lists."""
    if isinstance(value, (list, tuple)):
        return str(value[0]) if value else ""
    if value is None:
        return ""
    return str(value)


def _extract_description(source: Mapping[str, Any]) -> str:
    """Extract description from a search hit _source."""
    return _first(source.get("file_description")) or _first(source.get("display_names"))


def _parse_search_hit(source: Mapping[str, Any]) -> EdgarSearchHit:
    # The search index no longer carries ``entity_name`` / ``form_type``: the
    # filer lives in ``display_names`` and the form in ``form``. The old keys
    # are still read first so recorded snapshots keep parsing.
    return EdgarSearchHit(
        entity_name=_first(source.get("entity_name")) or _first(source.get("display_names")),
        file_date=_first(source.get("file_date")),
        form_type=(
            _first(source.get("form_type"))
            or _first(source.get("form"))
            or _first(source.get("root_forms"))
        ),
        file_number=_first(source.get("file_num")),
        description=_extract_description(source),
        accession_number=_first(source.get("adsh")),
        period_ending=_first(source.get("period_ending")),
    )


class EdgarProvider(SignalProvider):
    provider_id = "sec_edgar"
    display_name = "SEC EDGAR"
    capabilities = ("insider_transactions", "filings_search")

    def __init__(
        self,
        http_client: JsonHttpClient | None = None,
        user_email: str | None = None,
    ):
        if http_client is None:
            # SEC EDGAR requires User-Agent with contact email to avoid 403.
            # See: https://www.sec.gov/os/accessing-edgar-data
            # A UA without an email-shaped contact is rejected outright, so fall
            # back to EDGAR_USER_EMAIL and then to a project address rather than
            # letting a bare EdgarProvider() 403 on every call.
            contact = user_email or os.environ.get("EDGAR_USER_EMAIL") or DEFAULT_CONTACT_EMAIL
            ua = f"digital-oracle/{__version__} ({contact})"
            http_client = UrllibJsonClient(headers={
                "Accept": "application/json",
                "User-Agent": ua,
            })
        self.http_client: JsonHttpClient = http_client
        self._ticker_map: dict[str, dict[str, Any]] | None = None

    def _resolve_cik(self, ticker: str) -> tuple[str, str]:
        """Return (cik_padded, company_name) for a ticker."""
        if self._ticker_map is None:
            data = self.http_client.get_json(EDGAR_TICKERS_URL)
            if not isinstance(data, Mapping):
                raise ProviderParseError("expected company_tickers.json to be an object")
            self._ticker_map = {}
            for entry in data.values():
                if not isinstance(entry, Mapping):
                    continue
                t = str(entry.get("ticker", "")).upper()
                if t:
                    self._ticker_map[t] = dict(entry)
        ticker_upper = ticker.strip().upper()
        # SEC writes share classes with a dash (BRK-B), most other sources
        # with a dot (BRK.B).
        entry = self._ticker_map.get(ticker_upper) or self._ticker_map.get(
            ticker_upper.replace(".", "-")
        )
        if not entry:
            raise ProviderError(f"ticker not found in SEC company list: {ticker}")
        cik = str(entry["cik_str"]).zfill(10)
        return cik, str(entry.get("title", ""))

    def get_insider_transactions(self, query: EdgarInsiderQuery) -> EdgarInsiderSummary:
        """Get recent Form 4 filings (insider transactions) for a company."""
        cik, company_name = self._resolve_cik(query.ticker)
        submissions = self.http_client.get_json(
            f"{EDGAR_SUBMISSIONS_URL}/CIK{cik}.json"
        )
        if not isinstance(submissions, Mapping):
            raise ProviderParseError("expected submissions response to be an object")

        filings_block = submissions.get("filings")
        if not isinstance(filings_block, Mapping):
            raise ProviderParseError("expected submissions.filings to be an object")

        recent = filings_block.get("recent")
        if not isinstance(recent, Mapping):
            raise ProviderParseError("expected submissions.filings.recent to be an object")

        forms = recent.get("form", [])
        accession_numbers = recent.get("accessionNumber", [])
        filing_dates = recent.get("filingDate", [])
        report_dates = recent.get("reportDate", [])
        primary_documents = recent.get("primaryDocument", [])
        primary_doc_descriptions = recent.get("primaryDocDescription", [])

        n = len(forms)
        form4_filings: list[EdgarFiling] = []
        total_form4_count = 0
        for i in range(n):
            if str(forms[i]) != "4":
                continue
            total_form4_count += 1
            if len(form4_filings) < query.limit:
                form4_filings.append(
                    EdgarFiling(
                        accession_number=str(accession_numbers[i]) if i < len(accession_numbers) else "",
                        form_type="4",
                        filing_date=str(filing_dates[i]) if i < len(filing_dates) else "",
                        report_date=str(report_dates[i]) if i < len(report_dates) else "",
                        primary_document=str(primary_documents[i]) if i < len(primary_documents) else "",
                        description=str(primary_doc_descriptions[i]) if i < len(primary_doc_descriptions) else "",
                    )
                )

        return EdgarInsiderSummary(
            ticker=query.ticker.strip().upper(),
            company_name=company_name,
            cik=cik,
            recent_form4s=tuple(form4_filings),
            total_form4_count=total_form4_count,
        )

    def get_form4_trades(self, ticker: str, *, limit: int = 10) -> EdgarForm4Summary:
        """Parse the latest ``limit`` Form 4 documents into actual share trades.

        :meth:`get_insider_transactions` only counts filings. This reads each
        filing's XML and returns every non-derivative transaction with its
        shares, price and SEC transaction code, plus dollar totals for the
        open-market buys (code ``P``) and sales (code ``S``) — the lines where
        an insider moved their own money. Grants, option exercises, tax
        withholding and gifts are returned but excluded from the totals.

        One extra request per filing; keep ``limit`` modest (SEC allows 10
        requests per second per client).
        """
        get_text = getattr(self.http_client, "get_text", None)
        if not callable(get_text):
            raise ProviderError("get_form4_trades needs an http client with get_text() for the XML documents")

        summary = self.get_insider_transactions(EdgarInsiderQuery(ticker=ticker, limit=max(1, limit)))
        cik_number = str(int(summary.cik))

        def load(filing: EdgarFiling) -> list[EdgarForm4Trade]:
            # ``primaryDocument`` points at the XSL-rendered view
            # ("xslF345X06/form4.xml"); the raw XML sits beside it without the
            # stylesheet directory.
            document = filing.primary_document.rsplit("/", 1)[-1]
            if not document.lower().endswith(".xml"):
                raise ProviderParseError(f"Form 4 primary document is not XML: {filing.primary_document}")
            accession = filing.accession_number.replace("-", "")
            text = get_text(f"{EDGAR_ARCHIVES_URL}/{cik_number}/{accession}/{document}")
            return parse_form4_xml(
                text, filing_date=filing.filing_date, accession_number=filing.accession_number
            )

        outcome = gather(
            {
                filing.accession_number: (lambda filing=filing: load(filing))
                for filing in summary.recent_form4s
            },
            max_workers=4,
        )
        trades: list[EdgarForm4Trade] = []
        for filing in summary.recent_form4s:
            trades.extend(outcome.results.get(filing.accession_number, []))
        if summary.recent_form4s and not outcome.results:
            first_error = next(iter(outcome.errors.values()))
            raise ProviderError(
                f"none of the {len(summary.recent_form4s)} Form 4 documents for "
                f"{summary.ticker} could be read: {first_error}"
            ) from first_error
        return EdgarForm4Summary(
            ticker=summary.ticker,
            company_name=summary.company_name,
            cik=summary.cik,
            trades=tuple(trades),
            filings_parsed=len(outcome.results),
            filings_failed=len(outcome.errors),
        )

    def search_filings(self, query: EdgarSearchQuery) -> list[EdgarSearchHit]:
        """Full-text search across SEC filings."""
        params: dict[str, object] = {
            "q": query.query,
        }
        if query.forms:
            params["forms"] = query.forms
        if query.date_start and query.date_end:
            params["dateRange"] = "custom"
            params["startdt"] = query.date_start
            params["enddt"] = query.date_end
        elif query.date_start:
            params["dateRange"] = "custom"
            params["startdt"] = query.date_start
        elif query.date_end:
            params["dateRange"] = "custom"
            params["enddt"] = query.date_end

        payload = self.http_client.get_json(EDGAR_SEARCH_URL, params=params)
        if not isinstance(payload, Mapping):
            raise ProviderParseError("expected search response to be an object")

        hits_outer = payload.get("hits")
        if not isinstance(hits_outer, Mapping):
            raise ProviderParseError("expected search response.hits to be an object")

        hits_inner = hits_outer.get("hits", [])
        if not isinstance(hits_inner, list):
            raise ProviderParseError("expected search response.hits.hits to be a list")

        results: list[EdgarSearchHit] = []
        for hit in hits_inner:
            if not isinstance(hit, Mapping):
                continue
            source = hit.get("_source", {})
            if not isinstance(source, Mapping):
                continue
            results.append(_parse_search_hit(source))
            if len(results) >= query.limit:
                break

        return results

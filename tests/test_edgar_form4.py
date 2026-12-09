from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderError, ProviderParseError
from digital_oracle.providers.edgar import (
    EDGAR_SUBMISSIONS_URL,
    EDGAR_TICKERS_URL,
    EdgarForm4Summary,
    EdgarProvider,
    parse_form4_xml,
)


def transaction(
    code: str,
    shares: str,
    price: str | None,
    *,
    acquired: str = "D",
    after: str = "1250000",
    day: str = "2026-12-03",
) -> str:
    price_xml = (
        f"<transactionPricePerShare><value>{price}</value></transactionPricePerShare>"
        if price is not None
        else "<transactionPricePerShare><footnoteId id=\"F1\"/></transactionPricePerShare>"
    )
    return f"""
        <nonDerivativeTransaction>
            <securityTitle><value>Common Stock</value></securityTitle>
            <transactionDate><value>{day}</value></transactionDate>
            <transactionCoding>
                <transactionFormType>4</transactionFormType>
                <transactionCode>{code}</transactionCode>
                <equitySwapInvolved>0</equitySwapInvolved>
            </transactionCoding>
            <transactionAmounts>
                <transactionShares><value>{shares}</value></transactionShares>
                {price_xml}
                <transactionAcquiredDisposedCode><value>{acquired}</value></transactionAcquiredDisposedCode>
            </transactionAmounts>
            <postTransactionAmounts>
                <sharesOwnedFollowingTransaction><value>{after}</value></sharesOwnedFollowingTransaction>
            </postTransactionAmounts>
            <ownershipNature><directOrIndirectOwnership><value>D</value></directOrIndirectOwnership></ownershipNature>
        </nonDerivativeTransaction>"""


DERIVATIVE_TABLE = """
    <derivativeTable>
        <derivativeTransaction>
            <securityTitle><value>Restricted Stock Unit</value></securityTitle>
            <transactionDate><value>2026-12-03</value></transactionDate>
            <transactionCoding><transactionFormType>4</transactionFormType><transactionCode>M</transactionCode></transactionCoding>
            <transactionAmounts>
                <transactionShares><value>50000</value></transactionShares>
                <transactionPricePerShare><value>0</value></transactionPricePerShare>
                <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
            </transactionAmounts>
        </derivativeTransaction>
    </derivativeTable>"""


def form4(
    owner: str,
    lines: Sequence[str],
    *,
    director: bool = False,
    officer_title: str | None = None,
    officer: bool | None = None,
    ten_percent: bool = False,
    other_text: str | None = None,
    planned: str | None = "0",
    derivative: bool = False,
) -> str:
    is_officer = officer if officer is not None else officer_title is not None
    relationship = (
        f"<isDirector>{int(director)}</isDirector>"
        f"<isOfficer>{int(is_officer)}</isOfficer>"
        f"<isTenPercentOwner>{int(ten_percent)}</isTenPercentOwner>"
        f"<isOther>{int(other_text is not None)}</isOther>"
    )
    if officer_title:
        relationship += f"<officerTitle>{officer_title}</officerTitle>"
    if other_text:
        relationship += f"<otherText>{other_text}</otherText>"
    planned_xml = f"<aff10b5One>{planned}</aff10b5One>" if planned is not None else ""
    return f"""<?xml version="1.0"?>
<ownershipDocument>
    <schemaVersion>X0508</schemaVersion>
    <documentType>4</documentType>
    <periodOfReport>2026-12-03</periodOfReport>
    <issuer>
        <issuerCik>0001045810</issuerCik>
        <issuerName>NVIDIA CORP</issuerName>
        <issuerTradingSymbol>NVDA</issuerTradingSymbol>
    </issuer>
    <reportingOwner>
        <reportingOwnerId>
            <rptOwnerCik>0001234567</rptOwnerCik>
            <rptOwnerName>{owner}</rptOwnerName>
        </reportingOwnerId>
        <reportingOwnerRelationship>{relationship}</reportingOwnerRelationship>
    </reportingOwner>
    {planned_xml}
    <nonDerivativeTable>{"".join(lines)}
        <nonDerivativeHolding>
            <securityTitle><value>Common Stock</value></securityTitle>
            <postTransactionAmounts><sharesOwnedFollowingTransaction><value>900000</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
        </nonDerivativeHolding>
    </nonDerivativeTable>{DERIVATIVE_TABLE if derivative else ""}
    <footnotes><footnote id="F1">Bona fide gift.</footnote></footnotes>
    <ownerSignature><signatureName>/s/ Attorney-in-fact</signatureName><signatureDate>2026-12-05</signatureDate></ownerSignature>
</ownershipDocument>
"""


# The four filings the provider tests walk through, newest first.
PLANNED_SALE = form4(  # officer selling under a 10b5-1 plan, plus tax withholding
    "DOE JANE",
    [transaction("S", "10000", "180.00", after="490000"), transaction("F", "2000", "181.00", after="488000")],
    officer_title="EVP and Chief Financial Officer",
    planned="1",
)
GIFT = form4(  # the NVDA gift shape: code G, price 0, derivative table alongside
    "ROE RICHARD",
    [transaction("G", "100000", "0", after="70000000")],
    director=True,
    officer_title="President and CEO",
    derivative=True,
)
PURCHASE = form4(
    "POE MARY",
    [transaction("P", "2000", "175.50", acquired="A", after="12000", day="2026-12-01")],
    director=True,
)
DISCRETIONARY_SALE = form4(
    "BIG HOLDER LP",
    [transaction("S", "5000", "120.00", after="99000000", day="2026-11-27")],
    ten_percent=True,
)


class ParseForm4XmlTests(unittest.TestCase):
    def test_gift_filing(self) -> None:
        trades = parse_form4_xml(GIFT, filing_date="2026-12-05", accession_number="0001045810-26-000122")
        self.assertEqual(len(trades), 1)  # the derivative line is not a share trade
        gift = trades[0]
        self.assertEqual(gift.code, "G")
        self.assertEqual(gift.acquired_or_disposed, "D")
        self.assertEqual(gift.shares, 100000.0)
        self.assertEqual(gift.price, 0.0)
        self.assertIsNone(gift.value_usd)
        self.assertEqual(gift.shares_owned_after, 70000000.0)
        self.assertEqual(gift.transaction_date, "2026-12-03")
        self.assertEqual(gift.security_title, "Common Stock")
        self.assertEqual(gift.owner_name, "ROE RICHARD")
        self.assertEqual(gift.filing_date, "2026-12-05")
        self.assertEqual(gift.accession_number, "0001045810-26-000122")
        self.assertFalse(gift.is_open_market_buy)
        self.assertFalse(gift.is_open_market_sale)

    def test_open_market_sale(self) -> None:
        sale, tax = parse_form4_xml(PLANNED_SALE)
        self.assertEqual(sale.code, "S")
        self.assertTrue(sale.is_open_market_sale)
        self.assertEqual(sale.shares, 10000.0)
        self.assertEqual(sale.price, 180.0)
        self.assertEqual(sale.value_usd, 1_800_000.0)
        self.assertEqual(tax.code, "F")
        self.assertFalse(tax.is_open_market_sale)
        self.assertEqual(tax.value_usd, 362_000.0)

    def test_open_market_purchase(self) -> None:
        buy = parse_form4_xml(PURCHASE)[0]
        self.assertEqual(buy.code, "P")
        self.assertEqual(buy.acquired_or_disposed, "A")
        self.assertTrue(buy.is_open_market_buy)
        self.assertEqual(buy.value_usd, 351_000.0)
        self.assertEqual(buy.transaction_date, "2026-12-01")

    def test_owner_roles(self) -> None:
        self.assertEqual(parse_form4_xml(PURCHASE)[0].owner_role, "Director")
        self.assertEqual(
            parse_form4_xml(PLANNED_SALE)[0].owner_role, "Officer: EVP and Chief Financial Officer"
        )
        self.assertEqual(parse_form4_xml(GIFT)[0].owner_role, "Director, Officer: President and CEO")
        self.assertEqual(parse_form4_xml(DISCRETIONARY_SALE)[0].owner_role, "10% Owner")

    def test_other_and_untitled_roles(self) -> None:
        lines = [transaction("S", "10", "5")]
        self.assertEqual(parse_form4_xml(form4("X", lines, other_text="Former Director"))[0].owner_role, "Former Director")
        self.assertEqual(parse_form4_xml(form4("X", lines, officer=True))[0].owner_role, "Officer")
        self.assertEqual(parse_form4_xml(form4("X", lines))[0].owner_role, "")

    def test_10b5_1_flag(self) -> None:
        self.assertTrue(all(trade.is_10b5_1 for trade in parse_form4_xml(PLANNED_SALE)))
        self.assertFalse(parse_form4_xml(PURCHASE)[0].is_10b5_1)
        lines = [transaction("S", "10", "5")]
        self.assertTrue(parse_form4_xml(form4("X", lines, planned="true"))[0].is_10b5_1)
        self.assertFalse(parse_form4_xml(form4("X", lines, planned=None))[0].is_10b5_1)  # pre-2023 schema

    def test_missing_price_and_zero_share_lines(self) -> None:
        document = form4(
            "X",
            [transaction("A", "2500", None, acquired="A"), transaction("S", "0", "10"), transaction("S", "n/a", "10")],
        )
        trades = parse_form4_xml(document)
        self.assertEqual(len(trades), 1)
        self.assertIsNone(trades[0].price)
        self.assertIsNone(trades[0].value_usd)

    def test_fractional_shares_and_timezone_suffixed_dates(self) -> None:
        document = form4("X", [transaction("s", "12.5", "100.10", day="2026-12-03-05:00")])
        trade = parse_form4_xml(document)[0]
        self.assertEqual(trade.code, "S")
        self.assertEqual(trade.transaction_date, "2026-12-03")
        self.assertAlmostEqual(trade.value_usd, 1251.25)

    def test_holdings_only_document_has_no_trades(self) -> None:
        self.assertEqual(parse_form4_xml(form4("X", [], derivative=True)), [])

    def test_encoding_declaration_is_accepted(self) -> None:
        document = PURCHASE.replace('<?xml version="1.0"?>', '<?xml version="1.0" encoding="UTF-8"?>')
        self.assertEqual(len(parse_form4_xml(document)), 1)

    def test_invalid_xml(self) -> None:
        for text in ("<html><body>Rate limit exceeded<br></body></html>", "", "not xml at all"):
            with self.subTest(text=text):
                with self.assertRaises(ProviderParseError):
                    parse_form4_xml(text)

    def test_wrong_root(self) -> None:
        with self.assertRaises(ProviderParseError) as ctx:
            parse_form4_xml("<edgarSubmission><formType>144</formType></edgarSubmission>")
        self.assertIn("edgarSubmission", str(ctx.exception))


TICKERS = {
    "0": {"cik_str": 1045810, "ticker": "NVDA", "title": "NVIDIA CORP"},
    "1": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
}
SUBMISSIONS_URL = f"{EDGAR_SUBMISSIONS_URL}/CIK0001045810.json"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/1045810"
DOC_PLANNED = f"{ARCHIVE}/000104581026000130/wk-form4_1796774400.xml"
DOC_GIFT = f"{ARCHIVE}/000104581026000122/form4.xml"
DOC_PURCHASE = f"{ARCHIVE}/000119764926000007/primary_doc.xml"
DOC_DISCRETIONARY = f"{ARCHIVE}/000090514826003311/ownership.xml"

SUBMISSIONS = {
    "cik": "0001045810",
    "name": "NVIDIA CORP",
    "filings": {
        "recent": {
            "accessionNumber": [
                "0001045810-26-000130",
                "0001045810-26-000125",
                "0001045810-26-000122",
                "0001197649-26-000007",
                "0000905148-26-003311",
            ],
            "filingDate": ["2026-12-08", "2026-12-07", "2026-12-05", "2026-12-02", "2026-11-30"],
            "reportDate": ["2026-12-04", "2026-12-07", "2026-12-03", "2026-12-01", "2026-11-27"],
            "form": ["4", "8-K", "4", "4", "4"],
            "primaryDocument": [
                "xslF345X06/wk-form4_1796774400.xml",
                "nvda-20261207.htm",
                "xslF345X06/form4.xml",
                "xslF345X05/primary_doc.xml",
                "ownership.xml",
            ],
            "primaryDocDescription": ["FORM 4", "8-K", "FORM 4", "FORM 4", "FORM 4"],
        }
    },
}

DOCUMENTS = {
    DOC_PLANNED: PLANNED_SALE,
    DOC_GIFT: GIFT,
    DOC_PURCHASE: PURCHASE,
    DOC_DISCRETIONARY: DISCRETIONARY_SALE,
}


class FakeEdgarClient:
    def __init__(
        self,
        documents: Mapping[str, str | Exception] | None = None,
        *,
        submissions: Mapping[str, Any] = SUBMISSIONS,
    ) -> None:
        self.documents = dict(DOCUMENTS if documents is None else documents)
        self.submissions = submissions
        self.json_calls: list[str] = []
        self.text_calls: list[str] = []
        self._lock = threading.Lock()

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.json_calls.append(url)
        if url == EDGAR_TICKERS_URL:
            return TICKERS
        if url == SUBMISSIONS_URL:
            return self.submissions
        raise AssertionError(f"unexpected url {url}")

    def get_text(self, url: str, *, params: Mapping[str, object] | None = None) -> str:
        with self._lock:
            self.text_calls.append(url)
        value = self.documents.get(url)
        if value is None:
            raise HttpClientError(f"request failed (HTTP 404 Not Found): {url}", status=404, url=url)
        if isinstance(value, Exception):
            raise value
        return value


class JsonOnlyClient:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append(url)
        return TICKERS if url == EDGAR_TICKERS_URL else SUBMISSIONS


def with_documents(**replaced: Any) -> dict[str, Any]:
    documents: dict[str, Any] = dict(DOCUMENTS)
    for name, value in replaced.items():
        url = {"planned": DOC_PLANNED, "gift": DOC_GIFT, "purchase": DOC_PURCHASE, "discretionary": DOC_DISCRETIONARY}[name]
        if value is None:
            del documents[url]
        else:
            documents[url] = value
    return documents


class GetForm4TradesTests(unittest.TestCase):
    def test_document_urls(self) -> None:
        client = FakeEdgarClient()
        EdgarProvider(client).get_form4_trades("nvda")
        # CIK without leading zeros, accession without dashes, raw XML beside
        # the xslF345X06/ rendering.
        self.assertEqual(
            sorted(client.text_calls), sorted([DOC_PLANNED, DOC_GIFT, DOC_PURCHASE, DOC_DISCRETIONARY])
        )
        self.assertEqual(DOC_GIFT, "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000122/form4.xml")
        self.assertEqual(client.json_calls, [EDGAR_TICKERS_URL, SUBMISSIONS_URL])

    def test_summary_identity_and_order(self) -> None:
        summary = EdgarProvider(FakeEdgarClient()).get_form4_trades("nvda")
        self.assertEqual(summary.ticker, "NVDA")
        self.assertEqual(summary.company_name, "NVIDIA CORP")
        self.assertEqual(summary.cik, "0001045810")
        self.assertEqual(summary.filings_parsed, 4)
        self.assertEqual(summary.filings_failed, 0)
        self.assertEqual([trade.code for trade in summary.trades], ["S", "F", "G", "P", "S"])  # newest filing first
        self.assertEqual(summary.trades[0].filing_date, "2026-12-08")
        self.assertEqual(summary.trades[0].accession_number, "0001045810-26-000130")
        self.assertEqual(summary.latest_filing_date, "2026-12-08")

    def test_totals_only_count_open_market_trades(self) -> None:
        summary = EdgarProvider(FakeEdgarClient()).get_form4_trades("NVDA")
        self.assertEqual(len(summary.open_market_buys), 1)
        self.assertEqual(len(summary.open_market_sales), 2)
        self.assertEqual(summary.total_buy_usd, 351_000.0)
        self.assertEqual(summary.total_sell_usd, 2_400_000.0)  # the F and G lines are excluded
        self.assertEqual(summary.net_usd, -2_049_000.0)

    def test_planned_sale_share(self) -> None:
        summary = EdgarProvider(FakeEdgarClient()).get_form4_trades("NVDA")
        self.assertAlmostEqual(summary.planned_sale_share, 0.75)

    def test_limit_bounds_the_documents_read(self) -> None:
        client = FakeEdgarClient()
        summary = EdgarProvider(client).get_form4_trades("NVDA", limit=2)
        self.assertEqual(sorted(client.text_calls), sorted([DOC_PLANNED, DOC_GIFT]))
        self.assertEqual(summary.filings_parsed, 2)
        self.assertEqual(summary.total_buy_usd, 0.0)
        self.assertEqual(summary.planned_sale_share, 1.0)
        client = FakeEdgarClient()
        EdgarProvider(client).get_form4_trades("NVDA", limit=0)
        self.assertEqual(client.text_calls, [DOC_PLANNED])

    def test_partial_document_failure_is_counted(self) -> None:
        client = FakeEdgarClient(with_documents(discretionary=None, gift="<html>Request Rate Threshold Exceeded</html>"))
        summary = EdgarProvider(client).get_form4_trades("NVDA")
        self.assertEqual(summary.filings_parsed, 2)
        self.assertEqual(summary.filings_failed, 2)
        self.assertEqual([trade.code for trade in summary.trades], ["S", "F", "P"])
        self.assertEqual(summary.total_sell_usd, 1_800_000.0)
        self.assertEqual(summary.net_usd, 351_000.0 - 1_800_000.0)

    def test_non_xml_primary_document_is_a_failure_without_a_request(self) -> None:
        submissions = {"filings": {"recent": dict(SUBMISSIONS["filings"]["recent"])}}
        documents = list(submissions["filings"]["recent"]["primaryDocument"])
        documents[2] = "form4.htm"
        submissions["filings"]["recent"]["primaryDocument"] = documents
        client = FakeEdgarClient(submissions=submissions)
        summary = EdgarProvider(client).get_form4_trades("NVDA")
        self.assertEqual(summary.filings_failed, 1)
        self.assertEqual(summary.filings_parsed, 3)
        self.assertEqual(len(client.text_calls), 3)

    def test_all_documents_failing_raises(self) -> None:
        client = FakeEdgarClient({})
        with self.assertRaises(ProviderError) as ctx:
            EdgarProvider(client).get_form4_trades("NVDA")
        self.assertIn("none of the 4 Form 4 documents", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, HttpClientError)

    def test_company_without_form4_filings(self) -> None:
        submissions = {
            "filings": {
                "recent": {
                    "accessionNumber": ["0001045810-26-000125"],
                    "filingDate": ["2026-12-07"],
                    "reportDate": ["2026-12-07"],
                    "form": ["8-K"],
                    "primaryDocument": ["nvda-20261207.htm"],
                    "primaryDocDescription": ["8-K"],
                }
            }
        }
        client = FakeEdgarClient(submissions=submissions)
        summary = EdgarProvider(client).get_form4_trades("NVDA")
        self.assertEqual(summary.trades, ())
        self.assertEqual(summary.filings_parsed, 0)
        self.assertEqual(client.text_calls, [])
        self.assertEqual(summary.net_usd, 0.0)
        self.assertIsNone(summary.planned_sale_share)
        self.assertIsNone(summary.latest_filing_date)

    def test_client_without_get_text_raises_before_any_request(self) -> None:
        client = JsonOnlyClient()
        with self.assertRaises(ProviderError) as ctx:
            EdgarProvider(client).get_form4_trades("NVDA")
        self.assertIn("get_text", str(ctx.exception))
        self.assertEqual(client.calls, [])

    def test_unknown_ticker(self) -> None:
        client = FakeEdgarClient()
        with self.assertRaises(ProviderError):
            EdgarProvider(client).get_form4_trades("ZZZZ")
        self.assertEqual(client.text_calls, [])

    def test_summary_without_sales_has_no_planned_share(self) -> None:
        buys = tuple(parse_form4_xml(PURCHASE, filing_date="2026-12-02"))
        summary = EdgarForm4Summary(ticker="NVDA", company_name="NVIDIA CORP", cik="0001045810", trades=buys, filings_parsed=1)
        self.assertIsNone(summary.planned_sale_share)
        self.assertEqual(summary.net_usd, 351_000.0)
        self.assertEqual(summary.open_market_sales, ())


if __name__ == "__main__":
    unittest.main()

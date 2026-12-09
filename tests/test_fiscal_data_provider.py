from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.cache import TTLCache
from digital_oracle.http import HttpClientError
from digital_oracle.providers._series import Observation
from digital_oracle.providers.base import ProviderParseError
from digital_oracle.providers.fiscal_data import (
    DTS_CASH_BALANCE_URL,
    TGA_CLOSING_ACCOUNT,
    TREASURYDIRECT_AUCTIONED_URL,
    FiscalDataProvider,
    TgaBalance,
    TreasuryAuctionDemand,
    normalize_term,
)


def tga_row(day: str, millions: object) -> dict[str, Any]:
    return {"record_date": day, "account_type": TGA_CLOSING_ACCOUNT, "open_today_bal": millions}


#: Newest first, as ``sort=-record_date`` returns it; balances in USD millions.
TGA_PAYLOAD = {
    "data": [
        tga_row("2026-12-08", "843211"),
        tga_row("2026-12-07", "851902"),
        tga_row("2026-12-04", "838450"),
        tga_row("2026-12-01", "902117"),
        tga_row("2026-11-06", "780003"),
    ],
    "meta": {"count": 5, "labels": {"record_date": "Record Date"}, "total-count": 5, "total-pages": 1},
    "links": {"self": "&page%5Bnumber%5D=1&page%5Bsize%5D=60"},
}


def auction(
    close_date: str,
    *,
    cusip: str = "91282CRX1",
    kind: str = "Note",
    security_type: str | None = None,
    term: str = "10-Year",
    original_term: str | None = None,
    high_yield: str = "4.977",
    bid_to_cover: str = "2.64",
    offering: str = "39000000000",
    reopening: str = "No",
    awarded: tuple[str, str, str] = ("28470252400", "8762800000", "1552000000"),
) -> dict[str, Any]:
    """One TreasuryDirect ``auctioned`` record (every value a string)."""
    return {
        "cusip": cusip,
        "securityType": security_type or kind,
        "type": kind,
        "securityTerm": term,
        "originalSecurityTerm": original_term or term,
        "competitiveAuctionCloseDate": f"{close_date}T00:00:00",
        "issueDate": "2026-12-15T00:00:00",
        "highYield": high_yield,
        "bidToCoverRatio": bid_to_cover,
        "offeringAmount": offering,
        "reopening": reopening,
        "indirectBiddersCompetitiveParAwarded": awarded[0],
        "directBiddersCompetitiveParAwarded": awarded[1],
        "primaryDealersCompetitiveParAwarded": awarded[2],
    }


AUCTIONS_PAYLOAD = [
    auction("2026-12-09", cusip="912797XR3", kind="Bill", term="17-Week", high_yield="",
            bid_to_cover="2.83", offering="75000000000",
            awarded=("43849425000", "4428160000", "25729670000")),
    auction("2026-12-08", term="9-Year 11-Month", original_term="10-Year", reopening="Yes"),
    auction("2026-12-07", cusip="91282CSA0", term="3-Year", high_yield="4.512", bid_to_cover="2.55",
            offering="58000000000"),
    auction("2026-11-19", cusip="91282CRV5", kind="TIPS", security_type="Note", term="9-Year 8-Month",
            original_term="10-Year", high_yield="2.105", bid_to_cover="2.41", reopening="Yes"),
    auction("2026-11-12", cusip="912810UQ9", kind="Bond", term="30-Year", high_yield="5.120",
            bid_to_cover="2.33", offering="25000000000"),
    auction("2026-11-10", term="10-Year", high_yield="4.850", bid_to_cover="2.58",
            offering="42000000000", awarded=("27000000000", "9000000000", "6000000000")),
    auction("2026-10-07", cusip="91282CQZ7", term="9-Year 10-Month", original_term="10-Year",
            high_yield="4.701", bid_to_cover="2.48", reopening="Yes"),
    auction("2026-10-22", cusip="91282CRB9", kind="FRN", security_type="Note", term="2-Year",
            high_yield="", bid_to_cover="3.02"),
]


class FakeJsonClient:
    def __init__(self, answers: Mapping[str, Any]) -> None:
        self.answers = dict(answers)
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, params))
        if url not in self.answers:
            raise HttpClientError("http error 404", status=404, url=url)
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer


def tga_provider(payload: Any = TGA_PAYLOAD) -> tuple[FiscalDataProvider, FakeJsonClient]:
    client = FakeJsonClient({DTS_CASH_BALANCE_URL: payload})
    return FiscalDataProvider(client), client


def auction_provider(payload: Any = AUCTIONS_PAYLOAD) -> tuple[FiscalDataProvider, FakeJsonClient]:
    client = FakeJsonClient({TREASURYDIRECT_AUCTIONED_URL: payload})
    return FiscalDataProvider(client), client


class TgaBalanceTests(unittest.TestCase):
    def test_balance_is_converted_from_millions_to_dollars(self) -> None:
        provider, _ = tga_provider()
        tga = provider.get_tga_balance()

        self.assertEqual(tga.as_of, "2026-12-08")
        self.assertEqual(tga.balance_usd, 843_211_000_000.0)
        self.assertEqual(tga.observations[0], Observation("2026-11-06", 780_003_000_000.0))
        self.assertEqual(len(tga.observations), 5)

    def test_deltas(self) -> None:
        provider, _ = tga_provider()
        tga = provider.get_tga_balance()

        self.assertEqual(tga.delta_1d, -8_691_000_000.0)    # vs 12-07
        self.assertEqual(tga.delta_7d, -58_906_000_000.0)   # vs 12-01
        self.assertEqual(tga.delta_30d, 63_208_000_000.0)   # target 11-08 → 11-06

    def test_request_shape(self) -> None:
        provider, client = tga_provider()
        provider.get_tga_balance()

        self.assertEqual(client.calls, [(DTS_CASH_BALANCE_URL, {
            "filter": "account_type:eq:Treasury General Account (TGA) Closing Balance",
            "fields": "record_date,account_type,open_today_bal",
            "sort": "-record_date",
            "page[size]": 60,
        })])

    def test_page_size_is_clamped(self) -> None:
        provider, client = tga_provider()
        provider.get_tga_balance(days=1)
        provider.get_tga_balance(days=90)
        provider.get_tga_balance(days=5000)

        self.assertEqual([params["page[size]"] for _, params in client.calls], [10, 90, 400])

    def test_null_and_junk_rows_are_skipped(self) -> None:
        payload = {"data": [
            tga_row("2026-12-08", "null"),
            tga_row("2026-12-07", "851902"),
            tga_row("", "838450"),
            tga_row("2026-12-03", None),
            "noise",
            tga_row("2026-12-04", 838450),
        ]}
        provider, _ = tga_provider(payload)
        tga = provider.get_tga_balance()

        self.assertEqual([row.date for row in tga.observations], ["2026-12-04", "2026-12-07"])
        self.assertEqual(tga.balance_usd, 851_902_000_000.0)

    def test_single_row_has_no_deltas(self) -> None:
        provider, _ = tga_provider({"data": [tga_row("2026-12-08", "843211")]})
        tga = provider.get_tga_balance()

        self.assertIsNone(tga.delta_1d)
        self.assertIsNone(tga.delta_7d)
        self.assertIsNone(tga.delta_30d)

    def test_model_delta_7d_respects_the_window(self) -> None:
        tga = TgaBalance((Observation("2026-11-06", 7.8e11), Observation("2026-12-08", 8.4e11)))
        self.assertAlmostEqual(tga.delta_1d, 6.0e10)
        self.assertIsNone(tga.delta_7d)  # nothing near 12-01
        self.assertAlmostEqual(tga.delta_30d, 6.0e10)

    def test_malformed_payloads_raise(self) -> None:
        cases = ([], {}, {"data": None}, {"data": []}, {"data": [tga_row("2026-12-08", "null")]},
                 {"error": "Invalid Query Param", "message": "Invalid query parameter 'filter'"})
        for payload in cases:
            with self.subTest(payload=payload):
                provider, _ = tga_provider(payload)
                with self.assertRaises(ProviderParseError):
                    provider.get_tga_balance()

    def test_repeat_calls_are_cached_per_page_size(self) -> None:
        provider, client = tga_provider()
        provider.get_tga_balance()
        provider.get_tga_balance(days=60)
        provider.get_tga_balance(days=120)
        self.assertEqual(len(client.calls), 2)

    def test_http_errors_propagate(self) -> None:
        provider = FiscalDataProvider(FakeJsonClient({}))
        with self.assertRaises(HttpClientError):
            provider.get_tga_balance()

    def test_bad_answers_are_not_cached(self) -> None:
        """An error body or a hollow statement must not be replayed for the 30-minute TTL."""
        cases = ({}, {"data": []}, {"data": [tga_row("2026-12-08", "null")]},
                 {"error": "Invalid Query Param", "message": "Invalid query parameter 'filter'"})
        for bad in cases:
            with self.subTest(bad=bad):
                client = FakeJsonClient({DTS_CASH_BALANCE_URL: bad})
                provider = FiscalDataProvider(client, cache=TTLCache())
                with self.assertRaises(ProviderParseError):
                    provider.get_tga_balance()
                self.assertEqual(provider.cache.stats()["entries"], 0)

                client.answers[DTS_CASH_BALANCE_URL] = TGA_PAYLOAD
                good = provider.get_tga_balance()
                self.assertEqual(good.as_of, max(row["record_date"] for row in TGA_PAYLOAD["data"]))
                self.assertEqual(len(client.calls), 2)
                # The parsed balance is what gets cached.
                self.assertIs(provider.get_tga_balance(), good)
                self.assertEqual(len(client.calls), 2)


class NormalizeTermTests(unittest.TestCase):
    def test_accepted_spellings(self) -> None:
        for text in ("10y", "10Y", "10-year", "10-Year", "10 Year", " 10yr ", "10YEAR", "010Y"):
            with self.subTest(term=text):
                self.assertEqual(normalize_term(text), "10-Year")
        self.assertEqual(normalize_term("2y"), "2-Year")
        self.assertEqual(normalize_term("30-YEAR"), "30-Year")

    def test_rejected_spellings(self) -> None:
        for text in ("", "y", "ten-year", "10", "17-Week", "10Y2Y", "9-Year 11-Month", "-5y"):
            with self.subTest(term=text):
                with self.assertRaises(ValueError):
                    normalize_term(text)


class ListAuctionsTests(unittest.TestCase):
    def test_default_lists_nominal_coupons_newest_first(self) -> None:
        provider, _ = auction_provider()
        auctions = provider.list_auctions()

        self.assertEqual(
            [(a.auction_date, a.kind, a.original_term) for a in auctions],
            [
                ("2026-12-08", "Note", "10-Year"),
                ("2026-12-07", "Note", "3-Year"),
                ("2026-11-12", "Bond", "30-Year"),
                ("2026-11-10", "Note", "10-Year"),
                ("2026-10-07", "Note", "10-Year"),
            ],
        )

    def test_parses_one_auction_fully(self) -> None:
        provider, _ = auction_provider()
        latest = provider.list_auctions(term="10Y")[0]

        self.assertEqual(latest.cusip, "91282CRX1")
        self.assertEqual((latest.security_type, latest.kind), ("Note", "Note"))
        self.assertEqual((latest.term, latest.original_term), ("9-Year 11-Month", "10-Year"))
        self.assertEqual((latest.auction_date, latest.issue_date), ("2026-12-08", "2026-12-15"))
        self.assertEqual((latest.high_yield, latest.bid_to_cover), (4.977, 2.64))
        self.assertEqual(latest.offering_amount_usd, 39_000_000_000.0)
        self.assertTrue(latest.is_reopening)

    def test_bidder_shares_sum_to_one(self) -> None:
        provider, _ = auction_provider()
        latest = provider.list_auctions(term="10Y")[0]
        total = 28470252400 + 8762800000 + 1552000000

        self.assertAlmostEqual(latest.indirect_share, 28470252400 / total)
        self.assertAlmostEqual(latest.direct_share, 8762800000 / total)
        self.assertAlmostEqual(latest.dealer_share, 1552000000 / total)
        self.assertAlmostEqual(latest.indirect_share + latest.direct_share + latest.dealer_share, 1.0)

    def test_request_shape_and_window_clamp(self) -> None:
        provider, client = auction_provider()
        provider.list_auctions()
        provider.list_auctions(days=1)
        provider.list_auctions(days=5000)

        self.assertEqual(client.calls[0], (TREASURYDIRECT_AUCTIONED_URL, {"format": "json", "days": 200}))
        self.assertEqual([params["days"] for _, params in client.calls], [200, 7, 730])

    def test_term_matches_the_original_term_of_reopenings(self) -> None:
        provider, _ = auction_provider()
        tens = provider.list_auctions(term="10-year")

        self.assertEqual([a.auction_date for a in tens], ["2026-12-08", "2026-11-10", "2026-10-07"])
        self.assertEqual([a.is_reopening for a in tens], [True, False, True])
        self.assertEqual(provider.list_auctions(term="7Y"), [])

    def test_kinds_filter(self) -> None:
        provider, _ = auction_provider()

        self.assertEqual([a.kind for a in provider.list_auctions(kinds=("Bill",))], ["Bill"])
        self.assertEqual([a.kind for a in provider.list_auctions(kinds=("tips", " FRN "))], ["TIPS", "FRN"])
        self.assertEqual(len(provider.list_auctions(kinds=())), len(AUCTIONS_PAYLOAD))

    def test_tips_reopening_is_not_a_nominal_ten_year(self) -> None:
        provider, _ = auction_provider()
        tips = provider.list_auctions(term="10Y", kinds=("TIPS",))

        self.assertEqual([(a.cusip, a.security_type, a.kind) for a in tips], [("91282CRV5", "Note", "TIPS")])
        self.assertNotIn("91282CRV5", [a.cusip for a in provider.list_auctions(term="10Y")])

    def test_bill_has_no_high_yield(self) -> None:
        provider, _ = auction_provider()
        bill = provider.list_auctions(kinds=("Bill",))[0]

        self.assertIsNone(bill.high_yield)
        self.assertEqual(bill.bid_to_cover, 2.83)
        self.assertEqual((bill.term, bill.original_term), ("17-Week", "17-Week"))

    def test_limit(self) -> None:
        provider, _ = auction_provider()

        self.assertEqual([a.auction_date for a in provider.list_auctions(limit=2)], ["2026-12-08", "2026-12-07"])
        self.assertEqual(len(provider.list_auctions(limit=None)), 5)

    def test_auction_date_field_wins_over_the_close_date(self) -> None:
        record = auction("2026-12-08")
        record["auctionDate"] = "2026-12-07T00:00:00"
        provider, _ = auction_provider([record])
        self.assertEqual(provider.list_auctions()[0].auction_date, "2026-12-07")

    def test_sparse_records(self) -> None:
        undated = auction("2026-12-08")
        del undated["competitiveAuctionCloseDate"]
        sparse = {"type": "Note", "securityTerm": "5-Year", "auctionDate": "2026-11-25T00:00:00",
                  "bidToCoverRatio": "2.39"}
        provider, _ = auction_provider(["noise", undated, sparse])
        auctions = provider.list_auctions()

        self.assertEqual(len(auctions), 1)
        only = auctions[0]
        self.assertEqual((only.cusip, only.security_type, only.issue_date), ("", "", ""))
        self.assertEqual((only.term, only.original_term), ("5-Year", "5-Year"))
        self.assertIsNone(only.high_yield)
        self.assertIsNone(only.offering_amount_usd)
        self.assertFalse(only.is_reopening)
        self.assertEqual((only.indirect_share, only.direct_share, only.dealer_share), (None, None, None))

    def test_non_list_payload_raises(self) -> None:
        for payload in ({}, None, {"error": "bad request"}):
            with self.subTest(payload=payload):
                provider, _ = auction_provider(payload)
                with self.assertRaises(ProviderParseError):
                    provider.list_auctions()

    def test_bad_answers_are_not_cached(self) -> None:
        """An error body, or a list with no auction in it, is retried instead of cached."""
        for bad in ({"error": "bad request"}, None, [{"cusip": "91282CAA1"}], ["<html>"]):
            with self.subTest(bad=bad):
                client = FakeJsonClient({TREASURYDIRECT_AUCTIONED_URL: bad})
                provider = FiscalDataProvider(client, cache=TTLCache())
                with self.assertRaises(ProviderParseError):
                    provider.list_auctions()
                self.assertEqual(provider.cache.stats()["entries"], 0)

                client.answers[TREASURYDIRECT_AUCTIONED_URL] = AUCTIONS_PAYLOAD
                self.assertTrue(provider.list_auctions())
                self.assertEqual(provider.get_auction_demand("10Y").term, "10-Year")
                self.assertEqual(len(client.calls), 2)

    def test_an_empty_window_is_a_valid_answer(self) -> None:
        provider, client = auction_provider([])
        self.assertEqual(provider.list_auctions(), [])
        self.assertEqual(provider.list_auctions(term="10Y"), [])
        self.assertEqual(len(client.calls), 1)

    def test_filtering_one_call_does_not_narrow_the_cached_list(self) -> None:
        provider, client = auction_provider()
        ten_year = provider.list_auctions(term="10Y", limit=1)
        ten_year.clear()
        everything = provider.list_auctions(kinds=())
        self.assertGreater(len(everything), len(provider.list_auctions(term="10Y")))
        self.assertEqual(len(client.calls), 1)

    def test_invalid_term_raises_value_error(self) -> None:
        provider, client = auction_provider()
        with self.assertRaises(ValueError):
            provider.list_auctions(term="ten years")
        self.assertEqual(client.calls, [], "a bad argument must not cost a request")

    def test_one_fetch_serves_every_term(self) -> None:
        client = FakeJsonClient({TREASURYDIRECT_AUCTIONED_URL: AUCTIONS_PAYLOAD})
        provider = FiscalDataProvider(client, cache=TTLCache())
        provider.list_auctions(term="10Y")
        provider.list_auctions(term="30Y")
        provider.get_auction_demand("3Y")
        self.assertEqual(len(client.calls), 1)


class AuctionDemandTests(unittest.TestCase):
    def test_latest_against_previous(self) -> None:
        provider, _ = auction_provider()
        demand = provider.get_auction_demand("10y")

        self.assertEqual(demand.term, "10-Year")
        self.assertEqual(len(demand.auctions), 3)
        self.assertEqual(demand.latest.auction_date, "2026-12-08")
        self.assertEqual(demand.previous.auction_date, "2026-11-10")
        self.assertEqual(demand.bid_to_cover_change, 0.06)
        self.assertEqual(demand.high_yield_change, 0.127)
        self.assertAlmostEqual(demand.average_bid_to_cover, (2.58 + 2.48) / 2)

    def test_default_term_is_the_ten_year(self) -> None:
        provider, _ = auction_provider()
        self.assertEqual(provider.get_auction_demand().term, "10-Year")

    def test_single_auction_has_no_comparison(self) -> None:
        provider, _ = auction_provider()
        demand = provider.get_auction_demand("30Y")

        self.assertEqual(demand.latest.kind, "Bond")
        self.assertIsNone(demand.previous)
        self.assertIsNone(demand.bid_to_cover_change)
        self.assertIsNone(demand.high_yield_change)
        self.assertIsNone(demand.average_bid_to_cover)

    def test_announced_but_unsettled_auctions_are_left_out(self) -> None:
        pending = auction("2026-12-10", bid_to_cover="", high_yield="")
        provider, _ = auction_provider([pending, *AUCTIONS_PAYLOAD])
        demand = provider.get_auction_demand("10Y")

        self.assertEqual(demand.latest.auction_date, "2026-12-08")
        self.assertEqual(len(demand.auctions), 3)

    def test_missing_yield_on_the_previous_auction(self) -> None:
        payload = [auction("2026-12-08"), auction("2026-11-10", high_yield="", bid_to_cover="2.58")]
        provider, _ = auction_provider(payload)
        demand = provider.get_auction_demand("10Y")

        self.assertEqual(demand.bid_to_cover_change, 0.06)
        self.assertIsNone(demand.high_yield_change)

    def test_no_auctions_of_the_term_raises(self) -> None:
        provider, _ = auction_provider()
        with self.assertRaises(ProviderParseError) as caught:
            provider.get_auction_demand("7Y", days=90)
        self.assertIn("7-Year", str(caught.exception))
        self.assertIn("90", str(caught.exception))

    def test_days_is_forwarded(self) -> None:
        provider, client = auction_provider()
        provider.get_auction_demand("10Y", days=365)
        self.assertEqual(client.calls[0][1], {"format": "json", "days": 365})

    def test_demand_model_handles_missing_ratios(self) -> None:
        provider, _ = auction_provider()
        tens = provider.list_auctions(term="10Y")
        demand = TreasuryAuctionDemand(term="10-Year", auctions=tuple(tens[:1]))
        self.assertIsNone(demand.average_bid_to_cover)
        self.assertEqual(demand.latest, tens[0])


if __name__ == "__main__":
    unittest.main()

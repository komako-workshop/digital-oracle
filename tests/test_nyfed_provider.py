from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path
from typing import Any, Mapping
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle.cache import TTLCache
from digital_oracle.http import HttpClientError
from digital_oracle.providers import nyfed as nyfed_module
from digital_oracle.providers._series import Observation
from digital_oracle.providers.base import ProviderParseError
from digital_oracle.providers.nyfed import (
    NYFED_API_URL,
    NyFedFacilityUsage,
    NyFedOperation,
    NyFedProvider,
    NyFedRate,
)

LATEST_URL = f"{NYFED_API_URL}/rates/all/latest.json"
REPO_URL = f"{NYFED_API_URL}/rp/results/search.json"

LATEST_RATES = {
    "refRates": [
        {"effectiveDate": "2026-12-09", "type": "SOFRAI", "average30day": 3.93603, "average90day": 3.90396,
         "average180day": 3.79375, "index": 1.2704882, "revisionIndicator": ""},
        {"effectiveDate": "2026-12-08", "type": "EFFR", "percentRate": 3.89, "percentPercentile1": 3.86,
         "percentPercentile25": 3.88, "percentPercentile75": 3.9, "percentPercentile99": 3.95,
         "targetRateFrom": 3.75, "targetRateTo": 4.0, "volumeInBillions": 93, "revisionIndicator": ""},
        {"effectiveDate": "2026-12-08", "type": "OBFR", "percentRate": 3.88, "percentPercentile1": 3.8,
         "percentPercentile25": 3.87, "percentPercentile75": 3.89, "percentPercentile99": 3.95,
         "volumeInBillions": 176, "revisionIndicator": ""},
        {"effectiveDate": "2026-12-08", "type": "TGCR", "percentRate": 3.89, "percentPercentile1": 3.8,
         "percentPercentile25": 3.89, "percentPercentile75": 3.9, "percentPercentile99": 3.92,
         "volumeInBillions": 1309, "revisionIndicator": ""},
        {"effectiveDate": "2026-12-08", "type": "BGCR", "percentRate": 3.89, "percentPercentile1": 3.8,
         "percentPercentile25": 3.89, "percentPercentile75": 3.9, "percentPercentile99": 3.95,
         "volumeInBillions": 1337, "revisionIndicator": ""},
        {"effectiveDate": "2026-12-08", "type": "SOFR", "percentRate": 3.91, "percentPercentile1": 3.86,
         "percentPercentile25": 3.89, "percentPercentile75": 3.96, "percentPercentile99": 3.99,
         "volumeInBillions": 3221, "revisionIndicator": ""},
    ]
}


def sofr_row(day: str, rate: float, *, volume: int = 3200) -> dict[str, Any]:
    return {"effectiveDate": day, "type": "SOFR", "percentRate": rate, "percentPercentile1": rate - 0.05,
            "percentPercentile25": rate - 0.02, "percentPercentile75": rate + 0.05,
            "percentPercentile99": rate + 0.08, "volumeInBillions": volume, "revisionIndicator": ""}


def reverse_repo(day: str, accepted: float, *, counterparties: int = 4, rate: float = 3.75,
                 term: str = "Overnight") -> dict[str, Any]:
    return {
        "operationId": f"RP {day} 2", "auctionStatus": "Results", "operationDate": day,
        "settlementDate": day, "operationType": "Reverse Repo", "operationMethod": "Fixed Rate",
        "settlementType": "Same Day", "termCalenderDays": 1, "term": term,
        "participatingCpty": counterparties, "acceptedCpty": counterparties,
        "totalAmtSubmitted": accepted, "totalAmtAccepted": accepted,
        "details": [{"securityType": "Treasury", "amtSubmitted": accepted, "amtAccepted": accepted,
                     "percentOfferingRate": rate, "percentAwardRate": rate}],
    }


def repo(day: str, accepted: float, *, slot: int = 1, rate: float = 4.0) -> dict[str, Any]:
    """A standing-repo operation: no counterparty counts, an offering rate per collateral type."""
    return {
        "operationId": f"RP {day} {slot}", "auctionStatus": "Results", "operationDate": day,
        "settlementDate": day, "operationType": "Repo", "operationMethod": "Full Allotment",
        "settlementType": "Same Day", "termCalenderDays": 1, "term": "Overnight",
        "totalAmtSubmitted": accepted, "totalAmtAccepted": accepted,
        "details": [
            {"securityType": "Treasury", "amtSubmitted": accepted, "amtAccepted": accepted, "percentOfferingRate": rate},
            {"securityType": "Agency", "amtSubmitted": 0, "amtAccepted": 0, "percentOfferingRate": rate},
            {"securityType": "Mortgage-Backed", "amtSubmitted": 0, "amtAccepted": 0, "percentOfferingRate": rate},
        ],
    }


#: The search endpoint answers with both operation types whatever the filter says.
MIXED_OPERATIONS = {
    "repo": {
        "operations": [
            repo("2026-12-09", 8_000_000, slot=1),
            reverse_repo("2026-12-09", 281_000_000, counterparties=4),
            repo("2026-12-09", 1_000_000, slot=3),
            repo("2026-12-08", 0, slot=1),
            reverse_repo("2026-12-08", 1_504_000_000, counterparties=9),
            repo("2026-12-08", 0, slot=3),
            reverse_repo("2026-12-02", 2_250_000_000, counterparties=11),
            reverse_repo("2026-11-09", 5_900_000_000, counterparties=14),
            repo("2026-12-02", 25_000_000, slot=1),
        ]
    }
}


class FixedDate(date):
    @classmethod
    def today(cls) -> "FixedDate":
        return cls(2026, 12, 9)


class FakeJsonClient:
    """Answers by URL; a callable answer receives the request params."""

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


class NyFedRateModelTests(unittest.TestCase):
    def rate(self, **overrides: Any) -> NyFedRate:
        fields: dict[str, Any] = dict(
            rate_type="EFFR", date="2026-12-08", rate=3.89, percentile_1=3.86, percentile_25=3.88,
            percentile_75=3.9, percentile_99=3.95, volume_usd_bn=93.0, target_from=3.75, target_to=4.0,
        )
        fields.update(overrides)
        return NyFedRate(**fields)

    def test_spread_to_target_ceiling(self) -> None:
        self.assertEqual(self.rate().spread_to_target_ceiling_bp, -11.0)
        self.assertEqual(self.rate(rate=4.05).spread_to_target_ceiling_bp, 5.0)
        self.assertIsNone(self.rate(target_to=None).spread_to_target_ceiling_bp)

    def test_tail_spread(self) -> None:
        self.assertEqual(self.rate().tail_spread_bp, 6.0)
        self.assertEqual(self.rate(rate=3.91, percentile_99=3.99).tail_spread_bp, 8.0)
        self.assertIsNone(self.rate(percentile_99=None).tail_spread_bp)


class ReferenceRateTests(unittest.TestCase):
    def test_latest_rates_keyed_by_type(self) -> None:
        client = FakeJsonClient({LATEST_URL: LATEST_RATES})
        rates = NyFedProvider(client).get_reference_rates()

        self.assertEqual(set(rates), {"EFFR", "OBFR", "TGCR", "BGCR", "SOFR"})
        self.assertEqual(client.calls, [(LATEST_URL, None)])
        sofr = rates["SOFR"]
        self.assertEqual((sofr.date, sofr.rate, sofr.volume_usd_bn), ("2026-12-08", 3.91, 3221.0))
        self.assertEqual((sofr.percentile_1, sofr.percentile_25, sofr.percentile_75, sofr.percentile_99),
                         (3.86, 3.89, 3.96, 3.99))
        self.assertIsNone(sofr.target_to)
        self.assertIsNone(sofr.spread_to_target_ceiling_bp)
        self.assertEqual(sofr.tail_spread_bp, 8.0)

    def test_effr_carries_the_target_range(self) -> None:
        effr = NyFedProvider(FakeJsonClient({LATEST_URL: LATEST_RATES})).get_reference_rates()["EFFR"]

        self.assertEqual((effr.target_from, effr.target_to), (3.75, 4.0))
        self.assertEqual(effr.spread_to_target_ceiling_bp, -11.0)

    def test_average_index_rows_without_a_rate_are_skipped(self) -> None:
        rates = NyFedProvider(FakeJsonClient({LATEST_URL: LATEST_RATES})).get_reference_rates()
        self.assertNotIn("SOFRAI", rates)

    def test_junk_rows_are_skipped(self) -> None:
        payload = {"refRates": [
            "noise",
            {"effectiveDate": "not-a-date", "type": "EFFR", "percentRate": 3.89},
            {"effectiveDate": "2026-12-08", "type": None, "percentRate": 3.89},
            {"effectiveDate": "2026-12-08", "type": "SOFR", "percentRate": "3.91"},
        ]}
        rates = NyFedProvider(FakeJsonClient({LATEST_URL: payload})).get_reference_rates()

        self.assertEqual(list(rates), ["SOFR"])
        self.assertEqual(rates["SOFR"].rate, 3.91)
        self.assertIsNone(rates["SOFR"].percentile_99)
        self.assertIsNone(rates["SOFR"].tail_spread_bp)

    def test_payload_without_sofr_or_effr_raises(self) -> None:
        payload = {"refRates": [row for row in LATEST_RATES["refRates"] if row["type"] in ("SOFRAI", "OBFR")]}
        with self.assertRaises(ProviderParseError):
            NyFedProvider(FakeJsonClient({LATEST_URL: payload})).get_reference_rates()

    def test_malformed_payloads_raise(self) -> None:
        for payload in ([], {}, {"refRates": None}, {"refRates": {"SOFR": 3.91}}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    NyFedProvider(FakeJsonClient({LATEST_URL: payload})).get_reference_rates()

    def test_latest_rates_are_cached(self) -> None:
        client = FakeJsonClient({LATEST_URL: LATEST_RATES})
        provider = NyFedProvider(client)
        provider.get_reference_rates()
        provider.get_reference_rates()
        self.assertEqual(len(client.calls), 1)

    def test_http_errors_propagate(self) -> None:
        with self.assertRaises(HttpClientError):
            NyFedProvider(FakeJsonClient({})).get_reference_rates()

    def test_bad_answers_are_not_cached(self) -> None:
        """A malformed or hollow answer must not be replayed for the ten-minute TTL."""
        hollow = {"refRates": [row for row in LATEST_RATES["refRates"] if row["type"] == "OBFR"]}
        for bad in ({}, {"refRates": None}, hollow):
            with self.subTest(bad=bad):
                client = FakeJsonClient({LATEST_URL: bad})
                provider = NyFedProvider(client, cache=TTLCache())
                with self.assertRaises(ProviderParseError):
                    provider.get_reference_rates()
                self.assertEqual(provider.cache.stats()["entries"], 0)

                client.answers[LATEST_URL] = LATEST_RATES
                self.assertIn("SOFR", provider.get_reference_rates())
                self.assertEqual(len(client.calls), 2)

    def test_cached_rates_cannot_be_edited_by_a_caller(self) -> None:
        provider = NyFedProvider(FakeJsonClient({LATEST_URL: LATEST_RATES}), cache=TTLCache())
        provider.get_reference_rates().clear()
        self.assertIn("SOFR", provider.get_reference_rates())


class RateHistoryTests(unittest.TestCase):
    SOFR_URL = f"{NYFED_API_URL}/rates/secured/sofr/search.json"
    HISTORY = {"refRates": [
        sofr_row("2026-12-08", 3.91), sofr_row("2026-12-07", 3.93), sofr_row("2026-12-04", 3.92),
        sofr_row("2026-11-30", 4.05, volume=3350),
    ]}

    def test_history_is_sorted_oldest_first(self) -> None:
        rows = NyFedProvider(FakeJsonClient({self.SOFR_URL: self.HISTORY})).get_rate_history("sofr")

        self.assertEqual([row.date for row in rows], ["2026-11-30", "2026-12-04", "2026-12-07", "2026-12-08"])
        self.assertEqual(rows[0].rate, 4.05)
        self.assertEqual(rows[0].volume_usd_bn, 3350.0)
        self.assertTrue(all(row.rate_type == "SOFR" for row in rows))

    def test_request_window(self) -> None:
        client = FakeJsonClient({self.SOFR_URL: self.HISTORY})
        with mock.patch.object(nyfed_module, "date", FixedDate):
            NyFedProvider(client).get_rate_history("SOFR", days=30)

        self.assertEqual(client.calls, [(self.SOFR_URL, {"startDate": "2026-11-09", "endDate": "2026-12-09"})])

    def test_each_rate_has_its_own_path(self) -> None:
        paths = {"EFFR": "unsecured/effr", "OBFR": "unsecured/obfr", "SOFR": "secured/sofr",
                 "TGCR": "secured/tgcr", "BGCR": "secured/bgcr"}
        for rate_type, path in paths.items():
            with self.subTest(rate=rate_type):
                url = f"{NYFED_API_URL}/rates/{path}/search.json"
                client = FakeJsonClient({url: self.HISTORY})
                NyFedProvider(client).get_rate_history(f" {rate_type.lower()} ")
                self.assertEqual(client.calls[0][0], url)

    def test_unknown_rate_is_rejected_before_any_request(self) -> None:
        client = FakeJsonClient({})
        with self.assertRaises(ValueError):
            NyFedProvider(client).get_rate_history("LIBOR")
        self.assertEqual(client.calls, [])

    def test_empty_history_is_not_cached(self) -> None:
        client = FakeJsonClient({self.SOFR_URL: {"refRates": []}})
        provider = NyFedProvider(client, cache=TTLCache())
        with mock.patch.object(nyfed_module, "date", FixedDate):
            with self.assertRaises(ProviderParseError):
                provider.get_rate_history("SOFR")
            client.answers[self.SOFR_URL] = self.HISTORY
            first = provider.get_rate_history("SOFR")
            first.clear()  # the caller's list, not the cached one
            self.assertEqual(len(provider.get_rate_history("SOFR")), 4)
        self.assertEqual(len(client.calls), 2)

    def test_empty_history_raises(self) -> None:
        with self.assertRaises(ProviderParseError) as caught:
            NyFedProvider(FakeJsonClient({self.SOFR_URL: {"refRates": []}})).get_rate_history("SOFR")
        self.assertIn("SOFR", str(caught.exception))


class FacilityModelTests(unittest.TestCase):
    def test_usage_properties(self) -> None:
        operations = (
            NyFedOperation("2026-12-01", "Reverse Repo", 3.0e9, 3.0e9, 12, 3.75),
            NyFedOperation("2026-12-08", "Reverse Repo", 1.5e9, 1.5e9, 9, None),
        )
        usage = NyFedFacilityUsage(
            facility="ON RRP",
            operations=operations,
            daily_totals=(Observation("2026-12-01", 3.0e9), Observation("2026-12-08", 1.5e9)),
        )

        self.assertEqual((usage.latest_date, usage.latest_usd), ("2026-12-08", 1.5e9))
        self.assertEqual(usage.delta_7d, -1.5e9)
        self.assertIsNone(usage.delta_30d)
        self.assertEqual(usage.peak_usd, 3.0e9)
        self.assertEqual(usage.latest_rate, 3.75)  # last operation that carries a rate
        self.assertEqual(usage.latest_counterparties, 9)

    def test_counterparties_none_when_not_reported(self) -> None:
        usage = NyFedFacilityUsage(
            facility="SRF",
            operations=(NyFedOperation("2026-12-08", "Repo", 0.0, 0.0, None, None),),
            daily_totals=(Observation("2026-12-08", 0.0),),
        )
        self.assertIsNone(usage.latest_counterparties)
        self.assertIsNone(usage.latest_rate)
        self.assertIsNone(usage.delta_7d)


class FacilityTests(unittest.TestCase):
    def test_reverse_repo_keeps_only_reverse_repo_operations(self) -> None:
        usage = NyFedProvider(FakeJsonClient({REPO_URL: MIXED_OPERATIONS})).get_reverse_repo()

        self.assertEqual(usage.facility, "ON RRP")
        self.assertEqual({operation.operation_type for operation in usage.operations}, {"Reverse Repo"})
        self.assertEqual(
            [(row.date, row.value) for row in usage.daily_totals],
            [("2026-11-09", 5.9e9), ("2026-12-02", 2.25e9), ("2026-12-08", 1.504e9), ("2026-12-09", 2.81e8)],
        )
        self.assertEqual((usage.latest_date, usage.latest_usd), ("2026-12-09", 2.81e8))
        self.assertEqual(usage.latest_counterparties, 4)
        self.assertEqual(usage.latest_rate, 3.75)
        self.assertEqual(usage.peak_usd, 5.9e9)

    def test_reverse_repo_deltas(self) -> None:
        usage = NyFedProvider(FakeJsonClient({REPO_URL: MIXED_OPERATIONS})).get_reverse_repo()

        self.assertEqual(usage.delta_7d, 2.81e8 - 2.25e9)   # vs 12-02
        self.assertEqual(usage.delta_30d, 2.81e8 - 5.9e9)   # vs 11-09

    def test_standing_repo_sums_both_daily_operations(self) -> None:
        usage = NyFedProvider(FakeJsonClient({REPO_URL: MIXED_OPERATIONS})).get_standing_repo()

        self.assertEqual(usage.facility, "SRF")
        self.assertEqual(len(usage.operations), 5)
        self.assertEqual(
            [(row.date, row.value) for row in usage.daily_totals],
            [("2026-12-02", 2.5e7), ("2026-12-08", 0.0), ("2026-12-09", 9.0e6)],
        )
        self.assertEqual(usage.latest_usd, 9.0e6)
        self.assertEqual(usage.latest_rate, 4.0)
        self.assertIsNone(usage.latest_counterparties)
        self.assertEqual(usage.operations[-1].submitted_usd, 1_000_000)

    def test_request_shape(self) -> None:
        client = FakeJsonClient({REPO_URL: MIXED_OPERATIONS})
        with mock.patch.object(nyfed_module, "date", FixedDate):
            provider = NyFedProvider(client)
            provider.get_reverse_repo(days=30)
            provider.get_standing_repo(days=30)

        self.assertEqual(client.calls, [
            (REPO_URL, {"startDate": "2026-11-09", "endDate": "2026-12-09", "operationTypes": "Reverse Repo"}),
            (REPO_URL, {"startDate": "2026-11-09", "endDate": "2026-12-09", "operationTypes": "Repo"}),
        ])

    def test_window_floor_is_a_week(self) -> None:
        client = FakeJsonClient({REPO_URL: MIXED_OPERATIONS})
        with mock.patch.object(nyfed_module, "date", FixedDate):
            NyFedProvider(client).get_reverse_repo(days=1)
        self.assertEqual(client.calls[0][1]["startDate"], "2026-12-02")

    def test_same_window_is_cached_per_operation_type(self) -> None:
        client = FakeJsonClient({REPO_URL: MIXED_OPERATIONS})
        provider = NyFedProvider(client, cache=TTLCache())
        provider.get_reverse_repo()
        provider.get_reverse_repo()
        provider.get_standing_repo()
        self.assertEqual(len(client.calls), 2)

    def test_term_operations_are_ignored(self) -> None:
        payload = {"repo": {"operations": [
            reverse_repo("2026-12-09", 5.0e9, term="Term"),
            reverse_repo("2026-12-09", 2.81e8),
        ]}}
        usage = NyFedProvider(FakeJsonClient({REPO_URL: payload})).get_reverse_repo()

        self.assertEqual(len(usage.operations), 1)
        self.assertEqual(usage.latest_usd, 2.81e8)

    def test_zero_award_rate_is_kept(self) -> None:
        # The ON RRP paid 0.00% until June 2021; zero is a rate, not a gap.
        operation = reverse_repo("2021-03-31", 1.34e11, counterparties=46, rate=0.0)
        del operation["details"][0]["percentOfferingRate"]
        usage = NyFedProvider(FakeJsonClient({REPO_URL: {"repo": {"operations": [operation]}}})).get_reverse_repo()

        self.assertEqual(usage.latest_rate, 0.0)

    def test_rows_without_a_date_or_amount_are_skipped(self) -> None:
        undated = reverse_repo("2026-12-09", 1.0e9)
        del undated["operationDate"]
        pending = reverse_repo("2026-12-09", 1.0e9)
        del pending["totalAmtAccepted"]
        bare = {"operationDate": "2026-12-08", "operationType": "Reverse Repo", "totalAmtAccepted": 1.504e9}
        payload = {"repo": {"operations": ["noise", undated, pending, bare]}}
        usage = NyFedProvider(FakeJsonClient({REPO_URL: payload})).get_reverse_repo()

        self.assertEqual(usage.operations, (NyFedOperation("2026-12-08", "Reverse Repo", 1.504e9, None, None, None),))
        self.assertIsNone(usage.latest_rate)
        self.assertIsNone(usage.latest_counterparties)

    def test_no_matching_operations_raises(self) -> None:
        only_repo = {"repo": {"operations": [repo("2026-12-09", 8_000_000)]}}
        with self.assertRaises(ProviderParseError) as caught:
            NyFedProvider(FakeJsonClient({REPO_URL: only_repo})).get_reverse_repo()
        self.assertIn("Reverse Repo", str(caught.exception))

    def test_malformed_payloads_raise(self) -> None:
        for payload in ([], {}, {"repo": []}, {"repo": {"operations": None}}, {"repo": {"operations": []}}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    NyFedProvider(FakeJsonClient({REPO_URL: payload})).get_standing_repo()

    def test_bad_answers_are_not_cached(self) -> None:
        """An empty or malformed operations answer is retried, not served from cache."""
        for bad in ({}, {"repo": {"operations": None}}, {"repo": {"operations": []}}):
            with self.subTest(bad=bad):
                client = FakeJsonClient({REPO_URL: bad})
                provider = NyFedProvider(client, cache=TTLCache())
                with self.assertRaises(ProviderParseError):
                    provider.get_reverse_repo()
                self.assertEqual(provider.cache.stats()["entries"], 0)

                client.answers[REPO_URL] = MIXED_OPERATIONS
                self.assertEqual(provider.get_reverse_repo().facility, "ON RRP")
                self.assertEqual(len(client.calls), 2)
                # The good answer is what gets cached.
                provider.get_reverse_repo()
                self.assertEqual(len(client.calls), 2)


if __name__ == "__main__":
    unittest.main()

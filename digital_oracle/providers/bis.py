from __future__ import annotations

import csv
from dataclasses import dataclass, field
from io import StringIO
from typing import Protocol

from digital_oracle.http import HttpClientError, TextHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from .base import ProviderError, ProviderParseError, SignalProvider

BIS_BASE_URL = "https://stats.bis.org/api/v1"


class BisHttpClient(TextHttpClient, Protocol):
    pass


#: BIS files the euro area under "XM". The codes people actually type for it
#: are accepted and translated.
_AREA_ALIASES = {"EU": "XM", "EA": "XM", "EZ": "XM", "EMU": "XM", "UK": "GB"}


def _area_codes(countries: tuple[str, ...]) -> str:
    codes: list[str] = []
    for country in countries:
        code = country.strip().upper()
        code = _AREA_ALIASES.get(code, code)
        if code and code not in codes:
            codes.append(code)
    return "+".join(codes)


@dataclass(frozen=True)
class BisRateQuery:
    countries: tuple[str, ...] = ("US",)
    start_year: int = 2020


@dataclass(frozen=True)
class BisPolicyRate:
    country: str
    period: str  # e.g. "2026-01"
    rate: float


#: BIS ``CG_DTYPE`` codes for the WS_CREDIT_GAP flow.
CREDIT_GAP_SERIES = {
    "gap": "C",  # credit-to-GDP gap, in percentage points
    "ratio": "A",  # credit-to-GDP ratio
    "trend": "B",  # long-run HP-filtered trend of the ratio
}


@dataclass(frozen=True)
class BisCreditGapQuery:
    countries: tuple[str, ...] = ("US",)
    start_year: int = 2015
    series: str = CREDIT_GAP_SERIES["gap"]


@dataclass(frozen=True)
class BisCreditGap:
    country: str
    period: str  # e.g. "2025-Q3"
    gap_pct: float  # credit-to-GDP gap percentage points


class BisProvider(SignalProvider):
    provider_id = "bis"
    display_name = "Bank for International Settlements"
    capabilities = ("policy_rates", "credit_gaps")

    def __init__(self, http_client: BisHttpClient | None = None):
        self.http_client = http_client or UrllibJsonClient()

    def get_policy_rates(self, query: BisRateQuery | None = None) -> list[BisPolicyRate]:
        query = query or BisRateQuery()
        country_codes = _area_codes(query.countries)
        url = f"{BIS_BASE_URL}/data/WS_CBPOL/M.{country_codes}"
        payload = self._get_csv(url, query.start_year, what="policy-rate", codes=country_codes)
        return self._parse_policy_rates_csv(payload)

    def get_credit_to_gdp(self, query: BisCreditGapQuery | None = None) -> list[BisCreditGap]:
        query = query or BisCreditGapQuery()
        country_codes = _area_codes(query.countries)
        # Dimensions are FREQ.BORROWERS_CTY.TC_BORROWERS.TC_LENDERS.CG_DTYPE.
        # Pinning CG_DTYPE is what separates the gap (≈ -12 for the US) from the
        # raw credit-to-GDP ratio (≈ 142); leaving it open returns the ratio.
        url = f"{BIS_BASE_URL}/data/WS_CREDIT_GAP/Q.{country_codes}.P.A.{query.series}"
        payload = self._get_csv(url, query.start_year, what="credit-gap", codes=country_codes)
        return self._parse_credit_gap_csv(payload)

    def _get_csv(self, url: str, start_year: int, *, what: str, codes: str) -> str:
        try:
            return self.http_client.get_text(
                url,
                params={
                    "startPeriod": start_year,
                    "detail": "dataonly",
                    "format": "csv",
                },
            )
        except HttpClientError as exc:
            if exc.status != 404:
                raise
            # BIS answers 404 when no requested area has the series — typically
            # a euro-area member, whose policy rate is the ECB's.
            raise ProviderError(
                f"BIS has no {what} series for {codes!r} from {start_year}. Use ISO-2 "
                "codes (US, CN, JP, GB); the euro area is 'XM' and its members "
                "(DE, FR, IT…) have no policy rate of their own."
            ) from exc

    def _parse_policy_rates_csv(self, payload: str) -> list[BisPolicyRate]:
        reader = csv.DictReader(StringIO(payload))
        if not reader.fieldnames:
            raise ProviderParseError("BIS policy rates CSV has no headers")

        required = {"REF_AREA", "TIME_PERIOD", "OBS_VALUE"}
        if not required.issubset(set(reader.fieldnames)):
            raise ProviderParseError(
                f"BIS policy rates CSV missing required columns; "
                f"expected {required}, got {reader.fieldnames}"
            )

        rates: list[BisPolicyRate] = []
        for row in reader:
            if not row:
                continue
            value = _coerce_float(row.get("OBS_VALUE"))
            if value is None:
                continue
            rates.append(
                BisPolicyRate(
                    country=row["REF_AREA"],
                    period=row["TIME_PERIOD"],
                    rate=value,
                )
            )
        return rates

    def _parse_credit_gap_csv(self, payload: str) -> list[BisCreditGap]:
        reader = csv.DictReader(StringIO(payload))
        if not reader.fieldnames:
            raise ProviderParseError("BIS credit gap CSV has no headers")

        required = {"TIME_PERIOD", "OBS_VALUE"}
        if not required.issubset(set(reader.fieldnames)):
            raise ProviderParseError(
                f"BIS credit gap CSV missing required columns; "
                f"expected {required}, got {reader.fieldnames}"
            )

        # BIS uses REF_AREA or BORROWERS_CTY depending on the dataset version
        country_col = "REF_AREA" if "REF_AREA" in reader.fieldnames else "BORROWERS_CTY"

        gaps: list[BisCreditGap] = []
        for row in reader:
            if not row:
                continue
            value = _coerce_float(row.get("OBS_VALUE"))
            if value is None:
                continue
            gaps.append(
                BisCreditGap(
                    country=row.get(country_col, ""),
                    period=row["TIME_PERIOD"],
                    gap_pct=value,
                )
            )
        return gaps

"""FINRA Reg SHO daily short-sale volume.

Every trading day FINRA publishes, for each US-listed symbol, how many shares
traded off-exchange (the consolidated NMS file) and how many of those were
short sales. The short-volume ratio is a daily read on selling pressure that
needs no survey and no estimate.

Two things it is *not*: it is not short interest (the outstanding short
position, published twice a month), and a ratio around 40-50% is normal —
market makers sell short to fill ordinary buy orders. Read it against the
symbol's own recent range.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Sequence

from digital_oracle.cache import TTLCache
from digital_oracle.http import HttpClientError, TextHttpClient, UrllibJsonClient

from ._coerce import _coerce_float
from ._series import parse_iso_date
from .base import ProviderError, ProviderParseError, SignalProvider

FINRA_REGSHO_URL = "https://cdn.finra.org/equity/regsho/daily"

#: A published file never changes, so it can be cached for the whole session.
FINRA_TTL_SECONDS = 12 * 3600.0


@dataclass(frozen=True)
class FinraShortVolume:
    symbol: str
    date: str
    short_volume: float
    short_exempt_volume: float
    total_volume: float
    markets: str  # reporting facilities, e.g. "B,Q,N"

    @property
    def short_ratio(self) -> float | None:
        """Short volume as a fraction of reported volume (0-1)."""
        if self.total_volume <= 0:
            return None
        return self.short_volume / self.total_volume

    @property
    def short_ratio_pct(self) -> float | None:
        ratio = self.short_ratio
        return None if ratio is None else ratio * 100.0


def parse_regsho_file(text: str) -> dict[str, FinraShortVolume]:
    """Parse one ``CNMSshvolYYYYMMDD.txt`` file into ``{symbol: row}``."""
    if not isinstance(text, str) or not text.strip():
        raise ProviderParseError("empty FINRA Reg SHO file")
    lines = text.splitlines()
    header = [cell.strip().lower() for cell in lines[0].split("|")]
    expected = ["date", "symbol", "shortvolume", "shortexemptvolume", "totalvolume"]
    if header[:5] != expected:
        raise ProviderParseError(f"unexpected FINRA Reg SHO header: {lines[0][:80]!r}")
    rows: dict[str, FinraShortVolume] = {}
    for line in lines[1:]:
        cells = line.split("|")
        if len(cells) < 5:
            continue  # the trailer is a bare record count
        raw_date = cells[0].strip()
        short = _coerce_float(cells[2])
        exempt = _coerce_float(cells[3])
        total = _coerce_float(cells[4])
        if len(raw_date) != 8 or not raw_date.isdigit() or short is None or total is None:
            continue
        symbol = cells[1].strip().upper()
        rows[symbol] = FinraShortVolume(
            symbol=symbol,
            date=f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:]}",
            short_volume=short,
            short_exempt_volume=exempt or 0.0,
            total_volume=total,
            markets=cells[5].strip() if len(cells) > 5 else "",
        )
    if not rows:
        raise ProviderParseError("FINRA Reg SHO file carries no symbol rows")
    return rows


class FinraProvider(SignalProvider):
    provider_id = "finra"
    display_name = "FINRA Reg SHO Short Sale Volume"
    capabilities = ("short_sale_volume",)

    def __init__(
        self,
        http_client: TextHttpClient | None = None,
        *,
        cache: TTLCache | None = None,
    ) -> None:
        self.http_client: TextHttpClient = http_client or UrllibJsonClient()
        self.cache = cache if cache is not None else TTLCache(max_entries=16)

    def _load_day(self, day: date) -> dict[str, FinraShortVolume] | None:
        """One day's file, or ``None`` when FINRA has not published it."""
        compact = day.strftime("%Y%m%d")

        def fetch() -> dict[str, FinraShortVolume]:
            return parse_regsho_file(
                self.http_client.get_text(f"{FINRA_REGSHO_URL}/CNMSshvol{compact}.txt")
            )

        try:
            return self.cache.get_or_call(("regsho", compact), FINRA_TTL_SECONDS, fetch)
        except HttpClientError as exc:
            # The CDN answers 403 (not 404) for a date without a file:
            # weekends, holidays, and today before the evening publication.
            if exc.status in (403, 404):
                return None
            raise

    def _latest_days(
        self, start: date, count: int, lookback_days: int
    ) -> list[dict[str, FinraShortVolume]]:
        found: list[dict[str, FinraShortVolume]] = []
        for back in range(max(1, lookback_days + 1)):
            candidate = start - timedelta(days=back)
            if candidate.weekday() >= 5:
                continue
            rows = self._load_day(candidate)
            if rows is not None:
                found.append(rows)
                if len(found) >= count:
                    break
        return found

    def get_short_volume(
        self,
        ticker: str,
        *,
        day: str | None = None,
        lookback_days: int = 7,
    ) -> FinraShortVolume:
        """Short-sale volume for ``ticker`` on the most recent published day.

        ``day`` (ISO date) starts the search there instead of today; the
        provider walks back over weekends and holidays up to ``lookback_days``.
        """
        return self.get_short_volume_history(ticker, days=1, day=day, lookback_days=lookback_days)[0]

    def get_short_volume_history(
        self,
        ticker: str,
        *,
        days: int = 5,
        day: str | None = None,
        lookback_days: int | None = None,
    ) -> list[FinraShortVolume]:
        """The last ``days`` published sessions for ``ticker``, newest first.

        Each session is one ~550 KB download (cached), so keep ``days`` small.
        """
        symbol = ticker.strip().upper().replace(".", "/")
        if not symbol:
            raise ValueError("ticker is required")
        start = parse_iso_date(day) if day else date.today()
        if start is None:
            raise ValueError(f"invalid date: {day!r}")
        wanted = max(1, min(days, 30))
        window = lookback_days if lookback_days is not None else wanted * 2 + 6
        files = self._latest_days(start, wanted, window)
        if not files:
            raise ProviderError(
                f"FINRA published no Reg SHO file in the {window} days up to {start.isoformat()}"
            )
        rows = [rows_for_day[symbol] for rows_for_day in files if symbol in rows_for_day]
        if not rows:
            raise ProviderError(f"{symbol} is not in the FINRA Reg SHO file (not an NMS-listed symbol?)")
        return rows

    def get_many(self, tickers: Sequence[str], *, day: str | None = None) -> dict[str, FinraShortVolume]:
        """Latest short-sale volume for several tickers from one file download."""
        start = parse_iso_date(day) if day else date.today()
        if start is None:
            raise ValueError(f"invalid date: {day!r}")
        files = self._latest_days(start, 1, 7)
        if not files:
            raise ProviderError("FINRA published no Reg SHO file in the last 7 days")
        result: dict[str, FinraShortVolume] = {}
        for ticker in tickers:
            symbol = ticker.strip().upper().replace(".", "/")
            if symbol in files[0]:
                result[symbol] = files[0][symbol]
        return result

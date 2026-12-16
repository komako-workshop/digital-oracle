"""One keyless quote from Eastmoney's push API, by ``secid``.

``secid`` is ``<market>.<code>``: ``118.AU9999`` is Au99.99 on the Shanghai
Gold Exchange, ``113.rbm`` the main rebar contract on the Shanghai Futures
Exchange. With ``fltt=2`` prices arrive as plain decimals, and a field the
market does not have arrives as ``"-"``.

``push2`` answers some networks with a redirect to ``push2delay`` (the same
data, a few seconds behind) and others with nothing at all, so both hosts are
tried in turn.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from digital_oracle.http import HttpClientError, JsonHttpClient

from .base import ProviderError, ProviderParseError

QUOTE_HOSTS: tuple[str, ...] = ("https://push2.eastmoney.com", "https://push2delay.eastmoney.com")
QUOTE_PATH = "/api/qt/stock/get"

#: Beijing is UTC+8 all year; exchange timestamps are turned into local dates.
BEIJING_OFFSET_SECONDS = 8 * 3600


def fetch_quote_fields(
    http_client: JsonHttpClient,
    secid: str,
    fields: Sequence[str],
    *,
    hosts: Sequence[str] = QUOTE_HOSTS,
) -> Mapping[str, Any]:
    """The ``data`` object for ``secid``. Raises when no host has the instrument.

    An unknown or delisted ``secid`` answers HTTP 200 with ``"data": null``;
    that is a :class:`ProviderError` here, never an empty quote.
    """
    params = {"secid": secid, "fltt": 2, "invt": 2, "fields": ",".join(fields)}
    last_error: Exception | None = None
    for host in hosts:
        try:
            payload = http_client.get_json(f"{host}{QUOTE_PATH}", params=params)
        except HttpClientError as exc:
            last_error = exc
            continue
        if not isinstance(payload, Mapping):
            last_error = ProviderParseError("expected Eastmoney quote payload to be an object")
            continue
        data = payload.get("data")
        if isinstance(data, Mapping):
            return data
        last_error = ProviderError(f"Eastmoney has no instrument {secid} (data is null)")
    assert last_error is not None
    raise last_error

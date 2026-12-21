"""Minimal stdlib HTTP client shared by every keyless provider.

One place owns timeouts, retries and error translation so that providers never
see a raw ``urllib`` exception: every transport failure surfaces as
:class:`HttpClientError`, carrying the HTTP status when there was one.
"""

from __future__ import annotations

import http.client
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from ._version import __version__
from .proxy_pool import DIRECT, ProxyPool

DEFAULT_USER_AGENT = f"digital-oracle/{__version__}"

#: Statuses worth a second attempt: throttling and transient gateway errors.
DEFAULT_RETRY_STATUSES: tuple[int, ...] = (429, 502, 503, 504)

#: Never sleep longer than this on a server-supplied ``Retry-After``.
MAX_RETRY_AFTER_SECONDS = 10.0

# Failures below the HTTP layer. ``urlopen`` only wraps errors raised while
# *sending* the request in URLError; a peer that hangs up before answering
# (``RemoteDisconnected``) or dies mid-body (``IncompleteRead``) escapes raw.
_TRANSIENT_ERRORS = (URLError, TimeoutError, ConnectionError, http.client.HTTPException)


class HttpClientError(RuntimeError):
    """A request failed. ``status`` is the HTTP status code, when one was received."""

    def __init__(self, message: str, *, status: int | None = None, url: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.url = url


class JsonHttpClient(Protocol):
    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any: ...


class TextHttpClient(Protocol):
    def get_text(self, url: str, *, params: Mapping[str, object] | None = None) -> str: ...


class TextPrefixHttpClient(Protocol):
    """Clients that can read just the head of a large text file (Zillow's CSVs)."""

    def get_text_prefix(
        self, url: str, *, max_bytes: int, params: Mapping[str, object] | None = None
    ) -> str: ...


class JsonPostHttpClient(Protocol):
    """Clients that can POST a JSON body (Hyperliquid's ``/info`` endpoint)."""

    def post_json(
        self, url: str, payload: object, *, params: Mapping[str, object] | None = None
    ) -> Any: ...


def _serialize_query_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _build_url(url: str, params: Mapping[str, object] | None) -> str:
    if not params:
        return url
    query_items = [
        (key, _serialize_query_value(value))
        for key, value in params.items()
        if value is not None
    ]
    if not query_items:
        return url
    return f"{url}?{urlencode(query_items)}"


def _retry_after_seconds(raw: object) -> float | None:
    """Parse a ``Retry-After`` header given in seconds (HTTP-date form is ignored)."""
    try:
        seconds = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    return min(seconds, MAX_RETRY_AFTER_SECONDS)


def _describe(exc: BaseException) -> str:
    reason = getattr(exc, "reason", None)
    detail = str(reason if reason is not None else exc).strip()
    name = type(reason if isinstance(reason, BaseException) else exc).__name__
    return f"{name}: {detail}" if detail else name


@dataclass
class UrllibJsonClient:
    timeout_seconds: float = 20.0
    #: Total attempts per endpoint, including the first one.
    retry_attempts: int = 3
    #: Base delay; attempt N waits ``retry_delay_seconds * N`` before retrying.
    retry_delay_seconds: float = 1.0
    headers: Mapping[str, str] = field(
        default_factory=lambda: {
            "Accept": "application/json,text/csv,text/plain,application/xml",
            "User-Agent": DEFAULT_USER_AGENT,
        }
    )
    #: Optional egress rotation for sources that throttle by client address.
    #: Unset means every request goes out directly, exactly as before.
    proxy_pool: ProxyPool | None = None
    #: HTTP statuses that are retried. Pass ``()`` for sources where hammering a
    #: throttled host only prolongs the throttle.
    retry_statuses: tuple[int, ...] = DEFAULT_RETRY_STATUSES

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        request_url = _build_url(url, params)
        body, _charset = self._fetch(request_url)
        try:
            return json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise HttpClientError(f"invalid json payload: {request_url}", url=request_url) from exc

    def get_json_pruned(
        self, url: str, *, object_hook: Callable[[dict[str, Any]], Any],
        params: Mapping[str, object] | None = None,
    ) -> Any:
        """:meth:`get_json` for a huge file of which only a few objects matter.

        ``object_hook`` sees each object as soon as it is parsed; returning
        ``None`` for the unwanted ones frees them on the spot, instead of
        building the whole tree (many times the size of the text) first.
        """
        request_url = _build_url(url, params)
        body, _charset = self._fetch(request_url)
        try:
            return json.loads(body, object_hook=object_hook)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise HttpClientError(f"invalid json payload: {request_url}", url=request_url) from exc

    def post_json(
        self, url: str, payload: object, *, params: Mapping[str, object] | None = None
    ) -> Any:
        """POST ``payload`` as a JSON body and parse the JSON answer.

        Same timeout, retry and error translation as :meth:`get_json`. Only use
        it for read-only "query by POST" endpoints: a retried POST is sent again.
        """
        request_url = _build_url(url, params)
        try:
            data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise HttpClientError(f"payload is not JSON-serializable: {request_url}", url=request_url) from exc
        body, _charset = self._fetch(request_url, data=data)
        try:
            return json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise HttpClientError(f"invalid json payload: {request_url}", url=request_url) from exc

    def get_text(self, url: str, *, params: Mapping[str, object] | None = None) -> str:
        request_url = _build_url(url, params)
        body, charset = self._fetch(request_url)
        # Honour the declared charset (Tencent serves GBK); never crash on a
        # stray byte — a replacement character beats an unhandled decode error.
        try:
            return body.decode(charset or "utf-8", errors="replace")
        except LookupError:
            return body.decode("utf-8", errors="replace")

    def get_text_prefix(
        self, url: str, *, max_bytes: int, params: Mapping[str, object] | None = None
    ) -> str:
        """The first ``max_bytes`` of a text resource, without downloading the rest.

        Sends ``Range: bytes=0-N`` and stops reading at ``max_bytes`` either
        way, so a server that ignores the header costs one truncated read, not
        the whole file. For multi-megabyte CSVs whose first rows are all that
        is needed (Zillow publishes the national row first). The text may end
        in the middle of a line: the caller decides what is complete.
        """
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        request_url = _build_url(url, params)
        body, charset = self._fetch(request_url, max_bytes=max_bytes)
        try:
            return body.decode(charset or "utf-8", errors="replace")
        except LookupError:
            return body.decode("utf-8", errors="replace")

    def _fetch(
        self, url: str, *, data: bytes | None = None, max_bytes: int | None = None
    ) -> tuple[bytes, str | None]:
        """Return ``(body, charset)``, rotating through the proxy pool if one is set.

        ``data`` turns the request into a JSON POST. ``max_bytes`` asks for a
        byte range and caps the read.
        """
        if self.proxy_pool is None or not self.proxy_pool.configured:
            return self._fetch_via(url, DIRECT, data=data, max_bytes=max_bytes)

        last_error: HttpClientError | None = None
        for endpoint in self.proxy_pool.candidates():
            try:
                result = self._fetch_via(url, endpoint, data=data, max_bytes=max_bytes)
            except HttpClientError as exc:
                # A throttle answers with a status code, so it has to burn the
                # proxy too — otherwise rotation never kicks in for the exact
                # case it exists for.
                self.proxy_pool.mark_failure(endpoint)
                last_error = exc
                continue
            self.proxy_pool.mark_success(endpoint)
            return result
        if last_error is not None:
            raise last_error
        raise HttpClientError(f"request failed (no endpoint available): {url}", url=url)

    def _fetch_via(
        self, url: str, proxy: str, *, data: bytes | None = None, max_bytes: int | None = None
    ) -> tuple[bytes, str | None]:
        opener = build_opener(ProxyHandler({"http": proxy, "https": proxy})) if proxy else None
        attempts = max(1, self.retry_attempts)
        last_error: BaseException | None = None
        for attempt in range(1, attempts + 1):
            # urllib mutates a Request while opening it (ProxyHandler rewrites
            # .host and sets tunnel state), so every attempt gets a fresh one.
            headers = dict(self.headers)
            if max_bytes is not None:
                headers["Range"] = f"bytes=0-{max_bytes - 1}"
            if data is not None:
                headers["Content-Type"] = "application/json"
                request = Request(url, data=data, headers=headers, method="POST")
            else:
                request = Request(url, headers=headers)
            try:
                response = (
                    opener.open(request, timeout=self.timeout_seconds)
                    if opener is not None
                    else urlopen(request, timeout=self.timeout_seconds)
                )
                with response:
                    body = response.read() if max_bytes is None else response.read(max_bytes)
                    return body, response.headers.get_content_charset()
            except HTTPError as exc:
                status, reason = exc.code, str(exc.reason or "").strip()
                retry_after = _retry_after_seconds(exc.headers.get("Retry-After")) if exc.headers else None
                exc.close()
                if status not in self.retry_statuses or attempt >= attempts:
                    label = f"HTTP {status} {reason}".strip()
                    raise HttpClientError(
                        f"request failed ({label}): {url}", status=status, url=url
                    ) from exc
                delay = retry_after if retry_after is not None else self.retry_delay_seconds * attempt
            except _TRANSIENT_ERRORS as exc:
                last_error = exc
                if attempt >= attempts:
                    break
                delay = self.retry_delay_seconds * attempt
            time.sleep(delay)
        detail = _describe(last_error) if last_error is not None else "unknown error"
        raise HttpClientError(f"request failed ({detail}): {url}", url=url) from last_error

"""A routed fake HTTP client shared by the v2.0 provider tests.

Each route maps a URL (or a URL prefix ending in ``*``) to what the request
should produce: a payload, an exception to raise, or a callable taking the
request params. Every call is recorded, so a test can assert what was fetched
and how often. Nothing here touches the network.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Mapping

from digital_oracle.http import HttpClientError


def http_error(status: int | None, url: str = "https://example.invalid") -> HttpClientError:
    """The error the shared client raises: with a status, or a bare transport failure."""
    if status is None:
        return HttpClientError(f"request failed (TimeoutError: timed out): {url}", url=url)
    return HttpClientError(f"request failed (HTTP {status}): {url}", status=status, url=url)


class RoutedClient:
    def __init__(self, routes: Mapping[str, Any] | None = None) -> None:
        self.routes: dict[str, Any] = dict(routes or {})
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.prefix_calls: list[tuple[str, int]] = []
        self._lock = threading.Lock()

    def _resolve(self, url: str, params: Mapping[str, object] | None) -> Any:
        with self._lock:
            self.calls.append((url, dict(params or {})))
        route = self.routes.get(url, _MISSING)
        if route is _MISSING:
            for pattern, value in self.routes.items():
                if pattern.endswith("*") and url.startswith(pattern[:-1]):
                    route = value
                    break
        if route is _MISSING:
            raise AssertionError(f"unexpected url {url}")
        if isinstance(route, BaseException):
            raise route
        if callable(route):
            route = route(dict(params or {}))
            if isinstance(route, BaseException):
                raise route
        return route

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        return self._resolve(url, params)

    def get_text(self, url: str, *, params: Mapping[str, object] | None = None) -> str:
        return self._resolve(url, params)

    def urls(self) -> list[str]:
        return [url for url, _ in self.calls]


class PrefixClient(RoutedClient):
    """A client that can also serve just the head of a text file."""

    def get_text_prefix(
        self, url: str, *, max_bytes: int, params: Mapping[str, object] | None = None
    ) -> str:
        with self._lock:
            self.prefix_calls.append((url, max_bytes))
        route = self.routes.get(f"prefix:{url}", _MISSING)
        if route is _MISSING:
            text = self.routes[url]
            if isinstance(text, BaseException):
                raise text
            return text[:max_bytes]
        if isinstance(route, BaseException):
            raise route
        return route(max_bytes) if callable(route) else route


_MISSING: Any = object()

Route = Callable[[dict[str, object]], Any]

from __future__ import annotations

import http.client
import io
import json
import sys
import unittest
from email.message import Message
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle import http as http_module
from digital_oracle.http import (
    DEFAULT_USER_AGENT,
    HttpClientError,
    UrllibJsonClient,
    _build_url,
    _retry_after_seconds,
)
from digital_oracle.proxy_pool import ProxyPool

URL = "https://example.test/data"


class FakeResponse:
    """Stands in for the object ``urlopen`` returns."""

    def __init__(self, body: bytes, *, charset: str | None = "utf-8") -> None:
        self._body = body
        self.headers = Message()
        content_type = "application/json" if charset is None else f"text/plain; charset={charset}"
        self.headers["Content-Type"] = content_type

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None


def http_error(status: int, reason: str = "Error", **headers: str) -> HTTPError:
    message = Message()
    for key, value in headers.items():
        message[key.replace("_", "-")] = value
    return HTTPError(URL, status, reason, message, io.BytesIO(b""))


def client(**overrides: object) -> UrllibJsonClient:
    """A client that never really sleeps between attempts."""
    return UrllibJsonClient(retry_delay_seconds=0.0, **overrides)  # type: ignore[arg-type]


class BuildUrlTests(unittest.TestCase):
    def test_no_params_leaves_url_untouched(self) -> None:
        self.assertEqual(_build_url(URL, None), URL)
        self.assertEqual(_build_url(URL, {}), URL)

    def test_none_values_are_dropped(self) -> None:
        self.assertEqual(_build_url(URL, {"a": 1, "b": None}), f"{URL}?a=1")
        self.assertEqual(_build_url(URL, {"b": None}), URL)

    def test_booleans_are_lowercased(self) -> None:
        self.assertEqual(_build_url(URL, {"active": True, "closed": False}), f"{URL}?active=true&closed=false")

    def test_values_are_percent_encoded(self) -> None:
        self.assertEqual(_build_url(URL, {"q": "S&P 500"}), f"{URL}?q=S%26P+500")


class RetryAfterTests(unittest.TestCase):
    def test_parses_seconds(self) -> None:
        self.assertEqual(_retry_after_seconds("2"), 2.0)

    def test_caps_long_waits(self) -> None:
        self.assertEqual(_retry_after_seconds("3600"), http_module.MAX_RETRY_AFTER_SECONDS)

    def test_ignores_dates_and_garbage(self) -> None:
        self.assertIsNone(_retry_after_seconds("Wed, 21 Oct 2026 07:28:00 GMT"))
        self.assertIsNone(_retry_after_seconds(None))
        self.assertIsNone(_retry_after_seconds("-5"))


class GetJsonTests(unittest.TestCase):
    def test_returns_parsed_payload_and_sends_headers(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b'{"ok": true}')) as opened:
            payload = client().get_json(URL, params={"limit": 5})

        self.assertEqual(payload, {"ok": True})
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, f"{URL}?limit=5")
        self.assertEqual(request.get_header("User-agent"), DEFAULT_USER_AGENT)
        self.assertEqual(opened.call_args.kwargs["timeout"], 20.0)

    def test_invalid_json_is_reported_as_client_error(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"<html>nope</html>")):
            with self.assertRaises(HttpClientError) as ctx:
                client().get_json(URL)
        self.assertIn("invalid json payload", str(ctx.exception))

    def test_empty_body_is_reported_as_client_error(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"")):
            with self.assertRaises(HttpClientError):
                client().get_json(URL)


class GetTextTests(unittest.TestCase):
    def test_decodes_with_declared_charset(self) -> None:
        body = "贵州茅台".encode("gbk")
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(body, charset="GBK")):
            self.assertEqual(client().get_text(URL), "贵州茅台")

    def test_defaults_to_utf8_when_no_charset_is_declared(self) -> None:
        body = "収益率".encode("utf-8")
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(body, charset=None)):
            self.assertEqual(client().get_text(URL), "収益率")

    def test_undecodable_bytes_do_not_raise(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"ok \xff\xfe")):
            self.assertTrue(client().get_text(URL).startswith("ok "))

    def test_unknown_charset_falls_back_to_utf8(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"plain", charset="x-made-up")):
            self.assertEqual(client().get_text(URL), "plain")


class ErrorTranslationTests(unittest.TestCase):
    def test_http_error_carries_status_and_url(self) -> None:
        with mock.patch.object(http_module, "urlopen", side_effect=http_error(403, "Forbidden")) as opened:
            with self.assertRaises(HttpClientError) as ctx:
                client().get_json(URL)

        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.url, URL)
        self.assertIn("HTTP 403 Forbidden", str(ctx.exception))
        self.assertIn("request failed", str(ctx.exception))
        self.assertEqual(opened.call_count, 1, "a 403 will not change on retry")

    def test_not_found_is_not_retried(self) -> None:
        with mock.patch.object(http_module, "urlopen", side_effect=http_error(404, "Not Found")) as opened:
            with self.assertRaises(HttpClientError) as ctx:
                client().get_text(URL)
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(opened.call_count, 1)

    def test_network_error_has_no_status(self) -> None:
        with mock.patch.object(http_module, "urlopen", side_effect=URLError("name resolution failed")):
            with self.assertRaises(HttpClientError) as ctx:
                client().get_json(URL)
        self.assertIsNone(ctx.exception.status)
        self.assertIn("name resolution failed", str(ctx.exception))


class RetryTests(unittest.TestCase):
    def test_rate_limit_is_retried_then_succeeds(self) -> None:
        outcomes = [http_error(429, "Too Many Requests"), FakeResponse(b'{"ok": 1}')]
        with mock.patch.object(http_module, "urlopen", side_effect=outcomes) as opened:
            self.assertEqual(client().get_json(URL), {"ok": 1})
        self.assertEqual(opened.call_count, 2)

    def test_retry_after_header_sets_the_wait(self) -> None:
        outcomes = [http_error(429, "Too Many Requests", Retry_After="3"), FakeResponse(b"{}")]
        with mock.patch.object(http_module, "urlopen", side_effect=outcomes), mock.patch.object(
            http_module.time, "sleep"
        ) as slept:
            UrllibJsonClient(retry_delay_seconds=1.0).get_json(URL)
        slept.assert_called_once_with(3.0)

    def test_backoff_grows_with_each_attempt(self) -> None:
        outcomes = [http_error(503), http_error(503), FakeResponse(b"{}")]
        with mock.patch.object(http_module, "urlopen", side_effect=outcomes), mock.patch.object(
            http_module.time, "sleep"
        ) as slept:
            UrllibJsonClient(retry_delay_seconds=0.5).get_json(URL)
        self.assertEqual([call.args[0] for call in slept.call_args_list], [0.5, 1.0])

    def test_gives_up_after_retry_attempts(self) -> None:
        with mock.patch.object(http_module, "urlopen", side_effect=lambda *a, **k: (_ for _ in ()).throw(http_error(503))) as opened:
            with self.assertRaises(HttpClientError) as ctx:
                client(retry_attempts=3).get_json(URL)
        self.assertEqual(opened.call_count, 3)
        self.assertEqual(ctx.exception.status, 503)

    def test_retry_statuses_can_be_disabled(self) -> None:
        with mock.patch.object(http_module, "urlopen", side_effect=http_error(502, "Bad Gateway")) as opened:
            with self.assertRaises(HttpClientError):
                client(retry_statuses=()).get_json(URL)
        self.assertEqual(opened.call_count, 1)

    def test_dropped_connection_is_retried(self) -> None:
        """``RemoteDisconnected`` is not a URLError; it used to escape unretried."""
        outcomes = [http.client.RemoteDisconnected("closed"), FakeResponse(b'{"ok": 1}')]
        with mock.patch.object(http_module, "urlopen", side_effect=outcomes) as opened:
            self.assertEqual(client().get_json(URL), {"ok": 1})
        self.assertEqual(opened.call_count, 2)

    def test_timeout_is_retried_and_finally_wrapped(self) -> None:
        with mock.patch.object(http_module, "urlopen", side_effect=TimeoutError("timed out")) as opened:
            with self.assertRaises(HttpClientError) as ctx:
                client(retry_attempts=2).get_json(URL)
        self.assertEqual(opened.call_count, 2)
        self.assertIsInstance(ctx.exception.__cause__, TimeoutError)

    def test_error_while_reading_body_is_wrapped(self) -> None:
        class BrokenBody(FakeResponse):
            def read(self) -> bytes:
                raise http.client.IncompleteRead(b"par")

        with mock.patch.object(http_module, "urlopen", return_value=BrokenBody(b"")):
            with self.assertRaises(HttpClientError):
                client(retry_attempts=1).get_json(URL)

    def test_each_attempt_gets_a_fresh_request(self) -> None:
        outcomes = [URLError("reset"), FakeResponse(b"{}")]
        with mock.patch.object(http_module, "urlopen", side_effect=outcomes) as opened:
            client().get_json(URL)
        first, second = (call.args[0] for call in opened.call_args_list)
        self.assertIsNot(first, second)

    def test_zero_retry_attempts_still_tries_once(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"{}")) as opened:
            client(retry_attempts=0).get_json(URL)
        self.assertEqual(opened.call_count, 1)


class ProxyRotationTests(unittest.TestCase):
    def _client(self, pool: ProxyPool) -> UrllibJsonClient:
        return client(proxy_pool=pool, retry_attempts=1)

    def test_unconfigured_pool_goes_direct(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"{}")) as opened, mock.patch.object(
            http_module, "build_opener"
        ) as build_opener:
            self._client(ProxyPool()).get_json(URL)
        opened.assert_called_once()
        build_opener.assert_not_called()

    def test_failed_proxy_falls_through_to_the_next_and_is_parked(self) -> None:
        pool = ProxyPool(proxies=("http://a:1", "http://b:2"), include_direct=False)
        bad, good = mock.Mock(), mock.Mock()
        bad.open.side_effect = http_error(502, "Bad Gateway")
        good.open.return_value = FakeResponse(b'{"via": "b"}')

        with mock.patch.object(http_module, "build_opener", side_effect=[bad, good]):
            payload = self._client(pool).get_json(URL)

        self.assertEqual(payload, {"via": "b"})
        self.assertEqual(pool.stats()["cooling_down"], 1)

    def test_direct_connection_is_the_last_resort(self) -> None:
        pool = ProxyPool(proxies=("http://a:1",))
        bad = mock.Mock()
        bad.open.side_effect = URLError("proxy down")

        with mock.patch.object(http_module, "build_opener", return_value=bad), mock.patch.object(
            http_module, "urlopen", return_value=FakeResponse(b'{"via": "direct"}')
        ):
            self.assertEqual(self._client(pool).get_json(URL), {"via": "direct"})

    def test_every_endpoint_failing_raises_the_last_error(self) -> None:
        pool = ProxyPool(proxies=("http://a:1",), include_direct=False)
        bad = mock.Mock()
        bad.open.side_effect = http_error(429, "Too Many Requests")

        with mock.patch.object(http_module, "build_opener", return_value=bad):
            with self.assertRaises(HttpClientError) as ctx:
                self._client(pool).get_json(URL)
        self.assertEqual(ctx.exception.status, 429)


class PayloadRoundTripTests(unittest.TestCase):
    def test_unicode_json_survives(self) -> None:
        body = json.dumps({"name": "贵州茅台"}, ensure_ascii=False).encode("utf-8")
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(body)):
            self.assertEqual(client().get_json(URL), {"name": "贵州茅台"})


if __name__ == "__main__":
    unittest.main()

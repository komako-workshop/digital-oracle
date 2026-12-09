from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from typing import Any, Mapping
from unittest import mock
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from digital_oracle import http as http_module
from digital_oracle.http import DEFAULT_USER_AGENT, HttpClientError, UrllibJsonClient
from digital_oracle.proxy_pool import ProxyPool
from digital_oracle.snapshots import RecordingHttpClient, ReplayHttpClient, SnapshotMissError

URL = "https://api.example.test/info"


class FakeResponse:
    """Stands in for the object ``urlopen`` returns."""

    def __init__(self, body: bytes) -> None:
        self._body = body
        self.headers = Message()
        self.headers["Content-Type"] = "application/json"

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None


def http_error(status: int, reason: str = "Error") -> HTTPError:
    return HTTPError(URL, status, reason, Message(), io.BytesIO(b""))


def client(**overrides: object) -> UrllibJsonClient:
    """A client that never really sleeps between attempts."""
    return UrllibJsonClient(retry_delay_seconds=0.0, **overrides)  # type: ignore[arg-type]


class PostJsonTests(unittest.TestCase):
    def test_sends_a_post_with_a_json_body(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b'[["BTC", []]]')) as opened:
            payload = client().post_json(URL, {"type": "predictedFundings"})

        self.assertEqual(payload, [["BTC", []]])
        request = opened.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, URL)
        self.assertEqual(json.loads(request.data), {"type": "predictedFundings"})
        self.assertIsInstance(request.data, bytes)

    def test_sets_json_content_type_and_keeps_default_headers(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"{}")) as opened:
            client().post_json(URL, {"type": "metaAndAssetCtxs", "dex": "xyz"})

        request = opened.call_args.args[0]
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(request.get_header("User-agent"), DEFAULT_USER_AGENT)
        self.assertEqual(opened.call_args.kwargs["timeout"], 20.0)

    def test_custom_headers_are_kept(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"{}")) as opened:
            client(headers={"User-Agent": "probe/1.0", "X-Extra": "1"}).post_json(URL, {})

        request = opened.call_args.args[0]
        self.assertEqual(request.get_header("User-agent"), "probe/1.0")
        self.assertEqual(request.get_header("X-extra"), "1")
        self.assertEqual(request.get_header("Content-type"), "application/json")

    def test_params_go_on_the_url_not_in_the_body(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"{}")) as opened:
            client().post_json(URL, {"type": "meta"}, params={"v": 2, "skip": None})

        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, f"{URL}?v=2")
        self.assertEqual(json.loads(request.data), {"type": "meta"})

    def test_lists_and_unicode_payloads_are_serialized(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"{}")) as opened:
            client().post_json(URL, ["铁矿石", 1, None])

        self.assertEqual(json.loads(opened.call_args.args[0].data.decode("utf-8")), ["铁矿石", 1, None])

    def test_get_requests_still_carry_no_body(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"{}")) as opened:
            client().get_json(URL)

        request = opened.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertIsNone(request.get_header("Content-type"))

    def test_service_unavailable_is_retried_with_the_same_body(self) -> None:
        outcomes = [http_error(503, "Service Unavailable"), FakeResponse(b'{"ok": true}')]
        with mock.patch.object(http_module, "urlopen", side_effect=outcomes) as opened:
            payload = client().post_json(URL, {"type": "meta"})

        self.assertEqual(payload, {"ok": True})
        self.assertEqual(opened.call_count, 2)
        first, second = (call.args[0] for call in opened.call_args_list)
        self.assertIsNot(first, second)
        self.assertEqual(first.data, second.data)
        self.assertEqual(second.get_method(), "POST")

    def test_http_error_carries_status_and_url(self) -> None:
        with mock.patch.object(http_module, "urlopen", side_effect=http_error(403, "Forbidden")) as opened:
            with self.assertRaises(HttpClientError) as caught:
                client().post_json(URL, {"type": "meta"})

        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(caught.exception.url, URL)
        self.assertIn("HTTP 403", str(caught.exception))
        self.assertEqual(opened.call_count, 1)

    def test_gives_up_after_retry_attempts(self) -> None:
        with mock.patch.object(
            http_module, "urlopen", side_effect=lambda *a, **k: (_ for _ in ()).throw(http_error(503))
        ) as opened:
            with self.assertRaises(HttpClientError) as caught:
                client(retry_attempts=2).post_json(URL, {})

        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(opened.call_count, 2)

    def test_network_error_is_wrapped_without_status(self) -> None:
        with mock.patch.object(http_module, "urlopen", side_effect=URLError("connection refused")):
            with self.assertRaises(HttpClientError) as caught:
                client(retry_attempts=1).post_json(URL, {})

        self.assertIsNone(caught.exception.status)
        self.assertIn("connection refused", str(caught.exception))

    def test_invalid_json_answer_is_a_client_error(self) -> None:
        with mock.patch.object(http_module, "urlopen", return_value=FakeResponse(b"<html>challenge</html>")):
            with self.assertRaises(HttpClientError) as caught:
                client().post_json(URL, {"type": "meta"})

        self.assertIn("invalid json payload", str(caught.exception))

    def test_non_serializable_payload_fails_before_any_request(self) -> None:
        with mock.patch.object(http_module, "urlopen") as opened:
            with self.assertRaises(HttpClientError) as caught:
                client().post_json(URL, {"when": object()})

        opened.assert_not_called()
        self.assertIn("not JSON-serializable", str(caught.exception))

    def test_post_goes_through_the_proxy_pool(self) -> None:
        pool = ProxyPool(["http://proxy-a:8080"], include_direct=False)
        opener = mock.Mock()
        opener.open.return_value = FakeResponse(b'{"via": "proxy"}')
        with mock.patch.object(http_module, "build_opener", return_value=opener):
            payload = client(proxy_pool=pool).post_json(URL, {"type": "meta"})

        self.assertEqual(payload, {"via": "proxy"})
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {"type": "meta"})


class FakePostClient:
    def __init__(self, responses: Mapping[str, Any]) -> None:
        self.responses = dict(responses)
        self.calls: list[tuple[str, object, Mapping[str, object] | None]] = []

    def post_json(self, url: str, payload: object, *, params: Mapping[str, object] | None = None) -> Any:
        self.calls.append((url, payload, params))
        return self.responses[json.dumps(payload, sort_keys=True)]

    def get_json(self, url: str, *, params: Mapping[str, object] | None = None) -> Any:
        return {"get": True}


class SnapshotPostTests(unittest.TestCase):
    FUNDINGS = {"type": "predictedFundings"}
    CONTEXTS = {"type": "metaAndAssetCtxs", "dex": "xyz"}

    def _fake(self) -> FakePostClient:
        return FakePostClient(
            {
                json.dumps(self.FUNDINGS, sort_keys=True): [["BTC", [["HlPerp", {"fundingRate": "0.0000125"}]]]],
                json.dumps(self.CONTEXTS, sort_keys=True): [{"universe": []}, []],
            }
        )

    def test_post_round_trips_through_record_and_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            fake = self._fake()
            recorder = RecordingHttpClient(tmpdir, json_client=fake)
            recorded = recorder.post_json(URL, self.FUNDINGS)

            self.assertEqual(fake.calls, [(URL, self.FUNDINGS, None)])
            self.assertEqual(ReplayHttpClient(tmpdir).post_json(URL, self.FUNDINGS), recorded)

            files = sorted(Path(tmpdir).glob("*.json"))
            self.assertEqual(len(files), 1)
            envelope = json.loads(files[0].read_text())
            self.assertEqual(envelope["kind"], "post")
            self.assertEqual(envelope["request"]["body"], self.FUNDINGS)
            self.assertEqual(envelope["request"]["url"], URL)

    def test_the_body_is_part_of_the_snapshot_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            recorder = RecordingHttpClient(tmpdir, json_client=self._fake())
            recorder.post_json(URL, self.FUNDINGS)
            recorder.post_json(URL, self.CONTEXTS)

            self.assertEqual(len(list(Path(tmpdir).glob("*.json"))), 2)
            replay = ReplayHttpClient(tmpdir)
            self.assertEqual(replay.post_json(URL, self.CONTEXTS), [{"universe": []}, []])
            self.assertEqual(replay.post_json(URL, self.FUNDINGS)[0][0], "BTC")

    def test_body_key_order_does_not_matter(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            RecordingHttpClient(tmpdir, json_client=self._fake()).post_json(URL, self.CONTEXTS)

            reordered = {"dex": "xyz", "type": "metaAndAssetCtxs"}
            self.assertEqual(ReplayHttpClient(tmpdir).post_json(URL, reordered), [{"universe": []}, []])

    def test_missing_post_snapshot_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            RecordingHttpClient(tmpdir, json_client=self._fake()).post_json(URL, self.FUNDINGS)
            replay = ReplayHttpClient(tmpdir)

            with self.assertRaises(SnapshotMissError):
                replay.post_json(URL, {"type": "perpDexs"})
            with self.assertRaises(SnapshotMissError):
                replay.post_json("https://other.example.test/info", self.FUNDINGS)

    def test_a_post_snapshot_does_not_answer_a_get(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            RecordingHttpClient(tmpdir, json_client=self._fake()).post_json(URL, self.FUNDINGS)

            with self.assertRaises(SnapshotMissError):
                ReplayHttpClient(tmpdir).get_json(URL)

    def test_get_snapshots_recorded_before_post_support_still_load(self) -> None:
        # The envelope shape v1.1 wrote: no "body" key in the request.
        legacy = {
            "kind": "json",
            "request": {"url": "https://api.example.com/items", "params": {"limit": 3}},
            "response": {"ok": True},
            "captured_at": "2026-03-10T00:00:00Z",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "json__items__legacy.json").write_text(json.dumps(legacy))

            replay = ReplayHttpClient(tmpdir)
            self.assertEqual(replay.get_json("https://api.example.com/items", params={"limit": 3}), {"ok": True})

    def test_get_recording_is_unchanged_by_post_support(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            recorder = RecordingHttpClient(tmpdir, json_client=self._fake())
            recorder.get_json("https://api.example.com/items", params={"limit": 3})

            envelope = json.loads(next(Path(tmpdir).glob("*.json")).read_text())
            self.assertEqual(envelope["kind"], "json")
            self.assertNotIn("body", envelope["request"])


if __name__ == "__main__":
    unittest.main()

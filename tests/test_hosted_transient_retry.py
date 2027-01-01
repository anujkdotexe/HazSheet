"""Transient network and server errors are retried by the hosted adapter (made-up data, local server)."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
import urllib.error
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.brain.record import RECORD_SCHEMA as REPLY_JSON_SCHEMA
from sds_core.reference import load_transient_retry_settings
from sds_core.runtime.model import HostedHttpError, HostedOpenAIModel
from sds_core.runtime.models.base import ModelTimeoutError
from sds_core.runtime.models.hosted_transient import (
    attach_transient_retry_trace,
    transient_network_reason,
)
from sds_core.runtime.runner import run_extraction
from tests.no_reserve import setUpModule, tearDownModule  # noqa: F401
from tests.test_hosted_model import _valid_reply

_KEY = "sk_test_SECRET_DO_NOT_LEAK_67890"
_MSGS = [{"role": "user", "content": "Product: Demo\nPage 1"}]
_SLEEP = "sds_core.runtime.models.hosted.time.sleep"


def _ok_body() -> bytes:
    return json.dumps(
        {
            "model": "hosted-test",
            "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
        }
    ).encode("utf-8")


class _Script:
    """Scripted server answers for chat/completions POSTs, consumed in order; the last one repeats."""

    def __init__(self, actions: list[object]) -> None:
        self.actions = actions
        self.bodies: list[bytes] = []

    def next_action(self, body: bytes) -> object:
        self.bodies.append(body)
        index = min(len(self.bodies) - 1, len(self.actions) - 1)
        return self.actions[index]


def _handler_for(script: _Script, reply_text: str | None = None) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps({"data": [{"id": "hosted-test", "context_window": 32768}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def _send(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if b"Return a minimal valid JSON" in raw:
                self._send(200, b'{"choices": [{"message": {"content": "{}"}}]}')
                return
            action = script.next_action(raw)
            if action == "ok":
                if reply_text is None:
                    self._send(200, _ok_body())
                else:
                    payload = {
                        "model": "hosted-test",
                        "choices": [{"message": {"content": reply_text}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 20, "completion_tokens": 10},
                    }
                    self._send(200, json.dumps(payload).encode("utf-8"))
            elif action == "drop":
                self.close_connection = True
                self.connection.shutdown(2)
            elif action == "short":
                self.send_response(200)
                self.send_header("Content-Length", "500")
                self.end_headers()
                self.wfile.write(b"{")
                self.close_connection = True
            elif isinstance(action, tuple):
                self._send(int(action[0]), b'{"error":{"message":"made-up"}}', dict(action[1]))
            else:
                self._send(int(str(action)), b'{"error":{"message":"made-up"}}')

        def log_message(self, format: str, *args: object) -> None:
            return

    return Handler


class TransientRetryTest(unittest.TestCase):
    def _serve(self, script: _Script, reply_text: str | None = None) -> tuple[HTTPServer, HostedOpenAIModel]:
        server = HTTPServer(("127.0.0.1", 0), _handler_for(script, reply_text))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        model = HostedOpenAIModel(
            base_url=f"http://127.0.0.1:{server.server_address[1]}",
            api_key=_KEY,
            model_name="hosted-test",
            allow_test_host=True,
        )
        model.supports_json_schema = True
        return server, model

    def _generate(self, model: HostedOpenAIModel):  # type: ignore[no-untyped-def]
        return model.generate(_MSGS, response_schema=REPLY_JSON_SCHEMA)

    def _hook(self, model: HostedOpenAIModel) -> list[tuple[int, int, str, float]]:
        events: list[tuple[int, int, str, float]] = []
        model.transient_retry_hook = lambda n, m, reason, wait: events.append((n, m, reason, wait))
        return events

    def test_settings_come_from_reference_file(self) -> None:
        cfg = load_transient_retry_settings()
        self.assertEqual(cfg["max_retries"], 3)
        self.assertEqual(cfg["wait_seconds"], (2.0, 5.0, 10.0))
        self.assertEqual(cfg["status_codes"], frozenset({500, 502, 503, 504}))
        self.assertNotIn(401, cfg["status_codes"])

    def test_dropped_connection_once_then_success(self) -> None:
        script = _Script(["drop", "ok"])
        _, model = self._serve(script)
        events = self._hook(model)
        with patch(_SLEEP) as sleep:
            resp = self._generate(model)
        self.assertEqual(resp.input_tokens, 20)
        self.assertEqual(len(script.bodies), 2)
        self.assertEqual(model.transient_retries, 1)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0:2], (1, 3))
        self.assertEqual(events[0][2], "RemoteDisconnected")
        self.assertEqual(events[0][3], 2.0)
        sleep.assert_called_once_with(2.0)

    def test_connection_refused_url_error_is_retried_with_same_request_body(self) -> None:
        script = _Script(["ok"])
        _, model = self._serve(script)
        real_open = model._opener.open
        calls: list[bytes] = []

        def flaky(req, timeout=None):  # type: ignore[no-untyped-def]
            calls.append(req.data)
            if len(calls) == 1:
                raise urllib.error.URLError(ConnectionRefusedError(10061, "refused"))
            return real_open(req, timeout=timeout)

        events = self._hook(model)
        with patch.object(model._opener, "open", flaky), patch(_SLEEP):
            resp = self._generate(model)
        self.assertEqual(resp.total_tokens, 30)
        self.assertEqual(events[0][2], "URLError:ConnectionRefusedError")
        self.assertEqual(calls[0], calls[1])

    def test_connection_dropped_while_reading_response_is_retried(self) -> None:
        script = _Script(["short", "ok"])
        _, model = self._serve(script)
        events = self._hook(model)
        with patch(_SLEEP):
            resp = self._generate(model)
        self.assertEqual(resp.output_tokens, 10)
        self.assertEqual(events[0][2], "IncompleteRead")
        self.assertEqual(model.transient_retries, 1)
        self.assertEqual(model.http_errors, 1)

    def test_503_then_200_uses_retry_after_capped_by_max_wait(self) -> None:
        script = _Script([(503, {"Retry-After": "3"}), "ok"])
        _, model = self._serve(script)
        events = self._hook(model)
        with patch(_SLEEP) as sleep:
            self._generate(model)
        self.assertEqual(events[0][2], "HTTP 503")
        sleep.assert_called_once_with(3.0)

        script2 = _Script([(503, {"Retry-After": "9999"}), "ok"])
        _, model2 = self._serve(script2)
        model2.max_wait_seconds = 7.0
        with patch(_SLEEP) as sleep2:
            self._generate(model2)
        sleep2.assert_called_once_with(7.0)

    def test_500_three_times_then_200_within_limit(self) -> None:
        script = _Script([500, 502, 504, "ok"])
        _, model = self._serve(script)
        events = self._hook(model)
        with patch(_SLEEP) as sleep:
            resp = self._generate(model)
        self.assertEqual(len(script.bodies), 4)
        self.assertEqual([e[3] for e in events], [2.0, 5.0, 10.0])
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2.0, 5.0, 10.0])
        self.assertEqual([e[2] for e in events], ["HTTP 500", "HTTP 502", "HTTP 504"])
        self.assertEqual(model.transient_retries, 3)
        self.assertEqual(resp.total_tokens, 30)

    def test_500_forever_raises_same_error_after_limit(self) -> None:
        script = _Script([500])
        _, model = self._serve(script)
        with patch(_SLEEP), self.assertRaises(HostedHttpError) as ctx:
            self._generate(model)
        self.assertEqual(ctx.exception.status_code, 500)
        self.assertEqual(str(ctx.exception), "Hosted request failed (HTTP 500)")
        self.assertEqual(len(script.bodies), 4)
        self.assertEqual(model.transient_retries, 3)

    def test_network_failure_forever_raises_same_error_after_limit(self) -> None:
        script = _Script(["drop"])
        _, model = self._serve(script)
        with patch(_SLEEP), self.assertRaises(http.client.RemoteDisconnected):
            self._generate(model)
        self.assertEqual(len(script.bodies), 4)
        self.assertEqual(model.transient_retries, 3)

    def test_auth_errors_fail_fast_without_retry(self) -> None:
        for code in (401, 403):
            script = _Script([code])
            _, model = self._serve(script)
            events = self._hook(model)
            with patch(_SLEEP) as sleep, self.assertRaises(HostedHttpError) as ctx:
                self._generate(model)
            self.assertEqual(ctx.exception.status_code, code)
            self.assertEqual(len(script.bodies), 1)
            self.assertEqual(events, [])
            sleep.assert_not_called()

    def test_other_4xx_and_429_and_timeout_behaviour_unchanged(self) -> None:
        script = _Script([404])
        _, model = self._serve(script)
        with patch(_SLEEP) as sleep, self.assertRaises(HostedHttpError):
            self._generate(model)
        self.assertEqual(len(script.bodies), 1)
        sleep.assert_not_called()

        script429 = _Script([(429, {"Retry-After": "0.5"}), "ok"])
        _, model429 = self._serve(script429)
        waits: list[tuple[float, int, int]] = []
        with patch(_SLEEP) as sleep429:
            model429.generate(
                _MSGS, response_schema=REPLY_JSON_SCHEMA, on_rate_limit_wait=lambda w, n, m: waits.append((w, n, m))
            )
        self.assertEqual(waits, [(0.5, 1, model429.max_retries)])
        sleep429.assert_called_once_with(0.5)
        self.assertEqual(model429.retries, 1)
        self.assertEqual(model429.transient_retries, 0)

        _, model_t = self._serve(_Script(["ok"]))
        with (
            patch.object(model_t._opener, "open", side_effect=TimeoutError("timed out")),
            patch(_SLEEP) as sleep_t,
            self.assertRaises(ModelTimeoutError),
        ):
            self._generate(model_t)
        sleep_t.assert_not_called()
        self.assertEqual(model_t.transient_retries, 0)

        _, model_u = self._serve(_Script(["ok"]))
        with (
            patch.object(model_u._opener, "open", side_effect=urllib.error.URLError(TimeoutError("timed out"))),
            patch(_SLEEP) as sleep_u,
            self.assertRaises(ModelTimeoutError),
        ):
            self._generate(model_u)
        sleep_u.assert_not_called()

    def test_no_failure_means_no_retry_and_identical_result(self) -> None:
        script = _Script(["ok"])
        _, model = self._serve(script)
        events = self._hook(model)
        with patch(_SLEEP) as sleep:
            resp = self._generate(model)
        self.assertEqual(events, [])
        sleep.assert_not_called()
        self.assertEqual(len(script.bodies), 1)
        self.assertEqual((model.transient_retries, model.retries, model.http_errors, model.http_requests), (0, 0, 0, 1))
        self.assertEqual((resp.input_tokens, resp.output_tokens, resp.total_tokens), (20, 10, 30))

    def test_retried_call_sends_identical_bodies_and_counts_tokens_once(self) -> None:
        script = _Script([500, "drop", "ok"])
        _, model = self._serve(script)
        with patch(_SLEEP):
            resp = self._generate(model)
        self.assertEqual(len(set(script.bodies)), 1)
        self.assertEqual((resp.input_tokens, resp.output_tokens, resp.total_tokens), (20, 10, 30))
        self.assertEqual(model.http_requests, 3)

    def test_error_classification(self) -> None:
        self.assertEqual(transient_network_reason(ConnectionResetError()), "ConnectionResetError")
        self.assertEqual(transient_network_reason(http.client.IncompleteRead(b"x")), "IncompleteRead")
        self.assertIsNone(transient_network_reason(TimeoutError()))
        self.assertIsNone(transient_network_reason(urllib.error.URLError(TimeoutError())))
        self.assertIsNone(transient_network_reason(ValueError("x")))


    def test_attach_is_a_no_op_for_models_without_the_hook(self) -> None:
        class Plain:
            model_name = "x"

        plain = Plain()
        attach_transient_retry_trace(plain, None, run_id="r", file_hash="h", sds_pages="1")
        self.assertFalse(hasattr(plain, "transient_retry_hook"))


if __name__ == "__main__":
    unittest.main()

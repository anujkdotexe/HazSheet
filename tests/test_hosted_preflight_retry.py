"""The model check (check_ready and its probe request) retries transient errors (made-up data, local server)."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.brain.record import RECORD_SCHEMA as REPLY_JSON_SCHEMA
from sds_core.runtime.model import HostedHttpError, HostedOpenAIModel
from sds_core.runtime.runner import run_extraction
from tests.no_reserve import setUpModule, tearDownModule  # noqa: F401

_KEY = "sk_test_SECRET_DO_NOT_LEAK_11223"
_SLEEP = "sds_core.runtime.models.hosted.time.sleep"


class _Steps:
    """Scripted answers for one endpoint, consumed in order; the last one repeats."""

    def __init__(self, actions: list[object]) -> None:
        self.actions = actions
        self.hits = 0

    def next(self) -> object:
        action = self.actions[min(self.hits, len(self.actions) - 1)]
        self.hits += 1
        return action


def _handler(models: _Steps, probe: _Steps) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _play(self, action: object, ok_body: bytes) -> None:
            if action == "ok":
                self._send(200, ok_body)
            elif action == "drop":
                self.close_connection = True
                self.connection.shutdown(2)
            else:
                self._send(int(str(action)), b'{"error":{"message":"made-up"}}')

        def do_GET(self) -> None:
            body = json.dumps({"data": [{"id": "hosted-test", "context_window": 32768}]}).encode("utf-8")
            self._play(models.next(), body)

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self._play(probe.next(), b'{"choices": [{"message": {"content": "{}"}}]}')

        def log_message(self, format: str, *args: object) -> None:
            return

    return Handler


class PreflightRetryTest(unittest.TestCase):
    def _serve(self, models: list[object], probe: list[object]) -> tuple[_Steps, _Steps, HostedOpenAIModel]:
        m_steps, p_steps = _Steps(models), _Steps(probe)
        server = HTTPServer(("127.0.0.1", 0), _handler(m_steps, p_steps))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        model = HostedOpenAIModel(
            base_url=f"http://127.0.0.1:{server.server_address[1]}",
            api_key=_KEY,
            model_name="hosted-test",
            allow_test_host=True,
        )
        return m_steps, p_steps, model

    def _check(self, model: HostedOpenAIModel) -> list[tuple[int, int, str, float]]:
        events: list[tuple[int, int, str, float]] = []
        model.transient_retry_hook = lambda n, m, reason, wait: events.append((n, m, reason, wait))
        with patch(_SLEEP):
            model.check_ready(response_schema=REPLY_JSON_SCHEMA)
        return events

    def test_dropped_connection_on_models_then_ok(self) -> None:
        models, probe, model = self._serve(["drop", "ok"], ["ok"])
        events = self._check(model)
        self.assertEqual((models.hits, probe.hits), (2, 1))
        self.assertEqual(model.transient_retries, 1)
        self.assertEqual(events[0][0:2], (1, 3))
        self.assertEqual(events[0][2], "RemoteDisconnected")
        self.assertEqual(model.reply_format_mode, "json_schema")

    def test_503_on_models_then_ok(self) -> None:
        models, _, model = self._serve([503, "ok"], ["ok"])
        events = self._check(model)
        self.assertEqual(models.hits, 2)
        self.assertEqual(events[0][2], "HTTP 503")

    def test_blip_on_probe_then_ok(self) -> None:
        models, probe, model = self._serve(["ok"], ["drop", "ok"])
        events = self._check(model)
        self.assertEqual((models.hits, probe.hits), (1, 2))
        self.assertEqual(events[0][2], "RemoteDisconnected")

    def test_503_on_probe_then_ok(self) -> None:
        _, probe, model = self._serve(["ok"], [503, 502, "ok"])
        events = self._check(model)
        self.assertEqual(probe.hits, 3)
        self.assertEqual([e[2] for e in events], ["HTTP 503", "HTTP 502"])
        self.assertEqual(model.transient_retries, 2)

    def test_401_and_403_fail_fast_with_the_existing_message_on_both_requests(self) -> None:
        for code in (401, 403):
            models, _probe, model = self._serve([code], ["ok"])
            with patch(_SLEEP) as sleep, self.assertRaises(HostedHttpError) as ctx:
                model.check_ready(response_schema=REPLY_JSON_SCHEMA)
            self.assertIn(f"Hosted authentication failed (HTTP {code}): check HOSTED_API_KEY", str(ctx.exception))
            self.assertEqual((models.hits, model.transient_retries), (1, 0))
            sleep.assert_not_called()
            _, probe2, model2 = self._serve(["ok"], [code])
            with patch(_SLEEP) as sleep2, self.assertRaises(HostedHttpError) as ctx2:
                model2.check_ready(response_schema=REPLY_JSON_SCHEMA)
            self.assertIn("Hosted authentication failed", str(ctx2.exception))
            self.assertEqual((probe2.hits, model2.transient_retries), (1, 0))
            sleep2.assert_not_called()

    def test_other_4xx_is_not_retried(self) -> None:
        models, _, model = self._serve([404], ["ok"])
        with patch(_SLEEP), self.assertRaises(HostedHttpError) as ctx:
            model.check_ready(response_schema=REPLY_JSON_SCHEMA)
        self.assertIn("Hosted model check failed (HTTP 404)", str(ctx.exception))
        self.assertEqual((models.hits, model.transient_retries), (1, 0))

    def test_models_503_forever_raises_the_same_error_after_the_limit(self) -> None:
        models, _, model = self._serve([503], ["ok"])
        with patch(_SLEEP), self.assertRaises(HostedHttpError) as ctx:
            model.check_ready(response_schema=REPLY_JSON_SCHEMA)
        self.assertEqual(str(ctx.exception), "Hosted model check failed (HTTP 503)")
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual((models.hits, model.transient_retries), (4, 3))

    def test_models_network_failure_forever_raises_unreachable_after_the_limit(self) -> None:
        models, _, model = self._serve(["drop"], ["ok"])
        with patch(_SLEEP), self.assertRaises(RuntimeError) as ctx:
            model.check_ready(response_schema=REPLY_JSON_SCHEMA)
        self.assertEqual(str(ctx.exception), "Hosted endpoint unreachable (RemoteDisconnected)")
        self.assertEqual((models.hits, model.transient_retries), (4, 3))

    def test_probe_503_forever_raises_the_same_error_after_the_limit(self) -> None:
        _, probe, model = self._serve(["ok"], [503])
        with patch(_SLEEP), self.assertRaises(HostedHttpError) as ctx:
            model.check_ready(response_schema=REPLY_JSON_SCHEMA)
        self.assertIn("rejected JSON schema in preflight (HTTP 503)", str(ctx.exception))
        self.assertEqual((probe.hits, model.transient_retries), (4, 3))

    def test_probe_network_failure_forever_raises_probe_failed_after_the_limit(self) -> None:
        _, probe, model = self._serve(["ok"], ["drop"])
        with patch(_SLEEP), self.assertRaises(RuntimeError) as ctx:
            model.check_ready(response_schema=REPLY_JSON_SCHEMA)
        self.assertEqual(str(ctx.exception), "Hosted schema probe failed (RemoteDisconnected)")
        self.assertEqual((probe.hits, model.transient_retries), (4, 3))

    def test_clean_check_makes_one_request_each_and_no_retry(self) -> None:
        models, probe, model = self._serve(["ok"], ["ok"])
        events = self._check(model)
        self.assertEqual((models.hits, probe.hits, model.transient_retries, events), (1, 1, 0, []))

    def test_run_extraction_survives_a_blip_at_the_model_check_and_traces_it(self) -> None:
        _, _, model = self._serve(["drop", "ok"], ["ok"])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdf = root / "demo.pdf"
            c = canvas.Canvas(str(pdf), pagesize=letter)
            c.drawString(54, 740, "SAFETY DATA SHEET")
            c.showPage()
            c.save()
            run_dir = root / "run"
            with patch(_SLEEP), patch.object(model, "generate", side_effect=RuntimeError("stop after preflight")):
                run_extraction([pdf], model, run_dir=run_dir, run_id="pf_blip", today=date(2026, 12, 6), progress_stream=io.StringIO())
            events = [json.loads(line) for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
        retry = [e for e in events if e.get("step") == "transient_retry"]
        self.assertEqual(len(retry), 1)
        self.assertEqual(retry[0]["file_hash"], "preflight")
        self.assertEqual(json.loads(retry[0]["arguments_summary"])["transient_error_type"], "RemoteDisconnected")
        checks = [e for e in events if e.get("step") == "model_check"]
        self.assertEqual([e["outcome"] for e in checks], ["ok"])
        self.assertNotIn(_KEY, json.dumps(events))


if __name__ == "__main__":
    unittest.main()

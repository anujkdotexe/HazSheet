from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from datetime import UTC, date, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import openpyxl
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.runtime.model import (
    HostedHttpError,
    HostedOpenAIModel,
    _parse_reset_seconds,
    get_profile_probe_max_tokens,
    validate_hosted_base_url,
)
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel, submit_reply
from tests.no_reserve import setUpModule, tearDownModule  # noqa: F401

_FAKE_KEY = "sk_test_SECRET_DO_NOT_LEAK_12345"


def _make_sds_pdf(path: Path, extra_line: str = "") -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 720, "SAFETY DATA SHEET")
    c.drawString(72, 700, "Section 1: Identification of the substance or mixture")
    c.drawString(72, 560, "Section 2: Hazards identification")
    c.drawString(72, 540, "Section 3: Composition")
    c.drawString(72, 680, "Product Name: Hosted Demo Cleaner")
    c.drawString(72, 660, "Manufacturer: Hosted Sample Labs Inc.")
    c.drawString(72, 640, "Revision Date: 02/20/2026")
    c.drawString(72, 620, "Section 15: Regulatory information - United States")
    if extra_line:
        c.drawString(72, 600, extra_line)
    c.showPage()
    c.save()


def _valid_reply() -> str:
    return submit_reply(json.dumps(_valid_record()))


def _valid_record() -> dict:
    return (
        {
            "doc_type": "SDS",
            "title": {"value": "Hosted Demo Cleaner", "page": 1, "quote": "Product Name: Hosted Demo Cleaner", "as_written": "Hosted Demo Cleaner", "basis": "explicit"},
            "manufacturers": [{"value": "Hosted Sample Labs Inc.", "page": 1, "quote": "Manufacturer: Hosted Sample Labs Inc.", "as_written": "Hosted Sample Labs Inc.", "basis": "explicit"}],
            "suppliers": [],
            "languages": [{"value": "English", "page": 1, "quote": "SAFETY DATA SHEET", "as_written": "SAFETY DATA SHEET", "basis": "explicit"}],
            "jurisdiction": {"value": "United States", "page": 1, "quote": "Section 15: Regulatory information - United States", "as_written": "United States", "basis": "explicit"},
            "jurisdiction_source": "section15_or_top",
            "revision_date": {"value": "02/20/2026", "page": 1, "quote": "Revision Date: 02/20/2026", "as_written": "02/20/2026", "basis": "explicit"},
            "version_number": {"value": None, "page": None, "quote": None, "as_written": None, "basis": "explicit"},
            "numbers": [],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": None,
            "format_type": "16-section",
            "sections_found": 16,
            "incomplete": False,
            "doubts": [],
        }
    )


class HostedModelTest(unittest.TestCase):
    def _run_with_server(self, handler_cls: type[BaseHTTPRequestHandler], fn) -> None:  # type: ignore[no-untyped-def]
        server = HTTPServer(("127.0.0.1", 0), handler_cls)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Fix the code-and-reference hash: it reads every file under sds_core and reference, so a source file
            # edited while a rerun test waits (for instance by another working session) would make a saved result
            # "code_or_reference_changed" and fail the test for a reason that has nothing to do with it.
            with patch("sds_core.runtime.run.context.compute_code_and_reference_hash", return_value="test-fixed-hash"):
                fn(port)
        finally:
            server.shutdown()
            server.server_close()

    def test_refused_non_https_and_accepts_multiple_hosted_hosts(self) -> None:
        self.assertEqual(
            validate_hosted_base_url("https://api.example.com/openai/v1/"),
            "https://api.example.com/openai/v1",
        )
        self.assertEqual(
            validate_hosted_base_url("https://alt-provider.example.org/v1"),
            "https://alt-provider.example.org/v1",
        )
        for bad in (
            "http://api.example.com/v1",
            "http://127.0.0.1:11434",
            "https://api.example.com/v1?x=1",
            "",
        ):
            with self.assertRaises(ValueError):
                validate_hosted_base_url(bad)

    def test_refused_redirect(self) -> None:
        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(302)
                self.send_header("Location", "https://other.example.com/models")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="hosted-test",
                allow_test_host=True,
            )
            with self.assertRaises(HostedHttpError) as ctx:
                model.check_ready()
            self.assertIn("redirect", str(ctx.exception).lower())

        self._run_with_server(RedirectHandler, _check)

    def test_wrong_key_returns_clear_error_without_leaking_key(self) -> None:
        class AuthFailHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"Invalid API key"}}')

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="hosted-test",
                allow_test_host=True,
            )
            with self.assertRaises(HostedHttpError) as ctx:
                model.check_ready()
            msg = str(ctx.exception)
            self.assertIn("401", msg)
            self.assertNotIn(_FAKE_KEY, msg)

        self._run_with_server(AuthFailHandler, _check)

    def test_fault2_reset_duration_parsing(self) -> None:
        self.assertAlmostEqual(_parse_reset_seconds("1m26.4s"), 86.4, places=3)
        self.assertAlmostEqual(_parse_reset_seconds("2h3m"), 7380.0, places=3)
        self.assertAlmostEqual(_parse_reset_seconds("1d2h"), 93600.0, places=3)
        self.assertAlmostEqual(_parse_reset_seconds("500ms"), 0.5, places=3)
        self.assertAlmostEqual(_parse_reset_seconds("14400"), 14400.0, places=3)
        ref_now = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
        self.assertAlmostEqual(
            _parse_reset_seconds("Sat, 05 Dec 2026 12:05:00 GMT", now=ref_now),
            300.0,
            places=3,
        )
        self.assertGreaterEqual(_parse_reset_seconds("not-a-duration"), 60.0)

    def test_fault1_long_retry_after_stops_cleanly_and_leaves_remaining_resumable(self) -> None:
        mode = ["daily_limit"]

        class DailyLimitThenOkHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"data": [{"id": "hosted-test", "context_window": 32768}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                raw_req = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8")
                if "Manufacturer: Demo Co" in raw_req:
                    body = json.dumps({"model": "hosted-test", "choices": [{"message": {"content": _valid_reply()}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 20, "completion_tokens": 10}}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if mode[0] == "daily_limit":
                    self.send_response(429)
                    self.send_header("Retry-After", "14400")
                    self.end_headers()
                    self.wfile.write(b'{"error":{"message":"Tokens per day (TPD) limit reached"}}')
                    return
                body = json.dumps(
                    {
                        "model": "hosted-test",
                        "choices": [{"message": {"content": _valid_reply()}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 500, "completion_tokens": 200},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="hosted-test",
                max_wait_seconds=900.0,
                allow_test_host=True,
            )
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                p1 = root / "doc1.pdf"
                p2 = root / "doc2.pdf"
                _make_sds_pdf(p1)
                _make_sds_pdf(p2, "Second file")
                run_dir = root / "run"

                t0 = time.perf_counter()
                recs1 = run_extraction([p1, p2], model, run_dir=run_dir, run_id="rl-resume", today=date(2026, 12, 5))
                elapsed = time.perf_counter() - t0
                self.assertLess(elapsed, 30.0)
                self.assertEqual(len(recs1), 2)
                self.assertEqual(recs1[0]["status"], "Not Done")
                self.assertEqual(recs1[1]["status"], "Not Done")
                summary1 = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
                self.assertTrue(summary1["incomplete"])
                self.assertEqual(summary1["not_done_count"], 2)
                self.assertTrue(summary1["stopped_early"])
                self.assertIn("TPD", summary1["early_stop_reason"])
                self.assertIn("14400.0s", summary1["early_stop_reason"])

                # When resumed with the same run_id, both p1 and p2 are still not done and now complete.
                mode[0] = "ok"
                recs2 = run_extraction([p1, p2], model, run_dir=run_dir, run_id="rl-resume", today=date(2026, 12, 5))
                self.assertEqual(len(recs2), 2)
                self.assertEqual(recs2[0]["status"], "Ready")
                self.assertEqual(recs2[1]["status"], "Ready")

        self._run_with_server(DailyLimitThenOkHandler, _check)


    def test_fault3_large_estimate_still_sends_and_reads_service_answer(self) -> None:
        mode = ["ok"]
        post_count = [0]

        class SmallTpmServerHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"data": [{"id": "hosted-test", "context_window": 32768, "tpm": 100}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("x-ratelimit-limit-tokens", "100")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                raw_req = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8")
                if "Manufacturer: Demo Co" in raw_req:
                    body = json.dumps({"model": "hosted-test", "choices": [{"message": {"content": _valid_reply()}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 20, "completion_tokens": 10}}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                post_count[0] += 1
                if mode[0] == "ok":
                    body = json.dumps(
                        {
                            "model": "hosted-test",
                            "choices": [{"message": {"content": _valid_reply()}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 500, "completion_tokens": 200},
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(413)
                self.end_headers()
                self.wfile.write(
                    b'{"error":{"message":"Request too large for TPM. Limit 8000, Requested 9237. SECRET_DOC_BODY"}}'
                )

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="hosted-test",
                allow_test_host=True,
            )
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                pdf = root / "doc.pdf"
                _make_sds_pdf(pdf)

                # Even with local tpm_limit=100 < estimated tokens, request IS sent and succeeds when server returns 200.
                recs_ok = run_extraction([pdf], model, run_dir=root / "r1", run_id="tpm-ok", today=date(2026, 12, 5))
                self.assertEqual(post_count[0], 1)
                self.assertEqual(recs_ok[0]["status"], "Ready")

                # When service itself rejects as too large -> Needs Review with limit/requested, body only in calls/.
                mode[0] = "too_large"
                run_dir2 = root / "r2"
                recs_big = run_extraction([pdf], model, run_dir=run_dir2, run_id="tpm-big", today=date(2026, 12, 5))
                self.assertEqual(post_count[0], 2)
                self.assertEqual(recs_big[0]["status"], "Needs Review")
                reasons = " ".join(recs_big[0]["review_reasons"])
                self.assertIn("413", reasons)
                self.assertIn("8000", reasons)
                self.assertIn("9237", reasons)
                self.assertNotIn("SECRET_DOC_BODY", reasons)
                self.assertNotIn("SECRET_DOC_BODY", (run_dir2 / "trace.jsonl").read_text(encoding="utf-8"))
                call_files = list((run_dir2 / "calls").glob("*.json"))
                self.assertIn("SECRET_DOC_BODY", call_files[0].read_text(encoding="utf-8"))

        self._run_with_server(SmallTpmServerHandler, _check)

    def test_fault4_400_json_validate_failed_retries_and_saves_calls(self) -> None:
        attempts = [0]

        class JsonFailThenOkHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"data": [{"id": "hosted-test", "context_window": 32768}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                raw_req = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8")
                if "Manufacturer: Demo Co" in raw_req:
                    body = json.dumps({"model": "hosted-test", "choices": [{"message": {"content": _valid_reply()}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 20, "completion_tokens": 10}}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                attempts[0] += 1
                if attempts[0] == 1:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(
                        json.dumps(
                            {
                                "error": {
                                    "code": "json_validate_failed",
                                    "message": "Failed to generate JSON",
                                    "failed_generation": "{broken_json_SECRET_DOC",
                                }
                            }
                        ).encode("utf-8")
                    )
                    return
                body = json.dumps(
                    {
                        "model": "hosted-test",
                        "choices": [{"message": {"content": _valid_reply()}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 500, "completion_tokens": 200},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="hosted-test",
                allow_test_host=True,
            )
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                pdf = root / "doc.pdf"
                _make_sds_pdf(pdf)
                run_dir = root / "run"
                recs = run_extraction([pdf], model, run_dir=run_dir, run_id="json-retry", today=date(2026, 12, 5))
                self.assertEqual(attempts[0], 2)
                self.assertEqual(recs[0]["status"], "Ready")
                trace_txt = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
                self.assertIn("invalid_reply", trace_txt)
                self.assertNotIn("broken_json_SECRET_DOC", trace_txt)
                call_files = sorted((run_dir / "calls").glob("*.json"))
                self.assertEqual(len(call_files), 2)
                self.assertIn("broken_json_SECRET_DOC", call_files[0].read_text(encoding="utf-8"))

        self._run_with_server(JsonFailThenOkHandler, _check)

    def test_fault5_body_never_in_errors_trace_or_reasons(self) -> None:
        captured: list[dict] = []

        class Error500Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps(
                    {"data": [{"id": "hosted-test", "context_window": 16384, "supports_json_schema": True}]}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                raw_req = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8")
                if "Manufacturer: Demo Co" in raw_req:
                    body = json.dumps({"model": "hosted-test", "choices": [{"message": {"content": _valid_reply()}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 20, "completion_tokens": 10}}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                captured.append(json.loads(raw_req))
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"Internal error LEAKED_BODY_TEXT"}}')

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="hosted-test",
                allow_test_host=True,
            )
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                pdf = root / "doc.pdf"
                _make_sds_pdf(pdf)
                run_dir = root / "run"
                stream = io.StringIO()
                recs = run_extraction(
                    [pdf],
                    model,
                    run_dir=run_dir,
                    run_id="body-hide",
                    today=date(2026, 12, 5),
                    progress_stream=stream,
                )
                self.assertEqual(captured[0]["response_format"]["type"], "json_schema")
                self.assertEqual(recs[0]["status"], "Failed")
                self.assertIn("500", " ".join(recs[0]["review_reasons"]))
                self.assertNotIn("LEAKED_BODY_TEXT", json.dumps(recs[0]))
                self.assertNotIn("LEAKED_BODY_TEXT", stream.getvalue())
                self.assertNotIn("LEAKED_BODY_TEXT", (run_dir / "trace.jsonl").read_text(encoding="utf-8"))
                call_files = list((run_dir / "calls").glob("*.json"))
                self.assertIn("LEAKED_BODY_TEXT", call_files[0].read_text(encoding="utf-8"))

        self._run_with_server(Error500Handler, _check)


    def test_preflight_stops_on_schema_unsupported_or_probe_rejection(self) -> None:
        class UnsupportedHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"data": [{"id": "no-schema-model", "supports_json_schema": False}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                raise AssertionError("No POST should be sent when model lacks json_schema support")

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check_unsupported(port: int) -> None:
            model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="no-schema-model",
                allow_test_host=True,
            )
            with tempfile.TemporaryDirectory() as tmp:
                pdf = Path(tmp) / "doc.pdf"
                _make_sds_pdf(pdf)
                with self.assertRaises(RuntimeError) as ctx:
                    run_extraction([pdf], model, run_dir=Path(tmp) / "run", run_id="no-schema", today=date(2026, 12, 5))
                self.assertIn("does not support JSON schema", str(ctx.exception))

        self._run_with_server(UnsupportedHandler, _check_unsupported)

        file_calls = [0]

        class ProbeRejectHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"data": [{"id": "reject-model", "context_window": 32768}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                raw_req = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8")
                if "Manufacturer: Demo Co" not in raw_req:
                    file_calls[0] += 1
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"invalid JSON schema for response_format: bad node"}}')

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check_probe_reject(port: int) -> None:
            model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="reject-model",
                allow_test_host=True,
            )
            with tempfile.TemporaryDirectory() as tmp:
                pdf = Path(tmp) / "doc.pdf"
                _make_sds_pdf(pdf)
                with self.assertRaises(RuntimeError) as ctx:
                    run_extraction([pdf], model, run_dir=Path(tmp) / "run", run_id="probe-rej", today=date(2026, 12, 5))
                self.assertIn("invalid JSON schema for response_format", str(ctx.exception))
                self.assertEqual(file_calls[0], 0)

        self._run_with_server(ProbeRejectHandler, _check_probe_reject)

    def test_reply_format_mode_in_preflight_trace_and_summary_and_retry_after_an_unusable_reply(self) -> None:
        captured_posts: list[dict] = []

        class LargeInvalidThenOkHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"data": [{"id": "hosted-test", "context_window": 32768}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                raw_req = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8")
                if "Manufacturer: Demo Co" in raw_req:
                    body = json.dumps({"model": "hosted-test", "choices": [{"message": {"content": _valid_reply()}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 20, "completion_tokens": 10}}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                req_obj = json.loads(raw_req)
                captured_posts.append(req_obj)
                if len(captured_posts) == 1:
                    # An unusable first reply.
                    big_bad = json.dumps({"bad": "X" * 3000})
                    body = json.dumps(
                        {
                            "model": "hosted-test",
                            "choices": [{"message": {"content": big_bad}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 1100, "completion_tokens": 800},
                        }
                    ).encode("utf-8")
                else:
                    body = json.dumps(
                        {
                            "model": "hosted-test",
                            "choices": [{"message": {"content": _valid_reply()}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 1150, "completion_tokens": 200},
                        }
                    ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("x-ratelimit-limit-tokens", "2200")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="hosted-test",
                allow_test_host=True,
            )
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                pdf = root / "doc.pdf"
                _make_sds_pdf(pdf)
                run_dir = root / "run"
                recs = run_extraction([pdf], model, run_dir=run_dir, run_id="mode-retry", today=date(2026, 12, 5))
                self.assertEqual(recs[0]["status"], "Ready")
                self.assertEqual(len(captured_posts), 2)

                pf = json.loads((run_dir / "preflight.json").read_text(encoding="utf-8"))
                self.assertEqual(pf["counts"]["reply_format_mode"], "json_schema")
                summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
                self.assertEqual(summary["reply_format_mode"], "json_schema")
                trace_lines = [json.loads(line) for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
                mc = next(e for e in trace_lines if e["step"] == "model_check")
                self.assertIn("json_schema", mc["arguments_summary"])

        self._run_with_server(LargeInvalidThenOkHandler, _check)

    def test_preflight_probe_retries_once_on_http_400_failed_to_generate_json(self) -> None:
        # Hosted preflight probe retries once on HTTP 400 "Failed to generate JSON".
        probe_calls = [0]

        class ProbeRetryHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/models":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "hosted-test"}]}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                probe_calls[0] += 1
                if probe_calls[0] == 1:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(
                        json.dumps({"error": {"message": "Failed to generate JSON. Please adjust your prompt."}}).encode("utf-8")
                    )
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps(
                        {
                            "model": "hosted-test",
                            "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                        }
                    ).encode("utf-8")
                )

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="hosted-test",
                allow_test_host=True,
            )
            model.check_ready()
            self.assertEqual(probe_calls[0], 2)
            self.assertTrue(model.supports_json_schema)

        self._run_with_server(ProbeRetryHandler, _check)

    def test_hosted_max_completion_tokens_default_env_override_and_sent_to_the_agent(self) -> None:
        captured_bodies: list[dict[str, object]] = []
        extractor_reply = json.dumps({
            "doc_type": "SDS",
            "title": {"value": "Hosted Demo Cleaner", "as_written": "Hosted Demo Cleaner", "page": 1, "quote": "Product Name: Hosted Demo Cleaner", "basis": "explicit"},
            "manufacturers": [{"value": "Hosted Sample Labs Inc.", "as_written": "Hosted Sample Labs Inc.", "page": 1, "quote": "Manufacturer: Hosted Sample Labs Inc.", "basis": "explicit"}],
            "suppliers": [],
            "languages": [{"value": "English", "as_written": "English", "page": 1, "quote": None, "basis": "inferred"}],
            "jurisdiction": {"value": "United States", "as_written": "Regulatory information", "page": 1, "quote": "Section 15: Regulatory information.", "basis": "explicit"},
            "revision_date": {"value": "02/20/2026", "as_written": "02/20/2026", "page": 1, "quote": "Revision Date: 02/20/2026", "basis": "explicit"},
            "revision_date_kind": "revision",
            "version_number": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
            "numbers": [],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": None,
            "format_type": "16-section",
            "sections_found": 16,
            "incomplete": False,
            "doubts": [],
        })
        class MaxTokensHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/models":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "hosted-test"}]}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                captured_bodies.append(body)
                # Call 1 = probe, Call 2 = the agent
                content = '{"ok": true}' if len(captured_bodies) == 1 else submit_reply(extractor_reply)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps(
                        {
                            "model": "hosted-test",
                            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                        }
                    ).encode("utf-8")
                )

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                empty_env = tmp_path / ".env"
                empty_env.write_text("", encoding="utf-8")
                base_env = {
                    "HOSTED_PROFILE": "groq",
                    "HOSTED_BASE_URL": "https://hosted-test.example/v1",
                    "HOSTED_API_KEY": _FAKE_KEY,
                    "HOSTED_MODEL_NAME": "hosted-test",
                    "HOSTED_MAX_COMPLETION_TOKENS": "",
                }
                with patch.dict(os.environ, base_env, clear=False):
                    default_model = HostedOpenAIModel.from_env(env_path=empty_env)
                    self.assertEqual(default_model.max_completion_tokens, 4096)

                override_env = {**base_env, "HOSTED_MAX_COMPLETION_TOKENS": "2048"}
                with patch.dict(os.environ, override_env, clear=False):
                    model = HostedOpenAIModel(
                        base_url=f"http://127.0.0.1:{port}",
                        api_key=_FAKE_KEY,
                        model_name="hosted-test",
                        max_completion_tokens=HostedOpenAIModel.from_env(env_path=empty_env).max_completion_tokens,
                        allow_test_host=True,
                    )
                    self.assertEqual(model.max_completion_tokens, 2048)

                    pdf_path = tmp_path / "sample.pdf"
                    _make_sds_pdf(pdf_path, "Section 15: Regulatory information.")
                    run_extraction(
                        [pdf_path],
                        model,
                        run_id="t42_max_tok",
                        run_dir=tmp_path / "run",
                        today=date(2026, 12, 6),

                        progress_stream=io.StringIO(),
                    )

            # Call 0 = probe, Call 1 = the agent
            self.assertEqual(len(captured_bodies), 2)
            self.assertEqual(captured_bodies[1].get("max_completion_tokens"), 2048)

        self._run_with_server(MaxTokensHandler, _check)

    def test_task43_429_otpm_requested_gt_limit_waits_and_daily_tpd_stops(self) -> None:
        call_counts = {"post": 0}

        class RateLimit429Handler(BaseHTTPRequestHandler):
            mode = "otpm_then_ok"

            def do_GET(self) -> None:
                if self.path == "/models":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "hosted-test"}]}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                is_probe = str(body["messages"][0].get("content", "")).startswith("Return a minimal")
                if is_probe:
                    content = '{"ok": true}'
                else:
                    call_counts["post"] += 1
                    if self.mode == "otpm_then_ok" and call_counts["post"] == 1:
                        self.send_response(429)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("retry-after", "0.05")
                        self.end_headers()
                        self.wfile.write(
                            json.dumps({
                                "error": {
                                    "message": "Rate limit reached for output tokens per minute (OTPM): Limit 1000, Requested 1188."
                                }
                            }).encode("utf-8")
                        )
                        return
                    if self.mode == "daily_tpd":
                        self.send_response(429)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("retry-after", "5")
                        self.end_headers()
                        self.wfile.write(
                            json.dumps({
                                "error": {"message": "Rate limit reached for tokens per day (TPD): Limit 100000, Requested 100500."}
                            }).encode("utf-8")
                        )
                        return
                    content = _valid_reply()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps({
                        "model": "hosted-test",
                        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                    }).encode("utf-8")
                )

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                pdf_path = tmp_path / "doc.pdf"
                _make_sds_pdf(pdf_path)

                model = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}",
                    api_key=_FAKE_KEY,
                    model_name="hosted-test",
                    allow_test_host=True,
                )
                run_ok = tmp_path / "run_ok"
                recs = run_extraction([pdf_path], model, run_id="t43_otpm", run_dir=run_ok, today=date(2026, 12, 6), progress_stream=io.StringIO())
                self.assertEqual(recs[0]["status"], "Ready")
                trace_steps = [json.loads(ln)["step"] for ln in (run_ok / "trace.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertIn("rate_limit_wait", trace_steps)

                RateLimit429Handler.mode = "daily_tpd"
                run_tpd = tmp_path / "run_tpd"
                recs_tpd = run_extraction([pdf_path], model, run_id="t43_tpd", run_dir=run_tpd, today=date(2026, 12, 6), progress_stream=io.StringIO())
                self.assertEqual(recs_tpd[0]["status"], "Not Done")
                summary = json.loads((run_tpd / "run_summary.json").read_text(encoding="utf-8"))
                self.assertTrue(summary["stopped_early"])
                self.assertIn("TPD", summary["early_stop_reason"])

        self._run_with_server(RateLimit429Handler, _check)

    def test_task43_400_json_failure_is_answered_and_the_agent_goes_on(self) -> None:
        captured: list[dict[str, object]] = []

        class JsonRetryHandler(BaseHTTPRequestHandler):
            fail_all = False

            def do_GET(self) -> None:
                if self.path == "/models":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "qwen/qwen3.8-27b"}]}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if str(body["messages"][0].get("content", "")).startswith("Return a minimal"):
                    content = '{"ok": true}'
                else:
                    captured.append(body)
                    idx = len(captured)
                    if self.fail_all or idx == 1:
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(
                            json.dumps({
                                "error": {
                                    "message": "Failed to generate JSON",
                                    "code": "json_validate_failed",
                                    "failed_generation": "{}",
                                }
                            }).encode("utf-8")
                        )
                        return
                    content = _valid_reply()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps({
                        "model": "qwen/qwen3.8-27b",
                        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                    }).encode("utf-8")
                )

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                pdf_path = tmp_path / "doc.pdf"
                _make_sds_pdf(pdf_path)

                model = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}",
                    api_key=_FAKE_KEY,
                    model_name="qwen/qwen3.8-27b",
                    allow_test_host=True,
                )
                run_ok = tmp_path / "run_ok"
                recs = run_extraction([pdf_path], model, run_id="t43_retry_ok", run_dir=run_ok, today=date(2026, 12, 6), progress_stream=io.StringIO())
                self.assertEqual(recs[0]["status"], "Ready")
                # The agent is told the reply could not be used and takes its next step.
                self.assertEqual(len(captured), 2)
                self.assertEqual(captured[1].get("response_format"), captured[0].get("response_format"))

                # Every attempt returns 400: the step limit ends the file, never Ready
                captured.clear()
                JsonRetryHandler.fail_all = True
                run_fail = tmp_path / "run_fail"
                recs_fail = run_extraction([pdf_path], model, run_id="t43_retry_fail", run_dir=run_fail, today=date(2026, 12, 6), progress_stream=io.StringIO())
                self.assertNotEqual(recs_fail[0]["status"], "Ready")

        self._run_with_server(JsonRetryHandler, _check)


    def test_task46_validation_retry_carries_error_only_while_400_and_unparsable_reply_is_answered(self) -> None:

        # 1. Non-hosted (local-style) model is shown the broken reply and the error
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "local.pdf"
            _make_sds_pdf(pdf_path)
            local_model = AgentModel(replies=["{BROKEN_LOCAL_TEXT", _valid_reply()])
            recs = run_extraction([pdf_path], local_model, today=date(2026, 12, 6), progress_stream=io.StringIO())
            self.assertEqual(recs[0]["status"], "Ready")
            self.assertEqual(len(local_model.calls), 2)
            retry_msgs_local = json.dumps(local_model.calls[1])
            self.assertIn("BROKEN_LOCAL_TEXT", retry_msgs_local)
            self.assertIn("could not be used", retry_msgs_local)

        # 2. Hosted model:
        #    - Parsed JSON failing our validation -> retry carries error text, NOT the broken reply
        #    - Unparsable JSON reply -> clean resend (neither broken reply nor error text)
        captured_posts: list[dict[str, object]] = []
        mode_box = {"mode": "validation_err"}
        bad_validation_reply = json.dumps({"doc_type": "SDS", "title": "WRONG_SHAPE_MARKER"})

        class ValidationSplitHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/models":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "hosted-test"}]}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if str(body["messages"][0].get("content", "")).startswith("Return a minimal"):
                    content = '{"ok": true}'
                else:
                    captured_posts.append(body)
                    if len(captured_posts) == 1:
                        content = bad_validation_reply if mode_box["mode"] == "validation_err" else "{UNPARSABLE_FRAGMENT"
                    else:
                        content = _valid_reply()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps({
                        "model": "hosted-test",
                        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                    }).encode("utf-8")
                )

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                pdf_path = tmp_path / "doc.pdf"
                _make_sds_pdf(pdf_path)
                model = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}",
                    api_key=_FAKE_KEY,
                    model_name="hosted-test",
                    allow_test_host=True,
                )

                # Case A: parsed JSON fails our validation -> hint with error text, NO broken reply
                recs_v = run_extraction([pdf_path], model, run_id="t46_val", run_dir=tmp_path / "r_val", today=date(2026, 12, 6), progress_stream=io.StringIO())
                self.assertEqual(recs_v[0]["status"], "Ready")
                self.assertEqual(len(captured_posts), 2)
                retry_msgs_v = captured_posts[1]["messages"]
                self.assertEqual(len(retry_msgs_v), len(captured_posts[0]["messages"]) + 2)  # the reply and the answer to it
                self.assertEqual(retry_msgs_v[-1]["role"], "user")
                self.assertIn("could not be used", retry_msgs_v[-1]["content"])

                # Case B: non-parsable JSON reply -> clean resend (original messages only)
                captured_posts.clear()
                mode_box["mode"] = "unparsable"
                recs_u = run_extraction([pdf_path], model, run_id="t46_unp", run_dir=tmp_path / "r_unp", today=date(2026, 12, 6), progress_stream=io.StringIO())
                self.assertEqual(recs_u[0]["status"], "Ready")
                self.assertEqual(len(captured_posts), 2)

        self._run_with_server(ValidationSplitHandler, _check)

    def test_task48_check_ready_matches_models_prefix(self) -> None:
        captured_models: list[str] = []

        class PrefixModelsHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/models":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "models/x"}]}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                captured_models.append(str(body.get("model")))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps({
                        "model": "x",
                        "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                    }).encode("utf-8")
                )

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            ok_model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="x",
                allow_test_host=True,
            )
            ok_model.check_ready()
            self.assertEqual(captured_models, ["x"])

            bad_model = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key=_FAKE_KEY,
                model_name="y",
                allow_test_host=True,
            )
            with self.assertRaises(RuntimeError):
                bad_model.check_ready()

        self._run_with_server(PrefixModelsHandler, _check)

    def test_task49_profile_max_completion_tokens_and_truncated_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_env = Path(tmp) / ".env"
            empty_env.write_text("", encoding="utf-8")
            with patch.dict(
                os.environ,
                {
                    "HOSTED_PROFILE": "gemini",
                    "GEMINI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai",
                    "GEMINI_MODEL_NAME": "gemini-model-demo",
                    "Gemini_API_Key": _FAKE_KEY,
                    "HOSTED_MAX_COMPLETION_TOKENS": "",
                },
                clear=False,
            ):
                self.assertEqual(HostedOpenAIModel.from_env(env_path=empty_env).max_completion_tokens, 16384)
            with patch.dict(
                os.environ,
                {
                    "HOSTED_PROFILE": "groq",
                    "HOSTED_BASE_URL": "https://api.groq.com/openai/v1",
                    "HOSTED_MODEL_NAME": "qwen/qwen3.8-27b",
                    "HOSTED_API_KEY": _FAKE_KEY,
                    "HOSTED_MAX_COMPLETION_TOKENS": "",
                },
                clear=False,
            ):
                self.assertEqual(HostedOpenAIModel.from_env(env_path=empty_env).max_completion_tokens, 4096)

        captured_posts: list[dict[str, object]] = []

        class TruncatedRetryHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/models":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "models/gemini-model-demo"}]}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if str(body["messages"][0].get("content", "")).startswith("Return a minimal"):
                    resp_obj = {
                        "model": "gemini-model-demo",
                        "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                    }
                else:
                    captured_posts.append(body)
                    if len(captured_posts) == 1:
                        resp_obj = {
                            "model": "gemini-model-demo",
                            "choices": [{"message": {"content": '{"doc_type":'}, "finish_reason": "length"}],
                            "usage": {"prompt_tokens": 100, "completion_tokens": 280},
                        }
                    else:
                        resp_obj = {
                            "model": "gemini-model-demo",
                            "choices": [{"message": {"content": _valid_reply()}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 100, "completion_tokens": 200},
                        }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(resp_obj).encode("utf-8"))

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                pdf_path = tmp_path / "doc.pdf"
                _make_sds_pdf(pdf_path)
                run_dir = tmp_path / "run49"
                model = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}",
                    api_key=_FAKE_KEY,
                    model_name="gemini-model-demo",
                    profile="gemini",
                    max_completion_tokens=16384,
                    allow_test_host=True,
                )
                recs = run_extraction([pdf_path], model, run_id="t49_trunc", run_dir=run_dir, today=date(2026, 12, 6), progress_stream=io.StringIO())
                self.assertEqual(recs[0]["status"], "Ready")
                self.assertEqual(len(captured_posts), 2)
                self.assertEqual(captured_posts[0].get("max_completion_tokens"), 16384)
                self.assertEqual(captured_posts[1].get("max_completion_tokens"), 32768)
                trace_events = [json.loads(ln) for ln in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
                a2 = next(e for e in trace_events if e.get("step") == "model_call_attempt_2_start")
                self.assertTrue(a2)

        self._run_with_server(TruncatedRetryHandler, _check)

    def test_task50_groq_backup_key_fallback_and_secret_hygiene(self) -> None:
        primary_key = "sk_PRIMARY_KEY_DO_NOT_LEAK_111"
        backup_key = "sk_BACKUP_KEY_DO_NOT_LEAK_222"
        auth_headers_seen: list[str] = []
        mode_box = {"mode": "tpd"}

        class BackupKeyHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                auth = str(self.headers.get("Authorization") or "")
                auth_headers_seen.append(auth)
                if self.path == "/models":
                    if mode_box["mode"] == "401_on_models" and primary_key in auth:
                        self.send_response(401)
                        self.end_headers()
                        self.wfile.write(f"Bad key {primary_key}".encode())
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "hosted-test"}]}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                auth = str(self.headers.get("Authorization") or "")
                auth_headers_seen.append(auth)
                if str(body["messages"][0].get("content", "")).startswith("Return a minimal"):
                    content = '{"ok": true}'
                elif primary_key in auth:
                    if mode_box["mode"] == "tpd":
                        self.send_response(429)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("retry-after", "14400")
                        self.end_headers()
                        self.wfile.write(
                            json.dumps({"error": {"message": f"Tokens per day (TPD) limit reached for {primary_key}"}}).encode("utf-8")
                        )
                        return
                    if mode_box["mode"] == "401":
                        self.send_response(401)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(f"Unauthorized {primary_key}".encode())
                        return
                    if mode_box["mode"] == "tpm_then_ok":
                        mode_box["mode"] = "ok"
                        self.send_response(429)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("retry-after", "0.05")
                        self.end_headers()
                        self.wfile.write(json.dumps({"error": {"message": "Tokens per minute (TPM) limit reached"}}).encode("utf-8"))
                        return
                    content = _valid_reply()
                else:
                    content = _valid_reply()

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps({
                        "model": "hosted-test",
                        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                    }).encode("utf-8")
                )

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                pdf_path = tmp_path / "doc.pdf"
                _make_sds_pdf(pdf_path)

                # 1. Switch on TPD for groq profile -> succeeds with backup key, recorded as "backup"
                auth_headers_seen.clear()
                mode_box["mode"] = "tpd"
                run_tpd = tmp_path / "r_tpd"
                m_tpd = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}",
                    api_key=primary_key,
                    model_name="hosted-test",
                    profile="groq",
                    backup_api_key=backup_key,
                    allow_backup_key_switch=True,
                    allow_test_host=True,
                )
                recs = run_extraction([pdf_path], m_tpd, run_id="t50_tpd", run_dir=run_tpd, today=date(2026, 12, 6), progress_stream=io.StringIO())
                self.assertEqual(recs[0]["status"], "Ready")
                self.assertEqual(m_tpd.api_key_label, "paid")
                self.assertTrue(any(backup_key in h for h in auth_headers_seen))
                summary = json.loads((run_tpd / "run_summary.json").read_text(encoding="utf-8"))
                self.assertEqual(summary["api_key_label"], "paid")
                trace_txt = (run_tpd / "trace.jsonl").read_text(encoding="utf-8")
                self.assertIn('"api_key_label": "paid"', trace_txt)
                self.assertNotIn(primary_key, trace_txt)
                self.assertNotIn(backup_key, trace_txt)
                self.assertNotIn(primary_key, json.dumps(summary))
                self.assertNotIn(backup_key, json.dumps(summary))
                for cf in (run_tpd / "calls").glob("*.json"):
                    ct = cf.read_text(encoding="utf-8")
                    self.assertNotIn(primary_key, ct)
                    self.assertNotIn(backup_key, ct)

                # 2. Switch on 401 for groq_gptoss profile
                mode_box["mode"] = "401_on_models"
                m_401 = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}",
                    api_key=primary_key,
                    model_name="hosted-test",
                    profile="groq_gptoss",
                    backup_api_key=backup_key,
                    allow_backup_key_switch=True,
                    allow_test_host=True,
                )
                m_401.check_ready()
                self.assertEqual(m_401.api_key_label, "paid")

                # 3. Per-minute 429 (TPM) waits and does NOT switch to backup key
                mode_box["mode"] = "tpm_then_ok"
                m_tpm = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}",
                    api_key=primary_key,
                    model_name="hosted-test",
                    profile="groq",
                    backup_api_key=backup_key,
                    allow_test_host=True,
                )
                recs_tpm = run_extraction([pdf_path], m_tpm, run_id="t50_tpm", run_dir=tmp_path / "r_tpm", today=date(2026, 12, 6), progress_stream=io.StringIO())
                self.assertEqual(recs_tpm[0]["status"], "Ready")
                self.assertEqual(m_tpm.api_key_label, "free")

                # 4. No backup key present -> TPD stops cleanly as before
                mode_box["mode"] = "tpd"
                m_nobak = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}",
                    api_key=primary_key,
                    model_name="hosted-test",
                    profile="groq",
                    allow_test_host=True,
                )
                recs_nobak = run_extraction([pdf_path], m_nobak, run_id="t50_nb", run_dir=tmp_path / "r_nb", today=date(2026, 12, 6), progress_stream=io.StringIO())
                self.assertEqual(recs_nobak[0]["status"], "Not Done")

                # 5. Gemini profile NEVER switches even if backup_api_key passed / env set
                mode_box["mode"] = "tpd"
                m_gem = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}",
                    api_key=primary_key,
                    model_name="hosted-test",
                    profile="gemini",
                    backup_api_key=backup_key,
                    allow_test_host=True,
                )
                recs_gem = run_extraction([pdf_path], m_gem, run_id="t50_gem", run_dir=tmp_path / "r_gem", today=date(2026, 12, 6), progress_stream=io.StringIO())
                self.assertEqual(recs_gem[0]["status"], "Not Done")
                self.assertEqual(m_gem.api_key_label, "primary")

                # 6. from_env reads GROQ_BACKUP_API_KEY for groq/groq_gptoss, never for gemini
                empty_env = tmp_path / ".env"
                empty_env.write_text("", encoding="utf-8")
                with patch.dict(
                    os.environ,
                    {
                        "HOSTED_PROFILE": "groq",
                        "HOSTED_BASE_URL": "https://api.groq.com/openai/v1",
                        "HOSTED_API_KEY": primary_key,
                        "HOSTED_MODEL_NAME": "qwen/qwen3.8-27b",
                        "GROQ_BACKUP_API_KEY": backup_key,
                    },
                    clear=False,
                ):
                    fg = HostedOpenAIModel.from_env(env_path=empty_env)
                    self.assertEqual(fg._backup_api_key, backup_key)
                with patch.dict(
                    os.environ,
                    {
                        "HOSTED_PROFILE": "gemini",
                        "GEMINI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai",
                        "GEMINI_MODEL_NAME": "gemini-model-demo",
                        "Gemini_API_Key": primary_key,
                        "GROQ_BACKUP_API_KEY": backup_key,
                    },
                    clear=False,
                ):
                    fgem = HostedOpenAIModel.from_env(env_path=empty_env)
                    self.assertIsNone(fgem._backup_api_key)

        self._run_with_server(BackupKeyHandler, _check)

    def test_zero_usage_with_nonempty_text_estimates_usage_while_empty_stays_zero(self) -> None:
        replies = [
            {"choices": [{"message": {"content": "MadeUp extracted text"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 0, "completion_tokens": 0}},
            {"choices": [{"message": {"content": ""}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 0, "completion_tokens": 0}},
            {"choices": [{"message": {"content": "Normal reply"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 100, "completion_tokens": 50}},
        ]
        idx = {"n": 0}

        class UsageHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                i = idx["n"]
                idx["n"] += 1
                body = json.dumps(replies[i]).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                ledger = Path(tmp) / "ledger.jsonl"
                model = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}/v1",
                    api_key="test-key",
                    model_name="gemini-3.8-flash",
                    ledger_path=ledger,
                    allow_test_host=True,
                )
                schema = {"type": "object", "properties": {"x": {"type": "string"}}}
                r1 = model.generate([{"role": "user", "content": "Extract product name from this SDS."}], response_schema=schema)
                self.assertIsNone(r1.input_tokens)
                self.assertIsNone(r1.output_tokens)

                r2 = model.generate([{"role": "user", "content": "Empty reply test"}], response_schema=schema)
                self.assertEqual(r2.input_tokens, 0)
                self.assertEqual(r2.output_tokens, 0)

                r3 = model.generate([{"role": "user", "content": "Normal"}], response_schema=schema)
                self.assertEqual(r3.input_tokens, 100)
                self.assertEqual(r3.output_tokens, 50)

                entries = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertEqual(len(entries), 3)
                self.assertTrue(entries[0]["estimated"])
                self.assertEqual(entries[0]["outcome"], "ok_no_usage")
                self.assertGreater(entries[0]["cost_usd"], 0.0)
                self.assertFalse(entries[1]["estimated"])
                self.assertEqual(entries[1]["cost_usd"], 0.0)
                self.assertFalse(entries[2]["estimated"])
                self.assertEqual(entries[2]["prompt_tokens"], 100)
                self.assertEqual(entries[2]["completion_tokens"], 50)

        self._run_with_server(UsageHandler, _check)

    def test_backup_key_off_by_default_and_never_switches_on_gemini(self) -> None:
        from sds_core.runtime.models.hosted import HostedHttpError

        class Reject401Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                body = b'{"error":{"message":"invalid api key"}}'
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        schema = {"type": "object", "properties": {"x": {"type": "string"}}}

        def _check(port: int) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                ledger = Path(tmp) / "ledger.jsonl"
                # Default off: 401 raises and does NOT switch
                m_off = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}/v1",
                    api_key="free-key-demo",
                    backup_api_key="paid-backup-demo",
                    profile="groq",
                    model_name="gemini-3.8-flash",
                    ledger_path=ledger,
                    allow_test_host=True,
                )
                with self.assertRaises(HostedHttpError):
                    m_off.generate([{"role": "user", "content": "hi"}], response_schema=schema)
                self.assertEqual(m_off.api_key_label, "free")
                self.assertIsNone(getattr(m_off, "backup_key_used", None))

                # Gemini never switches even when opt-in is True
                m_gem = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}/v1",
                    api_key="gem-key-demo",
                    backup_api_key="paid-backup-demo",
                    profile="gemini",
                    model_name="gemini-3.8-flash",
                    ledger_path=ledger,
                    allow_test_host=True,
                    allow_backup_key_switch=True,
                )
                with self.assertRaises(HostedHttpError):
                    m_gem.generate([{"role": "user", "content": "hi"}], response_schema=schema)
                self.assertEqual(m_gem.api_key_label, "primary")
                self.assertIsNone(getattr(m_gem, "backup_key_used", None))

        self._run_with_server(Reject401Handler, _check)

    def test_backup_key_opt_in_switches_once_logs_without_key_and_tracks_calls(self) -> None:
        seen_auth: list[str] = []

        class SwitchHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                auth = str(self.headers.get("Authorization") or "")
                seen_auth.append(auth)
                if auth == "Bearer free-key-secret":
                    body = b'{"error":{"message":"invalid key"}}'
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = json.dumps({
                    "choices": [{"message": {"content": '{"x":"ok"}'}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        schema = {"type": "object", "properties": {"x": {"type": "string"}}}

        def _check(port: int) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                ledger = Path(tmp) / "ledger.jsonl"
                m = HostedOpenAIModel(
                    base_url=f"http://127.0.0.1:{port}/v1",
                    api_key="free-key-secret",
                    backup_api_key="paid-backup-secret",
                    profile="groq",
                    model_name="gemini-3.8-flash",
                    ledger_path=ledger,
                    allow_test_host=True,
                    allow_backup_key_switch=True,
                )
                with self.assertLogs("sds_core", level="WARNING") as logs:
                    r1 = m.generate([{"role": "user", "content": "one"}], response_schema=schema)
                    r2 = m.generate([{"role": "user", "content": "two"}], response_schema=schema)
                self.assertEqual(r1.text, '{"x":"ok"}')
                self.assertEqual(r2.text, '{"x":"ok"}')
                self.assertEqual(m.api_key_label, "paid")
                self.assertEqual(m.backup_key_used, {"reason": "http_401", "calls_after_switch": 2})
                log_text = "\n".join(logs.output)
                self.assertIn("GROQ_BACKUP_API_KEY", log_text)
                self.assertNotIn("free-key-secret", log_text)
                self.assertNotIn("paid-backup-secret", log_text)

                # from_env reads ALLOW_BACKUP_KEY_SWITCH=1 (off by default)
                empty_env = Path(tmp) / ".env"
                empty_env.write_text("", encoding="utf-8")
                with patch.dict(
                    os.environ,
                    {
                        "HOSTED_PROFILE": "groq",
                        "HOSTED_BASE_URL": "https://api.groq.com/openai/v1",
                        "HOSTED_API_KEY": "free-key-secret",
                        "HOSTED_MODEL_NAME": "qwen/qwen3.8-27b",
                        "GROQ_BACKUP_API_KEY": "paid-backup-secret",
                    },
                    clear=False,
                ):
                    os.environ.pop("ALLOW_BACKUP_KEY_SWITCH", None)
                    m_env_off = HostedOpenAIModel.from_env(env_path=empty_env)
                    self.assertFalse(m_env_off._allow_backup_key_switch)
                with patch.dict(
                    os.environ,
                    {
                        "HOSTED_PROFILE": "groq",
                        "HOSTED_BASE_URL": "https://api.groq.com/openai/v1",
                        "HOSTED_API_KEY": "free-key-secret",
                        "HOSTED_MODEL_NAME": "qwen/qwen3.8-27b",
                        "GROQ_BACKUP_API_KEY": "paid-backup-secret",
                        "ALLOW_BACKUP_KEY_SWITCH": "1",
                    },
                    clear=False,
                ):
                    m_env_on = HostedOpenAIModel.from_env(env_path=empty_env)
                    self.assertTrue(m_env_on._allow_backup_key_switch)

        self._run_with_server(SwitchHandler, _check)

    def test_task54_check_ready_probe_max_tokens_per_profile(self) -> None:
        self.assertEqual(get_profile_probe_max_tokens("groq_gptoss"), 4096)
        self.assertEqual(get_profile_probe_max_tokens("groq"), 700)
        self.assertEqual(get_profile_probe_max_tokens("gemini"), 700)
        self.assertEqual(get_profile_probe_max_tokens(None), 700)

        seen_max_tokens: list[int | None] = []

        class ProbeCapHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                body = json.dumps({
                    "data": [{"id": "hosted-test", "context_length": 32768, "supports_json_schema": True}]
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                seen_max_tokens.append(payload.get("max_tokens"))
                body = json.dumps({"choices": [{"message": {"content": '{"ok": true}'}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def _check(port: int) -> None:
            m_gptoss = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key="test-key",
                model_name="hosted-test",
                profile="groq_gptoss",
                allow_test_host=True,
            )
            m_gptoss.check_ready()
            m_groq = HostedOpenAIModel(
                base_url=f"http://127.0.0.1:{port}",
                api_key="test-key",
                model_name="hosted-test",
                profile="groq",
                allow_test_host=True,
            )
            m_groq.check_ready()
            self.assertEqual(seen_max_tokens, [4096, 700])

        self._run_with_server(ProbeCapHandler, _check)

"""Tests for monthly spend ledger, SDS_MONTHLY_LIMIT_USD enforcement, and GET /api/spend/month."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from unittest.mock import patch

from reportlab.pdfgen import canvas

from app.api.app import create_app
from app.api.settings import AppSettings
from app.api.store import AppStore
from sds_core.runtime import runner
from sds_core.runtime.models.base import ModelTimeoutError
from sds_core.runtime.models.hosted import HostedOpenAIModel
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.spend.budget import BudgetExceededError
from sds_core.runtime.spend.monthly_ledger import (
    MonthlyLedgerError,
    read_monthly_spend_summary,
    record_hosted_call,
)
from tests.agent_replies import submit_reply
from tests.no_reserve import setUpModule, tearDownModule  # noqa: F401
from tests.test_run_budget import _AppClient


def _make_sds_pdf(product_name: str) -> bytes:
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
        p = Path(tf.name)
    try:
        c = canvas.Canvas(str(p))
        c.drawString(72, 750, "SAFETY DATA SHEET")
        c.drawString(72, 730, f"Product name: {product_name}")
        c.drawString(72, 710, "Supplier: Example Chem Ltd")
        c.drawString(72, 690, "Revision date: 2026-01-15")
        c.drawString(72, 670, "Language: English")
        c.drawString(72, 650, "OSHA 29 CFR 1910.1200 (United States)")
        for i in range(1, 17):
            c.drawString(72, 630 - (i * 15), f"Section {i}: Details")
        c.showPage()
        c.save()
        return p.read_bytes()
    finally:
        p.unlink(missing_ok=True)


def _valid_reply_json(product_name: str, quote_text: str) -> str:
    return submit_reply(json.dumps(
        {
            "doc_type": "SDS",
            "title": {
                "value": product_name,
                "as_written": product_name,
                "page": 1,
                "quote": quote_text,
                "basis": "explicit",
            },
            "manufacturers": [],
            "suppliers": [
                {
                    "value": "Example Chem Ltd",
                    "as_written": "Example Chem Ltd",
                    "page": 1,
                    "quote": "Supplier: Example Chem Ltd",
                    "basis": "explicit",
                }
            ],
            "languages": [
                {"value": "English", "as_written": "English", "page": 1, "quote": "English", "basis": "explicit"}
            ],
            "jurisdiction": {
                "value": "United States",
                "as_written": "United States",
                "page": 1,
                "quote": "OSHA 29 CFR 1910.1200 (United States)",
                "basis": "explicit",
            },
            "jurisdiction_source": "section15_or_top",
            "revision_date": {
                "value": "2026-01-15",
                "as_written": "2026-01-15",
                "page": 1,
                "quote": "Revision date: 2026-01-15",
                "basis": "explicit",
            },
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
        }
    ))


class _StubHostedServer:
    """Local HTTP stub for /models and /chat/completions returning scripted responses."""

    def __init__(self, responses: list[dict[str, Any]], *, model_id: str = "gemini-3.8-flash") -> None:
        self._responses = list(responses)
        self._model_id = model_id
        self._lock = threading.Lock()
        self.requests_received = 0
        self.probe_requests = 0
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path.endswith("/models"):
                    raw = json.dumps(
                        {
                            "data": [
                                {
                                    "id": parent._model_id,
                                    "supports_json_schema": True,
                                    "context_window": 1000000,
                                }
                            ]
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body_bytes = self.rfile.read(length)
                body_text = body_bytes.decode("utf-8", errors="replace")
                if "Product: Demo\\nManufacturer: Demo Co" in body_text:
                    with parent._lock:
                        parent.probe_requests += 1
                    raw = json.dumps(
                        _chat_ok_body(json.dumps({"ok": True}), prompt_tokens=10, completion_tokens=5)
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                with parent._lock:
                    parent.requests_received += 1
                    item = parent._responses.pop(0) if parent._responses else {"status": 200, "body": {}}
                if item.get("timeout"):
                    time.sleep(float(item.get("sleep", 0.3)))
                    return
                code = int(item.get("status", 200))
                raw = json.dumps(item.get("body", {})).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._server.shutdown()
        self._server.server_close()


def _chat_ok_body(text: str, *, prompt_tokens: int, completion_tokens: int, thinking_tokens: int = 0) -> dict[str, Any]:
    return {
        "model": "gemini-3.8-flash",
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens + thinking_tokens,
        },
    }


class TestMonthlySpend(unittest.TestCase):
    def test_hosted_client_records_all_attempts_without_secrets_and_survives_deleting_runs(self) -> None:
        tmp = self.enterContext(os.PathLike if False else __import__("tempfile").TemporaryDirectory())
        tdir = Path(tmp)
        ledger_path = tdir / "monthly_spend.jsonl"
        secret_key = "sk-secret-test-key-99999"
        prompt_marker = "UNIQUE_PROMPT_MARKER_DO_NOT_LOG"
        reply_text = _valid_reply_json("Alpha", "Product name: Alpha")

        with _StubHostedServer(
            [
                {"status": 503, "body": {"error": "unavailable"}},
                {"status": 200, "body": _chat_ok_body(reply_text, prompt_tokens=1000, completion_tokens=400, thinking_tokens=600)},
                {"timeout": True, "sleep": 0.4},
            ]
        ) as srv:
            model = HostedOpenAIModel(
                base_url=srv.base_url,
                api_key=secret_key,
                model_name="gemini-3.8-flash",
                profile="gemini",
                timeout_seconds=0.15,
                allow_test_host=True,
                ledger_path=ledger_path,
            )
            with patch("sds_core.runtime.models.hosted.time.sleep"):
                resp = model.generate(
                    [{"role": "user", "content": prompt_marker}],
                    response_schema={"type": "object", "properties": {"doc_type": {"type": "string"}}, "required": ["doc_type"]},
                )
            self.assertEqual(resp.thinking_tokens, 600)

            with self.assertRaises(ModelTimeoutError):
                model.generate(
                    [{"role": "user", "content": "second call"}],
                    response_schema={"type": "object", "properties": {"doc_type": {"type": "string"}}, "required": ["doc_type"]},
                )

        raw_ledger = ledger_path.read_text(encoding="utf-8")
        self.assertNotIn(secret_key, raw_ledger)
        self.assertNotIn(prompt_marker, raw_ledger)
        self.assertNotIn("Product name: Alpha", raw_ledger)
        rows = [json.loads(line) for line in raw_ledger.splitlines() if line.strip()]
        # 503 retry + 200 ok + timeout = 3 attempts
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[0]["estimated"])
        self.assertFalse(rows[1]["estimated"])
        self.assertEqual(rows[1]["thinking_tokens"], 600)
        self.assertTrue(rows[2]["estimated"])

        # Survives deleting a run directory.
        p1 = tdir / "a.pdf"
        p1.write_bytes(_make_sds_pdf("Alpha"))
        run_dir = tdir / "run_del"
        with _StubHostedServer(
            [{"status": 200, "body": _chat_ok_body(reply_text, prompt_tokens=500, completion_tokens=200)}]
        ) as srv2:
            m2 = HostedOpenAIModel(
                base_url=srv2.base_url,
                api_key=secret_key,
                model_name="gemini-3.8-flash",
                profile="gemini",
                allow_test_host=True,
                ledger_path=ledger_path,
            )
            run_extraction([p1], m2, db_path=run_dir / "state.sqlite", run_dir=run_dir, run_id="r_del")
        shutil.rmtree(run_dir)
        rows_after = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(rows_after), 5)

    def test_monthly_limit_stops_run_and_cli_exits_cleanly(self) -> None:
        tmp = self.enterContext(__import__("tempfile").TemporaryDirectory())
        tdir = Path(tmp)
        ledger_path = tdir / "monthly_spend.jsonl"
        p1 = tdir / "f1.pdf"
        p2 = tdir / "f2.pdf"
        p1.write_bytes(_make_sds_pdf("Alpha"))
        p2.write_bytes(_make_sds_pdf("Beta"))

        # File 1 uses 10000 in ($0.0075) + 4000 out ($0.015) = $0.0225.
        # Limit = $0.025 -> File 2 blocked before HTTP call!
        with (
            _StubHostedServer(
                [
                    {"status": 200, "body": _chat_ok_body(_valid_reply_json("Alpha", "Product name: Alpha"), prompt_tokens=10000, completion_tokens=4000)},
                    {"status": 200, "body": _chat_ok_body(_valid_reply_json("Beta", "Product name: Beta"), prompt_tokens=1000, completion_tokens=200)},
                ]
            ) as srv,
            patch.dict(os.environ, {"SDS_MONTHLY_LIMIT_USD": "0.025", "SDS_MONTHLY_LEDGER_PATH": str(ledger_path)}),
        ):
            m = HostedOpenAIModel(
                base_url=srv.base_url,
                api_key="sk-test",
                model_name="gemini-3.8-flash",
                profile="gemini",
                allow_test_host=True,
                ledger_path=ledger_path,
            )
            run_dir = tdir / "run_lim"
            recs = run_extraction([p1, p2], m, db_path=run_dir / "state.sqlite", run_dir=run_dir, run_id="r_lim")
            self.assertEqual(srv.requests_received, 1)
            self.assertEqual(recs[0]["status"], "Ready")
            self.assertEqual(recs[1]["status"], "Not Done")

            # CLI resume under exhausted monthly limit exits non-zero with plain message, 0 HTTP calls.
            err_buf = io.StringIO()
            with patch.object(runner, "build_model_from_cli_args", return_value=m), redirect_stderr(err_buf):
                rc = runner.main(
                    [
                        str(p1),
                        str(p2),
                        "--model",
                        "local",
                        "--run-id",
                        "r_lim",
                        "--run-dir",
                        str(run_dir),
                        "--db",
                        str(run_dir / "state.sqlite"),
                    ]
                )
            self.assertNotEqual(rc, 0)
            self.assertEqual(srv.requests_received, 1)
            self.assertNotIn("Traceback", err_buf.getvalue())
            self.assertIn("limit", err_buf.getvalue().lower())

    def test_unlisted_model_and_unreadable_ledger_behavior_with_and_without_limit(self) -> None:
        tmp = self.enterContext(__import__("tempfile").TemporaryDirectory())
        tdir = Path(tmp)
        bad_ledger = tdir / "ledger_is_a_dir"
        bad_ledger.mkdir()

        with _StubHostedServer(
            [{"status": 200, "body": _chat_ok_body("{}", prompt_tokens=50, completion_tokens=10)}]
        ) as srv:
            # With limit set: unlisted model refused before HTTP call.
            with patch.dict(os.environ, {"SDS_MONTHLY_LIMIT_USD": "1.0"}):
                unlisted = HostedOpenAIModel(
                    base_url=srv.base_url,
                    api_key="sk-test",
                    model_name="unlisted-model-x",
                    profile="gemini",
                    allow_test_host=True,
                    ledger_path=tdir / "ok.jsonl",
                )
                with self.assertRaises(ValueError):
                    unlisted.generate(
                        [{"role": "user", "content": "hi"}],
                        response_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
                    )
                self.assertEqual(srv.requests_received, 0)

                # With limit set: unwritable/unreadable ledger refused before HTTP call.
                priced = HostedOpenAIModel(
                    base_url=srv.base_url,
                    api_key="sk-test",
                    model_name="gemini-3.8-flash",
                    profile="gemini",
                    allow_test_host=True,
                    ledger_path=bad_ledger,
                )
                with self.assertRaises((MonthlyLedgerError, BudgetExceededError, OSError)):
                    priced.generate(
                        [{"role": "user", "content": "hi"}],
                        response_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
                    )
                self.assertEqual(srv.requests_received, 0)

            # With NO limit set: ledger error warns and run goes on.
            with patch.dict(os.environ, {"SDS_MONTHLY_LIMIT_USD": ""}):
                priced_no_limit = HostedOpenAIModel(
                    base_url=srv.base_url,
                    api_key="sk-test",
                    model_name="gemini-3.8-flash",
                    profile="gemini",
                    allow_test_host=True,
                    ledger_path=bad_ledger,
                )
                resp = priced_no_limit.generate(
                    [{"role": "user", "content": "hi"}],
                    response_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
                )
                self.assertEqual(resp.text, "{}")
                self.assertEqual(srv.requests_received, 1)

    def test_app_get_monthly_spend_endpoint_and_local_month_filtering(self) -> None:
        tmp = self.enterContext(__import__("tempfile").TemporaryDirectory())
        tdir = Path(tmp)
        ledger_path = tdir / "monthly_spend.jsonl"
        now_local = datetime.now().astimezone()
        cur_month = now_local.strftime("%Y-%m")
        prev_month = f"{now_local.year - 1}-11"
        rows = [
            {
                "ts": f"{prev_month}-10T10:00:00+00:00",
                "month": prev_month,
                "model": "gemini-3.6-flash",
                "prompt_tokens": 1000,
                "completion_tokens": 500,
                "thinking_tokens": 0,
                "total_tokens": 1500,
                "cost_usd": 0.50,
                "cost_inr": 42.5,
                "estimated": False,
                "outcome": "ok",
            },
            {
                "ts": f"{cur_month}-02T10:00:00+00:00",
                "month": cur_month,
                "model": "gemini-3.6-flash",
                "prompt_tokens": 1000,
                "completion_tokens": 500,
                "thinking_tokens": 0,
                "total_tokens": 1500,
                "cost_usd": 0.10,
                "cost_inr": 8.5,
                "estimated": False,
                "outcome": "ok",
            },
            {
                "ts": f"{cur_month}-03T10:00:00+00:00",
                "month": cur_month,
                "model": "gemini-3.6-flash",
                "prompt_tokens": 2000,
                "completion_tokens": 1500,
                "thinking_tokens": 0,
                "total_tokens": 3500,
                "cost_usd": 0.05,
                "cost_inr": 4.25,
                "estimated": True,
                "outcome": "timeout",
            },
            {
                "ts": f"{cur_month}-04T10:00:00+00:00",
                "month": cur_month,
                "model": "unlisted-m",
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "thinking_tokens": 0,
                "total_tokens": 150,
                "cost_usd": None,
                "cost_inr": None,
                "estimated": False,
                "outcome": "ok",
            },
        ]
        ledger_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

        settings = AppSettings(data_dir=tdir / "app_data")
        store = AppStore(settings.data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.close()
        app = create_app(settings=settings)
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)

        anon = _AppClient(app)
        self.assertEqual(anon.request("GET", "/api/spend/month").status_code, 401)

        alice = _AppClient(app)
        alice.sign_in("alice", "AlicePass123!")
        with patch.dict(os.environ, {"SDS_MONTHLY_LEDGER_PATH": str(ledger_path), "SDS_MONTHLY_LIMIT_USD": "2.5"}):
            res = alice.request("GET", "/api/spend/month")
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["month"], cur_month)
        self.assertEqual(body["month_timezone"], "local")
        self.assertAlmostEqual(body["spend_usd"], 0.15, places=6)
        self.assertAlmostEqual(body["limit_usd"], 2.5, places=6)
        self.assertEqual(body["call_count"], 3)
        self.assertEqual(body["estimated_call_count"], 1)
        self.assertAlmostEqual(body["estimated_share"], 1 / 3, places=3)
        self.assertEqual(body["unknown_cost_call_count"], 1)
        self.assertEqual(body["recording_started_at"], f"{prev_month}-10")
        self.assertIn("estimate", body["note"].lower())
        self.assertIn("bill", body["note"].lower())

        # App refuses starting a run with 409 when monthly limit is already reached.
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("a.pdf", _make_sds_pdf("Alpha"), "application/pdf"))],
        )
        app.state.run_manager._model_factory = lambda: HostedOpenAIModel(
            base_url="http://127.0.0.1:9999",
            api_key="sk-test",
            model_name="gemini-3.8-flash",
            profile="gemini",
            allow_test_host=True,
            ledger_path=ledger_path,
        )
        with patch.dict(os.environ, {"SDS_MONTHLY_LEDGER_PATH": str(ledger_path), "SDS_MONTHLY_LIMIT_USD": "0.10"}):
            refused = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True})
        self.assertEqual(refused.status_code, 409)

    def test_concurrent_threads_and_subprocess_writes_are_safe(self) -> None:
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        ledger_path = Path(tmp) / "concurrent_spend.jsonl"

        def _worker(n: int) -> None:
            for _ in range(n):
                record_hosted_call(
                    ledger_path=ledger_path,
                    model_name="gemini-3.8-flash",
                    prompt_tokens=100,
                    completion_tokens=50,
                    thinking_tokens=0,
                    estimated=False,
                    outcome="ok",
                )

        threads = [threading.Thread(target=_worker, args=(10,)) for _ in range(3)]
        proc = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                (
                    "from pathlib import Path; from sds_core.runtime.spend.monthly_ledger import record_hosted_call; "
                    f"p = Path({str(ledger_path)!r}); "
                    "[record_hosted_call(ledger_path=p, model_name='gemini-3.8-flash', "
                    "prompt_tokens=100, completion_tokens=50, thinking_tokens=0, estimated=False, outcome='ok') "
                    "for _ in range(10)]"
                ),
            ]
        )
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        rc = proc.wait(timeout=30)
        self.assertEqual(rc, 0)
        summary = read_monthly_spend_summary(ledger_path=ledger_path)
        self.assertEqual(summary["call_count"], 40)

    def test_resolve_ledger_path_does_not_disable_for_unittest(self) -> None:
        from sds_core.runtime.spend.monthly_ledger import (
            DEFAULT_MONTHLY_LEDGER_PATH,
            resolve_monthly_ledger_path,
        )

        with patch.dict(os.environ, {"SDS_MONTHLY_LEDGER_PATH": ""}):
            self.assertEqual(resolve_monthly_ledger_path(), DEFAULT_MONTHLY_LEDGER_PATH)

    def test_app_refuses_409_when_next_call_cannot_fit_and_worker_stops_cleanly(self) -> None:
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        tdir = Path(tmp)
        ledger_path = tdir / "monthly_spend.jsonl"
        now_local = datetime.now().astimezone()
        cur_month = now_local.strftime("%Y-%m")
        ledger_path.write_text(
            json.dumps(
                {
                    "ts": now_local.isoformat(timespec="seconds"),
                    "month": cur_month,
                    "model": "gemini-3.8-flash",
                    "prompt_tokens": 1000,
                    "completion_tokens": 500,
                    "thinking_tokens": 0,
                    "total_tokens": 1500,
                    "cost_usd": 0.010,
                    "cost_inr": 1.02,
                    "estimated": False,
                    "outcome": "ok",
                }
            )
            + "\n",
            encoding="utf-8",
        )

        settings = AppSettings(data_dir=tdir / "app_data")
        store = AppStore(settings.data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.set_role("alice", "admin")
        store.close()
        app = create_app(
            settings=settings,
            model_factory=lambda: HostedOpenAIModel(
                base_url="http://127.0.0.1:9999",
                api_key="sk-test",
                model_name="gemini-3.8-flash",
                profile="gemini",
                allow_test_host=True,
                ledger_path=ledger_path,
            ),
        )
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)
        alice = _AppClient(app)
        alice.sign_in("alice", "AlicePass123!")
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("a.pdf", _make_sds_pdf("Alpha"), "application/pdf"))],
        )

        # Spend is $0.010; min next call estimate (1500 out = $0.005625) cannot fit in $0.012 -> 409!
        with patch.dict(os.environ, {"SDS_MONTHLY_LEDGER_PATH": str(ledger_path), "SDS_MONTHLY_LIMIT_USD": "0.012"}):
            res = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True})
        self.assertEqual(res.status_code, 409, res.text)
        self.assertIn("limit", res.json()["detail"].lower())

        # If BudgetExceededError happens inside _worker (e.g. during check_ready), status must be "stopped", not "failed".
        with (
            patch.dict(os.environ, {"SDS_MONTHLY_LEDGER_PATH": str(ledger_path), "SDS_MONTHLY_LIMIT_USD": "1.0"}),
            patch(
                "app.api.runs.run_extraction",
                side_effect=BudgetExceededError(spent_usd=0.01, budget_usd=0.012, estimated_next_usd=0.005),
            ),
        ):
            start = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True, "no_cap": True})
            self.assertEqual(start.status_code, 202, start.text)
            run_id = start.json()["run_id"]
            deadline = time.monotonic() + 10.0
            final: dict[str, Any] = {}
            while time.monotonic() < deadline:
                r = alice.request("GET", f"/api/runs/{run_id}").json()
                if r["status"] != "running":
                    final = r
                    break
                time.sleep(0.05)
            self.assertEqual(final["status"], "stopped")

    def test_4xx_and_429_recorded_at_zero_cost_in_month_and_run_ledgers(self) -> None:
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        tdir = Path(tmp)
        ledger_path = tdir / "monthly_spend.jsonl"
        p1 = tdir / "r429.pdf"
        p1.write_bytes(_make_sds_pdf("Alpha"))
        run_dir = tdir / "run_429"

        with _StubHostedServer(
            [
                {"status": 429, "body": {"error": {"message": "rate limit"}}},
                {"status": 429, "body": {"error": {"message": "rate limit"}}},
            ]
        ) as srv:
            m = HostedOpenAIModel(
                base_url=srv.base_url,
                api_key="sk-test",
                model_name="gemini-3.8-flash",
                profile="gemini",
                max_retries=0,
                allow_test_host=True,
                ledger_path=ledger_path,
            )
            run_extraction([p1], m, db_path=run_dir / "state.sqlite", run_dir=run_dir, run_id="r_429", budget_usd=1.0)

        month_rows = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        # Probe + 429
        rejected_month = [r for r in month_rows if r["outcome"].startswith("http_4")]
        self.assertGreaterEqual(len(rejected_month), 1)
        for r in rejected_month:
            self.assertEqual(r["cost_usd"], 0.0)
            self.assertEqual(r["cost_inr"], 0.0)
            self.assertFalse(r["estimated"])

        run_rows = json.loads((run_dir / "calls_usage.json").read_text(encoding="utf-8"))
        rejected_run = [r for r in run_rows if r["outcome"].startswith("http_4")]
        self.assertGreaterEqual(len(rejected_run), 1)
        for r in rejected_run:
            self.assertEqual(r["cost_usd"], 0.0)
            self.assertEqual(r["cost_inr"], 0.0)
            self.assertFalse(r["estimated"])

    def test_half_written_last_line_appends_on_new_line_and_refuses_when_limit_set(self) -> None:
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        tdir = Path(tmp)
        ledger_path = tdir / "corrupt.jsonl"
        now_local = datetime.now().astimezone()
        cur_month = now_local.strftime("%Y-%m")
        good_line = json.dumps(
            {
                "ts": now_local.isoformat(timespec="seconds"),
                "month": cur_month,
                "model": "gemini-3.8-flash",
                "prompt_tokens": 1000,
                "completion_tokens": 500,
                "thinking_tokens": 0,
                "total_tokens": 1500,
                "cost_usd": 0.01,
                "cost_inr": 1.02,
                "estimated": False,
                "outcome": "ok",
            }
        )
        # Half-written last line with NO trailing newline
        ledger_path.write_text(good_line + '\n{"ts": "2026-12-14", "broken', encoding="utf-8")

        # Next append lands on a NEW line and is NOT joined onto the broken line.
        record_hosted_call(
            ledger_path=ledger_path,
            model_name="gemini-3.8-flash",
            prompt_tokens=1000,
            completion_tokens=500,
            thinking_tokens=0,
            estimated=False,
            outcome="ok",
        )
        lines = ledger_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(json.loads(lines[2])["outcome"], "ok")

        # GET /api/spend/month must NOT return 500 despite the corrupt line 2.
        settings = AppSettings(data_dir=tdir / "app_data")
        store = AppStore(settings.data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.close()
        app = create_app(settings=settings)
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)
        alice = _AppClient(app)
        alice.sign_in("alice", "AlicePass123!")
        with patch.dict(os.environ, {"SDS_MONTHLY_LEDGER_PATH": str(ledger_path)}):
            res = alice.request("GET", "/api/spend/month")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["call_count"], 2)

        # While a limit IS set, a bad line refuses calls naming the file and line number.
        with _StubHostedServer([]) as srv, patch.dict(os.environ, {"SDS_MONTHLY_LIMIT_USD": "1.0"}):
            m = HostedOpenAIModel(
                base_url=srv.base_url,
                api_key="sk-test",
                model_name="gemini-3.8-flash",
                profile="gemini",
                allow_test_host=True,
                ledger_path=ledger_path,
            )
            with self.assertRaises(MonthlyLedgerError) as ctx:
                m.generate(
                    [{"role": "user", "content": "hi"}],
                    response_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
                )
            self.assertEqual(srv.requests_received, 0)
            self.assertIn(str(ledger_path), str(ctx.exception))
            self.assertIn("2", str(ctx.exception))


    def test_monthly_cap_uses_corrected_usd_spend(self) -> None:
        from sds_core.runtime.spend.monthly_ledger import (
            check_monthly_limit_before_call,
            read_monthly_spend_summary,
            record_hosted_call,
        )

        with tempfile.TemporaryDirectory() as tmp:
            ledger_path = Path(tmp) / "monthly_spend.jsonl"
            # 120,000 input tokens at $0.75/1M = $0.090 uncorrected, $0.108 corrected (x1.2).
            record_hosted_call(
                ledger_path=ledger_path,
                model_name="gemini-3.8-flash",
                prompt_tokens=120_000,
                completion_tokens=0,
                thinking_tokens=0,
                estimated=False,
                outcome="ok",
            )
            summary = read_monthly_spend_summary(ledger_path, limit_usd=0.10)
            self.assertAlmostEqual(summary["spend_usd"], 0.108, places=6)
            self.assertAlmostEqual(summary["spend_inr"], round(0.108 * 85.0, 4), places=4)
            self.assertAlmostEqual(summary["limit_inr"], round(0.10 * 85.0, 4), places=4)
            with (
                patch.dict(os.environ, {"SDS_MONTHLY_LIMIT_USD": "0.10"}),
                self.assertRaises(BudgetExceededError),
            ):
                    check_monthly_limit_before_call(
                        ledger_path=ledger_path,
                        model_name="gemini-3.8-flash",
                        messages=[{"role": "user", "content": "hi"}],
                    )


if __name__ == "__main__":
    unittest.main()

"""Integration tests for A2A v1.0 JSON-RPC runs sharing AppStore and runs with the web API."""

from __future__ import annotations

import ast
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from app.api import AppSettings, create_app
from app.api.store import AppStore
from sds_core.a2a import A2A_PROTOCOL_VERSION, A2AServer
from sds_core.a2a.cli import _build_cli_parser
from sds_core.runtime.model import FakeModel, HostedOpenAIModel
from sds_core.runtime.store.run_queue import QUEUED_MESSAGE
from tests.agent_replies import AgentModel
from tests.no_reserve import setUpModule, tearDownModule  # noqa: F401


def _write_pdf(path: Path, text: str) -> None:
    """Create a minimal single-page PDF with made-up text."""
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 720, text)
    c.drawString(72, 700, "Made-up filler text so the page reads as a text page without OCR.")
    c.showPage()
    c.save()


def _fake_sds_response(title: str = "Test Solvent Alpha", quote: str = "Test Solvent Alpha") -> str:
    """Deterministic fake model response matching SDS schema for offline tests."""
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {
                "value": title,
                "as_written": title,
                "page": 1,
                "quote": quote,
                "basis": "explicit",
            },
            "manufacturers": [],
            "suppliers": [],
            "languages": [],
            "jurisdiction": {
                "value": "US",
                "as_written": "US",
                "page": 1,
                "quote": "US",
                "basis": "explicit",
            },
            "jurisdiction_source": None,
            "revision_date": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
            "version_number": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
            "numbers": [],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": 1,
            "format_type": "16-section",
            "sections_found": 1,
        }
    )


def _rpc_post(
    base_url: str,
    method: str,
    params: dict[str, Any],
    *,
    token: str | None = None,
    req_id: int = 1,
) -> tuple[int, dict[str, Any]]:
    """Plain HTTP/JSON-RPC 2.0 POST using stdlib urllib.request (not sds_core.a2a.client)."""
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params,
        }
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "A2A-Version": A2A_PROTOCOL_VERSION,
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{base_url}/", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return int(exc.code), json.loads(raw) if raw else {}


def _send_message_params(files: list[str], **extra_data: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"files": files, **extra_data}
    return {
        "message": {
            "messageId": "msg-1",
            "role": "ROLE_USER",
            "parts": [{"data": data}],
        }
    }


class TestA2AAppIntegration(unittest.TestCase):
    """Verify A2A v1.0 JSON-RPC integration with AppStore, auth, caps, and cancel."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.input_dir = self.root / "inputs"
        self.data_dir = self.root / "app_data"
        self.input_dir.mkdir()
        self.data_dir.mkdir()
        _write_pdf(self.input_dir / "sample_sds.pdf", "Test Solvent Alpha US CAS 123-45-6 Signal word: Warning")
        self.token = "test-a2a-secret-token"
        with AppStore(self.data_dir / "app.sqlite") as store:
            store.set_password("owner", "correct-horse-battery")
        self.settings = AppSettings(
            port=8000,
            data_dir=self.data_dir,
        )
        self.app = create_app(
            self.settings, model_factory=lambda: AgentModel(replies=[_fake_sds_response()])
        )
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8000")
        self.client.__enter__()
        resp = self.client.post(
            "/api/session",
            json={"password": "correct-horse-battery"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def _start_a2a(self, model_factory: Any = None) -> A2AServer:
        factory = model_factory or (lambda: AgentModel(replies=[_fake_sds_response()]))
        server = A2AServer(
            host="127.0.0.1",
            port=0,
            input_dir=self.input_dir,
            data_dir=self.data_dir,
            token=self.token,
            model_factory=factory,
        )
        server.start()
        self.addCleanup(server.stop)
        return server

    def test_plain_http_jsonrpc_run_appears_in_app_runs_and_results(self) -> None:
        server = self._start_a2a()
        status_code, payload = _rpc_post(
            server.base_url,
            "SendMessage",
            _send_message_params(["sample_sds.pdf"]),
            token=self.token,
        )
        self.assertEqual(status_code, 200, payload)
        self.assertNotIn("error", payload)
        task = payload["result"]["task"]
        task_id = task["id"]
        run_id = task["metadata"]["run_id"]

        deadline = time.monotonic() + 15.0
        final_task: dict[str, Any] = task
        while time.monotonic() < deadline:
            sc, get_payload = _rpc_post(
                server.base_url,
                "GetTask",
                {"id": task_id},
                token=self.token,
                req_id=2,
            )
            self.assertEqual(sc, 200, get_payload)
            final_task = get_payload["result"]
            if final_task["status"]["state"] == "TASK_STATE_COMPLETED":
                break
            time.sleep(0.05)
        self.assertEqual(final_task["status"]["state"], "TASK_STATE_COMPLETED", final_task)

        runs_resp = self.client.get("/api/runs")
        self.assertEqual(runs_resp.status_code, 200, runs_resp.text)
        runs = runs_resp.json()["runs"]
        matched = [r for r in runs if r["run_id"] == run_id]
        self.assertEqual(len(matched), 1, runs)
        self.assertEqual(matched[0]["status"], "finished")

        results_resp = self.client.get(f"/api/runs/{run_id}/results")
        self.assertEqual(results_resp.status_code, 200, results_resp.text)
        rows = results_resp.json()["rows"]
        self.assertEqual(len(rows), 1, results_resp.json())
        self.assertEqual(rows[0]["file_name"], "sample_sds.pdf")

    def test_unauthenticated_a2a_call_refused_401(self) -> None:
        server = self._start_a2a()
        sc_no_token, _ = _rpc_post(
            server.base_url,
            "SendMessage",
            _send_message_params(["sample_sds.pdf"]),
            token=None,
        )
        self.assertEqual(sc_no_token, 401)

        sc_bad_token, _ = _rpc_post(
            server.base_url,
            "SendMessage",
            _send_message_params(["sample_sds.pdf"]),
            token="wrong-token",
        )
        self.assertEqual(sc_bad_token, 401)

    def test_hosted_model_without_confirm_refused(self) -> None:
        def _hosted_factory() -> HostedOpenAIModel:
            return HostedOpenAIModel(
                model_name="gpt-4.1-mini",
                api_key="sk-fake-offline-key",
                base_url="https://api.example.invalid/v1",
            )

        server = self._start_a2a(model_factory=_hosted_factory)
        sc, payload = _rpc_post(
            server.base_url,
            "SendMessage",
            _send_message_params(["sample_sds.pdf"], budget_usd=1.0),
            token=self.token,
        )
        self.assertEqual(sc, 200)
        self.assertIn("error", payload)
        self.assertIn("confirm", payload["error"]["message"].lower())

        # Library construction with runs_dir only (no data_dir) also enforces hosted confirm=true.
        runs_only_dir = self.root / "runs_only"
        runs_only_server = A2AServer(
            host="127.0.0.1",
            port=0,
            input_dir=self.input_dir,
            runs_dir=runs_only_dir,
            token=self.token,
            model_factory=_hosted_factory,
        )
        runs_only_server.start()
        self.addCleanup(runs_only_server.stop)
        sc2, payload2 = _rpc_post(
            runs_only_server.base_url,
            "SendMessage",
            _send_message_params(["sample_sds.pdf"], budget_usd=1.0),
            token=self.token,
        )
        self.assertEqual(sc2, 200)
        self.assertIn("error", payload2)
        self.assertIn("confirm", payload2["error"]["message"].lower())

    def test_over_budget_refused_and_cannot_spend_past_cap(self) -> None:
        server = self._start_a2a()
        sc_zero, payload_zero = _rpc_post(
            server.base_url,
            "SendMessage",
            _send_message_params(["sample_sds.pdf"], budget_usd=0),
            token=self.token,
        )
        self.assertEqual(sc_zero, 200)
        self.assertIn("error", payload_zero)

        def _priced_fake_factory() -> FakeModel:
            model = AgentModel(replies=[_fake_sds_response()], model_name="gemini-3.8-flash")
            model.ledger_path = self.root / "monthly_ledger.jsonl"
            return model

        server_priced = self._start_a2a(model_factory=_priced_fake_factory)
        sc_ok, payload_ok = _rpc_post(
            server_priced.base_url,
            "SendMessage",
            _send_message_params(["sample_sds.pdf"], budget_usd=1e-9),
            token=self.token,
            req_id=2,
        )
        self.assertEqual(sc_ok, 200, payload_ok)
        task_id = payload_ok["result"]["task"]["id"]
        run_id = payload_ok["result"]["task"]["metadata"]["run_id"]

        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            _, gp = _rpc_post(server_priced.base_url, "GetTask", {"id": task_id}, token=self.token, req_id=3)
            if gp["result"]["status"]["state"] in ("TASK_STATE_COMPLETED", "TASK_STATE_FAILED", "TASK_STATE_CANCELED"):
                break
            time.sleep(0.05)

        runs_resp = self.client.get("/api/runs")
        matched = [r for r in runs_resp.json()["runs"] if r["run_id"] == run_id]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["status"], "stopped")

    def test_monthly_limit_respected(self) -> None:
        ledger_path = self.root / "monthly_ledger.jsonl"
        now_month = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        ledger_path.write_text(
            json.dumps({"ts": now_month, "model": "gemini-3.8-flash", "cost_usd": 5.0, "cost_inr": 425.0}) + "\n",
            encoding="utf-8",
        )

        def _priced_fake_factory() -> FakeModel:
            model = AgentModel(replies=[_fake_sds_response()], model_name="gemini-3.8-flash")
            model.ledger_path = ledger_path
            return model

        server = self._start_a2a(model_factory=_priced_fake_factory)
        with patch.dict(os.environ, {"SDS_MONTHLY_LIMIT_USD": "1.0"}):
            sc, payload = _rpc_post(
                server.base_url,
                "SendMessage",
                _send_message_params(["sample_sds.pdf"]),
                token=self.token,
            )
        self.assertEqual(sc, 200)
        self.assertIn("error", payload)

    def test_hostile_filename_refused(self) -> None:
        server = self._start_a2a()
        for bad_name in ("../secret.pdf", "sub/sample_sds.pdf", "not_a_pdf.txt"):
            sc, payload = _rpc_post(
                server.base_url,
                "SendMessage",
                _send_message_params([bad_name]),
                token=self.token,
            )
            self.assertEqual(sc, 200, bad_name)
            self.assertIn("error", payload, f"Expected error for {bad_name}")

    def test_cancel_stops_run_and_updates_app_runs(self) -> None:
        _write_pdf(self.input_dir / "sample_sds_2.pdf", "Test Solvent Beta US CAS 234-56-7 Signal word: Danger")
        entered = threading.Event()
        release = threading.Event()

        class WaitingFakeModel(AgentModel):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                self._calls = 0

            def generate(self, messages: Any, **kwargs: Any) -> Any:
                self._calls += 1
                if self._calls == 1:
                    entered.set()
                    release.wait(timeout=10.0)
                return super().generate(messages, **kwargs)

        server = self._start_a2a(
            model_factory=lambda: WaitingFakeModel(
                replies=[_fake_sds_response(), _fake_sds_response("Test Solvent Beta", "Test Solvent Beta")]
            )
        )
        sc, payload = _rpc_post(
            server.base_url,
            "SendMessage",
            _send_message_params(["sample_sds.pdf", "sample_sds_2.pdf"]),
            token=self.token,
        )
        self.assertEqual(sc, 200, payload)
        task_id = payload["result"]["task"]["id"]
        run_id = payload["result"]["task"]["metadata"]["run_id"]
        self.assertTrue(entered.wait(timeout=15.0), "Model was never called")

        threading.Timer(0.2, release.set).start()
        sc_cancel, cancel_payload = _rpc_post(
            server.base_url,
            "CancelTask",
            {"id": task_id},
            token=self.token,
            req_id=2,
        )
        self.assertEqual(sc_cancel, 200, cancel_payload)
        self.assertEqual(cancel_payload["result"]["status"]["state"], "TASK_STATE_CANCELED")

        runs_resp = self.client.get("/api/runs")
        matched = [r for r in runs_resp.json()["runs"] if r["run_id"] == run_id]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["status"], "stopped")

    def test_default_start_uses_app_data_dir_and_one_run_lock(self) -> None:
        args = _build_cli_parser().parse_args(["--input-dir", str(self.input_dir), "--model", "local"])
        self.assertIsNone(args.data_dir)
        self.assertIsNone(args.runs_dir)

        with patch("sds_core.a2a.app.load_app_settings", return_value=self.settings):
            default_server = A2AServer(
                host="127.0.0.1",
                port=0,
                input_dir=self.input_dir,
                token=self.token,
                model_factory=lambda: AgentModel(replies=[_fake_sds_response()]),
            )
        self.assertEqual(default_server.data_dir, self.data_dir)
        self.assertEqual(default_server.runs_dir, self.data_dir / "runs")
        self.assertIsNotNone(default_server.app_store)
        default_server.start()
        self.addCleanup(default_server.stop)

        # While an A2A run is reading, an app run is accepted and waits for it.
        entered = threading.Event()
        release = threading.Event()

        class BlockingFakeModel(AgentModel):
            def generate(self, messages: Any, **kwargs: Any) -> Any:
                entered.set()
                release.wait(timeout=5.0)
                return super().generate(messages, **kwargs)

        default_server.model_factory = lambda: BlockingFakeModel(replies=[_fake_sds_response()])
        sc, payload = _rpc_post(
            default_server.base_url,
            "SendMessage",
            _send_message_params(["sample_sds.pdf"]),
            token=self.token,
        )
        self.assertEqual(sc, 200, payload)
        task_id = payload["result"]["task"]["id"]
        self.assertTrue(entered.wait(timeout=10.0))

        try:
            batch_resp = self.client.post("/api/batches")
            self.assertIn(batch_resp.status_code, (200, 201))
            batch_id = batch_resp.json()["batch_id"]
            with (self.input_dir / "sample_sds.pdf").open("rb") as fh:
                up_resp = self.client.post(
                    f"/api/batches/{batch_id}/files",
                    files={"files": ("sample_sds.pdf", fh, "application/pdf")},
                )
            self.assertIn(up_resp.status_code, (200, 201))
            queued = self.client.post(
                f"/api/batches/{batch_id}/run",
                json={"confirm": True},
            )
            self.assertEqual(queued.status_code, 202, queued.text)
            run_url = f"/api/runs/{queued.json()['run_id']}"
            self.assertEqual(self.client.get(run_url).json()["message"], QUEUED_MESSAGE)
            self.assertEqual(self.client.post(f"{run_url}/stop").status_code, 200)
            deadline = time.monotonic() + 30.0
            while self.client.get(run_url).json()["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(self.client.get(run_url).json()["status"], "stopped")
        finally:
            release.set()
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                _, gp = _rpc_post(default_server.base_url, "GetTask", {"id": task_id}, token=self.token, req_id=9)
                if gp["result"]["status"]["state"] in ("TASK_STATE_COMPLETED", "TASK_STATE_FAILED"):
                    break
                time.sleep(0.05)

    def test_model_factory_raising_and_lower_monthly_limit_precheck(self) -> None:
        def _broken_factory() -> Any:
            raise RuntimeError("broken model config")

        srv = A2AServer(
            host="127.0.0.1",
            port=0,
            input_dir=self.input_dir,
            data_dir=self.data_dir,
            token=self.token,
            model_factory=_broken_factory,
        )
        srv.start()
        try:
            sc, payload = _rpc_post(
                srv.base_url,
                "SendMessage",
                _send_message_params(["sample_sds.pdf"]),
                token=self.token,
            )
            self.assertEqual(sc, 200)
            self.assertIn("error", payload)
            self.assertNotIn("result", payload)
            assert srv.app_store is not None
            self.assertEqual(srv.app_store.list_runs("owner"), [])
        finally:
            srv.stop()

        # Both stored and env monthly limits set -> lower limit applies
        ledger_path = self.data_dir / "monthly_spend.jsonl"
        now_month = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        ledger_path.write_text(
            json.dumps({"ts": now_month, "model": "gemini-3.8-flash", "cost_usd": 1.5, "cost_inr": 127.5}) + "\n",
            encoding="utf-8",
        )
        fake = AgentModel(replies=[_fake_sds_response()], model_name="gemini-3.8-flash")
        fake.ledger_path = ledger_path
        srv2 = A2AServer(
            host="127.0.0.1",
            port=0,
            input_dir=self.input_dir,
            data_dir=self.data_dir,
            token=self.token,
            model_factory=lambda: fake,
        )
        srv2.start()
        try:
            # Stored = 10.0, env = 1.0 -> lower (1.0) applies and rejects 1.5 spent
            assert srv2.app_store is not None
            srv2.app_store.set_app_preferences(model_profile=None, default_run_budget_usd=None, monthly_limit_usd=10.0)
            old_env = os.environ.get("SDS_MONTHLY_LIMIT_USD")
            os.environ["SDS_MONTHLY_LIMIT_USD"] = "1.0"
            try:
                sc, payload = _rpc_post(
                    srv2.base_url,
                    "SendMessage",
                    _send_message_params(["sample_sds.pdf"]),
                    token=self.token,
                )
                self.assertEqual(sc, 200, payload)
                self.assertIn("error", payload)
            finally:
                if old_env is None:
                    os.environ.pop("SDS_MONTHLY_LIMIT_USD", None)
                else:
                    os.environ["SDS_MONTHLY_LIMIT_USD"] = old_env
        finally:
            srv2.stop()

    def test_a2a_http_content_type_host_and_origin_checks_in_insecure_localhost(self) -> None:
        srv = A2AServer(
            host="127.0.0.1",
            port=0,
            input_dir=self.input_dir,
            data_dir=self.data_dir,
            insecure_localhost=True,
            model_factory=lambda: AgentModel(replies=[_fake_sds_response()]),
        )
        srv.start()
        try:
            rpc_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ListTasks", "params": {}}).encode("utf-8")

            # 1. Wrong Content-Type -> 415
            req_ct = urllib.request.Request(
                f"{srv.base_url}/rpc",
                data=rpc_body,
                headers={"Content-Type": "text/plain"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_ct:
                urllib.request.urlopen(req_ct, timeout=5)
            self.assertEqual(ctx_ct.exception.code, 415)

            # 2. Foreign Origin -> 403
            req_org = urllib.request.Request(
                f"{srv.base_url}/rpc",
                data=rpc_body,
                headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_org:
                urllib.request.urlopen(req_org, timeout=5)
            self.assertEqual(ctx_org.exception.code, 403)

            # 3. Wrong Host -> 400
            req_host = urllib.request.Request(
                f"{srv.base_url}/rpc",
                data=rpc_body,
                headers={"Content-Type": "application/json", "Host": f"evil.example:{srv.port}"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_host:
                urllib.request.urlopen(req_host, timeout=5)
            self.assertEqual(ctx_host.exception.code, 400)

            # 4. Normal local call without Origin -> 200
            req_ok = urllib.request.Request(
                f"{srv.base_url}/rpc",
                data=rpc_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_ok, timeout=5) as resp_ok:
                self.assertEqual(resp_ok.status, 200)
        finally:
            srv.stop()

    def test_a2a_rejects_invalid_and_app_run_ids_and_hides_app_runs(self) -> None:
        server = self._start_a2a()
        # Create an ordinary app run in the shared runs_dir (not an A2A task).
        b_resp = self.client.post("/api/batches")
        self.assertEqual(b_resp.status_code, 201)
        batch_id = b_resp.json()["batch_id"]
        pdf_bytes = (self.input_dir / "sample_sds.pdf").read_bytes()
        up_resp = self.client.post(
            f"/api/batches/{batch_id}/files",
            files=[("files", ("sample_sds.pdf", pdf_bytes, "application/pdf"))],
        )
        self.assertEqual(up_resp.status_code, 201)
        run_resp = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True, "no_cap": True})
        self.assertEqual(run_resp.status_code, 202)
        app_run_id = run_resp.json()["run_id"]

        for bad_id in ("../etc/passwd", "run_fake_123", app_run_id):
            for method in ("GetTask", "CancelTask"):
                sc, payload = _rpc_post(server.base_url, method, {"id": bad_id}, token=self.token)
                self.assertEqual(sc, 200)
                self.assertIn("error", payload)
                self.assertEqual(payload["error"]["code"], -32602)

        sc_list, list_payload = _rpc_post(server.base_url, "ListTasks", {}, token=self.token)
        self.assertEqual(sc_list, 200)
        listed_run_ids = [
            (t.get("metadata") or {}).get("run_id") for t in list_payload["result"]["tasks"]
        ]
        self.assertNotIn(app_run_id, listed_run_ids)

        # Foreign valid-format task id returns task not found (-32001).
        sc_nf, nf_payload = _rpc_post(
            server.base_url, "GetTask", {"id": "task_0123456789ab"}, token=self.token
        )
        self.assertEqual(sc_nf, 200)
        self.assertEqual(nf_payload["error"]["code"], -32001)


class TestLayering(unittest.TestCase):
    def test_sds_core_never_imports_app(self) -> None:
        core_root = Path(__file__).resolve().parent.parent / "sds_core"
        offenders: list[str] = []
        for py_path in sorted(core_root.rglob("*.py")):
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "app" or alias.name.startswith("app."):
                            offenders.append(f"{py_path.relative_to(core_root.parent)}:{node.lineno}:{alias.name}")
                elif (
                    isinstance(node, ast.ImportFrom)
                    and node.level == 0
                    and node.module
                    and (node.module == "app" or node.module.startswith("app."))
                ):
                    offenders.append(f"{py_path.relative_to(core_root.parent)}:{node.lineno}:{node.module}")
        self.assertEqual(offenders, [])

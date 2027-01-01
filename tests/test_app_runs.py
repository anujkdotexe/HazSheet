"""Tests for background extraction runs, stop, resume, retry-failed, restart recovery, and CLI parity."""

from __future__ import annotations

import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

import anyio
import httpx
import openpyxl
from reportlab.pdfgen import canvas

from app.api import AppSettings, create_app
from app.api.store import AppStore
from sds_core.runtime.model import FakeModel, ModelResponse
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.store.run_queue import QUEUED_MESSAGE
from tests.agent_replies import AgentModel


def _make_settings(data_dir: Path, **overrides: object) -> AppSettings:
    defaults: dict[str, object] = {
        "port": 8000,
        "data_dir": data_dir,
        "session_idle_minutes": 30,
        "failed_signin_limit": 5,
        "failed_signin_wait_seconds": 60,
        "min_password_length": 8,
    }
    defaults.update(overrides)
    return AppSettings(**defaults)  # type: ignore[arg-type]


class _AppClient:
    """Thin synchronous wrapper around httpx.AsyncClient + ASGITransport."""

    def __init__(self, app: object, *, base_url: str = "http://127.0.0.1:8000") -> None:
        self._app = app
        self._base_url = base_url
        self._cookies: dict[str, str] = {}

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, object] | None = None,
        files: list[tuple[str, tuple[str, bytes, str]]] | dict[str, tuple[str, bytes, str]] | None = None,
    ) -> httpx.Response:
        async def _send() -> httpx.Response:
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url=self._base_url,
                cookies=self._cookies,
            ) as client:
                resp = await client.request(method, path, json=json_body, files=files)
                for k, v in resp.cookies.items():
                    self._cookies[k] = v
                return resp

        return anyio.run(_send)

    def sign_in(self, user_id: str, password: str) -> None:
        resp = self.request("POST", "/api/session", json_body={"user_id": user_id, "password": password})
        if resp.status_code != 200:
            raise AssertionError(f"Sign-in failed for {user_id}: {resp.status_code} {resp.text}")


def _make_sds_pdf(product_name: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 740, "SAFETY DATA SHEET")
    c.drawString(72, 720, "Section 1: Identification")
    c.drawString(72, 700, f"Product name: {product_name}")
    c.drawString(72, 680, "Supplier: Example Chem Ltd")
    c.drawString(72, 660, "Revision date: 2026-01-15")
    c.drawString(72, 640, "English")
    c.drawString(72, 620, "Section 15: Regulatory information")
    c.drawString(72, 600, "OSHA 29 CFR 1910.1200 (United States)")
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_xlsx_bytes(names: list[str]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["File Name"])
    for name in names:
        ws.append([name])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _valid_reply_json(title: str, quote: str) -> str:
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
                {
                    "value": "English",
                    "as_written": "English",
                    "page": 1,
                    "quote": "English",
                    "basis": "explicit",
                }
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
            "version_number": {
                "value": None,
                "as_written": None,
                "page": None,
                "quote": None,
                "basis": "explicit",
            },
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


def _first_of_two(reply: str) -> str:
    """The reply for a two-page file that holds two sheets: this one is page 1, the other page 2."""
    action = json.loads(reply)
    action.update(this_sds={"page_from": 1, "page_to": 1},
                  other_sds=[{"page_from": 2, "page_to": 2}])
    return json.dumps(action)


class _ControlledFakeModel(AgentModel):
    """FakeModel variant with call counting, optional blocking hook, and optional check/call failure."""

    def __init__(
        self,
        replies: list[str],
        *,
        model_name: str = "fake-sds-model",
        on_call: Any = None,
        fail_check: Exception | None = None,
        fail_call: Exception | None = None,
    ) -> None:
        super().__init__(replies=replies, model_name=model_name)
        self.call_count = 0
        self.on_call = on_call
        self.fail_check = fail_check
        self.fail_call = fail_call

    def check_ready(self, **_kwargs: Any) -> None:
        if self.fail_check is not None:
            raise self.fail_check

    def generate(self, messages: list[dict[str, Any]], **_kwargs: Any) -> ModelResponse:
        self.call_count += 1
        if self.on_call is not None:
            self.on_call(self.call_count, messages)
        if self.fail_call is not None:
            raise self.fail_call
        return super().generate(messages)


def _wait_until_run_settled(client: _AppClient, run_id: str, *, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.request("GET", f"/api/runs/{run_id}")
        if resp.status_code != 200:
            raise AssertionError(f"GET /api/runs/{run_id} returned {resp.status_code}: {resp.text}")
        data = resp.json()
        if data["status"] != "running":
            return data
        time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not settle within {timeout}s")


class TestAppRuns(unittest.TestCase):
    def _setup_app(
        self,
        *,
        model_factory: Any = None,
        **settings_overrides: object,
    ) -> tuple[Path, Any, _AppClient, _AppClient]:
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        data_dir = Path(tmp) / "app_data"
        settings = _make_settings(data_dir, **settings_overrides)
        store = AppStore(settings.data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.set_password("bob", "BobPass12345!")
        store.close()
        app = create_app(settings=settings, model_factory=model_factory)
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)
        alice = _AppClient(app)
        bob = _AppClient(app)
        alice.sign_in("alice", "AlicePass123!")
        bob.sign_in("bob", "BobPass12345!")
        return data_dir, app, alice, bob

    def test_add_batch_files_partial_insert_rolls_back(self) -> None:
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        store = AppStore(Path(tmp) / "app.sqlite")
        self.addCleanup(store.close)
        batch_id = store.create_batch("alice")["batch_id"]
        records = [
            {"file_id": "dup_id", "name": "a.pdf", "size_bytes": 10, "sha256": "h1"},
            {"file_id": "dup_id", "name": "b.pdf", "size_bytes": 10, "sha256": "h2"},
        ]
        with self.assertRaises(sqlite3.IntegrityError):
            store.add_batch_files(batch_id, "alice", records)
        batch = store.get_batch(batch_id, "alice")
        self.assertIsNotNone(batch)
        self.assertEqual(batch["files"], [])

    def test_start_run_refusals_confirm_empty_owner_and_missing_model_config(self) -> None:
        def _missing_key_factory() -> FakeModel:
            raise ValueError("Gemini_API_Key is not set")

        data_dir, _, alice, bob = self._setup_app(model_factory=_missing_key_factory)
        empty_batch = alice.request("POST", "/api/batches").json()["batch_id"]

        # Missing confirm -> 400.
        r_no_confirm = alice.request("POST", f"/api/batches/{empty_batch}/run", json_body={})
        self.assertEqual(r_no_confirm.status_code, 400)

        # Empty batch -> 400.
        r_empty = alice.request("POST", f"/api/batches/{empty_batch}/run", json_body={"confirm": True})
        self.assertEqual(r_empty.status_code, 400)

        # Add a file, then test other user -> 404, and missing model config -> 400 with no run folder created.
        pdf = _make_sds_pdf("Test Solvent")
        alice.request(
            "POST",
            f"/api/batches/{empty_batch}/files",
            files=[("files", ("test.pdf", pdf, "application/pdf"))],
        )
        r_bob = bob.request("POST", f"/api/batches/{empty_batch}/run", json_body={"confirm": True})
        self.assertEqual(r_bob.status_code, 404)

        r_missing_cfg = alice.request("POST", f"/api/batches/{empty_batch}/run", json_body={"confirm": True})
        self.assertEqual(r_missing_cfg.status_code, 400)
        self.assertNotIn(str(data_dir), r_missing_cfg.text)
        runs_dir = data_dir / "runs"
        self.assertFalse(runs_dir.exists() and any(runs_dir.iterdir()))

    def test_app_records_match_cli_with_and_without_list_and_batch_delete_isolated(self) -> None:
        reply_a = _valid_reply_json("Alpha Solvent", "Product name: Alpha Solvent")
        reply_b = _valid_reply_json("Beta Cleaner", "Product name: Beta Cleaner")

        def _factory() -> _ControlledFakeModel:
            return _ControlledFakeModel(replies=[reply_a, reply_b, reply_a, reply_b])

        _, _, alice, _ = self._setup_app(model_factory=_factory)
        pdf_a = _make_sds_pdf("Alpha Solvent")
        pdf_b = _make_sds_pdf("Beta Cleaner")

        # 1. Without list, including duplicate display names + Windows-invalid/reserved names.
        b1 = alice.request("POST", "/api/batches").json()["batch_id"]
        for name, content in [("same.pdf", pdf_a), ("same.pdf", pdf_b), ("CON.pdf", pdf_a), ("bad<name>.pdf", pdf_b)]:
            self.assertEqual(
                alice.request(
                    "POST",
                    f"/api/batches/{b1}/files",
                    files=[("files", (name, content, "application/pdf"))],
                ).status_code,
                201,
            )

        start1 = alice.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True})
        self.assertEqual(start1.status_code, 202, start1.text)
        run1_id = start1.json()["run_id"]
        # Delete batch right away: the run keeps its own copy and succeeds.
        self.assertEqual(alice.request("DELETE", f"/api/batches/{b1}").status_code, 200)

        run1 = _wait_until_run_settled(alice, run1_id)
        self.assertEqual(run1["status"], "finished")
        recs1 = alice.request("GET", f"/api/runs/{run1_id}/records").json()["records"]
        self.assertEqual(len(recs1), 4)
        self.assertEqual([r["file_name"] for r in recs1], ["same.pdf", "same.pdf", "_CON.pdf", "badname.pdf"])

        # Compare against direct CLI run_extraction on the exact same files.
        with tempfile.TemporaryDirectory() as cli_tmp:
            cli_dir = Path(cli_tmp)
            cli_files: list[Path] = []
            for idx, (fname, content) in enumerate(
                [("same.pdf", pdf_a), ("same.pdf", pdf_b), ("_CON.pdf", pdf_a), ("badname.pdf", pdf_b)]
            ):
                sub = cli_dir / f"f{idx}"
                sub.mkdir()
                p = sub / fname
                p.write_bytes(content)
                cli_files.append(p)
            cli_recs = run_extraction(
                cli_files,
                _factory(),
                db_path=cli_dir / "state.sqlite",
                run_dir=cli_dir / "run",
                run_id="cli_run_1",
            )
            # The app also labels each record with the upload it came from.
            self.assertTrue(all(r.pop("file_id", None) for r in recs1))
            self.assertEqual(recs1, cli_recs)

        # 2. With Excel list (only listed found files run).
        b2 = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b2}/files",
            files=[
                ("files", ("alpha.pdf", pdf_a, "application/pdf")),
                ("files", ("beta.pdf", pdf_b, "application/pdf")),
            ],
        )
        xlsx = _make_xlsx_bytes(["alpha.pdf", "missing.pdf"])
        alice.request(
            "POST",
            f"/api/batches/{b2}/list",
            files={"file": ("list.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        start2 = alice.request("POST", f"/api/batches/{b2}/run", json_body={"confirm": True})
        self.assertEqual(start2.status_code, 202, start2.text)
        run2_id = start2.json()["run_id"]
        run2 = _wait_until_run_settled(alice, run2_id)
        self.assertEqual(run2["status"], "finished")
        recs2 = alice.request("GET", f"/api/runs/{run2_id}/records").json()["records"]
        self.assertEqual([r["file_name"] for r in recs2], ["alpha.pdf"])

    def test_a_second_start_waits_its_turn_and_the_api_stays_responsive(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        reply = _valid_reply_json("Alpha Solvent", "Product name: Alpha Solvent")

        def _on_call(_n: int, _msgs: list[dict[str, Any]]) -> None:
            entered.set()
            release.wait(timeout=10.0)

        def _factory() -> _ControlledFakeModel:
            return _ControlledFakeModel(replies=[reply, reply, reply, reply], on_call=_on_call)

        _, app, alice, bob = self._setup_app(model_factory=_factory)
        pdf1 = _make_sds_pdf("Alpha Solvent")
        pdf2 = _make_sds_pdf("Beta Cleaner")
        b1 = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b1}/files",
            files=[
                ("files", ("f1.pdf", pdf1, "application/pdf")),
                ("files", ("f2.pdf", pdf2, "application/pdf")),
            ],
        )

        token = alice._cookies["sds_session"]

        def _start_once() -> httpx.Response:
            c = _AppClient(app)
            c._cookies["sds_session"] = token
            return c.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True})

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                resps = list(pool.map(lambda _: _start_once(), [1, 2]))
            statuses = sorted(r.status_code for r in resps)
            self.assertEqual(statuses, [202, 202])

            self.assertTrue(entered.wait(timeout=5.0))
            run_ids = [r.json()["run_id"] for r in resps]
            progress = {i: alice.request("GET", f"/api/runs/{i}").json() for i in run_ids}
            run_id = next(i for i in run_ids if not progress[i]["message"])
            queued_id = next(i for i in run_ids if i != run_id)
            self.assertEqual(progress[queued_id]["status"], "running")
            self.assertEqual(progress[queued_id]["message"], QUEUED_MESSAGE)
            self.assertEqual({f["status"] for f in progress[queued_id]["files"]}, {"waiting"})
            # API stays responsive while run is working, and Bob gets 404.
            self.assertEqual(alice.request("GET", "/api/health").status_code, 200)
            prog_resp = alice.request("GET", f"/api/runs/{run_id}")
            self.assertEqual(prog_resp.status_code, 200, prog_resp.text)
            prog = prog_resp.json()
            self.assertEqual(prog["status"], "running")
            file_states = [f["status"] for f in prog["files"]]
            self.assertIn("running", file_states)
            self.assertIn("waiting", file_states)

            self.assertEqual(bob.request("GET", f"/api/runs/{run_id}").status_code, 404)
            self.assertEqual(bob.request("POST", f"/api/runs/{run_id}/stop").status_code, 404)
            self.assertEqual(bob.request("POST", f"/api/runs/{run_id}/resume", json_body={"confirm": True}).status_code, 404)
        finally:
            release.set()

        settled = _wait_until_run_settled(alice, run_id)
        self.assertEqual(settled["status"], "finished")
        queued = _wait_until_run_settled(alice, queued_id)
        self.assertEqual((queued["status"], queued["message"]), ("finished", "Run completed."))

    def test_real_stop_mid_run_then_resume_counts_model_calls_and_blocks_setting_change(self) -> None:
        models_used: list[_ControlledFakeModel] = []
        file1_entered = threading.Event()
        allow_file1_finish = threading.Event()
        current_model_name = "fake-model-v1"
        reply = _valid_reply_json("Alpha Solvent", "Product name: Alpha Solvent")

        def _on_call(call_num: int, _msgs: list[dict[str, Any]]) -> None:
            if call_num == 1 and not allow_file1_finish.is_set():
                file1_entered.set()
                allow_file1_finish.wait(timeout=10.0)

        def _factory() -> _ControlledFakeModel:
            m = _ControlledFakeModel(
                replies=[reply, reply, reply, reply, reply, reply],
                model_name=current_model_name,
                on_call=_on_call,
            )
            models_used.append(m)
            return m

        _, _, alice, _ = self._setup_app(model_factory=_factory)
        b1 = alice.request("POST", "/api/batches").json()["batch_id"]
        for idx in range(3):
            alice.request(
                "POST",
                f"/api/batches/{b1}/files",
                files=[("files", (f"doc{idx + 1}.pdf", _make_sds_pdf(f"Product {idx + 1}"), "application/pdf"))],
            )

        run_id = alice.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True}).json()["run_id"]
        self.assertTrue(file1_entered.wait(timeout=5.0))
        stop_resp = alice.request("POST", f"/api/runs/{run_id}/stop")
        self.assertEqual(stop_resp.status_code, 200)
        allow_file1_finish.set()

        stopped = _wait_until_run_settled(alice, run_id)
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual(stopped["files_to_send"], 2)
        self.assertEqual(stopped["files"][0]["status"], "finished")
        self.assertEqual(stopped["files"][1]["status"], "not_done")
        self.assertEqual(stopped["files"][2]["status"], "not_done")
        calls_before_resume = models_used[0].call_count

        # Resume without confirm -> 400.
        self.assertEqual(alice.request("POST", f"/api/runs/{run_id}/resume", json_body={}).status_code, 400)

        # Changed model name -> refused (409) without running.
        current_model_name = "fake-model-v2"
        changed_resp = alice.request("POST", f"/api/runs/{run_id}/resume", json_body={"confirm": True})
        self.assertEqual(changed_resp.status_code, 409)

        # Restore model name -> resume sends only remaining 2 files (never repeats file 1).
        current_model_name = "fake-model-v1"
        resumed = alice.request("POST", f"/api/runs/{run_id}/resume", json_body={"confirm": True})
        self.assertEqual(resumed.status_code, 202, resumed.text)
        self.assertEqual(resumed.json()["files_to_send"], 2)

        finished = _wait_until_run_settled(alice, run_id)
        self.assertEqual(finished["status"], "finished")
        self.assertEqual(models_used[-1].call_count, 2 * calls_before_resume)

    def test_server_restart_marks_running_interrupted_and_resume_does_not_repeat(self) -> None:
        reply = _valid_reply_json("Alpha Solvent", "Product name: Alpha Solvent")
        models_used: list[_ControlledFakeModel] = []

        def _factory() -> _ControlledFakeModel:
            m = _ControlledFakeModel(replies=[reply, reply, reply], model_name="fake-sds-model")
            models_used.append(m)
            return m

        data_dir, app1, alice1, _ = self._setup_app(model_factory=_factory)
        b1 = alice1.request("POST", "/api/batches").json()["batch_id"]
        pdf1 = _make_sds_pdf("Alpha Solvent")
        pdf2 = _make_sds_pdf("Beta Cleaner")
        alice1.request(
            "POST",
            f"/api/batches/{b1}/files",
            files=[
                ("files", ("f1.pdf", pdf1, "application/pdf")),
                ("files", ("f2.pdf", pdf2, "application/pdf")),
            ],
        )
        run_id = alice1.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_until_run_settled(alice1, run_id)

        # Simulate a server crash mid-run: delete f2 from state.sqlite extractions and mark app_runs 'running'.
        run_state_db = data_dir / "runs" / run_id / "state.sqlite"
        conn1 = sqlite3.connect(str(run_state_db))
        try:
            conn1.execute("DELETE FROM extractions WHERE file_name = 'f2.pdf'")
            conn1.commit()
        finally:
            conn1.close()
        conn2 = sqlite3.connect(str(data_dir / "app.sqlite"))
        try:
            conn2.execute("UPDATE app_runs SET status = 'running' WHERE run_id = ?", (run_id,))
            conn2.commit()
        finally:
            conn2.close()
        app1.state.store.close()

        # Server restart: create_app alone leaves 'running' intact; entering lifespan marks it 'interrupted'.
        app2 = create_app(settings=_make_settings(data_dir), model_factory=_factory)
        self.addCleanup(app2.state.run_manager.join_all)

        async def _verify_restart_under_lifespan() -> None:
            async with app2.router.lifespan_context(app2):
                transport = httpx.ASGITransport(app=app2)
                async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
                    r_login = await client.post(
                        "/api/session",
                        json={"user_id": "alice", "password": "AlicePass123!"},
                    )
                    self.assertEqual(r_login.status_code, 200)
                    r_int = await client.get(f"/api/runs/{run_id}")
                    interrupted = r_int.json()
                    self.assertEqual(interrupted["status"], "interrupted")
                    self.assertEqual(interrupted["files_to_send"], 1)

                    models_used.clear()
                    r_res = await client.post(f"/api/runs/{run_id}/resume", json={"confirm": True})
                    self.assertEqual(r_res.status_code, 202, r_res.text)
                    self.assertEqual(r_res.json()["files_to_send"], 1)

                    deadline = time.monotonic() + 15.0
                    while time.monotonic() < deadline:
                        r_poll = await client.get(f"/api/runs/{run_id}")
                        if r_poll.json()["status"] != "running":
                            self.assertEqual(r_poll.json()["status"], "finished")
                            break
                        await anyio.sleep(0.05)
                    self.assertEqual(models_used[0].call_count, 1)

        anyio.run(_verify_restart_under_lifespan)

    def test_provider_failure_and_retry_failed_without_leaking_secrets(self) -> None:
        fail_next = True
        reply = _valid_reply_json("Alpha Solvent", "Product name: Alpha Solvent")

        def _factory() -> _ControlledFakeModel:
            if fail_next:
                return _ControlledFakeModel(
                    replies=[],
                    fail_check=RuntimeError("Bearer sk-secret-123 at C:\\private\\server\\path"),
                )
            return _ControlledFakeModel(replies=[reply])

        data_dir, _, alice, _ = self._setup_app(model_factory=_factory)
        b1 = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b1}/files",
            files=[("files", ("doc1.pdf", _make_sds_pdf("Alpha Solvent"), "application/pdf"))],
        )

        run_id = alice.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True}).json()["run_id"]
        failed = _wait_until_run_settled(alice, run_id)
        self.assertEqual(failed["status"], "failed")
        self.assertNotIn("sk-secret-123", failed["message"])
        self.assertNotIn(str(data_dir), failed["message"])

        fail_next = False
        retry_resp = alice.request("POST", f"/api/runs/{run_id}/retry-failed", json_body={"confirm": True})
        self.assertEqual(retry_resp.status_code, 202, retry_resp.text)
        self.assertEqual(retry_resp.json()["files_to_send"], 1)
        retried = _wait_until_run_settled(alice, run_id)
        self.assertEqual(retried["status"], "finished")

    def test_worker_uncaught_keyerror_leaves_failed_not_running(self) -> None:
        reply = _valid_reply_json("Alpha Solvent", "Product name: Alpha Solvent")
        _, _, alice, _ = self._setup_app(model_factory=lambda: _ControlledFakeModel(replies=[reply]))
        b1 = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b1}/files",
            files=[("files", ("doc1.pdf", _make_sds_pdf("Alpha Solvent"), "application/pdf"))],
        )

        with patch("app.api.runs.run_extraction", side_effect=KeyError("unexpected_boom")):
            r1 = alice.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True})
            self.assertEqual(r1.status_code, 202)
            settled = _wait_until_run_settled(alice, r1.json()["run_id"])

        self.assertEqual(settled["status"], "failed")
        self.assertNotIn("unexpected_boom", settled["message"])

        # A subsequent run can start without 409.
        r2 = alice.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True})
        self.assertEqual(r2.status_code, 202)
        self.assertEqual(_wait_until_run_settled(alice, r2.json()["run_id"])["status"], "finished")

    def test_multi_sds_file_progress_and_reuse_verification(self) -> None:
        buf = io.BytesIO()
        c = canvas.Canvas(buf)
        for idx, pname in enumerate(["Alpha Multi", "Beta Multi"], 1):
            c.drawString(72, 740, "SAFETY DATA SHEET")
            c.drawString(72, 720, "Section 1: Identification")
            c.drawString(72, 700, f"Product name: {pname}")
            c.drawString(72, 680, "Supplier: Example Chem Ltd")
            c.drawString(72, 660, "Revision date: 2026-01-15")
            c.drawString(72, 640, "English")
            c.drawString(72, 620, "Section 15: Regulatory information")
            c.drawString(72, 600, "OSHA 29 CFR 1910.1200 (United States)")
            c.showPage()
        c.save()
        multi_pdf = buf.getvalue()

        reply_a = _first_of_two(_valid_reply_json("Alpha Multi", "Product name: Alpha Multi"))
        reply_b = _valid_reply_json("Beta Multi", "Product name: Beta Multi")
        model_name = "fake-multi-v1"

        def _factory() -> _ControlledFakeModel:
            return _ControlledFakeModel(replies=[reply_a, reply_b], model_name=model_name)

        _, _, alice, _ = self._setup_app(model_factory=_factory)
        b1 = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b1}/files",
            files=[("files", ("multi.pdf", multi_pdf, "application/pdf"))],
        )

        run_id = alice.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True}).json()["run_id"]
        settled = _wait_until_run_settled(alice, run_id)
        self.assertEqual(settled["status"], "finished")
        self.assertEqual(settled["files"][0]["status"], "finished")
        self.assertEqual(settled["files_to_send"], 0)

        recs = alice.request("GET", f"/api/runs/{run_id}/records").json()["records"]
        self.assertEqual(len(recs), 2)

        # Changing model_name must refuse resume (409) because multi-SDS units were saved!
        model_name = "fake-multi-v2"
        res_resp = alice.request("POST", f"/api/runs/{run_id}/resume", json_body={"confirm": True})
        self.assertEqual(res_resp.status_code, 409)

    def test_file_that_is_not_an_sds_shows_as_done(self) -> None:
        reply = json.dumps({"doc_type": "TDS"})
        _, _, alice, _ = self._setup_app(model_factory=lambda: _ControlledFakeModel(replies=[reply]))
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[("files", ("sheet.pdf", _make_sds_pdf("Delta Filler"), "application/pdf"))],
        )
        start = alice.request("POST", f"/api/batches/{batch_id}/run", json_body={"confirm": True})
        self.assertEqual(start.status_code, 202, start.text)

        run = _wait_until_run_settled(alice, start.json()["run_id"])

        self.assertEqual(run["status"], "finished")
        self.assertEqual(run["files"][0]["status"], "finished")
        self.assertEqual(run["files"][0]["extraction_status"], "Not an SDS")
        self.assertEqual(run["files_to_send"], 0)

    def test_over_limit_unlisted_and_pre_model_failure_progress_and_files_to_send(self) -> None:
        reply = _valid_reply_json("Alpha Solvent", "Product name: Alpha Solvent")
        _, _, alice, _ = self._setup_app(model_factory=lambda: _ControlledFakeModel(replies=[reply]))

        # 2-page PDF (over limit when max_pages=1)
        buf2 = io.BytesIO()
        c2 = canvas.Canvas(buf2)
        c2.drawString(72, 720, "Page 1")
        c2.showPage()
        c2.drawString(72, 720, "Page 2")
        c2.showPage()
        c2.save()
        two_page_pdf = buf2.getvalue()

        # Encrypted PDF (fails before any model call)
        enc_buf = io.BytesIO()
        ce = canvas.Canvas(enc_buf, encrypt="pw")
        ce.drawString(72, 720, "Secret")
        ce.showPage()
        ce.save()
        enc_pdf = enc_buf.getvalue()

        b1 = alice.request("POST", "/api/batches").json()["batch_id"]
        for name, content in [
            ("ok.pdf", _make_sds_pdf("Alpha Solvent")),
            ("over.pdf", two_page_pdf),
            ("locked.pdf", enc_pdf),
            ("unlisted.pdf", _make_sds_pdf("Unlisted Solvent")),
        ]:
            alice.request(
                "POST",
                f"/api/batches/{b1}/files",
                files=[("files", (name, content, "application/pdf"))],
            )
        xlsx = _make_xlsx_bytes(["ok.pdf", "over.pdf", "locked.pdf"])
        alice.request(
            "POST",
            f"/api/batches/{b1}/list",
            files={"file": ("list.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )

        with patch("sds_core.read.pdf_reader.load_max_pages_per_file", return_value=1):
            run_id = alice.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True}).json()["run_id"]
            settled = _wait_until_run_settled(alice, run_id)

        by_name = {f["name"]: f for f in settled["files"]}
        self.assertEqual(by_name["ok.pdf"]["status"], "finished")
        self.assertEqual(by_name["over.pdf"]["status"], "finished")
        self.assertEqual(by_name["over.pdf"]["extraction_status"], "Needs Review")
        self.assertEqual(by_name["locked.pdf"]["status"], "failed")
        self.assertEqual(by_name["unlisted.pdf"]["status"], "skipped")
        self.assertEqual(settled["files_to_send"], 0)

    def test_confirm_requires_strict_json_boolean_true_and_create_app_does_not_interrupt(self) -> None:
        reply = _valid_reply_json("Alpha Solvent", "Product name: Alpha Solvent")
        data_dir, app1, alice, _ = self._setup_app(model_factory=lambda: _ControlledFakeModel(replies=[reply]))
        b1 = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b1}/files",
            files=[("files", ("ok.pdf", _make_sds_pdf("Alpha Solvent"), "application/pdf"))],
        )

        for bad_val in ("yes", 1, "true", 0):
            resp = alice.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": bad_val})
            self.assertEqual(resp.status_code, 422, f"confirm={bad_val!r} returned {resp.status_code}")

        # Calling create_app alone (like a second server failing on a busy port) must NOT interrupt a running run.
        conn = sqlite3.connect(str(data_dir / "app.sqlite"))
        try:
            conn.execute(
                """
                INSERT INTO app_runs (
                    run_id, user_id, batch_id, status, message,
                    model_name, prompt_version, context_size, select_pages, has_list,
                    created_at, updated_at
                )
                VALUES ('live_run', 'alice', ?, 'running', '', 'fake', 'v1', NULL, 1, 0, 'now', 'now')
                """,
                (b1,),
            )
            conn.commit()
        finally:
            conn.close()

        app2 = create_app(settings=_make_settings(data_dir), model_factory=lambda: _ControlledFakeModel(replies=[reply]))
        self.addCleanup(app2.state.store.close)
        self.addCleanup(app2.state.run_manager.join_all)
        live = app1.state.store.get_run("live_run", "alice")
        self.assertIsNotNone(live)
        self.assertEqual(live["status"], "running")

    def test_two_sds_file_stopped_after_first_sds_shows_not_done_and_resumes_second_only(self) -> None:
        buf = io.BytesIO()
        c = canvas.Canvas(buf)
        for pname in ("Alpha Multi", "Beta Multi"):
            c.drawString(72, 740, "SAFETY DATA SHEET")
            c.drawString(72, 720, "Section 1: Identification")
            c.drawString(72, 700, f"Product name: {pname}")
            c.drawString(72, 680, "Supplier: Example Chem Ltd")
            c.drawString(72, 660, "Revision date: 2026-01-15")
            c.drawString(72, 640, "English")
            c.drawString(72, 620, "Section 15: Regulatory information")
            c.drawString(72, 600, "OSHA 29 CFR 1910.1200 (United States)")
            c.showPage()
        c.save()
        multi_pdf = buf.getvalue()

        reply_a = _first_of_two(_valid_reply_json("Alpha Multi", "Product name: Alpha Multi"))
        reply_b = _valid_reply_json("Beta Multi", "Product name: Beta Multi")
        stop_requested = threading.Event()
        models_used: list[_ControlledFakeModel] = []
        run_id_holder: list[str] = []

        _, app, alice, _ = self._setup_app(
            model_factory=lambda: _make_model(),
        )

        def _on_call(call_num: int, _msgs: list[dict[str, Any]]) -> None:
            if call_num == 1 and not stop_requested.is_set() and run_id_holder:
                stop_requested.set()
                # Write STOP from inside the first model call via the real API route.
                c2 = _AppClient(app)
                c2._cookies["sds_session"] = alice._cookies["sds_session"]
                c2.request("POST", f"/api/runs/{run_id_holder[0]}/stop")

        def _make_model() -> _ControlledFakeModel:
            m = _ControlledFakeModel(
                # a resume asks only for the second sheet
                replies=[reply_b] if stop_requested.is_set() else [reply_a, reply_b],
                model_name="fake-multi-stop",
                on_call=_on_call,
            )
            models_used.append(m)
            return m

        b1 = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b1}/files",
            files=[("files", ("multi.pdf", multi_pdf, "application/pdf"))],
        )

        start = alice.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True})
        self.assertEqual(start.status_code, 202)
        run_id = start.json()["run_id"]
        run_id_holder.append(run_id)

        stopped = _wait_until_run_settled(alice, run_id)
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual(stopped["files"][0]["status"], "not_done")
        self.assertEqual(stopped["files_to_send"], 1)
        self.assertEqual(models_used[0].call_count, 1)

        models_used.clear()
        resumed = alice.request("POST", f"/api/runs/{run_id}/resume", json_body={"confirm": True})
        self.assertEqual(resumed.status_code, 202, resumed.text)
        self.assertEqual(resumed.json()["files_to_send"], 1)

        finished = _wait_until_run_settled(alice, run_id)
        self.assertEqual(finished["status"], "finished")
        self.assertEqual(finished["files"][0]["status"], "finished")
        self.assertEqual(finished["files_to_send"], 0)
        self.assertEqual(models_used[0].call_count, 1)
        recs = alice.request("GET", f"/api/runs/{run_id}/records").json()["records"]
        self.assertEqual(len(recs), 2)

    def test_second_server_process_on_same_data_dir_refuses_and_preserves_live_run(self) -> None:
        tmp = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        data_dir = Path(tmp) / "shared_data"
        data_dir.mkdir(parents=True, exist_ok=True)
        store = AppStore(data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.close()

        # Pick two free local ports.
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s1, socket.socket(
            socket.AF_INET, socket.SOCK_STREAM
        ) as s2:
            s1.bind(("127.0.0.1", 0))
            s2.bind(("127.0.0.1", 0))
            port1 = s1.getsockname()[1]
            port2 = s2.getsockname()[1]

        server1_code = (
            "import json, sqlite3, sys, uvicorn\n"
            "from pathlib import Path\n"
            "from app.api import AppSettings, create_app\n"
            f"d = Path({str(data_dir)!r})\n"
            f"app = create_app(AppSettings(port={port1}, data_dir=d))\n"
            "uvicorn.run(app, host='127.0.0.1', port=" + str(port1) + ", log_level='error')\n"
        )
        server2_code = (
            "import uvicorn\n"
            "from pathlib import Path\n"
            "from app.api import AppSettings, create_app\n"
            f"d = Path({str(data_dir)!r})\n"
            f"app = create_app(AppSettings(port={port2}, data_dir=d))\n"
            "uvicorn.run(app, host='127.0.0.1', port=" + str(port2) + ", log_level='error')\n"
        )

        p1 = subprocess.Popen(
            [sys.executable, "-c", server1_code],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            # Wait until server1 is accepting connections on port1.
            deadline = time.monotonic() + 10.0
            ready = False
            while time.monotonic() < deadline:
                try:
                    resp = httpx.get(f"http://127.0.0.1:{port1}/api/health", timeout=0.5)
                    if resp.status_code == 200:
                        ready = True
                        break
                except httpx.HTTPError:
                    time.sleep(0.1)
            self.assertTrue(ready, "Server 1 did not become ready in time")

            # Insert a 'running' run into app.sqlite while server1 is live.
            conn = sqlite3.connect(str(data_dir / "app.sqlite"))
            try:
                conn.execute(
                    """
                    INSERT INTO app_runs (
                        run_id, user_id, batch_id, status, message,
                        model_name, prompt_version, context_size, select_pages, has_list,
                        created_at, updated_at
                    )
                    VALUES ('live_proc_run', 'alice', 'b1', 'running', '', 'fake', 'v1', NULL, 1, 0, 'now', 'now')
                    """
                )
                conn.commit()
            finally:
                conn.close()

            # Second server on the same data_dir (different port) must refuse to start!
            p2 = subprocess.run(
                [sys.executable, "-c", server2_code],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertNotEqual(p2.returncode, 0)
            combined_err = (p2.stdout or "") + (p2.stderr or "")
            self.assertIn("data folder", combined_err.lower())

            # Verify server1's running run was NOT marked interrupted.
            conn_chk = sqlite3.connect(str(data_dir / "app.sqlite"))
            try:
                row = conn_chk.execute("SELECT status FROM app_runs WHERE run_id = 'live_proc_run'").fetchone()
                self.assertEqual(row[0], "running")
            finally:
                conn_chk.close()
        finally:
            p1.terminate()
            p1.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()

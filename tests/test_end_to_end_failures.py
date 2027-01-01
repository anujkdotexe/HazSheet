"""Files and situations that should fail, through the API, with made-up files and stand-in models."""

from __future__ import annotations

import io
import json
import re
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

from reportlab.pdfgen import canvas

from app.api import create_app
from app.api.store import AppStore
from sds_core.reference import load_max_pages_per_file
from sds_core.runtime.models.base import ModelResponse
from tests.agent_replies import submit_reply
from tests.no_reserve import setUpModule, tearDownModule  # noqa: F401
from tests.test_app_runs import (
    _AppClient,
    _ControlledFakeModel,
    _make_settings,
    _wait_until_run_settled,
)
from tests.test_possible_repeats import _make_16_section_sds, _make_pdf, _ready_reply


def _pdf(lines: list[str], *, pages: int = 1, password: str | None = None) -> bytes:
    buf = io.BytesIO()
    doc = canvas.Canvas(buf, encrypt=password)
    for _ in range(pages):
        for number, line in enumerate(lines):
            doc.drawString(72, 740 - 20 * number, line)
        doc.showPage()
    doc.save()
    return buf.getvalue()


_BROKEN = b"%PDF-1.7\nthis is not a real PDF body\n%%EOF\n"
_LOCKED = _pdf(["SAFETY DATA SHEET", "Product name: Locked Cleaner"], password="made-up")
_NOT_SDS = _pdf(["INVOICE 1042", "Bill to: Example Buyer", "Total due: 100.00", "Payment within 30 days"])


def _sds(product: str) -> bytes:
    """A made-up 16-section SDS that a correct reply makes Ready."""
    with tempfile.TemporaryDirectory() as tmp:
        path = _make_pdf(Path(tmp) / "sds.pdf", _make_16_section_sds(product=f"{product} Cleaner"))
        return path.read_bytes()


class _ReadingModel(_ControlledFakeModel):
    """Answers each file from the product name in its text; other text gets a "not an SDS" reply."""

    def generate(self, messages: list[dict[str, Any]], **_kwargs: Any) -> ModelResponse:
        self.call_count += 1
        if self.on_call is not None:
            self.on_call(self.call_count, messages)
        product = re.search(r"Product name: (\w+ Cleaner)", json.dumps(messages))
        if len(messages) <= 2:  # the agent has read no page yet
            read = {"tool": "get_pages", "reason": "start", "pages": [1]}
            return ModelResponse(text=json.dumps(read), model_name=self.model_name, elapsed_seconds=0.0)
        if product:
            text = _ready_reply(product.group(1))
        else:
            reply = json.loads(_ready_reply("No"))
            reply["doc_type"] = "Other"
            text = json.dumps(reply)
        action = json.loads(submit_reply(text))
        if "This matches what was read before" in json.dumps(messages):  # judged from the facts it is given
            action["record"].update(case_type="Repeat", status="Needs Review", review_reason="Repeats an earlier file")
        return ModelResponse(text=json.dumps(action), model_name=self.model_name, elapsed_seconds=0.0)


class EndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.data_dir = Path(tmp) / "app_data"
        self.models: list[_ControlledFakeModel] = []

    def _app(self, *, on_call: Any = None, **overrides: object) -> None:
        def _factory() -> _ControlledFakeModel:
            model = _ReadingModel(replies=[], on_call=on_call)
            self.models.append(model)
            return model

        settings = _make_settings(self.data_dir, **overrides)
        store = AppStore(settings.data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.set_password("bob", "BobPass12345!")
        store.close()
        self.app = create_app(settings=settings, model_factory=_factory)
        self.addCleanup(self.app.state.store.close)
        self.addCleanup(self.app.state.run_manager.join_all)
        self.alice = _AppClient(self.app)
        self.alice.sign_in("alice", "AlicePass123!")
        self.bob = _AppClient(self.app)
        self.bob.sign_in("bob", "BobPass12345!")

    def _upload(self, batch_id: str, name: str, content: bytes, client: _AppClient | None = None) -> Any:
        return (client or self.alice).request(
            "POST", f"/api/batches/{batch_id}/files", files=[("files", (name, content, "application/pdf"))]
        )

    def _batch(self, files: list[tuple[str, bytes]]) -> str:
        batch_id = self.alice.request("POST", "/api/batches").json()["batch_id"]
        for name, content in files:
            response = self._upload(batch_id, name, content)
            self.assertEqual(response.status_code, 201, response.text)
        return batch_id

    def _run(self, batch_id: str) -> tuple[str, dict[str, Any]]:
        started = self.alice.request("POST", f"/api/batches/{batch_id}/run", json_body={"confirm": True})
        self.assertEqual(started.status_code, 202, started.text)
        run_id = started.json()["run_id"]
        return run_id, _wait_until_run_settled(self.alice, run_id, timeout=60.0)

    def _records(self, run_id: str) -> dict[str, dict[str, Any]]:
        records = self.alice.request("GET", f"/api/runs/{run_id}/records").json()["records"]
        return {r["file_name"]: r for r in records}

    def _calls(self) -> int:
        return sum(m.call_count for m in self.models)

    def test_broken_locked_and_not_sds_files_do_not_stop_the_batch_and_are_never_ready(self) -> None:
        self._app()
        batch_id = self._batch(
            [
                ("broken.pdf", _BROKEN),
                ("locked.pdf", _LOCKED),
                ("invoice.pdf", _NOT_SDS),
                ("good.pdf", _sds("Alpha")),
            ]
        )
        precheck = self.alice.request("GET", f"/api/batches/{batch_id}/precheck").json()
        reasons = {f["name"]: f["reason"] for f in precheck["files"]}
        self.assertEqual(reasons["broken.pdf"], "damaged")
        self.assertEqual(reasons["locked.pdf"], "password_protected")
        self.assertEqual(reasons["good.pdf"], "ok")

        run_id, run = self._run(batch_id)

        self.assertEqual(run["status"], "finished", run)
        records = self._records(run_id)
        self.assertEqual(records["good.pdf"]["status"], "Ready", records["good.pdf"].get("review_reasons"))
        for name in ("broken.pdf", "locked.pdf", "invoice.pdf"):
            self.assertIn(name, records, "every listed file keeps a row")
            self.assertNotEqual(records[name]["status"], "Ready", name)
        self.assertEqual(records["invoice.pdf"]["status"], "Not an SDS")

    def test_refused_uploads_leave_nothing_behind(self) -> None:
        self._app(max_file_bytes=5000, max_batch_bytes=8000, max_files_per_batch=2)
        batch_id = self.alice.request("POST", "/api/batches").json()["batch_id"]
        small = _pdf(["SAFETY DATA SHEET"])

        self.assertEqual(self._upload(batch_id, "text.pdf", b"plain text, not a PDF").status_code, 400)
        self.assertEqual(self._upload(batch_id, "empty.pdf", b"").status_code, 400)
        self.assertEqual(self._upload(batch_id, "huge.pdf", small + b" " * 6000).status_code, 413)
        self.assertEqual(self._upload(batch_id, "a.pdf", small + b" " * 3000).status_code, 201)
        self.assertEqual(self._upload(batch_id, "b.pdf", small + b" " * 4000).status_code, 413)
        self.assertEqual(self._upload(batch_id, "c.pdf", small).status_code, 201)
        self.assertEqual(self._upload(batch_id, "d.pdf", small + b" ").status_code, 413)

        names = [f["name"] for f in self.alice.request("GET", f"/api/batches/{batch_id}").json()["files"]]
        self.assertEqual(names, ["a.pdf", "c.pdf"])
        stored = list((self.data_dir / "batches" / batch_id / "files").iterdir())
        self.assertEqual(len(stored), 2, stored)

    def test_file_over_the_page_limit_is_not_sent_and_is_not_ready(self) -> None:
        self._app()
        long_pdf = _pdf(["SAFETY DATA SHEET", "Product name: Long Solvent"], pages=load_max_pages_per_file() + 1)
        batch_id = self._batch([("long.pdf", long_pdf)])
        report = self.alice.request("GET", f"/api/batches/{batch_id}/precheck").json()["files"][0]
        self.assertEqual(report["reason"], "over_page_limit")

        run_id, _ = self._run(batch_id)

        self.assertEqual(self._calls(), 0)
        self.assertNotEqual(self._records(run_id)["long.pdf"]["status"], "Ready")

    def test_the_same_file_twice_is_a_repeat_without_a_second_read(self) -> None:
        self._app()
        pdf = _sds("Alpha")
        batch_id = self._batch([("first.pdf", pdf)])
        self._upload(batch_id, "first.pdf", pdf)  # the same upload again is saved once
        self.assertEqual(len(self.alice.request("GET", f"/api/batches/{batch_id}").json()["files"]), 1)
        self.assertEqual(self._upload(batch_id, "other_name.pdf", pdf).status_code, 201)

        run_id, _ = self._run(batch_id)

        records = self._records(run_id)
        self.assertEqual(self._calls(), 2)  # two agent steps for the one file read
        self.assertEqual(records["first.pdf"]["status"], "Ready")
        self.assertEqual(records["other_name.pdf"]["status"], "Needs Review")

    def test_stopped_run_resumes_without_sending_finished_files_again(self) -> None:
        reached, release = threading.Event(), threading.Event()

        def _block_second(count: int, _messages: list[dict[str, Any]]) -> None:
            if count == 3 and not release.is_set():
                reached.set()
                release.wait(30)

        self._app(on_call=_block_second)
        names = ["one.pdf", "two.pdf", "three.pdf"]
        batch_id = self._batch([(n, _sds(w)) for n, w in zip(names, ["Alpha", "Birch", "Cedar"])])
        run_id = self.alice.request(
            "POST", f"/api/batches/{batch_id}/run", json_body={"confirm": True}
        ).json()["run_id"]
        self.assertTrue(reached.wait(30))
        self.assertTrue(self.alice.request("POST", f"/api/runs/{run_id}/stop").json()["stop_requested"])
        release.set()
        stopped = _wait_until_run_settled(self.alice, run_id, timeout=60.0)
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual(self._calls(), 3)

        resumed = self.alice.request("POST", f"/api/runs/{run_id}/resume", json_body={"confirm": True})
        self.assertEqual(resumed.status_code, 202, resumed.text)
        finished = _wait_until_run_settled(self.alice, run_id, timeout=60.0)

        self.assertEqual(finished["status"], "finished")
        self.assertEqual(self._calls(), 6, "a finished file is not sent again on Resume")
        self.assertEqual(len(self._records(run_id)), 3)

    def test_run_left_running_by_a_crash_is_marked_interrupted_and_resumes(self) -> None:
        self._app()
        batch_id = self._batch([("one.pdf", _sds("Alpha"))])
        run_id, _ = self._run(batch_id)
        store = self.app.state.store
        store.update_run_status(run_id, "running", "")  # what a killed server leaves behind
        store.mark_running_runs_interrupted()  # what the next start does

        self.assertEqual(self.alice.request("GET", f"/api/runs/{run_id}").json()["status"], "interrupted")
        resumed = self.alice.request("POST", f"/api/runs/{run_id}/resume", json_body={"confirm": True})
        self.assertEqual(resumed.status_code, 202, resumed.text)
        self.assertEqual(_wait_until_run_settled(self.alice, run_id, timeout=60.0)["status"], "finished")
        self.assertEqual(self._calls(), 2)

    def test_a_second_user_sees_and_changes_nothing_of_the_first(self) -> None:
        self._app()
        batch_id = self._batch([("one.pdf", _sds("Alpha"))])
        run_id, _ = self._run(batch_id)
        listed = self.alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"]
        record_id = listed[0]["record_id"]

        for method, path, body in (
            ("GET", f"/api/batches/{batch_id}", None),
            ("POST", f"/api/batches/{batch_id}/run", {"confirm": True}),
            ("GET", f"/api/runs/{run_id}", None),
            ("GET", f"/api/runs/{run_id}/records", None),
            ("GET", f"/api/runs/{run_id}/review-records", None),
            ("POST", f"/api/runs/{run_id}/stop", None),
            ("POST", f"/api/runs/{run_id}/resume", {"confirm": True}),
            ("DELETE", f"/api/runs/{run_id}?confirm=true", None),
            ("GET", f"/api/records/{record_id}", None),
        ):
            response = self.bob.request(method, path, json_body=body)
            self.assertEqual(response.status_code, 404, f"{method} {path}: {response.status_code} {response.text}")
        self.assertEqual(self.bob.request("GET", "/api/runs").json()["runs"], [])
        self.assertEqual(self.alice.request("GET", f"/api/runs/{run_id}").status_code, 200)

    def test_run_actions_are_in_the_activity_log_and_progress_is_in_the_run_log(self) -> None:
        self._app()
        batch_id = self._batch([("one.pdf", _sds("Alpha"))])
        run_id, _ = self._run(batch_id)

        entries, _total = self.app.state.store.list_activity(limit=50)
        started = [e for e in entries if e["action"] == "run_started"]
        self.assertEqual([(e["actor"], e["run_id"]) for e in started], [("alice", run_id)])
        log = (self.data_dir / "runs" / run_id / "run.log").read_text(encoding="utf-8")
        self.assertRegex(log, r"(?m)^\d{4}-\d\d-\d\dT\S+ Preflight read file 1/1 in \d+\.\ds$")
        self.assertRegex(log, r"(?m)^\d{4}-\d\d-\d\dT\S+ Done file 1/1 in \d+\.\ds$")


if __name__ == "__main__":
    unittest.main()

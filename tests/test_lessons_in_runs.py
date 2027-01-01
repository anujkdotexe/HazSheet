"""An approved lesson reaches the agent on app runs, reruns and A2A tasks."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from sds_core.a2a import A2AClient, A2AServer
from sds_core.memory import add_lesson, approve_lesson, lesson_store_in
from sds_core.runtime.model import ModelResponse
from tests import test_app_runs as app_runs
from tests.test_a2a import _poll_until_terminal

_LESSON = {
    "situation": {"field": "title", "language": None},
    "what_to_do": "Read the made-up title block before the heading.",
    "example": "Product name: Demo Widget",
    "scope": "any",
    "trace": "made-up",
}


def _approve(data_dir: Path) -> None:
    store = lesson_store_in(data_dir)
    lesson = add_lesson(dict(_LESSON), store_path=store)
    approve_lesson(lesson["id"], by="Made Up Reviewer", store_path=store)


def _system_text(messages: list[dict]) -> str:
    return str(messages[0]["content"])


class LessonsInAppRunsTest(unittest.TestCase):
    _setup_app = app_runs.TestAppRuns._setup_app

    def test_an_approved_lesson_reaches_the_agent_on_a_run_and_a_rerun(self) -> None:
        seen: list[str] = []
        model = app_runs._ControlledFakeModel(
            [app_runs._valid_reply_json("Demo Widget", "Product name: Demo Widget")] * 4,
            on_call=lambda _n, messages: seen.append(_system_text(messages)),
        )
        data_dir, _, alice, _ = self._setup_app(model_factory=lambda: model)
        _approve(data_dir)
        batch = alice.request("POST", "/api/batches").json()["batch_id"]
        files = [("files", ("demo.pdf", app_runs._make_sds_pdf("Demo Widget"), "application/pdf"))]
        alice.request("POST", f"/api/batches/{batch}/files", files=files)
        started = alice.request("POST", f"/api/batches/{batch}/run", json_body={"confirm": True})
        self.assertLess(started.status_code, 300, started.text)
        run = app_runs._wait_until_run_settled(alice, started.json()["run_id"])
        self.assertIn(_LESSON["what_to_do"], seen[0])

        file_id = run["files"][0]["file_id"]
        first_run_calls = len(seen)
        rerun = alice.request(
            "POST", f"/api/runs/{run['run_id']}/files/{file_id}/rerun", json_body={"confirm": True}
        )
        self.assertLess(rerun.status_code, 300, rerun.text)
        app_runs._wait_until_run_settled(alice, run["run_id"])
        self.assertGreater(len(seen), first_run_calls)
        self.assertIn(_LESSON["what_to_do"], seen[-1])


class ProposeFromAnEditedRecordTest(unittest.TestCase):
    """Edit, approve and propose through the app, so the lesson call reads the events as the store returns them."""

    _setup_app = app_runs.TestAppRuns._setup_app

    def test_a_record_with_a_field_edit_gives_a_proposed_lesson(self) -> None:
        asked: list[str] = []
        lesson = {
            "propose": True, "why_not": None, "field": "title", "language": None,
            "what_to_do": "Read the whole heading block before settling on a name.",
            "example": "A name that wraps under its label.", "scope": "Sheets with a wrapped heading",
        }

        class ReflectingModel(app_runs._ControlledFakeModel):
            def generate(self, messages: list[dict], **kwargs: object) -> ModelResponse:
                if not str(messages[0]["content"]).startswith("You write one lesson"):
                    return super().generate(messages)
                asked.append(str(messages[1]["content"]))
                return ModelResponse(
                    text=json.dumps(lesson), model_name=self.model_name, input_tokens=1, output_tokens=1,
                    elapsed_seconds=0.0,
                )

        reply = app_runs._valid_reply_json("Demo Widget", "Product name: Demo Widget")
        data_dir, _, alice, _ = self._setup_app(model_factory=lambda: ReflectingModel([reply]))
        batch = alice.request("POST", "/api/batches").json()["batch_id"]
        files = [("files", ("demo.pdf", app_runs._make_sds_pdf("Demo Widget"), "application/pdf"))]
        alice.request("POST", f"/api/batches/{batch}/files", files=files)
        started = alice.request("POST", f"/api/batches/{batch}/run", json_body={"confirm": True}).json()
        app_runs._wait_until_run_settled(alice, started["run_id"])
        record = alice.request("GET", f"/api/runs/{started['run_id']}/review-records").json()["records"][0]
        url = f"/api/records/{record['record_id']}"

        edited = alice.request(
            "POST", f"{url}/edit",
            json_body={"field": "title", "value": "Demo Widget Plus", "version": record["version"]},
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        approved = alice.request(
            "POST", f"{url}/lifecycle",
            json_body={"lifecycle": "Approved", "version": edited.json()["version"], "note": "checked"},
        )
        self.assertEqual(approved.status_code, 200, approved.text)

        proposed = alice.request("POST", f"{url}/lesson", json_body={"confirm": True})
        self.assertEqual(proposed.status_code, 200, proposed.text)
        self.assertIn("Demo Widget Plus", asked[0])
        self.assertIn(lesson["what_to_do"], lesson_store_in(data_dir).read_text(encoding="utf-8"))


class LessonsInA2ATest(unittest.TestCase):
    def test_an_approved_lesson_reaches_the_agent_on_an_a2a_task(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        inputs, data_dir = root / "in", root / "data"
        inputs.mkdir()
        (inputs / "demo.pdf").write_bytes(app_runs._make_sds_pdf("Demo Widget"))
        _approve(data_dir)
        seen: list[str] = []
        model = app_runs._ControlledFakeModel(
            [app_runs._valid_reply_json("Demo Widget", "Product name: Demo Widget")] * 4,
            on_call=lambda _n, messages: seen.append(_system_text(messages)),
        )
        server = A2AServer(
            host="127.0.0.1", port=0, input_dir=inputs, data_dir=data_dir, token="made-up-token",
            model_factory=lambda: model,
        )
        server.start()
        self.addCleanup(server.stop)
        client = A2AClient(server.base_url, token="made-up-token")
        task = client.send_message({"files": ["demo.pdf"], "confirm": True}, request_id="r1")["task"]
        _poll_until_terminal(client, task["id"])
        self.assertIn(_LESSON["what_to_do"], seen[0])


if __name__ == "__main__":
    unittest.main()

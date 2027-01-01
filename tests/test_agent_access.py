"""The agent through the CLI, A2A and the web API, plus request limits. Fake model, made-up files."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

import anyio
import httpx
import openpyxl
from reportlab.pdfgen import canvas

from app.api import AppSettings, create_app
from app.api.store import AppStore
from sds_core.a2a import A2AServer
from sds_core.a2a.rate_limit import RateLimiter
from sds_core.runtime import excel_cli, runner
from tests.test_brain_mode import PAGE_1, Fake, act, record

PASSWORD = "made-up-password"


def _pdf_bytes() -> bytes:
    buf = io.BytesIO()
    page = canvas.Canvas(buf)
    for number, line in enumerate(PAGE_1.splitlines()):
        page.drawString(72, 720 - 20 * number, line)
    page.showPage()
    page.save()
    return buf.getvalue()


def _brain_model() -> Fake:
    return Fake(lambda _agent, _messages: act("submit", "All there.", record=record()))


def _wait(done: Any, seconds: float = 30.0) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = done()
        if value:
            return value
        time.sleep(0.05)
    raise TimeoutError("not finished")


class RateLimiterTest(unittest.TestCase):
    def test_refuses_over_limit_per_client_then_allows_after_window(self) -> None:
        now = [0.0]
        limiter = RateLimiter(2, 60.0, clock=lambda: now[0])
        self.assertIsNone(limiter.check("a"))
        self.assertIsNone(limiter.check("a"))
        self.assertEqual(limiter.check("a"), 60)
        self.assertIsNone(limiter.check("b"))
        now[0] = 60.0
        self.assertIsNone(limiter.check("a"))



class CliTest(unittest.TestCase):
    def test_runner_cli_runs_the_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "demo.pdf"
            pdf.write_bytes(_pdf_bytes())
            model = _brain_model()
            with patch.object(runner, "build_model_from_cli_args", return_value=model), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                runner.main([str(pdf), "--model", "local", "--run-dir", str(Path(tmp) / "run")])
            self.assertEqual({agent for agent, _ in model.seen}, {"lead"})

    def test_excel_cli_runs_brain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "demo.pdf").write_bytes(_pdf_bytes())
            book = openpyxl.Workbook()
            book.active.append(["File Name"])
            book.active.append(["demo.pdf"])
            book.save(root / "list.xlsx")
            model = _brain_model()
            args = [
                str(root / "list.xlsx"), str(root), str(root / "out.xlsx"), "--model", "local",
                "--run-dir", str(root / "run"),
            ]
            with patch.object(excel_cli.OllamaLocalModel, "from_env", return_value=model), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(excel_cli.main(args), 0)
            self.assertEqual({agent for agent, _ in model.seen}, {"lead"})


class A2ATest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "in").mkdir()
        (self.root / "in" / "demo.pdf").write_bytes(_pdf_bytes())

    def _server(self, **kwargs: Any) -> A2AServer:
        server = A2AServer(
            input_dir=self.root / "in", data_dir=self.root / "data", owner_user_id="owner",
            token="made-up-token", model_factory=_brain_model, **kwargs,
        )
        server.start()
        self.addCleanup(server.stop)
        return server


    def test_over_limit_gets_429_with_retry_after(self) -> None:
        url = self._server(max_requests_per_minute=2).base_url + "/.well-known/agent-card.json"
        for _ in range(2):
            with urllib.request.urlopen(url, timeout=5) as response:
                self.assertEqual(response.status, 200)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(url, timeout=5)
        self.assertEqual(caught.exception.code, 429)
        self.assertGreaterEqual(int(caught.exception.headers["Retry-After"]), 1)
        self.assertIn("Too many requests", json.loads(caught.exception.read())["error"]["message"])
        caught.exception.close()


class ApiTest(unittest.TestCase):
    def _app(self, **kwargs: Any) -> Any:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        with AppStore(self.data / "app.sqlite") as store:
            store.set_password("owner", PASSWORD)
        app = create_app(AppSettings(data_dir=self.data), model_factory=_brain_model, **kwargs)
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)
        return app

    def _call(self, app: Any, method: str, path: str, **kwargs: Any) -> httpx.Response:
        async def _send() -> httpx.Response:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000", cookies=self.cookies
            ) as client:
                response = await client.request(method, path, **kwargs)
                self.cookies.update(response.cookies)
                return response

        return anyio.run(_send)

    def setUp(self) -> None:
        self.cookies: dict[str, str] = {}

    def _batch(self, app: Any) -> str:
        self._call(app, "POST", "/api/session", json={"user_id": "owner", "password": PASSWORD})
        batch_id = self._call(app, "POST", "/api/batches").json()["batch_id"]
        upload = [("files", ("demo.pdf", _pdf_bytes(), "application/pdf"))]
        self.assertEqual(self._call(app, "POST", f"/api/batches/{batch_id}/files", files=upload).status_code, 201)
        return batch_id

    def _finished(self, app: Any, run_id: str) -> str:
        path = f"/api/runs/{run_id}"
        return _wait(lambda: (s := self._call(app, "GET", path).json()["status"]) != "running" and s)

    def test_run_and_rerun_use_the_agent_and_an_old_mode_field_is_accepted(self) -> None:
        app = self._app()
        batch_id = self._batch(app)
        started = self._call(
            app, "POST", f"/api/batches/{batch_id}/run", json={"confirm": True, "extractor_mode": "brain"}
        )
        self.assertEqual(started.status_code, 202, started.text)
        run_id = started.json()["run_id"]
        self.assertEqual(self._finished(app, run_id), "finished")

        run = app.state.store.get_run(run_id, "owner")
        rerun = self._call(
            app, "POST", f"/api/runs/{run_id}/files/{run['files'][0]['file_id']}/rerun",
            json={"confirm": True, "replace_edits": True},
        )
        self.assertEqual(rerun.status_code, 202, rerun.text)
        self.assertEqual(self._finished(app, run_id), "finished")

    def test_an_unconfirmed_run_is_refused(self) -> None:
        app = self._app()
        batch_id = self._batch(app)
        unconfirmed = self._call(app, "POST", f"/api/batches/{batch_id}/run", json={})
        self.assertEqual(unconfirmed.status_code, 400)

    def test_over_limit_gets_429(self) -> None:
        app = self._app(requests_per_minute=2)
        for _ in range(2):
            self.assertEqual(self._call(app, "GET", "/api/health").status_code, 200)
        refused = self._call(app, "GET", "/api/health")
        self.assertEqual(refused.status_code, 429)
        self.assertGreaterEqual(int(refused.headers["Retry-After"]), 1)

    def test_a_body_that_never_arrives_gets_408(self) -> None:
        app = self._app(body_read_timeout_seconds=0.2)
        sent: list[dict[str, Any]] = []

        async def _drive() -> None:
            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                "scheme": "http", "path": "/api/session", "raw_path": b"/api/session", "query_string": b"",
                "root_path": "", "client": ("127.0.0.1", 5000), "server": ("127.0.0.1", 8000),
                "headers": [(b"host", b"127.0.0.1:8000"), (b"content-type", b"application/json")],
            }

            async def receive() -> dict[str, Any]:
                await anyio.sleep(30)
                return {"type": "http.disconnect"}

            async def send(message: dict[str, Any]) -> None:
                sent.append(message)

            with anyio.fail_after(10):
                await app(scope, receive, send)

        anyio.run(_drive)
        self.assertEqual(sent[0]["status"], 408)


if __name__ == "__main__":
    unittest.main()

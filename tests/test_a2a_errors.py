"""Small fixes found in the code review of the A2A server (made-up data, FakeModel only)."""

from __future__ import annotations

import http.client
import io
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from sds_core.a2a import A2AClient, A2AServer
from sds_core.a2a.cli import main
from tests.agent_replies import AgentModel


def _server(tmp: str, token: str, factory) -> A2AServer:
    in_dir = Path(tmp) / "in"
    in_dir.mkdir()
    return A2AServer(host="127.0.0.1", port=0, input_dir=in_dir, runs_dir=Path(tmp) / "runs", token=token,
                     model_factory=factory)


def _post_with_header(srv: A2AServer, auth: bytes) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    try:
        conn.putrequest("POST", "/", skip_accept_encoding=True)
        conn.putheader("Authorization", auth.decode("latin-1"))
        conn.putheader("Content-Length", "2")
        conn.putheader("Connection", "close")
        conn.endheaders(b"{}")
        return conn.getresponse().status
    finally:
        conn.close()


class WorkerFailureIsLogged(unittest.TestCase):
    def test_failed_task_logs_the_exception_type_and_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = _server(tmp, "tok_log", lambda: AgentModel(replies=[]))
            (Path(tmp) / "in" / "a.pdf").write_bytes(b"%PDF-1.4\n")
            srv.start()
            try:
                client = A2AClient(srv.base_url, token="tok_log")
                with (
                    unittest.mock.patch(
                        "sds_core.a2a.task_worker.run_extraction",
                        side_effect=RuntimeError("made-up model setup problem"),
                    ),
                    self.assertLogs("sds_core.a2a.task_worker", level="ERROR") as logs,
                ):
                    task_id = client.send_message({"files": ["a.pdf"]})["task"]["id"]
                    deadline = time.monotonic() + 10
                    state = ""
                    while state != "TASK_STATE_FAILED" and time.monotonic() < deadline:
                        time.sleep(0.05)
                        state = client.get_task(task_id)["status"]["state"]
                self.assertEqual(state, "TASK_STATE_FAILED")
                text = "\n".join(logs.output)
                self.assertIn("RuntimeError", text)
                self.assertIn("made-up model setup problem", text)
                self.assertIn(task_id, text)
            finally:
                srv.stop()


class NonAsciiBearerToken(unittest.TestCase):
    def test_non_ascii_token_is_401_not_500(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = _server(tmp, "tok_ascii", lambda: AgentModel(replies=[]))
            srv.start()
            try:
                self.assertEqual(_post_with_header(srv, "Bearer ték".encode("latin-1")), 401)
                self.assertEqual(_post_with_header(srv, b"Bearer wrong"), 401)
            finally:
                srv.stop()

    def test_right_token_still_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = _server(tmp, "tok_ascii", lambda: AgentModel(replies=[]))
            srv.start()
            try:
                self.assertEqual(A2AClient(srv.base_url, token="tok_ascii").list_tasks()["totalSize"], 0)
            finally:
                srv.stop()


class CliCleanError(unittest.TestCase):
    def test_wrong_type_setting_shows_a_clean_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = [
                "--input-dir",
                tmp,
                "--runs-dir",
                str(Path(tmp) / "runs"),
                "--insecure-localhost",
                "--port",
                "0",
                "--model",
                "local",
            ]
            buf = io.StringIO()
            with (
                patch("sds_core.a2a.app.load_max_body_bytes", side_effect=TypeError("settings must be an object")),
                redirect_stderr(buf),
            ):
                code = main(args)
            self.assertEqual(code, 1)
            self.assertIn("settings must be an object", buf.getvalue())


if __name__ == "__main__":
    unittest.main()

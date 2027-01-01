"""Offline tests for the A2A v1.0.0 server, client, agent card, permissions, and trace."""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.a2a import (
    A2A_PROTOCOL_VERSION,
    A2A_SPEC_VERSION,
    A2AClient,
    A2AClientError,
    A2AServer,
)
from sds_core.a2a.server import (
    ERR_EXTENDED_CARD_NOT_CONFIGURED,
    ERR_INVALID_PARAMS,
    ERR_INVALID_REQUEST,
    ERR_METHOD_NOT_FOUND,
    ERR_PUSH_NOT_SUPPORTED,
    ERR_UNSUPPORTED_OPERATION,
    ERR_VERSION_NOT_SUPPORTED,
    _build_cli_parser,
)
from sds_core.runtime.runner import build_model_from_cli_args, run_extraction
from sds_core.runtime.store.state import StateStore
from tests.agent_replies import AgentModel


def _write_pdf(path: Path, text: str) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 720, text)
    c.showPage()
    c.save()


def _fake_reply(title: str, sentinel_quote: str) -> str:
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {
                "value": title,
                "as_written": title,
                "page": 1,
                "quote": sentinel_quote,
                "basis": "explicit",
            },
            "manufacturers": [{"value": title, "as_written": title, "page": 1, "quote": sentinel_quote}],
            "suppliers": [],
            "languages": [{"value": "English", "as_written": "English"}],
            "jurisdiction": {
                "value": "United States",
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
            "incomplete": False,
            "doubts": [],
        }
    )


def _poll_until_terminal(client: A2AClient, task_id: str, timeout_s: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        task = client.get_task(task_id)
        state = (task.get("status") or {}).get("state")
        if state in ("TASK_STATE_COMPLETED", "TASK_STATE_FAILED", "TASK_STATE_CANCELED", "TASK_STATE_REJECTED"):
            return task
        time.sleep(0.05)
    raise TimeoutError(f"Task {task_id} did not reach terminal state within {timeout_s}s")


class TestA2AServerAndClient(unittest.TestCase):
    def test_startup_requires_token_unless_insecure_localhost(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "in"
            runs_dir = Path(tmp) / "runs"
            in_dir.mkdir()
            with patch.dict(os.environ, {"SDS_A2A_TOKEN": ""}, clear=False):
                with self.assertRaises(ValueError):
                    A2AServer(
                        host="127.0.0.1",
                        port=0,
                        input_dir=in_dir,
                        runs_dir=runs_dir,
                        token="tok_no_factory",
                    )
                with self.assertRaises(ValueError):
                    A2AServer(
                        host="127.0.0.1",
                        port=0,
                        input_dir=in_dir,
                        runs_dir=runs_dir,
                        token="",
                        insecure_localhost=False,
                        model_factory=lambda: AgentModel(replies=[]),
                    )
                with self.assertRaises(ValueError):
                    A2AServer(
                        host="0.0.0.0",
                        port=0,
                        input_dir=in_dir,
                        runs_dir=runs_dir,
                        token="",
                        insecure_localhost=True,
                        model_factory=lambda: AgentModel(replies=[]),
                    )
                srv = A2AServer(
                    host="127.0.0.1",
                    port=0,
                    input_dir=in_dir,
                    runs_dir=runs_dir,
                    token="",
                    insecure_localhost=True,
                    model_factory=lambda: AgentModel(replies=[]),
                )
                self.assertEqual(srv.host, "127.0.0.1")
                self.assertFalse(srv.require_auth)
                srv.stop()

    def test_card_send_poll_artifact_trace_and_restart_persistence(self) -> None:
        token = "secret_a2a_token_sentinel_9911"
        p1_sentinel = "SENTINEL_PDF_ONE_TEXT_8812"
        p2_sentinel = "SENTINEL_PDF_TWO_TEXT_8813"
        title_1 = "ACETONE_SENTINEL_TITLE_1"
        title_2 = "ETHANOL_SENTINEL_TITLE_2"

        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "in"
            runs_dir = Path(tmp) / "runs"
            in_dir.mkdir()
            _write_pdf(in_dir / "doc1.pdf", f"SAFETY DATA SHEET {p1_sentinel} {title_1} US " + ("Section 1 Identification " * 6))
            _write_pdf(in_dir / "doc2.pdf", f"SAFETY DATA SHEET {p2_sentinel} {title_2} US " + ("Section 1 Identification " * 6))

            replies = [_fake_reply(title_1, title_1), _fake_reply(title_1, title_1), _fake_reply(title_2, title_2), _fake_reply(title_2, title_2)]
            srv = A2AServer(
                host="127.0.0.1",
                port=0,
                input_dir=in_dir,
                runs_dir=runs_dir,
                token=token,
                model_factory=lambda: AgentModel(replies=list(replies)),
            )
            srv.start()
            try:
                client = A2AClient(srv.base_url, token=token)
                card = client.fetch_agent_card()
                for req_key in (
                    "name",
                    "description",
                    "supportedInterfaces",
                    "version",
                    "capabilities",
                    "defaultInputModes",
                    "defaultOutputModes",
                    "skills",
                ):
                    self.assertIn(req_key, card)
                self.assertEqual(card["version"], A2A_SPEC_VERSION)
                self.assertEqual(card["supportedInterfaces"][0]["protocolBinding"], "JSONRPC")
                self.assertEqual(card["supportedInterfaces"][0]["protocolVersion"], A2A_PROTOCOL_VERSION)
                self.assertFalse(card["capabilities"]["streaming"])
                self.assertFalse(card["capabilities"]["pushNotifications"])
                self.assertEqual(card["skills"][0]["id"], "extract_sds_metadata")
                self.assertNotIn(token, json.dumps(card))

                send_res = client.send_message(
                    {"files": ["doc1.pdf", "doc2.pdf"], "extractor_mode": "single", "checker_mode": "call"},
                    request_id="req-send-1",
                )
                task = send_res["task"]
                task_id = task["id"]
                self.assertIn((task.get("status") or {}).get("state"), ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"))

                final_task = _poll_until_terminal(client, task_id)
                self.assertEqual((final_task.get("status") or {}).get("state"), "TASK_STATE_COMPLETED")
                artifacts = final_task.get("artifacts") or []
                self.assertEqual(len(artifacts), 1)
                summary = artifacts[0]["parts"][0]["data"]
                self.assertEqual(summary["records_file"], "records.json")
                self.assertEqual(len(summary["status_per_file"]), 2)
                self.assertNotIn(title_1, json.dumps(final_task))
                self.assertNotIn(p1_sentinel, json.dumps(final_task))

                run_id = summary["run_id"]
                run_dir = runs_dir / run_id
                trace_text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
                self.assertIn(task_id, trace_text)
                self.assertIn("req-send-1", trace_text)
                self.assertNotIn(token, trace_text)
                self.assertNotIn(p1_sentinel, trace_text)
                self.assertNotIn(p2_sentinel, trace_text)
                self.assertNotIn(title_1, trace_text)
                self.assertNotIn(title_2, trace_text)

                with StateStore(run_dir / "state.sqlite") as st:
                    sess = st.get_session(run_id)
                    self.assertIsNotNone(sess)
                    assert sess is not None
                    self.assertEqual(sess["snapshot"].get("a2a_task_id"), task_id)
                    self.assertEqual(sess["snapshot"].get("a2a_request_id"), "req-send-1")
            finally:
                srv.stop()

            # Restart server on the same runs_dir and verify GetTask & ListTasks recover from state.sqlite
            srv2 = A2AServer(
                host="127.0.0.1",
                port=0,
                input_dir=in_dir,
                runs_dir=runs_dir,
                token=token,
                model_factory=lambda: AgentModel(replies=list(replies)),
            )
            srv2.start()
            try:
                client2 = A2AClient(srv2.base_url, token=token)
                reloaded = client2.get_task(task_id)
                self.assertEqual((reloaded.get("status") or {}).get("state"), "TASK_STATE_COMPLETED")
                listed = client2.list_tasks()
                self.assertTrue(any(t["id"] == task_id for t in listed["tasks"]))
            finally:
                srv2.stop()

    def test_auth_version_permissions_path_traversal_and_error_codes(self) -> None:
        token = "tok_check_123"
        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "in"
            outside_dir = Path(tmp) / "outside"
            runs_dir = Path(tmp) / "runs"
            in_dir.mkdir()
            outside_dir.mkdir()
            _write_pdf(in_dir / "valid.pdf", "SDS content")
            _write_pdf(outside_dir / "secret.pdf", "Outside content")
            (in_dir / "not_pdf.txt").write_text("hi", encoding="utf-8")

            srv = A2AServer(
                host="127.0.0.1",
                port=0,
                input_dir=in_dir,
                runs_dir=runs_dir,
                token=token,
                model_factory=lambda: AgentModel(replies=[_fake_reply("T", "T")]),
            )
            srv.start()
            try:
                # Missing / wrong token rejected with 401
                no_auth = A2AClient(srv.base_url, token=None)
                with self.assertRaises(A2AClientError) as ctx_noauth:
                    no_auth.list_tasks()
                self.assertEqual(ctx_noauth.exception.http_status, 401)

                bad_auth = A2AClient(srv.base_url, token="wrong-token")
                with self.assertRaises(A2AClientError) as ctx_badauth:
                    bad_auth.list_tasks()
                self.assertEqual(ctx_badauth.exception.http_status, 401)

                # Unsupported A2A-Version -> VersionNotSupportedError (-32009)
                bad_ver = A2AClient(srv.base_url, token=token, a2a_version="0.3")
                with self.assertRaises(A2AClientError) as ctx_ver:
                    bad_ver.list_tasks()
                self.assertEqual(ctx_ver.exception.code, ERR_VERSION_NOT_SUPPORTED)

                no_ver = A2AClient(srv.base_url, token=token, a2a_version=None)
                with self.assertRaises(A2AClientError) as ctx_nover:
                    no_ver.list_tasks()
                self.assertEqual(ctx_nover.exception.code, ERR_VERSION_NOT_SUPPORTED)

                client = A2AClient(srv.base_url, token=token)

                # Method errors
                with self.assertRaises(A2AClientError) as ctx_m:
                    client.rpc("DoesNotExist", {})
                self.assertEqual(ctx_m.exception.code, ERR_METHOD_NOT_FOUND)

                with self.assertRaises(A2AClientError) as ctx_stream:
                    client.rpc("SendStreamingMessage", {})
                self.assertEqual(ctx_stream.exception.code, ERR_UNSUPPORTED_OPERATION)

                with self.assertRaises(A2AClientError) as ctx_push:
                    client.rpc("CreateTaskPushNotificationConfig", {})
                self.assertEqual(ctx_push.exception.code, ERR_PUSH_NOT_SUPPORTED)

                with self.assertRaises(A2AClientError) as ctx_ext:
                    client.rpc("GetExtendedAgentCard", {})
                self.assertEqual(ctx_ext.exception.code, ERR_EXTENDED_CARD_NOT_CONFIGURED)

                # Path traversal & non-pdf rejected
                for bad_name in ("../outside/secret.pdf", "sub/valid.pdf", "..\\outside\\secret.pdf", str(outside_dir / "secret.pdf"), "not_pdf.txt"):
                    with self.assertRaises(A2AClientError) as ctx_pt:
                        client.send_message({"files": [bad_name]})
                    self.assertEqual(ctx_pt.exception.code, ERR_INVALID_PARAMS)

                # Permission boundaries: disallow extra keys & unsupported modes
                for bad_data in (
                    {"files": ["valid.pdf"], "model": "gemini-3.8-flash"},
                    {"files": ["valid.pdf"], "profile": "gemini"},
                    {"files": ["valid.pdf"], "api_key": "k"},
                    {"files": ["valid.pdf"], "tools": ["get_pages"]},
                    {"files": ["valid.pdf"], "settings": "custom.json"},
                    {"files": ["valid.pdf"], "output_path": "C:/tmp/out"},
                ):
                    with self.assertRaises(A2AClientError) as ctx_perm:
                        client.send_message(bad_data)
                    self.assertEqual(ctx_perm.exception.code, ERR_INVALID_PARAMS)
            finally:
                srv.stop()

    def test_cancel_task_mid_run_and_resume_and_concurrent_isolation(self) -> None:
        token = "tok_cancel_456"
        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "in"
            runs_dir = Path(tmp) / "runs"
            in_dir.mkdir()
            _write_pdf(in_dir / "f1.pdf", "SAFETY DATA SHEET F1 US " + ("Section 1 Identification " * 6))
            _write_pdf(in_dir / "f2.pdf", "SAFETY DATA SHEET F2 US " + ("Section 1 Identification " * 6))

            first_done = threading.Event()
            release_second = threading.Event()

            class WaitingFakeModel(AgentModel):
                def __init__(self) -> None:
                    super().__init__(replies=[_fake_reply("F1", "F1"), _fake_reply("F2", "F2")])
                    self._calls = 0

                def generate(self, messages, **kwargs):
                    self._calls += 1
                    if self._calls == 1:
                        first_done.set()
                        release_second.wait(timeout=5.0)
                    return super().generate(messages, **kwargs)

            srv = A2AServer(
                host="127.0.0.1",
                port=0,
                input_dir=in_dir,
                runs_dir=runs_dir,
                token=token,
                model_factory=WaitingFakeModel,
            )
            srv.start()
            try:
                client = A2AClient(srv.base_url, token=token)
                res = client.send_message({"files": ["f1.pdf", "f2.pdf"]})
                task_id = res["task"]["id"]
                run_id = res["task"]["metadata"]["run_id"]
                self.assertTrue(first_done.wait(timeout=5.0))

                # Cancel mid-run: writes STOP file; release waiting model so loop exits cleanly
                def _release() -> None:
                    time.sleep(0.1)
                    release_second.set()

                threading.Thread(target=_release, daemon=True).start()
                canceled = client.cancel_task(task_id)
                self.assertEqual((canceled.get("status") or {}).get("state"), "TASK_STATE_CANCELED")

                # Resumable by run_id without repeating f1!
                run_dir = runs_dir / run_id
                (run_dir / "STOP").unlink(missing_ok=True)
                class CountingFakeModel(AgentModel):
                    def __init__(self) -> None:
                        super().__init__(replies=[_fake_reply("F2", "F2"), _fake_reply("F2", "F2")])
                        self.call_count = 0

                    def generate(self, messages, **kwargs):
                        self.call_count += 1
                        return super().generate(messages, **kwargs)

                resume_model = CountingFakeModel()
                resumed_records = run_extraction(
                    [in_dir / "f1.pdf", in_dir / "f2.pdf"],
                    resume_model,
                    db_path=run_dir / "state.sqlite",
                    trace_path=run_dir / "trace.jsonl",
                    run_id=run_id,
                    run_dir=run_dir,
                )
                self.assertEqual(len(resumed_records), 2)
                self.assertEqual(resumed_records[0]["status"], "Ready")
                self.assertEqual(resume_model.call_count, 1)  # f1 reused (0 calls), one call for f2
                trace_after = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
                self.assertIn("resume_skip", trace_after)
            finally:
                release_second.set()
                srv.stop()

        # Concurrent isolation test
        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "in"
            runs_dir = Path(tmp) / "runs"
            in_dir.mkdir()
            _write_pdf(in_dir / "a.pdf", "SDS A US")
            _write_pdf(in_dir / "b.pdf", "SDS B US")

            srv = A2AServer(
                host="127.0.0.1",
                port=0,
                input_dir=in_dir,
                runs_dir=runs_dir,
                token=token,
                model_factory=lambda: AgentModel(replies=[_fake_reply("A", "A")]),
            )
            srv.start()
            try:
                c1 = A2AClient(srv.base_url, token=token)
                c2 = A2AClient(srv.base_url, token=token)
                r1 = c1.send_message({"files": ["a.pdf"]}, request_id="req-c1")
                r2 = c2.send_message({"files": ["b.pdf"]}, request_id="req-c2")
                t1 = _poll_until_terminal(c1, r1["task"]["id"])
                t2 = _poll_until_terminal(c2, r2["task"]["id"])
                self.assertNotEqual(t1["id"], t2["id"])
                run1 = t1["artifacts"][0]["parts"][0]["data"]["run_id"]
                run2 = t2["artifacts"][0]["parts"][0]["data"]["run_id"]
                self.assertNotEqual(run1, run2)
                tr1 = (runs_dir / run1 / "trace.jsonl").read_text(encoding="utf-8")
                tr2 = (runs_dir / run2 / "trace.jsonl").read_text(encoding="utf-8")
                self.assertIn("req-c1", tr1)
                self.assertNotIn("req-c2", tr1)
                self.assertIn("req-c2", tr2)
                self.assertNotIn("req-c1", tr2)
            finally:
                srv.stop()

    def test_oversized_body_rejection_is_always_read_by_the_client(self) -> None:
        """The 413 for a too-large Content-Length must reach the client every time (an unread body used to reset the connection)."""
        with tempfile.TemporaryDirectory() as tmp:
            in_dir, runs_dir = Path(tmp) / "in", Path(tmp) / "runs"
            in_dir.mkdir()
            srv = A2AServer(
                host="127.0.0.1", port=0, input_dir=in_dir, runs_dir=runs_dir, token="tok_big", max_body_bytes=1024,
                model_factory=lambda: AgentModel(replies=[_fake_reply("V", "V")]),
            )
            srv.start()
            try:
                for attempt in range(300):
                    req = urllib.request.Request(
                        f"{srv.base_url}/",
                        data=b"{}",
                        headers={"Content-Type": "application/json", "Authorization": "Bearer tok_big", "Content-Length": "2000000000"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError, msg=f"attempt {attempt}") as ctx:
                        urllib.request.urlopen(req, timeout=5.0)
                    self.assertEqual(ctx.exception.code, 413)
                    ctx.exception.read()
            finally:
                srv.stop()

    def test_every_refusal_is_read_by_a_client_whose_body_arrives_late(self) -> None:
        """A refusal sent without reading the body (401, 404, version, 501 and so on) must reach the client every time.

        The client sends the headers, then the body a few milliseconds later (as happens under load). The server used
        to answer and close at once; the late body then reset the connection and the answer was lost (WinError 10053).
        """
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ListTasks", "params": {}}).encode("utf-8")
        cases = {
            "401 no token": ("POST", "/", {}, 401),
            "401 wrong token": ("POST", "/rpc", {"Authorization": "Bearer nope"}, 401),
            "version": ("POST", "/", {"Authorization": "Bearer tok_late", "A2A-Version": "0.3"}, 200),
            "404 post": ("POST", "/nope", {"Authorization": "Bearer tok_late"}, 404),
            "404 get with body": ("GET", "/nope", {}, 404),
            "card get with body": ("GET", "/.well-known/agent-card.json", {}, 200),
            "501 put": ("PUT", "/", {"Authorization": "Bearer tok_late"}, 501),
            "501 delete": ("DELETE", "/", {}, 501),
            "400 bad length": ("POST", "/", {"Authorization": "Bearer tok_late", "Content-Length": "abc"}, 400),
            "413 too large": ("POST", "/", {"Authorization": "Bearer tok_late", "Content-Length": "2000000"}, 413),
        }
        with tempfile.TemporaryDirectory() as tmp:
            in_dir, runs_dir = Path(tmp) / "in", Path(tmp) / "runs"
            in_dir.mkdir()
            srv = A2AServer(
                host="127.0.0.1", port=0, input_dir=in_dir, runs_dir=runs_dir, token="tok_late", max_body_bytes=1024,
                model_factory=lambda: AgentModel(replies=[_fake_reply("V", "V")]),
            )
            srv.start()
            try:
                for label, (method, path, extra, want_status) in cases.items():
                    for attempt in range(60):
                        headers = {"Host": "x", "Content-Type": "application/json", "Content-Length": str(len(body)), "Connection": "close"}
                        headers.update(extra)
                        head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n"
                        with socket.create_connection(("127.0.0.1", srv.port), timeout=5.0) as sock:
                            sock.sendall(head.encode("ascii"))
                            time.sleep(0.005)
                            try:
                                sock.sendall(body)
                            except OSError:
                                pass  # the server may close first; what matters is that the answer is still readable
                            data = b""
                            try:
                                while b"\r\n" not in data:
                                    chunk = sock.recv(4096)
                                    if not chunk:
                                        break
                                    data += chunk
                            except OSError as exc:
                                self.fail(f"{label}, attempt {attempt}: the answer was lost: {exc!r}")
                        self.assertTrue(
                            data.startswith(f"HTTP/1.1 {want_status} ".encode("ascii")),
                            msg=f"{label}, attempt {attempt}: got {data[:40]!r}",
                        )
            finally:
                srv.stop()

    def test_host_header_ignored_body_size_limit_and_cli_hosted_profile(self) -> None:
        token = "tok_corr_789"
        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "in"
            runs_dir = Path(tmp) / "runs"
            in_dir.mkdir()
            _write_pdf(in_dir / "valid.pdf", "SAFETY DATA SHEET US " + ("Section 1 " * 15))

            srv = A2AServer(
                host="127.0.0.1",
                port=0,
                input_dir=in_dir,
                runs_dir=runs_dir,
                token=token,
                public_url="https://sds.example.internal:8443",
                max_body_bytes=1024,
                model_factory=lambda: AgentModel(replies=[_fake_reply("V", "V")]),
            )
            srv.start()
            try:
                # 1. Host header injection must NOT appear in agent card
                req_card = urllib.request.Request(
                    f"{srv.base_url}/.well-known/agent-card.json",
                    headers={"Host": "evil.example:1"},
                    method="GET",
                )
                with urllib.request.urlopen(req_card, timeout=5.0) as resp:
                    card = json.loads(resp.read().decode("utf-8"))
                card_url = card["supportedInterfaces"][0]["url"]
                self.assertEqual(card_url, "https://sds.example.internal:8443/")
                self.assertNotIn("evil.example", json.dumps(card))

                # 2. Oversized Content-Length rejected immediately with HTTP 413
                req_big = urllib.request.Request(
                    f"{srv.base_url}/",
                    data=b"{}",
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {token}",
                        "Content-Length": "2000000000",
                    },
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_big:
                    urllib.request.urlopen(req_big, timeout=5.0)
                self.assertEqual(ctx_big.exception.code, 413)
                err_payload = json.loads(ctx_big.exception.read().decode("utf-8"))
                self.assertEqual(err_payload["error"]["code"], ERR_INVALID_REQUEST)

                # 3. Request still cannot override model/profile
                client = A2AClient(srv.base_url, token=token)
                with self.assertRaises(A2AClientError) as ctx_prof:
                    client.send_message({"files": ["valid.pdf"], "profile": "gemini"})
                self.assertEqual(ctx_prof.exception.code, ERR_INVALID_PARAMS)
            finally:
                srv.stop()

        # Operator CLI flags: --model is required (local or hosted); fake is refused
        parser = _build_cli_parser()
        with self.assertRaises(SystemExit) as missing_ctx:
            parser.parse_args(["--input-dir", "in", "--runs-dir", "runs"])
        self.assertEqual(missing_ctx.exception.code, 2)

        with self.assertRaises(SystemExit) as fake_ctx:
            parser.parse_args(["--input-dir", "in", "--runs-dir", "runs", "--model", "fake"])
        self.assertEqual(fake_ctx.exception.code, 2)

        hosted_args = parser.parse_args(
            ["--input-dir", "in", "--runs-dir", "runs", "--model", "hosted", "--hosted-profile", "gemini"]
        )
        fake_hosted = AgentModel(replies=["{}"])
        with patch("sds_core.runtime.runner.HostedOpenAIModel.from_env", return_value=fake_hosted) as mock_from_env:
            built = build_model_from_cli_args(hosted_args)
            self.assertIs(built, fake_hosted)
            mock_from_env.assert_called_once_with(profile="gemini", timeout_seconds=None)


_FIXED_HASH_PATCH = None


def setUpModule() -> None:
    """Fix the code-and-reference hash so a source file edited mid-test (for instance by another working
    session) cannot make a saved result "code_or_reference_changed" and fail a resume test."""
    global _FIXED_HASH_PATCH
    from unittest.mock import patch

    _FIXED_HASH_PATCH = patch("sds_core.runtime.run.context.compute_code_and_reference_hash", return_value="test-fixed-hash")
    _FIXED_HASH_PATCH.start()


def tearDownModule() -> None:
    if _FIXED_HASH_PATCH is not None:
        _FIXED_HASH_PATCH.stop()


if __name__ == "__main__":
    unittest.main()

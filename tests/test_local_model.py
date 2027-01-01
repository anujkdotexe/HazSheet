import json
import signal
import tempfile
import threading
import time
import unittest
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.runtime.model import (
    ModelTimeoutError,
    OllamaLocalModel,
    TimeoutSettings,
    validate_local_host_url,
)
from sds_core.runtime.runner import run_extraction


class LocalModelTest(unittest.TestCase):
    def test_validate_local_host_url_allows_only_loopback(self) -> None:
        self.assertEqual(validate_local_host_url("http://localhost:11434/"), "http://localhost:11434")
        self.assertEqual(validate_local_host_url("http://127.0.0.1:11434"), "http://127.0.0.1:11434")
        self.assertEqual(validate_local_host_url("http://[::1]:11434"), "http://[::1]:11434")
        for bad in ("https://api.openai.com", "http://192.168.1.10:11434", "ftp://localhost:11434"):
            with self.assertRaises(ValueError):
                validate_local_host_url(bad)

    def test_ollama_local_model_against_fake_local_server(self) -> None:
        captured: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                captured["path"] = self.path
                captured["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
                resp = {
                    "model": "test-local-model",
                    "done": True,
                    "done_reason": "length",
                    "prompt_eval_count": 42,
                    "eval_count": 11,
                    "prompt_eval_duration": 1_500_000_000,
                    "eval_duration": 2_250_000_000,
                    "message": {"role": "assistant", "content": '{"ok": true}'},
                }
                data = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: object) -> None:
                return

        server = HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            model = OllamaLocalModel(
                model_name="test-local-model",
                host_url=f"http://127.0.0.1:{port}",
                context_size=8192,
                timeout_seconds=10.0,
            )
            schema = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}
            res = model.generate([{"role": "user", "content": "hi"}], response_schema=schema)
            self.assertEqual(captured["path"], "/api/chat")
            self.assertEqual(captured["body"]["options"]["num_ctx"], 8192)
            self.assertEqual(captured["body"]["format"], schema)
            self.assertEqual(res.input_tokens, 42)
            self.assertEqual(res.output_tokens, 11)
            self.assertEqual(res.prompt_eval_seconds, 1.5)
            self.assertEqual(res.eval_seconds, 2.25)
            self.assertTrue(res.truncated)
        finally:
            server.shutdown()
            server.server_close()

    def _run_with_server(self, handler_cls: type[BaseHTTPRequestHandler], fn) -> None:  # type: ignore[no-untyped-def]
        server = HTTPServer(("127.0.0.1", 0), handler_cls)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            fn(port)
        finally:
            server.shutdown()
            server.server_close()

    def test_streamed_reply_assembled_with_tokens_and_durations(self) -> None:
        token_updates: list[int] = []

        class StreamHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                lines = [
                    {"model": "test-local", "message": {"role": "assistant", "content": '{"ok": '}, "done": False},
                    {"model": "test-local", "message": {"role": "assistant", "content": 'true}'}, "done": False},
                    {
                        "model": "test-local",
                        "message": {"role": "assistant", "content": ""},
                        "done": True,
                        "done_reason": "stop",
                        "prompt_eval_count": 120,
                        "eval_count": 15,
                        "prompt_eval_duration": 2_000_000_000,
                        "eval_duration": 3_500_000_000,
                    },
                ]
                for item in lines:
                    self.wfile.write((json.dumps(item) + "\n").encode("utf-8"))
                    self.wfile.flush()

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            model = OllamaLocalModel(
                model_name="test-local",
                host_url=f"http://127.0.0.1:{port}",
                context_size=8192,
            )
            res = model.generate([{"role": "user", "content": "hi"}], on_token=token_updates.append)
            self.assertEqual(res.text, '{"ok": true}')
            self.assertEqual(res.input_tokens, 120)
            self.assertEqual(res.output_tokens, 15)
            self.assertEqual(res.prompt_eval_seconds, 2.0)
            self.assertEqual(res.eval_seconds, 3.5)
            self.assertFalse(res.truncated)
            self.assertEqual(token_updates, [1, 2])

        self._run_with_server(StreamHandler, _check)

    def test_slow_first_output_triggers_first_output_timeout(self) -> None:
        stop_evt = threading.Event()

        class SlowFirstHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                stop_evt.wait(2.0)

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            settings = TimeoutSettings(
                read_tps=1000.0,
                write_tps=1000.0,
                first_output_base_seconds=0.4,
                stall_timeout_seconds=1.0,
                total_timeout_override=3.0,
            )
            model = OllamaLocalModel(
                model_name="test-local",
                host_url=f"http://127.0.0.1:{port}",
                context_size=8192,
                timeout_settings=settings,
            )
            t0 = time.perf_counter()
            with self.assertRaises(ModelTimeoutError) as ctx:
                model.generate([{"role": "user", "content": "hi"}], estimated_input_tokens=10)
            elapsed = time.perf_counter() - t0
            self.assertEqual(ctx.exception.limit_kind, "first_output")
            self.assertEqual(ctx.exception.partial_text, "")
            self.assertLess(elapsed, 2.9)
            self.assertGreaterEqual(elapsed, 0.35)
            stop_evt.set()

        self._run_with_server(SlowFirstHandler, _check)

    def test_silent_before_headers_triggers_first_output_timeout_on_time(self) -> None:
        stop_evt = threading.Event()

        class SilentBeforeHeadersHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                stop_evt.wait(4.0)

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            settings = TimeoutSettings(
                read_tps=1000.0,
                write_tps=1000.0,
                first_output_base_seconds=0.4,
                stall_timeout_seconds=1.0,
                total_timeout_override=3.0,
            )
            model = OllamaLocalModel(
                model_name="test-local",
                host_url=f"http://127.0.0.1:{port}",
                context_size=8192,
                timeout_settings=settings,
            )
            t0 = time.perf_counter()
            with self.assertRaises(ModelTimeoutError) as ctx:
                model.generate([{"role": "user", "content": "hi"}], estimated_input_tokens=10)
            elapsed = time.perf_counter() - t0
            self.assertEqual(ctx.exception.limit_kind, "first_output")
            self.assertLess(elapsed, 2.9)
            self.assertGreaterEqual(elapsed, 0.35)
            stop_evt.set()

        self._run_with_server(SilentBeforeHeadersHandler, _check)

    def test_stall_mid_reply_saves_partial_no_retry_and_counts_early_stop(self) -> None:
        stop_evt = threading.Event()
        call_count = [0]

        class StallHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"models": [{"name": "test-local"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                call_count[0] += 1
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                chunk = {"model": "test-local", "message": {"role": "assistant", "content": '{"partial": '}, "done": False}
                self.wfile.write((json.dumps(chunk) + "\n").encode("utf-8"))
                self.wfile.flush()
                stop_evt.wait(2.0)

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            settings = TimeoutSettings(
                read_tps=1000.0,
                write_tps=1000.0,
                first_output_base_seconds=1.0,
                stall_timeout_seconds=0.35,
                total_timeout_override=5.0,
            )
            model = OllamaLocalModel(
                model_name="test-local",
                host_url=f"http://127.0.0.1:{port}",
                context_size=8192,
                timeout_settings=settings,
            )
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                p1 = root / "a.pdf"
                p2 = root / "b.pdf"
                for p in (p1, p2):
                    c = canvas.Canvas(str(p), pagesize=letter)
                    c.drawString(72, 720, "SAFETY DATA SHEET")
                    c.drawString(72, 700, "Section 1: Identification of the substance or mixture")
                    c.drawString(72, 680, "Product Name: Demo Solvent")
                    c.drawString(72, 660, "Manufacturer: Demo Chemical Co.")
                    c.showPage()
                    c.save()
                run_dir = root / "run"
                recs = run_extraction(
                    [p1, p2],
                    model,
                    run_dir=run_dir,
                    run_id="stall-test",
                    today=date(2026, 12, 5),
                    early_stop_limit=1,
                )
                # No automatic second attempt on timeout -> only 1 model call for p1, then early stop skips p2!
                self.assertEqual(call_count[0], 1)
                self.assertEqual(recs[0]["status"], "Failed")
                self.assertEqual(recs[1]["status"], "Failed")
                trace_lines = [json.loads(line) for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertTrue(any(e["outcome"] == "timeout_stall" for e in trace_lines))
                stall_ev = next(e for e in trace_lines if e["outcome"] == "timeout_stall")
                self.assertLess(stall_ev["elapsed_seconds"], 5.0)
                self.assertTrue(any(e["step"] == "early_stop" for e in trace_lines))
                call_files = sorted((run_dir / "calls").glob("*.json"))
                self.assertEqual(len(call_files), 1)
                saved_call = json.loads(call_files[0].read_text(encoding="utf-8"))
                self.assertEqual(saved_call["outcome"], "timeout_stall")
                self.assertEqual(saved_call["reply_text"], '{"partial": ')
            stop_evt.set()

        self._run_with_server(StallHandler, _check)

    def test_cutoff_stream_without_done_marks_truncated_and_saves_partial(self) -> None:
        class CutoffHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"models": [{"name": "test-local"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                chunk = {"model": "test-local", "message": {"role": "assistant", "content": "{"}, "done": False}
                self.wfile.write((json.dumps(chunk) + "\n").encode("utf-8"))
                self.wfile.flush()

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            model = OllamaLocalModel(
                model_name="test-local",
                host_url=f"http://127.0.0.1:{port}",
                context_size=8192,
            )
            res = model.generate([{"role": "user", "content": "hi"}])
            self.assertEqual(res.text, "{")
            self.assertTrue(res.truncated)

            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                p = root / "doc.pdf"
                c = canvas.Canvas(str(p), pagesize=letter)
                c.drawString(72, 720, "SAFETY DATA SHEET")
                c.drawString(72, 700, "Section 1: Identification of the substance or mixture")
                c.drawString(72, 680, "Product Name: Cutoff Demo")
                c.showPage()
                c.save()
                run_dir = root / "run"
                recs = run_extraction([p], model, run_dir=run_dir, run_id="cutoff", today=date(2026, 12, 5))
                self.assertEqual(recs[0]["status"], "Needs Review")
                self.assertIn("The agent did not finish: step_limit_reached", recs[0]["review_reasons"])
                call_files = sorted((run_dir / "calls").glob("*.json"))
                self.assertGreater(len(call_files), 1)  # the agent is told and tries again until its step limit
                saved = json.loads(call_files[0].read_text(encoding="utf-8"))
                self.assertEqual(saved["outcome"], "truncated_reply")
                self.assertEqual(saved["reply_text"], "{")

        self._run_with_server(CutoffHandler, _check)

    def test_ctrl_c_interrupt_stops_silent_wait_quickly(self) -> None:
        stop_evt = threading.Event()

        class SilentHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                stop_evt.wait(5.0)

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            settings = TimeoutSettings(
                read_tps=1000.0,
                write_tps=1000.0,
                first_output_base_seconds=5.0,
                stall_timeout_seconds=5.0,
                total_timeout_override=10.0,
            )
            model = OllamaLocalModel(
                model_name="test-local",
                host_url=f"http://127.0.0.1:{port}",
                context_size=8192,
                timeout_settings=settings,
            )
            timer = threading.Timer(0.25, lambda: signal.raise_signal(signal.SIGINT))
            timer.start()
            t0 = time.perf_counter()
            try:
                with self.assertRaises(KeyboardInterrupt):
                    model.generate([{"role": "user", "content": "hi"}], estimated_input_tokens=10)
            finally:
                timer.cancel()
                stop_evt.set()
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 2.9)

        self._run_with_server(SilentHandler, _check)

    def test_total_timeout_exceeded_even_while_streaming(self) -> None:
        stop_evt = threading.Event()

        class SlowStreamHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                for i in range(20):
                    if stop_evt.is_set():
                        break
                    chunk = {"model": "test-local", "message": {"role": "assistant", "content": f"{i} "}, "done": False}
                    try:
                        self.wfile.write((json.dumps(chunk) + "\n").encode("utf-8"))
                        self.wfile.flush()
                    except OSError:
                        break
                    time.sleep(0.12)

            def log_message(self, format: str, *args: object) -> None:
                return

        def _check(port: int) -> None:
            settings = TimeoutSettings(
                read_tps=1000.0,
                write_tps=1000.0,
                first_output_base_seconds=5.0,
                stall_timeout_seconds=5.0,
                total_timeout_override=0.4,
            )
            model = OllamaLocalModel(
                model_name="test-local",
                host_url=f"http://127.0.0.1:{port}",
                context_size=8192,
                timeout_settings=settings,
            )
            with self.assertRaises(ModelTimeoutError) as ctx:
                model.generate([{"role": "user", "content": "hi"}], estimated_input_tokens=10)
            self.assertEqual(ctx.exception.limit_kind, "total")
            self.assertGreater(ctx.exception.output_tokens, 0)
            stop_evt.set()

        self._run_with_server(SlowStreamHandler, _check)


if __name__ == "__main__":
    unittest.main()

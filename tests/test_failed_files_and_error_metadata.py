"""Feedback crash fix, safe error metadata, counters, cost, and Failed files."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any, Self
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.eval.cost import estimate_run_cost
from sds_core.runtime.model import HostedHttpError, HostedOpenAIModel
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel


def _write_pdf(path: Path, text: str) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(60, 720, text)
    c.showPage()
    c.save()


class _FakeHttpResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))
        self.headers = {}
        self.status = 200

    def read(self, *args: Any) -> bytes:
        return self._buf.read(*args)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> bool:
        return False


class TestTask66Fixes(unittest.TestCase):
    def test_file_error_logs_exception_location_without_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "bad.pdf"
            _write_pdf(pdf, "SAFETY DATA SHEET " + ("English text " * 12))
            run_dir = root / "run_err"
            secret_msg = "SENSITIVE_EXCEPTION_MSG_999"

            def _boom(*args: Any, **kwargs: Any) -> Any:
                raise RuntimeError(secret_msg)

            with patch("sds_core.runtime.run.file.extract_sds", side_effect=_boom):
                records = run_extraction([pdf], AgentModel(replies=["{}"]), run_dir=run_dir, run_id="r-err")

            self.assertEqual(records[0]["status"], "Failed")
            summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            f0 = summary["files"][0]
            self.assertEqual(f0["error_class"], "RuntimeError")
            self.assertEqual(f0["error_module"], "test_failed_files_and_error_metadata.py")
            self.assertEqual(f0["error_function"], "_boom")
            self.assertIsInstance(f0["error_line"], int)
            self.assertNotIn(secret_msg, json.dumps(summary))

            trace_txt = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(secret_msg, trace_txt)
            err_ev = next(json.loads(ln) for ln in trace_txt.splitlines() if ln.strip() and json.loads(ln).get("step") == "file_error")
            self.assertEqual(err_ev["error_class"], "RuntimeError")
            self.assertEqual(err_ev["error_function"], "_boom")

    def test_hosted_thinking_tokens_http_counters_and_cost(self) -> None:
        m = HostedOpenAIModel(
            base_url="https://example.invalid/v1",
            api_key="dummy-key",
            model_name="gemini-3.8-flash",
            profile="gemini",
            max_retries=2,
            max_wait_seconds=1.0,
            allow_test_host=True,
        )
        call_seq = {"n": 0}

        def _fake_open(req: Any, timeout: float = 30.0) -> Any:
            call_seq["n"] += 1
            if call_seq["n"] == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many", {"retry-after": "0.01"}, io.BytesIO(b"{}"))
            if call_seq["n"] == 2:
                return _FakeHttpResp({
                    "model": "gemini-3.8-flash",
                    "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 170},
                })
            if call_seq["n"] == 3:
                return _FakeHttpResp({
                    "model": "gemini-3.8-flash",
                    "choices": [{"message": {"content": "ok2"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
                })
            raise urllib.error.HTTPError(req.full_url, 404, "Err", {}, io.BytesIO(b"{}"))

        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
        with patch.object(m._opener, "open", side_effect=_fake_open):
            r1 = m.generate([{"role": "user", "content": "hi"}], response_schema=schema)
            r2 = m.generate([{"role": "user", "content": "hi2"}], response_schema=schema)
            with self.assertRaises(HostedHttpError):
                m.generate([{"role": "user", "content": "hi3"}], response_schema=schema)

        self.assertEqual(r1.thinking_tokens, 50)
        self.assertEqual(r1.total_tokens, 170)
        self.assertEqual(r2.thinking_tokens, 0)
        self.assertEqual(r2.total_tokens, 60)
        self.assertEqual(m.http_requests, 4)
        self.assertEqual(m.http_errors, 2)
        self.assertEqual(m.retries, 1)

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run_cost"
            run_dir.mkdir()
            (run_dir / "run_summary.json").write_text(
                json.dumps({
                    "model": "gemini-3.8-flash",
                    "tokens": {
                        "input_tokens": 1_000_000,
                        "output_tokens": 500_000,
                        "prompt_tokens": 1_000_000,
                        "completion_tokens": 500_000,
                        "thinking_tokens": 500_000,
                        "total_tokens": 2_000_000,
                    },
                }),
                encoding="utf-8",
            )
            c_res = estimate_run_cost(run_dir)
            self.assertTrue(c_res["thinking_recorded"])
            # $0.75 + ($3.75 * 1.0) = $4.50 * 85 = 382.50 INR; x1.2 = 459.00 INR
            self.assertEqual(c_res["usd"], 4.5)
            self.assertEqual(c_res["inr"], 382.5)
            self.assertEqual(c_res["meter_correction"], 1.2)
            self.assertEqual(c_res["inr_corrected"], 459.0)

            unk_dir = Path(tmp) / "unk_run"
            unk_dir.mkdir()
            (unk_dir / "run_summary.json").write_text(
                json.dumps({"model": "gemini-unknown-test", "tokens": {"prompt_tokens": 1000, "completion_tokens": 100, "thinking_tokens": 50, "total_tokens": 1150}}),
                encoding="utf-8",
            )
            unk_c = estimate_run_cost(unk_dir)
            self.assertFalse(unk_c["price_known"])
            self.assertIsNone(unk_c["inr"])
            self.assertIsNone(unk_c["inr_corrected"])

            old_dir = Path(tmp) / "old_run"
            old_dir.mkdir()
            (old_dir / "run_summary.json").write_text(
                json.dumps({"model": "gemini-3.8-flash", "tokens": {"input_tokens": 1000, "output_tokens": 100}}),
                encoding="utf-8",
            )
            old_c = estimate_run_cost(old_dir)
            self.assertFalse(old_c["thinking_recorded"])


if __name__ == "__main__":
    unittest.main()

"""Server fixes. Made-up data only."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import anyio

from app.api import routes_review
from app.api.export import _persist_export_file
from sds_core.runtime import trace
from sds_core.runtime.models.local import OllamaLocalModel
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel
from tests.test_review_and_files import _make_pdf_bytes, _sds_page


class ExportFileTest(unittest.TestCase):
    def test_a_repeat_export_keeps_the_earlier_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _persist_export_file(Path(td), "made_up.xlsx", b"one")
            _persist_export_file(Path(td), "made_up.xlsx", b"two")
            saved = sorted((p.name, p.read_bytes()) for p in (Path(td) / "exports").iterdir())
        self.assertEqual(saved, [("made_up.xlsx", b"one"), ("made_up_2.xlsx", b"two")])


class _StopWatchingModel(AgentModel):
    """Records what the run wired into stop_check, then presses Stop and asks again."""

    stop_check: Any = None

    def __init__(self, run_dir: Path) -> None:
        super().__init__(replies=["not json"])
        self.run_dir = run_dir
        self.seen: list[bool] = []

    def generate(self, *args: Any, **kwargs: Any) -> Any:
        if self.stop_check is not None:
            self.seen.append(self.stop_check())
            (self.run_dir / "STOP").write_text("x", encoding="utf-8")
            self.seen.append(self.stop_check())
        return super().generate(*args, **kwargs)


def _pdf(folder: Path) -> Path:
    path = folder / "made_up.pdf"
    path.write_bytes(_make_pdf_bytes([_sds_page("Made Up Cleaner")]))
    return path


class Task278MissingTest(unittest.TestCase):
    def test_a_run_wires_stop_into_the_rate_limit_wait(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            model = _StopWatchingModel(Path(td))
            run_extraction([_pdf(Path(td))], model, run_dir=Path(td), db_path=None, trace_path=None)
        self.assertEqual(model.seen[:2], [False, True])

    def test_trace_appends_take_the_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td, patch.object(trace, "_APPEND_LOCK", MagicMock()) as lock:
            trace.TraceWriter(Path(td) / "t.jsonl").log(run_id="r", step="s", file_hash="h")
        lock.__enter__.assert_called_once()


    def test_export_warning_header_accepts_a_non_latin_1_name(self) -> None:
        def _export(*args: Any, warnings_out: list[str], **kwargs: Any) -> tuple[bytes, str, str]:
            warnings_out.append("\u88fd\u54c1.pdf has no value")
            return b"x", "application/octet-stream", "made_up.xlsx"

        store = SimpleNamespace(log_activity=lambda *args, **kwargs: None)
        manager = SimpleNamespace(store=store, settings=SimpleNamespace(data_dir=Path(".")))
        with patch.object(routes_review, "export_run", _export), patch.object(
            routes_review, "_manager", return_value=manager
        ):
            payload = SimpleNamespace(mode="ready_only", format="xlsx")
            response = anyio.run(routes_review.export_run_route, "r", payload, None, "u")
        self.assertIn("has no value", response.headers["X-Export-Warnings"])

    def test_an_ollama_error_chunk_is_an_error(self) -> None:
        body = io.BytesIO(b'{"error": "model crashed"}\n')
        model = OllamaLocalModel(model_name="made-up", host_url="http://127.0.0.1:9", context_size=2048)
        with patch("urllib.request.urlopen", return_value=body), self.assertRaises(RuntimeError):
            model.generate([{"role": "user", "content": "made up"}])


if __name__ == "__main__":
    unittest.main()

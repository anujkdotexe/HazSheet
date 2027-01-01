"""Tests for run_end_status, user_stopped in run_summary.json, and all three worker end-status mappings."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from app.api.runs import RunManager
from app.api.settings import AppSettings
from app.api.store import AppStore
from sds_core.a2a.task_worker import TaskJob, _update_app_run_status_from_summary
from sds_core.runtime.run import summary as run_summary_mod
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel


def _make_pdf(path: Path, text: str) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 720, text)
    c.drawString(72, 700, "Made-up filler text so the page reads as a text page without OCR.")
    c.showPage()
    c.save()


def _valid_sds_reply(title: str) -> str:
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {"value": title, "as_written": title, "page": 1, "quote": f"Product name: {title}", "basis": "explicit"},
            "manufacturers": [],
            "suppliers": [],
            "languages": [],
            "jurisdiction": {"value": "US", "as_written": "US", "page": 1, "quote": "US", "basis": "explicit"},
            "jurisdiction_source": None,
            "revision_date": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
        }
    )


def _seed_store_run(
    store: AppStore,
    data_dir: Path,
    *,
    run_id: str = "run-1",
    user_id: str = "u1",
    file_name: str = "a.pdf",
) -> tuple[dict[str, Any], Path]:
    store.set_password(user_id, "pass-word-1")
    batch = store.create_batch(user_id)
    store.add_batch_files(
        batch["batch_id"],
        user_id,
        [{"file_id": "f1", "name": file_name, "size_bytes": 100, "sha256": "abc"}],
    )
    run_dir = data_dir / "runs" / run_id
    inputs_dir = run_dir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    _make_pdf(inputs_dir / file_name, "Safety Data Sheet\nProduct name: Sample\nManufacturer: Sample Labs\n29 CFR 1910.1200\nRevision Date: 02/20/2026\n")
    run = store.try_create_run(
        run_id=run_id,
        user_id=user_id,
        batch_id=batch["batch_id"],
        model_name="fake-local",
        prompt_version="v1",
        context_size=8192,

        has_list=False,
        files=[{"file_id": "f1", "name": file_name, "rel_input_path": f"inputs/{file_name}", "sha256": "abc"}],
    )
    return run, run_dir


class TestRunEndStatus(unittest.TestCase):
    """Verify run_summary.json user_stopped and consistent end-status mapping across all workers."""

    def test_run_end_status_rules_including_not_done_budget_and_stop(self) -> None:
        self.assertEqual(
            run_summary_mod.run_end_status(
                {"budget_stopped": True, "user_stopped": True, "stopped_early": True, "counts_per_status": {"Not Done": 1}},
                stop_file_exists=True,
            ),
            ("stopped", "Spending limit reached."),
        )
        self.assertEqual(
            run_summary_mod.run_end_status(
                {"budget_stopped": False, "user_stopped": True, "stopped_early": True, "counts_per_status": {"Not Done": 1}},
                stop_file_exists=True,
            ),
            ("stopped", "Run stopped by user."),
        )
        self.assertEqual(
            run_summary_mod.run_end_status(
                {"budget_stopped": False, "user_stopped": False, "stopped_early": True, "counts_per_status": {"Not Done": 1}},
                stop_file_exists=False,
            ),
            ("failed", "Run stopped early after repeated model failures."),
        )
        self.assertEqual(
            run_summary_mod.run_end_status(
                {"budget_stopped": False, "user_stopped": False, "stopped_early": False, "counts_per_status": {"Ready": 1, "Not Done": 1}},
                stop_file_exists=False,
            ),
            ("failed", "Run finished with incomplete files."),
        )
        # STOP written after the last file (user_stopped=False in summary) keeps finished.
        self.assertEqual(
            run_summary_mod.run_end_status(
                {"budget_stopped": False, "user_stopped": False, "stopped_early": False, "counts_per_status": {"Ready": 1}},
                stop_file_exists=True,
            ),
            ("finished", "Run completed."),
        )

    def test_full_run_worker_with_not_done_is_failed_and_uses_helper(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            settings = AppSettings(data_dir=data_dir)
            with AppStore(data_dir / "app.sqlite") as store:
                run, run_dir = _seed_store_run(store, data_dir, run_id="run-full")
                mgr = RunManager(settings=settings, store=store, model_factory=lambda: AgentModel(replies=[]))

                def _fake_extract(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
                    (run_dir / "run_summary.json").write_text(
                        json.dumps(
                            {
                                "counts_per_status": {"Ready": 0, "Not Done": 1},
                                "not_done_count": 1,
                                "incomplete": True,
                                "stopped_early": False,
                                "budget_stopped": False,
                                "user_stopped": False,
                            }
                        ),
                        encoding="utf-8",
                    )
                    return []

                with (
                    patch("app.api.runs.run_extraction", side_effect=_fake_extract),
                    patch("app.api.runs.sync_run_review_records"),
                    patch("app.api.runs.run_end_status", wraps=run_summary_mod.run_end_status) as spy_helper,
                ):
                    mgr._launch_thread(run, AgentModel(replies=[]))
                    mgr.join_all(timeout=5.0)

                spy_helper.assert_called_once()
                saved = store.get_run("run-full", "u1")
                assert saved is not None
                self.assertEqual(saved["status"], "failed")
                self.assertEqual(saved["message"], "Run finished with incomplete files.")

    def test_rerun_worker_uses_helper_and_keeps_finished_if_stop_after_last_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            settings = AppSettings(data_dir=data_dir)
            with AppStore(data_dir / "app.sqlite") as store:
                run, run_dir = _seed_store_run(store, data_dir, run_id="run-rerun")
                mgr = RunManager(settings=settings, store=store, model_factory=lambda: AgentModel(replies=[]))
                (run_dir / "records.json").write_text("[]", encoding="utf-8")
                (run_dir / "run_summary.json").write_text(
                    json.dumps({"counts_per_status": {"Ready": 1}, "files": [{"file_number": 1, "status": "Ready"}]}),
                    encoding="utf-8",
                )

                def _fake_extract(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
                    (run_dir / "run_summary.json").write_text(
                        json.dumps(
                            {
                                "counts_per_status": {"Ready": 1},
                                "not_done_count": 0,
                                "incomplete": False,
                                "stopped_early": False,
                                "budget_stopped": False,
                                "user_stopped": False,
                                "files": [{"file_number": 1, "status": "Ready"}],
                            }
                        ),
                        encoding="utf-8",
                    )
                    # Simulate STOP pressed after the last file finished.
                    (run_dir / "STOP").write_text("stop", encoding="utf-8")
                    return [{"file_name": "a.pdf", "status": "Ready"}]

                with (
                    patch("app.api.runs.run_extraction", side_effect=_fake_extract),
                    patch("app.api.runs.sync_run_review_records"),
                    patch("app.api.runs.run_end_status", wraps=run_summary_mod.run_end_status) as spy_helper,
                ):
                    mgr._launch_single_file_thread(
                        run,
                        AgentModel(replies=[]),
                        target_pdf=run_dir / "inputs" / "a.pdf",
                        file_name="a.pdf",
                        file_id="f1",
                        file_sha256="abc",
                        file_number=1,
                    )
                    mgr.join_all(timeout=5.0)

                spy_helper.assert_called_once()
                saved = store.get_run("run-rerun", "u1")
                assert saved is not None
                self.assertEqual(saved["status"], "finished")

    def test_a2a_worker_with_not_done_is_failed_and_uses_helper(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            with AppStore(data_dir / "app.sqlite") as store:
                run, run_dir = _seed_store_run(store, data_dir, run_id="run-a2a")
                (run_dir / "run_summary.json").write_text(
                    json.dumps(
                        {
                            "counts_per_status": {"Not Done": 1},
                            "not_done_count": 1,
                            "incomplete": True,
                            "stopped_early": False,
                            "budget_stopped": False,
                            "user_stopped": False,
                        }
                    ),
                    encoding="utf-8",
                )
                job = TaskJob(
                    task_id="task-1",
                    run_id="run-a2a",
                    run_dir=run_dir,
                    paths=[],
                    req_id=1,
                    app_store=store,
                    app_run=run,
                )
                with patch(
                    "sds_core.a2a.task_worker.run_end_status",
                    wraps=run_summary_mod.run_end_status,
                ) as spy_helper:
                    _update_app_run_status_from_summary(job)

                spy_helper.assert_called_once()
                saved = store.get_run("run-a2a", "u1")
                assert saved is not None
                self.assertEqual(saved["status"], "failed")
                self.assertEqual(saved["message"], "Run finished with incomplete files.")

    def test_stop_mid_run_and_stop_after_last_file_in_run_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdf1 = root / "a.pdf"
            pdf2 = root / "b.pdf"
            text = "Safety Data Sheet Product name: Alpha US"
            _make_pdf(pdf1, text)
            _make_pdf(pdf2, text)

            # Case 1: STOP written during file 1 -> file 2 is Not Done, user_stopped=True.
            run_dir_mid = root / "run_mid"
            run_dir_mid.mkdir()

            class _StopOnFirstCallModel(AgentModel):
                def generate(self, *args: Any, **kwargs: Any) -> Any:
                    res = super().generate(*args, **kwargs)
                    (run_dir_mid / "STOP").write_text("stop", encoding="utf-8")
                    return res

            model_mid = _StopOnFirstCallModel(replies=[_valid_sds_reply("Alpha"), _valid_sds_reply("Beta")])
            run_extraction([pdf1, pdf2], model_mid, run_dir=run_dir_mid, run_id="mid")
            summary_mid = json.loads((run_dir_mid / "run_summary.json").read_text(encoding="utf-8"))
            self.assertTrue(summary_mid["user_stopped"])
            self.assertEqual(
                run_summary_mod.run_end_status(summary_mid, stop_file_exists=True),
                ("stopped", "Run stopped by user."),
            )

            # Case 2: STOP written after last file -> user_stopped=False, status=finished.
            run_dir_after = root / "run_after"
            run_dir_after.mkdir()
            model_after = AgentModel(replies=[_valid_sds_reply("Alpha")])
            run_extraction([pdf1], model_after, run_dir=run_dir_after, run_id="after")
            (run_dir_after / "STOP").write_text("stop", encoding="utf-8")
            summary_after = json.loads((run_dir_after / "run_summary.json").read_text(encoding="utf-8"))
            self.assertFalse(summary_after["user_stopped"])
            self.assertEqual(
                run_summary_mod.run_end_status(summary_after, stop_file_exists=True),
                ("finished", "Run completed."),
            )

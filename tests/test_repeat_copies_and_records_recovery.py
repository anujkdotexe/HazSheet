"""Regression tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from agent_core import atomic_io
from app.api.review import sync_run_review_records
from app.api.runs import RunManager
from app.api.settings import AppSettings
from app.api.store import AppStore
from sds_core.runtime.run.context import default_run_reuse_keys
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.store.state import StateStore
from tests.agent_replies import AgentModel


def _make_pdf(path: Path, pages: list[str]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    for text in pages:
        for idx, line in enumerate(text.splitlines()):
            c.drawString(72, 720 - idx * 14, line)
        c.showPage()
    c.save()


def _valid_sds_reply(title: str, quote: str) -> str:
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {"value": title, "as_written": title, "page": 1, "quote": quote, "basis": "explicit"},
            "manufacturers": [],
            "suppliers": [],
            "languages": [],
            "jurisdiction": {"value": "US", "as_written": "US", "page": 1, "quote": "US", "basis": "explicit"},
            "jurisdiction_source": None,
            "revision_date": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
        }
    )


def _seed_two_same_named_uploads(
    store: AppStore,
    data_dir: Path,
    *,
    run_id: str = "run-same-name",
    user_id: str = "u1",
    sha1: str = "hash-upload-1",
    sha2: str = "hash-upload-2",
) -> tuple[dict[str, Any], Path]:
    store.set_password(user_id, "pass-word-1")
    batch = store.create_batch(user_id)
    f1 = f"{run_id}-f1"
    f2 = f"{run_id}-f2"
    store.add_batch_files(
        batch["batch_id"],
        user_id,
        [
            {"file_id": f1, "name": "dup.pdf", "size_bytes": 100, "sha256": sha1},
            {"file_id": f2, "name": "dup.pdf", "size_bytes": 110, "sha256": sha2},
        ],
    )
    run_dir = data_dir / "runs" / run_id
    (run_dir / "inputs").mkdir(parents=True, exist_ok=True)
    run = store.try_create_run(
        run_id=run_id,
        user_id=user_id,
        batch_id=batch["batch_id"],
        model_name="fake-local",
        prompt_version="v1",
        context_size=8192,

        has_list=False,
        files=[
            {"file_id": f1, "name": "dup.pdf", "rel_input_path": "inputs/1/dup.pdf", "sha256": sha1},
            {"file_id": f2, "name": "dup.pdf", "rel_input_path": "inputs/2/dup.pdf", "sha256": sha2},
        ],
    )
    store.update_run_status(run_id, "finished")
    return run, run_dir


class TestItems23To25(unittest.TestCase):
    """Failing-first tests for items 23 (kit/repeat hash & same-name sync), 24 (atomic records.json & fallback), and 25 (safe rerun)."""

    def test_item23_near_duplicate_repeat_copy_gets_own_file_hash(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dir_a = root / "a"
            dir_b = root / "b"
            dir_a.mkdir()
            dir_b.mkdir()
            pdf1 = dir_a / "dup.pdf"
            pdf2 = dir_b / "dup.pdf"
            body = "SAFETY DATA SHEET\nProduct Name: Alpha Sol\n1. IDENTIFICATION\nUS\n16. OTHER INFORMATION\n"
            _make_pdf(pdf1, [body])
            # Slight spacing difference -> different sha256, same cleaned text (near duplicate).
            _make_pdf(pdf2, [body + "\n   "])

            run_dir = root / "run_near"
            records = run_extraction(
                [pdf1, pdf2],
                AgentModel(replies=[_valid_sds_reply("Alpha Sol", "Product Name: Alpha Sol")]),
                run_dir=run_dir,
                run_id="near-dup",

            )
            self.assertEqual(len(records), 2)
            self.assertTrue(records[0].get("file_hash"))
            self.assertTrue(records[1].get("file_hash"))
            self.assertNotEqual(records[0]["file_hash"], records[1]["file_hash"])

    def test_item23_same_name_kit_parts_and_ambiguous_old_records(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            with AppStore(data_dir / "app.sqlite") as store:
                run, run_dir = _seed_two_same_named_uploads(store, data_dir)
                # Kit on upload 1 (pages 1-2, 3-4, plus Kit summary page 1-4) + upload 2 (page 1-2), all with file_hash.
                records = [
                    {"file_name": "dup.pdf", "file_hash": "hash-upload-1", "page_from": 1, "page_to": 2, "status": "Needs Review", "title": {"value": "Part A"}},
                    {"file_name": "dup.pdf", "file_hash": "hash-upload-1", "page_from": 3, "page_to": 4, "status": "Needs Review", "title": {"value": "Part B"}},
                    {"file_name": "dup.pdf", "file_hash": "hash-upload-1", "page_from": 1, "page_to": 4, "status": "Needs Review", "case_type": "Kit", "kit_components": [{"title": "Part A"}, {"title": "Part B"}], "title": {"value": "Kit AB"}},
                    {"file_name": "dup.pdf", "file_hash": "hash-upload-2", "page_from": 1, "page_to": 2, "status": "Ready", "title": {"value": "Upload 2"}},
                ]
                (run_dir / "records.json").write_text(json.dumps(records), encoding="utf-8")
                synced = sync_run_review_records(store, run=run, run_dir=run_dir)
                self.assertEqual([r["file_id"] for r in synced], ["run-same-name-f1", "run-same-name-f1", "run-same-name-f1", "run-same-name-f2"])

                # Old records without file_hash on ambiguous same-named uploads: attach to first candidate and log warning.
                run2, run_dir2 = _seed_two_same_named_uploads(store, data_dir, run_id="run-old-ambig", user_id="u2")
                old_records = [
                    {"file_name": "dup.pdf", "page_from": 1, "page_to": 2, "status": "Ready", "title": {"value": "Old 1"}},
                    {"file_name": "dup.pdf", "page_from": 3, "page_to": 4, "status": "Ready", "title": {"value": "Old 1 Part 2"}},
                ]
                (run_dir2 / "records.json").write_text(json.dumps(old_records), encoding="utf-8")
                with self.assertLogs("app.api.review", level="WARNING") as cm:
                    synced2 = sync_run_review_records(store, run=run2, run_dir=run_dir2)
                self.assertEqual([r["file_id"] for r in synced2], ["run-old-ambig-f1", "run-old-ambig-f1"])
                self.assertTrue(any("ambiguous" in msg.lower() for msg in cm.output))

    def test_item24_truncated_records_json_falls_back_to_state_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            with AppStore(data_dir / "app.sqlite") as store:
                run, run_dir = _seed_two_same_named_uploads(store, data_dir, run_id="run-trunc")
                with StateStore(run_dir / "state.sqlite") as st:
                    st.save_result(
                        run_id="run-trunc",
                        file_hash="hash-upload-1",
                        file_name="dup.pdf",
                        model_name="fake-local",
                        prompt_version="v1",
                        context_size=8192,

                        code_ref_hash="c1",
                        status="Ready",
                        record_dict={"file_name": "dup.pdf", "file_hash": "hash-upload-1", "page_from": 1, "page_to": 1, "status": "Ready", "title": {"value": "Recovered"}},
                    )
                (run_dir / "records.json").write_text('[{"file_name": "dup.pdf", "truncated": ', encoding="utf-8")

                with self.assertLogs("app.api.review", level="WARNING") as cm:
                    synced = sync_run_review_records(store, run=run, run_dir=run_dir)
                self.assertEqual(len(synced), 1)
                self.assertEqual(synced[0]["current_record"]["title"]["value"], "Recovered")
                self.assertTrue(any("falling back" in msg.lower() or "state.sqlite" in msg.lower() for msg in cm.output))

    def test_item24_atomic_write_leaves_old_records_json_on_replace_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rec_path = root / "records.json"
            rec_path.write_text('[{"keep": "old"}]', encoding="utf-8")

            with (
                patch.object(atomic_io.os, "replace", side_effect=OSError("disk full")),
                self.assertRaises(OSError),
            ):
                atomic_io.atomic_write_json(rec_path, [{"keep": "new"}])
            self.assertEqual(json.loads(rec_path.read_text(encoding="utf-8")), [{"keep": "old"}])
            # No leftover .tmp files in directory.
            self.assertEqual(list(root.glob("*.tmp")), [])

    def test_item25_failed_rerun_preserves_state_and_human_edits_and_success_replaces(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            settings = AppSettings(data_dir=data_dir)
            with AppStore(data_dir / "app.sqlite") as store:
                store.set_password("u1", "pass-word-1")
                batch = store.create_batch("u1")
                store.add_batch_files(
                    batch["batch_id"],
                    "u1",
                    [{"file_id": "f1", "name": "a.pdf", "size_bytes": 100, "sha256": "sha-a"}],
                )
                run_dir = data_dir / "runs" / "run-rerun-safe"
                (run_dir / "inputs").mkdir(parents=True, exist_ok=True)
                pdf_path = run_dir / "inputs" / "a.pdf"
                _make_pdf(pdf_path, ["SAFETY DATA SHEET\nProduct Name: Original\n1. IDENTIFICATION\nUS\n"])
                fake_model = AgentModel(replies=[])
                prompt_version, _ = default_run_reuse_keys()
                run = store.try_create_run(
                    run_id="run-rerun-safe",
                    user_id="u1",
                    batch_id=batch["batch_id"],
                    model_name=fake_model.model_name,
                    prompt_version=prompt_version,
                    context_size=None,

                    has_list=False,
                    files=[{"file_id": "f1", "name": "a.pdf", "rel_input_path": "inputs/a.pdf", "sha256": "sha-a"}],
                )
                orig_rec = {"file_name": "a.pdf", "file_hash": "sha-a", "page_from": 1, "page_to": 1, "status": "Needs Review", "title": {"value": "Original"}}
                with StateStore(run_dir / "state.sqlite") as st:
                    st.save_result(
                        run_id="run-rerun-safe",
                        file_hash="sha-a",
                        file_name="a.pdf",
                        model_name=fake_model.model_name,
                        prompt_version=prompt_version,
                        context_size=None,

                        code_ref_hash="c1",
                        status="Needs Review",
                        record_dict=orig_rec,
                    )
                (run_dir / "records.json").write_text(json.dumps([orig_rec]), encoding="utf-8")
                (run_dir / "run_summary.json").write_text(
                    json.dumps({"counts_per_status": {"Needs Review": 1}, "files": [{"file_number": 1, "status": "Needs Review"}]}),
                    encoding="utf-8",
                )
                synced = sync_run_review_records(store, run=run, run_dir=run_dir)
                rec_id = synced[0]["record_id"]
                edited = store.update_review_record_cas(
                    record_id=rec_id,
                    user_id="u1",
                    expected_version=1,
                    current_record_json=json.dumps({**orig_rec, "title": {"value": "Human Edited"}}),
                    lifecycle="In review",
                    flagged_checks_json="[]",
                    last_note="human edit",
                    now_iso="2026-01-01T00:01:00+00:00",
                    event_type="edit",
                    field_name="title",
                    old_value_json=json.dumps("Original"),
                    new_value_json=json.dumps("Human Edited"),
                )
                assert edited is not None
                store.update_run_status("run-rerun-safe", "finished")

                mgr = RunManager(settings=settings, store=store, model_factory=lambda: AgentModel(replies=[]))

                # 1. Failed rerun (replace_edits=True) must restore state.sqlite and preserve human edits.
                with patch("app.api.runs.run_extraction", side_effect=RuntimeError("model down")):
                    mgr.rerun_file("run-rerun-safe", "f1", "u1", confirm=True, replace_edits=True)
                    mgr.join_all(timeout=5.0)

                after_fail = store.get_review_record(rec_id, "u1")
                assert after_fail is not None
                self.assertEqual(json.loads(after_fail["current_record_json"])["title"]["value"], "Human Edited")
                self.assertEqual(len(store.list_review_events(rec_id, "u1")), 1)
                with StateStore(run_dir / "state.sqlite") as st:
                    row = st._conn.execute(
                        "SELECT status FROM extractions WHERE run_id = ? AND file_hash = ?",
                        ("run-rerun-safe", "sha-a"),
                    ).fetchone()
                    self.assertIsNotNone(row)

                # 2. Successful rerun (replace_edits=True) replaces old record and human edits.
                new_rec = {"file_name": "a.pdf", "file_hash": "sha-a", "page_from": 1, "page_to": 1, "status": "Ready", "title": {"value": "Fresh Model"}}
                def _ok_rerun(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
                    (run_dir / "run_summary.json").write_text(
                        json.dumps({"counts_per_status": {"Ready": 1}, "not_done_count": 0, "incomplete": False, "stopped_early": False, "budget_stopped": False, "user_stopped": False, "files": [{"file_number": 1, "status": "Ready"}]}),
                        encoding="utf-8",
                    )
                    return [new_rec]

                with patch("app.api.runs.run_extraction", side_effect=_ok_rerun):
                    mgr.rerun_file("run-rerun-safe", "f1", "u1", confirm=True, replace_edits=True)
                    mgr.join_all(timeout=5.0)

                rows_after_ok = store.list_review_records("run-rerun-safe", "u1")
                self.assertEqual(len(rows_after_ok), 1)
                after_ok = rows_after_ok[0]
                self.assertEqual(json.loads(after_ok["current_record_json"])["title"]["value"], "Fresh Model")
                self.assertEqual(store.list_review_events(after_ok["record_id"], "u1"), [])

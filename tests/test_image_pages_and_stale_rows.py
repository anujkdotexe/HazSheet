"""Image pages, stale review rows, list edits and the smaller Ready-path gaps. Made-up data only."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from PIL import Image
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from app.api.review import _apply_field_edit
from sds_core.extract import fields as f
from sds_core.read import pdf_reader
from sds_core.runtime.repeats.similar_files import find_possible_repeat
from sds_core.runtime.store.app_store import AppStore
from sds_core.runtime.store.review_sync import (
    stamp_file_ids,
    sync_run_review_records_to_store,
)
from sds_core.runtime.store.state import StateStore

_TYPED = [f"Typed line {i} of a made-up safety data sheet header block for the image page." for i in range(5)]


def _image_pdf(path: Path, lines: list[str]) -> None:
    """One page fully covered by an image, with optional typed text on top."""
    buffer = io.BytesIO()
    Image.new("RGB", (100, 130), "white").save(buffer, format="PNG")
    buffer.seek(0)
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawImage(ImageReader(buffer), 0, 0, width=letter[0], height=letter[1])
    for number, line in enumerate(lines):
        c.drawString(40, 700 - 16 * number, line)
    c.showPage()
    c.save()


def _value(text: str, quote: str, **kw: Any) -> f.Value:
    return f.Value(value=text, as_written=text, page=1, quote=quote, **kw)


def _record_dict(name: str, pages: tuple[int, int], **extra: Any) -> dict[str, Any]:
    return {"file_name": name, "page_from": pages[0], "page_to": pages[1], "status": "Needs Review",
            "file_hash": "a" * 64, "review_origins": [], **extra}


class StaleRowsAndKeysTest(unittest.TestCase):
    def _sync(self, store: AppStore, run_dir: Path, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        (run_dir / "records.json").write_text(json.dumps(records), encoding="utf-8")
        run = {"run_id": "run_x", "user_id": "u1", "files": [{"file_id": "f1", "name": "a.pdf", "sha256": "a" * 64}]}
        sync_run_review_records_to_store(store, run=run, run_dir=run_dir)
        return store.list_review_records("run_x", "u1")

    def test_rows_a_rerun_no_longer_has_are_removed_or_flagged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AppStore(Path(td) / "app.sqlite")
            try:
                first = [_record_dict("a.pdf", (1, 2)), _record_dict("a.pdf", (3, 4))]
                rows = self._sync(store, Path(td), first)
                self.assertEqual(len(rows), 2)
                self.assertEqual(len(self._sync(store, Path(td), [_record_dict("a.pdf", (1, 4))])), 1)
                rows = self._sync(store, Path(td), first)
                store._conn.execute("UPDATE review_records SET lifecycle = 'Approved' WHERE page_from = 3")
                store._conn.commit()
                rows = self._sync(store, Path(td), [_record_dict("a.pdf", (1, 4))])
                kept = {(r["page_from"], r["page_to"]): r["rerun_conflict"] for r in rows}
                self.assertEqual({k: bool(v) for k, v in kept.items()}, {(1, 4): False, (3, 4): True})
            finally:
                store.close()

    def test_each_record_is_stamped_with_the_upload_it_came_from(self) -> None:
        files = [{"file_id": "f1"}, {"file_id": "f2"}]
        records = [{"file_number": 2}, {"file_number": 1}]
        stamp_file_ids(records, files)
        self.assertEqual([r["file_id"] for r in records], ["f2", "f1"])
        listed = [{"file_number": 2}]
        stamp_file_ids(listed, files, {"results": [{"status": "missing"}, {"status": "found", "path": "in/0001_f2/a.pdf"}]})
        self.assertEqual(listed[0]["file_id"], "f2")

    def test_a_new_model_replaces_the_saved_result_and_old_databases_show_one_row(self) -> None:
        with tempfile.TemporaryDirectory() as td, StateStore(Path(td) / "state.sqlite") as state:
            state.save_result("r", "h", "a.pdf", "model-one", "p1", "Ready", {"v": 1})
            state.save_result("r", "h", "a.pdf", "model-two", "p1", "Ready", {"v": 2})
            self.assertEqual(state._conn.execute("SELECT COUNT(*) FROM extractions").fetchone()[0], 1)
            state._conn.execute(
                "INSERT INTO extractions (run_id, file_hash, file_name, model_name, prompt_version, status, record_json, updated_at)"
                " VALUES ('r', 'h', 'a.pdf', 'old', 'p0', 'Ready', '{\"v\": 0}', '2000-01-01')"
            )
            self.assertEqual([json.loads(r[3]) for r in state.list_run_extractions("r")], [{"v": 2}])


class ListEditEvidenceTest(unittest.TestCase):
    def test_removing_the_first_item_keeps_the_second_items_evidence(self) -> None:
        items = [{"value": "A", "page": 1, "quote": "Manufacturer: A"}, {"value": "B", "page": 2, "quote": "Manufacturer: B"}]
        record = {"manufacturers": items}
        edited, _, _ = _apply_field_edit(dict(record), record, field_name="manufacturers", new_value=["B"])
        self.assertEqual((edited["manufacturers"][0]["page"], edited["manufacturers"][0]["quote"]), (2, "Manufacturer: B"))
        renamed, _, _ = _apply_field_edit(dict(record), record, field_name="manufacturers", new_value=["C", "B"])
        first = renamed["manufacturers"][0]
        self.assertEqual((first["page"], first["quote"], first["basis"]), (None, None, "assigned"))


class OlderRecordTest(unittest.TestCase):
    def test_a_record_saved_with_a_retired_field_still_opens(self) -> None:
        saved = f.SdsRecord(file_name="a.pdf", page_from=1, page_to=2).to_dict()
        record = f.SdsRecord.from_dict({**saved, "excluded_pages": [3], "boundary_verdict": "unclear"})
        self.assertEqual(record.boundary_verdict, "unclear")
        self.assertNotIn("excluded_pages", record.to_dict())


class SmallerReadyPathTest(unittest.TestCase):
    def test_a_reordered_copy_is_a_possible_repeat(self) -> None:
        shingles = {("a", "b"), ("b", "c")}
        identity = {"product": {"demo"}}
        with patch("sds_core.runtime.repeats.similar_files.same_identity", return_value=True):
            best = find_possible_repeat({}, shingles, identity, [({"file_number": 1}, set(shingles), identity)])
        self.assertEqual(best, ({"file_number": 1}, 1.0))



if __name__ == "__main__":
    unittest.main()

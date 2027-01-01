"""(Meta effective limits, invisible chars, undo Exported)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api.app import create_app
from app.api.review import ReviewValidationError, edit_review_record, undo_review_record
from app.api.settings import AppSettings
from app.api.store import AppStore
from tests.agent_replies import AgentModel


def _sample_record_json(title: str = "Alpha Cleaner") -> str:
    return json.dumps(
        {
            "file_name": "alpha.pdf",
            "page_from": 1,
            "page_to": 1,
            "doc_type": "SDS",
            "title": {"value": title, "as_written": title, "page": 1, "quote": f"Product: {title}", "basis": "explicit"},
            "manufacturers": [],
            "suppliers": [],
            "languages": [{"value": "English", "as_written": "English", "page": 1, "quote": "English", "basis": "explicit"}],
            "jurisdiction": {"value": "United States", "as_written": "United States", "page": 1, "quote": "US", "basis": "explicit"},
            "revision_date": {"value": "2026-01-01", "as_written": "2026-01-01", "page": 1, "quote": "2026-01-01", "basis": "explicit"},
            "version_number": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
            "numbers": [],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": None,
            "format_type": "16-section",
            "sections_found": 16,
            "incomplete": False,
            "status": "Needs Review",
            "review_reasons": ["Missing manufacturer"],
            "review_origins": [],
        }
    )


class TestTask227Audit(unittest.TestCase):
    """Audit fixes for meta effective limit, invisible chars in edits, and Exported undo."""

    def test_meta_returns_effective_monthly_limit_and_default_budget_from_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            with AppStore(data_dir / "app.sqlite") as store:
                store.set_password("alice", "AlicePass123!")
                store.set_role("alice", "admin")  # only an Admin sets the shared limits

            settings = AppSettings(data_dir=data_dir)
            with patch.dict(os.environ, {"SDS_MONTHLY_LIMIT_USD": "25.0"}, clear=False):
                app = create_app(settings, model_factory=lambda: AgentModel(replies=[]))
                with TestClient(app, base_url="http://127.0.0.1:8000") as client:
                    r_login = client.post("/api/session", json={"user_id": "alice", "password": "AlicePass123!"})
                    self.assertEqual(r_login.status_code, 200)

                    # Save stricter monthly limit (10.0 < env 25.0) and default run budget (1.75)
                    r_put = client.put(
                        "/api/settings",
                        json={"monthly_limit_usd": 10.0, "default_run_budget_usd": 1.75},
                    )
                    self.assertEqual(r_put.status_code, 200)

                    r_meta = client.get("/api/meta")
                    self.assertEqual(r_meta.status_code, 200)
                    meta_settings = r_meta.json()["settings"]
                    self.assertEqual(meta_settings["monthly_limit_usd"], 10.0)
                    self.assertEqual(meta_settings["default_budget_usd"], 1.75)

    def test_edit_and_undo_reject_invisible_bidi_chars_and_exported_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            run_dir = data_dir / "runs" / "run_1"
            run_dir.mkdir(parents=True)
            with AppStore(data_dir / "app.sqlite") as store:
                store.set_password("alice", "AlicePass123!")
                batch = store.create_batch(user_id="alice")
                store.try_create_run(
                    run_id="run_1",
                    user_id="alice",
                    batch_id=batch["batch_id"],
                    model_name="test-model",
                    prompt_version="v1",
                    context_size=None,

                    has_list=False,
                    budget_usd=None,
                    files=[],
                )
                store.upsert_synced_review_record(
                    record_id="rec_1",
                    run_id="run_1",
                    user_id="alice",
                    unit_key="alpha.pdf:1-1",
                    seq=1,
                    file_id="f1",
                    file_name="alpha.pdf",
                    page_from=1,
                    page_to=1,
                    record_json=_sample_record_json(),
                    system_status="Needs Review",
                    flagged_checks_json="[]",
                    now_iso="2026-01-01T00:00:00Z",
                )

                # Invisible bidi override (U+202E) in edited value must be rejected with 400.
                with self.assertRaises(ReviewValidationError) as ctx:
                    edit_review_record(
                        store,
                        record_id="rec_1",
                        user_id="alice",
                        data_dir=data_dir,
                        field_name="title",
                        value="Safe\u202eName",
                        expected_version=1,
                    )
                self.assertEqual(ctx.exception.status_code, 400)

                # Valid edit succeeds, then marking Exported refuses undo (read-only).
                edited = edit_review_record(
                    store,
                    record_id="rec_1",
                    user_id="alice",
                    data_dir=data_dir,
                    field_name="title",
                    value="Clean Name",
                    expected_version=1,
                )
                store.update_review_record_cas(
                    record_id="rec_1",
                    user_id="alice",
                    expected_version=edited["version"],
                    current_record_json=json.dumps(edited["current_record"]),
                    lifecycle="Exported",
                    flagged_checks_json="[]",
                    last_note=None,
                    now_iso="2026-01-01T00:01:00Z",
                    event_type="lifecycle",
                    field_name="lifecycle",
                    old_value_json='"Not reviewed"',
                    new_value_json='"Exported"',
                )
                with self.assertRaises(ReviewValidationError) as undo_ctx:
                    undo_review_record(
                        store,
                        record_id="rec_1",
                        user_id="alice",
                        data_dir=data_dir,
                        expected_version=edited["version"] + 1,
                    )
                self.assertEqual(undo_ctx.exception.status_code, 400)
                self.assertEqual(undo_ctx.exception.detail, "Exported records are read-only.")


if __name__ == "__main__":
    unittest.main()

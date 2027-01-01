"""Contract test pinning backend JSON shapes to web/src/__tests__/fixtures/contract/*.json."""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.api import AppSettings, create_app
from app.api.store import AppStore
from sds_core.runtime.store.app_accounts import ROLE_ADMIN
from tests.agent_replies import JudgingModel
from tests.test_review_and_files import (
    _make_pdf_bytes,
    _reply_json,
    _sds_page,
    _wait_run_done,
)
from tests.test_run_budget import _AppClient

_FIXTURE_DIR = Path(__file__).resolve().parent.parent / "web" / "src" / "__tests__" / "fixtures" / "contract"
_ISO_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")
_HEX_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
# Exactly the form of new_run_id(): a looser pattern also ate the "_e" of "_everything.xlsx".
_RUN_ID_RE = re.compile(r"run_\d{8}_\d{6}_[0-9a-f]{6}")


def _normalize_value(val: Any, id_map: dict[str, str], *, key_name: str = "") -> Any:
    if isinstance(val, dict):
        return {k: _normalize_value(v, id_map, key_name=k) for k, v in val.items()}
    if isinstance(val, list):
        return [_normalize_value(item, id_map, key_name=key_name) for item in val]
    if isinstance(val, str):
        if val in id_map:
            return id_map[val]
        if _ISO_TS_RE.match(val):
            return "2026-12-18T12:00:00+00:00"
        if _HEX_HASH_RE.match(val):
            return "0" * 64
        if key_name == "unit_key" and ":" in val:
            prefix, rest = val.split(":", 1)
            if _HEX_HASH_RE.match(prefix):
                return f"{'0' * 64}:{rest}"
        if key_name == "value" and val.startswith("brain-v"):  # a row's read_with: changes with every version
            return "brain-v0|"
        if key_name == "month" and re.match(r"^\d{4}-\d{2}$", val):
            return "2026-12"
        if key_name == "verify_date" and val == datetime.now(UTC).date().strftime("%m/%d/%Y"):
            return "12/18/2026"
        if key_name in ("filename", "download_url") and "run_" in val:
            return _RUN_ID_RE.sub("run_contract_1", val)
    if isinstance(val, int) and key_name == "size_bytes" and val > 5000:
        return 11000
    return val


def _register_ids(id_map: dict[str, str], prefix: str, values: list[str]) -> None:
    for idx, raw in enumerate(values, start=1):
        if raw and raw not in id_map:
            id_map[raw] = f"{prefix}_{idx}"


class TestRunIdNormaliser(unittest.TestCase):
    def test_an_all_digit_suffix_leaves_the_rest_of_the_name(self) -> None:
        name = "review_run_20261219_101500_123456_everything.xlsx"
        self.assertEqual(_normalize_value(name, {}, key_name="filename"), "review_run_contract_1_everything.xlsx")


def _configured_models_env() -> dict[str, str]:
    """Model settings taken from the committed settings fixture, so the test needs no .env."""
    settings = json.loads((_FIXTURE_DIR / "settings_get.json").read_text(encoding="utf-8"))
    names = {p["profile"]: p["model_name"] for p in settings["available_profiles"]}
    return {
        "HOSTED_PROFILE": "groq",
        "HOSTED_BASE_URL": "https://models.example.test/v1",
        "HOSTED_API_KEY": "made-up-key",
        "HOSTED_MODEL_NAME": names["groq"],
        "GEMINI_BASE_URL": "https://models.example.test/v1",
        "GEMINI_API_KEY": "made-up-key",
        "GEMINI_MODEL_NAME": names["gemini"],
        "GROQ_GPTOSS_MODEL_NAME": names["groq_gptoss"],
    }


class TestWebContract(unittest.TestCase):
    def _assert_or_update_fixture(self, name: str, payload: Any, id_map: dict[str, str]) -> None:
        normalized = _normalize_value(payload, id_map)
        path = _FIXTURE_DIR / f"{name}.json"
        rendered = json.dumps(normalized, indent=2, sort_keys=True) + "\n"
        if os.environ.get("UPDATE_CONTRACT") == "1":
            self.assertFalse(os.environ.get("CI"), "UPDATE_CONTRACT must not be set under CI")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(rendered, encoding="utf-8")
            return
        self.assertTrue(
            path.is_file(),
            f"Missing contract fixture {path}. Regenerate with UPDATE_CONTRACT=1.",
        )
        expected = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(
            normalized,
            expected,
            f"Contract drift detected in {name}.json. Regenerate with UPDATE_CONTRACT=1 if intentional.",
        )

    def test_backend_responses_match_web_contract_fixtures(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "SDS_MONTHLY_LEDGER_PATH": str(root / "monthly_spend.jsonl"),
                    "SDS_MONTHLY_LIMIT_USD": "",
                    **_configured_models_env(),
                },
            )
        )
        data_dir = root / "app_data"
        replies = [
            _reply_json("Alpha Product"),
            _reply_json("Beta Needs Review", rev_date=None),
        ]
        replies.append(_reply_json("Alpha Product"))  # alpha_dup.pdf is judged by the agent too
        model_box: dict[str, Any] = {"factory": lambda: JudgingModel(replies=list(replies))}
        settings = AppSettings(data_dir=data_dir, web_dist_dir=root / "missing_dist")
        app = create_app(settings, model_factory=lambda: model_box["factory"]())
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)

        store: AppStore = app.state.store
        store.set_password("owner", "OwnerPass123!")
        client = _AppClient(app)
        signin = client.request("POST", "/api/session", json_body={"user_id": "owner", "password": "OwnerPass123!"})
        self.assertEqual(signin.status_code, 200, signin.text)

        id_map: dict[str, str] = {}

        self._assert_or_update_fixture("session_me", client.request("GET", "/api/session").json(), id_map)
        self._assert_or_update_fixture("meta", client.request("GET", "/api/meta").json(), id_map)

        # Batch + upload + precheck (unknown & estimated)
        b_resp = client.request("POST", "/api/batches")
        self.assertEqual(b_resp.status_code, 201, b_resp.text)
        b_data = b_resp.json()
        batch_id = b_data["batch_id"]
        _register_ids(id_map, "batch_contract", [batch_id])
        self._assert_or_update_fixture("batches_create", b_data, id_map)

        pdf_ready = _make_pdf_bytes([_sds_page("Alpha Product")])
        pdf_review = _make_pdf_bytes([_sds_page("Beta Needs Review", rev_date="")])
        up_resp = client.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[
                ("files", ("alpha.pdf", pdf_ready, "application/pdf")),
                ("files", ("beta.pdf", pdf_review, "application/pdf")),
                ("files", ("alpha_dup.pdf", pdf_ready, "application/pdf")),
            ],
        )
        self.assertEqual(up_resp.status_code, 201, up_resp.text)
        up_data = up_resp.json()
        _register_ids(id_map, "file_contract", [a["file_id"] for a in up_data["added"]])
        self._assert_or_update_fixture("batches_upload", up_data, id_map)

        with patch("app.api.precheck.resolve_configured_model_name", return_value="unpriced-demo"), patch(
            "app.api.precheck.resolve_configured_model_host", return_value="models.example.test"
        ):
            pre_unk = client.request("GET", f"/api/batches/{batch_id}/precheck").json()
        self._assert_or_update_fixture("precheck_unknown", pre_unk, id_map)

        with patch("app.api.precheck.resolve_configured_model_name", return_value="gemini-3.8-flash"), patch(
            "app.api.precheck.resolve_configured_model_host", return_value="models.example.test"
        ):
            pre_est = client.request("GET", f"/api/batches/{batch_id}/precheck").json()
        self._assert_or_update_fixture("precheck_estimated", pre_est, id_map)

        # Start run + wait
        start_resp = client.request("POST", f"/api/batches/{batch_id}/run", json_body={"confirm": True})
        self.assertEqual(start_resp.status_code, 202, start_resp.text)
        start_data = start_resp.json()
        run_id = start_data["run_id"]
        _register_ids(id_map, "run_contract", [run_id])
        self._assert_or_update_fixture("runs_start", start_data, id_map)

        _wait_run_done(client, run_id)

        self._assert_or_update_fixture("runs_list", client.request("GET", "/api/runs").json(), id_map)
        self._assert_or_update_fixture("run_progress_finished", client.request("GET", f"/api/runs/{run_id}").json(), id_map)

        rec_list = client.request("GET", f"/api/runs/{run_id}/review-records").json()
        _register_ids(id_map, "rec_contract", [r["record_id"] for r in rec_list["records"]])
        self._assert_or_update_fixture("review_records_list", rec_list, id_map)

        results_data = client.request("GET", f"/api/runs/{run_id}/results").json()
        self._assert_or_update_fixture("run_results_ready", results_data, id_map)

        by_name = {r["file_name"]: r for r in rec_list["records"]}
        alpha_rec = by_name["alpha.pdf"]
        beta_rec = by_name["beta.pdf"]
        dup_rec = by_name["alpha_dup.pdf"]

        self._assert_or_update_fixture(
            "review_record_ready",
            client.request("GET", f"/api/records/{alpha_rec['record_id']}").json(),
            id_map,
        )
        self._assert_or_update_fixture(
            "review_record_needs_review",
            client.request("GET", f"/api/records/{beta_rec['record_id']}").json(),
            id_map,
        )

        edited = client.request(
            "POST",
            f"/api/records/{alpha_rec['record_id']}/edit",
            json_body={"field": "title", "value": "Alpha Edited", "version": alpha_rec["version"]},
        ).json()
        self._assert_or_update_fixture("review_record_edit", edited, id_map)

        undone = client.request(
            "POST",
            f"/api/records/{alpha_rec['record_id']}/undo",
            json_body={"version": edited["version"]},
        ).json()
        self._assert_or_update_fixture("review_record_undo", undone, id_map)

        approved = client.request(
            "POST",
            f"/api/records/{alpha_rec['record_id']}/lifecycle",
            json_body={"lifecycle": "Approved", "version": undone["version"]},
        ).json()
        self._assert_or_update_fixture("review_record_approved", approved, id_map)

        exp = client.request("POST", f"/api/runs/{run_id}/export", json_body={"mode": "everything", "format": "xlsx"})
        self.assertEqual(exp.status_code, 200)
        self._assert_or_update_fixture(
            "review_record_exported",
            client.request("GET", f"/api/records/{alpha_rec['record_id']}").json(),
            id_map,
        )

        self._assert_or_update_fixture(
            "file_pages",
            client.request("GET", f"/api/runs/{run_id}/files/{alpha_rec['file_id']}/pages").json(),
            id_map,
        )
        self._assert_or_update_fixture(
            "record_positions",
            client.request("GET", f"/api/records/{alpha_rec['record_id']}/positions").json(),
            id_map,
        )
        self._assert_or_update_fixture(
            "compare_record",
            client.request("GET", f"/api/records/{dup_rec['record_id']}/compare").json(),
            id_map,
        )
        rep_dec = client.request(
            "POST",
            f"/api/records/{dup_rec['record_id']}/repeat-decision",
            json_body={"decision": "repeat", "version": dup_rec["version"]},
        ).json()
        self._assert_or_update_fixture("repeat_decision", rep_dec, id_map)

        self._assert_or_update_fixture("home", client.request("GET", "/api/home").json(), id_map)
        self._assert_or_update_fixture("search", client.request("GET", "/api/search?q=alpha").json(), id_map)
        self._assert_or_update_fixture("monthly_spend", client.request("GET", "/api/spend/month").json(), id_map)
        self._assert_or_update_fixture("exports_list", client.request("GET", "/api/exports").json(), id_map)
        self._assert_or_update_fixture("quality", client.request("GET", "/api/quality?period=30d").json(), id_map)

        # backup_key_used variant on run progress & results
        summary_path = data_dir / "runs" / run_id / "run_summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        summary["backup_key_used"] = {"reason": "TPD", "calls_after_switch": 2}
        summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        self._assert_or_update_fixture("run_progress_backup_key", client.request("GET", f"/api/runs/{run_id}").json(), id_map)
        self._assert_or_update_fixture("run_results_backup_key", client.request("GET", f"/api/runs/{run_id}/results").json(), id_map)

        # Stopped & failed run progress variants
        store.update_run_status(run_id, "stopped", "Run stopped by user.")
        self._assert_or_update_fixture("run_progress_stopped", client.request("GET", f"/api/runs/{run_id}").json(), id_map)
        store.update_run_status(run_id, "failed", "Run failed in test.")
        self._assert_or_update_fixture("run_progress_failed", client.request("GET", f"/api/runs/{run_id}").json(), id_map)

        # Settings get/update & delete-data
        self._assert_or_update_fixture("settings_get", client.request("GET", "/api/settings").json(), id_map)
        store.set_role("owner", ROLE_ADMIN)  # only an Admin may change the shared run cap
        upd_settings = client.request(
            "PUT",
            "/api/settings",
            json_body={"theme": "dark", "default_run_budget_usd": 2.5},
        ).json()
        self._assert_or_update_fixture("settings_update", upd_settings, id_map)
        del_data = client.request("POST", "/api/settings/delete-data", json_body={"confirm": True}).json()
        self._assert_or_update_fixture("settings_delete_data", del_data, id_map)


if __name__ == "__main__":
    unittest.main()

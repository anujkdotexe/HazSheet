"""Roles, admin user management, the activity log and read-only views. All users and files are made up."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.api import AppSettings, create_app
from app.api.set_password import main as set_password_main
from app.api.store import AppStore, RunConflictError
from sds_core.runtime.store.app_accounts import LastAdminError
from tests.agent_replies import AgentModel
from tests.test_app_runs import (
    _AppClient,
    _make_sds_pdf,
    _valid_reply_json,
    _wait_until_run_settled,
)

ADMIN_PASSWORD = "AdminPass123!"
USER_PASSWORD = "UserPass1234!"


class AdminTestCase(unittest.TestCase):
    """An app with one admin (the owner account) and two users."""

    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                {"SDS_MONTHLY_LEDGER_PATH": str(root / "monthly_spend.jsonl"), "SDS_MONTHLY_LIMIT_USD": ""},
            )
        )
        self.data_dir = root / "app_data"
        with AppStore(self.data_dir / "app.sqlite") as store:
            store.set_password("owner", ADMIN_PASSWORD)
            store.set_password("uma", USER_PASSWORD)
            store.set_password("victor", USER_PASSWORD)
        replies = [_valid_reply_json("Made Up Solvent", "Product name: Made Up Solvent")]
        settings = AppSettings(data_dir=self.data_dir, web_dist_dir=root / "missing_dist")
        self.app = create_app(settings, model_factory=lambda: AgentModel(replies=list(replies)))
        self.store: AppStore = self.app.state.store
        self.addCleanup(self.store.close)
        self.addCleanup(self.app.state.run_manager.join_all)
        self.admin = self.client("owner", ADMIN_PASSWORD)
        self.uma = self.client("uma", USER_PASSWORD)
        self.victor = self.client("victor", USER_PASSWORD)

    def client(self, user_id: str, password: str) -> _AppClient:
        client = _AppClient(self.app)
        client.sign_in(user_id, password)
        return client

    def sign_in_status(self, user_id: str, password: str) -> int:
        body = {"user_id": user_id, "password": password}
        return _AppClient(self.app).request("POST", "/api/session", json_body=body).status_code

    def post(self, client: _AppClient, path: str, body: dict[str, object]) -> int:
        return client.request("POST", path, json_body=body).status_code

    def entries(self, **filters: Any) -> list[dict[str, Any]]:
        return self.store.list_activity(limit=200, **filters)[0]

    def make_run(self, client: _AppClient) -> tuple[str, str, str]:
        """Run one made-up PDF and return (run_id, file_id, record_id)."""
        batch_id = client.request("POST", "/api/batches").json()["batch_id"]
        client.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[("files", ("solvent.pdf", _make_sds_pdf("Made Up Solvent"), "application/pdf"))],
        )
        started = client.request("POST", f"/api/batches/{batch_id}/run", json_body={"confirm": True})
        self.assertEqual(started.status_code, 202, started.text)
        run_id = started.json()["run_id"]
        _wait_until_run_settled(client, run_id)
        self.app.state.run_manager.join_all()
        record = client.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        return run_id, record["file_id"], record["record_id"]


class TestRoles(AdminTestCase):
    def test_owner_becomes_admin_and_others_are_users(self) -> None:
        roles = {a["user_id"]: a["role"] for a in self.store.list_accounts()}
        self.assertEqual(roles, {"owner": "admin", "uma": "user", "victor": "user"})
        self.assertEqual(self.admin.request("GET", "/api/session").json()["role"], "admin")
        self.assertEqual(self.uma.request("GET", "/api/session").json()["role"], "user")

    def test_older_database_keeps_its_owner_and_gains_the_admin_role(self) -> None:
        old = Path(self.enterContext(tempfile.TemporaryDirectory())) / "app.sqlite"
        conn = sqlite3.connect(old)
        conn.execute(
            "CREATE TABLE users (user_id TEXT PRIMARY KEY, password_hash TEXT NOT NULL, salt TEXT NOT NULL, "
            "scrypt_n INTEGER NOT NULL, scrypt_r INTEGER NOT NULL, scrypt_p INTEGER NOT NULL, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        conn.execute("INSERT INTO users VALUES ('owner', 'x', 'x', 2, 8, 1, '2026-01-01', '2026-01-01')")
        conn.commit()
        conn.close()
        with AppStore(old) as store:
            self.assertTrue(store.promote_owner_if_no_admin("owner"))
            account = store.get_account("owner")
        self.assertEqual((account["role"], account["active"]), ("admin", True))

    def test_every_admin_route_is_not_found_for_a_user_and_refused_signed_out(self) -> None:
        routes: list[tuple[str, str, dict[str, object] | None]] = [
            ("GET", "/api/admin/overview", None),
            ("GET", "/api/admin/users", None),
            ("POST", "/api/admin/users", {"user_id": "mallory", "password": "MalloryPass1!", "role": "admin"}),
            ("POST", "/api/admin/users/victor/status", {"active": False}),
            ("POST", "/api/admin/users/uma/role", {"role": "admin"}),
            ("POST", "/api/admin/users/victor/password", {"password": "Taken0ver!pass"}),
            ("GET", "/api/admin/activity", None),
            ("GET", "/api/admin/users/victor/runs", None),
            ("GET", "/api/admin/users/victor/runs/abc", None),
            ("GET", "/api/admin/users/victor/records/abc", None),
            ("GET", "/api/admin/users/victor/runs/abc/files/def", None),
        ]
        for method, path, body in routes:
            with self.subTest(path=path, method=method):
                refused = self.uma.request(method, path, json_body=body)
                self.assertEqual((refused.status_code, refused.json()), (404, {"detail": "Not found"}))
                signed_out = _AppClient(self.app).request(method, path, json_body=body)
                self.assertEqual(signed_out.status_code, 401)
        self.assertIsNone(self.store.get_account("mallory"))
        self.assertTrue(self.store.get_account("victor")["active"])
        self.assertEqual(self.store.get_account("uma")["role"], "user")
        self.assertEqual(self.sign_in_status("victor", USER_PASSWORD), 200)

    def test_a_demoted_admin_loses_access_at_once(self) -> None:
        self.assertEqual(self.post(self.admin, "/api/admin/users/uma/role", {"role": "admin"}), 200)
        self.assertEqual(self.uma.request("GET", "/api/admin/users").status_code, 200)
        self.assertEqual(self.post(self.admin, "/api/admin/users/uma/role", {"role": "user"}), 200)
        self.assertEqual(self.uma.request("GET", "/api/admin/users").status_code, 404)


class TestUserManagement(AdminTestCase):
    def test_add_user_refuses_short_password_bad_name_and_taken_name(self) -> None:
        add = "/api/admin/users"
        self.assertEqual(self.post(self.admin, add, {"user_id": "wendy", "password": "short"}), 422)
        self.assertEqual(self.post(self.admin, add, {"user_id": "a/b", "password": USER_PASSWORD}), 422)
        self.assertEqual(self.post(self.admin, add, {"user_id": "UMA", "password": USER_PASSWORD}), 409)
        self.assertEqual(self.post(self.admin, add, {"user_id": "wendy", "password": USER_PASSWORD}), 201)
        self.assertEqual(self.sign_in_status("wendy", USER_PASSWORD), 200)
        self.assertEqual(self.store.get_account("wendy")["role"], "user")

    def test_disable_ends_sessions_blocks_sign_in_and_keeps_data(self) -> None:
        run_id, _file_id, _record_id = self.make_run(self.uma)
        self.assertEqual(self.post(self.admin, "/api/admin/users/uma/status", {"active": False}), 200)
        self.assertEqual(self.uma.request("GET", "/api/session").status_code, 401)
        self.assertEqual(self.sign_in_status("uma", USER_PASSWORD), 401)
        self.assertIsNotNone(self.store.get_run(run_id, "uma"))
        self.assertEqual(self.post(self.admin, "/api/admin/users/uma/status", {"active": True}), 200)
        self.assertEqual(self.sign_in_status("uma", USER_PASSWORD), 200)

    def test_disable_stops_the_users_running_run(self) -> None:
        first_call, release, calls = threading.Event(), threading.Event(), []

        class SlowModel(AgentModel):
            def generate(self, *args: Any, **kwargs: Any) -> Any:
                calls.append(1)
                first_call.set()
                release.wait(timeout=30)
                return super().generate(*args, **kwargs)

        reply = _valid_reply_json("Made Up Solvent", "Product name: Made Up Solvent")
        replies = [reply] * 2
        self.app.state.run_manager._model_factory = lambda: SlowModel(replies=list(replies))
        batch_id = self.uma.request("POST", "/api/batches").json()["batch_id"]
        self.uma.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[
                ("files", (name, _make_sds_pdf(product), "application/pdf"))
                for name, product in (("one.pdf", "Made Up Solvent"), ("two.pdf", "Made Up Thinner"))
            ],
        )
        started = self.uma.request("POST", f"/api/batches/{batch_id}/run", json_body={"confirm": True})
        run_id = started.json()["run_id"]
        self.assertTrue(first_call.wait(timeout=30))

        self.assertEqual(self.post(self.admin, "/api/admin/users/uma/status", {"active": False}), 200)
        release.set()
        self.app.state.run_manager.join_all(timeout=60)

        run = self.store.get_run(run_id, "uma")
        self.assertEqual(
            (run["status"], run["message"]), ("stopped", "Run stopped because the account was disabled.")
        )
        self.assertEqual(len(calls), 1, "no model call may follow the one already in flight")
        self.assertEqual([e["run_id"] for e in self.entries(action="run_stop_requested")], [run_id])

    def test_a_disabled_user_cannot_get_a_run_marked_running(self) -> None:
        run_id, _file_id, _record_id = self.make_run(self.uma)
        self.store.set_active("uma", False)
        with self.assertRaisesRegex(RunConflictError, "disabled"):
            self.store.try_mark_run_resumed(run_id, "uma")

    def test_last_active_admin_cannot_be_disabled_or_demoted(self) -> None:
        for path, body in (("status", {"active": False}), ("role", {"role": "user"})):
            with self.subTest(change=path):
                self.assertEqual(self.post(self.admin, f"/api/admin/users/owner/{path}", body), 409)
        # A disabled admin does not count as a second one.
        self.store.set_role("uma", "admin")
        self.store.set_active("uma", False)
        with self.assertRaises(LastAdminError):
            self.store.set_role("owner", "user")
        with self.assertRaises(LastAdminError):
            self.store.set_active("owner", False)

    def test_reset_password_ends_sessions(self) -> None:
        body: dict[str, object] = {"password": "Replaced123!pw"}
        self.assertEqual(self.post(self.admin, "/api/admin/users/uma/password", body), 200)
        self.assertEqual(self.uma.request("GET", "/api/session").status_code, 401)
        self.assertEqual(self.sign_in_status("uma", USER_PASSWORD), 401)
        self.assertEqual(self.sign_in_status("uma", "Replaced123!pw"), 200)
        self.assertEqual(self.post(self.admin, "/api/admin/users/nobody/password", body), 404)

    def test_user_list_and_overview_figures(self) -> None:
        self.make_run(self.uma)
        users = {u["user_id"]: u for u in self.admin.request("GET", "/api/admin/users").json()["users"]}
        self.assertEqual((users["uma"]["files_month"], users["victor"]["files_month"]), (1, 0))
        self.assertIsNotNone(users["uma"]["last_signin_at"])
        self.assertNotIn("password_hash", users["uma"])
        overview = self.admin.request("GET", "/api/admin/overview").json()
        self.assertEqual((overview["files_processed"], overview["records_total"]), (1, 1))
        self.assertIn("limit_usd", overview["monthly_spend"])

    def test_command_line_makes_an_admin(self) -> None:
        with patch("getpass.getpass", return_value="ConsolePass123!"):
            code = set_password_main(["--data-dir", str(self.data_dir), "--user-id", "xavier", "--admin"])
        self.assertEqual(code, 0)
        self.assertEqual(self.store.get_account("xavier")["role"], "admin")
        self.assertEqual(self.sign_in_status("xavier", "ConsolePass123!"), 200)

    def test_the_tuning_switch_is_gone(self) -> None:
        self.assertNotIn("tuning_allowed", self.uma.request("GET", "/api/account").json())
        answer = self.uma.request("PUT", "/api/account/tuning", json_body={"tuning_allowed": True})
        self.assertIn(answer.status_code, (404, 405))


class TestSharedSettings(AdminTestCase):
    def put(self, client: _AppClient, body: dict[str, object]) -> int:
        return client.request("PUT", "/api/settings", json_body=body).status_code

    def test_only_an_admin_changes_the_shared_model_and_limits(self) -> None:
        self.assertEqual(self.put(self.admin, {"monthly_limit_usd": 5.0, "default_run_budget_usd": 1.0}), 200)
        saved = self.store.get_app_preferences()
        refused: list[dict[str, object]] = [
            {"monthly_limit_usd": 500.0},
            {"clear_monthly_limit": True},
            {"default_run_budget_usd": 100.0},
            {"clear_default_run_budget": True},
            {"model_profile": "gemini"},
            {"clear_model_profile": True},
            {"theme": "dark", "monthly_limit_usd": 500.0},
        ]
        for body in refused:
            with self.subTest(body=body):
                self.assertEqual(self.put(self.uma, body), 403)
        self.assertEqual(self.store.get_app_preferences(), saved)
        self.assertEqual(self.uma.request("GET", "/api/settings").json()["stored_monthly_limit_usd"], 5.0)

    def test_a_user_still_changes_their_own_display(self) -> None:
        self.assertEqual(self.put(self.uma, {"theme": "dark"}), 200)
        self.assertEqual(self.store.get_user_preferences("uma")["theme"], "dark")


class TestReadOnlyViews(AdminTestCase):
    def test_admin_reads_another_users_record_and_file_and_each_view_is_logged(self) -> None:
        run_id, file_id, record_id = self.make_run(self.uma)
        before = self.store.get_review_record(record_id, "uma")
        base = "/api/admin/users/uma"
        runs = self.admin.request("GET", f"{base}/runs").json()["runs"]
        self.assertEqual([r["run_id"] for r in runs], [run_id])
        run = self.admin.request("GET", f"{base}/runs/{run_id}").json()
        self.assertEqual([r["record_id"] for r in run["records"]], [record_id])
        detail = self.admin.request("GET", f"{base}/records/{record_id}").json()
        self.assertEqual(detail["record"]["record_id"], record_id)
        self.assertEqual(len(detail["pages"]), 1)
        for _ in range(3):  # a viewer reads one file many times
            served = self.admin.request("GET", f"{base}/runs/{run_id}/files/{file_id}")
            self.assertTrue(served.content.startswith(b"%PDF"))
        self.assertEqual(self.store.get_review_record(record_id, "uma"), before)
        views = self.entries(action="admin_view")
        self.assertEqual(sorted(v["detail"] for v in views), ["file", "record", "run", "run list"])
        self.assertTrue(all(v["actor"] == "owner" and v["target_user"] == "uma" and v["at"] for v in views))

    def test_admin_cannot_change_another_users_record_or_run(self) -> None:
        run_id, file_id, record_id = self.make_run(self.uma)
        attempts: list[tuple[str, str, dict[str, object] | None]] = [
            ("GET", f"/api/records/{record_id}", None),
            ("GET", f"/api/runs/{run_id}/files/{file_id}", None),
            ("POST", f"/api/records/{record_id}/open", None),
            ("POST", f"/api/records/{record_id}/edit", {"field": "title", "value": "Changed", "version": 1}),
            ("POST", f"/api/records/{record_id}/lifecycle", {"lifecycle": "Approved", "version": 1}),
            ("POST", f"/api/runs/{run_id}/export", {"mode": "everything", "format": "xlsx"}),
            ("DELETE", f"/api/runs/{run_id}", {"confirm": True}),
        ]
        for method, path, body in attempts:
            with self.subTest(path=path):
                self.assertEqual(self.admin.request(method, path, json_body=body).status_code, 404)
        self.assertIsNotNone(self.store.get_run(run_id, "uma"))

    def test_user_gets_the_same_answer_for_anothers_item_as_for_a_missing_one(self) -> None:
        run_id, file_id, record_id = self.make_run(self.uma)
        pairs = [
            (f"/api/records/{record_id}", "/api/records/missing"),
            (f"/api/runs/{run_id}", "/api/runs/missing"),
            (f"/api/runs/{run_id}/files/{file_id}", "/api/runs/missing/files/missing"),
            (f"/api/admin/users/uma/records/{record_id}", "/api/admin/users/nobody/records/missing"),
        ]
        for theirs, missing in pairs:
            with self.subTest(path=theirs):
                a = self.victor.request("GET", theirs)
                b = self.victor.request("GET", missing)
                self.assertEqual((a.status_code, a.json()), (b.status_code, b.json()))
                self.assertEqual(a.status_code, 404)

    def test_admin_path_does_not_cross_owners(self) -> None:
        run_id, _file_id, record_id = self.make_run(self.uma)
        self.assertEqual(self.admin.request("GET", f"/api/admin/users/victor/records/{record_id}").status_code, 404)
        self.assertEqual(self.admin.request("GET", f"/api/admin/users/victor/runs/{run_id}").status_code, 404)
        self.assertEqual(self.entries(action="admin_view"), [])


class TestActivityLog(AdminTestCase):
    def test_sign_ins_changes_approvals_edits_exports_and_deletions_are_logged_without_contents(self) -> None:
        run_id, _file_id, record_id = self.make_run(self.uma)
        record = self.uma.request("GET", f"/api/records/{record_id}").json()
        edited = self.uma.request(
            "POST",
            f"/api/records/{record_id}/edit",
            json_body={"field": "title", "value": "Secret Edited Name", "version": record["version"]},
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        approved = self.uma.request(
            "POST",
            f"/api/records/{record_id}/lifecycle",
            json_body={"lifecycle": "Approved", "note": "secret note", "version": edited.json()["version"]},
        )
        self.assertEqual(approved.status_code, 200, approved.text)
        export = {"mode": "everything", "format": "xlsx"}
        self.assertEqual(self.post(self.uma, f"/api/runs/{run_id}/export", export), 200)
        self.assertEqual(self.uma.request("DELETE", f"/api/runs/{run_id}", json_body={"confirm": True}).status_code, 200)
        self.assertEqual(self.sign_in_status("uma", "wrong-password-x"), 401)
        self.assertEqual(self.sign_in_status("TypedAPasswordHere1!", "wrong-password-x"), 401)
        add = {"user_id": "wendy", "password": "WendyPass123!"}
        self.assertEqual(self.post(self.admin, "/api/admin/users", add), 201)

        entries = self.entries()
        actions = {e["action"] for e in entries}
        self.assertTrue(
            {"sign_in", "sign_in_failed", "edit", "approval", "export", "deletion", "user_added"} <= actions, actions
        )
        text = json.dumps(entries)
        for secret in (
            "Secret Edited Name",
            "Made Up Solvent",
            "secret note",
            "wrong-password-x",
            "TypedAPasswordHere1!",
            "WendyPass123!",
            USER_PASSWORD,
            "solvent.pdf",
        ):
            self.assertNotIn(secret, text)

    def test_filters(self) -> None:
        mine = self.admin.request("GET", "/api/admin/activity?action=sign_in&user=uma").json()
        self.assertEqual((mine["total"], mine["entries"][0]["actor"]), (1, "uma"))
        self.assertEqual(self.admin.request("GET", "/api/admin/activity?date_to=2000-01-01").json()["total"], 0)
        self.assertGreater(self.admin.request("GET", "/api/admin/activity?date_from=2000-01-01").json()["total"], 0)
        self.assertEqual(self.admin.request("GET", "/api/admin/activity?action=nonsense").status_code, 422)

    def test_the_log_cannot_be_edited_or_deleted(self) -> None:
        for statement in ("UPDATE activity_log SET actor = 'someone else'", "DELETE FROM activity_log"):
            with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                self.store._conn.execute(statement)
        for method in ("POST", "PUT", "DELETE"):
            with self.subTest(method=method):
                self.assertIn(self.admin.request(method, "/api/admin/activity").status_code, (404, 405))


if __name__ == "__main__":
    unittest.main()

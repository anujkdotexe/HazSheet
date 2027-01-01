"""Roles, account state and the append-only activity log, mixed into AppStore."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import Any

ROLE_ADMIN = "admin"
ROLE_USER = "user"
ROLES = (ROLE_ADMIN, ROLE_USER)

ACTION_SIGN_IN = "sign_in"
ACTION_SIGN_IN_FAILED = "sign_in_failed"
ACTION_USER_ADDED = "user_added"
ACTION_USER_DISABLED = "user_disabled"
ACTION_USER_ENABLED = "user_enabled"
ACTION_PASSWORD_RESET = "password_reset"
ACTION_ROLE_CHANGED = "role_changed"
ACTION_TUNING_CHANGED = "tuning_permission_changed"
ACTION_APPROVAL = "approval"
ACTION_DECISION = "review_decision"
ACTION_EDIT = "edit"
ACTION_EXPORT = "export"
ACTION_DELETION = "deletion"
ACTION_ADMIN_VIEW = "admin_view"
ACTION_RUN_STARTED = "run_started"
ACTION_RUN_STOP = "run_stop_requested"
ACTION_RUN_RESUMED = "run_resumed"
ACTION_FILE_RERUN = "file_rerun"
ACTION_RECORD_PREPARED = "record_prepared"
ACTION_RECORD_FILED = "record_filed"
ACTIONS = (
    ACTION_SIGN_IN,
    ACTION_SIGN_IN_FAILED,
    ACTION_USER_ADDED,
    ACTION_USER_DISABLED,
    ACTION_USER_ENABLED,
    ACTION_PASSWORD_RESET,
    ACTION_ROLE_CHANGED,
    ACTION_TUNING_CHANGED,
    ACTION_APPROVAL,
    ACTION_DECISION,
    ACTION_EDIT,
    ACTION_EXPORT,
    ACTION_DELETION,
    ACTION_ADMIN_VIEW,
    ACTION_RUN_STARTED,
    ACTION_RUN_STOP,
    ACTION_RUN_RESUMED,
    ACTION_FILE_RERUN,
    ACTION_RECORD_PREPARED,
    ACTION_RECORD_FILED,
)

# Columns added to the users table. The schema version is left alone, so an older build
# can still open the same database.
_USER_COLUMNS = {
    "role": "TEXT NOT NULL DEFAULT 'user'",
    "active": "INTEGER NOT NULL DEFAULT 1",
    "last_signin_at": "TEXT",
    "tuning_allowed": "INTEGER NOT NULL DEFAULT 0",  # no longer read; kept so old databases still load
}

_CREATE_ACTIVITY_SQL = (
    """
    CREATE TABLE IF NOT EXISTS activity_log (
        entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        target_user TEXT,
        run_id TEXT,
        record_id TEXT,
        file_id TEXT,
        detail TEXT
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS activity_log_no_update BEFORE UPDATE ON activity_log
    BEGIN SELECT RAISE(ABORT, 'The activity log cannot be edited'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS activity_log_no_delete BEFORE DELETE ON activity_log
    BEGIN SELECT RAISE(ABORT, 'The activity log cannot be edited'); END
    """,
)


class LastAdminError(Exception):
    """Raised when a change would leave no active admin."""


class UserExistsError(Exception):
    """Raised when a new user name is already taken."""


class AccountsMixin:
    """Account and activity-log queries. AppStore supplies the connection, lock and transactions."""

    _conn: sqlite3.Connection
    _lock: threading.RLock
    _write_txn: Callable[[], AbstractContextManager[None]]
    _upsert_password: Callable[[str, str], None]

    def _init_accounts_schema(self) -> None:
        existing = {str(r[1]) for r in self._conn.execute("PRAGMA table_info(users)").fetchall()}
        for name, definition in _USER_COLUMNS.items():
            if name not in existing:
                self._conn.execute(f"ALTER TABLE users ADD COLUMN {name} {definition}")
        for statement in _CREATE_ACTIVITY_SQL:
            self._conn.execute(statement)

    def get_account(self, user_id: str) -> dict[str, Any] | None:
        """Return one account without its password data, or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT user_id, role, active, last_signin_at, created_at FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return _account_row(row) if row is not None else None

    def is_disabled(self, user_id: str) -> bool:
        """True when the account exists and has been disabled."""
        account = self.get_account(user_id)
        return account is not None and not account["active"]

    def running_run_ids(self, user_id: str) -> list[str]:
        """Runs of one user that are marked running."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT run_id FROM app_runs WHERE user_id = ? AND status = 'running'", (user_id,)
            ).fetchall()
        return [str(r[0]) for r in rows]

    def list_accounts(self) -> list[dict[str, Any]]:
        """Return every account without password data, by name."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT user_id, role, active, last_signin_at, created_at FROM users "
                "ORDER BY user_id COLLATE NOCASE"
            ).fetchall()
        return [_account_row(r) for r in rows]

    def user_name_taken(self, user_id: str) -> bool:
        """True when the name is in use, ignoring letter case."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM users WHERE user_id = ? COLLATE NOCASE", (user_id,)
            ).fetchone()
        return row is not None

    def create_user(self, user_id: str, password: str, *, role: str) -> None:
        """Add a new account; raise UserExistsError if the name is taken."""
        _check_role(role)
        with self._write_txn():
            if self.user_name_taken(user_id):
                raise UserExistsError(user_id)
            self._upsert_password(user_id, password)
            self._conn.execute("UPDATE users SET role = ? WHERE user_id = ?", (role, user_id))

    def set_role(self, user_id: str, role: str) -> bool:
        """Change a role. Return False for an unknown user; keep at least one active admin."""
        _check_role(role)
        with self._write_txn():
            account = self.get_account(user_id)
            if account is None:
                return False
            if role != ROLE_ADMIN:
                self._require_other_admin(account)
            self._conn.execute("UPDATE users SET role = ? WHERE user_id = ?", (role, user_id))
        return True

    def set_active(self, user_id: str, active: bool) -> bool:
        """Enable or disable an account. Disabling ends its sessions. Return False for an unknown user."""
        with self._write_txn():
            account = self.get_account(user_id)
            if account is None:
                return False
            if not active:
                self._require_other_admin(account)
                self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            self._conn.execute("UPDATE users SET active = ? WHERE user_id = ?", (int(active), user_id))
        return True

    def _require_other_admin(self, account: dict[str, Any]) -> None:
        if account["role"] != ROLE_ADMIN or not account["active"]:
            return
        other = self._conn.execute(
            "SELECT 1 FROM users WHERE role = ? AND active = 1 AND user_id != ? LIMIT 1",
            (ROLE_ADMIN, account["user_id"]),
        ).fetchone()
        if other is None:
            raise LastAdminError(account["user_id"])

    def promote_owner_if_no_admin(self, owner_user_id: str) -> bool:
        """Make the existing owner account Admin when there is no admin yet."""
        with self._write_txn():
            cur = self._conn.execute(
                "UPDATE users SET role = ? WHERE user_id = ? "
                "AND NOT EXISTS (SELECT 1 FROM users WHERE role = ?)",
                (ROLE_ADMIN, owner_user_id, ROLE_ADMIN),
            )
        return cur.rowcount > 0

    def log_activity(
        self,
        actor: str,
        action: str,
        *,
        target_user: str | None = None,
        run_id: str | None = None,
        record_id: str | None = None,
        file_id: str | None = None,
        detail: str | None = None,
        unless_within_seconds: int = 0,
    ) -> None:
        """Append one entry. Callers pass ids and fixed words only, never values, passwords or tokens.

        With unless_within_seconds, an identical entry that recent is not repeated: a PDF viewer
        reads one file in many range requests.
        """
        if action not in ACTIONS:
            raise ValueError(f"Unknown activity action: {action!r}")
        now = datetime.now(UTC)
        entry = (actor, action, target_user, run_id, record_id, file_id, detail)
        with self._write_txn():
            if unless_within_seconds > 0:
                last = self._conn.execute(
                    "SELECT at FROM activity_log WHERE actor IS ? AND action IS ? AND target_user IS ? "
                    "AND run_id IS ? AND record_id IS ? AND file_id IS ? AND detail IS ? "
                    "ORDER BY entry_id DESC LIMIT 1",
                    entry,
                ).fetchone()
                if last is not None and (now - datetime.fromisoformat(last[0])).total_seconds() < unless_within_seconds:
                    return
            self._conn.execute(
                "INSERT INTO activity_log (at, actor, action, target_user, run_id, record_id, file_id, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (now.isoformat(timespec="microseconds"), *entry),
            )

    def list_activity(
        self,
        *,
        action: str | None = None,
        user: str | None = None,
        since_iso: str | None = None,
        before_iso: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Return (entries newest first, total matching). `user` matches who did it or whom it was about."""
        clauses: list[str] = []
        params: list[Any] = []
        if action:
            clauses.append("action = ?")
            params.append(action)
        if user:
            clauses.append("(actor = ? OR target_user = ?)")
            params.extend((user, user))
        if since_iso:
            clauses.append("at >= ?")
            params.append(since_iso)
        if before_iso:
            clauses.append("at < ?")
            params.append(before_iso)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        columns = ("entry_id", "at", "actor", "action", "target_user", "run_id", "record_id", "file_id", "detail")
        with self._lock:
            total = self._conn.execute(f"SELECT COUNT(*) FROM activity_log {where}", params).fetchone()[0]
            rows = self._conn.execute(
                f"SELECT {', '.join(columns)} FROM activity_log {where} ORDER BY entry_id DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [dict(zip(columns, row, strict=True)) for row in rows], int(total)

    def record_totals(self) -> tuple[int, int, int]:
        """Return (records, system-Ready records, records waiting for review) across all users."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(system_status = 'Ready'), 0), "
                "COALESCE(SUM(lifecycle IN ('Not reviewed', 'In review')), 0) FROM review_records"
            ).fetchone()
        return int(row[0]), int(row[1]), int(row[2])

    def list_all_runs(self) -> list[dict[str, Any]]:
        """Return owner, id, model, start time and file count of every saved run."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT ar.run_id, ar.user_id, ar.model_name, ar.created_at, "
                "(SELECT COUNT(*) FROM run_files rf WHERE rf.run_id = ar.run_id) FROM app_runs ar"
            ).fetchall()
        return [
            {"run_id": r[0], "user_id": r[1], "model_name": r[2], "created_at": r[3], "file_count": int(r[4])}
            for r in rows
        ]


def _check_role(role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"Unknown role: {role!r}")


def _account_row(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "user_id": str(row[0]),
        "role": str(row[1]),
        "active": bool(row[2]),
        "last_signin_at": row[3],
        "created_at": str(row[4]),
    }

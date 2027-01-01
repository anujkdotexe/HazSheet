"""The rows of this and earlier runs as people left them on the review screen (read only)."""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from .app_store import RERUN_CONFLICT, RERUN_REMOVED

_logger = logging.getLogger(__name__)


def _app_database(run_dir: Path | None) -> Path | None:
    """The app's store, two folders above a run's folder; None outside the app."""
    if run_dir is None:
        return None
    database = run_dir.resolve().parent.parent / "app.sqlite"
    return database if database.is_file() else None


def _query(database: Path, sql: str, values: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True, timeout=10)) as conn:
        return conn.execute(sql, values).fetchall()


def earlier_run_rows(
    run_dir: Path | None, run_id: str, user_id: str, sha256: str
) -> tuple[str, str, list[dict[str, Any]], list[str]] | None:
    """This user's latest rows for the same bytes from another, finished run: file name, run, rows, review states.

    The latest is the one extracted or worked on last. None when there is none, or a re-run of it is unsettled.
    """
    database = _app_database(run_dir)
    if database is None:
        return None
    try:
        found = _query(
            database,
            "SELECT rr.run_id, rr.file_id, rr.file_name, rr.current_record_json, rr.lifecycle, "
            "rr.rerun_conflict, rr.updated_at FROM review_records rr "
            "JOIN app_runs ar ON ar.run_id = rr.run_id AND ar.user_id = rr.user_id "
            "JOIN run_files rf ON rf.run_id = rr.run_id AND rf.file_id = rr.file_id "
            "WHERE rr.user_id = ? AND rf.sha256 = ? AND rr.run_id != ? AND ar.status = 'finished' "
            "ORDER BY ar.created_at, rr.run_id, rr.seq, rr.record_id",
            (user_id, sha256, run_id),
        )
    except sqlite3.Error as exc:
        _logger.warning("Could not read the earlier rows for run %s: %s", run_id, exc)
        return None
    files: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
    for row in found:
        files.setdefault((str(row[0]), str(row[1])), []).append(row)
    if not files:
        return None
    latest = max(reversed(list(files.values())), key=lambda rows: max(str(row[6]) for row in rows))
    if any(row[5] == RERUN_CONFLICT for row in latest):
        return None
    kept = [row for row in latest if row[5] != RERUN_REMOVED]
    if not kept:
        return None
    return str(kept[0][2]), str(kept[0][0]), [json.loads(row[3]) for row in kept], [str(row[4]) for row in kept]


def corrected_rows(
    run_dir: Path | None, run_id: str, file_name: str
) -> dict[tuple[int, int], tuple[dict[str, Any], str]]:
    """One file's review rows by page range: the current record and its review state.

    Empty outside the app, whose store stands two folders above the run's folder.
    """
    database = _app_database(run_dir)
    if database is None:
        return {}
    try:
        found = _query(
            database,
            "SELECT page_from, page_to, current_record_json, lifecycle FROM review_records "
            "WHERE run_id = ? AND file_name = ? ORDER BY seq, record_id",
            (run_id, file_name),
        )
    except sqlite3.Error as exc:
        _logger.warning("Could not read the reviewed rows of run %s: %s", run_id, exc)
        return {}
    rows: dict[tuple[int, int], tuple[dict[str, Any], str]] = {}
    for first, last, record_json, lifecycle in found:
        rows.setdefault((int(first), int(last)), (json.loads(record_json), str(lifecycle)))
    return rows

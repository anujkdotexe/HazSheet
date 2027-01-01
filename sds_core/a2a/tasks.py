"""A2A task state: the in-memory registry of tasks started by this server and the tasks saved in run folders."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..runtime.store.state import StateStore
from .card import A2A_SPEC_VERSION

TERMINAL_STATES = frozenset({
    "TASK_STATE_COMPLETED",
    "TASK_STATE_FAILED",
    "TASK_STATE_CANCELED",
    "TASK_STATE_REJECTED",
})


def map_session_status_to_task_state(session_status: str | None) -> str:
    """Map a saved session status (running, stopped, finished, failed) to an A2A task state."""
    if session_status == "running":
        return "TASK_STATE_WORKING"
    if session_status == "stopped":
        return "TASK_STATE_CANCELED"
    if session_status == "finished":
        return "TASK_STATE_COMPLETED"
    if session_status == "failed":
        return "TASK_STATE_FAILED"
    return "TASK_STATE_SUBMITTED"


def build_task_dict(
    *,
    task_id: str,
    context_id: str,
    state: str,
    timestamp: str,
    history: list[dict[str, Any]] | None = None,
    run_id: str | None = None,
    summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the A2A Task object; the summary artifact is added only for a completed task."""
    task_obj: dict[str, Any] = {
        "id": task_id,
        "contextId": context_id,
        "status": {"state": state, "timestamp": timestamp},
    }
    if history:
        task_obj["history"] = history
    if run_id is not None:
        task_obj["metadata"] = {"run_id": run_id, "spec_version": A2A_SPEC_VERSION}
    if state == "TASK_STATE_COMPLETED" and summary is not None:
        task_obj["artifacts"] = [
            {
                "artifactId": f"art_{task_id}",
                "name": "sds_run_summary",
                "description": (
                    "Safe run summary; extracted records are referenced by output filename only."
                ),
                "parts": [{"data": summary, "mediaType": "application/json"}],
            }
        ]
    return task_obj


def task_dict_from_record(task_id: str, rec: dict[str, Any]) -> dict[str, Any]:
    """Build the Task object of a task held in memory (the caller holds the registry lock)."""
    return build_task_dict(
        task_id=task_id,
        context_id=rec["context_id"],
        state=rec["state"],
        timestamp=rec["timestamp"],
        history=rec["history"],
        run_id=rec["run_id"],
        summary=rec["summary"],
    )


def _persisted_task_dict(run_dir: Path, sess: dict[str, Any], snap: dict[str, Any], task_id: str) -> dict[str, Any]:
    """Build the Task object of a task saved in a run folder from its session row."""
    summary_path = run_dir / "a2a_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else None
    return build_task_dict(
        task_id=task_id,
        context_id=str(snap.get("a2a_context_id") or f"ctx_{sess['run_id']}"),
        state=map_session_status_to_task_state(sess.get("status")),
        timestamp=str(sess.get("stopped_at") or sess.get("started_at") or ""),
        run_id=str(sess["run_id"]),
        summary=summary,
    )


def load_persisted_task(runs_dir: Path, task_id: str) -> dict[str, Any] | None:
    """Find a task by id in the saved sessions of all run folders (None when no run holds it)."""
    for db_path in sorted(runs_dir.glob("*/state.sqlite")):
        with StateStore(db_path) as store:
            for sess in store.list_sessions():
                snap = sess.get("snapshot") or {}
                if snap.get("a2a_task_id") == task_id:
                    return _persisted_task_dict(db_path.parent, sess, snap, task_id)
    return None


def cancel_orphaned_task(runs_dir: Path, task_id: str) -> dict[str, Any] | None:
    """Stop a saved task no live worker holds: write its STOP file and mark the session stopped."""
    for db_path in sorted(runs_dir.glob("*/state.sqlite")):
        with StateStore(db_path) as store:
            for sess in store.list_sessions():
                if (sess.get("snapshot") or {}).get("a2a_task_id") != task_id:
                    continue
                (db_path.parent / "STOP").write_text("a2a_cancel\n", encoding="utf-8")
                store.finish_session(str(sess["run_id"]), "stopped")
                return load_persisted_task(runs_dir, task_id)
    return None


def list_persisted_tasks(runs_dir: Path) -> list[dict[str, Any]]:
    """Return every task saved in the run folders (sessions that carry an A2A task id)."""
    found: list[dict[str, Any]] = []
    for db_path in sorted(runs_dir.glob("*/state.sqlite")):
        with StateStore(db_path) as store:
            for sess in store.list_sessions():
                snap = sess.get("snapshot") or {}
                tid = snap.get("a2a_task_id")
                if not isinstance(tid, str) or not tid:
                    continue
                found.append(_persisted_task_dict(db_path.parent, sess, snap, tid))
    return found


class TaskRegistry:
    """Tasks started by this server process, their worker threads and completion events, behind one lock."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.tasks: dict[str, dict[str, Any]] = {}
        self.threads: dict[str, threading.Thread] = {}
        self.done_events: dict[str, threading.Event] = {}

    def register(self, task_record: dict[str, Any], done_event: threading.Event) -> None:
        """Add a new task and its completion event."""
        with self.lock:
            self.tasks[task_record["task_id"]] = task_record
            self.done_events[task_record["task_id"]] = done_event

    def register_thread(self, task_id: str, thread: threading.Thread) -> None:
        """Remember the worker thread of a task."""
        with self.lock:
            self.threads[task_id] = thread

    def mark_finished(self, task_record: dict[str, Any], state: str, summary: dict[str, Any]) -> None:
        """Record the end state and the run summary of a task whose run ended."""
        with self.lock:
            task_record["state"] = state
            task_record["timestamp"] = datetime.now(UTC).isoformat()
            task_record["summary"] = summary

    def mark_failed(self, task_record: dict[str, Any]) -> None:
        """Record that the worker of a task raised."""
        with self.lock:
            task_record["state"] = "TASK_STATE_FAILED"
            task_record["timestamp"] = datetime.now(UTC).isoformat()

    def join_threads(self, wait_seconds: float) -> None:
        """Wait up to wait_seconds for each worker thread."""
        with self.lock:
            threads = list(self.threads.values())
        for th in threads:
            th.join(timeout=wait_seconds)

"""The background worker of one A2A task: runs the standard pipeline and writes the safe run summary."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..runtime.atomic_io import atomic_write_json
from ..runtime.model import ModelClient
from ..runtime.run.summary import BUDGET_STOP_MESSAGE, run_end_status
from ..runtime.runner import run_extraction
from ..runtime.spend.budget import BudgetExceededError
from ..runtime.spend.monthly_ledger import MonthlyLedgerError
from ..runtime.store.review_sync import stamp_file_ids, sync_run_review_records_to_store
from ..runtime.store.state import StateStore
from ..runtime.trace import read_trace_events
from .tasks import TaskRegistry, map_session_status_to_task_state

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class TaskJob:
    """Everything the worker needs to run one SendMessage request."""

    task_id: str
    run_id: str
    run_dir: Path
    paths: list[Path]
    req_id: Any
    budget_usd: float | None = None
    monthly_limit_usd: float | None = None
    app_store: Any = None
    app_run: dict[str, Any] | None = None
    lesson_store: Path | None = None


def _run_pipeline(job: TaskJob, model: ModelClient) -> list[dict[str, Any]]:
    """Run the same extraction path as a local run, tagged with the A2A task and request ids."""
    return run_extraction(
        job.paths,
        model,
        db_path=job.run_dir / "state.sqlite",
        trace_path=job.run_dir / "trace.jsonl",
        run_id=job.run_id,
        run_dir=job.run_dir,
        use_memory=True,
        user_id=str(job.app_run["user_id"]) if job.app_run is not None else None,
        lesson_store=job.lesson_store,
        memory_in_reuse_key=False,
        budget_usd=job.budget_usd,
        monthly_limit_usd=job.monthly_limit_usd,
        a2a_task_id=job.task_id,
        a2a_request_id=str(job.req_id) if job.req_id is not None else "null",
    )


def _listed_outcomes(run_dir: Path) -> list[dict[str, Any]]:
    """Read the per-file outcomes of run_summary.json, without the preflight-only rows."""
    summary_path = run_dir / "run_summary.json"
    if not summary_path.is_file():
        return []
    summary_json = json.loads(summary_path.read_text(encoding="utf-8"))
    return [o for o in (summary_json.get("files") or []) if o.get("stopped_step") != "preflight"]


def _listed_numbers(run_dir: Path) -> dict[str, int]:
    """Map each listed file name to its number, from preflight.json."""
    path = run_dir / "preflight.json"
    if not path.is_file():
        return {}
    files = json.loads(path.read_text(encoding="utf-8")).get("files") or []
    return {str(e["name"]): int(e["file_number"]) for e in files if "name" in e and "file_number" in e}


def _status_per_file(records: list[dict[str, Any]], run_dir: Path) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """Return the status counts and, per record, its listed file number, page range, status and kit fields."""
    status_counts: dict[str, int] = {}
    status_per_file: list[dict[str, Any]] = []
    summary_outcomes = _listed_outcomes(run_dir)
    numbers = _listed_numbers(run_dir)
    for idx, rec in enumerate(records, 1):
        st = str(rec.get("status") or "Unknown")
        status_counts[st] = status_counts.get(st, 0) + 1
        listed_num = numbers.get(str(rec.get("file_name") or ""))
        if listed_num is None:
            listed_num = int(summary_outcomes[idx - 1]["file_number"]) if len(summary_outcomes) == len(records) else idx
        file_status = {
            "file_number": listed_num,
            "page_from": rec.get("page_from"),
            "page_to": rec.get("page_to"),
            "status": st,
        }
        if rec.get("kit_role"):
            file_status["kit_id"] = rec.get("kit_id")
            file_status["kit_role"] = rec.get("kit_role")
        status_per_file.append(file_status)
    return status_counts, status_per_file


def _trace_token_totals(run_dir: Path) -> tuple[int, int]:
    """Add up the input and output tokens of every trace event."""
    in_tok = 0
    out_tok = 0
    for ev in read_trace_events(run_dir / "trace.jsonl"):
        in_tok += int(ev.get("input_tokens") or 0)
        out_tok += int(ev.get("output_tokens") or 0)
    return in_tok, out_tok


def _session_status(run_dir: Path, run_id: str) -> str:
    """Return the saved status of the run's session ('finished' when none is saved)."""
    with StateStore(run_dir / "state.sqlite") as store:
        sess = store.get_session(run_id)
        if sess is None:
            return "finished"
        return str(sess.get("status") or "finished")


def _write_run_summary(job: TaskJob, records: list[dict[str, Any]]) -> dict[str, Any]:
    """Build the safe summary (no record content), write a2a_summary.json and return it."""
    status_counts, status_per_file = _status_per_file(records, job.run_dir)
    in_tok, out_tok = _trace_token_totals(job.run_dir)
    summary = {
        "run_id": job.run_id,
        "status_per_file": status_per_file,
        "status_counts": status_counts,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "records_file": "records.json",
    }
    (job.run_dir / "a2a_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def _update_app_run_status_from_summary(job: TaskJob) -> None:
    """Mirror RunManager status mapping into app_runs based on run_summary.json and STOP."""
    if job.app_store is None or job.app_run is None:
        return
    summary_path = job.run_dir / "run_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    end_status, end_message = run_end_status(summary, (job.run_dir / "STOP").exists())
    job.app_store.update_run_status(job.run_id, end_status, end_message)


def execute_task(
    job: TaskJob,
    model_factory: Callable[[], ModelClient],
    registry: TaskRegistry,
    task_record: dict[str, Any],
    done_event: threading.Event,
) -> None:
    """Thread body: run the pipeline, then record the end state; any error marks the task failed."""
    try:
        model = model_factory()
        if job.app_store is not None and job.app_run is not None:
            job.app_store.wait_for_turn(job.run_id, job.run_dir / "STOP")
        records = _run_pipeline(job, model)
        if job.app_run is not None:
            stored = job.app_store.get_run(str(job.app_run["run_id"]), str(job.app_run["user_id"]))
            stamp_file_ids(records, (stored or {}).get("files") or [])
        atomic_write_json(job.run_dir / "records.json", records)
        if job.app_store is not None and job.app_run is not None:
            sync_run_review_records_to_store(job.app_store, run=job.app_run, run_dir=job.run_dir)
            _update_app_run_status_from_summary(job)
        sess_status = _session_status(job.run_dir, job.run_id)
        summary = _write_run_summary(job, records)
        registry.mark_finished(task_record, map_session_status_to_task_state(sess_status), summary)
    except BudgetExceededError as exc:
        _LOG.warning("A2A task %s stopped: %s", job.task_id, exc)
        if job.app_store is not None and job.app_run is not None:
            job.app_store.update_run_status(job.run_id, "stopped", BUDGET_STOP_MESSAGE)
        registry.mark_failed(task_record)
    except MonthlyLedgerError as exc:
        _LOG.warning("A2A task %s stopped: %s", job.task_id, exc)
        if job.app_store is not None and job.app_run is not None:
            job.app_store.update_run_status(job.run_id, "failed", str(exc))
        registry.mark_failed(task_record)
    except Exception as exc:  # noqa: BLE001
        _LOG.error("A2A task %s failed: %s: %s", job.task_id, type(exc).__name__, exc)
        if job.app_store is not None and job.app_run is not None:
            job.app_store.update_run_status(job.run_id, "failed", f"Run failed: {type(exc).__name__}")
        registry.mark_failed(task_record)
    finally:
        done_event.set()

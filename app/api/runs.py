"""Background extraction run manager, progress reporting, stop, resume, and retry-failed."""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import sys
import threading
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fastapi import status

from sds_core.io.excel_io import read_input_list
from sds_core.memory import lesson_store_in
from sds_core.read.file_finder import find_files
from sds_core.runtime.atomic_io import atomic_write_json
from sds_core.runtime.heldout import HeldOutReserveError, check_reserve
from sds_core.runtime.model import HostedOpenAIModel, ModelClient, ModelTimeoutError
from sds_core.runtime.run.context import default_run_reuse_keys
from sds_core.runtime.run.summary import BUDGET_STOP_MESSAGE, run_end_status
from sds_core.runtime.run.support import new_run_id
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.spend.budget import (
    NO_CAP_DETAIL,
    BudgetExceededError,
    load_model_pricing_rates,
    read_run_spend,
    read_run_spend_status,
    usd_to_inr,
    validate_budget_usd,
)
from sds_core.runtime.spend.monthly_ledger import (
    MonthlyLedgerError,
    check_monthly_limit_before_call,
    read_monthly_spend_summary,
    resolve_effective_monthly_limit_usd,
)
from sds_core.runtime.store.review_sync import stamp_file_ids
from sds_core.runtime.store.state import StateStore
from sds_core.runtime.trace import read_trace_events

from .public import MINUTE_MESSAGE, PublicSettings, Quota, hide_cost, pages_over_limit
from .review import sync_run_review_records, validate_safe_id
from .samples import SampleModel, load_samples, sample_for_batch
from .settings import AppSettings
from .store import AppStore, RunConflictError
from .uploads import batch_file_path, batch_list_path, sanitise_display_filename

_logger = logging.getLogger(__name__)
DISABLED_STOP_MESSAGE = "Run stopped because the account was disabled."

_SAFE_CONFIG_KEYS = (
    "GEMINI_API_KEY",
    "Gemini_API_Key",
    "HOSTED_API_KEY",
    "GEMINI_MODEL_NAME",
    "HOSTED_MODEL_NAME",
    "GROQ_GPTOSS_MODEL_NAME",
    "GEMINI_BASE_URL",
    "HOSTED_BASE_URL",
    "HOSTED_PROFILE",
    "LOCAL_MODEL_NAME",
)


# Result statuses that mean a file needs no further model call, the one to show first.
_DONE_STATUSES = ("Needs Review", "Ready", "Not an SDS")


def _done_status(statuses: Sequence[str | None]) -> str:
    """The status shown for a finished file whose results have these statuses."""
    return next(s for s in _DONE_STATUSES if s in statuses)


class RunValidationError(Exception):
    """Client-safe run validation error carrying HTTP status and safe detail."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


SPEND_CAP_MESSAGE = (
    "This demo has reached its monthly limit. You can try a sample or run with your own Gemini key."
)


def default_model_factory() -> ModelClient:
    """Create the default hosted model client from environment / .env."""
    return HostedOpenAIModel.from_env()


def _safe_model_config_error(exc: Exception) -> str:
    msg = str(exc)
    for key in _SAFE_CONFIG_KEYS:
        if key in msg:
            return f"Model configuration missing or invalid: {key}."
    return "Model configuration or API key is missing or invalid; check .env."


def _safe_run_failure_message(exc: Exception) -> str:
    if isinstance(exc, ModelTimeoutError):
        return "Model request timed out."
    if "Model check failed" in str(exc):
        return "Model readiness check failed. If you used your own Gemini key, check that it is correct and active."
    return "Extraction run failed due to a model or provider error."


def _run_dir(data_dir: Path, run_id: str) -> Path:
    return data_dir / "runs" / run_id


def _inputs_dir(run_dir: Path) -> Path:
    return run_dir / "inputs"


def _stop_file(run_dir: Path) -> Path:
    return run_dir / "STOP"


def _records_file(run_dir: Path) -> Path:
    return run_dir / "records.json"


def _copy_batch_snapshot(
    batch: dict[str, Any],
    *,
    data_dir: Path,
    run_dir: Path,
) -> tuple[list[dict[str, Any]], bool]:
    inputs_root = _inputs_dir(run_dir)
    inputs_root.mkdir(parents=True, exist_ok=True)
    copied_files: list[dict[str, Any]] = []
    for seq, file_rec in enumerate(batch.get("files") or []):
        file_id = str(file_rec["file_id"])
        safe_name = sanitise_display_filename(str(file_rec["name"]), default_ext=".pdf")
        src = batch_file_path(data_dir, str(batch["batch_id"]), file_id)
        rel_path = Path("inputs") / f"{seq:04d}_{file_id}" / safe_name
        dst = run_dir / rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied_files.append(
            {
                "file_id": file_id,
                "name": safe_name,
                "rel_input_path": str(rel_path),
                "sha256": str(file_rec["sha256"]),
            }
        )

    has_list = False
    list_src = batch_list_path(data_dir, str(batch["batch_id"]))
    if batch.get("list_file") is not None and list_src.is_file():
        shutil.copy2(list_src, run_dir / "input_list.xlsx")
        has_list = True

    return copied_files, has_list


def _resolve_target_files_for_run(run: dict[str, Any], run_dir: Path) -> tuple[list[Path], dict[str, Any] | None]:
    if run.get("has_list"):
        list_path = run_dir / "input_list.xlsx"
        input_data = read_input_list(list_path)
        finder_result = find_files(input_data["names"], _inputs_dir(run_dir))
        found_paths = [Path(item["path"]) for item in finder_result["results"] if item["status"] == "found"]
        return found_paths, finder_result
    return [run_dir / item["rel_input_path"] for item in run["files"]], None


def _count_files_to_send_and_verify_reuse(
    run: dict[str, Any],
    run_dir: Path,
    *,
    model_name: str,
    prompt_version: str,
    context_size: int | None,
) -> int:
    if (
        model_name != run["model_name"]
        or prompt_version != run["prompt_version"]
        or context_size != run["context_size"]
    ):
        raise RunValidationError(
            status.HTTP_409_CONFLICT,
            "Configured model or run settings differ from the recorded run settings; refusing to re-run finished files.",
        )

    state_db = run_dir / "state.sqlite"
    if not state_db.is_file():
        return len(run["files"])

    code_ref_hash = default_run_reuse_keys()[1]
    with StateStore(state_db) as st:
        done_rows = st._conn.execute(
            "SELECT file_hash, file_name, status FROM extractions WHERE run_id = ?",
            (run["run_id"],),
        ).fetchall()
        for row_hash, row_name, row_status in done_rows:
            if str(row_status) in ("Ready", "Needs Review"):
                rec, reason = st.get_completed(
                    run["run_id"],
                    str(row_hash),
                    model_name,
                    prompt_version,
                    context_size=context_size,
                    code_ref_hash=code_ref_hash,
                )
                if rec is None:
                    raise RunValidationError(
                        status.HTTP_409_CONFLICT,
                        f"Finished unit {row_name} would be re-sent ({reason}); refusing to resume.",
                    )

    progress = _compute_run_progress(run, run_dir)
    return int(progress["files_to_send"])


def _matches_file_hash(candidate_hash: str, file_sha256: str) -> bool:
    return candidate_hash == file_sha256 or candidate_hash.startswith(f"{file_sha256}:")


def _emit_file_done_line(run_id: str, pos: int, total: int, file_name: str, file_status: str, elapsed: float) -> None:
    """Write one terminal summary line when a file finishes processing in the web app."""
    sys.stdout.write(f"run {run_id} | file {pos}/{total} ({file_name}) | status={file_status} | {elapsed:.2f}s\n")
    sys.stdout.flush()


def _compute_run_progress(run: dict[str, Any], run_dir: Path) -> dict[str, Any]:
    run_status = str(run["status"])
    state_db = run_dir / "state.sqlite"
    extraction_rows: list[tuple[str, str]] = []

    if state_db.is_file():
        with StateStore(state_db) as st:
            extraction_rows = st.list_run_progress_rows(run["run_id"])

    trace_steps: list[tuple[str, str, str]] = []
    trace_path = run_dir / "trace.jsonl"
    if trace_path.is_file():
        try:
            for ev in read_trace_events(trace_path):
                ev_hash = str(ev.get("file_hash") or "")
                ev_step = str(ev.get("step") or "")
                ev_outcome = str(ev.get("outcome") or "")
                if ev_hash and ev_hash != "preflight" and ev_step:
                    trace_steps.append((ev_hash, ev_step, ev_outcome))
        except (OSError, ValueError) as exc:
            _logger.warning("Could not read the trace of run %s: %s", run["run_id"], type(exc).__name__)

    found_rel_paths: set[str] | None = None
    target_rel_order: list[str] = [str(item["rel_input_path"]) for item in run["files"]]
    if run.get("has_list"):
        try:
            found_paths, finder_result = _resolve_target_files_for_run(run, run_dir)
            found_rel_paths = {str(p.relative_to(run_dir)) for p in found_paths}
            if finder_result is not None:
                target_rel_order = [
                    str(Path(it["path"]).relative_to(run_dir)) if it.get("path") else ""
                    for it in finder_result.get("results", [])
                ]
        except (OSError, ValueError) as exc:
            _logger.warning("Could not resolve the file list of run %s: %s", run["run_id"], type(exc).__name__)
            found_rel_paths = None

    summary_outcomes: list[dict[str, Any]] = []
    backup_key_used: dict[str, Any] | None = None
    summary_path = run_dir / "run_summary.json"
    if summary_path.is_file():
        try:
            summary_data = json.loads(summary_path.read_text(encoding="utf-8"))
            summary_outcomes = list(summary_data.get("files") or [])
            raw_bk = summary_data.get("backup_key_used")
            if isinstance(raw_bk, dict):
                backup_key_used = raw_bk
        except (OSError, ValueError) as exc:
            _logger.warning("Could not read run_summary.json of run %s: %s", run["run_id"], type(exc).__name__)
            summary_outcomes = []

    outcomes_by_rel: dict[str, dict[str, Any]] = {}
    not_done_rels: set[str] = set()  # any SDS of the file left undone, further ones the agent found included
    for outcome in summary_outcomes:
        fnum = outcome.get("file_number")
        if isinstance(fnum, int) and 1 <= fnum <= len(target_rel_order):
            rel = target_rel_order[fnum - 1]
            if rel and rel not in outcomes_by_rel:
                outcomes_by_rel[rel] = outcome
            if rel and outcome.get("status") == "Not Done":
                not_done_rels.add(rel)

    pf_failed_by_hash: dict[str, dict[str, Any]] = {}
    preflight_path = run_dir / "preflight.json"
    if preflight_path.is_file():
        try:
            pf_data = json.loads(preflight_path.read_text(encoding="utf-8"))
            for pf_item in pf_data.get("files") or []:
                item_hash = str(pf_item.get("file_hash") or "")
                if not item_hash:
                    continue
                if pf_item.get("status") != "ok" or pf_item.get("page_limit_exceeded"):
                    pf_failed_by_hash[item_hash] = pf_item
        except (OSError, ValueError) as exc:
            _logger.warning("Could not read preflight.json of run %s: %s", run["run_id"], type(exc).__name__)

    file_progress: list[dict[str, Any]] = []
    files_to_send = 0
    for item in run["files"]:
        fh = str(item["sha256"])
        name = str(item["name"])
        rel_path = str(item["rel_input_path"])

        if found_rel_paths is not None and rel_path not in found_rel_paths:
            file_progress.append(
                {
                    "file_id": item["file_id"],
                    "name": name,
                    "status": "skipped",
                    "extraction_status": None,
                }
            )
            continue

        unit_ext_statuses = [st_val for rhash, st_val in extraction_rows if _matches_file_hash(rhash, fh)]
        unit_trace = [(st_name, out) for rhash, st_name, out in trace_steps if _matches_file_hash(rhash, fh)]
        has_pre_model_read_error = any(
            st_name == "read_pdf" and out in ("encrypted", "damaged_or_invalid_pdf", "missing_file", "read_error")
            for st_name, out in unit_trace
        )
        has_page_limit = any(st_name == "page_limit_exceeded" for st_name, _ in unit_trace)

        outcome_obj = outcomes_by_rel.get(rel_path)
        stopped_step = str(outcome_obj.get("stopped_step") or "") if outcome_obj else ""
        pf_fail = pf_failed_by_hash.get(fh)
        if stopped_step == "page_limit_exceeded" or has_page_limit or (pf_fail and pf_fail.get("page_limit_exceeded")):
            f_status = "finished"
            detail_status: str | None = str(outcome_obj.get("status") if outcome_obj else "Needs Review")
        elif stopped_step == "same_file":
            f_status = "finished"
            detail_status = str(outcome_obj.get("status") or "Needs Review")
        elif stopped_step == "preflight" or (pf_fail is not None and not pf_fail.get("page_limit_exceeded")):
            f_status = "failed"
            detail_status = "Failed"
        elif run_status != "running" and rel_path in not_done_rels:
            f_status = "not_done"
            detail_status = "Not Done"
            files_to_send += 1
        elif unit_ext_statuses and all(s in _DONE_STATUSES for s in unit_ext_statuses):
            f_status = "finished"
            detail_status = _done_status(unit_ext_statuses)
        elif any(s == "Failed" for s in unit_ext_statuses) or (
            run_status != "running" and outcome_obj and outcome_obj.get("status") == "Failed"
        ):
            f_status = "failed"
            detail_status = "Failed"
            if not has_pre_model_read_error:
                files_to_send += 1
        elif unit_trace:
            if run_status == "running":
                f_status = "running"
                detail_status = unit_trace[-1][0]
            else:
                f_status = "not_done"
                detail_status = "Not Done"
                files_to_send += 1
        else:
            if run_status == "running":
                f_status = "waiting"
                detail_status = None
            else:
                f_status = "not_done"
                detail_status = "Not Done"
                files_to_send += 1

        file_progress.append(
            {
                "file_id": item["file_id"],
                "name": name,
                "status": f_status,
                "extraction_status": detail_status,
            }
        )

    spend_usd, spend_inr, _ = read_run_spend_status(run_dir, model_name=str(run["model_name"]))
    budget_usd = run.get("budget_usd")
    budget_inr = round(usd_to_inr(float(budget_usd)), 4) if budget_usd is not None else None

    try:  # rows taken from the same file's earlier run carry this note
        records = json.loads(_records_file(run_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        records = []
    from_cache = any(
        event.get("rule") == "reused_record" for record in records for event in record.get("conversion_events") or []
    )

    return {
        "from_cache": from_cache,
        "run_id": run["run_id"],
        "batch_id": run["batch_id"],
        "status": run_status,
        "message": run["message"],
        "model_name": run["model_name"],
        "budget_usd": budget_usd,
        "budget_inr": budget_inr,
        "spend_usd": round(spend_usd, 6) if spend_usd is not None else "unknown",
        "spend_inr": round(spend_inr, 4) if spend_inr is not None else "unknown",
        "backup_key_used": backup_key_used,
        "files_to_send": files_to_send,
        "created_at": run["created_at"],
        "updated_at": run["updated_at"],
        "files": file_progress,
    }


_ALLOWED_RUN_STATUSES = frozenset({"running", "finished", "stopped", "failed", "interrupted"})


def _snapshot_and_clear_file_state_db(
    state_db: Path, *, run_id: str, file_sha256: str
) -> dict[str, list[tuple[Any, ...]]]:
    """Snapshot and remove cached extraction and position rows for one file before re-running it."""
    if not state_db.is_file():
        return {"extractions": [], "record_positions": []}
    with StateStore(state_db) as st:
        backup = st.snapshot_file(run_id, file_sha256)
    _clear_file_from_state_db(state_db, run_id=run_id, file_sha256=file_sha256)
    return backup


def _restore_file_state_db(
    state_db: Path,
    *,
    run_id: str,
    file_sha256: str,
    backup: dict[str, list[tuple[Any, ...]]],
) -> None:
    """Restore previously snapshotted state.sqlite rows for one file after a failed or stopped re-run."""
    if not state_db.is_file():
        return
    with StateStore(state_db) as st:
        st.restore_file_snapshot(run_id, file_sha256, backup)


def _clear_file_from_state_db(state_db: Path, *, run_id: str, file_sha256: str) -> None:
    """Remove cached extraction and position rows for one file before re-running it."""
    if not state_db.is_file():
        return
    with StateStore(state_db) as st:
        st.clear_file(run_id, file_sha256)


def _record_matches_target_file(
    rec: dict[str, Any],
    *,
    file_name: str,
    file_id: str | None = None,
    file_sha256: str | None = None,
) -> bool:
    """Return True if a record belongs to the target file, preferring file_id/file_hash over file_name."""
    rec_file_id = str(rec.get("file_id") or "")
    if rec_file_id and file_id:
        return rec_file_id == file_id
    rec_hash = str(rec.get("file_hash") or "")
    if rec_hash and file_sha256:
        return rec_hash == file_sha256
    return str(rec.get("file_name") or "") == file_name


def _merge_single_file_records(
    existing_records: list[dict[str, Any]],
    new_records: list[dict[str, Any]],
    *,
    file_name: str,
    file_id: str | None = None,
    file_sha256: str | None = None,
) -> list[dict[str, Any]]:
    """Replace existing records for the target file with new_records, preserving other files' records."""
    kept = [
        r
        for r in existing_records
        if not _record_matches_target_file(
            r,
            file_name=file_name,
            file_id=file_id,
            file_sha256=file_sha256,
        )
    ]
    return kept + new_records


_SUMMED_TOTALS = (
    "http_requests", "http_errors", "retries", "timeouts", "transient_retries", "total_steps", "elapsed_seconds",
    "tokens", "tokens_by_role", "tool_calls_by_tool",
)


def _add_numbers(old: Any, new: Any) -> Any:
    if isinstance(old, dict) or isinstance(new, dict):
        old, new = old or {}, new or {}
        return {key: _add_numbers(old.get(key), new.get(key)) for key in [*old, *(k for k in new if k not in old)]}
    if old is None or new is None:
        return new if old is None else old
    if isinstance(old, str) or isinstance(new, str):  # "unknown" stays unknown
        return old if isinstance(old, str) else new
    return round(old + new, 9)


def _add_run_totals(prev_summary: dict[str, Any], rerun_summary: dict[str, Any]) -> dict[str, Any]:
    """The run's tokens, spend and counters: what it had plus what the re-run used."""
    merged = dict(prev_summary)
    for key in (*_SUMMED_TOTALS, "spend_usd", "spend_inr"):
        if key in prev_summary or key in rerun_summary:
            merged[key] = _add_numbers(prev_summary.get(key), rerun_summary.get(key))
    old_timing, new_timing = prev_summary.get("timing"), rerun_summary.get("timing")
    if old_timing and new_timing:
        merged["timing"] = dict(old_timing) | {
            key: _add_numbers(old_timing.get(key), new_timing.get(key))
            for key in ("elapsed_seconds", "file_seconds_total")
        }
    return merged


def _merge_single_file_run_summary(
    prev_summary: dict[str, Any] | None,
    rerun_summary: dict[str, Any],
    *,
    file_number: int,
) -> dict[str, Any]:
    """Merge a single-file re-run summary into the existing run_summary.json."""
    if not prev_summary:
        return rerun_summary
    merged = _add_run_totals(prev_summary, rerun_summary)
    rerun_files = [dict(f) for f in (rerun_summary.get("files") or []) if isinstance(f, dict)]
    for entry in rerun_files:
        entry["file_number"] = file_number
    kept_files = [
        f
        for f in (prev_summary.get("files") or [])
        if isinstance(f, dict) and int(f.get("file_number") or 0) != file_number
    ]
    combined_files = sorted(kept_files + rerun_files, key=lambda f: int(f.get("file_number") or 0))
    merged["files"] = combined_files
    # Counted from the per-file outcomes, as the first run does: they include listed files that have no record.
    status_counts = Counter(str(f.get("status") or "Unknown") for f in combined_files)
    not_done_count = int(status_counts.get("Not Done", 0))
    merged["counts_per_status"] = dict(status_counts)
    merged["not_done_count"] = not_done_count
    merged["incomplete"] = not_done_count > 0
    merged["stopped_early"] = bool(rerun_summary.get("stopped_early"))
    merged["budget_stopped"] = bool(rerun_summary.get("budget_stopped"))
    merged["user_stopped"] = bool(rerun_summary.get("user_stopped"))
    merged["time_limit_reached"] = bool(rerun_summary.get("time_limit_reached"))
    if rerun_summary.get("backup_key_used") is not None:
        merged["backup_key_used"] = rerun_summary["backup_key_used"]
    return merged
def _listed_file_number(run_dir: Path, target_pdf: Path, *, file_sha256: str, fallback: int) -> int:
    """The number the run's own file list gives this file (a list run also numbers files it never found)."""
    try:
        entries = json.loads((run_dir / "preflight.json").read_text(encoding="utf-8")).get("files") or []
    except (OSError, ValueError):
        return fallback
    by_path = [e for e in entries if e.get("path") and Path(str(e["path"])).resolve() == target_pdf]
    matches = by_path or [e for e in entries if str(e.get("file_hash") or "") == file_sha256]
    return int(matches[0]["file_number"]) if matches else fallback


class RunManager:
    """Coordinates background extraction runs, stop signals, resume, and retry-failed."""

    def __init__(
        self,
        *,
        settings: AppSettings,
        store: AppStore,
        model_factory: Callable[[], ModelClient] | None = None,
        public: PublicSettings | None = None,
        own_key_model_factory: Callable[[str, Path], ModelClient] | None = None,
    ) -> None:
        self._public = public
        self._own_key_model_factory = own_key_model_factory or self._model_for_own_key
        self.quota: Quota | None = None  # set by the app in public mode
        self.deferred = False  # serverless: a run is recorded, and done inside a later drive request
        self.spend: Any = None  # serverless: the shared monthly cap of the site's key
        self._settings = settings
        self._store = store
        self._model_factory = model_factory or default_model_factory
        self._threads: dict[str, threading.Thread] = {}
        self._threads_lock = threading.Lock()

    @property
    def store(self) -> AppStore:
        """Return the AppStore instance used by this RunManager."""
        return self._store

    @property
    def settings(self) -> AppSettings:
        """Return the AppSettings instance used by this RunManager."""
        return self._settings

    def join_all(self, timeout: float = 5.0) -> None:
        """Wait for any active background run threads to finish."""
        with self._threads_lock:
            threads = list(self._threads.values())
        for thread in threads:
            thread.join(timeout=timeout)

    def stop_user_runs(self, user_id: str) -> list[str]:
        """Ask every running run of one user to stop; return the runs that were asked."""
        return [
            run_id
            for run_id in self._store.running_run_ids(user_id)
            if self.request_stop(run_id, user_id)["stop_requested"]
        ]

    def _lessons(self) -> dict[str, Any]:
        """Approved lessons apply to every run; a finished file stays finished when the lessons later change."""
        return {"use_memory": True, "lesson_store": lesson_store_in(self.settings.data_dir), "memory_in_reuse_key": False}

    def _end_status(self, user_id: str, summary: dict[str, Any], run_dir: Path) -> tuple[str, str]:
        """``run_end_status``, saying so when the stop came from disabling the account."""
        end_status, end_message = run_end_status(summary, _stop_file(run_dir).exists())
        if end_status == "stopped" and end_message != BUDGET_STOP_MESSAGE and self._store.is_disabled(user_id):
            end_message = DISABLED_STOP_MESSAGE
        return end_status, end_message

    def _build_model(self) -> ModelClient:
        try:
            if self._model_factory is default_model_factory:
                profile = self._store.get_app_preferences().get("model_profile")
                if profile:
                    return HostedOpenAIModel.from_env(profile=str(profile))
            return self._model_factory()
        except Exception as exc:
            raise RunValidationError(status.HTTP_400_BAD_REQUEST, _safe_model_config_error(exc)) from exc

    def _model_for_own_key(self, own_key: str, run_dir: Path) -> ModelClient:
        """A client on the visitor's own key. Its spend goes to the run's folder, not the site's monthly total."""
        assert self._public is not None
        return HostedOpenAIModel(
            base_url=self._public.model_base_url,
            api_key=own_key,
            model_name=self._public.model_name,
            profile="gemini",
            ledger_path=run_dir / "own_key_ledger.jsonl",
        )

    def _check_public_files(self, batch: dict[str, Any]) -> None:
        assert self._public is not None
        limit = self._public.max_pages_per_file
        folder = self._settings.data_dir / "batches" / str(batch["batch_id"])
        name = pages_over_limit(sorted(folder.rglob("*.pdf")), limit)
        if name is not None:
            raise RunValidationError(
                status.HTTP_400_BAD_REQUEST, f"{name} has more than {limit} pages, the limit of the public demo."
            )

    def _already_read(self, user_id: str, files: Sequence[dict[str, Any]]) -> bool:
        """True when every file was read without failure in an earlier finished run of this user."""
        done: set[str] = set()
        for run in self._store.list_runs(user_id, status="finished", limit=200):
            path = _records_file(_run_dir(self._settings.data_dir, str(run["run_id"])))
            try:
                records = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if records and not any(record.get("status") in ("Failed", "Not Done") for record in records):
                done.update(str(item["sha256"]) for item in (self._store.get_run(run["run_id"], user_id) or {})["files"])
        return bool(files) and all(str(item["sha256"]) in done for item in files)

    def _take_public_run(self, address: str) -> None:
        """Count one run on the site's key, refusing it when today's limit is reached."""
        assert self._public is not None and self.quota is not None
        reached = self.quota.take(
            "run", address, per_address=self._public.runs_per_visitor_per_day, total=self._public.runs_per_day
        )
        if reached is None:
            return
        whose = "You have used today's free runs" if reached == "address" else "This demo has reached its daily limit"
        raise RunValidationError(
            status.HTTP_429_TOO_MANY_REQUESTS, f"{whose}. You can run with your own Gemini key, try a sample, or come back tomorrow."
        )

    def model_for_one_call(self, budget_usd: float | None, *, no_cap: bool) -> ModelClient:
        """The run model for a single call outside a run, under the same limit and cap rules."""
        model = self._build_model()
        self._check_monthly_limit_for_model(model)
        if budget_usd is None:
            budget_usd = self._store.get_app_preferences().get("default_run_budget_usd")
        self._require_cap(model, budget_usd, no_cap)
        return model

    def run_preferences(self) -> dict[str, Any]:
        """The saved model profile, default run budget and monthly limit."""
        return self._store.get_app_preferences()

    def _needs_no_cap(self, run_budget_usd: float | None) -> bool:
        """True when neither the run nor the saved settings give a spending cap."""
        return run_budget_usd is None and self._store.get_app_preferences().get("default_run_budget_usd") is None

    def _require_cap(self, model: ModelClient, budget_usd: float | None, no_cap: bool) -> None:
        """A hosted run needs a spending cap or an explicit confirmation that it has none."""
        if getattr(model, "is_hosted", False) and budget_usd is None and not no_cap:
            raise RunValidationError(status.HTTP_400_BAD_REQUEST, f"{NO_CAP_DETAIL} (no_cap=true)")

    def _refuse_reserved(
        self, files: Sequence[dict[str, Any]], model: ModelClient, allow: Sequence[str]
    ) -> None:
        """Refuse held-out reserve files (by content hash) before anything is sent."""
        try:
            check_reserve(
                ((str(rf["name"]), str(rf["sha256"])) for rf in files),
                allow=allow,
                hosted=bool(getattr(model, "is_hosted", False)),
            )
        except HeldOutReserveError as exc:
            raise RunValidationError(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    def _launch_thread(
        self,
        run: dict[str, Any],
        model: ModelClient,
        *,
        allow_reserved: Sequence[str] = (),
        own_key: bool = False,
        inline: bool = False,
    ) -> None:
        run_id = str(run["run_id"])
        run_dir = _run_dir(self._settings.data_dir, run_id)
        if self.deferred and not inline:
            sample = getattr(model, "sample_id", None)
            kind = "sample" if sample else "own" if own_key else "server"
            atomic_write_json(run_dir / "job.json", {"kind": kind, "sample": sample})
            return

        def _worker() -> None:
            finished_cleanly = False
            try:
                self._store.wait_for_turn(run_id, _stop_file(run_dir))
                file_paths, finder_result = _resolve_target_files_for_run(run, run_dir)
                records = run_extraction(
                    file_paths,
                    model,
                    db_path=run_dir / "state.sqlite",
                    trace_path=run_dir / "trace.jsonl",
                    run_dir=run_dir,
                    run_id=run_id,
                    finder_result=finder_result,
                    user_id=str(run["user_id"]),
                    **self._lessons(),
                    budget_usd=run.get("budget_usd"),
                    monthly_limit_usd=None if own_key else self._effective_monthly_limit(),
                    allow_reserved=allow_reserved,
                    on_file_done=lambda pos, total, fname, st, sec: _emit_file_done_line(
                        run_id, pos, total, fname, st, sec
                    ),
                )
                stamp_file_ids(records, run["files"], finder_result)
                atomic_write_json(_records_file(run_dir), records)
                sync_run_review_records(self._store, run=run, run_dir=run_dir)

                summary_path = run_dir / "run_summary.json"
                summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
                end_status, end_message = self._end_status(str(run["user_id"]), summary, run_dir)
                self._store.update_run_status(run_id, end_status, end_message)
                finished_cleanly = True
            except BudgetExceededError:
                self._store.update_run_status(run_id, "stopped", BUDGET_STOP_MESSAGE)
                finished_cleanly = True
            except MonthlyLedgerError as exc:
                _logger.exception("Run %s failed due to monthly ledger error", run_id)
                self._store.update_run_status(run_id, "failed", str(exc))
                finished_cleanly = True
            except (RuntimeError, ValueError, OSError, ModelTimeoutError) as exc:
                _logger.exception("Run %s failed (%s)", run_id, type(exc).__name__)
                self._store.update_run_status(run_id, "failed", _safe_run_failure_message(exc))
                finished_cleanly = True
            finally:
                if not finished_cleanly:
                    _logger.error("Run %s exited unexpectedly without finishing cleanly", run_id)
                    self._store.update_run_status(run_id, "failed", "Extraction run failed unexpectedly.")
                with self._threads_lock:
                    self._threads.pop(run_id, None)

        if inline:
            _worker()
            return
        thread = threading.Thread(target=_worker, name=f"sds-run-{run_id}", daemon=True)
        with self._threads_lock:
            self._threads[run_id] = thread
        thread.start()

    def drive_run(self, run_id: str, user_id: str, *, own_key: str | None = None) -> dict[str, Any]:
        """Do a recorded run now, inside this request (serverless hosting)."""
        run = self._store.get_run(run_id, user_id)
        if run is None:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
        run_dir = _run_dir(self._settings.data_dir, run_id)
        job_path = run_dir / "job.json"
        if run["status"] != "running" or not job_path.is_file():
            raise RunValidationError(status.HTTP_409_CONFLICT, "This run is not waiting to be done.")
        job = json.loads(job_path.read_text(encoding="utf-8"))
        reservation = None
        if job["kind"] == "sample":
            model: ModelClient = SampleModel(next(s for s in load_samples() if s.id == job["sample"]))
        elif job["kind"] == "own":
            if not own_key:
                raise RunValidationError(status.HTTP_400_BAD_REQUEST, "Send your Gemini key again to do this run.")
            model = self._own_key_model_factory(own_key, run_dir)
        else:
            model = self._build_model()
            if self.spend is not None:
                reservation = self.spend.reserve(float(run["budget_usd"]))
                if reservation is None:
                    job_path.unlink()
                    self._store.update_run_status(run_id, "failed", SPEND_CAP_MESSAGE)
                    raise RunValidationError(status.HTTP_429_TOO_MANY_REQUESTS, SPEND_CAP_MESSAGE)
        job_path.unlink()  # done once, whatever happens next
        for other in self._store.running_run_ids(user_id):  # never picked up: it must not hold this one back
            if other != run_id:
                self._store.update_run_status(other, "interrupted", "The run did not start. Please run the file again.")
        self._launch_thread(run, model, own_key=job["kind"] != "server", inline=True)
        if reservation is not None:
            used, _, _ = read_run_spend(run_dir, model_name=model.model_name)
            self.spend.settle(reservation, float(run["budget_usd"]), used)
        return {"run_id": run_id, "status": self._store.get_run(run_id, user_id)["status"]}

    def start_run(
        self,
        batch_id: str,
        user_id: str,
        *,
        confirm: bool,
        budget_usd: float | None = None,
        allow_reserved: Sequence[str] = (),
        no_cap: bool = False,
        own_key: str | None = None,
        address: str = "local",
    ) -> dict[str, Any]:
        """Validate confirmation, batch, budget, and model config; snapshot files; launch run."""
        if not confirm:
            raise RunValidationError(
                status.HTTP_400_BAD_REQUEST,
                "Explicit confirmation (confirm=true) is required before sending files to a hosted model.",
            )
        try:
            validated_budget = validate_budget_usd(budget_usd)
        except (ValueError, TypeError) as exc:
            raise RunValidationError(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

        batch = self._store.get_batch(batch_id, user_id)
        if batch is None:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Batch not found")
        if not batch.get("files"):
            raise RunValidationError(status.HTTP_400_BAD_REQUEST, "Cannot start a run on an empty batch.")
        run_id = new_run_id()
        run_dir = _run_dir(self._settings.data_dir, run_id)
        # A key sent on a private install is ignored: only the public site takes a visitor's key.
        own_key = own_key if self._public is not None else None
        sample = None
        if self._public is not None:
            assert self.quota is not None
            if self.quota.too_fast(address, self._public.runs_per_visitor_per_minute):
                raise RunValidationError(status.HTTP_429_TOO_MANY_REQUESTS, MINUTE_MESSAGE)
            sample = sample_for_batch(self._settings.data_dir / "batches" / str(batch["batch_id"]))
            # A visitor never chooses the cap, lifts it or unlocks reserved files.
            self._check_public_files(batch)
            validated_budget = None if own_key else self._public.run_budget_usd
            allow_reserved = ()
            no_cap = bool(own_key)  # their own key, their own bill
        if sample is not None:  # a recorded run: no key, no model call, nothing to cap or count
            own_key, validated_budget, no_cap = None, None, True
            model = SampleModel(sample)
        elif own_key:
            model = self._own_key_model_factory(own_key, run_dir)
        else:
            model = self._build_model()
            self._check_monthly_limit_for_model(model)
            if validated_budget is None:
                validated_budget = self._store.get_app_preferences().get("default_run_budget_usd")
        self._require_cap(model, validated_budget, no_cap)
        if validated_budget is not None and load_model_pricing_rates(model.model_name) is None:
            raise RunValidationError(
                status.HTTP_400_BAD_REQUEST,
                f"Model {model.model_name!r} has no listed price in reference/pricing.json; cannot enforce budget.",
            )

        try:
            copied_files, has_list = _copy_batch_snapshot(batch, data_dir=self._settings.data_dir, run_dir=run_dir)
            self._refuse_reserved(copied_files, model, allow_reserved)
            # a file this visitor already had read comes back from the cache, so it costs no daily run
            if self._public is not None and not own_key and sample is None and not self._already_read(user_id, copied_files):
                if self.spend is not None and not self.spend.has_room(float(validated_budget or 0)):
                    raise RunValidationError(status.HTTP_429_TOO_MANY_REQUESTS, SPEND_CAP_MESSAGE)
                self._take_public_run(address)
            context_size = getattr(model, "context_size", None)
            prompt_version, _ = default_run_reuse_keys()
            run = self._store.try_create_run(
                run_id=run_id,
                user_id=user_id,
                batch_id=batch_id,
                model_name=model.model_name,
                prompt_version=prompt_version,
                context_size=int(context_size) if context_size is not None else None,
                has_list=has_list,
                budget_usd=validated_budget,
                files=copied_files,
            )
        except RunConflictError as exc:
            shutil.rmtree(run_dir, ignore_errors=True)
            raise RunValidationError(status.HTTP_409_CONFLICT, str(exc)) from exc
        except BaseException:
            shutil.rmtree(run_dir, ignore_errors=True)
            raise

        self._launch_thread(run, model, allow_reserved=allow_reserved, own_key=bool(own_key) or sample is not None)
        return {
            "run_id": run_id,
            "status": "running",
            "files_to_send": len(copied_files),
            **({"needs_drive": True} if self.deferred else {}),
        }

    def list_runs_summary(
        self,
        user_id: str,
        *,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return recent user-owned runs with file counts and spend summary."""
        if status_filter is not None and status_filter not in _ALLOWED_RUN_STATUSES:
            raise RunValidationError(status.HTTP_400_BAD_REQUEST, f"Invalid run status filter: {status_filter!r}")
        if limit < 1 or limit > 200 or offset < 0:
            raise RunValidationError(status.HTTP_400_BAD_REQUEST, "Invalid paging parameters.")
        rows = self._store.list_runs(user_id, status=status_filter, limit=limit, offset=offset)
        out: list[dict[str, Any]] = []
        for item in rows:
            run_dir = _run_dir(self._settings.data_dir, item["run_id"])
            spend_usd, spend_inr, _ = read_run_spend_status(run_dir, model_name=item["model_name"])
            out.append(hide_cost(
                {
                    **item,
                    "spend_usd": round(spend_usd, 6) if spend_usd is not None else "unknown",
                    "spend_inr": round(spend_inr, 4) if spend_inr is not None else "unknown",
                    "needs_no_cap": self._needs_no_cap(item.get("budget_usd")),
                }, user_id
            ))
        return out

    def delete_run(self, run_id: str, user_id: str, *, confirm: bool) -> dict[str, Any]:
        """Delete a non-running user-owned run, its disk folder, and its unshared batch."""
        if not confirm:
            raise RunValidationError(
                status.HTTP_400_BAD_REQUEST,
                "Explicit confirmation (confirm=true) is required to delete a run.",
            )
        if not validate_safe_id(run_id):
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
        try:
            plan = self._store.get_delete_run_plan(run_id, user_id)
        except RunConflictError as exc:
            raise RunValidationError(status.HTTP_409_CONFLICT, str(exc)) from exc
        if plan is None:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
        batch_id, delete_batch = plan

        run_dir = _run_dir(self._settings.data_dir, run_id)
        if run_dir.exists():
            try:
                shutil.rmtree(run_dir)
            except OSError as exc:
                raise RunValidationError(
                    status.HTTP_500_INTERNAL_SERVER_ERROR,
                    f"Failed to delete run files on disk: {exc}",
                ) from exc

        if delete_batch and validate_safe_id(batch_id):
            batch_dir = (self._settings.data_dir / "batches" / batch_id).resolve()
            if batch_dir.exists():
                try:
                    shutil.rmtree(batch_dir)
                except OSError as exc:
                    raise RunValidationError(
                        status.HTTP_500_INTERNAL_SERVER_ERROR,
                        f"Failed to delete batch files on disk: {exc}",
                    ) from exc

        try:
            deleted = self._store.delete_run(run_id, user_id, delete_batch=delete_batch)
        except RunConflictError as exc:
            raise RunValidationError(status.HTTP_409_CONFLICT, str(exc)) from exc
        if deleted is None:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
        return deleted

    def rerun_file(
        self,
        run_id: str,
        file_id: str,
        user_id: str,
        *,
        confirm: bool,
        replace_edits: bool,
        budget_usd: float | None = None,
        allow_reserved: Sequence[str] = (),
        no_cap: bool = False,
    ) -> dict[str, Any]:
        """Re-run extraction for a single file in a user-owned run."""
        if not validate_safe_id(run_id) or not validate_safe_id(file_id):
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run or file not found")
        run = self._store.get_run(run_id, user_id)
        if run is None:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
        target_rf = next((rf for rf in (run.get("files") or []) if str(rf["file_id"]) == file_id), None)
        if target_rf is None:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "File not found in run")
        if run["status"] == "running":
            raise RunValidationError(status.HTTP_409_CONFLICT, "This run is already in progress.")
        if not confirm:
            raise RunValidationError(
                status.HTTP_400_BAD_REQUEST,
                "Explicit confirmation (confirm=true) is required before sending files to a hosted model.",
            )
        if self._store.file_has_human_edits(run_id, file_id, user_id) and not replace_edits:
            raise RunValidationError(
                status.HTTP_409_CONFLICT,
                "Re-running this file would replace human edits or review decisions. Tick 'Replace human review edits' to confirm.",
            )
        try:
            validated_budget = validate_budget_usd(budget_usd)
        except (ValueError, TypeError) as exc:
            raise RunValidationError(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

        model = self._build_model()
        self._check_monthly_limit_for_model(model)
        effective_budget = validated_budget if budget_usd is not None else run.get("budget_usd")
        if effective_budget is None and budget_usd is None:
            effective_budget = self._store.get_app_preferences().get("default_run_budget_usd")
        self._require_cap(model, effective_budget, no_cap)
        if effective_budget is not None and load_model_pricing_rates(model.model_name) is None:
            raise RunValidationError(
                status.HTTP_400_BAD_REQUEST,
                f"Model {model.model_name!r} has no listed price in reference/pricing.json; cannot enforce budget.",
            )

        run_dir = _run_dir(self._settings.data_dir, run_id)
        inputs_dir = (run_dir / "inputs").resolve()
        target_pdf = (run_dir / str(target_rf["rel_input_path"])).resolve()
        if not target_pdf.is_relative_to(inputs_dir) or not target_pdf.is_file():
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Input file snapshot not found on disk")
        self._refuse_reserved([target_rf], model, allow_reserved)

        prompt_version, _ = default_run_reuse_keys()
        context_size = getattr(model, "context_size", None)
        if (
            model.model_name != run["model_name"]
            or prompt_version != run["prompt_version"]
            or (int(context_size) if context_size is not None else None) != run["context_size"]
        ):
            raise RunValidationError(
                status.HTTP_409_CONFLICT,
                "Configured model or run settings differ from the recorded run settings; refusing to re-run file.",
            )

        prev_status = str(run["status"])
        target_file_number = _listed_file_number(
            run_dir,
            target_pdf,
            file_sha256=str(target_rf["sha256"]),
            fallback=next(
                (i for i, rf in enumerate(run.get("files") or [], start=1) if str(rf["file_id"]) == file_id),
                1,
            ),
        )

        # Cleared before the run is marked running: a stop asked for after that must not be erased.
        _stop_file(run_dir).unlink(missing_ok=True)
        try:
            resumed_run = self._store.try_mark_run_resumed(
                run_id,
                user_id,
                budget_usd=effective_budget,
                update_budget=(effective_budget is not None),
            )
        except KeyError as exc:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run not found") from exc
        except RunConflictError as exc:
            raise RunValidationError(status.HTTP_409_CONFLICT, str(exc)) from exc

        try:
            state_backup = _snapshot_and_clear_file_state_db(
                run_dir / "state.sqlite", run_id=run_id, file_sha256=str(target_rf["sha256"])
            )
        except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
            self._store.update_run_status(
                run_id,
                prev_status,
                f"Re-run setup failed while clearing state: {exc}",
            )
            raise RunValidationError(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                f"Failed to clear previous state for re-run: {exc}",
            ) from exc

        self._launch_single_file_thread(
            resumed_run,
            model,
            target_pdf=target_pdf,
            file_name=str(target_rf["name"]),
            file_id=file_id,
            file_sha256=str(target_rf["sha256"]),
            file_number=target_file_number,
            replace_edits=replace_edits,
            state_backup=state_backup,
            allow_reserved=allow_reserved,
        )
        return {"run_id": run_id, "file_id": file_id, "status": "running"}

    def _launch_single_file_thread(
        self,
        run: dict[str, Any],
        model: ModelClient,
        *,
        target_pdf: Path,
        file_name: str,
        file_id: str,
        file_sha256: str,
        file_number: int,
        replace_edits: bool = False,
        state_backup: dict[str, list[tuple[Any, ...]]] | None = None,
        allow_reserved: Sequence[str] = (),
    ) -> None:
        run_id = str(run["run_id"])
        user_id = str(run["user_id"])
        run_dir = _run_dir(self._settings.data_dir, run_id)
        backup = state_backup or {"extractions": [], "record_positions": []}

        def _restore_on_failure() -> None:
            try:
                _restore_file_state_db(run_dir / "state.sqlite", run_id=run_id, file_sha256=file_sha256, backup=backup)
            except (OSError, sqlite3.Error) as restore_exc:
                _logger.warning("Failed to restore state.sqlite backup for run %s: %s", run_id, restore_exc)

        def _worker() -> None:
            finished_cleanly = False
            try:
                self._store.wait_for_turn(run_id, _stop_file(run_dir))
                summary_path = run_dir / "run_summary.json"
                prev_summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else None
                new_records = run_extraction(
                    [target_pdf],
                    model,
                    listed_number=file_number,
                    **self._lessons(),
                    db_path=run_dir / "state.sqlite",
                    trace_path=run_dir / "trace.jsonl",
                    run_dir=run_dir,
                    run_id=run_id,
                    budget_usd=run.get("budget_usd"),
                    monthly_limit_usd=self._effective_monthly_limit(),
                    allow_reserved=allow_reserved,
                    on_file_done=lambda pos, total, fname, st, sec: _emit_file_done_line(
                        run_id, pos, max(total, len(run.get("files") or [])), fname, st, sec
                    ),
                )
                rerun_summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
                usable_result = bool(new_records) and not all(
                    str(r.get("status") or "") in ("Failed", "Not Done") for r in new_records
                )
                if not usable_result:
                    _restore_on_failure()
                    if prev_summary is not None:  # the old results stay; what the attempt used still counts
                        atomic_write_json(summary_path, _add_run_totals(prev_summary, rerun_summary))
                    end_status, end_message = self._end_status(user_id, rerun_summary, run_dir)
                    if end_status == "finished":
                        end_status, end_message = "failed", "Re-run failed; previous results preserved."
                    self._store.update_run_status(run_id, end_status, end_message)
                    finished_cleanly = True
                    return

                rec_path = _records_file(run_dir)
                existing: list[dict[str, Any]] = (
                    json.loads(rec_path.read_text(encoding="utf-8")) if rec_path.is_file() else []
                )
                for record in new_records:
                    record["file_id"] = file_id
                merged = _merge_single_file_records(
                    existing,
                    new_records,
                    file_name=file_name,
                    file_id=file_id,
                    file_sha256=file_sha256,
                )
                atomic_write_json(rec_path, merged)
                if replace_edits:
                    self._store.delete_file_review_records(run_id, file_id, user_id)
                sync_run_review_records(self._store, run=run, run_dir=run_dir)

                merged_summary = _merge_single_file_run_summary(
                    prev_summary,
                    rerun_summary,
                    file_number=file_number,
                )
                atomic_write_json(summary_path, merged_summary)
                end_status, end_message = self._end_status(user_id, merged_summary, run_dir)
                self._store.update_run_status(run_id, end_status, end_message)
                finished_cleanly = True
            except BudgetExceededError:
                _restore_on_failure()
                self._store.update_run_status(run_id, "stopped", BUDGET_STOP_MESSAGE)
                finished_cleanly = True
            except MonthlyLedgerError as exc:
                _restore_on_failure()
                _logger.exception("Run %s failed due to monthly ledger error", run_id)
                self._store.update_run_status(run_id, "failed", str(exc))
                finished_cleanly = True
            except (RuntimeError, ValueError, OSError, ModelTimeoutError) as exc:
                _restore_on_failure()
                _logger.exception("Run %s failed (%s)", run_id, type(exc).__name__)
                self._store.update_run_status(run_id, "failed", _safe_run_failure_message(exc))
                finished_cleanly = True
            finally:
                if not finished_cleanly:
                    _restore_on_failure()
                    _logger.error("Run %s exited unexpectedly without finishing cleanly", run_id)
                    self._store.update_run_status(run_id, "failed", "Extraction run failed unexpectedly.")
                with self._threads_lock:
                    self._threads.pop(run_id, None)

        thread = threading.Thread(target=_worker, name=f"sds-rerun-{run_id}", daemon=True)
        with self._threads_lock:
            self._threads[run_id] = thread
        thread.start()

    def get_run_progress(self, run_id: str, user_id: str) -> dict[str, Any]:
        """Return safe run state and per-file progress for a user-owned run."""
        run = self._store.get_run(run_id, user_id)
        if run is None:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
        progress = _compute_run_progress(run, _run_dir(self._settings.data_dir, run_id))
        progress["needs_no_cap"] = self._needs_no_cap(run.get("budget_usd"))
        return hide_cost(progress, user_id)

    def get_run_records(self, run_id: str, user_id: str) -> dict[str, Any]:
        """Return extracted records for a user-owned run."""
        run = self._store.get_run(run_id, user_id)
        if run is None:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
        rec_path = _records_file(_run_dir(self._settings.data_dir, run_id))
        records: list[dict[str, Any]] = []
        if rec_path.is_file():
            records = json.loads(rec_path.read_text(encoding="utf-8"))
        review_records = sync_run_review_records(
            self._store, run=run, run_dir=_run_dir(self._settings.data_dir, run_id)
        )
        return {
            "run_id": run_id,
            "status": run["status"],
            "records": records,
            "review_records": review_records,
        }

    def request_stop(self, run_id: str, user_id: str) -> dict[str, Any]:
        """Write the existing STOP file for a user-owned run."""
        run = self._store.get_run(run_id, user_id)
        if run is None:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
        if run["status"] != "running":
            return {"run_id": run_id, "stop_requested": False, "status": run["status"]}
        run_dir = _run_dir(self._settings.data_dir, run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        _stop_file(run_dir).write_text("stop\n", encoding="utf-8")
        return {"run_id": run_id, "stop_requested": True, "status": "running"}

    def resume_or_retry(
        self,
        run_id: str,
        user_id: str,
        *,
        confirm: bool,
        budget_usd: float | None = None,
        allow_reserved: Sequence[str] = (),
        no_cap: bool = False,
    ) -> dict[str, Any]:
        """Verify confirmation, budget, and reuse keys via state.get_completed, then resume."""
        if not confirm:
            raise RunValidationError(
                status.HTTP_400_BAD_REQUEST,
                "Explicit confirmation (confirm=true) is required before sending files to a hosted model.",
            )
        try:
            validated_budget = validate_budget_usd(budget_usd)
        except (ValueError, TypeError) as exc:
            raise RunValidationError(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

        run = self._store.get_run(run_id, user_id)
        if run is None:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
        if run["status"] == "running":
            raise RunValidationError(status.HTTP_409_CONFLICT, "This run is already in progress.")

        model = self._build_model()
        self._check_monthly_limit_for_model(model)
        effective_budget = validated_budget if budget_usd is not None else run.get("budget_usd")
        if effective_budget is None and budget_usd is None:
            effective_budget = self._store.get_app_preferences().get("default_run_budget_usd")
        self._require_cap(model, effective_budget, no_cap)
        run_dir = _run_dir(self._settings.data_dir, run_id)
        if effective_budget is not None:
            if load_model_pricing_rates(model.model_name) is None:
                raise RunValidationError(
                    status.HTTP_400_BAD_REQUEST,
                    f"Model {model.model_name!r} has no listed price in reference/pricing.json; cannot enforce budget.",
                )
            spent_usd, _, _ = read_run_spend(run_dir, model_name=model.model_name)
            if spent_usd >= float(effective_budget):
                raise RunValidationError(
                    status.HTTP_409_CONFLICT,
                    "Run spending limit is already used up; provide a higher budget_usd to resume.",
                )

        context_size = getattr(model, "context_size", None)
        prompt_version, _ = default_run_reuse_keys()
        files_to_send = _count_files_to_send_and_verify_reuse(
            run,
            run_dir,
            model_name=model.model_name,
            prompt_version=prompt_version,
            context_size=int(context_size) if context_size is not None else None,
        )

        self._refuse_reserved(run["files"], model, allow_reserved)

        stop_path = _stop_file(run_dir)
        if stop_path.exists():
            stop_path.unlink(missing_ok=True)

        try:
            resumed_run = self._store.try_mark_run_resumed(
                run_id,
                user_id,
                budget_usd=effective_budget,
                update_budget=(effective_budget is not None),
            )
        except KeyError as exc:
            raise RunValidationError(status.HTTP_404_NOT_FOUND, "Run not found") from exc
        except RunConflictError as exc:
            raise RunValidationError(status.HTTP_409_CONFLICT, str(exc)) from exc

        self._launch_thread(resumed_run, model, allow_reserved=allow_reserved)
        return {
            "run_id": run_id,
            "status": "running",
            "files_to_send": files_to_send,
        }

    def _effective_monthly_limit(self) -> float | None:
        stored_limit = self._store.get_app_preferences().get("monthly_limit_usd")
        effective_limit, _, _ = resolve_effective_monthly_limit_usd(stored_limit)
        if effective_limit is None and self._public is not None:
            return self._public.monthly_limit_usd  # the site's key is never without a monthly cap
        return effective_limit

    def _check_monthly_limit_for_model(self, model: ModelClient) -> None:
        try:
            monthly_limit = self._effective_monthly_limit()
            if monthly_limit is None:
                return
            check_monthly_limit_before_call(
                ledger_path=getattr(model, "ledger_path", None),
                model_name=model.model_name,
                limit_usd=monthly_limit,
            )
        except BudgetExceededError as exc:
            raise RunValidationError(status.HTTP_409_CONFLICT, str(exc)) from exc
        except MonthlyLedgerError as exc:
            raise RunValidationError(status.HTTP_500_INTERNAL_SERVER_ERROR, str(exc)) from exc
        except ValueError as exc:
            raise RunValidationError(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    def get_monthly_spend(self) -> dict[str, Any]:
        """Return the current local calendar month's estimated spend and limit."""
        try:
            return read_monthly_spend_summary(limit_usd=self._effective_monthly_limit())
        except ValueError as exc:
            raise RunValidationError(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        except MonthlyLedgerError as exc:
            raise RunValidationError(status.HTTP_500_INTERNAL_SERVER_ERROR, str(exc)) from exc

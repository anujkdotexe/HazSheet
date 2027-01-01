"""Run context for run_extraction: settings, collaborators, stop handling and run counters in one object."""

from __future__ import annotations

import hashlib
import json
import signal
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from ...brain.version import effective_prompt_version
from ...memory import DEFAULT_LESSONS_PATH, active_lessons
from ...reference.base import DEFAULT_REFERENCE_DIR, _load_cached
from ..model import ModelClient
from ..models.base import _logger
from ..spend.budget import BudgetModelWrapper, RunSpendTracker, validate_budget_usd
from ..spend.monthly_holds import MonthlyHolds
from ..spend.monthly_ledger import (
    check_monthly_limit_before_call,
    resolve_effective_monthly_limit_usd,
)
from ..store.state import (
    StateStore,
    compute_agent_settings_hash,
    compute_code_and_reference_hash,
)
from ..trace import TraceWriter
from .support import _emit_progress, new_run_id

_EMIT_LOCK = threading.Lock()


_STOPPED_BY = {"time_limit": "the run time limit", "stop_file": "stop_file", "sigint": "sigint"}


def stop_text(code: str | None, *, during: bool = False) -> str:
    """The sentence saved on a file the run did not read."""
    who = _STOPPED_BY.get(code or "", code)
    return f"Stopped mid-loop ({who})" if during else f"Stopped by {who}"


def load_max_run_minutes() -> int:
    """How long one run may take, from reference/run_settings.json."""

    def _parse(data: dict[str, Any], path: Path) -> int:
        value = data.get("max_run_minutes")
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{path}: max_run_minutes must be an int >= 1")
        return value

    return _load_cached(DEFAULT_REFERENCE_DIR, "run_settings.json", _parse, cache_tag="max_run_minutes")


@dataclass
class RunContext:
    """Everything the run steps share: fixed settings first, then the counters the steps update."""

    model: ModelClient
    tracer: TraceWriter | None
    state: StateStore | None
    progress_stream: Any
    run_id: str
    run_date: date
    run_dir: Path | None
    calls_dir: Path | None
    file_paths: list[str | Path]
    finder_result: dict[str, Any] | None
    early_stop_limit: int
    wait_progress_seconds: float
    raise_if_none_runnable: bool
    prompt_version: str
    context_size: Any
    code_ref_hash: str
    session_snapshot: dict[str, Any]
    run_t0: float
    prompt_label: str = ""  # the version shown in the summary, marked when lessons are included
    read_with: str = ""  # the instructions and approved lessons this run reads files with
    user_id: str | None = None  # whose earlier runs may be reused; None outside the app
    use_memory: bool = False
    active_memory_lessons: list[dict[str, Any]] = field(default_factory=list)
    stop_flag: dict[str, bool] = field(default_factory=lambda: {"sigint": False})
    deadline: float = float("inf")  # time.perf_counter() past which the run stops
    # Set for a re-run of one file of a run: the number it has in that run's file list.
    listed_number: int | None = None
    listed_files: list[dict[str, Any]] = field(default_factory=list)  # the run's preflight entries, on a re-run
    parallel_files: int = 1
    file_seconds: float = 0.0  # time spent on the files added together; more than elapsed when they overlap
    rate_limit_stopped: bool = False
    # Set on a parallel worker's context: its failures and successes, counted later in file order.
    failure_log: list[tuple[str, str] | None] | None = None
    # Filled by the start phase (preflight).
    preflight: dict[str, Any] = field(default_factory=dict)
    pdf_cache: dict[int, Any] = field(default_factory=dict)
    pf_counts: dict[str, Any] = field(default_factory=dict)
    reply_format_mode: str = "json_schema"
    total_listed: int = 0
    # Counters and outputs the file steps update.
    results: list[dict[str, Any]] = field(default_factory=list)
    file_outcomes: list[dict[str, Any]] = field(default_factory=list)
    consecutive_failures: int = 0
    last_failure_sig: tuple[str, str] | None = None
    stopped_early: bool = False
    early_stop_reason: str = ""
    user_stopped: bool = False
    user_stop_code: str | None = None
    budget_stopped: bool = False
    budget_usd: float | None = None
    spend_tracker: RunSpendTracker | None = None
    reused_count: int = 0
    repeat_copy_count: int = 0
    not_reused_reasons: Counter[str] = field(default_factory=Counter)
    total_in_tokens: int = 0
    total_out_tokens: int = 0
    kit_count: int = 0
    last_model_events: list[dict[str, Any]] = field(default_factory=list)

    def emit(self, message: str) -> None:
        """Write one progress line to the run's progress stream and to the run folder's log."""
        with _EMIT_LOCK:
            _emit_progress(self.progress_stream, message)
        self.log(message)

    def log(self, message: str) -> None:
        """Append one timestamped line to run.log in the run folder; a failed write is logged, not fatal."""
        if self.run_dir is None:
            return
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        try:
            with _EMIT_LOCK, (self.run_dir / "run.log").open("a", encoding="utf-8") as fh:
                fh.write(f"{stamp} {message}\n")
        except OSError as exc:
            _logger.warning("Could not write the run log in %s: %s", self.run_dir, exc)

    def stop_reason(self) -> str | None:
        """Return why the run must stop ('sigint', 'stop_file' or 'time_limit'), or None."""
        if self.stop_flag["sigint"]:
            return "sigint"
        if self.run_dir is not None and (self.run_dir / "STOP").exists():
            return "stop_file"
        if time.perf_counter() > self.deadline:
            return "time_limit"
        return None

    def mark_user_stopped(self) -> None:
        """Record that the operator stopped the run."""
        self.stopped_early = True
        self.user_stopped = True
        self.user_stop_code = self.stop_reason() or "stop_file"
        self.early_stop_reason = stop_text(self.user_stop_code)

    def stop_requested(self) -> bool:
        """Return True when an operator stop was requested."""
        return self.stop_reason() is not None


class SigintGuard:
    """Turn Ctrl+C into a stop flag for the run (main thread only) and put the old handler back."""

    def __init__(self, stop_flag: dict[str, bool]) -> None:
        self._prev: Any = None
        self._active = threading.current_thread() is threading.main_thread()
        if self._active:
            self._prev = signal.getsignal(signal.SIGINT)

            def _on_sigint(_signum: int, _frame: Any) -> None:
                stop_flag["sigint"] = True

            signal.signal(signal.SIGINT, _on_sigint)

    def restore(self) -> None:
        """Reinstall the handler that was active before the run."""
        if self._active and self._prev is not None:
            signal.signal(signal.SIGINT, self._prev)


def _reuse_hash(mem_tag: str) -> str:
    """The code, reference files and lessons a saved result was made with."""
    return hashlib.sha256(f"{compute_code_and_reference_hash()}{mem_tag}".encode()).hexdigest()


def default_run_reuse_keys() -> tuple[str, str]:
    """Return (prompt_version, code_ref_hash) matching default run_extraction settings."""
    return effective_prompt_version(), _reuse_hash("")


def _resolve_paths(
    run_dir: str | Path | None, db_path: str | Path | None, trace_path: str | Path | None
) -> tuple[Path | None, Path | None, Path | None, Path | None]:
    """Return (run_dir, state db, trace file, calls dir), creating the run folder when given."""
    run_dir_path = Path(run_dir) if run_dir is not None else None
    if run_dir_path is not None:
        run_dir_path.mkdir(parents=True, exist_ok=True)
        resolved_db = Path(db_path) if db_path is not None else run_dir_path / "state.sqlite"
        resolved_trace = Path(trace_path) if trace_path is not None else run_dir_path / "trace.jsonl"
        return run_dir_path, resolved_db, resolved_trace, run_dir_path / "calls"
    resolved_db = Path(db_path) if db_path is not None else None
    resolved_trace = Path(trace_path) if trace_path is not None else None
    calls_dir = resolved_trace.parent / "calls" if resolved_trace is not None else None
    return None, resolved_db, resolved_trace, calls_dir


def _session_snapshot(
    model: ModelClient,
    *,
    prompt_version: str,
    agent_settings_hash: str,
    code_ref_hash: str,
    a2a_task_id: str | None,
    a2a_request_id: str | None,
) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "prompt_version": prompt_version,
        "model_profile": getattr(model, "profile", None),
        "model_name": model.model_name,
        "agent_settings_hash": agent_settings_hash,
        "code_ref_hash": code_ref_hash,
    }
    if a2a_task_id is not None:
        snapshot["a2a_task_id"] = a2a_task_id
    if a2a_request_id is not None:
        snapshot["a2a_request_id"] = a2a_request_id
    return snapshot


def _start_session(ctx: RunContext) -> None:
    """Record the session in the state store and the trace (a resume when the run id already exists)."""
    is_resumed_session = False
    if ctx.state is not None:
        existing_sess = ctx.state.get_session(ctx.run_id)
        is_resumed_session = existing_sess is not None
        ctx.state.start_session(ctx.run_id, ctx.session_snapshot)
    if ctx.tracer is not None:
        if is_resumed_session:
            ctx.tracer.log_session_event(event_type="resume", run_id=ctx.run_id, outcome="running", reason="resume")
        else:
            ctx.tracer.log_session_event(
                event_type="session_start", run_id=ctx.run_id, outcome="running", reason="session_start"
            )


def build_run_context(
    file_paths: list[str | Path],
    model: ModelClient,
    *,
    db_path: str | Path | None,
    trace_path: str | Path | None,
    run_dir: str | Path | None,
    run_id: str | None,
    today: date | None,
    finder_result: dict[str, Any] | None,
    early_stop_limit: int,
    wait_progress_seconds: float,
    raise_if_none_runnable: bool,
    progress_stream: Any,
    a2a_task_id: str | None,
    a2a_request_id: str | None,
    use_memory: bool = False,
    lesson_store: str | Path | None = None,
    memory_in_reuse_key: bool = True,
    budget_usd: float | None = None,
    monthly_limit_usd: float | None = None,
) -> RunContext:
    """Open the trace and state store, start the session and return the context."""
    loaded_lessons: list[dict[str, Any]] = []
    mem_tag = ""
    lessons_hash = ""
    if use_memory:
        store_path = Path(lesson_store) if lesson_store is not None else DEFAULT_LESSONS_PATH
        loaded_lessons = active_lessons(store_path)
        lessons_hash = hashlib.sha256(
            json.dumps(loaded_lessons, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        if memory_in_reuse_key:
            mem_tag = f":mem:{lessons_hash}"
    run_t0 = time.perf_counter()
    active_run_id = run_id or new_run_id()
    run_date = today or datetime.now(UTC).date()
    active_prompt_version = effective_prompt_version(bool(loaded_lessons) and memory_in_reuse_key)
    prompt_label = effective_prompt_version(bool(loaded_lessons))
    read_with = f"{effective_prompt_version()}|{lessons_hash if loaded_lessons else ''}"
    active_context_size = getattr(model, "context_size", None)
    code_ref_hash = _reuse_hash(mem_tag)

    run_dir_path, resolved_db, resolved_trace, calls_dir = _resolve_paths(run_dir, db_path, trace_path)
    validated_budget = validate_budget_usd(budget_usd)
    effective_monthly_limit, _, _ = resolve_effective_monthly_limit_usd(monthly_limit_usd)
    if effective_monthly_limit is not None and hasattr(model, "__dict__"):
        model.monthly_limit_usd = effective_monthly_limit
    if getattr(model, "is_hosted", False):
        check_monthly_limit_before_call(
            ledger_path=getattr(model, "ledger_path", None),
            model_name=model.model_name,
            limit_usd=effective_monthly_limit,
        )
    spend_tracker = RunSpendTracker(
        run_dir=run_dir_path,
        model_name=model.model_name,
        budget_usd=validated_budget,
    )

    ledger_path = getattr(model, "ledger_path", None)
    if effective_monthly_limit is not None and ledger_path is not None:
        spend_tracker.monthly_holds = MonthlyHolds(ledger_path, effective_monthly_limit)

    def _per_call_monthly_check(
        msgs: list[dict[str, Any]], max_tok: int | None, in_flight_usd: float = 0.0
    ) -> None:
        if effective_monthly_limit is None:
            return
        if not (getattr(model, "is_hosted", False) or getattr(model, "ledger_path", None) is not None):
            return
        check_monthly_limit_before_call(
            ledger_path=getattr(model, "ledger_path", None),
            model_name=model.model_name,
            messages=msgs,
            max_tokens=max_tok,
            limit_usd=effective_monthly_limit,
            in_flight_usd=in_flight_usd,
        )

    wrapped_model: Any = BudgetModelWrapper(
        model,
        spend_tracker,
        monthly_check=_per_call_monthly_check,
        monthly_limited=effective_monthly_limit is not None,
    )
    tracer = (
        TraceWriter(resolved_trace, a2a_task_id=a2a_task_id, a2a_request_id=a2a_request_id)
        if resolved_trace is not None
        else None
    )
    state = StateStore(resolved_db) if resolved_db is not None else None
    try:
        session_snapshot = _session_snapshot(
            model,
            prompt_version=prompt_label,
            agent_settings_hash=compute_agent_settings_hash(),
            code_ref_hash=code_ref_hash,
            a2a_task_id=a2a_task_id,
            a2a_request_id=a2a_request_id,
        )
        ctx = RunContext(
            model=wrapped_model,
            tracer=tracer,
            state=state,
            progress_stream=progress_stream,
            run_id=active_run_id,
            run_date=run_date,
            run_dir=run_dir_path,
            calls_dir=calls_dir,
            file_paths=file_paths,
            finder_result=finder_result,
            early_stop_limit=early_stop_limit,
            wait_progress_seconds=wait_progress_seconds,
            raise_if_none_runnable=raise_if_none_runnable,
            prompt_version=active_prompt_version,
            prompt_label=prompt_label,
            context_size=active_context_size,
            code_ref_hash=code_ref_hash,
            session_snapshot=session_snapshot,
            run_t0=run_t0,
            deadline=run_t0 + load_max_run_minutes() * 60,
            read_with=read_with,
            use_memory=use_memory,
            active_memory_lessons=loaded_lessons,
            budget_usd=validated_budget,
            spend_tracker=spend_tracker,
        )
        if hasattr(model, "stop_check"):
            model.stop_check = ctx.stop_requested  # ends a rate-limit wait
        _start_session(ctx)
    except BaseException:
        wrapped_model.restore()
        if state is not None:
            state.close()  # no handle may stay open when a later step fails
        raise
    return ctx

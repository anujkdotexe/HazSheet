"""Run several files of a run at the same time, with the same output as one file at a time.

Only extraction of a file of its own runs on a worker thread, on a private copy of the run context. The main
thread adds the finished copies to the run in file order, and does everything that depends on an earlier file
(a repeated or similar file, which is told the earlier file's record, the stop after repeated failures) there, exactly as a one-file-at-a-time run does.
Once the run is stopping no new file is started; files already started finish and are kept.
"""

from __future__ import annotations

import dataclasses
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any

from ...reference.base import DEFAULT_REFERENCE_DIR, _load_cached
from ..store.state import StateStore
from .context import RunContext
from .entry import process_entry
from .outcomes import register_failure, reset_failures
from .rate_stop import close_entries

MAX_PARALLEL_FILES = 8
_NEVER_ON_A_WORKER = ("missing", "several", "page_limit_exceeded")


def parallel_files_for(model: Any, requested: int | None) -> int:
    """The number of files to run at once: the caller's, else the setting for a hosted model, else 1."""
    if requested is None:
        if not getattr(model, "is_hosted", False):
            return 1

        def _parse(data: dict[str, Any], path: Any) -> int:
            value = data.get("parallel_files")
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{path}: parallel_files must be an int >= 1")
            return value

        requested = _load_cached(DEFAULT_REFERENCE_DIR, "run_settings.json", _parse)
    return max(1, min(int(requested), MAX_PARALLEL_FILES))


def _runs_on_a_worker(entry: dict[str, Any]) -> bool:
    return (
        entry.get("same_content_as") is None
        and not entry.get("possible_repeat_of_name")
        and entry.get("status") not in _NEVER_ON_A_WORKER
    )


def _private_context(ctx: RunContext) -> RunContext:
    return dataclasses.replace(
        ctx,
        state=None,
        results=[],
        file_outcomes=[],
        failure_log=[],
        reused_count=0,
        repeat_copy_count=0,
        not_reused_reasons=Counter(),
        total_in_tokens=0,
        total_out_tokens=0,
        kit_count=0,
        last_model_events=[],
    )


def _work(child: RunContext, entry: dict[str, Any], db_path: Any, position: int) -> tuple[RunContext, float]:
    started = time.monotonic()
    tracker = child.spend_tracker
    if tracker is not None:
        tracker.bind_file(position)
    child.state = StateStore(db_path) if db_path is not None else None  # one connection per thread
    try:
        process_entry(child, [entry], 0)
    finally:
        if child.state is not None:
            child.state.close()
        if tracker is not None:
            tracker.end_file(position)
    return child, time.monotonic() - started


def _add_to_run(ctx: RunContext, child: RunContext) -> None:
    ctx.results.extend(child.results)
    ctx.file_outcomes.extend(child.file_outcomes)
    ctx.reused_count += child.reused_count
    ctx.repeat_copy_count += child.repeat_copy_count
    ctx.not_reused_reasons.update(child.not_reused_reasons)
    ctx.total_in_tokens += child.total_in_tokens
    ctx.total_out_tokens += child.total_out_tokens
    ctx.kit_count += child.kit_count

    if not ctx.stopped_early:
        for sig in child.failure_log or []:
            if sig is None:
                reset_failures(ctx)
            else:
                register_failure(ctx, sig)
    ctx.rate_limit_stopped = ctx.rate_limit_stopped or child.rate_limit_stopped
    ctx.budget_stopped = ctx.budget_stopped or child.budget_stopped
    if child.user_stopped:
        ctx.user_stopped = True
        ctx.user_stop_code = child.user_stop_code
    if child.stopped_early or child.budget_stopped:
        ctx.stopped_early = ctx.stopped_early or child.stopped_early
        ctx.early_stop_reason = ctx.early_stop_reason or child.early_stop_reason


def _stopping(ctx: RunContext, child: RunContext | None = None) -> bool:
    one = child or ctx
    return one.stopped_early or one.budget_stopped or one.user_stopped


def run_in_parallel(
    ctx: RunContext,
    entries: list[dict[str, Any]],
    report: Callable[[dict[str, Any], int, bool, float], None],
) -> None:
    """Process the run's entries with ctx.parallel_files workers, reporting each one in file order."""
    workers = ctx.parallel_files
    db_path = ctx.state.db_path if ctx.state is not None else None
    started: dict[int, Future[tuple[RunContext, float]]] = {}
    next_start = 0
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sds-file") as pool:
        for head, entry in enumerate(entries):
            while True:
                running = [f for f in started.values() if not f.done()]
                stopping = (
                    _stopping(ctx)
                    or ctx.stop_requested()
                    or any(f.done() and not f.exception() and _stopping(ctx, f.result()[0]) for f in started.values())
                )
                # Never run far ahead of the file being added, so a stop leaves little started work behind.
                while not stopping and len(running) < workers and next_start < min(len(entries), head + 2 * workers):
                    if next_start >= head and _runs_on_a_worker(entries[next_start]):
                        if ctx.spend_tracker is not None:
                            ctx.spend_tracker.begin_file(next_start)
                        started[next_start] = pool.submit(
                            _work, _private_context(ctx), entries[next_start], db_path, next_start
                        )
                        running.append(started[next_start])
                    next_start += 1
                if head not in started or started[head].done():
                    break
                wait(running, timeout=0.5, return_when=FIRST_COMPLETED)

            before = len(ctx.results)
            if head in started:
                child, seconds = started.pop(head).result()
                _add_to_run(ctx, child)
                stopped = child.rate_limit_stopped
            else:
                began = time.monotonic()
                if ctx.rate_limit_stopped:
                    close_entries(ctx, [entry], reuse_first=True)
                    stopped = False
                else:
                    stopped = process_entry(ctx, entries, head)
                seconds = time.monotonic() - began
            report(entry, before, stopped, seconds)
            if stopped and not ctx.rate_limit_stopped:
                break

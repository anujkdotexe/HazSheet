"""Pipeline runner (run_extraction) and CLI with preflight, live progress, full trace, and early stop.

run_extraction is a short orchestrator; the steps live in run_context, run_start, run_entry, run_file,
run_summary and the modules they use. Names other modules and tests import from here stay available.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_text
from .heldout import check_reserve_paths
from .model import (
    HostedOpenAIModel,
    ModelClient,
    OllamaLocalModel,
)
from .run.context import SigintGuard, build_run_context
from .run.entry import process_entry
from .run.parallel import parallel_files_for, run_in_parallel
from .run.preflight import (
    _run_preflight,  # noqa: F401  (re-exported for existing importers)
)
from .run.start import build_execution_entries, run_preflight_phase
from .run.summary import finish_run
from .run.support import (
    DEFAULT_EARLY_STOP_LIMIT,
    DEFAULT_WAIT_PROGRESS_SECONDS,
    _emit_progress,
    new_run_id,
)
from .spend.budget import BudgetExceededError, hosted_cli_refusal
from .store.state import (
    StateStore,
    compute_file_hash,  # noqa: F401  (re-exported for existing importers)
)


def run_extraction(
    file_paths: list[str | Path],
    model: ModelClient,
    *,
    db_path: str | Path | None = None,
    trace_path: str | Path | None = None,
    run_dir: str | Path | None = None,
    run_id: str | None = None,
    today: date | None = None,
    finder_result: dict[str, Any] | None = None,
    early_stop_limit: int = DEFAULT_EARLY_STOP_LIMIT,
    wait_progress_seconds: float = DEFAULT_WAIT_PROGRESS_SECONDS,
    raise_if_none_runnable: bool = False,
    progress_stream: Any = None,
    a2a_task_id: str | None = None,
    a2a_request_id: str | None = None,
    use_memory: bool = False,
    lesson_store: str | Path | None = None,
    memory_in_reuse_key: bool = True,
    budget_usd: float | None = None,
    monthly_limit_usd: float | None = None,
    allow_reserved: Sequence[str] = (),
    on_file_done: Callable[[int, int, str, str, float], None] | None = None,
    listed_number: int | None = None,
    parallel_files: int | None = None,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    """Run extraction with preflight, live progress, full trace, calls/ capture, and early stop."""
    check_reserve_paths(file_paths, allow=allow_reserved, hosted=bool(getattr(model, "is_hosted", False)))
    ctx = build_run_context(
        file_paths,
        model,
        db_path=db_path,
        trace_path=trace_path,
        run_dir=run_dir,
        run_id=run_id,
        today=today,
        finder_result=finder_result,
        early_stop_limit=early_stop_limit,
        wait_progress_seconds=wait_progress_seconds,
        raise_if_none_runnable=raise_if_none_runnable,
        progress_stream=progress_stream,
        a2a_task_id=a2a_task_id,
        a2a_request_id=a2a_request_id,
        use_memory=use_memory,
        lesson_store=lesson_store,
        memory_in_reuse_key=memory_in_reuse_key,
        budget_usd=budget_usd,
        monthly_limit_usd=monthly_limit_usd,
    )
    ctx.listed_number = listed_number
    ctx.user_id = user_id  # the app's runs: this user's earlier rows may be taken for the same bytes
    ctx.parallel_files = parallel_files_for(model, parallel_files)
    sigint_guard = SigintGuard(ctx.stop_flag)
    try:
        run_preflight_phase(ctx)
        entries = build_execution_entries(ctx)
        def _report(entry: dict[str, Any], before_count: int, stopped: bool, seconds: float) -> None:
            ctx.file_seconds += seconds
            done_num = int(entry["file_number"])
            ctx.log(f"Done file {done_num}/{ctx.total_listed} in {seconds:.1f}s")
            if on_file_done is None:
                return
            listed_num = int(entry["file_number"])
            if entry.get("path"):
                file_name = Path(entry["path"]).name
            elif entry.get("list_name"):
                file_name = str(entry["list_name"])
            elif 0 <= listed_num - 1 < len(ctx.file_paths):
                file_name = Path(ctx.file_paths[listed_num - 1]).name
            else:
                file_name = f"file_{listed_num}"
            added = ctx.results[before_count:]
            file_status = (
                str(added[-1].get("status") or "Done")
                if added
                else ("Stopped" if stopped else str(entry.get("status") or "Skipped"))
            )
            on_file_done(listed_num, ctx.total_listed, file_name, file_status, seconds)

        if ctx.parallel_files > 1:
            run_in_parallel(ctx, entries, _report)
        else:
            for pf_idx in range(len(entries)):
                before_count = len(ctx.results)
                file_started = time.monotonic()
                stopped = process_entry(ctx, entries, pf_idx)
                _report(entries[pf_idx], before_count, stopped, time.monotonic() - file_started)
                if stopped:
                    break
        finish_run(ctx)
        return ctx.results
    finally:
        sigint_guard.restore()
        if hasattr(ctx.model, "restore"):
            ctx.model.restore()
        if ctx.state is not None:
            ctx.state.close()


def _sessions_cli(argv: list[str]) -> int:
    """List or show saved sessions without printing any file text or extracted values."""
    parser = argparse.ArgumentParser(prog="sds_core.runtime.runner sessions")
    sub = parser.add_subparsers(dest="action", required=True)
    p_list = sub.add_parser("list")
    p_list.add_argument("--db", default=None)
    p_list.add_argument("--runs-dir", default="data/runs")
    p_show = sub.add_parser("show")
    p_show.add_argument("run_id")
    p_show.add_argument("--db", default=None)
    p_show.add_argument("--runs-dir", default="data/runs")
    args = parser.parse_args(argv)

    if args.action == "list":
        rows: list[dict[str, Any]] = []
        if args.db:
            with StateStore(args.db) as st:
                rows.extend(st.list_sessions())
        else:
            runs_root = Path(args.runs_dir)
            if runs_root.is_dir():
                for db_p in sorted(runs_root.glob("*/state.sqlite")):
                    with StateStore(db_p) as st:
                        rows.extend(st.list_sessions())
        print(json.dumps(rows, indent=2))
        return 0

    db_path = Path(args.db) if args.db else (Path(args.runs_dir) / args.run_id / "state.sqlite")
    if not db_path.is_file():
        print(json.dumps({"error": "session_not_found", "run_id": args.run_id}))
        return 1
    with StateStore(db_path) as st:
        sess = st.get_session(args.run_id)
        if sess is None:
            print(json.dumps({"error": "session_not_found", "run_id": args.run_id}))
            return 1
        sess["files"] = st.list_files_meta(args.run_id)
    print(json.dumps(sess, indent=2))
    return 0


def add_model_cli_args(parser: argparse.ArgumentParser) -> None:
    """Register shared operator model/profile CLI flags on an ArgumentParser."""
    parser.add_argument(
        "--model",
        choices=("local", "hosted"),
        required=True,
        help="Model backend to use (local or hosted).",
    )
    parser.add_argument(
        "--hosted-profile",
        default=None,
        help="Optional hosted model profile name (e.g. gemini) when --model=hosted.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Override total per-call timeout in seconds.",
    )


def build_model_from_cli_args(args: argparse.Namespace, *, file_count: int = 1) -> ModelClient:
    """Build a ModelClient from parsed operator CLI arguments."""
    del file_count
    model_kind = getattr(args, "model", None)
    timeout = getattr(args, "timeout", None)
    if model_kind == "local":
        return OllamaLocalModel.from_env(timeout_seconds=timeout)
    if model_kind == "hosted":
        return HostedOpenAIModel.from_env(
            profile=getattr(args, "hosted_profile", None),
            timeout_seconds=timeout,
        )
    raise ValueError("Missing or unsupported --model; choose 'local' or 'hosted'.")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point using OllamaLocalModel or HostedOpenAIModel."""
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "sessions":
        return _sessions_cli(argv[1:])
    parser = argparse.ArgumentParser(description="Run SDS extraction: the agent reads, checks and decides.")
    parser.add_argument("files", nargs="+", help="PDF file paths to process.")
    parser.add_argument("--db", default=None, help="Optional SQLite state database path.")
    parser.add_argument("--trace", default=None, help="Optional JSONL trace output path.")
    parser.add_argument("--run-id", default=None, help="Optional Run ID to resume; omit for a new unique run ID.")
    parser.add_argument("--run-dir", default=None, help="Run directory (defaults to data/runs/<run-id>).")
    parser.add_argument(
        "--early-stop",
        type=int,
        default=DEFAULT_EARLY_STOP_LIMIT,
        help="Consecutive identical failures before stopping early (default: 3).",
    )
    add_model_cli_args(parser)
    parser.add_argument(
        "--memory",
        action="store_true",
        help="Include matching approved case memory lessons as extraction guidance (off by default).",
    )
    parser.add_argument(
        "--lesson-store",
        default=None,
        help="Optional path to case memory lessons.json store.",
    )
    parser.add_argument(
        "--budget-usd",
        type=float,
        default=None,
        help="Optional per-run spending limit in USD.",
    )
    parser.add_argument("--include-reserve", action="append", default=[], help="Held-out file to include, by name.")
    parser.add_argument("--confirm-paid", action="store_true", help="Confirm a paid run (--model hosted).")
    parser.add_argument("--no-cap", action="store_true", help="Allow a hosted run without --budget-usd.")
    args = parser.parse_args(argv)

    run_id = args.run_id or new_run_id()
    if args.run_id is None:
        _emit_progress(sys.stderr, f"Run ID: {run_id}")

    run_dir = args.run_dir or str(Path("data/runs") / run_id)
    if args.model == "hosted":
        refusal = hosted_cli_refusal(confirm_paid=args.confirm_paid, budget_usd=args.budget_usd, no_cap=args.no_cap)
        if refusal:
            _emit_progress(sys.stderr, refusal)
            return 1
    try:
        model: ModelClient = build_model_from_cli_args(args, file_count=len(args.files))
    except (RuntimeError, ValueError) as exc:
        _emit_progress(sys.stderr, f"Model configuration error: {exc}")
        return 1

    try:
        records = run_extraction(
            args.files,
            model,
            db_path=args.db,
            trace_path=args.trace,
            run_dir=run_dir,
            run_id=run_id,
            early_stop_limit=args.early_stop,
            raise_if_none_runnable=True,
            use_memory=args.memory,
            lesson_store=args.lesson_store,
            budget_usd=args.budget_usd,
            allow_reserved=args.include_reserve,
        )
    except (BudgetExceededError, RuntimeError, ValueError, TypeError) as exc:
        _emit_progress(sys.stderr, f"Run aborted: {exc}")
        return 1

    payload = json.dumps(records, indent=2)
    run_dir_path = Path(run_dir)
    run_dir_path.mkdir(parents=True, exist_ok=True)
    atomic_write_text(run_dir_path / "records.json", payload + "\n")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

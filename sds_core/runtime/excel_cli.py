"""End-to-end CLI: Excel input list -> file finder -> runner -> Excel output."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..io.excel_io import read_input_list, write_output_workbook
from ..read.file_finder import find_files
from .model import (
    HOSTED_PROFILES,
    FakeModel,
    HostedOpenAIModel,
    ModelClient,
    OllamaLocalModel,
)
from .runner import new_run_id, run_extraction
from .spend.budget import BudgetExceededError, hosted_cli_refusal


def _read_execution_summary(run_dir: Path) -> dict[str, Any]:
    """Return summary fields for this execution from run_summary.json."""
    summary_path = run_dir / "run_summary.json"
    if not summary_path.is_file():
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "reused_count": 0,
            "repeat_copy_count": 0,
            "incomplete": False,
            "early_stop_reason": "",
        }
    data = json.loads(summary_path.read_text(encoding="utf-8"))
    tok = data.get("tokens") or {}
    return {
        "input_tokens": int(tok.get("input_tokens", 0)),
        "output_tokens": int(tok.get("output_tokens", 0)),
        "reused_count": int(data.get("reused_count", 0)),
        "repeat_copy_count": int(data.get("repeat_copy_count", 0)),
        "incomplete": bool(data.get("incomplete", False)),
        "early_stop_reason": str(data.get("early_stop_reason", "")),
    }


def run_excel_pipeline(
    input_xlsx: str | Path,
    folder: str | Path,
    output_xlsx: str | Path,
    *,
    db_path: str | Path | None = None,
    trace_path: str | Path | None = None,
    run_dir: str | Path | None = None,
    run_id: str | None = None,
    replies: list[str] | None = None,
    model: ModelClient | None = None,
    raise_if_none_runnable: bool = False,
    use_memory: bool = False,
    lesson_store: str | Path | None = None,
    allow_reserved: Sequence[str] = (),
    budget_usd: float | None = None,
) -> dict[str, Any]:
    """Run input reader -> finder -> runner -> output writer."""
    out_target = Path(output_xlsx)
    if out_target.exists():
        raise FileExistsError(f"Output workbook already exists: {out_target}")

    active_run_id = run_id or new_run_id()
    t0 = time.perf_counter()
    input_data = read_input_list(input_xlsx)
    finder_result = find_files(input_data["names"], folder)
    found_paths = [item["path"] for item in finder_result["results"] if item["status"] == "found"]

    if model is not None:
        active_model = model
    elif replies is not None:
        active_model = FakeModel(replies=list(replies))
    else:
        raise ValueError("model is required")

    resolved_run_dir = Path(run_dir) if run_dir is not None else (Path("data/runs") / active_run_id)
    resolved_trace = Path(trace_path) if trace_path is not None else (resolved_run_dir / "trace.jsonl")

    records = run_extraction(
        found_paths,
        active_model,
        db_path=db_path,
        trace_path=resolved_trace,
        run_dir=resolved_run_dir,
        run_id=active_run_id,
        finder_result=finder_result,
        raise_if_none_runnable=raise_if_none_runnable,
        use_memory=use_memory,
        lesson_store=lesson_store,
        allow_reserved=allow_reserved,
        budget_usd=budget_usd,
    )
    records_by_item_index: dict[int, list[dict[str, Any]]] | None = None
    if records and all(rec.get("file_number") is not None for rec in records):
        records_by_item_index = {}
        for rec in records:
            records_by_item_index.setdefault(int(rec["file_number"]), []).append(rec)
    else:
        summary_file = resolved_run_dir / "run_summary.json"
        if summary_file.is_file():
            summary_data = json.loads(summary_file.read_text(encoding="utf-8"))
            ok_outcomes = [
                o for o in (summary_data.get("files") or []) if o.get("stopped_step") != "preflight"
            ]
            if len(ok_outcomes) == len(records):
                records_by_item_index = {}
                for outcome, rec in zip(ok_outcomes, records):
                    fnum = int(outcome["file_number"])
                    records_by_item_index.setdefault(fnum, []).append(rec)

    by_name: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        by_name.setdefault(str(rec.get("file_name") or ""), []).append(rec)
    records_by_path = {path: by_name.get(Path(path).name, []) for path in found_paths}

    exec_info = _read_execution_summary(resolved_run_dir)
    elapsed = round(time.perf_counter() - t0, 4)

    out_path = write_output_workbook(
        out_target,
        finder_result,
        records_by_path,
        records_by_item_index=records_by_item_index,
        summary_info={
            "model": active_model.model_name,
            "input_tokens": exec_info["input_tokens"],
            "output_tokens": exec_info["output_tokens"],
            "reused_count": exec_info["reused_count"],
            "repeat_copy_count": exec_info["repeat_copy_count"],
            "incomplete": exec_info["incomplete"],
            "early_stop_reason": exec_info["early_stop_reason"],
            "elapsed_seconds": elapsed,
        },
    )
    return {
        "output_path": str(out_path),
        "repeated_input_names": input_data["repeated_names"],
        "total_listed": len(finder_result["results"]),
        "found_count": len(found_paths),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the Excel pipeline."""
    parser = argparse.ArgumentParser(description="Run SDS extraction from Excel list to Excel output.")
    parser.add_argument("input_xlsx", help="Input Excel workbook with listed file names.")
    parser.add_argument("folder", help="Folder containing PDF files.")
    parser.add_argument("output_xlsx", help="New output Excel workbook path (must not exist).")
    parser.add_argument("--db", default=None, help="Optional SQLite state database path.")
    parser.add_argument("--trace", default=None, help="Optional JSONL trace output path.")
    parser.add_argument("--run-id", default=None, help="Optional Run ID to resume; omit for a new unique run ID.")
    parser.add_argument("--run-dir", default=None, help="Run directory (defaults to data/runs/<run-id>).")
    parser.add_argument(
        "--model",
        choices=("local", "hosted"),
        required=True,
        help="Model backend to use (local or hosted).",
    )
    parser.add_argument(
        "--hosted-profile",
        choices=HOSTED_PROFILES,
        default=None,
        help="Hosted provider profile (overrides HOSTED_PROFILE env var).",
    )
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
    parser.add_argument("--include-reserve", action="append", default=[], help="Held-out file to include, by name.")
    parser.add_argument("--confirm-paid", action="store_true", help="Confirm a paid run (--model hosted).")
    parser.add_argument("--no-cap", action="store_true", help="Allow a hosted run without --budget-usd.")
    parser.add_argument("--budget-usd", type=float, default=None, help="Spending limit in USD.")
    args = parser.parse_args(argv)

    if args.model == "hosted":
        refusal = hosted_cli_refusal(confirm_paid=args.confirm_paid, budget_usd=args.budget_usd, no_cap=args.no_cap)
        if refusal:
            print(refusal, file=sys.stderr)
            return 1
    selected_model: ModelClient
    try:
        if args.model == "local":
            selected_model = OllamaLocalModel.from_env()
        else:
            selected_model = HostedOpenAIModel.from_env(profile=args.hosted_profile)
    except (RuntimeError, ValueError) as exc:
        print(f"Model configuration error: {exc}", file=sys.stderr)
        return 1

    active_run_id = args.run_id or new_run_id()
    if args.run_id is None:
        print(f"Run ID: {active_run_id}", file=sys.stderr, flush=True)

    try:
        summary = run_excel_pipeline(
            args.input_xlsx,
            args.folder,
            args.output_xlsx,
            db_path=args.db,
            trace_path=args.trace,
            run_dir=args.run_dir,
            run_id=active_run_id,
            model=selected_model,
            raise_if_none_runnable=True,
            use_memory=args.memory,
            lesson_store=args.lesson_store,
            allow_reserved=args.include_reserve,
            budget_usd=args.budget_usd,
        )
    except (BudgetExceededError, RuntimeError, ValueError, TypeError) as exc:
        print(f"Run aborted: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Simple single-PDF hand-testing helper: one PDF in, Excel result out."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ..io.excel_io import write_output_workbook
from .excel_cli import _read_execution_summary
from .model import HostedOpenAIModel, ModelClient
from .runner import new_run_id, run_extraction
from .spend.budget import BudgetExceededError, hosted_cli_refusal

DEFAULT_HAND_TESTS_DIR = Path("data/hand_tests")


def _open_excel_file(path: Path) -> bool:
    """Best-effort open of the output Excel file; returns True if launch succeeded."""
    try:
        if hasattr(os, "startfile"):
            os.startfile(str(path))  # type: ignore[attr-defined]
            return True
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, str(path)])
        return True
    except (OSError, ValueError):
        return False


def _confirm_send(
    file_name: str,
    model_name: str,
    input_fn: Callable[[str], str] | None = None,
) -> bool:
    """Ask y/n before sending file content to the hosted model; only y/yes proceeds."""
    prompt = (
        f"File content from '{file_name}' will be sent to hosted model '{model_name}'; "
        "the agent makes several model calls for each SDS. Continue? [y/n]: "
    )
    reader = input_fn if input_fn is not None else input
    try:
        reply = reader(prompt)
    except (EOFError, KeyboardInterrupt):
        return False
    return str(reply).strip().lower() in ("y", "yes")


def _validate_single_pdf(pdf_paths: list[str]) -> Path:
    if len(pdf_paths) != 1:
        raise ValueError("Only one PDF file is supported at a time.")
    pdf_path = Path(pdf_paths[0]).expanduser()
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")
    if pdf_path.suffix.lower() != ".pdf":
        raise ValueError(f"Not a PDF file: {pdf_path}")
    return pdf_path.resolve()


def run_single_pdf_helper(
    pdf_path: Path,
    *,
    model: ModelClient | None = None,
    allow_reserved: Sequence[str] = (),
    base_dir: Path | None = None,
    input_fn: Callable[[str], str] | None = None,
    open_output: bool = True,
    budget_usd: float | None = None,
) -> dict[str, Any]:
    """Validate consent, run the agent and the Excel writer into data/<run_id>/."""
    active_model: ModelClient = (
        model if model is not None else HostedOpenAIModel.from_env(profile="gemini")
    )
    if not _confirm_send(pdf_path.name, active_model.model_name, input_fn=input_fn):
        return {"cancelled": True, "output_path": None, "run_dir": None}

    active_run_id = new_run_id()
    root_dir = base_dir if base_dir is not None else DEFAULT_HAND_TESTS_DIR
    run_dir = (root_dir / active_run_id).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    trace_path = run_dir / "trace.jsonl"
    out_xlsx = run_dir / f"{pdf_path.stem}_result.xlsx"

    finder_result: dict[str, Any] = {
        "results": [{"name": pdf_path.name, "status": "found", "path": str(pdf_path)}],
        "counts": {"listed": 1, "found": 1, "missing": 0, "several": 0},
    }

    t0 = time.perf_counter()
    try:
        records = run_extraction(
            [pdf_path],
            active_model,
            trace_path=trace_path,
            run_dir=run_dir,
            run_id=active_run_id,
            finder_result=finder_result,
            raise_if_none_runnable=True,
            progress_stream=sys.stdout,
            allow_reserved=allow_reserved,
            budget_usd=budget_usd,
        )
    except RuntimeError as exc:
        if "No runnable files after preflight" in str(exc):
            raise RuntimeError(f"PDF could not be read: {pdf_path.name}.") from exc
        raise
    records_by_path = {str(pdf_path): records}
    exec_info = _read_execution_summary(run_dir)
    elapsed = round(time.perf_counter() - t0, 4)

    written_path = write_output_workbook(
        out_xlsx,
        finder_result,
        records_by_path,
        summary_info={
            "model": active_model.model_name,
            "input_tokens": exec_info["input_tokens"],
            "output_tokens": exec_info["output_tokens"],
            "reused_count": exec_info["reused_count"],
            "incomplete": exec_info["incomplete"],
            "early_stop_reason": exec_info["early_stop_reason"],
            "elapsed_seconds": elapsed,
        },
    )
    any_failed = any(str(r.get("status") or "") == "Failed" for r in records)
    all_failed = all(str(r.get("status") or "") == "Failed" for r in records)
    status = "Failed" if any_failed else str(records[0].get("status") or "")
    opened = _open_excel_file(written_path) if (open_output and not all_failed and not any_failed) else False
    return {
        "cancelled": False,
        "output_path": str(written_path),
        "run_dir": str(run_dir),
        "opened": opened,
        "status": status,
        "file_name": pdf_path.name,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for single-PDF hand testing."""
    parser = argparse.ArgumentParser(description="Extract one SDS PDF to Excel.")
    parser.add_argument("pdf_paths", nargs="+", help="Path to one PDF file.")
    parser.add_argument("--include-reserve", action="append", default=[], help="Held-out file to include, by name.")
    parser.add_argument("--budget-usd", type=float, help="Spending cap for this run in US dollars.")
    parser.add_argument("--no-cap", action="store_true", help="Run without a spending limit.")
    args = parser.parse_args(argv)

    try:
        pdf_path = _validate_single_pdf(list(args.pdf_paths))
        # The y/n question confirms the paid call; the cap is asked for separately.
        refusal = hosted_cli_refusal(confirm_paid=True, budget_usd=args.budget_usd, no_cap=args.no_cap)
        if refusal is not None:
            print(refusal, file=sys.stderr, flush=True)
            return 1
        result = run_single_pdf_helper(pdf_path, allow_reserved=args.include_reserve, budget_usd=args.budget_usd)
    except (BudgetExceededError, OSError, TypeError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr, flush=True)
        return 1

    if result.get("cancelled"):
        print("Cancelled; no model call made.", flush=True)
        return 1

    out_path = str(result["output_path"])
    if result.get("status") == "Failed":
        print(
            f"Error: Extraction failed for '{result.get('file_name')}'. Excel result: {out_path}",
            file=sys.stderr,
            flush=True,
        )
        return 1

    print(f"Excel result: {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""CLI for managing the local case memory lesson store."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ..read.pdf_reader import read_pdf
from ..runtime.model import HostedOpenAIModel, ModelClient
from ..runtime.spend.budget import BudgetExceededError, hosted_cli_refusal
from ..runtime.spend.monthly_ledger import MonthlyLedgerError
from ..runtime.trace import TraceWriter
from .lessons import (
    DEFAULT_LESSONS_PATH,
    LessonStoreError,
    add_lesson,
    approve_lesson,
    disable_lesson,
    edit_lesson,
    list_lessons,
    rollback_lesson,
    show_lesson,
)
from .reflect import LessonRefused, propose_lesson, protected_model
from .run_folder import load_units


def _read_json_file(path_str: str) -> dict[str, Any]:
    path = Path(path_str)
    if not path.is_file():
        raise LessonStoreError(f"Input file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LessonStoreError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise LessonStoreError(f"Input file {path} must contain a JSON object")
    return data


def _add_reflect_parser(sub: Any) -> None:
    p = sub.add_parser("reflect", help="Propose a lesson from one reviewed brain-mode record (one model call).")
    p.add_argument("--run-dir", required=True, help="Folder of the finished run.")
    p.add_argument("--record", type=int, default=None, help="Record number in the run, from 1.")
    p.add_argument("--file", default=None, help="Or the record's file name.")
    p.add_argument("--decision", required=True, choices=("accepted", "corrected", "sent_back"))
    p.add_argument("--change", action="append", default=[], metavar="FIELD=VALUE", help="A correction; repeatable.")
    p.add_argument("--note", default=None, help="Why the person decided so.")
    p.add_argument("--by", required=True, help="Reviewer name.")
    p.add_argument("--pdf", default=None, help="The source PDF, to show the lines around each quote.")
    p.add_argument("--profile", default=None, help="Hosted profile (default: gemini).")
    p.add_argument("--confirm-paid", action="store_true", help="Required: this sends file text to a hosted model.")
    p.add_argument("--budget-usd", type=float, default=None, help="Spending limit for this run folder's lessons.")
    p.add_argument("--no-cap", action="store_true", help="Allow the call without --budget-usd.")


def _reflect(args: argparse.Namespace, store: Path, model: ModelClient | None) -> dict[str, Any]:
    units = load_units(args.run_dir)
    if args.record is not None:
        chosen = units[args.record - 1 : args.record] if args.record >= 1 else []
    elif args.file:
        chosen = [u for u in units if u.record.get("file_name") == args.file]
    else:
        chosen = units
    if len(chosen) != 1:
        raise LessonStoreError(f"{len(chosen)} records match; choose one with --record (1 to {len(units)}).")
    unit = chosen[0]
    changes = []
    for text in args.change:
        field, separator, value = text.partition("=")
        if not separator or field not in unit.record:
            raise LessonStoreError(f"--change needs FIELD=VALUE with a record field, not {field!r}.")
        changes.append({"field": field, "from": unit.record[field], "to": value})
    if model is None:
        refusal = hosted_cli_refusal(confirm_paid=args.confirm_paid, budget_usd=args.budget_usd, no_cap=args.no_cap)
        if refusal:
            raise LessonStoreError(refusal.replace("--model hosted", "reflect"))
        model = HostedOpenAIModel.from_env(profile=args.profile or "gemini")
    page_texts = None
    if args.pdf:
        read = read_pdf(Path(args.pdf))
        page_texts = {int(p["page"]): str(p.get("text") or "") for p in read.get("pages") or []}
    run_dir = Path(args.run_dir)
    return propose_lesson(
        protected_model(model, run_dir / "lesson_spend", args.budget_usd),
        record=unit.record, events=unit.steps, file_key=unit.key, page_texts=page_texts,
        decision={"decision": args.decision, "changes": changes, "note": args.note, "by": args.by},
        store_path=store, trace=TraceWriter(run_dir / "trace.jsonl"),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage local case memory lessons.")
    parser.add_argument("--store", default=str(DEFAULT_LESSONS_PATH), help="Path to lessons.json store.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="Add a new proposed lesson from a JSON file.")
    p_add.add_argument("--file", required=True, help="Path to lesson JSON.")

    p_edit = sub.add_parser("edit", help="Add a new proposed version to an existing lesson.")
    p_edit.add_argument("id", help="Lesson ID (e.g. L-0001).")
    p_edit.add_argument("--file", required=True, help="Path to updated lesson JSON.")

    p_app = sub.add_parser("approve", help="Approve a lesson version.")
    p_app.add_argument("id", help="Lesson ID.")
    p_app.add_argument("--version", type=int, default=None, help="Version number (default: latest).")
    p_app.add_argument("--by", required=True, help="Approver name.")

    p_dis = sub.add_parser("disable", help="Disable all versions of a lesson.")
    p_dis.add_argument("id", help="Lesson ID.")
    p_dis.add_argument("--by", required=True, help="Approver name.")

    p_rb = sub.add_parser("rollback", help="Create a new proposed version copied from an earlier version.")
    p_rb.add_argument("id", help="Lesson ID.")
    p_rb.add_argument("--to", type=int, required=True, help="Source version number.")

    sub.add_parser("list", help="List all lesson versions.")

    p_show = sub.add_parser("show", help="Show all versions of one lesson.")
    p_show.add_argument("id", help="Lesson ID.")
    _add_reflect_parser(sub)
    return parser


def main(argv: list[str] | None = None, *, model: ModelClient | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    store = Path(args.store)
    try:
        if args.cmd == "reflect":
            entry = _reflect(args, store, model)
            print(json.dumps(entry, indent=2, ensure_ascii=False))
            print(f"Proposed only. Read it, then: approve {entry['id']} --by NAME")
        elif args.cmd == "add":
            entry = add_lesson(_read_json_file(args.file), store_path=store)
            print(f"{entry['id']} v{entry['version']} ({entry['status']})")
        elif args.cmd == "edit":
            entry = edit_lesson(args.id, _read_json_file(args.file), store_path=store)
            print(f"{entry['id']} v{entry['version']} ({entry['status']})")
        elif args.cmd == "approve":
            entry = approve_lesson(args.id, version=args.version, by=args.by, store_path=store)
            print(f"{entry['id']} v{entry['version']} ({entry['status']}) by {entry['approver']}")
        elif args.cmd == "disable":
            versions = disable_lesson(args.id, by=args.by, store_path=store)
            print(f"{args.id}: disabled {len(versions)} version(s)")
        elif args.cmd == "rollback":
            entry = rollback_lesson(args.id, to_version=args.to, store_path=store)
            print(f"{entry['id']} v{entry['version']} ({entry['status']}, copied from v{args.to})")
        elif args.cmd == "list":
            items = list_lessons(store)
            if not items:
                print("No lessons stored.")
            for item in items:
                sit = item["situation"]
                lang = f" ({sit['language']})" if sit.get("language") else ""
                print(f"{item['id']} v{item['version']} [{item['status']}] {sit['field']}{lang}: {item['scope']}")
        elif args.cmd == "show":
            print(json.dumps(show_lesson(args.id, store_path=store), indent=2, ensure_ascii=False))
    except (LessonStoreError, LessonRefused, BudgetExceededError, MonthlyLedgerError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


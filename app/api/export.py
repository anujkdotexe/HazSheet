"""On-demand Excel and ZIP export from stored review records."""

from __future__ import annotations

import io
import json
import logging
import re
import zipfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import openpyxl
from fastapi import status

from sds_core.io.excel_io import (
    RESULTS_HEADERS,
    _append_safe_row,
    _emit_evidence_rows,
    _finder_problem_row,
    _problem_row,
    _record_to_row,
    sanitize_cell,
)

from .public import VISITOR_PREFIX
from .review import ReviewValidationError, sync_run_review_records, validate_safe_id
from .store import AppStore

_logger = logging.getLogger(__name__)

_NO_VALUE_STATUSES = ("Failed", "Not Done")

EXPORT_REVIEW_HEADERS: tuple[str, ...] = (
    "Review state",
    "Reviewed by",
    "Reviewed at",
    "Edited fields",
    "Review note",
    "Review reasons",
    "Checks flagged after review",
    "Approved by person",
)

EDITS_HEADERS: tuple[str, ...] = (
    "Event Type",
    "Record ID",
    "File Name",
    "Field",
    "Model / Old Value",
    "New Value",
    "Who",
    "When",
    "Undone",
    "Note",
)

_SAFE_ARCNAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_zip_pdf_name(file_id: str, file_name: str) -> str:
    base = Path(file_name).name or "document.pdf"
    base = base.lstrip("=+-@\t\r .")
    cleaned = _SAFE_ARCNAME_RE.sub("_", base).strip("_")
    if not cleaned:
        cleaned = "document.pdf"
    if not cleaned.lower().endswith(".pdf"):
        cleaned = f"{cleaned}.pdf"
    return f"pdfs/f_{file_id}_{cleaned}"


def _stringify_val(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (dict, list)):
        return json.dumps(val, ensure_ascii=False)
    return str(val)


def _model_field_value(original_record: dict[str, Any], field_name: str) -> Any:
    raw = original_record.get(field_name)
    if isinstance(raw, dict):
        return raw.get("value")
    if isinstance(raw, list):
        vals = []
        for item in raw:
            if isinstance(item, dict) and "type" in item and isinstance(item.get("value"), dict):
                vals.append({"type": item.get("type"), "value": item["value"].get("value")})
            elif isinstance(item, dict):
                vals.append(item.get("value"))
            else:
                vals.append(item)
        return vals
    return raw


def _has_active_edits(rec: dict[str, Any]) -> bool:
    events = rec.get("events") or []
    return any(ev.get("event_type") == "edit" and not ev.get("undone") for ev in events)


_JURISDICTION_SOURCE_WORDS: dict[str, str] = {
    "stated": "Stated on the sheet",
    "section15_or_top": "Section 15 or top of the sheet",
    "manufacturer_address": "Manufacturer address",
}
_JUR_SOURCE_COL_IDX = RESULTS_HEADERS.index("Jurisdiction Source")
_REVIEW_REASON_COL_IDX = RESULTS_HEADERS.index("Review Reason")
_MODEL_NOTES_COL_IDX = RESULTS_HEADERS.index("Model Notes")


def _format_local_timestamp(raw_ts: str) -> str:
    """Format an ISO-8601 timestamp as readable local time (YYYY-MM-DD HH:MM)."""
    text = (raw_ts or "").strip()
    if not text:
        return ""
    try:
        iso = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return text


def _format_flagged_checks(flagged_checks: list[Any]) -> str:
    parts: list[str] = []
    for item in flagged_checks:
        if not isinstance(item, dict):
            parts.append(str(item))
            continue
        reason = str(item.get("reason") or "").strip()
        if reason:
            parts.append(reason)
        else:
            check_name = str(item.get("check") or "").strip()
            if check_name:
                parts.append(check_name)
    return "; ".join(parts)


def _held_reason(rec: dict[str, Any]) -> str:
    if rec.get("rerun_removed"):
        return "Removed by a reviewer: the newer re-run no longer produces it"
    return "A newer re-run result is waiting for a decision on the record page"


def _sent_back_and_not_approved_since(rec: dict[str, Any]) -> bool:
    """True when a person sent the record back and nobody has approved it after that."""
    decisions = [
        ev.get("new_value")
        for ev in rec.get("events") or []
        if ev.get("event_type") == "lifecycle" and ev.get("new_value") in ("Sent back", "Approved")
    ]
    return bool(decisions) and decisions[-1] == "Sent back"


def _include_in_export(rec: dict[str, Any], *, mode: str) -> bool:
    if str(rec.get("system_status") or "") in _NO_VALUE_STATUSES:
        return False
    if mode == "everything":
        return True
    lc = str(rec.get("lifecycle") or "")
    if mode == "ready_only":  # D1: only what a person approved
        return lc in ("Approved", "Exported")
    # ready_unapproved: marked Ready by the system, approved by nobody, not edited and not under a send back
    if lc not in ("Not reviewed", "In review") or _sent_back_and_not_approved_since(rec):
        return False
    if str(rec.get("system_status") or "") != "Ready":
        return False
    return not _has_active_edits(rec)


def _build_export_workbook_bytes(
    *,
    run_dir: Path,
    exported_records: list[dict[str, Any]],
    finder_problems: list[dict[str, Any]],
    failed_records: list[dict[str, Any]],
    held_records: list[dict[str, Any]],
    mode: str,
    show_cost: bool = True,
) -> bytes:
    wb = openpyxl.Workbook()
    ws_results = wb.active
    ws_results.title = "Results"
    ws_needs_review = wb.create_sheet("Needs Review")
    ws_companies = wb.create_sheet("Companies")
    ws_evidence = wb.create_sheet("Evidence")
    ws_summary = wb.create_sheet("Run summary")
    ws_edits = wb.create_sheet("Edits")

    extra_headers = list(EXPORT_REVIEW_HEADERS) + (["Repeat decision"] if mode == "everything" else [])
    base_headers = ["Automatic check result" if h == "Status" else h for h in RESULTS_HEADERS]
    full_headers = base_headers + extra_headers
    _append_safe_row(ws_results, full_headers)
    _append_safe_row(ws_needs_review, full_headers)
    _append_safe_row(ws_companies, ["File Name", "Name", "Role"])
    _append_safe_row(ws_evidence, ["File Name", "Field", "Value", "As Written", "Page", "Quote", "Basis"])
    _append_safe_row(ws_edits, list(EDITS_HEADERS))

    status_counts: Counter[str] = Counter()
    missing_names: list[str] = []

    for rec in exported_records:
        cur = rec["current_record"]
        orig = rec["original_record"]
        file_label = str(rec["file_name"])
        events = rec.get("events") or []
        edited_fields = sorted(
            {
                str(ev["field_name"])
                for ev in events
                if ev.get("event_type") == "edit" and not ev.get("undone") and ev.get("field_name")
            }
        )
        lc = str(rec["lifecycle"])
        human_acted = lc not in ("Not reviewed", "In review") or _has_active_edits(rec)
        reviewed_by = str(rec["updated_by"]) if human_acted else ""
        reviewed_at = _format_local_timestamp(str(rec["updated_at"])) if human_acted else ""
        approved_by_person = "Yes" if lc in ("Approved", "Exported") else "No"
        orig_reasons = [str(r) for r in (orig.get("review_reasons") or []) if str(r).strip()]
        cur_reasons = [str(r) for r in (cur.get("review_reasons") or []) if str(r).strip()]
        raw_flagged = list(rec.get("flagged_checks") or [])
        if lc in ("Approved", "Exported"):
            review_reasons_col = orig_reasons
            orig_set = set(orig_reasons)
            flagged_items = [
                fc
                for fc in raw_flagged
                if not (isinstance(fc, dict) and str(fc.get("reason") or "").strip() in orig_set)
            ]
            flagged_reasons = {
                str(fc.get("reason") or "").strip()
                for fc in flagged_items
                if isinstance(fc, dict) and str(fc.get("reason") or "").strip()
            }
            review_reason_col = [r for r in cur_reasons if r not in orig_set and r not in flagged_reasons]
        else:
            flagged_items = raw_flagged
            flagged_reasons = {
                str(fc.get("reason") or "").strip()
                for fc in flagged_items
                if isinstance(fc, dict) and str(fc.get("reason") or "").strip()
            }
            review_reason_col = [r for r in cur_reasons if r not in flagged_reasons]
            cur_set = set(review_reason_col)
            review_reasons_col = [r for r in orig_reasons if r not in cur_set and r not in flagged_reasons]
        shown_reasons = set(review_reason_col) | set(review_reasons_col) | flagged_reasons

        reasons_text = "; ".join(review_reasons_col)
        post_checks_text = _format_flagged_checks(flagged_items)

        base_row = _record_to_row(file_label, cur)
        base_row[_REVIEW_REASON_COL_IDX] = "; ".join(review_reason_col)
        raw_notes = str(base_row[_MODEL_NOTES_COL_IDX] or "")
        if raw_notes:
            kept_notes = [
                note
                for note in raw_notes.split("; ")
                if note.strip()
                and note.removeprefix("[not review] ").strip() not in shown_reasons
                and note.strip() not in shown_reasons
            ]
            base_row[_MODEL_NOTES_COL_IDX] = "; ".join(kept_notes)
        raw_jur_src = str(base_row[_JUR_SOURCE_COL_IDX] or "").strip()
        if raw_jur_src in _JURISDICTION_SOURCE_WORDS:
            base_row[_JUR_SOURCE_COL_IDX] = _JURISDICTION_SOURCE_WORDS[raw_jur_src]
        review_cols = [
            sanitize_cell(lc),
            sanitize_cell(reviewed_by),
            sanitize_cell(reviewed_at),
            sanitize_cell("; ".join(edited_fields)),
            sanitize_cell(rec.get("last_note") or ""),
            sanitize_cell(reasons_text),
            sanitize_cell(post_checks_text),
            approved_by_person,
        ]
        if mode == "everything":
            review_cols.append(sanitize_cell(rec.get("repeat_decision") or ""))
        full_row = base_row + review_cols
        sys_status = str(rec.get("system_status") or cur.get("status") or "")
        status_counts[sys_status] += 1

        for mfr in cur.get("manufacturers") or []:
            if mfr.get("value") and str(mfr["value"]).strip():
                _append_safe_row(ws_companies, [file_label, str(mfr["value"]).strip(), "Manufacturer"])
        for sup in cur.get("suppliers") or []:
            if sup.get("value") and str(sup["value"]).strip():
                _append_safe_row(ws_companies, [file_label, str(sup["value"]).strip(), "Supplier"])
        _emit_evidence_rows(ws_evidence, file_label, cur)

        _append_safe_row(ws_results, full_row)
        if sys_status != "Ready":
            _append_safe_row(ws_needs_review, full_row)

        for ev in events:
            ev_type = str(ev.get("event_type") or "")
            if ev_type == "edit":
                fname = str(ev.get("field_name") or "")
                model_val = _model_field_value(orig, fname)
                _append_safe_row(
                    ws_edits,
                    [
                        "edit",
                        rec["record_id"],
                        file_label,
                        fname,
                        _stringify_val(model_val),
                        _stringify_val(ev.get("new_value")),
                        ev.get("user_id") or "",
                        ev.get("created_at") or "",
                        "Yes" if ev.get("undone") else "No",
                        ev.get("note") or "",
                    ],
                )
            elif ev_type == "lifecycle" and ev.get("note"):
                _append_safe_row(
                    ws_edits,
                    [
                        "lifecycle",
                        rec["record_id"],
                        file_label,
                        "",
                        _stringify_val(ev.get("old_value")),
                        _stringify_val(ev.get("new_value")),
                        ev.get("user_id") or "",
                        ev.get("created_at") or "",
                        "",
                        ev.get("note") or "",
                    ],
                )

    if mode == "everything":
        missing_names += [str(p.get("name") or "") for p in finder_problems if p.get("status") == "missing"]
        problem_rows = [(_finder_problem_row(prob), None) for prob in finder_problems]
        problem_rows += [
            (
                _problem_row(
                    str(rec.get("file_name") or ""),
                    str(rec["system_status"]),
                    "; ".join((rec.get("current_record") or {}).get("review_reasons") or []),
                ),
                rec,
            )
            for rec in failed_records
        ]
        for prob_row, rec in problem_rows:
            p_status = str(prob_row[4])
            status_counts[p_status] += 1
            lc = str(rec["lifecycle"]) if rec else "Not reviewed"
            reviewed = rec is not None and (lc != "Not reviewed" or int(rec["version"]) > 1)
            full_prob = prob_row + [
                sanitize_cell(lc),
                sanitize_cell(str(rec["updated_by"]) if reviewed else ""),
                sanitize_cell(str(rec["updated_at"]) if reviewed else ""),
                "",
                sanitize_cell((rec.get("last_note") or "") if rec else ""),
                prob_row[5],
                "",
                "No",
            ]
            _append_safe_row(ws_results, full_prob)
            if p_status != "Ready":
                _append_safe_row(ws_needs_review, full_prob)

    run_summary_path = run_dir / "run_summary.json"
    info: dict[str, Any] = {}
    if run_summary_path.is_file():
        try:
            info = json.loads(run_summary_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            info = {}
    tokens = info.get("tokens") or {}
    in_tok = int(tokens.get("input_tokens") or 0)
    out_tok = int(tokens.get("output_tokens") or 0)
    summary_rows = [
        ("Export mode", mode),
        *(
            [("Approval", "NOT APPROVED: marked Ready by the system; no person has approved these records")]
            if mode == "ready_unapproved"
            else []
        ),
        ("Exported records", len(exported_records)),
        ("Ready", status_counts["Ready"]),
        ("Needs Review", status_counts["Needs Review"]),
        ("Not an SDS", status_counts["Not an SDS"]),
        ("Failed", status_counts["Failed"]),
        ("Not Done", status_counts["Not Done"]),
        ("Missing", status_counts["Missing"]),
        ("Missing files", "; ".join(missing_names)),
        ("Not exported", len(held_records)),
        ("Model", info.get("model", "")),
        ("Input tokens", in_tok),
        ("Output tokens", out_tok),
        ("Total tokens", in_tok + out_tok),
        ("Elapsed seconds", info.get("elapsed_seconds", 0.0)),
        *([("Spend USD", info.get("spend_usd", "")), ("Spend INR", info.get("spend_inr", ""))] if show_cost else []),
    ]
    if held_records:
        ws_held = wb.create_sheet("Not exported")
        _append_safe_row(ws_held, ["File Name", "Record ID", "Pages", "Reason"])
        for rec in held_records:
            _append_safe_row(
                ws_held,
                [rec["file_name"], rec["record_id"], f"{rec['page_from']}-{rec['page_to']}", _held_reason(rec)],
            )

    _append_safe_row(ws_summary, ["Metric", "Value"])
    for metric, val in summary_rows:
        _append_safe_row(ws_summary, [metric, val])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def export_run(
    store: AppStore,
    *,
    data_dir: Path,
    run_id: str,
    user_id: str,
    mode: str,
    fmt: str,
    warnings_out: list[str] | None = None,
) -> tuple[bytes, str, str]:
    """Build an on-demand Excel or ZIP export for a user-owned run, persist it, then mark Approved records Exported."""
    if not validate_safe_id(run_id):
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
    run = store.get_run(run_id, user_id)
    if run is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Run not found")

    run_dir = (data_dir / "runs" / run_id).resolve()
    all_records = sync_run_review_records(store, run=run, run_dir=run_dir)
    held = [r for r in all_records if r["rerun_conflict"] or r["rerun_removed"]]
    usable = [r for r in all_records if r not in held]
    exported = [r for r in usable if _include_in_export(r, mode=mode)]
    failed = [r for r in usable if r["system_status"] in _NO_VALUE_STATUSES]
    if held and warnings_out is not None:
        warnings_out.append(f"{len(held)} record(s) not exported: see the Not exported sheet")

    finder_problems: list[dict[str, Any]] = []
    preflight_path = run_dir / "preflight.json"
    if mode == "everything" and preflight_path.is_file():
        try:
            pf = json.loads(preflight_path.read_text(encoding="utf-8"))
            for item in pf.get("files") or []:
                if str(item.get("status") or "") in ("missing", "several"):
                    finder_problems.append(item)
        except (OSError, json.JSONDecodeError) as exc:
            _logger.warning("Could not read preflight.json of run %s: %s", run_dir.name, type(exc).__name__)

    workbook_records = [
        {**r, "lifecycle": "Exported"} if r["lifecycle"] == "Approved" else dict(r)
        for r in exported
    ]
    xlsx_bytes = _build_export_workbook_bytes(
        run_dir=run_dir,
        exported_records=workbook_records,
        finder_problems=finder_problems,
        failed_records=failed,
        held_records=held,
        mode=mode,
        show_cost=not user_id.startswith(VISITOR_PREFIX),
    )

    if fmt == "xlsx":
        filename = f"run_{run_id}_{mode}.xlsx"
        _persist_export_file(run_dir, filename, xlsx_bytes)
        out_bytes = xlsx_bytes
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        inputs_dir = (run_dir / "inputs").resolve()
        rf_by_id = {str(rf["file_id"]): rf for rf in (run.get("files") or [])}
        seen_file_ids: set[str] = set()
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("results.xlsx", xlsx_bytes)
            for rec in exported + (failed if mode == "everything" else []):
                fid = str(rec.get("file_id") or "")
                if not fid or fid in seen_file_ids:
                    continue
                rf = rf_by_id.get(fid)
                if rf is None:
                    continue
                pdf_path = (run_dir / rf["rel_input_path"]).resolve()
                if not pdf_path.is_relative_to(inputs_dir) or not pdf_path.is_file():
                    continue
                seen_file_ids.add(fid)
                arcname = _safe_zip_pdf_name(fid, str(rf["name"]))
                zf.write(pdf_path, arcname=arcname)

        out_bytes = zip_buf.getvalue()
        filename = f"run_{run_id}_{mode}.zip"
        _persist_export_file(run_dir, filename, out_bytes)
        media_type = "application/zip"

    now_iso = datetime.now(UTC).isoformat()
    for rec in exported:
        if rec["lifecycle"] == "Approved":
            updated = store.update_review_record_cas(
                record_id=rec["record_id"],
                user_id=user_id,
                expected_version=int(rec["version"]),
                current_record_json=json.dumps(rec["current_record"], ensure_ascii=False),
                lifecycle="Exported",
                flagged_checks_json=json.dumps(rec["flagged_checks"], ensure_ascii=False),
                last_note=rec["last_note"],
                now_iso=now_iso,
                event_type="lifecycle",
                old_value_json=json.dumps("Approved"),
                new_value_json=json.dumps("Exported"),
                note="Exported",
            )
            if updated is not None:
                rec["lifecycle"] = "Exported"
                rec["version"] = updated["version"]
                rec["events"] = store.list_review_events(rec["record_id"], user_id)
            else:
                latest = store.get_review_record(rec["record_id"], user_id)
                latest_lc = str(latest["lifecycle"]) if latest is not None else "missing"
                if warnings_out is not None:
                    warnings_out.append(
                        f"{rec['file_name']} was modified concurrently and remained {latest_lc}"
                    )

    return out_bytes, media_type, filename


_SAFE_EXPORT_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.(xlsx|zip)$")


def _persist_export_file(run_dir: Path, filename: str, content: bytes) -> None:
    """Save generated export bytes inside run_dir/exports for later listing and download."""
    exports_dir = (run_dir / "exports").resolve()
    exports_dir.mkdir(parents=True, exist_ok=True)
    target = (exports_dir / filename).resolve()
    number = 1
    while target.exists():  # keep the earlier export
        number += 1
        target = (exports_dir / f"{Path(filename).stem}_{number}{Path(filename).suffix}").resolve()
    if target.is_relative_to(exports_dir):
        target.write_bytes(content)


def list_exports(
    store: AppStore,
    *,
    data_dir: Path,
    user_id: str,
    run_id: str | None = None,
) -> list[dict[str, Any]]:
    """List export files that currently exist on disk for runs owned by user_id."""
    if run_id is not None:
        if not validate_safe_id(run_id):
            raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
        run = store.get_run(run_id, user_id)
        if run is None:
            raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
        runs = [run]
    else:
        runs = store.list_runs(user_id, limit=200)

    out: list[dict[str, Any]] = []
    for run in runs:
        rid = str(run["run_id"])
        exports_dir = (data_dir / "runs" / rid / "exports").resolve()
        if not exports_dir.is_dir():
            continue
        for entry in sorted(exports_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_file() or not _SAFE_EXPORT_FILENAME_RE.match(entry.name):
                continue
            stat = entry.stat()
            fmt = entry.suffix.lstrip(".").lower()
            out.append(
                {
                    "run_id": rid,
                    "filename": entry.name,
                    "format": fmt,
                    "size_bytes": int(stat.st_size),
                    "created_at": datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat(),
                    "download_url": f"/api/runs/{rid}/exports/{entry.name}",
                }
            )
    return out


def serve_saved_export(
    store: AppStore,
    *,
    data_dir: Path,
    run_id: str,
    filename: str,
    user_id: str,
) -> tuple[bytes, str, str]:
    """Read and return a saved export file from disk for a user-owned run."""
    if not validate_safe_id(run_id) or not _SAFE_EXPORT_FILENAME_RE.match(filename):
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Export not found")
    run = store.get_run(run_id, user_id)
    if run is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Run not found")
    exports_dir = (data_dir / "runs" / run_id / "exports").resolve()
    target = (exports_dir / filename).resolve()
    if not target.is_relative_to(exports_dir) or not target.is_file():
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Export not found")
    media_type = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if target.suffix.lower() == ".xlsx"
        else "application/zip"
    )
    return target.read_bytes(), media_type, target.name

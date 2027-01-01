"""Excel input list reader and output workbook writer."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.worksheet._reader import WorkSheetParser

_MAX_INPUT_LIST_ROWS = 10_000

from ..extract import fields as f
from ..reference import load_excel_input_headers

RESULTS_HEADERS: tuple[str, ...] = (
    "Multiple SDS",
    "Multiple SDS Details",
    "File Name",
    "Document ID",
    "Status",
    "Review Reason",
    "Page From",
    "Page To",
    "Doc Type",
    "Title (product name)",
    "Manufacturer",
    "Supplier",
    "Language",
    "Jurisdiction",
    "Jurisdiction Source",
    "Revision Date (MM/DD/YYYY)",
    "Revision Date as Printed",
    "Version Number",
    "Mfr Part Number",
    "Mfr Alias",
    "Other Number",
    "Document Number",
    "Container",
    "Kit ID",
    "Kit Role",
    "Has Exposure Scenario",
    "Starting Page",
    "Format Type",
    "Sections Found",
    "Incomplete",
    "Model Notes",
    "Case Type",  # last, so every earlier column keeps its place
)

load_excel_input_headers()
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_ILLEGAL_EXCEL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_cell(value: Any) -> Any:
    """Strip illegal XML control characters without altering formula-like text."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _ILLEGAL_EXCEL_CHARS_RE.sub("", str(value))


def _append_safe_row(ws: Any, row_values: list[Any]) -> None:
    """Append a row, storing strings (especially =/+/-/@) explicitly as text."""
    row_idx = ws.max_row + 1 if ws.max_row > 1 or ws.cell(1, 1).value is not None else 1
    for col_idx, raw_val in enumerate(row_values, start=1):
        val = sanitize_cell(raw_val)
        cell = ws.cell(row=row_idx, column=col_idx)
        if isinstance(val, str):
            cell.value = val
            cell.data_type = "s"
            if val.lstrip().startswith(_FORMULA_PREFIXES):
                cell.number_format = "@"
        else:
            cell.value = val


def read_input_list(
    xlsx_path: str | Path,
    *,
    max_rows: int = _MAX_INPUT_LIST_ROWS,
) -> dict[str, Any]:
    """Read listed file names from the first sheet of an Excel workbook.

    Skips blank rows and an optional header row, converts non-text cells to text,
    and reports repeated names without modifying the input file.
    """
    path = Path(xlsx_path)
    if not path.is_file():
        raise FileNotFoundError(f"Input workbook not found: {path}")

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        ws = wb.active
        ws.reset_dimensions()
        raw_names: list[str] = []
        checked_header = False
        with ws._get_source() as src:
            parser = WorkSheetParser(
                src,
                ws._shared_strings,
                data_only=wb.data_only,
                epoch=wb.epoch,
                date_formats=wb._date_formats,
                timedelta_formats=wb._timedelta_formats,
            )
            for row_idx, row in parser.parse():
                ordered = sorted(row, key=lambda cell: int(cell.get("column") or 0))
                first_non_empty = next(
                    (
                        cell.get("value")
                        for cell in ordered
                        if cell.get("value") is not None and str(cell.get("value")).strip()
                    ),
                    None,
                )
                if first_non_empty is None:
                    continue
                if row_idx > max_rows:
                    raise ValueError(
                        f"Input workbook has a value at row {row_idx}, exceeding the {max_rows}-row limit"
                    )
                text = str(first_non_empty).strip()
                if not checked_header:
                    checked_header = True
                    if text.lower() in load_excel_input_headers():
                        continue
                raw_names.append(text)
    finally:
        wb.close()

    counts = Counter(name.lower() for name in raw_names)
    repeated: list[str] = []
    seen_repeated: set[str] = set()
    for name in raw_names:
        low = name.lower()
        if counts[low] > 1 and low not in seen_repeated:
            seen_repeated.add(low)
            repeated.append(name)

    return {
        "input_path": str(path),
        "names": raw_names,
        "repeated_names": repeated,
    }


def _join_values(items: list[dict[str, Any]]) -> str:
    vals = [str(item["value"]).strip() for item in items if item.get("value") and str(item["value"]).strip()]
    return "; ".join(vals)


def _numbers_by_type(numbers: list[dict[str, Any]]) -> dict[str, str]:
    grouped: dict[str, list[str]] = {num_type: [] for num_type in f.NUMBER_TYPES}
    for entry in numbers:
        num_type = entry.get("type")
        val = (entry.get("value") or {}).get("value")
        if num_type in grouped and val and str(val).strip():
            grouped[num_type].append(str(val).strip())
    return {num_type: "; ".join(vals) for num_type, vals in grouped.items()}


def _multiple_sds_columns(record: dict[str, Any]) -> tuple[str, str]:
    reasons = [str(r).lower() for r in (record.get("review_reasons") or [])]
    if record.get("status") == "Failed":
        return "Unclear", "File could not be read"
    b_verdict = record.get("boundary_verdict")
    b_details = str(record.get("boundary_details") or "").strip()
    if b_verdict == "several":
        return "Yes", b_details or f"Pages {record.get('page_from')}-{record.get('page_to')}"
    if b_verdict == "unclear":
        return "Unclear", b_details or "SDS boundaries are unclear"
    if b_verdict == "single":
        if any("several sds" in r for r in reasons):
            return "Unclear", "May contain several SDS; see the review reasons"
        return "No", b_details or f"Pages {record.get('page_from')}-{record.get('page_to')}"
    if any("several sds" in r for r in reasons):
        return "Unclear", "May contain several SDS; see the review reasons"
    if any("no readable text pages" in r or "unreadable scan/doubtful pages" in r for r in reasons):
        return "Unclear", "File has unreadable scan or doubtful pages"
    if record.get("multiple_sds_checked"):
        return "No", "Checked by the agent"
    return "Not checked", "Multiple-SDS check did not run"


BRAIN_NOTE_CHECKS = ("brain_note",)  # each value's confidence and the agent's reason for it


def _model_notes(record: dict[str, Any]) -> str:
    """Model Notes cell: the agent's notes ('[not review]' when they do not cause review) and the same-file note."""
    notes: list[str] = []
    for origin in record.get("doubt_origins") or []:
        reason = origin.get("reason")
        if not reason:
            continue
        if origin.get("check") == f.SAME_FILE_CHECK:
            notes.append(str(reason))
        elif origin.get("check") in BRAIN_NOTE_CHECKS:
            notes.append(f"[not review] {reason}")
    return "; ".join(notes)


def _yes_no(record: dict[str, Any], key: str) -> str:
    """Yes or No for a flag; empty when the record holds None (a Not an SDS row). A missing key reads as No."""
    value = record.get(key, False)
    return "" if value is None else ("Yes" if value else "No")


def _record_to_row(file_label: str, record: dict[str, Any]) -> list[Any]:
    mult_sds, mult_details = _multiple_sds_columns(record)
    nums = _numbers_by_type(record.get("numbers") or [])
    rev_date = record.get("revision_date") or {}
    title = record.get("title") or {}
    jurisdiction = record.get("jurisdiction") or {}
    version = record.get("version_number") or {}
    is_kit_row = record.get("kit_role") == "Kit"  # derived record: page facts stay blank

    row = [
        mult_sds,
        mult_details,
        file_label,
        "",  # Document ID always blank
        record.get("status") or "",
        "; ".join(record.get("review_reasons") or []),
        record.get("page_from"),
        record.get("page_to"),
        record.get("doc_type") or "",
        title.get("value") or "",
        _join_values(record.get("manufacturers") or []),
        _join_values(record.get("suppliers") or []),
        _join_values(record.get("languages") or []),
        jurisdiction.get("value") or "",
        record.get("jurisdiction_source") or "",
        rev_date.get("value") or "",
        rev_date.get("as_written") or "",
        version.get("value") or "",
        nums["Mfr Part Number"],
        nums["Mfr Alias"],
        nums["Other Number"],
        _join_values(record.get("sds_identifiers") or []),
        record.get("container") or "",
        record.get("kit_id") or "",
        record.get("kit_role") or "",
        "" if is_kit_row else _yes_no(record, "has_exposure_scenario"),
        record.get("starting_page"),
        record.get("format_type") or "",
        record.get("sections_found"),
        "" if is_kit_row else _yes_no(record, "incomplete"),
        _model_notes(record),
        record.get("case_type") or "",
    ]
    return [sanitize_cell(cell) for cell in row]


def _problem_row(file_name: str, row_status: str, reason: str) -> list[Any]:
    """A results row that names a file and why it has no values."""
    row: list[Any] = ["", "", file_name, "", row_status, reason]  # Document ID (4th) always blank
    row.extend([""] * (len(RESULTS_HEADERS) - len(row)))
    return [sanitize_cell(cell) for cell in row]


def _finder_problem_row(item: dict[str, Any]) -> list[Any]:
    status = item["status"]
    if status == "missing":
        row_status = "Missing"
        reason = "File not found in folder"
    else:
        row_status = "Needs Review"
        matches = item.get("matches") or []
        reason = f"Several matching files found ({len(matches)}): " + "; ".join(matches)

    return _problem_row(item["name"], row_status, reason)


def _emit_evidence_rows(ws_evidence: Any, file_label: str, record: dict[str, Any]) -> None:
    """Append one row per non-empty Value/Number in record to the Evidence sheet."""
    entries: list[tuple[str, dict[str, Any]]] = [
        ("Title", record.get("title") or {}),
        ("Jurisdiction", record.get("jurisdiction") or {}),
        ("Revision Date", record.get("revision_date") or {}),
        ("Version Number", record.get("version_number") or {}),
    ]
    for v in record.get("manufacturers") or []:
        entries.append(("Manufacturer", v))
    for v in record.get("suppliers") or []:
        entries.append(("Supplier", v))
    for v in record.get("languages") or []:
        entries.append(("Language", v))
    for n in record.get("numbers") or []:
        entries.append((f"Number ({n.get('type', '')})", n.get("value") or {}))
    for v in record.get("sds_identifiers") or []:
        entries.append(("Document Number", v))

    for field_label, val in entries:
        if any(val.get(k) not in (None, "") for k in ("value", "as_written", "page", "quote")):
            _append_safe_row(
                ws_evidence,
                [
                    file_label,
                    field_label,
                    val.get("value") or "",
                    val.get("as_written") or "",
                    val.get("page"),
                    val.get("quote") or "",
                    val.get("basis") or "",
                ],
            )


def write_output_workbook(
    output_path: str | Path,
    finder_result: dict[str, Any],
    records_by_path: dict[str, dict[str, Any] | list[dict[str, Any]]],
    summary_info: dict[str, Any] | None = None,
    *,
    overwrite: bool = False,
    records_by_item_index: dict[int, dict[str, Any] | list[dict[str, Any]]] | None = None,
) -> Path:
    """Write Results, Needs Review, Companies, and Run summary to a new workbook."""
    out_path = Path(output_path)
    if out_path.exists() and not overwrite:
        raise FileExistsError(f"Output workbook already exists: {out_path}")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws_results = wb.active
    ws_results.title = "Results"
    ws_needs_review = wb.create_sheet("Needs Review")
    ws_companies = wb.create_sheet("Companies")
    ws_evidence = wb.create_sheet("Evidence")
    ws_summary = wb.create_sheet("Run summary")

    _append_safe_row(ws_results, list(RESULTS_HEADERS))
    _append_safe_row(ws_needs_review, list(RESULTS_HEADERS))
    _append_safe_row(ws_companies, ["File Name", "Name", "Role"])
    _append_safe_row(ws_evidence, ["File Name", "Field", "Value", "As Written", "Page", "Quote", "Basis"])

    status_counts: Counter[str] = Counter()
    missing_names: list[str] = []

    info = summary_info or {}
    for item_idx, item in enumerate(finder_result.get("results", []), 1):
        if item["status"] == "found":
            matched_path = item["path"]
            raw_entry = (
                records_by_item_index.get(item_idx)
                if records_by_item_index is not None
                else records_by_path.get(matched_path)
            )
            if raw_entry is None or (isinstance(raw_entry, list) and not raw_entry):
                stop_reason = str(info.get("early_stop_reason") or "Not run")
                file_records = [
                    {
                        "file_name": item["name"],
                        "page_from": 0,
                        "page_to": 0,
                        "status": "Not Done",
                        "review_reasons": [stop_reason],
                    }
                ]
            elif isinstance(raw_entry, list):
                file_records = sorted(
                    raw_entry,
                    key=lambda r: (int(r.get("page_from") or 0), int(r.get("page_to") or 0)),
                )
            else:
                file_records = [raw_entry]

            for record in file_records:
                row = _record_to_row(item["name"], record)
                row_status = str(record.get("status") or "")
                status_counts[row_status] += 1

                for mfr in record.get("manufacturers") or []:
                    if mfr.get("value") and str(mfr["value"]).strip():
                        _append_safe_row(ws_companies, [item["name"], str(mfr["value"]).strip(), "Manufacturer"])
                for sup in record.get("suppliers") or []:
                    if sup.get("value") and str(sup["value"]).strip():
                        _append_safe_row(ws_companies, [item["name"], str(sup["value"]).strip(), "Supplier"])
                _emit_evidence_rows(ws_evidence, item["name"], record)

                _append_safe_row(ws_results, row)
                if row_status != "Ready":
                    _append_safe_row(ws_needs_review, row)
        else:
            row = _finder_problem_row(item)
            row_status = str(row[4])
            status_counts[row_status] += 1
            if item["status"] == "missing":
                missing_names.append(str(item["name"]))
            _append_safe_row(ws_results, row)
            if row_status != "Ready":
                _append_safe_row(ws_needs_review, row)

    summary_rows = [
        ("Total listed", len(finder_result.get("results", []))),
        ("Reused", info.get("reused_count", 0)),
        ("Repeat copies", info.get("repeat_copy_count", 0)),
        ("Ready", status_counts["Ready"]),
        ("Needs Review", status_counts["Needs Review"]),
        ("Not an SDS", status_counts["Not an SDS"]),
        ("Failed", status_counts["Failed"]),
        ("Not Done", status_counts["Not Done"]),
        ("Missing", status_counts["Missing"]),
        ("Run incomplete", "Yes" if (info.get("incomplete") or status_counts["Not Done"] > 0) else "No"),
        ("Stop reason", info.get("early_stop_reason", "")),
        ("Missing files", "; ".join(missing_names)),
        ("Model", info.get("model", "")),
        ("Input tokens", info.get("input_tokens", 0)),
        ("Output tokens", info.get("output_tokens", 0)),
        ("Total tokens", info.get("input_tokens", 0) + info.get("output_tokens", 0)),
        ("Elapsed seconds", info.get("elapsed_seconds", 0.0)),
        ("Cost", ""),  # Blank until a real model has prices
    ]
    _append_safe_row(ws_summary, ["Metric", "Value"])
    for metric, val in summary_rows:
        _append_safe_row(ws_summary, [metric, val])

    wb.save(str(out_path))
    wb.close()
    return out_path

"""Safe PDF Range serving, page info, and saved value positions for user-owned runs."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
from fastapi import Response, status

from sds_core.read.pdf_reader import _PDFIUM_LOCK
from sds_core.runtime.store.state import StateStore

from .review import ReviewValidationError, validate_safe_id
from .store import AppStore

_logger = logging.getLogger(__name__)

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_INDEXED_FIELD_RE = re.compile(r"^([A-Za-z0-9_]+)\[(\d+)\](?:\..+)?$")


def _resolve_owned_run_pdf(
    store: AppStore,
    *,
    data_dir: Path,
    run_id: str,
    file_id: str,
    user_id: str,
) -> tuple[dict[str, Any], Path]:
    if not validate_safe_id(run_id) or not validate_safe_id(file_id):
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "File not found")
    rf = store.get_run_file(run_id, file_id, user_id)
    if rf is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "File not found")
    run_dir = (data_dir / "runs" / run_id).resolve()
    inputs_dir = (run_dir / "inputs").resolve()
    pdf_path = (run_dir / rf["rel_input_path"]).resolve()
    if not pdf_path.is_relative_to(inputs_dir) or not pdf_path.is_file():
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "File not found")
    return rf, pdf_path


def _parse_byte_range(range_header: str, total_size: int) -> tuple[int, int] | None:
    m = _RANGE_RE.fullmatch(range_header.strip())
    if m is None:
        return None
    start_raw, end_raw = m.group(1), m.group(2)
    if not start_raw and not end_raw:
        return None
    if total_size <= 0:
        return None
    if not start_raw:
        suffix_len = int(end_raw)
        if suffix_len <= 0:
            return None
        start = max(0, total_size - suffix_len)
        return start, total_size - 1
    start = int(start_raw)
    if start >= total_size:
        return None
    end = int(end_raw) if end_raw else total_size - 1
    end = min(end, total_size - 1)
    if end < start:
        return None
    return start, end


def serve_run_pdf(
    store: AppStore,
    *,
    data_dir: Path,
    run_id: str,
    file_id: str,
    user_id: str,
    range_header: str | None = None,
) -> Response:
    """Serve a run's PDF (supporting HTTP Range requests) with strict security headers."""
    _, pdf_path = _resolve_owned_run_pdf(
        store, data_dir=data_dir, run_id=run_id, file_id=file_id, user_id=user_id
    )
    total_size = pdf_path.stat().st_size
    headers = {
        "Content-Disposition": f'inline; filename="{file_id}.pdf"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
        "Accept-Ranges": "bytes",
    }

    if range_header is not None:
        parsed = _parse_byte_range(range_header, total_size)
        if parsed is None:
            return Response(
                status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
                headers={**headers, "Content-Range": f"bytes */{total_size}"},
            )
        start, end = parsed
        length = end - start + 1
        with pdf_path.open("rb") as fh:
            fh.seek(start)
            chunk = fh.read(length)
        return Response(
            content=chunk,
            status_code=status.HTTP_206_PARTIAL_CONTENT,
            media_type="application/pdf",
            headers={
                **headers,
                "Content-Range": f"bytes {start}-{end}/{total_size}",
                "Content-Length": str(len(chunk)),
            },
        )

    data = pdf_path.read_bytes()
    return Response(
        content=data,
        status_code=status.HTTP_200_OK,
        media_type="application/pdf",
        headers={**headers, "Content-Length": str(len(data))},
    )


def get_run_file_pages(
    store: AppStore,
    *,
    data_dir: Path,
    run_id: str,
    file_id: str,
    user_id: str,
) -> dict[str, Any]:
    """Return page count, size, and text/scan classification for a user-owned run PDF."""
    rf, pdf_path = _resolve_owned_run_pdf(
        store, data_dir=data_dir, run_id=run_id, file_id=file_id, user_id=user_id
    )

    kinds_by_page: dict[int, str] = {}
    fallback_kind = "text"
    preflight_path = data_dir / "runs" / run_id / "preflight.json"
    if preflight_path.is_file():
        try:
            pf = json.loads(preflight_path.read_text(encoding="utf-8"))
            for item in pf.get("files") or []:
                if str(item.get("file_hash") or "") == rf["sha256"]:
                    for pg in item.get("page_types") or []:
                        kinds_by_page[int(pg.get("page") or 0)] = str(pg.get("type") or "text")
                    t_cnt = int(item.get("text_pages") or 0)
                    s_cnt = int(item.get("scan_pages") or 0)
                    d_cnt = int(item.get("doubtful_pages") or 0)
                    if s_cnt > 0 and t_cnt == 0 and d_cnt == 0:
                        fallback_kind = "scan"
                    elif d_cnt > 0 and t_cnt == 0 and s_cnt == 0:
                        fallback_kind = "doubtful"
                    break
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            _logger.warning("Could not read preflight.json of run %s: %s", run_id, type(exc).__name__)

    pages_out: list[dict[str, Any]] = []
    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            for idx in range(len(doc)):
                page_no = idx + 1
                page = doc[idx]
                try:
                    w, h = page.get_size()
                finally:
                    page.close()
                pages_out.append(
                    {
                        "page": page_no,
                        "width": round(float(w), 2),
                        "height": round(float(h), 2),
                        "kind": kinds_by_page.get(page_no, fallback_kind),
                    }
                )
        finally:
            doc.close()

    return {
        "run_id": run_id,
        "file_id": file_id,
        "file_name": rf["name"],
        "page_count": len(pages_out),
        "pages": pages_out,
    }


def _position_keys(unit_key: str) -> list[str]:
    """The state keys a record's positions may be saved under.

    A segment of a file is saved as "hash:p10-16", while its review record is keyed "hash:10-16".
    """
    segment = re.fullmatch(r"(?P<hash>[^:]+):(?P<pages>\d+-\d+)", unit_key)
    return [unit_key, f"{segment['hash']}:p{segment['pages']}"] if segment else [unit_key]


def _entry_text(entry: Any) -> str:
    """Extract a normalized non-empty string value from one scalar, dict, or wrapper entry."""
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, dict):
        v = entry.get("value")
        if isinstance(v, dict):
            v = v.get("value")
        if isinstance(v, str):
            return v.strip()
    return ""


def _field_value_list(rec: dict[str, Any], base_field: str) -> list[str]:
    """Return ordered entry values for base_field from a serialized record dict."""
    raw = rec.get(base_field)
    if raw is None:
        return []
    if isinstance(raw, list):
        return [_entry_text(e) for e in raw]
    val = _entry_text(raw)
    return [val] if val else []


def _kit_component_positions(
    store: AppStore,
    st: StateStore,
    *,
    run_id: str,
    user_id: str,
    kit_row: dict[str, Any],
    kit_rec: dict[str, Any],
) -> list[dict[str, Any]]:
    """Collect component positions whose field values match the kit record's values, remapping list indices."""
    kit_id = kit_rec.get("kit_id")
    if not kit_id:
        return []
    kit_lists_by_field: dict[str, list[str]] = {}
    out: list[dict[str, Any]] = []
    seen_pos: set[tuple[str, Any, str]] = set()
    for comp_row in store.list_review_records(run_id, user_id):
        try:
            comp_rec = json.loads(comp_row.get("current_record_json") or "{}")
        except ValueError:
            continue
        if not isinstance(comp_rec, dict):
            continue
        if comp_rec.get("kit_id") != kit_id or comp_rec.get("kit_role") != "Component":
            continue
        comp_positions: list[dict[str, Any]] = []
        for key in _position_keys(comp_row["unit_key"]):
            saved = st.get_positions(run_id, key)
            if saved is not None:
                comp_positions = saved
                break
        for item in comp_positions:
            if not isinstance(item, dict):
                continue
            raw_field = str(item.get("field") or "")
            if not raw_field:
                continue
            m_idx = _INDEXED_FIELD_RE.match(raw_field)
            base_field = m_idx.group(1) if m_idx else raw_field
            kit_vals = kit_lists_by_field.setdefault(base_field, _field_value_list(kit_rec, base_field))
            if not any(kit_vals):
                continue
            comp_vals = _field_value_list(comp_rec, base_field)
            if m_idx:
                comp_idx = int(m_idx.group(2))
                if comp_idx >= len(comp_vals):
                    continue
                comp_val = comp_vals[comp_idx]
                if not comp_val or comp_val not in kit_vals:
                    continue
                kit_idx = kit_vals.index(comp_val)
                mapped_field = f"{base_field}[{kit_idx}]"
            else:
                if not any(v and v in kit_vals for v in comp_vals):
                    continue
                mapped_field = raw_field
            pg = item.get("page")
            if isinstance(pg, int) and not (kit_row["page_from"] <= pg <= kit_row["page_to"]):
                continue
            places_sig = json.dumps(item.get("places") or [], sort_keys=True)
            sig = (mapped_field, pg, places_sig)
            if sig not in seen_pos:
                seen_pos.add(sig)
                mapped = dict(item)
                mapped["field"] = mapped_field
                out.append(mapped)
    return out


def get_record_positions(
    store: AppStore,
    *,
    data_dir: Path,
    record_id: str,
    user_id: str,
) -> dict[str, Any]:
    """Return saved quote positions (page fractions and physical page numbers) for a record."""
    if not validate_safe_id(record_id):
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    row = store.get_review_record(record_id, user_id)
    if row is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")

    state_db = data_dir / "runs" / row["run_id"] / "state.sqlite"
    positions: list[dict[str, Any]] = []
    if state_db.is_file():
        with StateStore(state_db) as st:
            for key in _position_keys(row["unit_key"]):
                saved = st.get_positions(row["run_id"], key)
                if saved is not None:
                    positions = saved
                    break
            if not positions:
                try:
                    cur_rec = json.loads(row.get("current_record_json") or "{}")
                except ValueError:
                    cur_rec = {}
                if isinstance(cur_rec, dict) and cur_rec.get("kit_role") == "Kit":
                    positions = _kit_component_positions(
                        store,
                        st,
                        run_id=row["run_id"],
                        user_id=user_id,
                        kit_row=row,
                        kit_rec=cur_rec,
                    )
    return {
        "record_id": record_id,
        "run_id": row["run_id"],
        "file_id": row["file_id"],
        "page_from": row["page_from"],
        "page_to": row["page_to"],
        "positions": positions,
    }

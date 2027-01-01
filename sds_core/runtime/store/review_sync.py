"""Sync run extraction outputs (records.json / state.sqlite) into AppStore review_records."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .app_store import AppStore
from .state import StateStore

_logger = logging.getLogger(__name__)


def stable_record_id(run_id: str, unit_key: str) -> str:
    """Return a deterministic 24-char ASCII record_id for (run_id, unit_key)."""
    return hashlib.sha256(f"{run_id}:{unit_key}".encode()).hexdigest()[:24]


def stamp_file_ids(
    records: list[dict[str, Any]],
    files: list[dict[str, Any]],
    finder_result: dict[str, Any] | None = None,
) -> None:
    """Write on each record the file_id of the upload it was read from.

    Records are numbered by their place in the run's input: the run's file list, or the input list rows
    (whose found paths sit in a folder named "<seq>_<file_id>").
    """
    if finder_result is None:
        by_number = {number: str(item["file_id"]) for number, item in enumerate(files, start=1)}
    else:
        by_number = {
            number: Path(item["path"]).parent.name.partition("_")[2]
            for number, item in enumerate(finder_result["results"], start=1)
            if item.get("status") == "found"
        }
    for record in records:
        file_id = by_number.get(int(record.get("file_number") or 0))
        if file_id:
            record["file_id"] = file_id


def sync_run_review_records_to_store(
    store: AppStore,
    *,
    run: dict[str, Any],
    run_dir: Path,
    logger: logging.Logger | None = None,
) -> None:
    """Sync all run output rows (records.json or state.sqlite fallback) into AppStore."""
    log = logger or _logger
    run_id = str(run["run_id"])
    user_id = str(run["user_id"])
    if not run.get("files"):
        run = store.get_run(run_id, user_id) or run
    records_path = run_dir / "records.json"
    state_db = run_dir / "state.sqlite"

    files_by_id: dict[str, dict[str, Any]] = {}
    files_by_name: dict[str, list[dict[str, Any]]] = {}
    files_by_sha: dict[str, list[dict[str, Any]]] = {}
    file_by_sha: dict[str, dict[str, Any]] = {}
    for rf in run.get("files") or []:
        files_by_id[str(rf["file_id"])] = rf
        files_by_name.setdefault(str(rf["name"]), []).append(rf)
        files_by_sha.setdefault(str(rf["sha256"]), []).append(rf)
        file_by_sha.setdefault(str(rf["sha256"]), rf)

    extraction_keys: set[str] = set()
    extraction_rows: list[tuple[str, str, str, str]] = []
    if state_db.is_file():
        with StateStore(state_db) as st:
            extraction_rows = st.list_run_extractions(run_id)
            extraction_keys = {r[0] for r in extraction_rows}

    now_iso = datetime.now(UTC).isoformat()
    raw_records: list[Any] | None = None
    if records_path.is_file():
        try:
            loaded = json.loads(records_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                raw_records = loaded
            else:
                log.warning("Unexpected non-list %s; falling back to state.sqlite", records_path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            log.warning("Failed to decode %s (%s); falling back to state.sqlite", records_path, exc)

    if raw_records is not None:
        name_use_counts: dict[str, int] = {}
        sha_use_counts: dict[str, int] = {}
        seen_unit_keys: set[str] = set()
        record_ids: set[str] = set()
        for seq, rec_dict in enumerate(raw_records):
            file_name = str(rec_dict.get("file_name") or "")
            page_from = int(rec_dict.get("page_from") or 0)
            page_to = int(rec_dict.get("page_to") or 0)
            rec_file_id = str(rec_dict.get("file_id") or "")
            rec_hash = str(rec_dict.get("file_hash") or "")
            is_kit_summary = bool(rec_dict.get("kit_components") or str(rec_dict.get("case_type") or "") == "Kit")
            rf: dict[str, Any] = {}
            if rec_file_id and rec_file_id in files_by_id:
                rf = files_by_id[rec_file_id]
            elif rec_hash and rec_hash in files_by_sha:
                sha_candidates = files_by_sha[rec_hash]
                occ = sha_use_counts.get(rec_hash, 0)
                if len(sha_candidates) == 1:
                    rf = sha_candidates[0]
                elif page_from <= 1 and not is_kit_summary:
                    rf = sha_candidates[min(occ, len(sha_candidates) - 1)]
                    sha_use_counts[rec_hash] = occ + 1
                else:
                    rf = sha_candidates[min(max(0, occ - 1), len(sha_candidates) - 1)]
            else:
                candidates = files_by_name.get(file_name) or []
                if len(candidates) == 1:
                    rf = candidates[0]
                elif len(candidates) > 1:
                    log.warning(
                        "Ambiguous file_name %r without file_id/file_hash in run %s; attaching to first candidate",
                        file_name,
                        run_id,
                    )
                    rf = candidates[0]
                    name_use_counts[file_name] = name_use_counts.get(file_name, 0) + 1
            file_id = str(rf.get("file_id") or "")
            sha = str(rf.get("sha256") or "")
            if sha:
                seg_key = f"{sha}:{page_from}-{page_to}"
                # A further SDS the agent found in a file is saved as "hash:p3-4".
                if seg_key in extraction_keys or f"{sha}:p{page_from}-{page_to}" in extraction_keys:
                    base_key = seg_key
                elif sha in extraction_keys:
                    base_key = sha
                elif page_from >= 1 and page_to >= page_from:
                    base_key = seg_key
                else:
                    base_key = f"{sha}:row:{seq}"
            else:
                base_key = f"unlisted:{seq}:{file_name}"
            unit_key = base_key if base_key not in seen_unit_keys else f"{base_key}:dup:{seq}"
            seen_unit_keys.add(unit_key)
            flagged = rec_dict.get("review_origins") or []
            record_ids.add(stable_record_id(run_id, unit_key))
            store.upsert_synced_review_record(
                record_id=stable_record_id(run_id, unit_key),
                run_id=run_id,
                user_id=user_id,
                unit_key=unit_key,
                seq=seq,
                file_id=file_id,
                file_name=file_name,
                page_from=page_from,
                page_to=page_to,
                record_json=json.dumps(rec_dict, ensure_ascii=False),
                system_status=str(rec_dict.get("status") or ""),
                flagged_checks_json=json.dumps(flagged, ensure_ascii=False),
                now_iso=now_iso,
            )
        if record_ids:  # an empty output says nothing about which rows are stale
            store.prune_stale_review_records(run_id, user_id, record_ids, now_iso)
    elif extraction_rows:
        for seq, (unit_key, file_name, status_val, record_json_raw) in enumerate(extraction_rows):
            sha = unit_key.split(":", 1)[0]
            rf = file_by_sha.get(sha, {})
            rec_dict = json.loads(record_json_raw)
            page_from = int(rec_dict.get("page_from") or 0)
            page_to = int(rec_dict.get("page_to") or 0)
            flagged = rec_dict.get("review_origins") or []
            store.upsert_synced_review_record(
                record_id=stable_record_id(run_id, unit_key),
                run_id=run_id,
                user_id=user_id,
                unit_key=unit_key,
                seq=int(rf.get("seq") if rf.get("seq") is not None else seq),
                file_id=str(rf.get("file_id") or ""),
                file_name=file_name,
                page_from=page_from,
                page_to=page_to,
                record_json=json.dumps(rec_dict, ensure_ascii=False),
                system_status=status_val,
                flagged_checks_json=json.dumps(flagged, ensure_ascii=False),
                now_iso=now_iso,
            )

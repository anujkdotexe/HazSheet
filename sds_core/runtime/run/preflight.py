"""Preflight pass: read and size every listed file, and find repeats, before the run starts."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ...brain.entry import extract_page_inputs
from ...read.pdf_reader import read_pdf
from ...read.text_fingerprint import text_fingerprint
from ..repeats.identity import page_identity_values
from ..repeats.near_duplicates import find_near_duplicate
from ..repeats.similar_files import find_possible_repeat, word_shingles
from ..store.state import StateStore, compute_file_hash


def _run_preflight(
    file_paths: list[str | Path],
    *,
    finder_result: dict[str, Any] | None = None,
    on_file_read: Callable[[int, int, float], None] | None = None,
) -> tuple[dict[str, Any], dict[int, dict[str, Any]]]:
    """Inspect all listed files before any model call and return (preflight_dict, pdf_cache)."""
    entries: list[dict[str, Any]] = []
    pdf_cache: dict[int, dict[str, Any]] = {}
    seen_names: dict[str, int] = {}
    seen_hashes: dict[str, int] = {}
    seen_texts: dict[str, dict[str, Any]] = {}
    seen_similar: list[tuple[dict[str, Any], set[tuple[str, ...]], dict[str, Any]]] = []

    raw_items: list[dict[str, Any]]
    if finder_result is not None:
        raw_items = list(finder_result.get("results", []))
    else:
        raw_items = [
            {"name": Path(p).name, "status": "found" if Path(p).is_file() else "missing", "path": str(p)}
            for p in file_paths
        ]

    counts = {
        "listed": len(raw_items),
        "found": 0,
        "missing": 0,
        "several": 0,
        "duplicate_name": 0,
        "same_content": 0,
        "near_duplicate": 0,
        "possible_repeat": 0,
        "unreadable": 0,
        "page_limit_exceeded": 0,
        "runnable": 0,
        "text_pages": 0,
        "scan_pages": 0,
        "doubtful_pages": 0,
    }

    for item_num, item in enumerate(raw_items, start=1):
        status = item.get("status")
        name_low = str(item.get("name", "")).strip().lower()
        dup_of = seen_names.get(name_low)
        if dup_of is not None:
            counts["duplicate_name"] += 1
        elif name_low:
            seen_names[name_low] = item_num

        if status == "missing":
            counts["missing"] += 1
            entries.append({"file_number": item_num, "name": item.get("name"), "status": "missing", "duplicate_of": dup_of})
            continue
        if status == "several":
            counts["several"] += 1
            entries.append({"file_number": item_num, "name": item.get("name"), "status": "several", "duplicate_of": dup_of})
            continue

        counts["found"] += 1
        path = Path(item["path"])
        file_hash = compute_file_hash(path)
        same_as = seen_hashes.get(file_hash)
        if same_as is not None:
            counts["same_content"] += 1
        else:
            seen_hashes[file_hash] = item_num

        read_started = time.monotonic()
        pdf_res = read_pdf(path)
        if on_file_read is not None:
            on_file_read(item_num, len(raw_items), time.monotonic() - read_started)
        pdf_cache[item_num] = pdf_res

        if not pdf_res.get("ok"):
            if pdf_res.get("error_type") == "page_limit_exceeded":
                counts["page_limit_exceeded"] += 1
                entries.append(
                    {
                        "file_number": item_num,
                        "name": path.name,
                        "path": str(path),
                        "file_hash": file_hash,
                        "status": "page_limit_exceeded",
                        "error_type": "page_limit_exceeded",
                        "page_count": pdf_res.get("page_count"),
                        "page_limit": pdf_res.get("page_limit"),
                        "error": pdf_res.get("error"),
                        "runnable": False,
                        "duplicate_of": dup_of,
                        "same_content_as": same_as,
                    }
                )
                continue
            counts["unreadable"] += 1
            entries.append(
                {
                    "file_number": item_num,
                    "name": path.name,
                    "path": str(path),
                    "file_hash": file_hash,
                    "status": "unreadable",
                    "error_type": pdf_res.get("error_type"),
                    "duplicate_of": dup_of,
                    "same_content_as": same_as,
                }
            )
            continue

        pages = pdf_res.get("pages", [])
        p_info = extract_page_inputs(pdf_res)
        text_pages = p_info["text_pages"]
        scan_count = sum(1 for p in pages if p.get("type") == "scan")
        doubtful_count = sum(1 for p in pages if p.get("type") == "doubtful")

        counts["text_pages"] += len(text_pages)
        counts["scan_pages"] += scan_count
        counts["doubtful_pages"] += doubtful_count

        is_runnable = bool(pages)  # a scan with no text too: the agent can look at its pages
        if is_runnable:
            counts["runnable"] += 1

        entry = {
            "file_number": item_num,
            "name": path.name,
            "path": str(path),
            "file_hash": file_hash,
            "status": "ok",
            "text_pages": len(text_pages),
            "scan_pages": scan_count,
            "doubtful_pages": doubtful_count,
            "page_types": [
                {"page": int(p.get("page") or 0), "type": str(p.get("type") or "text")}
                for p in pages
            ],
            "runnable": is_runnable,
            "duplicate_of": dup_of,
            "same_content_as": same_as,
        }
        near = (
            find_near_duplicate(entry, None if same_as is not None else text_fingerprint(pages), seen_texts)
            if is_runnable
            else None
        )
        if near is not None:
            counts["near_duplicate"] += 1
            entry["same_content_as"] = near["file_number"]
            entry["near_duplicate"] = True
            entry["near_duplicate_of_hash"] = near["file_hash"]
        elif is_runnable and same_as is None:
            shingles = word_shingles(pages)
            if shingles is not None:
                possible = find_possible_repeat(entry, shingles, page_identity_values(pages), seen_similar)
                if possible is not None:
                    best_entry, sim = possible
                    counts["possible_repeat"] += 1
                    entry["possible_repeat_of_hash"] = best_entry["file_hash"]
                    entry["possible_repeat_of_name"] = (
                        Path(str(best_entry["path"])).name
                        if best_entry.get("path")
                        else str(best_entry.get("name") or "")
                    )
                    entry["possible_repeat_similarity"] = f"{sim:.2f}"
        entries.append(entry)

    return {"counts": counts, "files": entries}, pdf_cache

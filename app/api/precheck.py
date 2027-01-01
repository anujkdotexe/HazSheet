"""Batch pre-check and rough time/cost estimation reusing core pipeline helpers."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from sds_core.eval.cost import load_pricing
from sds_core.io.excel_io import read_input_list
from sds_core.read.file_finder import match_indexed_files
from sds_core.read.pdf_reader import read_pdf
from sds_core.runtime.model import (
    resolve_configured_model_host,
    resolve_configured_model_name,
    resolve_configured_provider_name,
)

from .settings import AppSettings
from .uploads import batch_file_path, batch_list_path


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _estimate_cost(
    *,
    input_tokens: int,
    output_tokens: int,
    model_name: str,
    pricing: dict[str, Any],
) -> dict[str, Any]:
    models_cfg = pricing.get("models") or {}
    rates = models_cfg.get(model_name) if model_name else None
    if not isinstance(rates, dict) or "input_usd_per_1m" not in rates or "output_usd_per_1m" not in rates:
        return {
            "model": model_name or None,
            "currency": str(pricing.get("currency") or "INR"),
            "cost_status": "unknown",
            "cost_usd": "unknown",
            "cost_inr": "unknown",
        }

    in_rate = float(rates["input_usd_per_1m"])
    out_rate = float(rates["output_usd_per_1m"])
    inr_per_usd = float(pricing.get("inr_per_usd") or 85.0)
    meter_correction = float(pricing.get("meter_correction") or 1.0)

    usd = (
        (input_tokens / 1_000_000.0) * in_rate + (output_tokens / 1_000_000.0) * out_rate
    ) * meter_correction
    inr = usd * inr_per_usd
    return {
        "model": model_name,
        "currency": str(pricing.get("currency") or "INR"),
        "cost_status": "estimated",
        "cost_usd": round(usd, 6),
        "cost_inr": round(inr, 4),
    }


def _evaluate_list_matching(
    files: list[dict[str, Any]],
    list_path: Path,
    list_display_name: str,
) -> tuple[dict[str, Any], set[str], set[str], set[str]]:
    list_data = read_input_list(list_path)
    listed_names: list[str] = list(list_data.get("names") or [])
    repeated_names: list[str] = list(list_data.get("repeated_names") or [])
    repeated_lower = {name.lower() for name in repeated_names}

    index: dict[str, list[str]] = {}
    for file_rec in files:
        key = str(file_rec["name"]).lower()
        index.setdefault(key, []).append(str(file_rec["file_id"]))
    for ids in index.values():
        ids.sort()

    results = match_indexed_files(listed_names, index)
    not_found = _dedupe_preserve_order([str(r["name"]) for r in results if r["status"] == "missing"])
    several_seen: set[str] = set()
    multiple_matches: list[dict[str, Any]] = []
    for r in results:
        if r["status"] == "several":
            low = str(r["name"]).lower()
            if low not in several_seen:
                several_seen.add(low)
                multiple_matches.append({"name": str(r["name"]), "match_count": len(r["matches"])})

    matched_file_ids = {str(r["path"]) for r in results if r["status"] == "found" and r["path"]}
    ambiguous_file_ids = {str(fid) for r in results if r["status"] == "several" for fid in r["matches"]}
    skipped_files = [str(f["name"]) for f in files if str(f["file_id"]) not in matched_file_ids]

    summary = {
        "list_file_name": list_display_name,
        "listed_count": len(listed_names),
        "not_found": not_found,
        "multiple_matches": multiple_matches,
        "repeated_names": repeated_names,
        "skipped_files": skipped_files,
    }
    return summary, matched_file_ids, ambiguous_file_ids, repeated_lower


def run_batch_precheck(
    batch: dict[str, Any],
    *,
    settings: AppSettings,
    pricing_path: Path | None = None,
    env_path: Path | None = None,
    model_profile: str | None = None,
    default_budget_usd: float | None = None,
) -> dict[str, Any]:
    """Run fast pre-check and rough time/cost estimate for an upload batch."""
    batch_id = str(batch["batch_id"])
    files: list[dict[str, Any]] = list(batch.get("files") or [])
    list_info = batch.get("list_file")
    list_path = batch_list_path(settings.data_dir, batch_id)
    has_list = list_info is not None and list_path.is_file()

    matched_file_ids: set[str] = set()
    ambiguous_file_ids: set[str] = set()
    repeated_lower: set[str] = set()
    list_summary: dict[str, Any] | None = None
    if has_list:
        list_summary, matched_file_ids, ambiguous_file_ids, repeated_lower = _evaluate_list_matching(
            files, list_path, str(list_info["name"])
        )

    name_counts = Counter(str(f["name"]).lower() for f in files)
    sha_counts = Counter(str(f["sha256"]) for f in files)

    file_reports: list[dict[str, Any]] = []
    total_input_tokens = 0
    total_output_tokens = 0
    total_seconds = 0.0
    files_to_run = 0

    for file_rec in files:
        file_id = str(file_rec["file_id"])
        display_name = str(file_rec["name"])
        pdf_path = batch_file_path(settings.data_dir, batch_id, file_id)
        pdf_res = read_pdf(pdf_path)

        ok = bool(pdf_res.get("ok"))
        err_type = str(pdf_res.get("error_type") or "")
        over_page_limit = not ok and err_type == "page_limit_exceeded"
        password_protected = not ok and err_type == "encrypted"
        damaged = not ok and not over_page_limit and not password_protected

        pages = list(pdf_res.get("pages") or [])
        page_count = int(pdf_res.get("page_count") or 0)
        scan_pages = sum(1 for p in pages if p.get("type") == "scan")
        doubtful_pages = sum(1 for p in pages if p.get("type") == "doubtful")
        text_pages_count = sum(1 for p in pages if p.get("type") == "text")

        dup_name = name_counts[display_name.lower()] > 1
        dup_content = sha_counts[str(file_rec["sha256"])] > 1
        in_list_twice = display_name.lower() in repeated_lower
        listed_twice = dup_name or dup_content or in_list_twice

        if over_page_limit:
            will_run = False
            reason = "over_page_limit"
        elif password_protected:
            will_run = False
            reason = "password_protected"
        elif damaged:
            will_run = False
            reason = "damaged"
        elif has_list and file_id in ambiguous_file_ids:
            will_run = False
            reason = "matches_several_uploaded_files"
        elif has_list and file_id not in matched_file_ids:
            will_run = False
            reason = "not_in_list"
        else:
            will_run = True
            reason = "ok"

        if will_run:
            files_to_run += 1
            unreadable_pages = sum(1 for p in pages if p.get("type") in ("scan", "doubtful"))
            total_input_tokens += settings.estimate_input_tokens_per_file + (
                unreadable_pages * settings.estimate_scan_page_input_tokens
            )
            total_output_tokens += settings.estimate_output_tokens_per_file
            total_seconds += settings.estimate_seconds_per_file + (
                unreadable_pages * settings.estimate_seconds_per_scan_page
            )

        file_reports.append(
            {
                "file_id": file_id,
                "name": display_name,
                "size_bytes": int(file_rec["size_bytes"]),
                "pages": page_count,
                "over_page_limit": over_page_limit,
                "password_protected": password_protected,
                "damaged": damaged,
                "scan_pages": scan_pages,
                "doubtful_pages": doubtful_pages,
                "text_pages": text_pages_count,
                "listed_twice": listed_twice,
                "duplicate_name": dup_name or in_list_twice,
                "duplicate_content": dup_content,
                "will_run": will_run,
                "reason": reason,
            }
        )

    pricing = load_pricing(pricing_path) if pricing_path is not None else load_pricing()
    model_name = resolve_configured_model_name(env_path=env_path, profile=model_profile)
    host = resolve_configured_model_host(env_path=env_path, profile=model_profile)
    is_local = (model_profile or "").strip().lower() == "local" or host.lower() in ("127.0.0.1", "localhost", "::1")
    provider = "" if is_local else resolve_configured_provider_name(env_path=env_path, profile=model_profile)
    cost_info = _estimate_cost(
        input_tokens=total_input_tokens,
        output_tokens=total_output_tokens,
        model_name=model_name,
        pricing=pricing,
    )

    return {
        "batch_id": batch_id,
        "file_count": len(files),
        "files_to_run": files_to_run,
        "files": file_reports,
        "list_summary": list_summary,
        "estimate": {
            "rough": True,
            "note": "Rough estimate only: the agent decides what to read, so tokens, time and cost vary by file.",
            "files_to_run": files_to_run,
            "estimated_input_tokens": total_input_tokens,
            "estimated_output_tokens": total_output_tokens,
            "estimated_seconds": round(total_seconds, 1),
            **cost_info,
            "host": host,
            "provider": provider,
            "is_local": is_local,
        },
        "default_budget_usd": default_budget_usd,
    }

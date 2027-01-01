"""Start of a run: model readiness checks, preflight, and the list of units the run will go through."""

from __future__ import annotations

import json
from typing import Any

from ...agents.permissions import AGENT_PERMISSIONS
from ...brain.tools import action_schema
from ..models.hosted_transient import attach_transient_retry_trace
from .context import RunContext
from .preflight import _run_preflight

_PREFLIGHT_COUNT_KEYS = (
    "listed",
    "found",
    "missing",
    "several",
    "duplicate_name",
    "same_content",
    "near_duplicate",
    "possible_repeat",
    "unreadable",
    "page_limit_exceeded",
    "runnable",
    "text_pages",
    "scan_pages",
    "doubtful_pages",
)


def _run_model_ready_check(ctx: RunContext, *, hosted: bool) -> None:
    """Run model.check_ready() before preflight and trace/emit the outcome."""
    model = ctx.model
    check_fn = getattr(model, "check_ready", None)
    is_hosted = bool(getattr(model, "is_hosted", False))
    if is_hosted != hosted or not callable(check_fn):
        return
    if hosted:
        attach_transient_retry_trace(model, ctx.tracer, run_id=ctx.run_id, file_hash="preflight", sds_pages="")
    try:
        if hosted:
            check_fn(response_schema=action_schema(AGENT_PERMISSIONS["brain"]))
        else:
            check_fn()
        if ctx.tracer is not None:
            extra_kw: dict[str, Any] = (
                {"arguments_summary": json.dumps({"reply_format_mode": getattr(model, "reply_format_mode", "json_schema")})}
                if hosted
                else {}
            )
            ctx.tracer.log(
                run_id=ctx.run_id,
                file_hash="preflight",
                step="model_check",
                model=model.model_name,
                outcome="ok",
                **extra_kw,
            )
    except Exception as exc:
        err_name = type(exc).__name__
        if ctx.tracer is not None:
            ctx.tracer.log(
                run_id=ctx.run_id,
                file_hash="preflight",
                step="model_check",
                model=model.model_name,
                outcome="failed",
                error=err_name,
            )
        ctx.emit(f"Preflight model check failed: {exc}")
        raise RuntimeError(f"Model check failed: {exc}") from exc


def _check_hosted_model(ctx: RunContext) -> None:
    """For hosted models, check_ready() fills context size, tpm limit and schema support before preflight."""
    _run_model_ready_check(ctx, hosted=True)


def _check_local_model(ctx: RunContext) -> None:
    """Check model readiness once before any document call (non-hosted models)."""
    _run_model_ready_check(ctx, hosted=False)


def _emit_preflight_progress(ctx: RunContext) -> None:
    pf_counts = ctx.pf_counts
    model = ctx.model
    ctx.emit("Preflight: " + " ".join(f"{k}={pf_counts[k]}" for k in _PREFLIGHT_COUNT_KEYS))
    if getattr(model, "is_hosted", False):
        ctx.emit(
            f"Preflight hosted notice: pages of {pf_counts['runnable']} file(s) the agent asks for will be sent "
            f"to hosted service ({model.model_name}, reply_format_mode={ctx.reply_format_mode}).",
        )


# What preflight learnt by comparing a file with the run's other files; a re-run of one file cannot see them.
_ACROSS_FILES_KEYS = (
    "duplicate_of",
    "same_content_as",
    "near_duplicate",
    "near_duplicate_of_hash",
    "possible_repeat_of_hash",
    "possible_repeat_of_name",
    "possible_repeat_similarity",
)


def _take_listed_marks(ctx: RunContext, preflight: dict[str, Any]) -> None:
    """For a re-run of one file, give its entry what the run's preflight learnt by comparing it with other files."""
    path = ctx.run_dir / "preflight.json" if ctx.run_dir is not None else None
    if path is None or not path.is_file():
        return
    ctx.listed_files = json.loads(path.read_text(encoding="utf-8")).get("files") or []
    old = next((e for e in ctx.listed_files if int(e["file_number"]) == ctx.listed_number), {})
    for entry in preflight["files"]:
        entry.update({k: old[k] for k in _ACROSS_FILES_KEYS if k in old})


def _save_preflight(ctx: RunContext) -> None:
    """Write preflight.json; a re-run of one file replaces only that file's entry in the run's list."""
    assert ctx.run_dir is not None
    path = ctx.run_dir / "preflight.json"
    saved = ctx.preflight
    if ctx.listed_number is not None and path.is_file():
        saved = json.loads(path.read_text(encoding="utf-8"))
        files = {int(e["file_number"]): e for e in saved.get("files") or []}
        for entry in ctx.preflight["files"]:
            files[ctx.listed_number] = entry
        saved["files"] = [files[number] for number in sorted(files)]
    path.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")


def run_preflight_phase(ctx: RunContext) -> None:
    """Check the model, run preflight, save preflight.json, report it and stop when nothing can run."""
    model = ctx.model
    _check_hosted_model(ctx)
    preflight, pdf_cache = _run_preflight(
        ctx.file_paths,
        finder_result=ctx.finder_result,
        on_file_read=lambda n, total, seconds: ctx.emit(f"Preflight read file {n}/{total} in {seconds:.1f}s"),
    )
    if ctx.listed_number is not None:  # one file, numbered as in the run it belongs to
        for entry in preflight["files"]:
            entry["file_number"] = ctx.listed_number
        pdf_cache = dict.fromkeys([ctx.listed_number], next(iter(pdf_cache.values()))) if pdf_cache else {}
        _take_listed_marks(ctx, preflight)
    ctx.preflight = preflight
    ctx.pdf_cache = pdf_cache
    ctx.reply_format_mode = str(getattr(model, "reply_format_mode", "json_schema"))
    pf_counts = preflight["counts"]
    pf_counts["is_hosted"] = bool(getattr(model, "is_hosted", False))
    pf_counts["supports_json_schema"] = getattr(model, "supports_json_schema", None)
    pf_counts["reply_format_mode"] = ctx.reply_format_mode
    pf_counts["tpm_limit"] = getattr(model, "tpm_limit", None)
    ctx.pf_counts = pf_counts
    if ctx.run_dir is not None:
        _save_preflight(ctx)

    _emit_preflight_progress(ctx)
    _check_local_model(ctx)

    if pf_counts["runnable"] == 0 and pf_counts.get("page_limit_exceeded", 0) == 0 and ctx.raise_if_none_runnable:
        ctx.emit("Preflight: no runnable files to process.")
        raise RuntimeError("No runnable files after preflight.")
    ctx.total_listed = pf_counts["listed"]


def build_execution_entries(ctx: RunContext) -> list[dict[str, Any]]:
    """The units the run goes through, one per listed file. The agent finds the SDS and kit parts in each itself."""
    execution_entries: list[dict[str, Any]] = []
    for pf_item in ctx.preflight["files"]:
        if pf_item.get("status") != "ok" or pf_item.get("page_limit_exceeded"):
            execution_entries.append(pf_item)
            continue
        state_key = str(pf_item.get("file_hash") or "")
        # A listing with the same bytes as an earlier one saves its own result, so a resumed run never pays twice.
        if pf_item.get("same_content_as") is not None and not pf_item.get("near_duplicate"):
            state_key += f":copy{pf_item['file_number']}"
        execution_entries.append(dict(pf_item, _state_key=state_key))
    return execution_entries

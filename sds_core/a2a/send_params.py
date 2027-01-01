"""Validation of A2A SendMessage params and the permission boundaries (file names, modes, allowed keys)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..runtime.spend.budget import validate_budget_usd
from .rpc_errors import ERR_INVALID_PARAMS, A2ARpcError

# extractor_mode, checker_mode and no_cap are accepted and ignored, so callers written earlier still work.
_ALLOWED_DATA_KEYS = frozenset({"files", "extractor_mode", "checker_mode", "budget_usd", "confirm", "no_cap"})
_ALLOWED_PART_KEYS = frozenset({"text", "raw", "url", "data", "metadata", "filename", "mediaType"})


def _resolve_safe_input_files(names: Any, input_dir: Path, max_files: int) -> list[Path]:
    """Resolve plain PDF file names inside input_dir only; refuse paths, escapes, non-PDFs and too many files."""
    if not isinstance(names, list) or not names:
        raise A2ARpcError(ERR_INVALID_PARAMS, "data.files must be a non-empty list of PDF file names")
    if len(names) > max_files:
        raise A2ARpcError(
            ERR_INVALID_PARAMS,
            f"Too many files requested ({len(names)} > max_files_per_request={max_files})",
        )
    base_dir = input_dir.resolve()
    resolved_paths: list[Path] = []
    for raw_name in names:
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise A2ARpcError(ERR_INVALID_PARAMS, "Each entry in data.files must be a non-empty string")
        name = raw_name.strip()
        if "/" in name or "\\" in name or ".." in name or Path(name).is_absolute():
            raise A2ARpcError(ERR_INVALID_PARAMS, f"Path traversal or path separator not allowed: {name!r}")
        resolved = (input_dir / name).resolve()
        if resolved.parent != base_dir:
            raise A2ARpcError(ERR_INVALID_PARAMS, f"Symlink or directory escape rejected: {name!r}")
        if not resolved.is_file() or resolved.suffix.lower() != ".pdf":
            raise A2ARpcError(ERR_INVALID_PARAMS, f"File not found or not a PDF: {name!r}")
        resolved_paths.append(resolved)
    return resolved_paths


def _message_parts(params: Any) -> tuple[dict[str, Any], list[Any]]:
    """Return the message object and its parts after checking the envelope (params, message, role, parts)."""
    if not isinstance(params, dict):
        raise A2ARpcError(ERR_INVALID_PARAMS, "params must be a JSON object")
    msg = params.get("message")
    if not isinstance(msg, dict):
        raise A2ARpcError(ERR_INVALID_PARAMS, "params.message must be a JSON object")
    if msg.get("role") != "ROLE_USER":
        raise A2ARpcError(ERR_INVALID_PARAMS, "message.role must be 'ROLE_USER'")
    parts = msg.get("parts")
    if not isinstance(parts, list) or not parts:
        raise A2ARpcError(ERR_INVALID_PARAMS, "message.parts must be a non-empty list")
    return msg, parts


def _check_part(part: Any) -> None:
    """Refuse a Part that is not an object, carries 'kind', unknown fields, or not exactly one content field."""
    if not isinstance(part, dict):
        raise A2ARpcError(ERR_INVALID_PARAMS, "Each part must be a JSON object")
    if "kind" in part:
        raise A2ARpcError(ERR_INVALID_PARAMS, "A2A 1.0.0 Part objects must not include 'kind'")
    unknown_part_keys = set(part.keys()) - _ALLOWED_PART_KEYS
    if unknown_part_keys:
        raise A2ARpcError(ERR_INVALID_PARAMS, f"Unsupported Part fields: {sorted(unknown_part_keys)}")
    oneof_present = [k for k in ("text", "raw", "url", "data") if k in part and part[k] is not None]
    if len(oneof_present) != 1:
        raise A2ARpcError(ERR_INVALID_PARAMS, "Each Part must contain exactly one of text, raw, url, or data")


def _find_data_payload(parts: list[Any]) -> dict[str, Any]:
    """Check every part and return the (last) data object; refuse when there is none or it has extra keys."""
    data_payload: dict[str, Any] | None = None
    for part in parts:
        _check_part(part)
        if "data" in part and isinstance(part["data"], dict):
            data_payload = part["data"]
    if data_payload is None:
        raise A2ARpcError(ERR_INVALID_PARAMS, "message.parts must include a data part object")
    disallowed_keys = set(data_payload.keys()) - _ALLOWED_DATA_KEYS
    if disallowed_keys:
        raise A2ARpcError(
            ERR_INVALID_PARAMS,
            f"Unsupported parameters in request data: {sorted(disallowed_keys)}",
        )
    return data_payload


def _read_options(data_payload: dict[str, Any]) -> tuple[float | None, bool]:
    """Validate optional budget_usd and confirm flags from request data."""
    raw_budget = data_payload.get("budget_usd")
    try:
        budget_usd = validate_budget_usd(raw_budget)
    except (ValueError, TypeError) as exc:
        raise A2ARpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    raw_confirm = data_payload.get("confirm", False)
    if not isinstance(raw_confirm, bool):
        raise A2ARpcError(ERR_INVALID_PARAMS, "data.confirm must be a boolean")
    return budget_usd, raw_confirm


def parse_send_message_request(
    params: Any,
    *,
    input_dir: Path,
    max_files: int,
) -> tuple[list[Path], str | None, dict[str, Any], float | None, bool]:
    """Validate A2A v1.0.0 SendMessage params and return files, contextId, message, budget, confirm."""
    msg, parts = _message_parts(params)
    data_payload = _find_data_payload(parts)
    budget_usd, confirm = _read_options(data_payload)
    resolved_paths = _resolve_safe_input_files(data_payload.get("files"), input_dir, max_files)
    context_id = msg.get("contextId")
    if context_id is not None and not isinstance(context_id, str):
        raise A2ARpcError(ERR_INVALID_PARAMS, "message.contextId must be a string")
    return resolved_paths, context_id, msg, budget_usd, confirm


def validate_send_message_params(
    params: Any,
    *,
    input_dir: Path,
    max_files: int,
) -> tuple[list[Path], str | None, dict[str, Any]]:
    """Validate A2A v1.0.0 SendMessage params and enforce permission boundaries."""
    resolved_paths, context_id, msg, _budget, _confirm = parse_send_message_request(
        params,
        input_dir=input_dir,
        max_files=max_files,
    )
    return resolved_paths, context_id, msg

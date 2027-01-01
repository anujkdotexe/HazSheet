"""Shared cache, path defaults, and JSON helpers for reference loaders."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger("sds_core.reference")
DEFAULT_REFERENCE_DIR = Path(__file__).resolve().parents[2] / "reference"
_REPO_ROOT = Path(__file__).resolve().parents[2]

_CACHE: dict[tuple[str, str, str], tuple[int, Any]] = {}


def _read_json_file(ref_dir: Path, filename: str) -> tuple[int, dict[str, Any]]:
    path = ref_dir / filename
    if not path.is_file():
        raise FileNotFoundError(f"Missing reference file: {path}")
    mtime_ns = path.stat().st_mtime_ns
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Malformed reference file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise TypeError(f"Reference file {path} must contain a JSON object")
    return mtime_ns, data


def _require_non_empty_str_list(raw: Any, label: str, path: Path) -> tuple[str, ...]:
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{label} in {path} must be a non-empty list of strings")
    items: list[str] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{label}[{idx}] in {path} must be a non-empty string")
        items.append(item)
    return tuple(items)


def _compile_word_boundary_union(patterns: tuple[str, ...], path: Path, label: str) -> re.Pattern[str]:
    joined = "|".join(patterns)
    try:
        return re.compile(rf"\b(?:{joined})\b", re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"Invalid regex in {label} of {path}: {exc}") from exc


def _load_cached(ref_dir: Path, filename: str, parser: Any, *, cache_tag: str = "") -> Any:
    path = ref_dir / filename
    if not path.is_file():
        raise FileNotFoundError(f"Missing reference file: {path}")
    mtime_ns = path.stat().st_mtime_ns
    cache_key = (str(ref_dir), filename, cache_tag)
    cached = _CACHE.get(cache_key)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    _, data = _read_json_file(ref_dir, filename)
    parsed = parser(data, path)
    _CACHE[cache_key] = (mtime_ns, parsed)
    return parsed

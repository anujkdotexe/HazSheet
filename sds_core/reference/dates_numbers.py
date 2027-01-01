"""Date, number label, and alias reference loaders."""

from __future__ import annotations

import re
from pathlib import Path

from .base import (
    _CACHE,
    DEFAULT_REFERENCE_DIR,
    _compile_word_boundary_union,
    _read_json_file,
    _require_non_empty_str_list,
)


def load_date_label_tiers(
    ref_dir: Path = DEFAULT_REFERENCE_DIR,
) -> tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str], re.Pattern[str], tuple[str, ...]]:
    path = ref_dir / "date_labels.json"
    if not path.is_file():
        raise FileNotFoundError(f"Missing reference file: {path}")
    mtime_ns = path.stat().st_mtime_ns
    cache_key = (str(ref_dir), "date_labels.json:tiers")
    cached = _CACHE.get(cache_key)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    _, data = _read_json_file(ref_dir, "date_labels.json")
    rev = _compile_word_boundary_union(
        _require_non_empty_str_list(data.get("revision_patterns"), "revision_patterns", path), path, "revision_patterns"
    )
    iss = _compile_word_boundary_union(
        _require_non_empty_str_list(data.get("issue_creation_patterns"), "issue_creation_patterns", path), path, "issue_creation_patterns"
    )
    sup = _compile_word_boundary_union(
        _require_non_empty_str_list(data.get("supersedes_patterns"), "supersedes_patterns", path), path, "supersedes_patterns"
    )
    prt = _compile_word_boundary_union(
        _require_non_empty_str_list(data.get("print_patterns"), "print_patterns", path), path, "print_patterns"
    )
    my_fmts = _require_non_empty_str_list(data.get("month_year_formats"), "month_year_formats", path)
    parsed = (rev, iss, sup, prt, my_fmts)
    _CACHE[cache_key] = (mtime_ns, parsed)
    return parsed



def load_reviewed_date_pattern(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> re.Pattern[str]:
    """Load compiled word-boundary pattern matching 'Reviewed on' / 'Review date' labels."""
    path = ref_dir / "date_labels.json"
    if not path.is_file():
        raise FileNotFoundError(f"Missing reference file: {path}")
    mtime_ns = path.stat().st_mtime_ns
    cache_key = (str(ref_dir), "date_labels.json:reviewed")
    cached = _CACHE.get(cache_key)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    _, data = _read_json_file(ref_dir, "date_labels.json")
    pats = _require_non_empty_str_list(data.get("reviewed_patterns"), "reviewed_patterns", path)
    compiled = _compile_word_boundary_union(pats, path, "reviewed_patterns")
    _CACHE[cache_key] = (mtime_ns, compiled)
    return compiled

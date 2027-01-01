"""Load and validate reference word lists and patterns from reference/."""

from __future__ import annotations

from pathlib import Path

from .base import (  # noqa: F401
    _CACHE,
    _REPO_ROOT,
    DEFAULT_REFERENCE_DIR,
    _compile_word_boundary_union,
    _load_cached,
    _read_json_file,
    _require_non_empty_str_list,
    logger,
)
from .dates_numbers import (  # noqa: F401
    load_date_label_tiers,
    load_reviewed_date_pattern,
)
from .jurisdiction import (  # noqa: F401
    AbbreviationLists,
    LanguageDetectorSettings,
    _clean_cell_text,
    _fold_ascii,
    _resolve_abbreviation_list_path,
    load_abbreviation_lists,
    load_canonical_jurisdictions,
    load_country_codes,
    load_language_detector_settings,
)
from .pages_doc import (  # noqa: F401
    UnpunctuatedHeadings,
    _compile_pattern_list,
    _final_stop_patterns,
    load_column_ignored_lines,
    load_excel_input_headers,
    load_identity_signals,
    load_page_headings,
    load_unpunctuated_headings,
)
from .runtime import (  # noqa: F401
    load_agent_settings,
    load_case_memory_settings,
    load_forbidden_patterns,
    load_hosted_timeout_settings,
    load_max_pages_per_file,
    load_model_settings,
    load_supported_languages,
    load_text_similarity_settings,
    load_transient_retry_settings,
)


def _parse_generic_labels(data: dict[str, object], path: Path) -> frozenset[str]:
    labels = _require_non_empty_str_list(data.get("labels"), "labels", path)
    return frozenset(x.strip().lower() for x in labels)


def load_generic_labels(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> frozenset[str]:
    """Load generic non-identifying labels ignored during share-export leak checks."""
    return _load_cached(ref_dir, "generic_labels.json", _parse_generic_labels)

"""Part A: pin every top-level name, _CACHE, and DEFAULT_REFERENCE_DIR on sds_core.reference."""

from __future__ import annotations

import unittest
from pathlib import Path

import sds_core.reference as ref

EXPECTED_REFERENCE_NAMES: tuple[str, ...] = (
    "logger",
    "DEFAULT_REFERENCE_DIR",
    "_REPO_ROOT",
    "_CACHE",
    "_read_json_file",
    "_require_non_empty_str_list",
    "_compile_word_boundary_union",
    "_load_cached",
    "LanguageDetectorSettings",
    "load_language_detector_settings",
    "load_canonical_jurisdictions",
    "AbbreviationLists",
    "_fold_ascii",
    "_clean_cell_text",
    "_resolve_abbreviation_list_path",
    "load_abbreviation_lists",
    "load_country_codes",
    "load_date_label_tiers",
    "load_reviewed_date_pattern",
    "load_column_ignored_lines",
    "load_excel_input_headers",
    "_compile_pattern_list",
    "load_page_headings",
    "load_identity_signals",
    "UnpunctuatedHeadings",
    "_final_stop_patterns",
    "load_unpunctuated_headings",
    "load_model_settings",
    "load_agent_settings",
    "load_max_pages_per_file",
    "load_supported_languages",
    "load_hosted_timeout_settings",
    "load_transient_retry_settings",
    "load_forbidden_patterns",
    "load_text_similarity_settings",
    "load_case_memory_settings",
)


class TestReferenceSurface(unittest.TestCase):
    """Pin the public and internal surface of sds_core.reference."""

    def test_every_defined_name_is_importable(self) -> None:
        missing = [name for name in EXPECTED_REFERENCE_NAMES if not hasattr(ref, name)]
        self.assertEqual(missing, [])

    def test_default_reference_dir_points_at_repo_reference_folder(self) -> None:
        expected = Path(__file__).resolve().parent.parent / "reference"
        self.assertEqual(ref.DEFAULT_REFERENCE_DIR, expected)
        self.assertTrue(ref.DEFAULT_REFERENCE_DIR.is_dir())

    def test_shared_cache_clear_clears_loader_cache(self) -> None:
        ref._CACHE.clear()
        self.assertEqual(len(ref._CACHE), 0)
        ref.load_model_settings()
        self.assertGreater(len(ref._CACHE), 0)
        ref._CACHE.clear()
        self.assertEqual(len(ref._CACHE), 0)


if __name__ == "__main__":
    unittest.main()

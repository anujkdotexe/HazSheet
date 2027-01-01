"""Numbered all-capitals headings that end in a full stop ("1. IDENTIFICATION OF THE SUBSTANCE.")."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from sds_core.reference import (
    DEFAULT_REFERENCE_DIR,
    load_unpunctuated_headings,
)

# Made-up wording; every title starts with its own section's vocabulary. Four have no final full stop.


class ReferenceTests(unittest.TestCase):
    """The settings sit in reference/boundary_signals.json and are validated like the other reference keys."""

    def _copy_with(self, edit: Any) -> Path:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        shutil.copy(DEFAULT_REFERENCE_DIR / "boundary_signals.json", root / "boundary_signals.json")
        data = json.loads((root / "boundary_signals.json").read_text(encoding="utf-8"))
        edit(data)
        (root / "boundary_signals.json").write_text(json.dumps(data), encoding="utf-8")
        return root

    def test_one_final_stop_pattern_per_section_comes_from_the_section_titles(self) -> None:
        settings = load_unpunctuated_headings()
        self.assertEqual([n for n, _p in settings.final_stop_patterns], list(range(1, 17)))

    def test_a_changed_title_word_changes_what_the_final_stop_form_accepts(self) -> None:
        root = self._copy_with(lambda d: d["whole_sds_page"]["section_titles"].update({"12": "umwelt"}))
        patterns = dict(load_unpunctuated_headings(root).final_stop_patterns)
        self.assertIsNotNone(patterns[12].search("12. UMWELT INFORMATION."))
        self.assertIsNone(patterns[12].search("12. ECOLOGICAL INFORMATION."))

    def test_a_bad_reference_file_is_refused(self) -> None:
        def no_block(data: dict[str, Any]) -> None:
            del data["numbered_caps_final_stop_heading"]

        def zero_limit(data: dict[str, Any]) -> None:
            data["numbered_caps_final_stop_heading"]["max_title_chars"] = 0

        def bad_chars(data: dict[str, Any]) -> None:
            data["numbered_caps_final_stop_heading"]["title_chars"] = "Z-A"

        def empty_chars(data: dict[str, Any]) -> None:
            data["numbered_caps_final_stop_heading"]["title_chars"] = ""

        for label, edit in (("no block", no_block), ("zero limit", zero_limit), ("bad regex", bad_chars), ("empty", empty_chars)):
            with self.subTest(label), self.assertRaises((ValueError, TypeError)):
                load_unpunctuated_headings(self._copy_with(edit))


if __name__ == "__main__":
    unittest.main()

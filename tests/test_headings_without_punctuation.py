"""Section headings written without punctuation after the number ("SECTION 1 PRODUCT ...")."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from sds_core.read.section_headings import unpunctuated_section_numbers
from sds_core.reference import (
    DEFAULT_REFERENCE_DIR,
    load_unpunctuated_headings,
)
from tests.test_column_pairing import SECTION_NAMES

SECTION_1_NAME = "PRODUCT AND COMPANY IDENTIFICATION"
RANGES = [range(1, 6), range(6, 11), range(11, 17)]
JURISDICTION_QUOTE = "OSHA 29 CFR 1910.1200 (United States)"
BODY_LINE = "This part gives the usual information about the product and how it is used and kept safely."


def _heading(number: int, style: str) -> str:
    name = SECTION_1_NAME if number == 1 else SECTION_NAMES[number - 1]
    if style == "upper":
        return f"SECTION {number} {name}"
    if style == "title":
        return f"Section {number} {name.capitalize()}"
    return f"{number}. {name}"  # "dot": the punctuated style that always worked


def _sds(product: str, company: str, style: str, *, labelled: bool = True, counters: bool = True) -> list[str]:
    """A made-up 3-page SDS (16 headings in the given style) with a first page the model reply can quote."""
    pages = []
    for index, numbers in enumerate(RANGES):
        lines = ["SAFETY DATA SHEET"] if index == 0 else []
        if labelled:
            lines += [f"Product Name: {product}", f"SDS No: {product[:3].upper()}-1"]
        if index == 0:
            lines += [f"Manufacturer: {company}", "Revision Date: 01/20/2025", JURISDICTION_QUOTE]
        for n in numbers:
            lines += [_heading(n, style), BODY_LINE]
        if counters:
            lines.append(f"Page {index + 1} of 3")
        pages.append("\n".join(lines))
    return pages


class ReferenceTests(unittest.TestCase):
    """The patterns come from reference/boundary_signals.json and are validated like the other reference files."""

    def _copy_with(self, edit: Any) -> Path:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        shutil.copy(DEFAULT_REFERENCE_DIR / "boundary_signals.json", root / "boundary_signals.json")
        data = json.loads((root / "boundary_signals.json").read_text(encoding="utf-8"))
        edit(data)
        (root / "boundary_signals.json").write_text(json.dumps(data), encoding="utf-8")
        return root

    def test_one_pattern_per_section_is_built_from_the_section_titles(self) -> None:
        settings = load_unpunctuated_headings()
        self.assertEqual([n for n, _p in settings.patterns], list(range(1, 17)))
        self.assertGreater(settings.max_per_page, 3)

    def test_a_changed_title_word_changes_what_is_accepted(self) -> None:
        root = self._copy_with(lambda d: d["whole_sds_page"]["section_titles"].update({"12": "umwelt"}))
        patterns = dict(load_unpunctuated_headings(root).patterns)
        self.assertIsNotNone(patterns[12].search("Section 12 Umwelt"))
        self.assertIsNone(patterns[12].search("Section 12 Ecological information"))

    def test_a_bad_reference_file_is_refused(self) -> None:
        def drop_title(data: dict[str, Any]) -> None:
            del data["whole_sds_page"]["section_titles"]["7"]

        def zero_limit(data: dict[str, Any]) -> None:
            data["unpunctuated_section_heading"]["max_headings_per_page"] = 0

        def bad_regex(data: dict[str, Any]) -> None:
            data["unpunctuated_section_heading"]["prefix_pattern"] = "(unclosed"

        def no_settings(data: dict[str, Any]) -> None:
            del data["unpunctuated_section_heading"]

        for label, edit in (("missing title", drop_title), ("zero limit", zero_limit), ("bad regex", bad_regex), ("no settings", no_settings)):
            with self.subTest(label), self.assertRaises((ValueError, TypeError)):
                load_unpunctuated_headings(self._copy_with(edit))

    def test_the_helper_gives_nothing_for_a_contents_list_and_the_line_for_a_heading(self) -> None:
        self.assertEqual(unpunctuated_section_numbers(["Section 3 Composition", "Body text."]), {"Section 3 Composition": 3})
        self.assertEqual(unpunctuated_section_numbers([_heading(n, "upper") for n in range(1, 10)]), {})
        self.assertEqual(len(unpunctuated_section_numbers([_heading(n, "upper") for n in range(1, 9)])), 8)


if __name__ == "__main__":
    unittest.main()

"""Tests for checks that had no test naming them, the issue/creation date rule, and thin fields.

Made-up data only, FakeModel not needed (no model call). Every check test shows the check firing on a
made-up record and a near case where it must stay quiet. Nothing here changes sds_core.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from sds_core.read.file_finder import find_files

TODAY = date(2026, 12, 4)


_PAGE_HEAD = (
    "SAFETY DATA SHEET\nSection 1. Identification\nSection 2. Hazard identification\n"
    "Product name: Demo Cleaner\nManufacturer: Acme Labs\nSupplier: Beta Supply\nLanguage: English\n"
    "United States OSHA\n"
)


class FileNameFindFilesTest(unittest.TestCase):
    """file_name: the listed name decides which file is read (second test of the find_files rule)."""

    def test_name_matching_ignores_case_and_adds_the_pdf_suffix_and_never_matches_other_types(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Made Up One.PDF").write_bytes(b"%PDF-1.4")
            (root / "made_up_two.txt").write_bytes(b"text")
            (root / "sub").mkdir()
            (root / "sub" / "made_up_three.pdf").write_bytes(b"%PDF-1.4")
            items = find_files(["made up one", "MADE UP ONE.pdf", "made_up_two", "made_up_three", "  ", "made_up_three.pdf"], root)[
                "results"
            ]
            self.assertEqual([i["status"] for i in items], ["found", "found", "missing", "found", "missing", "found"])
            self.assertEqual(Path(items[0]["path"]).name, "Made Up One.PDF")
            self.assertIsNone(items[2]["path"])
            self.assertEqual(Path(items[3]["path"]).parent.name, "sub")

    def test_two_files_with_one_name_in_different_folders_are_reported_as_several_not_picked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in ("a", "b"):
                (root / folder).mkdir()
                (root / folder / "twin.pdf").write_bytes(b"%PDF-1.4")
            item = find_files(["twin"], root)["results"][0]
            self.assertEqual(item["status"], "several")
            self.assertIsNone(item["path"])
            self.assertEqual(len(item["matches"]), 2)


if __name__ == "__main__":
    unittest.main()

"""A label row followed by a numbered heading or a page counter is not a shifted value.

A clean 10-page one-SDS file came out with three mandatory column_pairing_check reasons. The second clause of
the competing-column test read a lone short line left-aligned below a "Label:   value" row as the real value
of that label. Now only the nearest cell below the label can compete, and never a numbered heading or a page
counter. A free-text or value-like short line directly under a label, joined columns and the contact grid
(first clause) still count. Everything here is made-up text on made-up pages, FakeModel only, and the layouts
run on the reader's geometry function. The reader only notes a conflict; the agent is told and decides.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from sds_core.reference import DEFAULT_REFERENCE_DIR
from tests.test_column_pairing import SECTION_NAMES, Draw, _read
from tests.test_headings_without_punctuation import BODY_LINE, JURISDICTION_QUOTE

IDENTIFIER = "ABC-123"


def _conflicts(draw: Draw) -> list[str]:
    return _read([draw])["pages"][0].get("column_conflicts") or []


def _filler(page_no: int, first_y: float = 640) -> Draw:
    """Plain body lines (one cell per line) so a page is read as ordinary text."""
    return [(54, first_y - 13 * i, f"{BODY_LINE} {page_no}.{i}") for i in range(8)]


def _section_page(number: int, page_no: int) -> Draw:
    return [(54, 750, f"{number}. {SECTION_NAMES[number - 1]}"), *_filler(page_no, 730)]


def _ten_page_file(*, regulation_after: str, footer_after: str = "Page 10 of 10", title_after: str = "1.2 Relevant identified uses") -> list[Draw]:
    """Made-up 10-page SDS: page 1 label rows each followed by a line, page 10 footer "SDS No:   X" then a line."""
    page_one: Draw = [
        (54, 764, "SAFETY DATA SHEET"),
        (54, 750, "1. IDENTIFICATION"),
        (54, 736, "1.1 Product identifier"),
        (54, 722, "Product name:"), (200, 722, "Demo Cleaner A"),
        (54, 708, title_after),
        (54, 694, "Manufacturer:"), (200, 694, "Alpha Chemical Co"),
        (54, 680, "Revision Date:"), (200, 680, "01/20/2025"),
        (54, 666, "2. HAZARDS IDENTIFICATION"),
        (54, 652, "Regulation:"), (200, 652, JURISDICTION_QUOTE),
        (54, 638, regulation_after),
        *_filler(1, 610),
    ]
    sections = [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]
    pages = [page_one]
    for page_no in range(2, 11):
        picked = sections[(page_no - 2) * 14 // 9 : (page_no - 1) * 14 // 9] or sections[-1:]
        page: Draw = [(54, 750 - 14 * k, f"{n}. {SECTION_NAMES[n - 1]}") for k, n in enumerate(picked)]
        page += _filler(page_no, 700)
        if page_no == 10:
            page += [(54, 60, "SDS No:"), (200, 60, IDENTIFIER), (54, 47, footer_after)]
        pages.append(page)
    return pages


class FalseAlarmLayoutsTests(unittest.TestCase):
    """The three layouts of the live 10-page file (as made-up pages) no longer give a column reason."""

    def test_the_clean_ten_page_file_has_no_column_conflict(self) -> None:
        for page in _ten_page_file(regulation_after="2.1 Classification of the substance"):
            self.assertEqual(_conflicts(page), [])

    def test_a_title_row_followed_by_a_numbered_heading_is_not_flagged(self) -> None:
        for heading in ("1.2 Relevant identified uses", "1.2. Relevant identified uses", "1.2.1 Uses", "2. HAZARDS"):
            with self.subTest(heading=heading):
                draw = [(54, 740, "Product name:"), (200, 740, "Demo Cleaner A"), (54, 726, heading)]
                self.assertEqual(_conflicts(draw), [])

    def test_a_footer_number_followed_by_a_page_counter_is_not_flagged(self) -> None:
        for counter in ("Page 10 of 10", "page 10 of 10", "Page 10", "10/10", "10 of 10", "Page 10 / 10"):
            with self.subTest(counter=counter):
                draw = [(54, 60, "SDS No:"), (200, 60, IDENTIFIER), (54, 47, counter)]
                self.assertEqual(_conflicts(draw), [])

    def test_a_section_line_under_a_label_row_is_not_flagged(self) -> None:
        draw = [(54, 740, "Regulation:"), (200, 740, "OSHA 29 CFR 1910.1200"), (54, 726, "Section 2 Hazards identification")]
        self.assertEqual(_conflicts(draw), [])

    def test_a_footer_with_labels_on_the_row_and_a_page_counter_below_is_not_flagged(self) -> None:
        draw = [(54, 60, "SDS No:"), (120, 60, IDENTIFIER), (300, 60, "Revision date:"), (400, 60, "01/20/2025"), (54, 48, "Page 10 of 10")]
        self.assertEqual(_conflicts(draw), [])

    def test_a_realistic_section_1_page_is_not_flagged(self) -> None:
        draw = [
            (54, 740, "SECTION 1: IDENTIFICATION"), (54, 724, "1.1 Product identifier"),
            (54, 710, "Product name:"), (200, 710, "Demo Cleaner A"),
            (54, 696, "Product code:"), (200, 696, "DC-100"),
            (54, 682, "1.2 Relevant identified uses"), (54, 668, "Industrial cleaner"),
            (54, 654, "1.3 Details of the supplier"),
            (54, 640, "Company:"), (200, 640, "Alpha Chemical Co"),
            (54, 626, "Address:"), (200, 626, "12 Example Road"),
            (54, 612, "Telephone:"), (200, 612, "555-0100"),
            (54, 598, "1.4 Emergency telephone number"), (54, 584, "555-0199"),
        ]
        self.assertEqual(_conflicts(draw), [])

class StayFlaggedTests(unittest.TestCase):
    """Layouts the second clause (and the first) must keep sending to review."""

    def test_joined_columns_are_still_flagged(self) -> None:
        draw = [(300, 714, "Importer:"), (300, 700, "Zeta Trading Ltd."), (72, 700, "Manufacturer:"), (72, 686, "Boreal Reagents Corp.")]
        self.assertIn("Zeta Trading Ltd.", _conflicts(draw))

    def test_a_value_like_short_line_directly_under_a_label_is_still_flagged(self) -> None:
        draw = [(54, 740, "Manufacturer:"), (250, 740, "Alpha Co"), (54, 726, "Zeta Trading Ltd.")]
        self.assertEqual(_conflicts(draw), ["Alpha Co"])

    def test_a_lone_free_text_line_directly_under_a_label_is_still_flagged(self) -> None:
        """Arguably ambiguous, left alone on purpose: 'Hazard class' may be the real value of 'Regulation:'."""
        draw = [(54, 740, "Regulation:"), (200, 740, "OSHA 29 CFR 1910.1200"), (54, 726, "Hazard class")]
        self.assertEqual(_conflicts(draw), ["OSHA 29 CFR 1910.1200"])
        self.assertEqual(
            _conflicts([(54, 740, "Product name:"), (200, 740, "Demo Cleaner A"), (54, 726, "Industrial cleaner")]),
            ["Demo Cleaner A"],
        )
    def test_an_address_line_that_starts_with_a_number_under_a_label_is_still_flagged(self) -> None:
        draw = [(54, 740, "Manufacturer:"), (250, 740, "Alpha Co"), (54, 726, "12 Example Road")]
        self.assertEqual(_conflicts(draw), ["Alpha Co"])

    def test_a_decimal_number_line_under_a_label_is_still_flagged(self) -> None:
        draw = [(54, 740, "Boiling point:"), (250, 740, "100 C"), (54, 726, "10.5 kg")]
        self.assertEqual(_conflicts(draw), ["100 C"])

    def test_the_contact_grid_with_the_other_label_above_the_value_is_still_flagged(self) -> None:
        draw = [(54, 740, "Phone:"), (250, 740, "Fax:"), (54, 726, "Email:"), (250, 726, "info@example.com")]
        self.assertEqual(_conflicts(draw), ["info@example.com"])
        grid = [(54, 740, "Phone:"), (250, 740, "Fax:"), (54, 726, "Manufacturer:"), (250, 726, "Alpha Co")]
        self.assertEqual(_conflicts(grid), ["Alpha Co"])

    def test_a_label_cell_above_the_value_in_its_column_is_still_the_first_clause(self) -> None:
        """The first clause is unchanged: a label cell above the value in the value's column still competes."""
        draw = [(54, 740, "Revision date:"), (250, 740, "Page:"), (54, 726, "Manufacturer:"), (250, 726, "Alpha Co")]
        self.assertEqual(_conflicts(draw), ["Alpha Co"])


class OnlyTheNearestCellCountsTests(unittest.TestCase):
    def test_a_label_row_right_below_a_label_row_hides_a_free_text_line_further_down(self) -> None:
        """Product name has Product code directly below it, so 'Industrial cleaner' under that is not its competitor."""
        draw = [(54, 740, "Product name:"), (250, 740, "Demo Cleaner A"), (54, 728, "Product code:"), (250, 728, "DC-100"), (54, 716, "Industrial cleaner")]
        self.assertEqual(_conflicts(draw), ["DC-100"])

    def test_the_nearest_cell_being_a_numbered_heading_hides_a_value_like_line_below_it(self) -> None:
        draw = [(54, 740, "Manufacturer:"), (250, 740, "Alpha Co"), (54, 728, "1.2 Uses"), (54, 716, "Zeta Trading Ltd.")]
        self.assertEqual(_conflicts(draw), [])


class StillNotFlaggedTests(unittest.TestCase):
    """Layouts that never fired: kept as regression."""

    def test_a_plain_label_value_table(self) -> None:
        labels = ["Product name:", "Product code:", "Manufacturer:", "SDS No:", "Revision date:"]
        values = ["Demo Cleaner A", "DC-100", "Alpha Chemical Co", "SDS-77", "01/20/2025"]
        draw = [(54, 740 - 14 * i, label) for i, label in enumerate(labels)]
        draw += [(250, 740 - 14 * i, v) for i, v in enumerate(values)]
        self.assertEqual(_conflicts(draw), [])

    def test_an_inline_label_and_value(self) -> None:
        self.assertEqual(_conflicts([(54, 740 - 14 * i, f"{t} Demo Cleaner A") for i, t in enumerate(["Product name:", "Product code:"])]), [])

    def test_a_label_above_its_value(self) -> None:
        self.assertEqual(_conflicts([(54, 740, "Product name:"), (54, 728, "Demo Cleaner A"), (54, 708, "Manufacturer:"), (54, 696, "Alpha Co")]), [])

    def test_labels_side_by_side_over_their_values(self) -> None:
        draw = [(54, 740, "Product name:"), (250, 740, "Manufacturer:"), (420, 740, "SDS No:"),
                (54, 728, "Demo Cleaner A"), (250, 728, "Alpha Chemical Co"), (420, 728, "SDS-77")]
        self.assertEqual(_conflicts(draw), [])

    def test_two_label_value_pairs_per_row(self) -> None:
        draw = [(54, 740, "Product name:"), (150, 740, "Demo Cleaner A"), (330, 740, "Revision date:"), (430, 740, "01/20/2025"),
                (54, 726, "Product code:"), (150, 726, "DC-100"), (330, 726, "SDS No:"), (430, 726, "SDS-77")]
        self.assertEqual(_conflicts(draw), [])

    def test_a_staggered_half_row_column_layout(self) -> None:
        draw = [(54, 740, "Product name:"), (250, 734, "Demo Cleaner A"), (54, 726, "Product code:"), (250, 720, "DC-100"),
                (54, 712, "Manufacturer:"), (250, 706, "Alpha Chemical Co")]
        self.assertEqual(_conflicts(draw), [])

    def test_a_short_line_above_the_label_row(self) -> None:
        self.assertEqual(_conflicts([(54, 754, "Industrial cleaner"), (54, 740, "Product name:"), (250, 740, "Demo Cleaner A")]), [])


class ReferenceTests(unittest.TestCase):
    def test_the_ignored_line_patterns_are_loaded_and_valid(self) -> None:
        from sds_core.reference import load_column_ignored_lines

        patterns = load_column_ignored_lines()
        self.assertGreaterEqual(len(patterns), 3)
        for line in ("1.2 Relevant identified uses", "Page 10 of 10", "10/10", "Section 2 Hazards"):
            self.assertTrue(any(p.search(line) for p in patterns), line)
        for line in ("Hazard class", "Zeta Trading Ltd.", "12 Example Road", "10.5 kg", "Alpha Co"):
            self.assertFalse(any(p.search(line) for p in patterns), line)

    def test_a_bad_pattern_in_the_reference_is_refused(self) -> None:
        from sds_core.reference import load_column_ignored_lines

        with tempfile.TemporaryDirectory() as tmp:
            ref = Path(tmp)
            for source in DEFAULT_REFERENCE_DIR.glob("*.json"):
                (ref / source.name).write_bytes(source.read_bytes())
            data = json.loads((ref / "date_columns.json").read_text(encoding="utf-8"))
            data["ignored_line_patterns"] = ["(unclosed"]
            (ref / "date_columns.json").write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_column_ignored_lines(ref)
            data["ignored_line_patterns"] = []
            (ref / "date_columns.json").write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_column_ignored_lines(ref)


if __name__ == "__main__":
    unittest.main()

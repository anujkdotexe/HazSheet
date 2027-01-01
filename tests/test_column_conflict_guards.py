"""Column-pairing false-positive guards (alignment, hanging indent, label-with-value)."""

from __future__ import annotations

import unittest

from sds_core.read.date_columns import find_column_conflicts

HEIGHT = 10.0


def _w(text: str, x0: float, x1: float, y_top: float) -> dict[str, object]:
    y0 = y_top - HEIGHT
    return {"text": text, "rect": [x0, y0, x1, y_top], "x_left": x0, "y_mid": y_top - HEIGHT / 2.0}


class Task179ColumnConflictTests(unittest.TestCase):
    def test_a_orphan_alignment_required_for_shifted_block(self) -> None:
        # Must stop firing: far-outdented section sub-heading above label is not a shifted label
        outdented = [
            _w("2. HAZARDS", 40, 120, 700),
            _w("Signal word", 100, 165, 682),
            _w("Warning", 250, 300, 682),
            _w("Flash point", 250, 310, 664),
        ]
        self.assertEqual(find_column_conflicts(outdented), [])

        # Must still fire: left-aligned truly shifted two-column block
        shifted_left = [
            _w("Product code", 100, 165, 700),
            _w("Signal word", 100, 165, 682),
            _w("QC-100", 250, 295, 682),
            _w("Warning", 250, 295, 664),
        ]
        self.assertIn("QC-100", find_column_conflicts(shifted_left))

        # Must still fire: right-aligned columns (left edges differ > 10, right edges match)
        shifted_right = [
            _w("Code", 130, 165, 700),
            _w("Signal word", 100, 165, 682),
            _w("QC-100", 260, 300, 682),
            _w("Severe irritation", 210, 300, 664),
        ]
        self.assertIn("QC-100", find_column_conflicts(shifted_right))

        # Must still fire: centred columns (left and right edges differ > 10, centres match)
        shifted_centre = [
            _w("Code", 115, 145, 700),       # centre 130
            _w("Signal word", 95, 165, 682),  # centre 130
            _w("QC-100", 260, 300, 682),      # centre 280
            _w("No data available", 220, 340, 664),  # centre 280
        ]
        self.assertIn("QC-100", find_column_conflicts(shifted_centre))

    def test_b_hanging_indent_below_colon_value_ignored_but_same_left_or_above_fires(self) -> None:
        # Must stop firing: ": First line" followed below (within 1.8*height=18) by further-right hanging indent
        hanging = [
            _w("Other label", 100, 160, 700),
            _w("Appearance", 100, 160, 682),
            _w(": Clear liquid", 200, 280, 682),
            _w("with mild odor", 208, 288, 668),  # y_mid diff = 14 <= 18, left 208 > 200
        ]
        self.assertEqual(find_column_conflicts(hanging), [])

        # Must stop firing with full-width colon too
        hanging_fw = [
            _w("Other label", 100, 160, 700),
            _w("Appearance", 100, 160, 682),
            _w("\uff1a Clear liquid", 200, 280, 682),
            _w("with mild odor", 208, 288, 668),
        ]
        self.assertEqual(find_column_conflicts(hanging_fw), [])

        # Must still fire: shifted value at the same left edge as ": value"
        same_left = [
            _w("Other label", 100, 160, 700),
            _w("Appearance", 100, 160, 682),
            _w(": Clear liquid", 200, 275, 682),
            _w("with mild odor", 200, 295, 664),
        ]
        self.assertIn(": Clear liquid", find_column_conflicts(same_left))

        # Must still fire: indented line is ABOVE instead of below
        indented_above = [
            _w("with mild odor", 208, 288, 696),
            _w("Appearance", 100, 160, 682),
            _w(": Clear liquid", 200, 280, 682),
            _w("Other label", 100, 160, 664),
        ]
        self.assertIn(": Clear liquid", find_column_conflicts(indented_above))

    def test_c_label_above_with_own_value_beside_it_does_not_claim_below(self) -> None:
        # Must stop firing: label above has its own non-label value beside it on its own row
        with_own_value = [
            _w("Issue date:", 220, 280, 700),
            _w("01/05/2023", 310, 370, 700),
            _w("Revision date:", 100, 175, 682),
            _w("01/25/2024", 220, 280, 682),
        ]
        self.assertEqual(find_column_conflicts(with_own_value), [])

        # Must still fire: label above is alone on its row (no value of its own)
        alone_above = [
            _w("Issue date:", 220, 280, 700),
            _w("Revision date:", 100, 175, 682),
            _w("01/25/2024", 220, 280, 682),
        ]
        self.assertIn("01/25/2024", find_column_conflicts(alone_above))

        # Must still fire: label above whose own value sits on a different row
        value_on_different_row = [
            _w("Issue date:", 220, 280, 700),
            _w("01/05/2023", 310, 370, 690),  # different row (diff = 10 > 0.5*height)
            _w("Revision date:", 100, 175, 674),
            _w("01/25/2024", 220, 280, 674),
        ]
        self.assertIn("01/25/2024", find_column_conflicts(value_on_different_row))

        # Must still fire: far-column non-label cell on same row (gap > beside_gap_ratio * height = 60)
        far_column_cell = [
            _w("Issue date:", 220, 280, 700),
            _w("Notes", 360, 400, 700),  # gap = 80 > 60
            _w("Revision date:", 100, 175, 682),
            _w("01/25/2024", 220, 280, 682),
        ]
        self.assertIn("01/25/2024", find_column_conflicts(far_column_cell))

        # Must still fire: immediate neighbour is another label, value is further right
        label_then_value = [
            _w("Issue date:", 220, 280, 700),
            _w("Status:", 300, 340, 700),
            _w("Active", 360, 400, 700),
            _w("Revision date:", 100, 175, 682),
            _w("01/25/2024", 220, 280, 682),
        ]
        self.assertIn("01/25/2024", find_column_conflicts(label_then_value))


if __name__ == "__main__":
    unittest.main()

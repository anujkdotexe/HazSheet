"""A trademark sign left out of a value is not a difference from the printed text. All names are made up."""

from __future__ import annotations

import unittest

from tests.test_brain_mode import PAGE_1, act, page_info, record, run, script, value


class TrademarkSignTests(unittest.TestCase):
    def _status(self, printed: str, kept: str = "Demo Gloss") -> str:
        item = value(kept, f"Product name: {printed}", printed=printed)
        model = script(lead=[act("submit", record=record(title=item), notes=None)])
        return run(model, page_info(PAGE_1.replace("Demo Gloss", printed))).status

    def test_a_sign_inside_the_name_can_be_left_out(self) -> None:
        for printed in ("Demo™ Gloss", "Demo® Gloss", "Demo(TM) Gloss", "Demo© Gloss"):
            with self.subTest(printed=printed):
                self.assertEqual(self._status(printed), "Ready")

    def test_a_missing_word_still_holds(self) -> None:
        self.assertEqual(self._status("Demo™ Gloss", "Demo Matt"), "Needs Review")


if __name__ == "__main__":
    unittest.main()

"""Values the model read correctly that the code used to drop or flag, each with a wrong value still caught."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.api.files import get_record_positions
from sds_core.read.table_rows import PageText, build_layout_text
from sds_core.runtime.store.state import StateStore


def _word(text, x, y, line):
    return {"text": text, "rect": (x, y, x + 6 * len(text), y + 10), "x_left": x, "y_mid": y + 5, "line_idx": line}


# A label column stored before its value column, as in a text layer that is out of reading order.
_STORED = "Maker:\nAddress\nMade Up Works\nNo. 8 Sample Road, China\nPhone"
_WORDS = [
    _word("Maker:", 10, 700, 0), _word("Address", 10, 680, 1),
    _word("Made", 200, 700, 2), _word("Up", 230, 700, 2), _word("Works", 248, 700, 2),
    _word("No.", 200, 680, 3), _word("8", 222, 680, 3), _word("Sample", 232, 680, 3), _word("Road,", 274, 680, 3),
    _word("China", 310, 680, 3), _word("Phone", 10, 660, 4),
]
_PAGE = PageText(_STORED, layout=build_layout_text(_WORDS))


















class SegmentPositionsTest(unittest.TestCase):
    """A segment record finds the positions saved for its own pages, and no other segment's."""

    def test_a_segment_record_reads_its_own_positions(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "runs" / "run_1"
            run_dir.mkdir(parents=True)
            with StateStore(run_dir / "state.sqlite") as state:
                state.save_positions("run_1", "abc:p10-16", [{"field": "title", "page": 10}])

            def read(unit_key):
                row = {"run_id": "run_1", "unit_key": unit_key, "file_id": "f", "page_from": 1, "page_to": 2}
                store = SimpleNamespace(get_review_record=lambda record_id, user_id: row)
                return get_record_positions(store, data_dir=Path(tmp), record_id="r1", user_id="u")["positions"]

            self.assertEqual([{"field": "title", "page": 10}], read("abc:10-16"))
            self.assertEqual([], read("abc:1-9"))




if __name__ == "__main__":
    unittest.main()

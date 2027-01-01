"""Numbers and identifiers keep their labels and evidence through edits and result listings."""
import unittest

from app.api.results import _first_text
from app.api.review import _apply_field_edit


def _value(text, quote):
    return {"value": text, "as_written": text, "page": 2, "quote": quote, "basis": "explicit"}


def _record():
    return {
        "numbers": [
            {"type": "Mfr Part Number", "value": _value("AA-1", "Cat. No. AA-1"), "label": "Cat. No."},
            {"type": "Other Number", "value": _value("AA-1", "Index AA-1"), "label": "Index No."},
        ],
        "sds_identifiers": [_value("DOC-7", "SDS no. DOC-7")],
    }


class NumberEditTest(unittest.TestCase):
    def test_unchanged_entries_keep_label_and_evidence(self):
        payload = [{"type": "Mfr Part Number", "value": "AA-1"}, {"type": "Other Number", "value": "AA-1"},
                   {"type": "Mfr Alias", "value": "123"}]
        current, _, _ = _apply_field_edit(_record(), _record(), field_name="numbers", new_value=payload)
        first, second, added = current["numbers"]
        self.assertEqual(("Cat. No.", "Cat. No. AA-1"), (first["label"], first["value"]["quote"]))
        self.assertEqual(("Index No.", "Index AA-1"), (second["label"], second["value"]["quote"]))
        self.assertIsNone(added.get("label"))

    def test_entry_is_matched_by_type_when_order_changes(self):
        payload = [{"type": "Other Number", "value": "AA-1"}]
        current, _, _ = _apply_field_edit(_record(), _record(), field_name="numbers", new_value=payload)
        self.assertEqual("Index No.", current["numbers"][0]["label"])

    def test_identifiers_stay_plain_values_with_evidence(self):
        current, old, new = _apply_field_edit(_record(), _record(), field_name="sds_identifiers",
                                              new_value=["DOC-7", "DOC-8"])
        self.assertEqual(["DOC-7"], old)
        self.assertEqual(["DOC-7", "DOC-8"], new)
        self.assertEqual("SDS no. DOC-7", current["sds_identifiers"][0]["quote"])
        self.assertEqual("DOC-8", current["sds_identifiers"][1]["value"])


class ListEditTest(unittest.TestCase):
    def test_comma_inside_a_name_stays_one_entry(self):
        current, _, new = _apply_field_edit({"manufacturers": []}, {"manufacturers": []}, field_name="manufacturers",
                                            new_value=["Made Up Parts, Inc.", "Other Works"])
        self.assertEqual(["Made Up Parts, Inc.", "Other Works"], new)
        self.assertEqual("Made Up Parts, Inc.", current["manufacturers"][0]["value"])
        self.assertEqual(2, len(current["manufacturers"]))


class ResultTextTest(unittest.TestCase):
    def test_nested_number_values_are_plain_text(self):
        self.assertEqual("AA-1, AA-1", _first_text(_record()["numbers"]))


if __name__ == "__main__":
    unittest.main()

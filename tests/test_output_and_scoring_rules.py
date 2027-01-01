"""Four small output and scoring rules."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel
from tests.test_possible_repeats import _make_16_section_sds, _make_pdf, _ready_reply

TODAY = date(2026, 12, 13)


def _reply_payload(**overrides: object) -> str:
    data = json.loads(_ready_reply("Quor Cleaner"))
    data.update(overrides)
    return json.dumps(data)


class Task170OutputAndScoringTests(unittest.TestCase):


    def test_c_product_description_sheet_is_pds_for_not_an_sds_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            non_sds_pdf = _make_pdf(
                root / "pds.pdf",
                [
                    (
                        "PRODUCT DESCRIPTION SHEET\n"
                        "Product name: Example Product\n"
                        "Physical properties: Clear liquid, boiling point 100 C, density 1.0 g/cm3."
                    )
                ],
            )
            recs_non = run_extraction(
                [non_sds_pdf],
                AgentModel([_reply_payload(doc_type="PDS")]),
                run_dir=root / "run_non",
                run_id="r_non",
                today=TODAY,

            )
            self.assertEqual(recs_non[0]["status"], "Not an SDS")
            self.assertEqual(recs_non[0]["doc_type"], "PDS")

            # SDS is not affected
            sds_pdf = _make_pdf(root / "sds.pdf", _make_16_section_sds())
            recs_sds = run_extraction(
                [sds_pdf],
                AgentModel([_reply_payload(doc_type="SDS")]),
                run_dir=root / "run_sds",
                run_id="r_sds",
                today=TODAY,

            )
            self.assertEqual(recs_sds[0]["status"], "Ready")
            self.assertEqual(recs_sds[0]["doc_type"], "SDS")


if __name__ == "__main__":
    unittest.main()

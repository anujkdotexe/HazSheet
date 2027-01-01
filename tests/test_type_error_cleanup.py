"""Wrong-type input raises TypeError, and nothing downstream crashes on it.

The first group checks the exception class of each raise. The second gives the agent replies of the wrong type.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import date
from pathlib import Path
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core import reference as ref
from sds_core.runtime import pdf_to_excel
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel, submit_reply

TODAY = date(2026, 12, 5)


from tests.no_reserve import setUpModule, tearDownModule  # noqa: F401


def _make_pdf(path: Path, lines: list[str]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    y = 740
    for line in lines:
        c.drawString(54, y, line)
        y -= 14
    c.showPage()
    c.save()


SDS_LINES = [
    "SAFETY DATA SHEET",
    "Product Name: Made-Up Solvent Alpha",
    "Manufacturer: Example Chemical Co.",
    "Revision Date: 01/15/2026",
    "Section 15: Regulatory information - United States",
]


def _value(text: str | None, quote: str | None = None) -> dict:
    return {"value": text, "as_written": text, "page": 1 if text else None, "quote": quote, "basis": "explicit"}


def _submit() -> str:
    """A good submit action for SDS_LINES."""
    return submit_reply(json.dumps({
        "doc_type": "SDS",
        "title": _value("Made-Up Solvent Alpha", "Product Name: Made-Up Solvent Alpha"),
        "manufacturers": [_value("Example Chemical Co.", "Manufacturer: Example Chemical Co.")],
        "languages": [{"value": "English", "as_written": None, "page": None, "quote": None}],
        "jurisdiction": _value("United States", "Section 15: Regulatory information - United States"),
        "revision_date": _value("01/15/2026", "Revision Date: 01/15/2026"),
    }))


def _with(**changes: object) -> str:
    action = json.loads(_submit())
    action["record"].update(changes)
    return json.dumps(action)


# Wrong-type replies: not an action at all, or a submitted record with a field of the wrong type.
WRONG_TYPE_REPLIES: dict[str, str] = {
    "top_level_list": json.dumps([1, 2]),
    "record_text": json.dumps({"tool": "submit", "reason": "r", "notes": None, "record": "x"}),
    "title_not_object": _with(title="x"),
    "manufacturers_text": _with(manufacturers="x"),
    "manufacturer_item_text": _with(manufacturers=["x"]),
    "numbers_text": _with(numbers="x"),
    "number_item_text": _with(numbers=["x"]),
    "exposure_text": _with(has_exposure_scenario="yes"),
    "incomplete_text": _with(incomplete="no"),
}


class ExceptionClassTest(unittest.TestCase):



    def test_reference_loaders_raise_type_error_for_wrong_types_and_value_error_for_malformed_json(self) -> None:
        cases = {
            "model_settings.json": [
                ("load_model_settings", {"default": "x"}),
                ("load_model_settings", {"default": {"initial": {}, "retry": {}}, "models": "x"}),
                ("load_model_settings", {"default": {"initial": {}, "retry": {}}, "models": {}, "profiles": "x"}),
                ("load_hosted_timeout_settings", {"timeout": "x"}),
            ],
        }
        for fname, items in cases.items():
            for loader, doc in items:
                with self.subTest(loader, doc=doc), tempfile.TemporaryDirectory() as td:
                    ref._CACHE.clear()
                    (Path(td) / fname).write_text(json.dumps(doc), encoding="utf-8")
                    with self.assertRaises(TypeError):
                        getattr(ref, loader)(Path(td))
        for loader, fname in (("load_model_settings", "model_settings.json"),):
            with self.subTest("top-level list", loader=loader), tempfile.TemporaryDirectory() as td:
                ref._CACHE.clear()
                (Path(td) / fname).write_text("[1]", encoding="utf-8")
                with self.assertRaises(TypeError):
                    getattr(ref, loader)(Path(td))
            with self.subTest("malformed json", loader=loader), tempfile.TemporaryDirectory() as td:
                ref._CACHE.clear()
                (Path(td) / fname).write_text("{bad json", encoding="utf-8")
                with self.assertRaises(ValueError):
                    getattr(ref, loader)(Path(td))
        ref._CACHE.clear()


class AgentDownstreamTest(unittest.TestCase):
    """A wrong-type reply is answered and the agent goes on; never a crash or an unexpected_error."""

    def _run(self, replies: list[str]) -> tuple[list[dict], AgentModel, list[dict]]:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdf = root / "a.pdf"
            _make_pdf(pdf, SDS_LINES)
            model = AgentModel(list(replies))
            run_dir = root / "run"
            recs = run_extraction([pdf], model, run_dir=run_dir, run_id="t126", today=TODAY, progress_stream=io.StringIO())
            trace = [json.loads(x) for x in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
        return recs, model, trace

    def test_wrong_type_then_good_reply_is_ready_after_one_retry(self) -> None:
        for name, reply in WRONG_TYPE_REPLIES.items():
            with self.subTest(name):
                recs, model, trace = self._run([reply, _submit()])
                self.assertEqual([r["status"] for r in recs], ["Ready"])
                self.assertEqual(len(model.calls), 2)
                self.assertNotIn("unexpected_error", [e.get("outcome") for e in trace])


class CommandLineDownstreamTest(unittest.TestCase):
    def test_hand_test_cli_reports_a_wrong_type_reference_file_as_an_error_line_and_exit_one(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "a.pdf"
            _make_pdf(pdf, SDS_LINES)
            bad_dir = Path(td) / "ref"
            bad_dir.mkdir()
            (bad_dir / "model_settings.json").write_text(json.dumps({"default": "x"}), encoding="utf-8")

            def _raise_from_loader(_path: Path, **_kwargs: object) -> None:
                ref._CACHE.clear()
                ref.load_model_settings(bad_dir)

            err = io.StringIO()
            with patch.object(pdf_to_excel, "run_single_pdf_helper", side_effect=_raise_from_loader), redirect_stderr(err):
                code = pdf_to_excel.main([str(pdf), "--no-cap"])
            ref._CACHE.clear()
        self.assertEqual(code, 1)
        self.assertTrue(err.getvalue().startswith("Error: "))
        self.assertIn("'default' must be an object", err.getvalue())


if __name__ == "__main__":
    unittest.main()

import contextlib
import io
import json
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from sds_core.runtime.runner import main as runner_main
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel, with_others


def _make_scan_image_reader() -> ImageReader:
    img = Image.new("RGB", (300, 400), color=(240, 240, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 280, 380], outline=(60, 60, 60), width=3)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return ImageReader(buf)


# Headings so that the 16-section claim of the good reply is supported by the page (A7).
_MORE_HEADINGS = ["Section 2: Hazards identification", "Section 3: Composition", "Section 15: Other information"]


def _create_sds_pdf(
    path: Path, lines: list[str] | None = None, *, unique: str | None = None, more_headings: bool = True
) -> None:
    """A made-up one-page SDS. Files with the same text are repeats of each other: pass unique to differ."""
    c = canvas.Canvas(str(path), pagesize=letter)
    default_lines = [
        "SAFETY DATA SHEET",
        "Section 1: Identification of the substance or mixture",
        "Product Name: Made-Up Solvent Alpha",
        "Manufacturer: Example Chemical Co.",
        "Revision Date: 01/15/2026",
        "Section 15: Regulatory information - United States",
        "UNIQUE_DOC_MARKER_TEXT_FOR_TRACE_CHECK",
    ]
    y = 720
    is_sds = lines is None or any(line.startswith("Section 1") for line in lines)
    extra = _MORE_HEADINGS if more_headings and is_sds else []
    for line in [*(lines or default_lines), *extra, *([f"Internal code {unique}"] if unique else [])]:
        c.drawString(72, y, line)
        y -= 18
    c.showPage()
    c.save()


def _create_mixed_scan_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    page_w, page_h = letter
    c.drawString(72, 720, "SAFETY DATA SHEET")
    c.drawString(72, 700, "Section 1: Identification of the substance or mixture")
    c.drawString(72, 680, "Product Name: Made-Up Solvent Beta")
    c.drawString(72, 660, "Manufacturer: Example Chemical Co.")
    c.showPage()
    c.drawImage(_make_scan_image_reader(), 0, 0, width=page_w, height=page_h)
    c.showPage()
    c.save()


def _create_all_scan_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    page_w, page_h = letter
    c.drawImage(_make_scan_image_reader(), 0, 0, width=page_w, height=page_h)
    c.showPage()
    c.save()


def _create_two_sds_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 720, "SAFETY DATA SHEET")
    c.drawString(72, 700, "Section 1: Identification of the substance")
    c.drawString(72, 680, "Product Name: Component One")
    c.showPage()
    c.drawString(72, 720, "SAFETY DATA SHEET")
    c.drawString(72, 700, "Section 1: Identification of the substance")
    c.drawString(72, 680, "Product Name: Component Two")
    c.showPage()
    c.save()


def _good_reply_json(
    *,
    title: str = "Made-Up Solvent Alpha",
    title_quote: str = "Product Name: Made-Up Solvent Alpha",
    manufacturer: str = "Example Chemical Co.",
    manufacturer_quote: str = "Manufacturer: Example Chemical Co.",
) -> str:
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {
                "value": title,
                "as_written": title,
                "page": 1,
                "quote": title_quote,
                "basis": "explicit",
            },
            "manufacturers": [
                {
                    "value": manufacturer,
                    "as_written": manufacturer,
                    "page": 1,
                    "quote": manufacturer_quote,
                    "basis": "explicit",
                }
            ],
            "suppliers": [],
            "languages": [
                {
                    "value": "English",
                    "as_written": None,
                    "page": 1,
                    "quote": "SAFETY DATA SHEET",
                    "basis": "inferred",
                }
            ],
            "jurisdiction": {
                "value": "United States",
                "as_written": "United States",
                "page": 1,
                "quote": "Section 15: Regulatory information - United States",
                "basis": "explicit",
            },
            "jurisdiction_source": "section15_or_top",
            "revision_date": {
                "value": "01/15/2026",
                "as_written": "01/15/2026",
                "page": 1,
                "quote": "Revision Date: 01/15/2026",
                "basis": "explicit",
            },
            "version_number": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
            "numbers": [],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": None,
            "format_type": "16-section",
            "sections_found": 16,
            "incomplete": False,
            "doubts": [],
        }
    )


class ExtractorRunnerTest(unittest.TestCase):
    def test_good_reply_produces_ready_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "good.pdf"
            _create_sds_pdf(pdf_path)
            model = AgentModel(replies=[_good_reply_json()])

            records = run_extraction([pdf_path], model, today=date(2026, 12, 5))
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["status"], "Ready")
            self.assertEqual(records[0]["title"]["value"], "Made-Up Solvent Alpha")
            self.assertEqual(len(model.calls), 1)

    def test_invalid_json_then_good_retries_and_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "retry.pdf"
            _create_sds_pdf(pdf_path)
            model = AgentModel(replies=["{not valid json", _good_reply_json()])

            records = run_extraction([pdf_path], model, today=date(2026, 12, 5))
            self.assertEqual(records[0]["status"], "Ready")
            self.assertEqual(len(model.calls), 2)
            self.assertIn("could not be used", model.calls[1][-1]["content"])

    def test_unusable_replies_to_the_step_limit_hold_the_file_and_do_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "fail.pdf"
            _create_sds_pdf(pdf_path)
            wrong_types = json.dumps({"tool": "submit", "reason": "x", "record": {"doc_type": 123}})
            model = AgentModel(replies=["bad json", wrong_types] * 15)

            records = run_extraction([pdf_path], model, today=date(2026, 12, 5))
            self.assertEqual(records[0]["status"], "Needs Review")
            self.assertEqual(len(model.calls), 30)
            self.assertIn("The agent did not finish: step_limit_reached", records[0]["review_reasons"])

    def test_quote_not_found_keeps_value_and_needs_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "bad_quote.pdf"
            _create_sds_pdf(pdf_path)
            reply = _good_reply_json(title_quote="THIS QUOTE IS NOT IN THE PDF")
            model = AgentModel(replies=[reply])

            records = run_extraction([pdf_path], model, today=date(2026, 12, 5))
            self.assertEqual(records[0]["status"], "Needs Review")
            self.assertEqual(records[0]["title"]["value"], "Made-Up Solvent Alpha")
            self.assertTrue(any("quote not found" in r for r in records[0]["review_reasons"]))


    def test_damaged_file_marks_failed_with_no_model_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            damaged = Path(tmp) / "damaged.pdf"
            damaged.write_bytes(b"%PDF-1.4\n<< /broken")
            model = AgentModel(replies=[])

            records = run_extraction([damaged], model, today=date(2026, 12, 5))
            self.assertEqual(records[0]["status"], "Failed")
            self.assertEqual(len(model.calls), 0)

    def test_each_sds_the_agent_finds_gets_its_own_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            multi = Path(tmp) / "multi.pdf"
            _create_two_sds_pdf(multi)
            model = AgentModel(replies=[with_others(_good_reply_json(), (1, 1), (2, 2)), _good_reply_json()])

            records = run_extraction([multi], model, today=date(2026, 12, 5))
            self.assertEqual([(r["page_from"], r["page_to"]) for r in records], [(1, 1), (2, 2)])

    def test_file_name_not_in_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "SECRET_FILENAME_SHOULD_NOT_APPEAR.pdf"
            _create_sds_pdf(pdf_path)
            model = AgentModel(replies=[_good_reply_json()])

            run_extraction([pdf_path], model, today=date(2026, 12, 5))
            prompt_text = "\n".join(m["content"] for m in model.calls[0])
            self.assertNotIn("SECRET_FILENAME_SHOULD_NOT_APPEAR", prompt_text)

    def test_missing_quote_on_title_or_language_is_needs_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "no_quote.pdf"
            _create_sds_pdf(pdf_path)

            no_title_quote = json.loads(_good_reply_json())
            no_title_quote["title"]["quote"] = None
            rec1 = run_extraction([pdf_path], AgentModel(replies=[json.dumps(no_title_quote)]), today=date(2026, 12, 5))
            self.assertEqual(rec1[0]["status"], "Needs Review")
            self.assertTrue(any("Title has no page, quote and printed text" in r for r in rec1[0]["review_reasons"]))

            no_lang_quote = json.loads(_good_reply_json())
            no_lang_quote["languages"][0]["quote"] = "   "
            rec2 = run_extraction([pdf_path], AgentModel(replies=[json.dumps(no_lang_quote)]), today=date(2026, 12, 5))
            self.assertEqual(rec2[0]["status"], "Ready")

    def test_model_error_fails_only_that_file_and_batch_continues(self) -> None:
        class FlakyModel:
            model_name = "flaky-model"

            def __init__(self) -> None:
                self.count = 0

            def generate(self, messages: list[dict[str, str]], response_schema: object = None) -> object:
                self.count += 1
                if self.count == 1:
                    raise TimeoutError("LEAKED_DOC_TEXT_SHOULD_NOT_BE_LOGGED")
                return AgentModel(replies=[_good_reply_json()]).generate(messages)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = root / "first.pdf"
            p2 = root / "second.pdf"
            _create_sds_pdf(p1)
            _create_sds_pdf(p2, unique="second")
            trace_path = root / "trace.jsonl"

            records = run_extraction(
                [p1, p2],
                FlakyModel(),
                trace_path=trace_path,
                run_id="batch-err",
                today=date(2026, 12, 5),
            )
            self.assertEqual([r["status"] for r in records], ["Failed", "Ready"])
            self.assertEqual(records[0]["review_reasons"], ["Processing error: TimeoutError"])
            trace_text = trace_path.read_text(encoding="utf-8")
            self.assertNotIn("LEAKED_DOC_TEXT_SHOULD_NOT_BE_LOGGED", trace_text)
            self.assertIn("TimeoutError", trace_text)

    def test_same_content_different_name_returns_own_file_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "first_name.pdf"
            second = root / "second_name.pdf"
            _create_sds_pdf(first)
            second.write_bytes(first.read_bytes())

            db_path = root / "state.sqlite"
            model = AgentModel(replies=[_good_reply_json()] * 2)
            records = run_extraction(
                [first, second],
                model,
                db_path=db_path,
                run_id="same-hash",
                today=date(2026, 12, 5),
            )
            self.assertEqual(len(model.calls), 1)
            self.assertEqual([r["file_name"] for r in records], ["first_name.pdf", "second_name.pdf"])

    def test_whole_word_cues_do_not_match_substrings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "substrings.pdf"
            _create_sds_pdf(
                pdf_path,
                lines=[
                    "SAFETY DATA SHEET",
                    "Section 1: Identification of the substance or mixture",
                    "Product Name: Made-Up Solvent Alpha",
                    "Manufacturer: Example Chemical Co.",
                    "Revision Date: 01/15/2026",
                    "General usage instructions and neutral pH buffer",
                ],
            )
            r_us = json.loads(_good_reply_json())
            r_us["jurisdiction"] = {
                "value": "United States",
                "as_written": None,
                "page": 1,
                "quote": "General usage instructions",
                "basis": "inferred",
            }
            rec_us = run_extraction([pdf_path], AgentModel(replies=[json.dumps(r_us)]), today=date(2026, 12, 5))
            self.assertEqual(rec_us[0]["status"], "Needs Review")

            r_eu = json.loads(_good_reply_json())
            r_eu["jurisdiction"] = {
                "value": "European Union",
                "as_written": None,
                "page": 1,
                "quote": "neutral pH buffer",
                "basis": "inferred",
            }
            rec_eu = run_extraction([pdf_path], AgentModel(replies=[json.dumps(r_eu)]), today=date(2026, 12, 5))
            self.assertEqual(rec_eu[0]["status"], "Needs Review")

    def test_a_truncated_reply_is_asked_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "ctx.pdf"
            _create_sds_pdf(pdf_path)

            model = AgentModel(replies=["{partial", _good_reply_json()], truncated_flags=[True, False])
            records = run_extraction([pdf_path], model, today=date(2026, 12, 5))
            self.assertEqual(records[0]["status"], "Ready")
            self.assertEqual(len(model.calls), 2)
            self.assertIn("cut off", model.calls[1][-1]["content"])

    def test_preflight_calls_dir_and_privacy_on_console(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good_pdf = root / "secret-name.pdf"
            _create_sds_pdf(
                good_pdf,
                lines=[
                    "SAFETY DATA SHEET",
                    "Section 1: Identification of the substance or mixture",
                    "Product Name: SECRET_PAGE_TEXT_XYZ",
                    "Manufacturer: Example Chemical Co.",
                    "Revision Date: 01/15/2026",
                    "Section 15: Regulatory information - United States",
                ],
            )
            broken_pdf = root / "broken.pdf"
            broken_pdf.write_bytes(b"%PDF-1.4\n<< /broken")

            finder_result = {
                "results": [
                    {"name": "missing.pdf", "status": "missing", "path": None, "matches": []},
                    {"name": "broken.pdf", "status": "found", "path": str(broken_pdf), "matches": [str(broken_pdf)]},
                    {"name": "secret-name.pdf", "status": "found", "path": str(good_pdf), "matches": [str(good_pdf)]},
                ]
            }
            run_dir = root / "run"
            progress = io.StringIO()
            model = AgentModel(
                replies=[
                    _good_reply_json(
                        title="SECRET_PAGE_TEXT_XYZ",
                        title_quote="Product Name: SECRET_PAGE_TEXT_XYZ",
                    )
                ]
            )
            records = run_extraction(
                [broken_pdf, good_pdf],
                model,
                run_dir=run_dir,
                run_id="pf-test",
                today=date(2026, 12, 5),
                finder_result=finder_result,
                progress_stream=progress,
            )
            self.assertEqual([r["status"] for r in records], ["Failed", "Ready"])

            preflight = json.loads((run_dir / "preflight.json").read_text(encoding="utf-8"))
            self.assertEqual(preflight["counts"]["listed"], 3)
            self.assertEqual(preflight["counts"]["missing"], 1)
            self.assertEqual(preflight["counts"]["unreadable"], 1)
            self.assertEqual(preflight["counts"]["runnable"], 1)

            console = progress.getvalue()
            self.assertNotIn("secret-name", console)
            self.assertNotIn("SECRET_PAGE_TEXT_XYZ", console)
            self.assertIn("Preflight:", console)
            self.assertIn("Run summary:", console)

            trace_text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("SECRET_PAGE_TEXT_XYZ", trace_text)
            self.assertIn("model_call_attempt_1_start", trace_text)
            self.assertTrue((run_dir / "run_summary.json").is_file())
            self.assertTrue(list((run_dir / "calls").glob("*.json")))

    def test_unreachable_model_stops_with_zero_calls(self) -> None:
        class DeadModel:
            model_name = "dead-model"
            calls = 0

            def check_ready(self) -> None:
                raise RuntimeError("Local model host unreachable")

            def generate(self, messages: list[dict[str, str]]) -> object:
                self.calls += 1
                raise AssertionError("Should not be called")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = root / "good.pdf"
            _create_sds_pdf(pdf_path)
            dead = DeadModel()
            with self.assertRaises(RuntimeError):
                run_extraction([pdf_path], dead, run_dir=root / "run", run_id="dead")
            self.assertEqual(dead.calls, 0)

    def test_early_stop_after_3_failures_and_resume_with_working_model(self) -> None:
        class AlwaysFailModel:
            model_name = "shared-model"

            def __init__(self) -> None:
                self.calls = 0

            def check_ready(self) -> None:
                return None

            def generate(self, messages: list[dict[str, str]], response_schema: object = None) -> object:
                self.calls += 1
                raise TimeoutError("timed out")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdfs = []
            for i in range(5):
                p = root / f"doc_{i}.pdf"
                _create_sds_pdf(p, unique=str(i))
                pdfs.append(p)

            run_dir = root / "run"
            failing = AlwaysFailModel()
            first = run_extraction(
                pdfs,
                failing,
                run_dir=run_dir,
                run_id="early-stop-run",
                today=date(2026, 12, 5),
                progress_stream=io.StringIO(),
            )
            self.assertEqual(failing.calls, 3)
            self.assertEqual(len(first), 5)
            self.assertTrue(all(r["status"] == "Failed" for r in first))
            self.assertTrue(any("stopped early" in r for r in first[3]["review_reasons"]))
            self.assertTrue(any("stopped early" in r for r in first[4]["review_reasons"]))
            self.assertEqual(len(list((run_dir / "calls").glob("*.json"))), 3)

            summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertTrue(summary["stopped_early"])

            # Resume with working model of same model_name -> runs all 5 Failed files.
            working = AgentModel(replies=[_good_reply_json() for _ in range(5)], model_name="shared-model")
            resumed = run_extraction(
                pdfs,
                working,
                run_dir=run_dir,
                run_id="early-stop-run",
                today=date(2026, 12, 5),
                progress_stream=io.StringIO(),
            )
            self.assertEqual(len(working.calls), 5)
            self.assertTrue(all(r["status"] == "Ready" for r in resumed))

    def test_waiting_progress_line_emitted_during_slow_call(self) -> None:
        class SlowModel:
            model_name = "slow-model"

            def check_ready(self) -> None:
                return None

            def generate(self, messages: list[dict[str, str]], response_schema: object = None) -> object:
                time.sleep(0.14)
                return AgentModel(replies=[_good_reply_json()]).generate(messages)

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "slow.pdf"
            _create_sds_pdf(pdf_path)
            progress = io.StringIO()
            records = run_extraction(
                [pdf_path],
                SlowModel(),
                today=date(2026, 12, 5),
                wait_progress_seconds=0.05,
                progress_stream=progress,
            )
            self.assertEqual(records[0]["status"], "Ready")
            self.assertIn("still waiting", progress.getvalue())

    def test_finished_results_preserved_on_early_stop_and_calls_not_overwritten(self) -> None:
        class AlwaysFailModel:
            model_name = "shared-model"

            def __init__(self) -> None:
                self.calls = 0

            def check_ready(self) -> None:
                return None

            def generate(self, messages: list[dict[str, str]], response_schema: object = None) -> object:
                self.calls += 1
                raise TimeoutError("timed out")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdfs = []
            for i in range(5):
                p = root / f"doc_{i}.pdf"
                _create_sds_pdf(
                    p,
                    lines=[
                        "SAFETY DATA SHEET",
                        "Section 1: Identification of the substance or mixture",
                        f"Product Name: Made-Up Solvent {i}",
                        "Manufacturer: Example Chemical Co.",
                        "Revision Date: 01/15/2026",
                        "Section 15: Regulatory information - United States",
                    ],
                )
                pdfs.append(p)

            run_dir = root / "run"
            # Run files 4 and 5 first -> both Ready
            m1 = AgentModel(
                replies=[
                    _good_reply_json(title="Made-Up Solvent 3", title_quote="Product Name: Made-Up Solvent 3"),
                    _good_reply_json(title="Made-Up Solvent 4", title_quote="Product Name: Made-Up Solvent 4"),
                ],
                model_name="shared-model",
            )
            run_extraction(
                pdfs[3:],
                m1,
                run_dir=run_dir,
                run_id="keep-finished",
                today=date(2026, 12, 5),
                progress_stream=io.StringIO(),
            )
            calls_before = len(list((run_dir / "calls").glob("*.json")))

            # Resume all 5 with failing model: 1..3 fail (early stop), 4 and 5 must stay Ready!
            m_fail = AlwaysFailModel()
            res2 = run_extraction(
                pdfs,
                m_fail,
                run_dir=run_dir,
                run_id="keep-finished",
                today=date(2026, 12, 5),
                progress_stream=io.StringIO(),
            )
            self.assertEqual(m_fail.calls, 3)
            self.assertEqual([r["status"] for r in res2], ["Failed", "Failed", "Failed", "Ready", "Ready"])

            # Resume again with working model: only 1..3 are called, 4 and 5 reused; calls/ never overwritten.
            m_ok = AgentModel(
                replies=[
                    _good_reply_json(title="Made-Up Solvent 0", title_quote="Product Name: Made-Up Solvent 0"),
                    _good_reply_json(title="Made-Up Solvent 1", title_quote="Product Name: Made-Up Solvent 1"),
                    _good_reply_json(title="Made-Up Solvent 2", title_quote="Product Name: Made-Up Solvent 2"),
                ],
                model_name="shared-model",
            )
            res3 = run_extraction(
                pdfs,
                m_ok,
                run_dir=run_dir,
                run_id="keep-finished",
                today=date(2026, 12, 5),
                progress_stream=io.StringIO(),
            )
            self.assertEqual(len(m_ok.calls), 3)
            self.assertTrue(all(r["status"] == "Ready" for r in res3))
            self.assertGreaterEqual(len(list((run_dir / "calls").glob("*.json"))), calls_before + 6)


    def test_early_stop_catches_errors_outside_model_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdfs = [root / f"d{i}.pdf" for i in range(5)]
            for i, p in enumerate(pdfs):
                _create_sds_pdf(p, unique=str(i))

            run_dir = root / "run"
            with patch("sds_core.runtime.run.file.extract_sds", side_effect=RuntimeError("boom")) as mocked:
                records = run_extraction(
                    pdfs,
                    AgentModel(replies=[]),
                    run_dir=run_dir,
                    run_id="ext-err",
                    today=date(2026, 12, 5),
                    progress_stream=io.StringIO(),
                )
            self.assertEqual(mocked.call_count, 3)
            self.assertEqual(len(records), 5)
            self.assertTrue(any("stopped early" in r for r in records[3]["review_reasons"]))

    def test_missing_first_file_numbering_consistent_in_summary_and_progress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p2 = root / "two.pdf"
            p3 = root / "three.pdf"
            _create_sds_pdf(p2)
            _create_sds_pdf(p3, unique="three")

            finder_result = {
                "results": [
                    {"name": "one_missing.pdf", "status": "missing", "path": None, "matches": []},
                    {"name": "two.pdf", "status": "found", "path": str(p2), "matches": [str(p2)]},
                    {"name": "three.pdf", "status": "found", "path": str(p3), "matches": [str(p3)]},
                ]
            }
            run_dir = root / "run"
            progress = io.StringIO()
            records = run_extraction(
                [p2, p3],
                AgentModel(replies=[_good_reply_json(), _good_reply_json()]),
                run_dir=run_dir,
                run_id="num-test",
                today=date(2026, 12, 5),
                finder_result=finder_result,
                progress_stream=progress,
            )
            self.assertEqual(len(records), 2)
            summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["total_files"], 3)
            self.assertEqual([f["file_number"] for f in summary["files"]], [1, 2, 3])
            self.assertEqual(summary["files"][0]["status"], "missing")
            console = progress.getvalue()
            self.assertIn("file 1/3 | step=preflight | outcome=missing", console)
            self.assertIn("file 2/3 | step=read_pdf", console)
            self.assertIn("file 3/3 | step=read_pdf", console)
            self.assertTrue(list((run_dir / "calls").glob("file_002_*.json")))
            self.assertTrue(list((run_dir / "calls").glob("file_003_*.json")))

    def test_missing_path_without_finder_result_returns_failed_record_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a_pdf = root / "a.pdf"
            gone_pdf = root / "gone.pdf"
            b_pdf = root / "b.pdf"
            _create_sds_pdf(a_pdf)
            _create_sds_pdf(b_pdf, unique="b")

            model = AgentModel(replies=[_good_reply_json(), _good_reply_json()])
            records = run_extraction(
                [a_pdf, gone_pdf, b_pdf],
                model,
                today=date(2026, 12, 5),
                progress_stream=io.StringIO(),
            )
            self.assertEqual([r["file_name"] for r in records], ["a.pdf", "gone.pdf", "b.pdf"])
            self.assertEqual([r["status"] for r in records], ["Ready", "Failed", "Ready"])


    def test_resume_skips_finished_retries_failed_and_isolates_equal_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dir_a = root / "a"
            dir_b = root / "b"
            dir_a.mkdir()
            dir_b.mkdir()

            same_name_a = dir_a / "doc.pdf"
            same_name_b = dir_b / "doc.pdf"
            fail_pdf = root / "fail.pdf"
            _create_sds_pdf(same_name_a)
            _create_sds_pdf(
                same_name_b,
                lines=[
                    "SAFETY DATA SHEET",
                    "Section 1: Different file with same filename",
                    "Product Name: Made-Up Solvent Alpha",
                    "Manufacturer: Example Chemical Co.",
                    "Revision Date: 01/15/2026",
                    "Section 15: Regulatory information - United States",
                ],
            )
            _create_sds_pdf(fail_pdf, unique="fail")

            db_path = root / "state.sqlite"
            trace_path = root / "trace.jsonl"

            model1 = AgentModel(replies=[_good_reply_json(), _good_reply_json()])  # the third file gets no reply
            first = run_extraction(
                [same_name_a, same_name_b, fail_pdf],
                model1,
                db_path=db_path,
                trace_path=trace_path,
                run_id="run-1",
                today=date(2026, 12, 5),
            )
            self.assertEqual([r["status"] for r in first], ["Ready", "Ready", "Failed"])
            self.assertEqual(len(model1.calls), 3)

            # Second run: same_name_a and same_name_b skipped; fail_pdf retried and succeeds.
            model2 = AgentModel(replies=[_good_reply_json()])
            second = run_extraction(
                [same_name_a, same_name_b, fail_pdf],
                model2,
                db_path=db_path,
                trace_path=trace_path,
                run_id="run-1",
                today=date(2026, 12, 5),
            )
            self.assertEqual([r["status"] for r in second], ["Ready", "Ready", "Ready"])
            self.assertEqual(len(model2.calls), 1)

            trace_text = trace_path.read_text(encoding="utf-8")
            self.assertNotIn("UNIQUE_DOC_MARKER_TEXT_FOR_TRACE_CHECK", trace_text)
            self.assertNotIn("Made-Up Solvent Alpha", trace_text)
            events = [json.loads(line) for line in trace_text.strip().splitlines()]
            self.assertTrue(any(e["step"] == "resume_skip" for e in events))

    def test_cli_requires_model_refuses_fake_and_runs_with_injected_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = root / "cli.pdf"
            _create_sds_pdf(pdf_path)

            with patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit) as missing_ctx:
                    runner_main([str(pdf_path)])
                self.assertEqual(missing_ctx.exception.code, 2)
                with self.assertRaises(SystemExit) as fake_ctx:
                    runner_main([str(pdf_path), "--model", "fake"])
                self.assertEqual(fake_ctx.exception.code, 2)

            stdout_buf = io.StringIO()
            with (
                patch("sds_core.runtime.runner.OllamaLocalModel.from_env", return_value=AgentModel(replies=[_good_reply_json()])),
                contextlib.redirect_stdout(stdout_buf),
            ):
                rc = runner_main(
                    [
                        str(pdf_path),
                        "--model",
                        "local",
                        "--db",
                        str(root / "cli.sqlite"),
                        "--trace",
                        str(root / "cli.jsonl"),
                        "--run-dir",
                        str(root / "run"),
                    ]
                )
            self.assertEqual(rc, 0)
            payload = json.loads(stdout_buf.getvalue())
            self.assertEqual(len(payload), 1)
            self.assertEqual(payload[0]["status"], "Ready")

    def test_annotations_read_logged_to_trace_without_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = root / "boxed.pdf"
            c = canvas.Canvas(str(pdf_path), pagesize=letter)
            c.drawString(72, 740, "SAFETY DATA SHEET")
            c.drawString(72, 720, "Demo Cleaner")
            c.drawString(72, 700, "Manufacturer: Acme Labs")
            c.drawString(72, 680, "Supplier: Beta Supply")
            c.drawString(72, 660, "United States 29 CFR 1910.1200")
            c.drawString(72, 640, "Revision Date: 03/15/2025")
            c.acroForm.textfield(name="secret_box", x=300, y=500, width=140, height=20, value="SECRET_BOX_VALUE")
            c.showPage()
            c.save()

            trace_path = root / "trace.jsonl"
            run_extraction([pdf_path], AgentModel(replies=[_good_reply_json()]), trace_path=trace_path, run_id="ann-trace", today=date(2026, 12, 5))
            trace_text = trace_path.read_text(encoding="utf-8")
            self.assertIn('"step": "annotations_read"', trace_text)
            self.assertNotIn("SECRET_BOX_VALUE", trace_text)


_FIXED_HASH_PATCH = None


def setUpModule() -> None:
    """Fix the code-and-reference hash so a source file edited mid-test (for instance by another working
    session) cannot make a saved result "code_or_reference_changed" and fail a resume test."""
    global _FIXED_HASH_PATCH
    from unittest.mock import patch

    _FIXED_HASH_PATCH = patch("sds_core.runtime.run.context.compute_code_and_reference_hash", return_value="test-fixed-hash")
    _FIXED_HASH_PATCH.start()


def tearDownModule() -> None:
    if _FIXED_HASH_PATCH is not None:
        _FIXED_HASH_PATCH.stop()


if __name__ == "__main__":
    unittest.main()

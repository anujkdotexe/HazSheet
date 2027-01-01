"""Kits: the agent splits the file and writes the kit record; code cuts the pages. Made-up data and FakeModel only."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path

import openpyxl
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.a2a import A2AClient, A2AServer
from sds_core.runtime import pdf_to_excel
from sds_core.runtime.excel_cli import run_excel_pipeline
from sds_core.runtime.model import FakeModel, HostedHttpError, HostedWaitTooLongError
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel, JudgingModel, is_gap_warning, submit_reply

TODAY = date(2026, 12, 9)
MAKER = "Examplo Chemicals Ltd"
COVER = "ZED BOND KIT\nContents of this package are listed on the following sheets."


def _sds(product: str, rev: str, *, company: str = MAKER, number: str = "ZB-1") -> list[str]:
    head = f"Product Name: {product}\nSDS No: {number}\n"
    return [
        (
            f"SAFETY DATA SHEET\n{head}Revision Date: {rev}\nManufacturer: {company}\n"
            "1. IDENTIFICATION\n2. HAZARD(S) IDENTIFICATION\n3. COMPOSITION\nPage 1 of 2"
        ),
        f"{head}14. TRANSPORT\n15. REGULATORY\n16. OTHER INFORMATION\nPage 2 of 2",
    ]


def _make_pdf(path: Path, page_texts: list[str]) -> Path:
    pdf = canvas.Canvas(str(path), pagesize=letter)
    for text in page_texts:
        for row, line in enumerate(text.splitlines()):
            pdf.drawString(54, 740 - 14 * row, line)
        pdf.showPage()
    pdf.save()
    return path


def _reply(title: str, rev: str | None, *, as_written: str | None = None, doc_type: str = "SDS") -> str:
    def val(value: str | None, quote: str | None = None, written: str | None = None) -> dict:
        return {"value": value, "as_written": written or value, "page": 1 if value else None,
                "quote": quote or value, "basis": "explicit"}

    return json.dumps(
        {
            "doc_type": doc_type,
            "title": val(title, f"Product Name: {title}"),
            "manufacturers": [val(MAKER, f"Manufacturer: {MAKER}")],
            "suppliers": [],
            "languages": [val("English")],
            "jurisdiction": val(None),
            "jurisdiction_source": None,
            "revision_date": val(rev, f"Revision Date: {as_written or rev}", as_written or rev),
            "version_number": val(None),
            "numbers": [],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": None,
            "format_type": "unclear",
            "sections_found": 6,
            "incomplete": True,
            "doubts": [],
        }
    )


PART_A = _sds("Zed Bond Part A", "01/25/2024")
PART_B = _sds("Zed Bond Part B", "03/17/2025", number="ZB-2")
PART_C = _sds("Zed Bond Part C", "02/22/2023", number="ZB-3")
REPLY_A = _reply("Zed Bond Part A", "01/25/2024")
REPLY_B = _reply("Zed Bond Part B", "03/17/2025")
REPLY_C = _reply("Zed Bond Part C", "02/22/2023")


def _split(*spans: tuple[int, int]) -> str:
    return json.dumps({"tool": "split_kit", "reason": "two parts of one kit", "notes": None,
                       "parts": [{"page_from": a, "page_to": b} for a, b in spans]})


def _kit_reply(title: str, rev: str | None, *, title_page: int = 1, date_page: int = 4) -> str:
    """The kit record the agent submits: the part columns are null and it goes to a person."""
    data = json.loads(_reply(title, rev))
    data["title"].update(page=title_page, quote=title)
    data["manufacturers"][0]["page"] = 2
    data["revision_date"]["page"] = date_page if rev else None
    data.update(doubts=["A kit record needs a person"])
    action = json.loads(submit_reply(json.dumps(data)))
    action["record"].update(container="Kit", format_type=None, incomplete=None, has_exposure_scenario=None)
    return json.dumps(action)


SPLIT = _split((2, 3), (4, 5))
KIT = _kit_reply("ZED BOND KIT", "03/17/2025")
FILE = [COVER, *PART_A, *PART_B]
REPLIES = [SPLIT, KIT, REPLY_A, REPLY_B]


class _FlakyModel(AgentModel):
    """Raise the given error on the n-th call, then behave as FakeModel."""

    def __init__(self, replies: list[str], fail_on: int, error: Exception) -> None:
        super().__init__(replies=replies)
        self._fail_on, self._error, self.seen = fail_on, error, 0

    def generate(self, messages, **kwargs):
        self.seen += not is_gap_warning(messages)  # calls are counted by the reply each one asks for
        if self.seen == self._fail_on and not is_gap_warning(messages):
            raise self._error
        return super().generate(messages, **kwargs)


class KitTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _run(self, pages: list[str], model: FakeModel, **kwargs) -> list[dict]:
        pdf = _make_pdf(self.root / "made_up.pdf", pages)
        return run_extraction([pdf], model, run_dir=self.root / "run", run_id="r1", today=TODAY,
                              **kwargs)

    def _summary(self) -> dict:
        return json.loads((self.root / "run" / "run_summary.json").read_text(encoding="utf-8"))

    def test_the_agent_splits_the_file_and_writes_the_kit_record(self) -> None:
        model = AgentModel(list(REPLIES))
        records = self._run(FILE, model)
        self.assertEqual([r["kit_role"] for r in records], ["Component", "Component", "Kit"])
        self.assertEqual([(r["page_from"], r["page_to"]) for r in records], [(2, 3), (4, 5), (1, 5)])
        kit = records[-1]
        self.assertEqual({r["kit_id"] for r in records}, {kit["kit_id"]})
        self.assertEqual((kit["container"], kit["kit_cover_pages"]), ("Kit", [1]))
        self.assertEqual(kit["title"]["value"], "ZED BOND KIT")
        self.assertEqual(kit["revision_date"]["value"], "03/17/2025")
        self.assertIsNone(kit["format_type"])
        self.assertEqual(kit["status"], "Needs Review")
        asked = "\n".join(str(m["content"]) for m in model.calls[2])
        self.assertIn("one part of a kit", asked)
        self.assertIn("of 2 pages", asked)  # the part's own pages only
        summary = self._summary()
        self.assertEqual((summary["kit_count"], len(summary["files"])), (1, 3))
        self.assertEqual([f["status"] for f in summary["files"]], [r["status"] for r in records])

    def test_code_does_not_split_a_file_the_agent_did_not(self) -> None:
        records = self._run(FILE, AgentModel([_reply("Zed Bond Part A", "01/25/2024")]))
        self.assertEqual(len(records), 1)
        self.assertIsNone(records[0]["kit_role"])

    def test_the_kit_record_holds_what_the_agent_wrote(self) -> None:
        kit = self._run(FILE, AgentModel([SPLIT, _kit_reply("ZED BOND KIT", None), REPLY_A, REPLY_B]))[-1]
        self.assertIsNone(kit["revision_date"]["value"])  # code does not derive it from the parts

    def test_unusable_parts_are_refused_and_nothing_is_split(self) -> None:
        for bad in (_split((1, 5)), _split((2, 3), (3, 5)), _split((2, 3), (4, 9))):
            with self.subTest(bad=bad[-60:]):
                records = run_extraction([_make_pdf(self.root / "made_up.pdf", FILE)], AgentModel([bad, KIT]),
                                         today=TODAY)
                self.assertEqual(len(records), 1)

    def test_failed_part_stays_failed_and_resume_reads_only_it(self) -> None:
        flaky = _FlakyModel(list(REPLIES), 4, HostedHttpError("HTTP 500", status_code=500))
        first = self._run(FILE, flaky)
        self.assertEqual([r["status"] == "Failed" for r in first], [False, True, False])
        self.assertEqual((first[1]["kit_role"], first[1]["page_from"], first[1]["page_to"]), ("Component", 4, 5))
        model = AgentModel([REPLY_B])
        second = run_extraction([self.root / "made_up.pdf"], model, run_dir=self.root / "run", run_id="r1",
                                today=TODAY)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual([r["kit_role"] for r in second], ["Component", "Component", "Kit"])
        self.assertNotEqual(second[1]["status"], "Failed")

    def test_rate_limit_stop_still_lists_the_remaining_part(self) -> None:
        wait = HostedWaitTooLongError(status_code=429, limit_type="requests", wait_seconds=999.0, max_wait_seconds=1.0)
        records = self._run(FILE, _FlakyModel(list(REPLIES), 3, wait))
        self.assertEqual([r["status"] for r in records], ["Not Done", "Not Done", "Needs Review"])
        self.assertEqual([r["kit_role"] for r in records], ["Component", "Component", "Kit"])

    def test_same_file_listed_twice_in_excel(self) -> None:
        folder = self.root / "pdfs"
        folder.mkdir()
        _make_pdf(folder / "made_up.pdf", FILE)
        wb = openpyxl.Workbook()
        wb.active.append(["made_up.pdf"])
        wb.active.append(["made_up.pdf"])
        wb.save(self.root / "in.xlsx")
        run_excel_pipeline(self.root / "in.xlsx", folder, self.root / "out.xlsx", run_dir=self.root / "run",
                           run_id="r1", model=JudgingModel(REPLIES * 2))
        out = openpyxl.load_workbook(self.root / "out.xlsx")
        rows = list(out["Results"].iter_rows(values_only=True))
        header, body = rows[0], [dict(zip(rows[0], r)) for r in rows[1:]]
        self.assertIn("Kit ID", header)
        self.assertEqual(sorted(r["Kit Role"] for r in body), ["Component"] * 4 + ["Kit"] * 2)
        self.assertEqual(len({r["Kit ID"] for r in body}), 2)  # each listing has its own id
        self.assertEqual({r["Kit ID"] for r in body[:3]}.isdisjoint({r["Kit ID"] for r in body[3:]}), True)
        kit_row = next(r for r in body if r["Kit Role"] == "Kit")
        self.assertEqual(kit_row["Container"], "Kit")
        self.assertIn("cover page(s) [1] attached", kit_row["Multiple SDS Details"])
        for column in ("Format Type", "Incomplete", "Has Exposure Scenario"):
            self.assertFalse(kit_row[column])

    def test_hand_helper_asks_before_a_kit_file_is_sent(self) -> None:
        pdf = _make_pdf(self.root / "made_up.pdf", FILE)
        prompts: list[str] = []
        result = pdf_to_excel.run_single_pdf_helper(
            pdf, model=AgentModel(list(REPLIES)), base_dir=self.root / "hand",
            input_fn=lambda p: prompts.append(p) or "y", open_output=False)
        self.assertIn("several model calls for each SDS", prompts[0])
        rows = list(openpyxl.load_workbook(result["output_path"])["Results"].iter_rows(values_only=True))
        self.assertEqual(len(rows), 4)

    def test_a2a_status_output_includes_the_kit_record(self) -> None:
        folder = self.root / "in"
        folder.mkdir()
        _make_pdf(folder / "made_up.pdf", [COVER, *PART_A, *PART_B])
        server = A2AServer(host="127.0.0.1", port=0, input_dir=folder, runs_dir=self.root / "runs", token="",
                           insecure_localhost=True, model_factory=lambda: AgentModel(list(REPLIES)))
        server.start()
        self.addCleanup(server.stop)
        client = A2AClient(server.base_url, token="")
        task_id = client.send_message({"files": ["made_up.pdf"]})["task"]["id"]
        deadline = time.monotonic() + 20
        task = client.get_task(task_id)
        while task["status"]["state"] != "TASK_STATE_COMPLETED" and time.monotonic() < deadline:
            time.sleep(0.05)
            task = client.get_task(task_id)
        summary = task["artifacts"][0]["parts"][0]["data"]
        self.assertEqual([s.get("kit_role") for s in summary["status_per_file"]], ["Component", "Component", "Kit"])
        self.assertEqual(summary["status_counts"], {"Ready": 2, "Needs Review": 1})  # as the agent judged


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

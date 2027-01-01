"""Comparing with the archive: the agent proposes each outcome, a person confirms, code writes it. Made-up only."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_core.loop import Session
from app.api.matching import compare_record, create_filing, get_matching, prepare_filing
from app.api.review import ReviewValidationError
from app.api.store import AppStore
from sds_core.matching.agent import propose_filing
from sds_core.matching.archive import ArchiveChangedError, MockArchive
from sds_core.matching.creation import (
    ADD_REVISION,
    LINK_EXISTING,
    NEW_DOCUMENT,
    Choices,
    CompanyChoice,
    FilingRefusedError,
    apply_plan,
    build_plan,
)
from sds_core.matching.exact import exact_match
from sds_core.matching.models import Incoming, incoming_from_record
from sds_core.matching.proposal import read_proposal
from sds_core.matching.search import search_archive
from sds_core.matching.settings import SHARED_OWNER, load_matching_settings
from sds_core.runtime.model import FakeModel
from tests.matching_fixtures import action, candidate_entry, company_entry, proposal

OWNER = "tester"
ADHESIVES = "Harbour Test Adhesives Ltd"
PAGE = f"Product name: Harbour Bond 200\n{ADHESIVES}\n4 Sample Wharf\nTel: +44 1000 555010\n"
SEALER = {"title": "Invented Sealer", "article_numbers": ["ZZ-1"], "sds_numbers": []}


def _incoming(**changes: object) -> Incoming:
    values: dict[str, object] = {
        "title": "Harbour Bond 200", "article_numbers": ["HB-200"], "sds_numbers": ["SDS-1001"],
        "company_names": [ADHESIVES], "manufacturer_names": [ADHESIVES], "jurisdiction": "United Kingdom",
        "language": "English", "revision_date": "03/01/2020", "version": "2.0", "file_name": "new.pdf",
        "content_key": "abc:1-4",
    }
    values.update(changes)
    return Incoming(**values)  # type: ignore[arg-type]


def _known(**changes: object) -> dict:
    values: dict[str, object] = {
        "document_id": "D-0001", "candidates": [candidate_entry("D-0001")],
        "companies": [company_entry(ADHESIVES, "C-0001")],
    }
    values.update(changes)
    return proposal(str(values.pop("outcome", "new_revision")), **values)  # type: ignore[arg-type]


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = MockArchive(Path(folder.name) / "archive.sqlite")
        self.settings = load_matching_settings()

    def ask(self, record: Incoming, *replies: str, page: str = PAGE):
        model = FakeModel(replies=list(replies))
        session = Session(model=model, run_id="made-up", file_id="r1", events=[])
        found = propose_filing(session, record, [page], self.archive.snapshot(OWNER), self.settings)
        return found, model

    def plan(self, record: Incoming, raw: dict, choices: Choices, record_id: str = "r1"):
        snapshot = self.archive.snapshot(OWNER)
        read = read_proposal(raw, list(record.company_names), [PAGE], snapshot)
        return build_plan(
            archive=self.archive, snapshot=snapshot, record_id=record_id, record=record, proposal=read,
            choices=choices, settings=self.settings,
        )


class AgentOutcomeTest(_Base):
    """Each outcome is what the agent says after searching; code adds only what the archive holds."""

    def test_each_outcome_is_the_agents(self) -> None:
        cases = {
            "existing_document": "Existing document", "new_revision": "New revision",
            "no_match": "No match", "unsure": "Unsure",
        }
        for outcome, label in cases.items():
            document_id = None if outcome == "no_match" else "D-0001"
            found, _ = self.ask(
                _incoming(), action("search_archive", query="HB-200"),
                action("submit", proposal=_known(outcome=outcome, document_id=document_id)),
            )
            reference = found.reference
            self.assertEqual((reference.outcome, reference.label, reference.document_id), (outcome, label, document_id))
            self.assertEqual(reference.candidates[0].product_name, "Harbour Bond 200")
            self.assertEqual(reference.candidates[0].latest_revision_date, "03/01/2020")
            self.assertEqual(found.companies[0].candidates[0]["name"], ADHESIVES)

    def test_the_search_shows_the_agent_the_entries_and_their_fields(self) -> None:
        found = search_archive(self.archive.snapshot(OWNER), "sds-1001")
        self.assertIn("D-0001", [d["document_id"] for d in found["documents"]])
        self.assertNotIn("D-0002", [d["document_id"] for d in found["documents"]])
        self.assertEqual(found["documents"][0]["article_numbers"], ["HB-200"])
        self.assertIn("C-0001", [c["company_id"] for c in found["companies"]])
        self.assertEqual(search_archive(self.archive.snapshot(OWNER), "")["documents_total"], 3)

    def test_a_proposal_pointing_at_nothing_is_sent_back(self) -> None:
        wrong = [
            _known(candidates=[candidate_entry("D-9999")], document_id=None),
            _known(companies=[]),
            _known(companies=[company_entry(ADHESIVES, "C-0001", printed_phones=["+44 9999 000000"])]),
        ]
        found, _ = self.ask(
            _incoming(), *[action("submit", proposal=p) for p in wrong], action("submit", proposal=_known()),
        )
        self.assertEqual(found.reference.document_id, "D-0001")

    def test_an_assigned_date_is_never_given_to_the_agent(self) -> None:
        record = incoming_from_record(
            {"revision_date": {"value": "05/05/2024", "basis": "assigned"}}
        )
        self.assertEqual(record.revision_date, "")


class ExactMatchTest(_Base):
    """The one comparison settled without the model. Everything else must be left to the agent."""

    def match(self, record: Incoming, **more: object):
        return exact_match(record, self.archive.snapshot(OWNER), **more)

    def test_all_values_the_same_proposes_the_existing_document(self) -> None:
        found = self.match(_incoming(company_names=["harbour testadhesives  LTD"]))
        self.assertEqual((found.reference.outcome, found.reference.document_id), ("existing_document", "D-0001"))
        self.assertEqual(found.reference.reasons[0], "Exact match found without the model.")
        self.assertEqual((found.allowed_documents, found.allowed_products), (["D-0001"], ["P-0001"]))
        self.assertEqual({row["result"] for row in found.reference.candidates[0].evidence}, {"agrees"})
        self.assertEqual(found.companies[0].candidates[0]["company_id"], "C-0001")
        self.assertEqual(found.companies[0].outcome, "check")  # only the name was compared

    def test_the_same_file_on_record_is_enough(self) -> None:
        record = _incoming()
        self.plan(record, _known(), Choices(ADD_REVISION, "D-0001", companies=[CompanyChoice(ADHESIVES, "C-0001")]))
        snapshot = self.archive.snapshot(OWNER)
        snapshot.documents["D-0001"].revisions[0].content_key = record.content_key
        again = _incoming(revision_date="", version="", company_names=["Another Made-up Ltd"])
        found = exact_match(again, snapshot)
        self.assertEqual(found.reference.document_id, "D-0001")
        self.assertIn("This very file is on record.", found.reference.reasons)
        results = {row["label"]: row["result"] for row in found.reference.candidates[0].evidence}
        self.assertEqual(results["Version"], "not found")  # an empty value is never shown as agreeing
        self.assertEqual(found.companies[0].candidates, [])
        self.assertIsNone(exact_match(_incoming(article_numbers=["HB-999"]), snapshot))  # a conflicting number

    def test_anything_less_than_exact_goes_to_the_agent(self) -> None:
        cases = {
            "newer": {"revision_date": "05/05/2024"}, "older": {"revision_date": "02/01/2016"},
            "other version": {"version": "2"}, "no version": {"version": ""}, "no date": {"revision_date": ""},
            "other country": {"jurisdiction": "Australia"}, "no language": {"language": ""},
            "other article number": {"article_numbers": ["HB-201"]},
            "number written differently": {"article_numbers": ["HB200"]},
            "one number more": {"article_numbers": ["HB-200", "HB-201"]},
            "a number missing": {"sds_numbers": []},
            "no numbers": {"article_numbers": [], "sds_numbers": []},
            "other company": {"company_names": ["Harbour Test Adhesives Pty"]},
            "a second company": {"company_names": [ADHESIVES, "Made-up Distributor"]},
            "no company": {"company_names": []}, "a kit": {"is_kit": True},
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertIsNone(self.match(_incoming(**change)))
        self.assertIsNone(self.match(_incoming(), in_kit=True))

    def test_two_fitting_documents_or_a_shared_company_name_go_to_the_agent(self) -> None:
        snapshot = self.archive.snapshot(OWNER)
        twin = snapshot.documents["D-0001"]
        snapshot.documents["D-0009"] = type(twin).from_dict({**twin.to_dict(), "document_id": "D-0009"})
        self.assertIsNone(exact_match(_incoming(), snapshot))
        bluefin = _incoming(  # two archive companies share this name
            article_numbers=["BF-4410"], sds_numbers=[], company_names=["Bluefin Sample Chemicals GmbH"],
            jurisdiction="Germany", revision_date="06/15/2012", version="1",
        )
        self.assertIsNone(self.match(bluefin))


class CreationTest(_Base):
    CHOICE = (CompanyChoice(name=ADHESIVES, company_id="C-0001"),)

    def test_a_confirmed_revision_is_written_and_verified_with_the_agents_marks(self) -> None:
        name = "Bluefin Sample Chemicals GmbH"
        record = _incoming(
            title="Bluefin Degreaser", article_numbers=["BF-4410"], sds_numbers=[], company_names=[name],
            manufacturer_names=[name], jurisdiction="Germany", revision_date="02/02/2024",
        )
        raw = _known(
            document_id="D-0002", candidates=[candidate_entry("D-0002")],
            companies=[company_entry(name, "C-0003")],
        )
        choices = Choices(ADD_REVISION, "D-0002", companies=[CompanyChoice(name=name, company_id="C-0003")])
        plan = self.plan(record, raw, choices)
        self.assertEqual(len(self.archive.snapshot(OWNER).documents["D-0002"].revisions), 1)  # preparing writes nothing
        filing = apply_plan(self.archive, OWNER, plan)
        document = self.archive.snapshot(OWNER).documents["D-0002"]
        self.assertTrue(filing.verified)
        self.assertEqual(len(document.revisions), 2)

    def test_a_new_company_and_its_other_spelling_become_one_company(self) -> None:
        names = ["Imaginary Polymers SA", "IMAGINARY POLYMERS"]
        record = _incoming(**SEALER, company_names=names, manufacturer_names=[names[1]])
        raw = proposal("no_match", companies=[company_entry(names[0], also_printed=[names[1]])])
        choices = Choices(NEW_DOCUMENT, companies=[CompanyChoice(name=names[0], company_id="new")])
        filing = apply_plan(self.archive, OWNER, self.plan(record, raw, choices))
        stored = self.archive.snapshot(OWNER)
        self.assertEqual(len(filing.company_ids), 1)
        self.assertEqual(stored.products[filing.product_id].manufacturer_ids, filing.company_ids)

    def test_only_what_the_agent_proposed_can_be_chosen(self) -> None:
        raw = _known(candidates=[candidate_entry("D-0001", "different")], outcome="unsure", document_id=None)
        for act in (LINK_EXISTING, ADD_REVISION):
            with self.assertRaises(FilingRefusedError):
                self.plan(_incoming(), raw, Choices(act, "D-0001", companies=list(self.CHOICE)))
        with self.assertRaisesRegex(FilingRefusedError, "not a proposed product"):
            self.plan(_incoming(), raw, Choices(NEW_DOCUMENT, product_id="P-0001", companies=list(self.CHOICE)))
        with self.assertRaisesRegex(FilingRefusedError, "Choose a company"):
            self.plan(_incoming(), _known(), Choices(NEW_DOCUMENT))

    def test_adding_a_revision_after_unsure_warns(self) -> None:
        choices = Choices(ADD_REVISION, "D-0001", companies=list(self.CHOICE))
        self.assertIn("unsure", self.plan(_incoming(), _known(outcome="unsure"), choices).to_dict()["warning"])
        self.assertEqual(self.plan(_incoming(), _known(), choices).to_dict()["warning"], "")

    def test_the_same_file_is_never_written_twice(self) -> None:
        record = _incoming(**SEALER)
        raw = proposal("no_match", companies=[company_entry(ADHESIVES, "C-0001")])
        choices = Choices(NEW_DOCUMENT, companies=list(self.CHOICE))
        apply_plan(self.archive, OWNER, self.plan(record, raw, choices))
        with self.assertRaisesRegex(FilingRefusedError, "already on record"):
            self.plan(record, raw, choices, record_id="r2")

    def test_a_record_is_filed_once_and_a_stale_plan_is_refused(self) -> None:
        link = Choices(LINK_EXISTING, "D-0001")
        stale = self.plan(_incoming(), _known(), link, record_id="r2")
        apply_plan(self.archive, OWNER, self.plan(_incoming(), _known(), link))
        with self.assertRaises(ArchiveChangedError):
            apply_plan(self.archive, OWNER, stale)
        with self.assertRaises(ArchiveChangedError):
            apply_plan(self.archive, OWNER, self.plan(_incoming(), _known(), link))
        self.assertEqual(self.archive.filings("other"), {})


class _Manager:
    """What the app needs to run a comparison: its store, data folder, preferences and model."""

    def __init__(self, store: AppStore, data_dir: Path) -> None:
        self.store = store
        self.settings = type("Settings", (), {"data_dir": data_dir})()
        self.reply: dict = {}

    def run_preferences(self) -> dict:
        return {}

    def model_for_one_call(self, budget_usd: float, *, no_cap: bool) -> FakeModel:
        return FakeModel(replies=[action("submit", proposal=self.reply)], model_name="gemini-3.8-flash")


class KitFilingTest(_Base):
    """A kit document holds its parts' documents, so code keeps the parts first."""

    MAKER = "Invented Resins Ltd"

    def setUp(self) -> None:
        super().setUp()
        folder = Path(self.archive.db_path).parent
        self.data_dir = folder / "data"
        self.store = AppStore(folder / "app.sqlite")
        self.addCleanup(self.store.close)
        self.manager = _Manager(self.store, self.data_dir)
        self.kit = self._row("kit", "Kit", "Twin Test Resin", cover_pages=[1])
        self.parts = [self._row("a", "Component", "Twin Test Resin Part A"),
                      self._row("b", "Component", "Twin Test Resin Part B")]

    def _row(self, key: str, role: str, title: str, cover_pages: list[int] | None = None) -> str:
        record = {
            "doc_type": "SDS", "container": "Kit", "title": {"value": title},
            "manufacturers": [{"value": self.MAKER}], "jurisdiction": {"value": "United Kingdom"},
            "languages": [{"value": "English"}], "revision_date": {"value": "03/04/2024"},
            "kit_role": role, "kit_id": "KIT-made-up", "kit_cover_pages": cover_pages or [],
        }
        self.store.upsert_synced_review_record(
            record_id=key, run_id="run1", user_id=OWNER, unit_key=key, seq=1, file_id="f1", file_name="kit.pdf",
            page_from=1, page_to=2, record_json=json.dumps(record), system_status="Needs Review",
            flagged_checks_json="[]", now_iso="2026-01-01T00:00:00+00:00",
        )
        return key

    def _approve(self, *record_ids: str) -> None:
        for record_id in record_ids:
            row = self.store.get_review_record(record_id, OWNER)
            self.store.update_review_record_cas(
                record_id=record_id, user_id=OWNER, expected_version=row["version"],
                current_record_json=row["current_record_json"], lifecycle="Approved",
                flagged_checks_json="[]", last_note="checked", now_iso="2026-01-01T00:00:00+00:00",
                event_type="lifecycle",
            )

    def _where(self, record_id: str) -> dict:
        return {"data_dir": self.data_dir, "record_id": record_id, "user_id": OWNER}

    def _file(self, record_id: str):
        self.manager.reply = proposal("no_match", companies=[company_entry(self.MAKER)])
        compare_record(self.manager, self.archive, record_id=record_id, user_id=OWNER, no_cap=True)
        choices = Choices(NEW_DOCUMENT, companies=[CompanyChoice(name=self.MAKER, company_id="new")])
        token = prepare_filing(self.store, self.archive, choices=choices, **self._where(record_id))["token"]
        return create_filing(self.store, self.archive, choices=choices, token=token, **self._where(record_id))

    def test_the_kit_waits_for_its_parts_and_then_holds_their_documents(self) -> None:
        self._approve(self.kit, self.parts[0])
        self._file(self.parts[0])
        view = get_matching(self.store, self.archive, **self._where(self.kit))
        self.assertEqual(view["blocked_reason"], "Approve and file every part of this kit first.")
        with self.assertRaises(ReviewValidationError):
            self._file(self.kit)
        self._approve(self.parts[1])
        held = [self._file(self.parts[1]).document_id]
        first = self.archive.filings(SHARED_OWNER)[self.parts[0]].document_id
        filing = self._file(self.kit)
        revision = self.archive.snapshot(SHARED_OWNER).documents[filing.document_id].revisions[0]
        self.assertEqual((revision.component_ids, revision.cover_pages), ([first, *held], [1]))
        self.assertEqual(revision.revision_date, "03/04/2024")
        self.assertTrue(filing.verified)


if __name__ == "__main__":
    unittest.main()

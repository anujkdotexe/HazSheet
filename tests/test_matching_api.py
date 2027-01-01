"""Matching routes: sign-in, ownership, approval before creation, verification and the activity log."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import AppSettings, create_app
from app.api.store import AppStore
from sds_core.matching.settings import SHARED_OWNER
from sds_core.runtime.model import FakeModel
from tests.matching_fixtures import (
    FilingModel,
    candidate_entry,
    company_entry,
    proposal,
    reply,
    sds_lines,
    write_pdf,
)

COMPANY = "Harbour Test Adhesives Ltd"
ADDRESS = ["4 Sample Wharf", "Testford TF4 2ZZ", "United Kingdom", "Tel: +44 1000 555010",
           "sds@harbour-adhesives.example"]
SHEET = ("Harbour Bond 200", "HB-200", "SDS-1001", COMPANY)
DATE = "25/05/2024"
REVISION = proposal(
    "new_revision", document_id="D-0001", candidates=[candidate_entry("D-0001")],
    companies=[company_entry(COMPANY, "C-0001")],
)
ORIGIN = {"Origin": "http://127.0.0.1:8000"}


class MatchingApiTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        data_dir = self.root / "data"
        data_dir.mkdir()
        self.pdf = self.root / "harbour.pdf"
        write_pdf(self.pdf, sds_lines(*SHEET[:3], COMPANY, ADDRESS, DATE))
        with AppStore(data_dir / "app.sqlite") as store:
            store.set_password("owner", "correct-horse-battery")
            store.set_password("other", "second-user-password")
        ledger = self.root / "ledger.jsonl"

        def fake() -> FakeModel:
            model = FilingModel(replies=[reply(*SHEET, DATE)], model_name="gemini-3.8-flash")
            model.ledger_path = ledger
            model.proposed = REVISION
            return model

        self.app = create_app(AppSettings(port=8000, data_dir=data_dir), model_factory=fake)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8000", headers=ORIGIN)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self._sign_in("owner", "correct-horse-battery")
        self.record_id = self._record()

    def _sign_in(self, user: str, password: str) -> None:
        response = self.client.post("/api/session", json={"user_id": user, "password": password})
        self.assertEqual(response.status_code, 200, response.text)

    def _record(self) -> str:
        batch = self.client.post("/api/batches").json()["batch_id"]
        files = [("files", (self.pdf.name, self.pdf.read_bytes(), "application/pdf"))]
        self.client.post(f"/api/batches/{batch}/files", files=files)
        run_id = self.client.post(f"/api/batches/{batch}/run", json={"confirm": True}).json()["run_id"]
        deadline = time.monotonic() + 20.0
        while self.client.get(f"/api/runs/{run_id}").json()["status"] == "running":
            self.assertLess(time.monotonic(), deadline, "run did not finish")
            time.sleep(0.05)
        records = self.client.get(f"/api/runs/{run_id}/review-records").json()["records"]
        return records[0]["record_id"]

    def _approve(self) -> None:
        url = f"/api/records/{self.record_id}"
        version = self.client.post(f"{url}/open").json()["version"]
        done = self.client.post(
            f"{url}/lifecycle", json={"lifecycle": "Approved", "note": "checked", "version": version}
        )
        self.assertEqual(done.status_code, 200, done.text)

    def _matching(self) -> dict:
        response = self.client.get(f"/api/records/{self.record_id}/matching")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _compare(self) -> dict:
        response = self.client.post(f"/api/records/{self.record_id}/matching/compare", json={"no_cap": True})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _post(self, step: str, **body: object):
        return self.client.post(f"/api/records/{self.record_id}/matching/{step}", json=body)

    def _choices(self) -> dict:
        return {"action": "add_revision", "document_id": "D-0001",
                "companies": [{"name": COMPANY, "company_id": "C-0001"}]}

    def test_compare_prepare_approve_create_verify(self) -> None:
        self.assertIn("Approve the record", self._matching()["blocked_reason"])
        self.assertEqual(self._post("prepare", **self._choices()).status_code, 409)
        self._approve()
        self.assertIsNone(self._matching()["reference"])  # reading the view never calls a model
        self.assertEqual(self._post("prepare", **self._choices()).status_code, 409)
        before = FilingModel.comparisons
        self._compare()
        view = self._compare()
        self.assertEqual(FilingModel.comparisons, before + 1)  # the saved proposal is not paid for twice
        self.assertEqual(view["reference"]["outcome"], "new_revision")
        self.assertEqual(view["companies"][0]["outcome"], "proposed")
        prepared = self._post("prepare", **self._choices())
        self.assertEqual(prepared.status_code, 200, prepared.text)
        self.assertEqual(self.client.get("/api/archive").json()["documents"][0]["revisions"].__len__(), 1)

        other_choices = {**self._choices(), "action": "link_existing"}
        self.assertEqual(self._post("create", **other_choices, token=prepared.json()["token"]).status_code, 409)
        created = self._post("create", **self._choices(), token=prepared.json()["token"])
        self.assertEqual(created.status_code, 200, created.text)
        self.assertTrue(created.json()["verified"])
        self.assertEqual(len(self.client.get("/api/archive").json()["documents"][0]["revisions"]), 2)
        self.assertEqual(self._matching()["filing"]["document_id"], "D-0001")
        self.assertEqual(self._post("create", **self._choices(), token=prepared.json()["token"]).status_code, 409)

        entries, _ = self.app.state.store.list_activity(user="owner", limit=50)
        actions = [e["action"] for e in entries]
        self.assertIn("record_prepared", actions)
        self.assertEqual(actions.count("record_filed"), 1)

    def test_an_exact_match_is_proposed_without_the_model_and_still_needs_a_person(self) -> None:
        self._approve()
        self._compare()
        prepared = self._post("prepare", **self._choices()).json()
        self.assertEqual(self._post("create", **self._choices(), token=prepared["token"]).status_code, 200)
        self.record_id = self._record()  # the same file again
        self._approve()
        before = FilingModel.comparisons
        view = self._compare()
        self.assertEqual(FilingModel.comparisons, before)
        self.assertEqual(view["reference"]["outcome"], "existing_document")
        self.assertIn("Exact match found without the model.", view["reference"]["reasons"])
        self.assertEqual(view["allowed_documents"], ["D-0001"])
        self.assertIsNone(view["filing"])  # proposed, not written
        link = {"action": "link_existing", "document_id": "D-0001"}
        token = self._post("prepare", **link).json()["token"]
        self.assertEqual(self._post("create", **link, token=token).status_code, 200)

    def test_routes_need_a_session_and_keep_users_apart(self) -> None:
        self._approve()
        self._compare()
        token = self._post("prepare", **self._choices()).json()["token"]
        self.client.cookies.clear()
        for url in ("/api/archive", f"/api/records/{self.record_id}/matching"):
            self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self._post("create", **self._choices(), token=token).status_code, 401)
        self._sign_in("other", "second-user-password")
        self.assertEqual(self.client.get(f"/api/records/{self.record_id}/matching").status_code, 404)
        self.assertEqual(self._post("prepare", **self._choices()).status_code, 404)
        self.assertEqual(self._post("create", **self._choices(), token=token).status_code, 404)
        self.assertEqual(self.client.get("/api/archive").json()["records"], [])

    def test_an_edit_after_preparing_stops_the_creation(self) -> None:
        self._approve()
        self._compare()
        token = self._post("prepare", **self._choices()).json()["token"]
        url = f"/api/records/{self.record_id}"
        version = self.client.get(url).json()["version"]
        edited = self.client.post(f"{url}/edit", json={"field": "version_number", "value": "9", "version": version})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(self._post("create", **self._choices(), token=token).status_code, 409)

    def test_the_archive_is_shared_and_says_who_filed(self) -> None:
        self._approve()
        self._compare()
        token = self._post("prepare", **self._choices()).json()["token"]
        self._post("create", **self._choices(), token=token)
        self.client.cookies.clear()
        self._sign_in("other", "second-user-password")
        overview = self.client.get("/api/archive").json()
        self.assertTrue(overview["shared"])
        filed = {d["document_id"]: d["filed_by"] for d in overview["documents"]}
        self.assertEqual(filed["D-0001"], "owner")

    def test_an_edit_makes_the_saved_comparison_out_of_date(self) -> None:
        self._approve()
        self.assertIsNotNone(self._compare()["reference"])
        url = f"/api/records/{self.record_id}"
        version = self.client.get(url).json()["version"]
        self.client.post(f"{url}/edit", json={"field": "jurisdiction", "value": "Germany", "version": version})
        self.assertIsNone(self._matching()["reference"])

    def test_delete_my_data_keeps_the_shared_archive(self) -> None:
        self._approve()
        self._compare()
        token = self._post("prepare", **self._choices()).json()["token"]
        self._post("create", **self._choices(), token=token)
        self.assertEqual(self.client.post("/api/settings/delete-data", json={"confirm": True}).status_code, 200)
        self.assertEqual(self.app.state.archive.filings("owner"), {})
        self.assertIn(self.record_id, self.app.state.archive.filings(SHARED_OWNER))


if __name__ == "__main__":
    unittest.main()

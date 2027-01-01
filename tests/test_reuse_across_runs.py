"""The same file uploaded again in a later run takes the same user's earlier rows, without the model. Made up only."""

from __future__ import annotations

import time
import unittest
from unittest.mock import patch

from tests import test_matching_api as api
from tests.matching_fixtures import FilingModel


class ReuseAcrossRunsTests(unittest.TestCase):
    """Borrows the made-up app of the matching tests: one sheet already read for the owner."""

    _sign_in = api.MatchingApiTest._sign_in
    _record = api.MatchingApiTest._record
    _approve = api.MatchingApiTest._approve

    def setUp(self) -> None:
        self.calls = 0
        generate = FilingModel.generate

        def counted(model, *args, **kwargs):
            self.calls += 1
            return generate(model, *args, **kwargs)

        patcher = patch.object(FilingModel, "generate", counted)
        patcher.start()
        self.addCleanup(patcher.stop)
        api.MatchingApiTest.setUp(self)
        self.first_calls, self.calls = self.calls, 0
        self.assertGreater(self.first_calls, 0)

    def _get(self, record_id: str) -> dict:
        response = self.client.get(f"/api/records/{record_id}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _run_of(self, record_id: str) -> str:
        return self._get(record_id)["run_id"]

    def _again(self) -> dict:
        """The same bytes uploaded in a new run by whoever is signed in."""
        return self._get(self._record())

    def test_a_second_run_takes_the_earlier_rows_and_keeps_the_correction(self) -> None:
        first = self._get(self.record_id)
        edited = self.client.post(
            f"/api/records/{self.record_id}/edit",
            json={"field": "title", "value": "Harbour Bond 200 Corrected", "version": first["version"]},
        )
        self.assertEqual(edited.status_code, 200, edited.text)

        second = self._again()

        self.assertEqual(self.calls, 0)
        self.assertNotEqual(second["run_id"], first["run_id"])
        record = second["current_record"]
        self.assertEqual((record["case_type"], record["status"]), ("Repeat", "Needs Review"))
        self.assertEqual(record["title"]["value"], "Harbour Bond 200 Corrected")
        reason = f"Same file as harbour.pdf in run {first['run_id']}: its rows were taken without reading it again"
        self.assertEqual(record["review_reasons"], [reason])
        positions = self.client.get(f"/api/records/{second['record_id']}/positions")
        self.assertEqual(positions.status_code, 200, positions.text)

        compared = self.client.get(f"/api/records/{second['record_id']}/compare")
        self.assertEqual(compared.status_code, 200, compared.text)
        self.assertIn(first["run_id"], compared.json()["other_file_missing_reason"])

    def test_the_latest_earlier_result_is_taken_and_names_only_its_own_source(self) -> None:
        second = self._again()
        third = self._again()

        self.assertEqual(self.calls, 0)
        reasons = third["current_record"]["review_reasons"]
        self.assertEqual(len(reasons), 1, reasons)
        self.assertIn(second["run_id"], reasons[0])

    def test_another_user_does_not_get_the_rows(self) -> None:
        self._sign_in("other", "second-user-password")

        theirs = self._again()

        self.assertGreater(self.calls, 0)
        self.assertNotEqual(theirs["current_record"]["case_type"], "Repeat")

    def test_other_instructions_send_the_file_to_the_agent(self) -> None:
        with patch("sds_core.runtime.run.context.effective_prompt_version", return_value="brain-v0"):
            second = self._again()

        self.assertGreater(self.calls, 0)
        self.assertNotEqual(second["current_record"]["case_type"], "Repeat")

    def test_a_run_that_did_not_finish_is_not_taken(self) -> None:
        self.app.state.run_manager._store.update_run_status(self._run_of(self.record_id), "stopped", "made up")

        self._again()

        self.assertGreater(self.calls, 0)

    def test_running_one_file_again_reads_it(self) -> None:
        second = self._again()
        run_id, record = second["run_id"], second["current_record"]
        url = f"/api/runs/{run_id}/files/{second['file_id']}/rerun"
        started = self.client.post(url, json={"confirm": True, "no_cap": True})
        self.assertEqual(started.status_code, 202, started.text)
        deadline = time.monotonic() + 20.0
        while self.client.get(f"/api/runs/{run_id}").json()["status"] == "running":
            self.assertLess(time.monotonic(), deadline, "re-run did not finish")
            time.sleep(0.05)

        self.assertGreater(self.calls, 0, record)


if __name__ == "__main__":
    unittest.main()

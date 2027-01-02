"""The serverless site: any instance answers, on SQLite in place of Postgres and a fake Redis. Made up only."""

from __future__ import annotations

import io
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import openpyxl
from starlette.testclient import TestClient

from app.api.public import client_address, load_public_settings
from app.api.samples import load_samples
from app.api.settings import AppSettings
from app.cloud.redis import SpendMeter
from app.cloud.server import CloudSite
from app.cloud.workspace import WorkspaceStore

ROOT = Path(__file__).resolve().parents[1]
HOST = "hazsheet.example.org"


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, int] = {}
        self.down = False

    def post(self, url, headers, timeout, json):  # noqa: A002
        if self.down:
            raise OSError("down")
        results = []
        for name, key, *rest in json:
            if name == "GET":
                results.append(self.values.get(key))
            elif name == "EXPIRE":
                results.append(1)
            else:
                step = {"INCR": 1, "INCRBY": 1, "DECRBY": -1}[name]
                self.values[key] = self.values.get(key, 0) + step * (rest[0] if rest else 1)
                results.append(self.values[key])
        return mock.Mock(json=lambda: [{"result": value} for value in results], raise_for_status=lambda: None)


class CloudCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.redis = FakeRedis()
        env = {
            "KV_REST_API_URL": "https://kv.example.org", "KV_REST_API_TOKEN": "made-up",
            "HAZSHEET_PUBLIC": "1", "HAZSHEET_PUBLIC_HOST": HOST,
            "SDS_MONTHLY_LEDGER_PATH": str(self.folder / "ledger.jsonl"), "VERCEL": "1",
        }
        for patcher in (
            mock.patch.dict(os.environ, env),
            mock.patch("app.cloud.redis.httpx.post", self.redis.post),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = time.time()
        database = self.folder / "postgres_stand_in.db"
        self.store = WorkspaceStore(lambda: sqlite3.connect(database), placeholder="?", clock=lambda: self.now)
        self.cookies: dict[str, str] = {}
        self.instances = 0

    def instance(self, name: str = "") -> CloudSite:
        # a new instance starts with an empty disk of its own
        self.instances += 1
        name = name or f"instance{self.instances}"
        settings = AppSettings(port=8000, data_dir=self.folder / "unused", web_dist_dir=self.folder / "no_web")
        return CloudSite(
            self.store, load_public_settings(), root=self.folder / name, settings=settings,
        )

    def request(self, method: str, path: str, *, site: CloudSite | None = None, **kwargs):
        """One request. Without a site, a new cold instance serves it."""
        client = TestClient(site or self.instance(), base_url=f"https://{HOST}", cookies=self.cookies)
        headers = {"Origin": f"https://{HOST}", "X-Vercel-Forwarded-For": "203.0.113.7", **kwargs.pop("headers", {})}
        response = client.request(method, path, headers=headers, **kwargs)
        self.cookies.update(response.cookies)
        return response

    def upload_sample(self, sample_id: str = "clean") -> str:
        sample = next(s for s in load_samples() if s.id == sample_id)
        batch_id = self.request("POST", "/api/batches", json={}).json()["batch_id"]
        content = (ROOT / sample.folder / sample.file_name).read_bytes()
        uploaded = self.request(
            "POST", f"/api/batches/{batch_id}/files",
            files={"files": (sample.file_name, content, "application/pdf")},
        )
        self.assertEqual(201, uploaded.status_code, uploaded.text)
        return batch_id


class CloudSiteTest(CloudCase):
    def test_a_visit_and_a_run_served_by_a_new_instance_every_time(self) -> None:
        self.assertEqual(401, self.request("GET", "/api/session").status_code)
        self.assertEqual(200, self.request("POST", "/api/session/visitor").status_code)
        self.assertEqual(200, self.request("GET", "/api/session").status_code)
        batch_id = self.upload_sample("review")
        started = self.request("POST", f"/api/batches/{batch_id}/run", json={"confirm": True})
        self.assertEqual(202, started.status_code, started.text)
        self.assertTrue(started.json()["needs_drive"])
        run_id = started.json()["run_id"]
        waiting = self.request("GET", f"/api/runs/{run_id}").json()
        self.assertEqual("running", waiting["status"])

        done = self.request("POST", f"/api/runs/{run_id}/drive")
        self.assertEqual(200, done.status_code, done.text)
        self.assertEqual("finished", self.request("GET", f"/api/runs/{run_id}").json()["status"])
        records = self.request("GET", f"/api/runs/{run_id}/records").json()
        self.assertEqual(["Needs Review"], [record["status"] for record in records["records"]])
        self.assertEqual(409, self.request("POST", f"/api/runs/{run_id}/drive").status_code)
        record_id = records["review_records"][0]["record_id"]
        self.assertEqual(200, self.request("POST", f"/api/records/{record_id}/open").status_code)
        self.assertEqual(200, self.request("GET", f"/api/records/{record_id}").status_code)

    def test_another_instance_answers_polls_and_stops_while_a_run_is_done(self) -> None:
        self.request("POST", "/api/session/visitor")
        batch_id = self.upload_sample("kit")
        run_id = self.request("POST", f"/api/batches/{batch_id}/run", json={"confirm": True}).json()["run_id"]
        slow = tuple(replace(sample, seconds_per_step=1.5) for sample in load_samples())
        driver, other = self.instance("driver"), self.instance("other")
        answers = {}
        with mock.patch("app.api.samples.load_samples", lambda: slow), \
                mock.patch("app.api.runs.load_samples", lambda: slow):
            thread = threading.Thread(
                target=lambda: answers.update(drive=self.request("POST", f"/api/runs/{run_id}/drive", site=driver))
            )
            thread.start()
            time.sleep(2.5)
            answers["poll"] = self.request("GET", f"/api/runs/{run_id}", site=other)
            answers["change"] = self.request("POST", "/api/batches", json={}, site=other)
            answers["stop"] = self.request("POST", f"/api/runs/{run_id}/stop", site=other)
            thread.join(60)
        self.assertEqual(200, answers["drive"].status_code, answers["drive"].text)
        self.assertEqual("running", answers["poll"].json()["status"], answers["poll"].text)
        self.assertEqual(409, answers["change"].status_code)
        self.assertTrue(answers["stop"].json()["stop_requested"])
        self.assertEqual("stopped", answers["drive"].json()["status"])
        self.assertEqual("stopped", self.request("GET", f"/api/runs/{run_id}").json()["status"])

    def test_a_run_whose_request_died_is_shown_as_interrupted(self) -> None:
        self.request("POST", "/api/session/visitor")
        batch_id = self.upload_sample()
        run_id = self.request("POST", f"/api/batches/{batch_id}/run", json={"confirm": True}).json()["run_id"]
        self.assertTrue(self.store.claim(self.cookies["hz_workspace"], 300))
        self.now += 301
        self.assertEqual("interrupted", self.request("GET", f"/api/runs/{run_id}").json()["status"])

    def test_a_visit_and_its_files_are_deleted_when_it_expires(self) -> None:
        self.request("POST", "/api/session/visitor")
        self.upload_sample()
        self.now += 3601
        self.assertEqual(401, self.request("GET", "/api/session").status_code)
        self.assertEqual(1, self.store.purge_expired())
        database = sqlite3.connect(self.folder / "postgres_stand_in.db")
        self.addCleanup(database.close)
        self.assertEqual(0, database.execute("SELECT COUNT(*) FROM hz_file").fetchone()[0])

    def test_the_purge_address_needs_the_secret(self) -> None:
        self.assertEqual(404, self.request("GET", "/api/cron/purge").status_code)
        with mock.patch.dict(os.environ, {"CRON_SECRET": "made-up-secret"}):
            answer = self.request("GET", "/api/cron/purge", headers={"Authorization": "Bearer made-up-secret"})
        self.assertEqual({"purged": 0}, answer.json())

    def test_without_redis_nothing_that_counts_is_allowed(self) -> None:
        self.redis.down = True
        self.assertEqual(503, self.request("POST", "/api/session/visitor").status_code)


class ReviewFindingTest(CloudCase):
    def run_once(self, sample_id: str = "review") -> str:
        batch_id = self.upload_sample(sample_id)
        run_id = self.request("POST", f"/api/batches/{batch_id}/run", json={"confirm": True}).json()["run_id"]
        self.assertEqual(200, self.request("POST", f"/api/runs/{run_id}/drive").status_code)
        return run_id

    def test_a_visitor_is_shown_no_spend_or_cap(self) -> None:
        self.request("POST", "/api/session/visitor")
        run_id = self.run_once()
        keys = ("spend_usd", "spend_inr", "budget_usd")
        progress = self.request("GET", f"/api/runs/{run_id}").json()
        listed = self.request("GET", "/api/runs").json()["runs"][0]
        self.assertEqual([None] * 6, [progress[key] for key in keys] + [listed[key] for key in keys])
        exported = self.request("POST", f"/api/runs/{run_id}/export", json={"mode": "everything", "format": "xlsx"})
        self.assertEqual(200, exported.status_code, exported.text[:300])
        book = openpyxl.load_workbook(io.BytesIO(exported.content), read_only=True)
        cells = [str(cell) for sheet in book for row in sheet.iter_rows(values_only=True) for cell in row]
        self.assertNotIn("Spend USD", cells)
        self.assertEqual([], [cell[:90] for cell in cells if "Model asks for review" in cell])  # the doubt says it

    def test_a_forwarding_header_from_the_caller_is_not_believed(self) -> None:
        headers = {"x-forwarded-for": "198.51.100.1", "x-vercel-forwarded-for": "203.0.113.7"}
        self.assertEqual("203.0.113.7", client_address(headers, "10.0.0.1"))
        with mock.patch.dict(os.environ, {"VERCEL": ""}):
            self.assertEqual("10.0.0.1", client_address(headers, "10.0.0.1"))


class SpendMeterTest(CloudCase):
    def test_the_monthly_cap_is_reserved_before_a_run_and_corrected_after(self) -> None:
        meter = SpendMeter(0.5)
        first = meter.reserve(0.25)
        self.assertIsNotNone(meter.reserve(0.25))
        self.assertIsNone(meter.reserve(0.25))
        self.assertFalse(meter.has_room(0.25))
        meter.settle(first, 0.25, 0.01)
        self.assertTrue(meter.has_room(0.23))


if __name__ == "__main__":
    unittest.main()

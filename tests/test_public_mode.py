"""The public site: visitors without admin rights, limits on the shared key, and a visitor's own key."""

import io
import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import pypdfium2 as pdfium
from fastapi.testclient import TestClient

from app.api.app import create_app
from app.api.public import Quota, load_public_settings, purge_visitors
from app.api.samples import load_samples
from app.api.settings import AppSettings
from sds_core.runtime.model import FakeModel

ROOT = Path(__file__).resolve().parents[1]
HOST = "hazsheet.example.org"
ORIGIN = f"https://{HOST}"
SERVER_KEY = "server-secret-key-0123456789abcdef"
OWN_KEY = "AIza-visitor-own-key-0123456789abcdef"
ENV = {"HAZSHEET_PUBLIC": "1", "HAZSHEET_PUBLIC_HOST": HOST, "GEMINI_API_KEY": SERVER_KEY}


def _pdf(pages: int = 1) -> bytes:
    doc = pdfium.PdfDocument.new()
    for _ in range(pages):
        doc.new_page(595, 842)
    out = io.BytesIO()
    doc.save(out)
    doc.close()
    return out.getvalue()


def _model() -> FakeModel:
    model = FakeModel([])
    model.model_name = "gemini-3.8-flash"  # priced, so the monthly cap can be checked
    model.ledger_path = Path(os.environ["SDS_MONTHLY_LEDGER_PATH"])  # the real client has one too
    return model


class PublicModeBase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        env = mock.patch.dict(os.environ, {**ENV, "SDS_MONTHLY_LEDGER_PATH": str(Path(folder.name) / "ledger.jsonl")})
        env.start()
        self.addCleanup(env.stop)
        self.settings = AppSettings(data_dir=Path(folder.name) / "data")
        self.own_keys: list[str] = []

        def own_model(key, run_dir):
            self.own_keys.append(key)
            return _model()

        self.app = create_app(self.settings, model_factory=_model, own_key_model_factory=own_model)
        self.client = TestClient(self.app, base_url=ORIGIN)
        self.client.headers["origin"] = ORIGIN

    def visit(self) -> str:
        response = self.client.post("/api/session/visitor")
        self.assertEqual(200, response.status_code, response.text)
        self.assertIn("Secure", response.headers["set-cookie"])
        return response.json()["user_id"]

    def upload(self, pages: int = 1) -> str:
        batch_id = self.client.post("/api/batches", json={}).json()["batch_id"]
        response = self.client.post(
            f"/api/batches/{batch_id}/files", files={"files": ("made-up.pdf", _pdf(pages), "application/pdf")}
        )
        self.assertEqual(201, response.status_code, response.text)
        return batch_id

    def run_batch(self, batch_id: str, **kwargs):
        response = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True}, **kwargs)
        self.app.state.run_manager.join_all(timeout=60)
        return response

class PublicModeTest(PublicModeBase):
    def test_visitor_is_not_an_admin_and_cannot_sign_in_by_password(self):
        user_id = self.visit()
        self.assertTrue(user_id.startswith("visitor-"))
        self.assertNotEqual("admin", self.app.state.store.get_account(user_id)["role"])
        self.assertEqual(403, self.client.get("/api/admin/users").status_code)
        self.assertEqual(404, self.client.post("/api/session", json={"password": "x" * 20}).status_code)
        self.assertEqual(403, self.client.post("/api/lessons", json={}).status_code)

    def test_visitor_sees_the_run_cap_but_no_site_spend(self):
        self.visit()
        self.assertEqual(403, self.client.get("/api/spend/month").status_code)
        settings = self.client.get("/api/settings").json()
        self.assertEqual(0.25, settings["default_run_budget_usd"])
        self.assertIsNone(settings["monthly_limit_usd"])
        self.assertEqual([], settings["available_profiles"])
        self.assertIsNone(self.client.get("/api/meta").json()["settings"]["monthly_limit_usd"])
        saved = self.client.put("/api/settings", json={"theme": "dark"})
        self.assertIsNone(saved.json()["monthly_limit_usd"], saved.text)

    def test_other_hosts_and_origins_are_refused(self):
        self.visit()
        self.assertEqual(400, self.client.get("/api/public", headers={"host": "evil.example.org"}).status_code)
        bad = self.client.post("/api/batches", json={}, headers={"origin": "https://evil.example.org"})
        self.assertEqual(403, bad.status_code)

    def test_run_limit_per_visitor_then_own_key_still_works(self):
        self.visit()
        limit = self.app.state.run_manager._public.runs_per_visitor_per_day
        for _ in range(limit):
            self.assertEqual(202, self.run_batch(self.upload()).status_code)
        batch_id = self.upload()
        refused = self.run_batch(batch_id)
        self.assertEqual(429, refused.status_code, refused.text)
        own = self.run_batch(batch_id, headers={"X-Gemini-Key": OWN_KEY})
        self.assertEqual(202, own.status_code, own.text)
        self.assertEqual([OWN_KEY], self.own_keys)

    def test_visitor_cannot_choose_or_lift_the_spend_cap(self):
        self.visit()
        batch_id = self.upload()
        response = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True, "budget_usd": 500})
        self.app.state.run_manager.join_all(timeout=60)
        self.assertEqual(202, response.status_code, response.text)
        run = self.client.get(f"/api/runs/{response.json()['run_id']}").json()
        self.assertIsNone(run["budget_usd"])  # a visitor is shown no cost figures
        user_id = self.client.get("/api/session").json()["user_id"]
        stored = self.app.state.run_manager._store.get_run(run["run_id"], user_id)
        self.assertEqual(0.25, stored["budget_usd"])
        self.assertEqual(403, self.client.post(
            f"/api/batches/{self.upload()}/run", json={"confirm": True, "no_cap": True}
        ).status_code)
        self.assertEqual(5.0, self.app.state.run_manager._effective_monthly_limit())

    def test_page_and_file_limits(self):
        self.visit()
        refused = self.run_batch(self.upload(pages=6))
        self.assertEqual(400, refused.status_code, refused.text)
        self.assertIn("more than 5 pages", refused.text)
        batch_id = self.upload()
        second = self.client.post(
            f"/api/batches/{batch_id}/files", files={"files": ("two.pdf", _pdf(2), "application/pdf")}
        )
        self.assertNotEqual(200, second.status_code, second.text)

    def test_keys_never_reach_a_reply_or_the_disk(self):
        self.visit()
        batch_id = self.upload()
        replies = [self.run_batch(batch_id, headers={"X-Gemini-Key": OWN_KEY})]
        run_id = replies[0].json()["run_id"]
        for path in ("/api/public", "/api/session", "/api/settings", "/api/runs", f"/api/runs/{run_id}"):
            replies.append(self.client.get(path))
        seen = "".join(r.text + str(r.headers) for r in replies).encode()
        seen += b"".join(p.read_bytes() for p in self.settings.data_dir.rglob("*") if p.is_file())
        self.assertNotIn(OWN_KEY.encode(), seen)
        self.assertNotIn(SERVER_KEY.encode(), seen)
        bad = self.run_batch(self.upload(), headers={"X-Gemini-Key": "bad key!"})
        self.assertEqual(400, bad.status_code)
        self.assertNotIn("bad key!", bad.text)

    def test_old_visitor_data_is_cleared(self):
        user_id = self.visit()
        self.run_batch(self.upload())
        self.assertEqual(0, purge_visitors(self.app.state, 60))
        later = datetime.now(UTC) + timedelta(minutes=61)
        self.assertEqual(1, purge_visitors(self.app.state, 60, now=later))
        self.assertEqual([], list((self.settings.data_dir / "runs").glob("*/state.sqlite")))
        self.assertEqual(401, self.client.get("/api/runs").status_code)
        self.assertFalse(self.app.state.store.get_account(user_id)["active"])


class SampleRunTest(PublicModeBase):
    def setUp(self):
        super().setUp()
        quick = tuple(replace(sample, seconds_per_step=0) for sample in load_samples())
        patcher = mock.patch("app.api.samples.load_samples", lambda: quick)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_sample(self, sample) -> dict:
        batch_id = self.client.post("/api/batches", json={}).json()["batch_id"]
        content = (ROOT / sample.folder / sample.file_name).read_bytes()
        self.client.post(
            f"/api/batches/{batch_id}/files", files={"files": (sample.file_name, content, "application/pdf")}
        )
        response = self.run_batch(batch_id)
        self.assertEqual(202, response.status_code, response.text)
        return self.client.get(f"/api/runs/{response.json()['run_id']}").json()

    def test_samples_replay_without_a_model_and_a_repeat_comes_from_the_cache(self):
        self.visit()
        statuses = {}
        for sample in load_samples():
            first = self.run_sample(sample)
            self.assertEqual(("sample-replay", "finished", False),
                             (first["model_name"], first["status"], first["from_cache"]), first)
            records = self.client.get(f"/api/runs/{first['run_id']}/records").json()["records"]
            statuses[sample.id] = sorted(record["status"] for record in records)
        self.assertEqual(
            {"clean": ["Ready"], "review": ["Needs Review"], "kit": ["Needs Review", "Ready", "Ready"]}, statuses
        )
        with mock.patch("app.api.samples.SampleModel.generate", side_effect=AssertionError("replayed")):
            again = self.run_sample(load_samples()[0])
        self.assertEqual(("finished", True), (again["status"], again["from_cache"]), again)
        self.assertEqual([], self.own_keys)

    def test_the_downloads_are_the_files_the_server_knows(self):
        for sample in load_samples():
            served = ROOT / "web" / "public" / "sample" / sample.file_name
            self.assertEqual((ROOT / sample.folder / sample.file_name).read_bytes(), served.read_bytes())


class LimitTest(unittest.TestCase):
    def test_six_a_minute_for_one_address(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"KV_REST_API_URL": ""}):
            quota = Quota(Path(folder) / "q.json")
            self.assertEqual([False] * 6 + [True], [quota.too_fast("203.0.113.9", 6) for _ in range(7)])
            self.assertFalse(quota.too_fast("203.0.113.10", 6))

    def test_redis_counts_are_used_when_set_up_and_hold_no_address(self):
        counts: dict[str, int] = {}

        def post(url, headers, timeout, json):  # noqa: A002
            key = json[0][1]
            counts[key] = counts.get(key, 0) + 1
            return mock.Mock(json=lambda: [{"result": counts[key]}, {"result": 1}], raise_for_status=lambda: None)

        env = {"KV_REST_API_URL": "https://kv.example.org", "KV_REST_API_TOKEN": "made-up"}
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, env), \
                mock.patch("app.cloud.redis.httpx.post", post):
            first, second = Quota(Path(folder) / "a.json"), Quota(Path(folder) / "b.json")  # two instances
            self.assertIsNone(first.take("run", "203.0.113.9", per_address=1, total=5))
            self.assertEqual("address", second.take("run", "203.0.113.9", per_address=1, total=5))
            self.assertNotIn("203.0.113", "".join(counts))


class PublicPiecesTest(unittest.TestCase):
    def test_off_unless_asked_and_needs_a_host(self):
        self.assertIsNone(load_public_settings({}))
        with self.assertRaises(ValueError):
            load_public_settings({"HAZSHEET_PUBLIC": "1"})

    def test_daily_counts_reset_and_store_no_address(self):
        with tempfile.TemporaryDirectory() as folder:
            day = [datetime(2027, 1, 2, tzinfo=UTC)]
            quota = Quota(Path(folder) / "q.json", clock=lambda: day[0])
            self.assertIsNone(quota.take("run", "203.0.113.9", per_address=1, total=2))
            self.assertEqual("address", quota.take("run", "203.0.113.9", per_address=1, total=2))
            self.assertIsNone(quota.take("run", "203.0.113.10", per_address=1, total=2))
            self.assertEqual("total", quota.take("run", "203.0.113.11", per_address=1, total=2))
            self.assertNotIn("203.0.113", (Path(folder) / "q.json").read_text(encoding="utf-8"))
            day[0] += timedelta(days=1)
            self.assertIsNone(quota.take("run", "203.0.113.9", per_address=1, total=2))
            json.loads((Path(folder) / "q.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

"""After "Delete my data" nothing of the file or product names is left in the bytes the app keeps. Made-up data."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.api import create_app
from app.api.settings import AppSettings
from app.api.store import AppStore
from sds_core.matching.archive import MockArchive
from tests.agent_replies import AgentModel
from tests.test_export import _make_pdf_bytes, _reply_json, _sds_page, _wait_run_done
from tests.test_run_budget import _AppClient

PRODUCT = "Zzqx Vanishing Solvent"
FILE_NAME = "zzqx_private_name.pdf"


def _holding(folder: Path) -> list[str]:
    """Every kept file whose raw bytes still spell one of the names."""
    return sorted(
        f"{path.relative_to(folder)}: {word}"
        for path in folder.rglob("*") if path.is_file()
        for word in ("zzqx",)
        if word.encode() in path.read_bytes().lower() or word.encode() in path.name.lower().encode()
    )


class DeleteDataLeavesNoNamesTest(unittest.TestCase):
    def test_names_are_gone_from_the_database_bytes_and_saved_files(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data_dir = Path(tmp) / "data"
            with AppStore(data_dir / "app.sqlite") as store:
                store.set_password("alice", "AlicePass123!")
            replies = [_reply_json(PRODUCT)]
            app = create_app(AppSettings(data_dir=data_dir), model_factory=lambda: AgentModel(list(replies)))
            self.addCleanup(app.state.store.close)
            alice = _AppClient(app)
            alice.sign_in("alice", "AlicePass123!")

            batch = alice.request("POST", "/api/batches").json()["batch_id"]
            alice.request("POST", f"/api/batches/{batch}/files", files=[("files", (FILE_NAME, _make_pdf_bytes([_sds_page(PRODUCT)]), "application/pdf"))])
            run_id = alice.request("POST", f"/api/batches/{batch}/run", json_body={"confirm": True}).json()["run_id"]
            _wait_run_done(alice, run_id)
            app.state.run_manager.join_all()
            self.assertTrue(any(item.startswith("app.sqlite") for item in _holding(data_dir)))

            deleted = alice.request("POST", "/api/settings/delete-data", json_body={"confirm": True})
            self.assertEqual(deleted.status_code, 200, deleted.text)
            self.assertEqual(_holding(data_dir), [])
    def test_a_name_removed_from_the_archive_file_is_overwritten(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            archive = MockArchive(Path(tmp) / "archive.sqlite")
            with archive._connect() as conn:
                conn.execute("INSERT INTO archive_filings VALUES (?, ?, ?)", ("alice", "rec_1", PRODUCT.lower()))
            archive.delete_owner("alice")
            self.assertEqual(_holding(Path(tmp)), [])


if __name__ == "__main__":
    unittest.main()

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sds_core.read.file_finder import find_files


class FileFinderTest(unittest.TestCase):
    def test_found_missing_several_and_unlisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub_a = root / "sub_a"
            sub_b = root / "sub_b" / "nested"
            sub_a.mkdir(parents=True)
            sub_b.mkdir(parents=True)

            (root / "Alpha.PDF").write_bytes(b"%PDF-1.4")
            (sub_a / "beta.pdf").write_bytes(b"%PDF-1.4")
            (sub_a / "dup.pdf").write_bytes(b"%PDF-1.4")
            (sub_b / "DUP.pdf").write_bytes(b"%PDF-1.4")
            (root / "unlisted.pdf").write_bytes(b"%PDF-1.4")

            result = find_files(["alpha", "BETA.pdf", "gamma", "dup.pdf"], root)
            items = result["results"]

            self.assertEqual([item["name"] for item in items], ["alpha", "BETA.pdf", "gamma", "dup.pdf"])

            self.assertEqual(items[0]["status"], "found")
            self.assertEqual(Path(items[0]["path"]).name, "Alpha.PDF")

            self.assertEqual(items[1]["status"], "found")
            self.assertEqual(Path(items[1]["path"]).name, "beta.pdf")

            self.assertEqual(items[2]["status"], "missing")
            self.assertIsNone(items[2]["path"])
            self.assertEqual(items[2]["matches"], [])

            self.assertEqual(items[3]["status"], "several")
            self.assertIsNone(items[3]["path"])
            self.assertEqual(len(items[3]["matches"]), 2)

            all_returned = {p for item in items for p in item["matches"]}
            self.assertNotIn(str(root / "unlisted.pdf"), all_returned)

    def test_missing_folder_raises_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist"
            with self.assertRaises(FileNotFoundError):
                find_files(["a.pdf"], missing)

    def test_file_instead_of_folder_raises_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            file_path = Path(tmp) / "not_a_dir.txt"
            file_path.write_text("hello", encoding="utf-8")
            with self.assertRaises(NotADirectoryError):
                find_files(["a.pdf"], file_path)

    def test_cli_outputs_json_and_errors_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sample.pdf").write_bytes(b"%PDF-1.4")

            proc = subprocess.run(
                [sys.executable, "-m", "sds_core.read.file_finder", str(root), "sample", "missing"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["results"][0]["status"], "found")
            self.assertEqual(payload["results"][1]["status"], "missing")

            bad_proc = subprocess.run(
                [sys.executable, "-m", "sds_core.read.file_finder", str(root / "nope"), "sample"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(bad_proc.returncode, 0)
            err_payload = json.loads(bad_proc.stderr)
            self.assertIn("error", err_payload)


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from pathlib import Path

from sds_core.reference import (
    load_excel_input_headers,
    load_forbidden_patterns,
    load_model_settings,
)


def find_forbidden_matches(root: Path, patterns: tuple) -> list[str]:
    """Return file:line: pattern hits for any forbidden pattern under root."""
    hits: list[str] = []
    for py_file in sorted(root.rglob("*.py")):
        for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), start=1):
            for pat in patterns:
                if pat.search(line):
                    hits.append(f"{py_file.as_posix()}:{lineno}: {pat.pattern}")
    return hits


class ReferenceTest(unittest.TestCase):
    def test_missing_and_malformed_reference_files_raise_clear_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ref_dir = Path(tmp)
            with self.assertRaises(FileNotFoundError):
                load_model_settings(ref_dir)

            (ref_dir / "model_settings.json").write_text("{bad json", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_model_settings(ref_dir)

    def test_default_reference_files_load_non_empty(self) -> None:
        self.assertIn("file name", load_excel_input_headers())
        self.assertTrue(load_forbidden_patterns())

    def test_no_model_names_or_key_patterns_in_sds_core(self) -> None:
        patterns = load_forbidden_patterns()
        hits = find_forbidden_matches(Path("sds_core"), patterns)
        self.assertEqual(hits, [], "Forbidden model/key pattern(s) found:\n" + "\n".join(hits))

    def test_forbidden_pattern_guard_catches_synthetic_matches(self) -> None:
        patterns = load_forbidden_patterns()
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "leak.py"
            sample.write_text('MODEL = "gemini-2.5-flash"\nKEY = "AIzaSyFakeKeyPattern1234567890"\n', encoding="utf-8")
            hits = find_forbidden_matches(Path(tmp), patterns)
            self.assertEqual(len(hits), 2)


if __name__ == "__main__":
    unittest.main()

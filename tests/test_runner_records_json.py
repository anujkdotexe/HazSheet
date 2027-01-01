"""Runner CLI saves <run_dir>/records.json, share export and replay/memory_compare compatible."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sds_core.runtime import runner
from tests.agent_replies import AgentModel


class Task178RunnerRecordsJsonTests(unittest.TestCase):

    def test_runner_cli_aborted_run_writes_no_records_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_pdf = root / "missing.pdf"
            run_dir = root / "aborted"
            with patch("sds_core.runtime.runner.build_model_from_cli_args", return_value=AgentModel([])):
                rc = runner.main([str(missing_pdf), "--run-dir", str(run_dir), "--run-id", "abort", "--model", "local"])
            self.assertEqual(rc, 1)
            self.assertFalse((run_dir / "records.json").exists())


if __name__ == "__main__":
    unittest.main()

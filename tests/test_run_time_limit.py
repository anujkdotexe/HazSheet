"""A run stops at its time limit and says so. Made-up data and a fake model only."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sds_core.runtime.run.summary import TIME_LIMIT_STOP_MESSAGE, run_end_status
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel
from tests.test_export_stop_and_trace import _pdf


class RunTimeLimitTest(unittest.TestCase):
    def test_a_run_past_its_time_limit_stops_without_a_call(self) -> None:
        model = AgentModel(replies=[])
        with tempfile.TemporaryDirectory() as td, patch("sds_core.runtime.run.context.load_max_run_minutes", return_value=-1):
            records = run_extraction([_pdf(Path(td))], model, run_dir=Path(td), db_path=None, trace_path=None)
            summary = json.loads((Path(td) / "run_summary.json").read_text(encoding="utf-8"))
        self.assertEqual([r["status"] for r in records], ["Not Done"])
        self.assertEqual(model.calls, [])
        self.assertEqual(run_end_status(summary), ("stopped", TIME_LIMIT_STOP_MESSAGE))


if __name__ == "__main__":
    unittest.main()

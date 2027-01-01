"""One failed hosted request counts once, wherever it fails."""

from __future__ import annotations

import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Self
from unittest.mock import patch

from sds_core.runtime.model import HostedOpenAIModel, ModelTimeoutError
from sds_core.runtime.models import hosted as model_hosted

_SCHEMA = {"type": "object", "additionalProperties": False, "required": [], "properties": {}}


class _ReadTimesOut:
    """A response that opened but times out while its body is read."""

    def __init__(self) -> None:
        self.headers: dict[str, str] = {}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        raise TimeoutError("read timed out")


class HostedErrorCountTest(unittest.TestCase):
    def _counts(self, behaviour: object, expected: type[BaseException]) -> tuple[int, int]:
        with tempfile.TemporaryDirectory() as tmp:
            model = HostedOpenAIModel(
                base_url="http://127.0.0.1:9",
                api_key="test-key",
                model_name="made-up-model",
                profile="gemini",
                allow_test_host=True,
                ledger_path=Path(tmp) / "ledger.jsonl",
            )
            kwargs = {"side_effect": behaviour} if isinstance(behaviour, BaseException) else {"return_value": behaviour}
            with (
                patch.object(model._opener, "open", **kwargs),
                patch.object(model_hosted, "transient_network_reason", return_value=None),
                self.assertRaises(expected),
            ):
                model.generate([{"role": "user", "content": "Demo"}], response_schema=_SCHEMA)
            return model.http_errors, model.timeouts

    def test_timeout_while_connecting_counts_once(self) -> None:
        self.assertEqual(self._counts(TimeoutError("timed out"), ModelTimeoutError), (1, 1))

    def test_wrapped_timeout_counts_once(self) -> None:
        self.assertEqual(self._counts(urllib.error.URLError(TimeoutError("timed out")), ModelTimeoutError), (1, 1))

    def test_timeout_while_reading_counts_once(self) -> None:
        self.assertEqual(self._counts(_ReadTimesOut(), ModelTimeoutError), (1, 1))

    def test_connection_error_counts_once(self) -> None:
        self.assertEqual(self._counts(urllib.error.URLError(ConnectionRefusedError()), urllib.error.URLError), (1, 0))


if __name__ == "__main__":
    unittest.main()

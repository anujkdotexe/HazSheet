"""Tests that app.api.__main__ exits cleanly with a plain message when the port is in use."""

from __future__ import annotations

import errno
import io
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from app.api import __main__ as api_main


class TestServerPortInUse(unittest.TestCase):
    """Verify starting the server on an occupied port prints one plain line and exits non-zero."""

    def test_port_in_use_prints_plain_message_and_exits_nonzero(self) -> None:
        err_buf = io.StringIO()
        busy_err = OSError(errno.EADDRINUSE, "Address already in use")
        with (
            tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp,
            patch("app.api.__main__.uvicorn.run", side_effect=busy_err),
            redirect_stderr(err_buf),
        ):
            rc = api_main.main(["--port", "8765", "--data-dir", tmp])
        self.assertNotEqual(rc, 0)
        msg = err_buf.getvalue()
        self.assertIn("8765", msg)
        self.assertIn("already in use", msg.lower())
        self.assertNotIn("Traceback", msg)


if __name__ == "__main__":
    unittest.main()

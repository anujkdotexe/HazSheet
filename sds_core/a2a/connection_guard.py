"""HTTP connection handling for refusals: a response sent before the request body was read must not reset the client."""

from __future__ import annotations

import logging
import socket
import time

_LOG = logging.getLogger(__name__)
_DRAIN_SECONDS = 0.5  # longest time spent reading what a refused client sends before closing (see _close_after_rejection)
_DRAIN_MAX_BYTES = 4 * 1048576  # most bytes read and thrown away in that time


class ConnectionGuardMixin:
    """Mixin for a BaseHTTPRequestHandler: tracks whether the body was read and closes cleanly when it was not."""

    def handle_one_request(self) -> None:
        self._parsed = False
        self._body_read = False
        self._drain_after_response = False
        self._connection_header_sent = False
        super().handle_one_request()
        if self._drain_after_response:
            self._close_after_rejection()

    def parse_request(self) -> bool:
        ok = super().parse_request()
        self._parsed = ok
        return ok

    def send_header(self, keyword: str, value: str) -> None:
        if keyword.lower() == "connection":
            self._connection_header_sent = True
        super().send_header(keyword, value)

    def end_headers(self) -> None:
        """Every response, whichever path sent it: one that leaves the request body unread closes cleanly."""
        if self._parsed and not self._body_read and self._request_has_body():
            self._drain_after_response = True
            if not self._connection_header_sent:
                self.send_header("Connection", "close")
            self.close_connection = True
        super().end_headers()

    def _request_has_body(self) -> bool:
        if self.headers.get("Transfer-Encoding") is not None:
            return True
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return False
        try:
            return int(raw_len) != 0
        except ValueError:
            return True

    def _close_after_rejection(self) -> None:
        """Close a connection whose request body was not read, without resetting it.

        A refusal (401, 404, version, 501, 413 and so on) is sent before the body is read, and a client
        such as urllib asks for the connection to close. Closing a socket that holds unread bytes, or that
        is still being sent the body, makes Windows (and sometimes Linux) send a reset, which discards the
        answer the client has not yet read (WinError 10053 / 10054). So: finish the response, signal end of
        data, read and throw away what the client sends (a short time, a small size), then close.
        """
        self.close_connection = True
        try:
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            self._drain_request_body()
        except OSError as exc:  # the client went away or sent nothing more: the connection is closed next either way
            _LOG.debug("A2A refused-request drain ended: %s", exc)

    def _drain_request_body(self) -> None:
        """Read and discard what the client still sends, for at most _DRAIN_SECONDS and _DRAIN_MAX_BYTES."""
        deadline = time.monotonic() + _DRAIN_SECONDS
        remaining_bytes = _DRAIN_MAX_BYTES
        while remaining_bytes > 0:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            self.connection.settimeout(left)
            chunk = self.connection.recv(65536)
            if not chunk:
                break
            remaining_bytes -= len(chunk)

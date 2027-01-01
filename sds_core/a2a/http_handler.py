"""HTTP request handler of the A2A server: the agent card on GET, JSON-RPC on POST."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler
from typing import TYPE_CHECKING, Any

from ..http_security import is_allowed_host_header, is_allowed_origin
from .card import A2A_PROTOCOL_VERSION, build_agent_card
from .connection_guard import ConnectionGuardMixin
from .request_checks import (
    check_content_type_json,
    check_protocol_version,
    decode_rpc_request,
    parse_content_length,
    rpc_method_name,
)
from .rpc_errors import ERR_INTERNAL, ERR_INVALID_REQUEST, ERR_RATE_LIMITED, A2ARpcError

if TYPE_CHECKING:
    from .app import A2AServer

_RPC_PATHS = ("/", "/rpc")
_CARD_PATH = "/.well-known/agent-card.json"


class A2ARequestHandler(ConnectionGuardMixin, BaseHTTPRequestHandler):
    """Serves one A2AServer; make_handler_class binds the server."""

    protocol_version = "HTTP/1.1"
    a2a_server: A2AServer

    def setup(self) -> None:
        super().setup()
        self.request.settimeout(self.a2a_server.request_timeout_seconds)

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(
        self, status_code: int, payload: dict[str, Any], headers: dict[str, str] | None = None
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("A2A-Version", A2A_PROTOCOL_VERSION)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _refuse_over_limit(self) -> bool:
        """Answer 429 and return True when this client address is over the request limit (checked before auth)."""
        wait = self.a2a_server.rate_limiter.check(self.client_address[0])
        if wait is None:
            return False
        message = f"Too many requests; wait {wait} seconds and try again"
        error = {"code": ERR_RATE_LIMITED, "message": message}
        self._send_json(429, {"jsonrpc": "2.0", "id": None, "error": error}, {"Retry-After": str(wait)})
        return True

    def do_GET(self) -> None:
        if self._refuse_over_limit():
            return
        if not self.a2a_server.require_auth and not is_allowed_host_header(
            self.headers.get("Host"), self.a2a_server.port
        ):
            self._send_json(400, {"error": "Invalid Host header"})
            return
        if self.path.split("?", 1)[0] == _CARD_PATH:
            card = build_agent_card(
                self.a2a_server.public_url or self.a2a_server.base_url,
                require_auth=self.a2a_server.require_auth,
            )
            self._send_json(200, card)
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        if self._refuse_over_limit():
            return
        if self.path.split("?", 1)[0] not in _RPC_PATHS:
            self._send_json(404, {"error": "Not found"})
            return
        req_id: Any = None
        try:
            self._check_headers()
            rpc_req = decode_rpc_request(self._read_body())
            req_id = rpc_req.get("id")
            method = rpc_method_name(rpc_req)
            params = rpc_req.get("params") or {}
            result = self.a2a_server.dispatch_rpc(method, params, req_id)
            self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": result})
        except A2ARpcError as exc:
            self._send_rpc_error(exc, req_id)
        except Exception as exc:  # noqa: BLE001
            self._send_json(
                500,
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": ERR_INTERNAL, "message": f"Internal error: {type(exc).__name__}"},
                },
            )

    def _check_headers(self) -> None:
        """Refuse missing bearer token, invalid Host/Origin (in insecure_localhost), non-JSON Content-Type, or unsupported version."""
        if self.a2a_server.require_auth:
            self.a2a_server.verify_bearer(str(self.headers.get("Authorization") or ""))
        else:
            if not is_allowed_host_header(self.headers.get("Host"), self.a2a_server.port):
                raise A2ARpcError(ERR_INVALID_REQUEST, "Invalid Host header", http_status=400)
            if not is_allowed_origin(self.headers.get("Origin"), self.a2a_server.port):
                raise A2ARpcError(ERR_INVALID_REQUEST, "Invalid Origin header", http_status=403)
        check_content_type_json(self.headers.get("Content-Type"))
        parse_content_length(self.headers.get("Content-Length"), self.a2a_server.max_body_bytes)  # 400 or 413 first
        check_protocol_version(self.headers.get("A2A-Version"))

    def _read_body(self) -> bytes:
        """Read the request body (length checked first, so a refusal never reads an oversized body)."""
        length = parse_content_length(self.headers.get("Content-Length"), self.a2a_server.max_body_bytes)
        raw_body = self.rfile.read(length) if length > 0 else b""
        self._body_read = True
        return raw_body

    def _send_rpc_error(self, exc: A2ARpcError, req_id: Any) -> None:
        err_obj: dict[str, Any] = {"code": exc.code, "message": exc.message}
        if exc.data is not None:
            err_obj["data"] = exc.data
        self._send_json(exc.http_status, {"jsonrpc": "2.0", "id": req_id, "error": err_obj})


def make_handler_class(server: A2AServer) -> type[A2ARequestHandler]:
    """Return a handler class bound to this server (the HTTP server creates one handler per connection)."""
    return type("_Handler", (A2ARequestHandler,), {"a2a_server": server})

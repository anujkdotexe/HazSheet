"""JSON-RPC 2.0 and A2A v1.0.0 error codes and the structured protocol error."""

from __future__ import annotations

from typing import Any

# JSON-RPC 2.0 standard codes and A2A v1.0.0 section 5.4 / 9.5 error mappings.
ERR_JSON_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603

ERR_TASK_NOT_FOUND = -32001
ERR_TASK_NOT_CANCELABLE = -32002
ERR_PUSH_NOT_SUPPORTED = -32003
ERR_UNSUPPORTED_OPERATION = -32004
ERR_CONTENT_TYPE_NOT_SUPPORTED = -32005
ERR_INVALID_AGENT_RESPONSE = -32006
ERR_EXTENDED_CARD_NOT_CONFIGURED = -32007
ERR_EXTENSION_REQUIRED = -32008
ERR_VERSION_NOT_SUPPORTED = -32009
ERR_UNAUTHORIZED = -32010
ERR_RATE_LIMITED = -32029


class A2ARpcError(Exception):
    """Structured JSON-RPC / A2A protocol error."""

    def __init__(
        self,
        code: int,
        message: str,
        *,
        http_status: int = 200,
        data: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.data = data

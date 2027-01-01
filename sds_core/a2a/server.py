"""A2A v1.0.0 JSON-RPC 2.0 server backed by the standard SDS extraction pipeline.

This module is the stable entry point: the code lives in `app` (server object), `http_handler` and
`connection_guard` (HTTP), `request_checks` (auth, version, body), `rpc_service` (the A2A methods), `tasks` and
`task_worker` (task state and the background run), `send_params` (request validation), `settings`, `rpc_errors`
and `cli`. Every name that used to be defined here is still importable from here, and
`python -m sds_core.a2a.server` still starts the server.
"""

from __future__ import annotations

from .app import A2AServer
from .cli import _build_cli_parser, main
from .rpc_errors import (
    ERR_CONTENT_TYPE_NOT_SUPPORTED,
    ERR_EXTENDED_CARD_NOT_CONFIGURED,
    ERR_EXTENSION_REQUIRED,
    ERR_INTERNAL,
    ERR_INVALID_AGENT_RESPONSE,
    ERR_INVALID_PARAMS,
    ERR_INVALID_REQUEST,
    ERR_JSON_PARSE,
    ERR_METHOD_NOT_FOUND,
    ERR_PUSH_NOT_SUPPORTED,
    ERR_TASK_NOT_CANCELABLE,
    ERR_TASK_NOT_FOUND,
    ERR_UNAUTHORIZED,
    ERR_UNSUPPORTED_OPERATION,
    ERR_VERSION_NOT_SUPPORTED,
    A2ARpcError,
)
from .send_params import _resolve_safe_input_files, validate_send_message_params
from .settings import (
    DEFAULT_MAX_BODY_BYTES,
    DEFAULT_MAX_FILES_PER_REQUEST,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    load_a2a_token,
    load_max_body_bytes,
    load_max_files_per_request,
)
from .tasks import TERMINAL_STATES as _TERMINAL_STATES
from .tasks import map_session_status_to_task_state as _map_session_status_to_task_state

__all__ = [
    "DEFAULT_MAX_BODY_BYTES",
    "DEFAULT_MAX_FILES_PER_REQUEST",
    "DEFAULT_REQUEST_TIMEOUT_SECONDS",
    "ERR_CONTENT_TYPE_NOT_SUPPORTED",
    "ERR_EXTENDED_CARD_NOT_CONFIGURED",
    "ERR_EXTENSION_REQUIRED",
    "ERR_INTERNAL",
    "ERR_INVALID_AGENT_RESPONSE",
    "ERR_INVALID_PARAMS",
    "ERR_INVALID_REQUEST",
    "ERR_JSON_PARSE",
    "ERR_METHOD_NOT_FOUND",
    "ERR_PUSH_NOT_SUPPORTED",
    "ERR_TASK_NOT_CANCELABLE",
    "ERR_TASK_NOT_FOUND",
    "ERR_UNAUTHORIZED",
    "ERR_UNSUPPORTED_OPERATION",
    "ERR_VERSION_NOT_SUPPORTED",
    "_TERMINAL_STATES",
    "A2ARpcError",
    "A2AServer",
    "_build_cli_parser",
    "_map_session_status_to_task_state",
    "_resolve_safe_input_files",
    "load_a2a_token",
    "load_max_body_bytes",
    "load_max_files_per_request",
    "main",
    "validate_send_message_params",
]

if __name__ == "__main__":
    raise SystemExit(main())

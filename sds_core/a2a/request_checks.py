"""Checks on one HTTP POST before dispatch: bearer token, protocol version, body length and the JSON-RPC envelope."""

from __future__ import annotations

import hmac
import json
from typing import Any

from .card import A2A_PROTOCOL_VERSION
from .rpc_errors import (
    ERR_INVALID_REQUEST,
    ERR_JSON_PARSE,
    ERR_UNAUTHORIZED,
    ERR_VERSION_NOT_SUPPORTED,
    A2ARpcError,
)


def check_bearer_token(auth_header: str, expected_token: str) -> None:
    """Refuse (401) a missing, malformed or wrong Authorization: Bearer header."""
    if not auth_header.startswith("Bearer "):
        raise A2ARpcError(ERR_UNAUTHORIZED, "Missing or invalid Bearer token", http_status=401)
    supplied = auth_header[7:].strip()
    if not hmac.compare_digest(supplied.encode("utf-8"), expected_token.encode("utf-8")):
        raise A2ARpcError(ERR_UNAUTHORIZED, "Invalid Bearer token", http_status=401)


def check_content_type_json(content_type_header: str | None) -> None:
    """Refuse (415) a POST request whose Content-Type media type is not application/json."""
    media_type = str(content_type_header or "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise A2ARpcError(
            ERR_INVALID_REQUEST,
            "Content-Type must be application/json",
            http_status=415,
        )


def check_protocol_version(version_header: str | None) -> None:
    """Refuse a request without this A2A-Version. The protocol reads a missing or empty header as version 0.3."""
    named = (version_header or "").strip() or "0.3"
    if named != A2A_PROTOCOL_VERSION:
        raise A2ARpcError(
            ERR_VERSION_NOT_SUPPORTED,
            f"Unsupported A2A-Version {named!r}; send the header A2A-Version: {A2A_PROTOCOL_VERSION}",
            data=[{
                "@type": "type.googleapis.com/a2a.v1.VersionNotSupportedError",
                "supportedVersions": [A2A_PROTOCOL_VERSION],
            }],
        )


def parse_content_length(raw_len: str | None, max_body_bytes: int) -> int:
    """Return the announced body length; refuse an invalid or negative one (400) or one over the limit (413)."""
    if raw_len is None:
        length = 0
    else:
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise A2ARpcError(ERR_INVALID_REQUEST, "Invalid Content-Length header", http_status=400) from exc
    if length < 0:
        raise A2ARpcError(ERR_INVALID_REQUEST, "Negative Content-Length header", http_status=400)
    if length > max_body_bytes:
        raise A2ARpcError(
            ERR_INVALID_REQUEST,
            f"Request body too large ({length} > {max_body_bytes} bytes)",
            http_status=413,
        )
    return length


def decode_rpc_request(raw_body: bytes) -> dict[str, Any]:
    """Parse the body as JSON and require a JSON-RPC 2.0 object."""
    try:
        rpc_req = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise A2ARpcError(ERR_JSON_PARSE, f"Invalid JSON payload: {exc}") from exc
    if not isinstance(rpc_req, dict) or rpc_req.get("jsonrpc") != "2.0":
        raise A2ARpcError(ERR_INVALID_REQUEST, "Request must be a JSON-RPC 2.0 object")
    return rpc_req


def rpc_method_name(rpc_req: dict[str, Any]) -> str:
    """Return the stripped method name; refuse a missing or blank one."""
    method = rpc_req.get("method")
    if not isinstance(method, str) or not method.strip():
        raise A2ARpcError(ERR_INVALID_REQUEST, "JSON-RPC 'method' must be a non-empty string")
    return method.strip()

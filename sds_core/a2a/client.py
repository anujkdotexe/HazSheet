"""Minimal stdlib urllib client for the A2A v1.0.0 JSON-RPC server."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
import uuid
from typing import Any

from .card import A2A_PROTOCOL_VERSION


class A2AClientError(RuntimeError):
    """Error returned by an A2A server or HTTP transport."""

    def __init__(self, code: int, message: str, *, http_status: int = 200) -> None:
        super().__init__(f"A2A error {code} (HTTP {http_status}): {message}")
        self.code = code
        self.message = message
        self.http_status = http_status


class A2AClient:
    """HTTP + JSON-RPC 2.0 client for A2A v1.0.0."""

    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        a2a_version: str | None = A2A_PROTOCOL_VERSION,
        timeout_seconds: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.a2a_version = a2a_version
        self.timeout_seconds = timeout_seconds

    def fetch_agent_card(self) -> dict[str, Any]:
        """Fetch /.well-known/agent-card.json."""
        req = urllib.request.Request(f"{self.base_url}/.well-known/agent-card.json", method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        request_id: str | int | None = None,
    ) -> dict[str, Any]:
        """Send one JSON-RPC 2.0 request and return the parsed 'result' dict."""
        rid = request_id if request_id is not None else f"req_{uuid.uuid4().hex[:8]}"
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "method": method,
                "params": params or {},
            }
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.token is not None:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.a2a_version is not None:
            headers["A2A-Version"] = self.a2a_version

        req = urllib.request.Request(f"{self.base_url}/", data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
                http_status = int(resp.status)
        except urllib.error.HTTPError as exc:
            http_status = int(exc.code)
            parsed = json.loads(exc.read().decode("utf-8"))

        if "error" in parsed:
            err = parsed["error"]
            raise A2AClientError(int(err["code"]), str(err["message"]), http_status=http_status)
        return dict(parsed["result"])

    def send_message(
        self,
        data: dict[str, Any],
        *,
        message_id: str | None = None,
        context_id: str | None = None,
        request_id: str | int | None = None,
    ) -> dict[str, Any]:
        """Call SendMessage with one data part."""
        msg: dict[str, Any] = {
            "messageId": message_id or f"msg_{uuid.uuid4().hex[:8]}",
            "role": "ROLE_USER",
            "parts": [{"data": data}],
        }
        if context_id is not None:
            msg["contextId"] = context_id
        return self.rpc("SendMessage", {"message": msg}, request_id=request_id)

    def get_task(self, task_id: str, *, request_id: str | int | None = None) -> dict[str, Any]:
        """Call GetTask."""
        return self.rpc("GetTask", {"id": task_id}, request_id=request_id)

    def list_tasks(
        self,
        *,
        context_id: str | None = None,
        status: str | None = None,
        page_size: int = 50,
        request_id: str | int | None = None,
    ) -> dict[str, Any]:
        """Call ListTasks."""
        params: dict[str, Any] = {"pageSize": page_size}
        if context_id is not None:
            params["contextId"] = context_id
        if status is not None:
            params["status"] = status
        return self.rpc("ListTasks", params, request_id=request_id)

    def cancel_task(self, task_id: str, *, request_id: str | int | None = None) -> dict[str, Any]:
        """Call CancelTask."""
        return self.rpc("CancelTask", {"id": task_id}, request_id=request_id)

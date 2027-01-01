"""A2A v1.0.0 Agent Card builder (no file text, run data, or secrets)."""

from __future__ import annotations

from typing import Any

A2A_SPEC_VERSION = "1.0.0"
A2A_PROTOCOL_VERSION = "1.0"

AGENT_NAME = "SDS Metadata Extractor"
AGENT_DESCRIPTION = (
    "Extracts structured metadata from Safety Data Sheet (SDS) PDFs: an agent reads each file, "
    "and code checks that every value's evidence is in it."
)

AGENT_SKILLS: list[dict[str, Any]] = [
    {
        "id": "extract_sds_metadata",
        "name": "Extract SDS Metadata",
        "description": "Extract SDS metadata from named PDFs inside the configured input directory.",
        "tags": ["sds", "metadata", "extraction", "pdf"],
    }
]


def build_agent_card(base_url: str, *, require_auth: bool = True) -> dict[str, Any]:
    """Return an A2A 1.0.0 AgentCard dictionary."""
    normalized_url = base_url.rstrip("/") + "/"
    card: dict[str, Any] = {
        "name": AGENT_NAME,
        "description": AGENT_DESCRIPTION,
        "version": A2A_SPEC_VERSION,
        "supportedInterfaces": [
            {
                "url": normalized_url,
                "protocolBinding": "JSONRPC",
                "protocolVersion": A2A_PROTOCOL_VERSION,
            }
        ],
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "extendedAgentCard": False,
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": [dict(skill) for skill in AGENT_SKILLS],
    }
    if require_auth:
        card["securitySchemes"] = {
            "bearerAuth": {
                "httpAuthSecurityScheme": {
                    "scheme": "Bearer",
                    "bearerFormat": "opaque",
                    "description": "Bearer token configured via SDS_A2A_TOKEN.",
                }
            }
        }
        card["securityRequirements"] = [{"schemes": {"bearerAuth": []}}]
    return card

"""Atomic file writes, kept in the agent core."""

from agent_core.atomic_io import atomic_write_json, atomic_write_text

__all__ = ["atomic_write_json", "atomic_write_text"]

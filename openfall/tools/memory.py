"""Let the assistant keep facts between conversations."""

from __future__ import annotations

from typing import Any

from openfall.core.memory import MemoryStore
from openfall.core.permissions import Risk
from openfall.core.registry import ToolError, tool


@tool(risk=Risk.CHANGE)
def remember(text: str) -> str:
    """Save a lasting fact or preference about the user. Never save passwords."""
    if not text.strip():
        raise ToolError("There is nothing to remember.")
    return f"Saved as memory {MemoryStore().remember(text)}"


@tool()
def recall(search: str = "") -> list[dict[str, Any]]:
    """Search saved memories by words, or list the newest ones."""
    return MemoryStore().recall(search)


@tool(risk=Risk.SENSITIVE)
def forget(memory: int) -> str:
    """Permanently delete a saved memory by its id."""
    if not MemoryStore().forget(memory):
        raise ToolError("There is no memory with that id.")
    return "Memory deleted"
"""OpenFall's tools for AI apps on the web: Claude, ChatGPT and Gemini.

Each app gets a private link to the permanent address. Whoever has the link can use the
tools, so OpenFall keeps only its fingerprint and shows it once. Risky tools still ask on
this computer or a connected phone. "Never ask" does not count here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .core.config import data_dir
from .core.devices import Device, DeviceStore
from .core.errors import AgentError
from .core.registry import Tool, ToolRegistry


@dataclass(frozen=True)
class App:
    label: str
    page: str  # Where its user adds the link


APPS = {
    "claude": App("Claude", "https://claude.ai/customize/connectors"),
    "chatgpt": App("ChatGPT", "https://chatgpt.com/plugins"),
    "gemini": App("Gemini", "https://gemini.google.com/apps"),
}
# There is no chat to send a file to, and OpenFall's own memory, skills and schedule are
# private to it. What is saved there would also work later, where it may never ask.
HIDDEN = {
    "send_file", "remember", "recall", "forget", "save_skill", "read_skill",
    "schedule_task", "list_scheduled_tasks", "cancel_scheduled_task",
}


class OwnTools:
    """What the apps may see: not the tools of other servers that the user connected."""

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    def get(self, name: Any) -> Tool | None:
        tool = self._registry.get(name) if isinstance(name, str) else None
        return tool if tool and not tool.source and name not in HIDDEN else None

    def all(self) -> list[Tool]:
        return [tool for tool in self._registry.all() if self.get(tool.name)]


class Apps:
    def __init__(self) -> None:
        self._store = DeviceStore(data_dir() / "apps.json")

    def _links(self, name: str) -> list[Device]:
        if name not in APPS:
            raise AgentError("Not found")
        return [item for item in self._store.all if item.name == name]

    def connect(self, name: str) -> str:
        """The secret part of a new link. The one before stops working."""
        before = self._links(name)
        _, secret = self._store.add(name, seen=False)
        self._store.remove([item.id for item in before])
        return secret

    def disconnect(self, name: str) -> None:
        self._store.remove([item.id for item in self._links(name)])

    def find(self, secret: str) -> Device | None:
        return self._store.find(secret)

    def was_used(self, link: Device) -> bool:
        """Returns whether this was the first time."""
        if link.seen:
            return False
        self._store.was_seen(link)
        return True

    def state(self) -> list[dict[str, str]]:
        def status(name: str) -> str:
            links = self._links(name)
            return "" if not links else "connected" if links[0].seen else "waiting"

        return [
            {"id": name, "label": app.label, "status": status(name)}
            for name, app in APPS.items()
        ]

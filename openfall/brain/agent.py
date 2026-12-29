"""Runs one task at a time, whichever engine does the thinking."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

from ..core.attachments import describe
from ..core.config import Settings
from ..core.errors import AgentError
from ..core.memory import MemoryStore
from ..core.permissions import PermissionGate
from ..core.registry import ToolRegistry, ToolResult
from .prompt import clock

log = logging.getLogger(__name__)

Emit = Callable[[dict[str, Any]], Awaitable[None]]
STOPPED = "Stopped by the user."


class Stopped(Exception):
    pass


async def _ignore(_: dict[str, Any]) -> None:
    pass


class Usage:
    """Adds up what a task has used so far."""

    def __init__(self) -> None:
        self.requests = self.input = self.output = 0
        self.reused = 0  # The part of the input that the service still had. It costs less
        self.estimated = False

    def event(self) -> dict[str, Any]:
        return {
            "type": "usage",
            "requests": self.requests,
            "input": self.input,
            "output": self.output,
            "reused": self.reused,
            "estimated": self.estimated,
        }


class Task:
    """One request of the user, and everything an engine needs to work on it."""

    def __init__(
        self, agent: Agent, conversation: int, text: str, gate: PermissionGate,
        emit: Emit, note: str, registry: ToolRegistry | None = None, instructions: str = "",
    ) -> None:
        self.agent = agent
        self.registry = registry or agent.registry
        self.instructions = instructions  # For a phone. Empty means this computer
        self.store = agent.store
        self.settings = agent.settings
        self.conversation = conversation
        self.text = text
        # The model sees this, but it is not saved. In the instructions, the time would make
        # the service read the whole chat again every minute.
        self.note = f"{note}\n\n{clock()}".strip()
        self.gate = gate
        self.emit = emit
        self.usage = Usage()
        self._failures: Counter[str] = Counter()

    def save(self, message: dict[str, Any]) -> None:
        self.store.add_message(self.conversation, message)

    async def show_partial(self, text: str) -> None:
        await self.emit({"type": "partial", "text": text})

    async def show_usage(self) -> None:
        await self.emit(self.usage.event())

    async def progress(self, text: str) -> None:
        if text:
            await self.emit({"type": "progress", "text": text})

    async def call(
        self, identifier: str, name: str, arguments: dict[str, Any]
    ) -> ToolResult:
        """Run a tool the model chose, show it, and save its result."""
        if self.agent.stopping:
            result = ToolResult(False, STOPPED)
        else:
            event = {"id": identifier, "tool": name}
            await self.emit({"type": "tool_start", "arguments": arguments, **event})
            result = await self._run(name, arguments)
            summary = result.text()[:500]
            await self.emit(
                {"type": "tool_end", "ok": result.ok, "summary": summary, **event}
            )
        self.save({"role": "tool", "tool_call_id": identifier, "content": result.text()})
        if result.change:
            self.store.link_change(result.change, self.conversation, identifier)
        if result.ok and result.file:
            row = self.store.add_file(
                secrets.token_urlsafe(12), Path(result.file), self.conversation, identifier
            )
            await self.emit({"type": "file", "file": describe(row)})
        return result

    async def _run(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        try:
            result = await self.or_stop(self.registry.run(name, arguments, self.gate))
        except Stopped:
            return ToolResult(False, STOPPED + " The action may have partly happened.")
        if result.ok:
            return result
        same = {key: value for key, value in arguments.items() if key != "about"}
        key = name + json.dumps(same, sort_keys=True, default=str)
        self._failures[key] += 1
        if self._failures[key] < 3:
            return result
        return ToolResult(
            False,
            f"{result.content} This exact call has failed {self._failures[key]} times. "
            "Use a different approach or tell the user.",
        )

    async def or_stop(self, work: Coroutine[Any, Any, Any]) -> Any:
        """Wait for some work, but give up as soon as the user presses stop."""
        task = asyncio.ensure_future(work)
        stopper = asyncio.ensure_future(self.agent.stop_signal.wait())
        try:
            await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
            if task.done():
                return task.result()
            raise Stopped
        finally:
            task.cancel()
            stopper.cancel()
            await asyncio.gather(task, stopper, return_exceptions=True)

    def paused(self) -> str:
        return (
            f"I paused after {self.settings.max_steps} steps. Say “continue” to carry on."
        )


class Agent:
    """Call its methods from the event loop thread."""

    def __init__(
        self, registry: ToolRegistry, store: MemoryStore, settings: Settings
    ) -> None:
        self.registry = registry
        self.store = store
        self.settings = settings
        self.tools_url = ""  # Where Claude Code reaches the tools. Set by the server.
        self.tools_token = ""  # Valid only while Claude Code works on a task
        self.task: Task | None = None
        self.stop_signal = asyncio.Event()

    @property
    def busy(self) -> bool:
        return self.task is not None

    @property
    def stopping(self) -> bool:
        return self.stop_signal.is_set()

    def prepare(self) -> None:
        """Before a task. A stop that comes after this stops it, even before it runs."""
        self.stop_signal = asyncio.Event()
        self._stop_registry(False)

    def stop(self) -> None:
        """Emergency stop: abandon the current step and start no others."""
        self._stop_registry(True)
        self.stop_signal.set()

    def _stop_registry(self, on: bool) -> None:
        for registry in {self.registry, self.task.registry if self.task else self.registry}:
            if on:
                registry.stop_event.set()
            else:
                registry.stop_event.clear()

    async def run(
        self,
        conversation: int,
        text: str,
        gate: PermissionGate,
        emit: Emit = _ignore,
        note: str = "",
        registry: ToolRegistry | None = None,
        instructions: str = "",
    ) -> str:
        """The other tools and instructions are for a task that works on a phone."""
        from . import api, claude_code, engines, free

        if self.busy:
            raise AgentError("Another task is still running.")
        self.task = task = Task(
            self, conversation, text, gate, emit, note, registry, instructions
        )
        if not self.stopping:
            task.registry.stop_event.clear()  # The tools of a phone keep their own
        engine = None
        try:
            await emit({"type": "thinking"})
            engine = await task.or_stop(engines.choose(self.settings))
            if engine.provider == free.NAME:
                steps = min(self.settings.max_steps, free.MAX_STEPS)
                task.settings = self.settings.model_copy(update={"max_steps": steps})
            work = claude_code.work if engine.provider == "claude-code" else api.work
            reply = await work(task, engine)
        except Stopped:
            reply = STOPPED
        finally:
            self.task = None
        self.store.add_message(conversation, {"role": "assistant", "content": reply})
        if engine and engine.provider == "claude-code":
            self.store.mark_seen(conversation)
        await emit({"type": "reply", "text": reply})
        return reply

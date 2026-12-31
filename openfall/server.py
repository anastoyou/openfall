"""Private local server between the interface and the assistant.

It listens on this PC only, and every request needs a random token that changes
each time the app starts, so web pages and other programs cannot give it orders.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import socket
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx
import uvicorn
from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, autostart, hotkey, mcp
from .apps import APPS, OwnTools
from .brain import claude_code, engines, free
from .brain.agent import Agent, Emit
from .connections import Connections
from .core import words
from .core.attachments import (
    MAX_FILES,
    PICTURES,
    describe,
    remove_upload,
    save_upload,
    split_files,
    with_files,
)
from .core.config import (
    LANGUAGES,
    Effort,
    Settings,
    data_dir,
    delete_api_key,
    get_api_key,
    resource,
    set_api_key,
    spoken_languages,
    stored_key,
)
from .core.errors import AgentError
from .core.memory import MemoryStore
from .core.permissions import ApprovalRequest, PermissionGate
from .core.registry import ToolError, ToolRegistry, ToolResult
from .core.schedule import ScheduleStore
from .core.voice import VOICES, Recorder, play, synthesize, transcribe
from .core.wake import WakeWord, chime
from .desktop import desktop
from .handset import INSTRUCTIONS as PHONE_INSTRUCTIONS
from .handset import Handset
from .remote import RemoteLink
from .tools.files import undo_file_change
from .update import Updater, count_downloads
from .window import NoWindow

log = logging.getLogger(__name__)

SCHEDULE_CHECK_SECONDS = 10
SEND_SECONDS = 5
COUNT_SECONDS = 60 * 60
MAX_WAITING = 20  # Messages
WAKE_WAIT_SECONDS = 8  # For the first word after "Hey OpenFall"
STOPPED_SECONDS = 60  # In which AI apps on the web may not go on after a stop
PAGE_SECONDS = 15  # Until a window that was opened shows the interface
SCHEDULED_NOTE = (
    "[The program started this scheduled task. The user asked for it earlier and may not "
    "be at the PC. If it is a reminder, just say it.]"
)
WEB = resource("web")
WEB_FILES = {
    "app.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "common.js": "text/javascript; charset=utf-8",
    "icon.png": "image/png",
    **words.FILES,
}
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' blob:; connect-src 'self' ws://127.0.0.1:*; "
        "media-src blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class ChatBody(BaseModel):
    text: str = Field(max_length=50_000)  # May be empty when there are files
    conversation: int | None = None
    files: list[str] = Field(default=[], max_length=MAX_FILES)


class RecordBody(BaseModel):
    action: Literal["start", "stop", "cancel"]
    conversation: int | None = None
    files: list[str] = Field(default=[], max_length=MAX_FILES)


class ApprovalBody(BaseModel):
    id: str
    approved: bool


class KeyBody(BaseModel):
    key: str = Field(min_length=1, max_length=1000)


class SpeakBody(BaseModel):
    text: str = Field(max_length=20_000)
    voice: str = ""  # To hear a voice before choosing it


class CodeBody(BaseModel):
    code: str = Field(max_length=200)


class SetupBody(BaseModel):
    action: Literal["install", "login"]


class UndoBody(BaseModel):
    changes: list[int] = Field(min_length=1, max_length=1000)


class ServerBody(BaseModel):
    name: str = Field(default="", max_length=100)
    source: str = Field(max_length=20_000)  # A command, an address or JSON
    secrets: str = Field(default="", max_length=20_000)


class SwitchBody(BaseModel):
    on: bool


@dataclass(eq=False)
class Message:
    """What the user asked for. It waits while another task is running."""

    text: str
    conversation: int
    note: str = ""
    from_phone: bool = False
    files: list[str] = field(default_factory=list)
    device: str = ""  # The phone that sent it
    on_phone: bool = False  # The task operates that phone, not this computer
    queued: bool = False
    held: bool = False  # Waits until the user says so, even when nothing is running
    id: str = field(default_factory=lambda: secrets.token_hex(8))


def describe_change(row: dict[str, Any]) -> dict[str, Any]:
    """What the interface shows about a file that was moved or deleted."""
    before, now = Path(row["before"]), Path(row["now"])
    kind, to = row["kind"], ""
    if kind == "moved":
        renamed = before.parent == now.parent
        kind, to = ("renamed", now.name) if renamed else ("moved", now.parent.name)
    return {
        "id": row["id"], "kind": kind, "name": before.name, "before": str(before),
        "to": to, "undone": bool(row["undone"]), "can_undo": bool(row["now"]),
    }


def history_items(
    messages: list[dict[str, Any]], files: list[dict[str, Any]] = (),
    changes: list[dict[str, Any]] = (), running: bool = False,
) -> list[dict[str, Any]]:
    """Turn stored messages into what the interface shows.

    While the task is running, the first step without a result is the current one. Steps
    after it have not begun, and are announced when they do.
    """
    changed = {row["call"]: describe_change(row) for row in changes}
    task: list[dict[str, Any]] = []  # What the task changed. This is shown after its reply

    def end_task() -> None:
        if task:
            items.append({"type": "changes", "items": task.copy()})
            task.clear()

    attached = {row["path"]: describe(row) for row in files if not row["call"]}
    sent = {row["call"]: describe(row) for row in files if row["call"]}
    results = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
    items: list[dict[str, Any]] = []
    last = next((m for m in reversed(messages) if m["role"] != "tool"), None)
    for message in messages:
        if message["role"] == "user":
            end_task()
            text, paths = split_files(message["content"])
            known = [attached[path] for path in paths if path in attached]
            items.append({"type": "user", "text": text, "files": known})
        elif message["role"] == "assistant":
            calls = message.get("tool_calls", [])
            if message["content"]:
                kind = "progress" if calls else "reply"
                items.append({"type": kind, "text": message["content"]})
            for call in calls:
                current = running and message is last and call["id"] not in results
                result = results.get(call["id"], "Error: Interrupted")
                items.append(
                    {
                        "type": "tool",
                        "id": call["id"],
                        "tool": call["function"]["name"],
                        "arguments": json.loads(call["function"]["arguments"] or "{}"),
                        "ok": not result.startswith("Error: "),
                        "summary": result[:500],
                        **({"running": True} if current else {}),
                    }
                )
                if current:
                    break
                if call["id"] in sent:
                    items.append({"type": "file", "file": sent[call["id"]]})
                if call["id"] in changed:
                    task.append(changed[call["id"]])
    end_task()
    return items


class Service:
    """Everything the interface can ask for. Used from the event loop thread."""

    def __init__(self, window: NoWindow | None = None) -> None:
        self.token = secrets.token_urlsafe(32)
        self._codes: set[str] = set()
        self.window = window or NoWindow()
        self.settings = Settings.load()
        self.window.pin(self.settings.keep_on_top)
        self.store = MemoryStore()
        self.schedules = ScheduleStore()
        self.registry = ToolRegistry()
        self.registry.load_package("openfall.tools")
        plugins = data_dir() / "plugins"
        plugins.mkdir(exist_ok=True)
        self.plugin_errors = self.registry.load_plugins(plugins)
        self.connections = Connections(
            self.registry, lambda: self.start_work(self.broadcast({"type": "servers"}))
        )
        self.agent = Agent(self.registry, self.store, self.settings)
        self.port = 0  # Set by the server
        self._sign_in = free.SignIn()
        self.current: Message | None = None  # The one whose task is running
        self._waiting: list[Message] = []
        self._undoing = asyncio.Lock()
        self._put_back: dict[int, list[str]] = {}  # What the AI does not know, by chat
        self.recording = "off"
        self._record_action = ""
        self._downloads: tuple[float, int] | None = None
        for row in self.store.files(None):  # Attached before the last exit, but not sent
            self.forget_file(row["id"])
        self._sockets: set[WebSocket] = set()
        self._pages = 0  # Open interfaces on this computer
        self.window.has_page = lambda: self._pages > 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self.wake = WakeWord(self._heard_wake, self._wake_changed)
        self._wake_lock = asyncio.Lock()
        self._woken = False  # The next recording follows "Hey OpenFall"
        self._send_lock = asyncio.Lock()
        self._pending: dict[str, tuple[asyncio.Future, dict[str, Any]]] = {}
        self._stopped_at = -STOPPED_SECONDS  # When the user stopped everything
        self._tasks: set[asyncio.Task] = set()
        self.handset = Handset(is_asking=lambda: bool(self._pending))
        self.remote = RemoteLink(self)
        self.updater = Updater(
            self.broadcast, lambda: self.occupied or self.recording != "off"
        )

    @property
    def busy(self) -> bool:
        return self.current is not None

    @property
    def occupied(self) -> bool:
        """Also true between two messages of the queue."""
        return self.busy or any(not message.held for message in self._waiting)

    # Opening the interface

    def new_code(self) -> str:
        """Opens the interface once. A token in the address would stay in the history."""
        code = secrets.token_urlsafe(24)
        self._codes.add(code)
        return code

    def use_code(self, code: str) -> str:
        if code not in self._codes:
            raise HTTPException(401, "Open OpenFall again from its icon.")
        self._codes.discard(code)
        return self.token

    def start_work(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # Events

    async def broadcast(self, event: dict[str, Any]) -> None:
        async with self._send_lock:
            for connection in list(self._sockets):
                try:
                    # A phone that lost its signal must not hold up the task.
                    await asyncio.wait_for(connection.send_json(event), SEND_SECONDS)
                except (TimeoutError, RuntimeError, WebSocketDisconnect):
                    self._sockets.discard(connection)

    async def connect(self, connection: WebSocket) -> None:
        await connection.accept()
        self._pages += 1
        self.start_work(asyncio.to_thread(self.window.opened))
        try:
            await self.listen_to(connection)
        finally:
            self._pages -= 1

    async def listen_to(
        self, connection: WebSocket, heard: Callable[[str], None] = lambda text: None
    ) -> None:
        """Send live events until the other side leaves."""
        async with self._send_lock:
            await connection.send_json(
                {
                    "type": "status",
                    "busy": self.busy,
                    "running": self.current.conversation if self.current else None,
                    "recording": self.recording,
                    "approvals": [event for _, event in self._pending.values()],
                    "queue": self._queue(),
                }
            )
            self._sockets.add(connection)
        try:
            while True:
                heard(await connection.receive_text())
        except WebSocketDisconnect:
            pass
        finally:
            self._sockets.discard(connection)

    def stop_sending(self, connection: WebSocket) -> None:
        self._sockets.discard(connection)

    # Approvals

    async def ask(self, request: ApprovalRequest, app: str = "") -> bool:
        """Ask the user. `app` is the AI app on the web that wants this, if it is one."""
        identifier = secrets.token_hex(8)
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        event = {
            "type": "approval",
            "id": identifier,
            "tool": request.tool,
            # The rest of a description is advice for the AI model.
            "description": request.description.split("\n\n")[0],
            "arguments": json.loads(json.dumps(request.arguments, default=str)),
            "app": app,
        }
        if not app and self.current and self.current.on_phone:
            event |= self.handset.question(request.tool, request.arguments)
        self._pending[identifier] = (future, event)
        try:
            await self._tell_window(self.window.attention, True)
            await self.broadcast(event)
            approved = await future
            log.info("%s was %s", request.tool, "approved" if approved else "declined")
            return approved
        finally:
            self._pending.pop(identifier, None)
            if not self._pending:
                await self._tell_window(self.window.attention, False)
            await self.broadcast({"type": "approval_done", "id": identifier})

    async def _tell_window(self, change: Callable[[bool], None], on: bool) -> None:
        try:
            await asyncio.to_thread(change, on)
        except Exception:
            log.exception("Could not change the window position")

    def answer(self, identifier: str, approved: bool) -> bool:
        pending = self._pending.get(identifier)
        if pending is None or pending[0].done():
            return False
        pending[0].set_result(approved)
        return True

    # Conversations

    def has_conversation(self, conversation: int) -> bool:
        return any(row["id"] == conversation for row in self.store.conversations())

    def history(self, conversation: int) -> list[dict[str, Any]]:
        if not self.has_conversation(conversation):
            raise HTTPException(404, "That chat no longer exists")
        files = self.store.files(conversation)
        changes = self.store.changes(conversation)
        running = self.busy and self.current.conversation == conversation
        return history_items(self.store.messages(conversation), files, changes, running)

    def send(
        self,
        text: str,
        conversation: int | None,
        note: str = "",
        from_phone: bool = False,
        files: list[str] = (),
        device: str = "",
        on_phone: bool = False,
    ) -> dict[str, Any]:
        """Start a task. While others are running, the message waits for its turn."""
        text = text.strip()
        if not text and not files:
            raise AgentError("The message is empty.")
        queued = self.occupied
        if queued and len(self._waiting) >= MAX_WAITING:
            raise AgentError(
                f"{MAX_WAITING} messages wait already. Remove one or send this later."
            )
        rows = self._files_to_send(files, conversation)
        if conversation is None or not self.has_conversation(conversation):
            title = text or ", ".join(row["name"] for row in rows)
            source = "phone" if from_phone else "computer"
            conversation = self.store.new_conversation(title, source)
        message = Message(
            text, conversation, note, from_phone, list(files), device, on_phone, queued
        )
        if queued:
            self._waiting.append(message)
            self._show_queue()
        else:
            self._start(message)
        return {"conversation": conversation, "queued": queued}

    def _files_to_send(
        self, files: list[str], conversation: int | None
    ) -> list[dict[str, Any]]:
        rows = [self.store.file(identifier) for identifier in files]
        for row in rows:
            # A file of another chat stays there, and one that was sent belongs to its task.
            if not row or row["call"] or row["conversation"] not in (None, conversation):
                raise AgentError("An attached file is no longer there. Attach it again.")
        return rows

    def _start(self, message: Message) -> None:
        rows = self._files_to_send(message.files, message.conversation)
        self.store.attach(message.files, message.conversation)
        self.current = message
        self.update_wake()
        self.agent.prepare()
        self.start_work(self._chat(message, rows))

    async def _chat(self, message: Message, files: list[dict[str, Any]]) -> None:
        details = {
            "conversation": message.conversation,
            "from_phone": message.from_phone,
            "queued": message.queued,
            "on_phone": message.on_phone,
        }

        async def emit(event: dict[str, Any]) -> None:
            await self.broadcast({**event, **details})

        before = {row["id"]: row["undone"] for row in self.store.changes()}
        try:
            # The window makes room only for work on this computer.
            await self._tell_window(self.window.working, not message.on_phone)
            shown = [describe(row) for row in files]
            await emit({"type": "user", "text": message.text, "files": shown})
            text = with_files(message.text, [row["path"] for row in files])
            await self._run(message, text, emit)
        except AgentError as exc:
            self.hold()
            await emit({"type": "error", "text": str(exc)})
        except Exception:
            log.exception("The task failed")
            self.hold()
            await emit(
                {"type": "error", "text": "Something went wrong. Details are in the log."}
            )
        finally:
            await self._tell_window(self.window.working, False)
            self.current = None
            await self._show_changes(before, message.conversation, emit)
            await emit({"type": "idle"})
            self._start_next()
            self.update_wake()

    async def _run(self, message: Message, text: str, emit: Emit) -> None:
        mode = self.settings.permission_mode
        if not message.on_phone:
            gate = PermissionGate(self.ask, mode)
            notes = [message.note, *self._put_back.pop(message.conversation, [])]
            note = "\n\n".join(notes).strip()
            await self.agent.run(message.conversation, text, gate, emit, note)
            return
        # "Never ask" was chosen for the computer. A phone holds other things.
        gate = PermissionGate(self.ask, "ask_sensitive" if mode == "allow_all" else mode)
        self.handset.begin(message.device)
        await self.agent.run(
            message.conversation, text, gate, emit, message.note,
            self.handset.registry, PHONE_INSTRUCTIONS,
        )

    # Files that were moved or deleted

    async def _show_changes(
        self, before: dict[int, int], conversation: int, emit: Emit
    ) -> None:
        """After a task: what it moved or deleted, and what it put back."""
        rows = self.store.changes()
        undone = [
            row["id"] for row in rows if row["undone"] and not before.get(row["id"], 1)
        ]
        if undone:
            await self.broadcast({"type": "undone", "changes": undone})
        new = [
            describe_change(row) for row in reversed(rows)
            if row["id"] not in before and row["conversation"] == conversation
        ]
        if new:
            await emit({"type": "changes", "items": new})

    async def undo(self, changes: list[int]) -> None:
        """The user pressed the button. The newest change is undone first."""
        if self.busy:
            raise AgentError("Wait for the current task to finish first.")
        done = []
        async with self._undoing:
            chats = {row["id"]: row["conversation"] for row in self.store.changes()}
            try:
                for number in sorted(set(changes) & chats.keys(), reverse=True):
                    text = await asyncio.to_thread(undo_file_change, number)
                    done.append(number)
                    note = f"[The user pressed Undo in the program. {text}]"
                    self._put_back.setdefault(chats[number], []).append(note)
            finally:
                if done:
                    log.info("The user undid %d changes to files", len(done))
                    await self.broadcast({"type": "undone", "changes": done})

    # Messages that wait

    def _queue(self) -> list[dict[str, Any]]:
        def names(message: Message) -> list[str]:
            rows = map(self.store.file, message.files)
            return [row["name"] for row in rows if row]

        return [
            {"id": message.id, "text": message.text[:200], "files": names(message),
             "conversation": message.conversation, "held": message.held,
             "on_phone": message.on_phone}
            for message in self._waiting
        ]

    def _show_queue(self) -> None:
        self.start_work(self.broadcast({"type": "queue", "items": self._queue()}))

    def _start_next(self) -> None:
        if self.busy:
            return
        message = next((item for item in self._waiting if not item.held), None)
        if message is None:
            return
        self._waiting.remove(message)
        try:
            self._start(message)
        except AgentError as exc:
            self.hold()
            text = f"A waiting message could not be sent. {exc}"
            self.start_work(self.broadcast({"type": "notice", "text": text, "all": True}))
        self._show_queue()

    def hold(self) -> None:
        """After a stop or a problem, the next messages may no longer be what is wanted."""
        for message in self._waiting:
            message.held = True
        if self._waiting:
            self._show_queue()

    def go_on(self) -> None:
        for message in self._waiting:
            message.held = False
        self._show_queue()
        self._start_next()

    def drop(self, unwanted: Callable[[Message], bool]) -> None:
        """Remove messages that wait, and what only they needed."""
        dropped = [message for message in self._waiting if unwanted(message)]
        if not dropped:
            return
        self._waiting = [item for item in self._waiting if item not in dropped]
        for message in dropped:
            for identifier in message.files:
                self.forget_file(identifier)
        used = {item.conversation for item in (self.current, *self._waiting) if item}
        for conversation in {message.conversation for message in dropped} - used:
            if not self.store.messages(conversation):  # It was opened for the message
                self.delete_conversation(conversation)
        self._show_queue()

    def forget_devices(self, devices: list[str]) -> None:
        """What a removed phone asked for must not go on without it."""
        self.drop(lambda message: message.device in devices)
        if self.current and self.current.device in devices:
            self.stop()

    def rename_device(self, old: str, new: str) -> None:
        """The same phone was paired again."""
        for message in (self.current, *self._waiting):
            if message and message.device == old:
                message.device = new

    # Files

    async def receive_file(self, request: Request, name: str) -> dict[str, Any]:
        identifier, path = await save_upload(name, request.stream())
        return describe(self.store.add_file(identifier, path))

    def file(self, identifier: str) -> dict[str, Any]:
        row = self.store.file(identifier)
        if row is None or not Path(row["path"]).is_file():
            raise HTTPException(404, "That file is no longer there.")
        return row

    def file_response(self, identifier: str, download: bool = False) -> FileResponse:
        row = self.file(identifier)
        kind = PICTURES.get(Path(row["name"]).suffix.lower())
        if kind and not download:
            return FileResponse(row["path"], media_type=kind)
        return FileResponse(
            row["path"], media_type="application/octet-stream", filename=row["name"]
        )

    def forget_file(self, identifier: str) -> None:
        """Only for a file that was attached but not sent."""
        row = self.store.file(identifier)
        if row and row["conversation"] is None:
            self.store.forget_file(identifier)
            remove_upload(row["path"])

    async def downloads(self) -> int | None:
        """How often OpenFall was downloaded, according to GitHub."""
        if not self.settings.check_updates:
            return None  # The user does not want questions to GitHub
        if self._downloads is None or time.monotonic() - self._downloads[0] > COUNT_SECONDS:
            try:
                count = await asyncio.to_thread(count_downloads)
            except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
                log.info("Could not ask for the number of downloads: %s", exc)
                return self._downloads[1] if self._downloads else None
            self._downloads = (time.monotonic(), count)
        return self._downloads[1]

    async def run_schedules(self) -> None:
        """Start scheduled tasks when their time comes, one at a time."""
        while True:
            try:
                if not self.occupied and self.recording == "off":
                    await self.start_scheduled()
            except Exception:
                log.exception("A scheduled task could not start")
            await asyncio.sleep(SCHEDULE_CHECK_SECONDS)

    async def start_scheduled(self) -> None:
        item = self.schedules.take_due()
        if item is None:
            return
        if item["late"]:
            text = f"Missed, because OpenFall was closed or busy at {item['due']}."
            chat = self.store.new_conversation(f"Missed: {item['task']}")
            self.store.add_message(chat, {"role": "user", "content": item["task"]})
            self.store.add_message(chat, {"role": "assistant", "content": text})
            text = f"{text} Task: {item['task'][:200]}"
        else:
            self.send(item["task"], None, SCHEDULED_NOTE)
            text = f"Scheduled task started: {item['task'][:200]}"
        await self.broadcast({"type": "notice", "text": text})

    def stop(self) -> None:
        self.hold()
        self.agent.stop()
        self._stopped_at = time.monotonic()
        for identifier, (_, event) in list(self._pending.items()):
            if event["app"]:  # The questions of a task end with it
                self.answer(identifier, False)
        self._record_action = "cancel"
        self.start_work(self.broadcast({"type": "silence"}))  # No more reading aloud

    # Voice

    async def record(
        self, action: str, conversation: int | None, files: list[str] = ()
    ) -> None:
        if action != "start":
            self._record_action = action
            return
        if self.busy:
            raise AgentError("Another task is still running.")
        if self.recording != "off":
            raise AgentError("Already listening.")
        self.recording = "listening"
        self._record_action = ""
        recorder = Recorder(wait_seconds=WAKE_WAIT_SECONDS) if self._woken else Recorder()
        self._woken = False
        try:
            await self._apply_wake()
            await asyncio.to_thread(recorder.start)
        except BaseException:
            self.recording = "off"
            self.update_wake()
            raise
        self.start_work(self._listen(recorder, conversation, files))

    async def _set_recording(self, state: str, nothing_said: bool = False) -> None:
        self.recording = state
        event = {"type": "recording", "state": state, "nothing_said": nothing_said}
        await self.broadcast(event)

    async def _listen(
        self, recorder: Recorder, conversation: int | None, files: list[str]
    ) -> None:
        text = note = ""
        failed = False
        try:
            await self._set_recording("listening")
            while not self._record_action and not recorder.finished:
                await asyncio.sleep(0.1)
            wav = await asyncio.to_thread(recorder.stop)
            wanted = recorder.heard_speech or self._record_action == "stop"
            if self._record_action != "cancel" and wanted:
                await self._set_recording("transcribing")
                text, note = await transcribe(wav, self.settings)
                if self._record_action == "cancel":
                    text = ""
                elif not text:
                    await self.broadcast(
                        {"type": "notice", "text": "I did not hear any words."}
                    )
        except AgentError as exc:
            failed = True
            await self.broadcast({"type": "notice", "text": str(exc)})
        except Exception:
            failed = True
            log.exception("Voice input failed")
            await self.broadcast({"type": "notice", "text": "Voice input failed."})
        finally:
            cancelled = self._record_action == "cancel"
            await self._set_recording("off", not (text or failed or cancelled))
        if text:
            try:
                self.send(text, conversation, note, files=files)
            except AgentError as exc:
                await self.broadcast({"type": "notice", "text": str(exc)})
        self.update_wake()

    # "Hey OpenFall". The microphone is on only while nothing else happens.

    def update_wake(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.start_work(self._apply_wake())

    async def _apply_wake(self) -> None:
        async with self._wake_lock:
            if not self.settings.wake_word:
                change = self.wake.turn_off
            elif self.busy or self.recording != "off":
                change = self.wake.stop  # Some systems share no microphone
            else:
                change = self.wake.start
            await asyncio.to_thread(change)

    def _wake_changed(self) -> None:
        """Called on another thread, while the speech model is prepared."""
        def tell() -> None:
            self.start_work(self.broadcast({"type": "wake_note", "text": self.wake.note}))
            self.update_wake()

        self._loop.call_soon_threadsafe(tell)

    def _heard_wake(self) -> None:
        self._loop.call_soon_threadsafe(lambda: self.start_work(self._wake_up()))

    async def _wake_up(self) -> None:
        """The interface starts to listen, because it knows which chat is open."""
        if self.busy or self.recording != "off":
            return
        log.info("Heard the wake word")
        await asyncio.to_thread(play, chime())
        if not self._pages:  # On Linux the browser may be closed
            await asyncio.to_thread(self.window.show)
            deadline = time.monotonic() + PAGE_SECONDS
            while not self._pages and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
        self._woken = True
        await self.broadcast({"type": "wake"})
        await asyncio.sleep(WAKE_WAIT_SECONDS)
        self._woken = False
        if self.recording == "off":  # The page did not take over
            self.update_wake()

    # Settings

    def state(self) -> dict[str, Any]:
        return {
            "version": __version__,
            "system": desktop.name,
            "limits": desktop.limits,
            "settings": self.settings.model_dump(),
            "providers": {
                name: {
                    "label": item.label,
                    "needs_key": item.needs_key,
                    "has_key": bool(get_api_key(name)),
                    "key_saved": bool(stored_key(name)),
                }
                for name, item in engines.PROVIDERS.items()
            },
            "conversations": self.store.conversations(),
            "tools": len(self.registry.names),
            "plugin_errors": self.plugin_errors,
            "voices": VOICES,
            "languages": LANGUAGES,
            "system_language": spoken_languages(Settings())[0],
            "can_float": self.window.can_float,
            "can_pin": self.window.can_pin,
            "phone": self.remote.available,
            "shortcut_problem": hotkey.problem,
            "autostart": autostart.is_on(),
            "wake_note": self.wake.note,
            "update": self.updater.state(),
        }

    async def engine(self) -> dict[str, Any]:
        """Which AI is used now, or what is missing."""
        try:
            return (await engines.choose(self.settings)).describe()
        except AgentError as exc:
            has_claude = bool(claude_code.find_program())
            return {"ready": False, "problem": str(exc), "claude_code": has_claude}

    async def connect_free(self) -> None:
        """Open the sign-in page in the user's own browser."""
        url = self._sign_in.start(self.port)
        if not await asyncio.to_thread(webbrowser.open, url):
            raise AgentError("The browser could not be opened.")

    async def free_connected(self, code: str, state: str) -> None:
        await self._sign_in.finish(code, state)
        if self.settings.provider not in ("auto", free.NAME):
            # The chosen service did not work. Claude Code still comes first.
            changes = {"provider": "auto", "model": "", "base_url": ""}
            self.update_settings(self.settings.model_copy(update=changes))
        engines.forget()
        await self.broadcast({"type": "engine"})

    def update_settings(self, settings: Settings) -> None:
        settings.save()
        self.settings = settings
        self.agent.settings = settings
        self.start_work(self._tell_window(self.window.pin, settings.keep_on_top))
        engines.forget()
        self.start_work(self._show_speed())
        self.wake.try_again()
        self.update_wake()
        if self.remote.available:
            self.start_work(self.apply_phone_access())

    def keep(self, **changes: Any) -> None:
        """Save a choice that needs nothing else to be done."""
        settings = self.settings.model_copy(update=changes)
        settings.save()
        self.settings = self.agent.settings = settings

    async def set_effort(self, effort: Effort) -> None:
        """The only setting that a phone can change."""
        self.keep(effort=effort)
        await self._show_speed()

    async def _show_speed(self) -> None:
        await self.broadcast({"type": "speed", "effort": self.settings.effort})

    def quit(self) -> None:
        self.stop()
        # After the answer, and on a thread that may wait for the window's own
        threading.Timer(0.3, self.window.quit).start()

    async def apply_phone_access(self) -> None:
        if self.settings.phone_access:
            await self.remote.start()
        elif not self.remote.joining:  # Signing in to Tailscale needs its server
            await self.remote.stop()
        self.remote.changed()

    def delete_conversation(self, conversation: int) -> None:
        session, _ = self.store.session(conversation)
        attached = [row for row in self.store.files(conversation) if not row["call"]]
        self.store.delete_conversation(conversation)
        claude_code.forget_session(session)
        for row in attached:
            remove_upload(row["path"])

    # Tools for Claude Code, while it works on a task

    async def answer_mcp(self, message: dict[str, Any]) -> dict[str, Any] | None:
        task = self.agent.task
        if task is None:
            raise HTTPException(401, "No task is running")
        return await mcp.answer(message, task.registry, task.call)

    async def answer_app(self, name: str, message: dict[str, Any]) -> dict[str, Any] | None:
        """An AI app on the web wants to use the tools. See apps.py."""
        label = APPS[name].label

        async def call(_: str, tool: str, arguments: dict[str, Any]) -> ToolResult:
            if time.monotonic() - self._stopped_at < STOPPED_SECONDS:
                return ToolResult(False, "The user stopped this. Wait until they ask.")
            if self.busy:
                return ToolResult(False, "OpenFall works on another task. Try again later.")
            self.registry.stop_event.clear()  # Of a stop that is long over
            log.info("%s uses %s", label, tool)
            mode = self.settings.permission_mode
            gate = PermissionGate(
                lambda request: self.ask(request, label),
                "ask_sensitive" if mode == "allow_all" else mode,
            )
            return await self.registry.run(tool, arguments, gate)

        return await mcp.answer(message, OwnTools(self.registry), call)


def create_app(service: Service) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    def valid(token: str) -> bool:
        return secrets.compare_digest(token.encode(), service.token.encode())

    async def authorise(x_openfall_token: str = Header("")) -> None:
        if not valid(x_openfall_token):
            raise HTTPException(401, "Not authorised")

    @app.middleware("http")
    async def add_headers(request, call_next):
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.exception_handler(AgentError)
    @app.exception_handler(ToolError)
    async def agent_error(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/")
    async def index():
        return FileResponse(WEB / "index.html", media_type="text/html; charset=utf-8")

    @app.get("/web/{name}")
    async def web_file(name: str):
        if name not in WEB_FILES:
            raise HTTPException(404, "Not found")
        return FileResponse(WEB / name, media_type=WEB_FILES[name])

    @app.get("/free/connected")
    async def free_connected(code: str = "", state: str = ""):
        """The browser comes back here. It has no token, so the state is checked instead."""
        try:
            await service.free_connected(code, state)
            text = "The free AI is connected. You can close this page."
            text, status = words.translate(text, service.settings), 200
        except AgentError as exc:
            text, status = words.translate(str(exc), service.settings), 409
        return Response(text, status, media_type="text/plain; charset=utf-8")

    @app.websocket("/ws")
    async def events(websocket: WebSocket, token: str = ""):
        if not valid(token):
            await websocket.close(1008)
            return
        await service.connect(websocket)

    @app.post("/api/open")
    async def open_interface(body: CodeBody):
        return {"token": service.use_code(body.code)}

    @app.post("/mcp")
    async def tools(request: Request, authorization: str = Header("")):
        expected = service.agent.tools_token
        given = authorization.removeprefix("Bearer ")
        if not expected or not secrets.compare_digest(given.encode(), expected.encode()):
            raise HTTPException(401, "Not authorised")
        message = await request.json()
        if message.get("method") != "tools/call":
            reply = await service.answer_mcp(message)
            return JSONResponse(reply) if reply else Response(status_code=202)
        return StreamingResponse(
            mcp.keep_alive(service.answer_mcp(message)), media_type="text/event-stream"
        )

    private = [Depends(authorise)]

    @app.get("/api/state", dependencies=private)
    async def state():
        return service.state()

    @app.put("/api/settings", dependencies=private)
    async def settings(body: Settings):
        # Only the buttons change this one. The page may still know an old value.
        now = {"tunnel": service.settings.tunnel}
        service.update_settings(body.model_copy(update=now))
        return service.state()

    @app.put("/api/autostart", dependencies=private)
    async def start_with_computer(body: SwitchBody):
        autostart.turn(body.on)
        return service.state()

    @app.get("/api/engine", dependencies=private)
    async def engine():
        return await service.engine()

    @app.post("/api/setup", dependencies=private)
    async def setup(body: SetupBody):
        engines.forget()
        claude_code.open_setup(body.action)
        return {"ok": True}

    @app.post("/api/free/connect", dependencies=private)
    async def connect_free():
        await service.connect_free()
        return {"ok": True}

    @app.get("/api/free", dependencies=private)
    async def free_requests():
        return await free.requests_left()

    @app.post("/api/show", dependencies=private)
    async def show():
        """Another start of the app brings this one to the front."""
        await asyncio.to_thread(service.window.show)
        return {"ok": True}

    @app.post("/api/quit", dependencies=private)
    async def quit_app():
        service.quit()
        return {"ok": True}

    @app.post("/api/update/check", dependencies=private)
    async def check_update():
        await service.updater.check()
        return service.updater.state()

    @app.post("/api/update", dependencies=private)
    async def install_update():
        service.updater.require_update()
        # Start again with the options this copy was started with, but show the window
        options = [option for option in sys.argv[1:] if option != autostart.HIDDEN]
        service.start_work(service.updater.install(options, service.quit))
        return {"ok": True}

    @app.put("/api/keys/{provider}", dependencies=private)
    async def save_key(provider: str, body: KeyBody):
        if provider not in engines.PROVIDERS:
            raise HTTPException(404, "Unknown provider")
        set_api_key(provider, body.key.strip())
        engines.forget()
        return {"ok": True}

    @app.delete("/api/keys/{provider}", dependencies=private)
    async def remove_key(provider: str):
        if provider not in engines.PROVIDERS:
            raise HTTPException(404, "Unknown provider")
        delete_api_key(provider)
        engines.forget()
        return {"ok": True}

    @app.get("/api/models", dependencies=private)
    async def models():
        return await engines.list_models(service.settings)

    @app.post("/api/chat", dependencies=private)
    async def chat(body: ChatBody):
        return service.send(body.text, body.conversation, files=body.files)

    @app.post("/api/changes/undo", dependencies=private)
    async def undo(body: UndoBody):
        await service.undo(body.changes)
        return {"ok": True}

    @app.post("/api/queue/continue", dependencies=private)
    async def continue_queue():
        service.go_on()
        return {"ok": True}

    @app.delete("/api/queue/{identifier}", dependencies=private)
    async def remove_waiting(identifier: str):
        service.drop(lambda message: message.id == identifier)
        return {"ok": True}

    @app.post("/api/files", dependencies=private)
    async def attach(request: Request, x_file_name: str = Header("file")):
        return await service.receive_file(request, x_file_name)

    @app.get("/api/files/{identifier}", dependencies=private)
    async def file(identifier: str):
        return service.file_response(identifier)

    @app.delete("/api/files/{identifier}", dependencies=private)
    async def detach(identifier: str):
        service.forget_file(identifier)
        return {"ok": True}

    @app.post("/api/files/{identifier}/reveal", dependencies=private)
    async def reveal(identifier: str):
        path = Path(service.file(identifier)["path"])
        await asyncio.to_thread(desktop.reveal, path)
        return {"ok": True}

    @app.get("/api/downloads", dependencies=private)
    async def downloads():
        return {"count": await service.downloads()}

    @app.post("/api/stop", dependencies=private)
    async def stop():
        service.stop()
        return {"ok": True}

    @app.post("/api/approval", dependencies=private)
    async def approval(body: ApprovalBody):
        return {"ok": service.answer(body.id, body.approved)}

    @app.post("/api/record", dependencies=private)
    async def record(body: RecordBody):
        await service.record(body.action, body.conversation, body.files)
        return {"ok": True}

    @app.post("/api/speak", dependencies=private)
    async def speak(body: SpeakBody):
        settings = service.settings
        if body.voice in VOICES:
            settings = settings.model_copy(update={"voice": body.voice})
        audio = await synthesize(body.text, settings)
        return Response(audio, media_type="audio/mpeg")

    @app.get("/api/phone", dependencies=private)
    async def phone():
        return service.remote.state()

    @app.post("/api/phone/start", dependencies=private)
    async def start_phone():
        on = service.settings.model_copy(update={"phone_access": True})
        service.update_settings(on)
        return {"ok": True}

    @app.post("/api/tailscale", dependencies=private)
    async def connect_tailscale():
        """Also opens the page again on which the user has to sign in."""
        await service.remote.connect_tailscale()
        return service.remote.state()

    @app.delete("/api/tailscale", dependencies=private)
    async def leave_tailscale():
        await service.remote.leave_tailscale()
        return service.remote.state()

    @app.post("/api/apps/{name}", dependencies=private)
    async def connect_app(name: str):
        return {"link": service.remote.connect_app(name)}

    @app.post("/api/apps/{name}/open", dependencies=private)
    async def open_app_page(name: str):
        if name not in APPS:
            raise HTTPException(404, "Not found")
        await asyncio.to_thread(webbrowser.open, APPS[name].page)
        return {"ok": True}

    @app.delete("/api/apps/{name}", dependencies=private)
    async def disconnect_app(name: str):
        service.remote.apps.disconnect(name)
        return service.remote.state()

    @app.delete("/api/phone/devices/{identifier}", dependencies=private)
    async def remove_device(identifier: str):
        await service.remote.remove([identifier])
        return {"ok": True}

    @app.delete("/api/phone/devices", dependencies=private)
    async def remove_all_devices():
        await service.remote.remove([item.id for item in service.remote.devices.all])
        return {"ok": True}

    @app.post("/api/flyout", dependencies=private)
    async def flyout(body: SwitchBody):
        await asyncio.to_thread(service.window.set_flyout, body.on)
        return {"on": service.window.flyout}

    @app.post("/api/flyout/drag", dependencies=private)
    async def drag_flyout():
        await asyncio.to_thread(service.window.drag)
        return {"ok": True}

    @app.get("/api/search", dependencies=private)
    async def search(text: str = Query(max_length=200)):
        return await asyncio.to_thread(service.store.search, text)

    @app.get("/api/conversations/{conversation}", dependencies=private)
    async def conversation_items(conversation: int):
        return service.history(conversation)

    @app.delete("/api/conversations/{conversation}", dependencies=private)
    async def delete_conversation(conversation: int):
        if service.busy:
            raise AgentError("Wait for the current task to finish first.")
        service.drop(lambda message: message.conversation == conversation)
        service.delete_conversation(conversation)
        return {"ok": True}

    # Other MCP servers. Only this computer can add one, because it runs a program here.

    def servers() -> list[dict[str, Any]]:
        return [item.describe() for item in service.connections.all]

    @app.get("/api/servers", dependencies=private)
    async def list_servers():
        return servers()

    @app.post("/api/servers", dependencies=private)
    async def add_server(body: ServerBody):
        await service.connections.add(body.name, body.source, body.secrets)
        return servers()

    @app.post("/api/servers/{identifier}/retry", dependencies=private)
    async def retry_server(identifier: str):
        service.connections.get(identifier).start()
        return servers()

    @app.delete("/api/servers/{identifier}", dependencies=private)
    async def remove_server(identifier: str):
        await service.connections.remove(identifier)
        return servers()

    @app.get("/api/schedules", dependencies=private)
    async def schedules():
        return service.schedules.all()

    @app.delete("/api/schedules/{identifier}", dependencies=private)
    async def cancel_schedule(identifier: int):
        return {"ok": service.schedules.cancel(identifier)}

    @app.get("/api/memories", dependencies=private)
    async def memories():
        return service.store.recall(limit=500)

    @app.delete("/api/memories/{memory}", dependencies=private)
    async def forget(memory: int):
        return {"ok": service.store.forget(memory)}

    return app


class LocalServer:
    """Runs the service on its own thread, beside the app window."""

    def __init__(self, service: Service, port: int = 0, phone: bool = False) -> None:
        self.service = service
        service.remote.available = phone
        self._socket = socket.socket()
        self._socket.bind(("127.0.0.1", port))
        self.port = service.port = self._socket.getsockname()[1]
        service.agent.tools_url = f"http://127.0.0.1:{self.port}/mcp"
        self.loop: asyncio.AbstractEventLoop | None = None
        self._server = uvicorn.Server(
            uvicorn.Config(
                create_app(service),
                log_config=None,
                access_log=False,  # Connection addresses contain the token
                timeout_graceful_shutdown=2,
            )
        )
        self._thread = threading.Thread(target=self._run, daemon=True)

    def new_url(self) -> str:
        """An address that opens the interface once."""
        # The part after # stays in the browser and is never sent over the network.
        return f"http://127.0.0.1:{self.port}/#{self.service.new_code()}"

    def _run(self) -> None:
        async def serve() -> None:
            self.loop = asyncio.get_running_loop()
            background = [
                asyncio.create_task(self.service.run_schedules()),
                asyncio.create_task(
                    self.service.updater.watch(lambda: self.service.settings.check_updates)
                ),
            ]
            if self.service.remote.available:
                await self.service.apply_phone_access()
            self.service.update_wake()
            self.service.start_work(self.service.connections.start())
            try:
                await self._server.serve(sockets=[self._socket])
            finally:
                for task in background:
                    task.cancel()
                self.service.wake.stop()
                await self.service.connections.close()
                await self.service.remote.stop()
                self.service.drop(lambda message: True)  # The queue ends with the program

        asyncio.run(serve())

    def start(self) -> None:
        self._thread.start()
        deadline = time.monotonic() + 15
        while not self._server.started:
            if not self._thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("The local server did not start")
            time.sleep(0.05)

    def stop_task(self) -> None:
        """Emergency stop, callable from any thread."""
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.service.stop)

    def send(self, event: dict[str, Any]) -> None:
        """Send an event to the interface, from any thread."""
        if self.loop is not None and not self.loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.service.broadcast(event), self.loop)

    def close(self) -> None:
        self.stop_task()
        self._server.should_exit = True
        self._thread.join(5)
        self.service.registry.close()
        self.service.handset.registry.close()

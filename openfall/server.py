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
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Literal

import httpx
import uvicorn
from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, hotkey, mcp
from .brain import claude_code, engines, free
from .brain.agent import Agent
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
from .core.registry import ToolError, ToolRegistry
from .core.schedule import ScheduleStore
from .core.voice import VOICES, Recorder, synthesize, transcribe
from .desktop import desktop
from .remote import RemoteLink
from .update import Updater, count_downloads
from .window import NoWindow

log = logging.getLogger(__name__)

SCHEDULE_CHECK_SECONDS = 10
SEND_SECONDS = 5
KEEP_ALIVE_SECONDS = 15
COUNT_SECONDS = 60 * 60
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


class FlyoutBody(BaseModel):
    on: bool


def history_items(
    messages: list[dict[str, Any]], files: list[dict[str, Any]] = ()
) -> list[dict[str, Any]]:
    """Turn stored messages into what the interface shows."""
    attached = {row["path"]: describe(row) for row in files if not row["call"]}
    sent = {row["call"]: describe(row) for row in files if row["call"]}
    results = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
    items: list[dict[str, Any]] = []
    for message in messages:
        if message["role"] == "user":
            text, paths = split_files(message["content"])
            known = [attached[path] for path in paths if path in attached]
            items.append({"type": "user", "text": text, "files": known})
        elif message["role"] == "assistant":
            calls = message.get("tool_calls", [])
            if message["content"]:
                kind = "progress" if calls else "reply"
                items.append({"type": kind, "text": message["content"]})
            for call in calls:
                result = results.get(call["id"], "Error: Interrupted")
                items.append(
                    {
                        "type": "tool",
                        "id": call["id"],
                        "tool": call["function"]["name"],
                        "arguments": json.loads(call["function"]["arguments"] or "{}"),
                        "ok": not result.startswith("Error: "),
                        "summary": result[:500],
                    }
                )
                if call["id"] in sent:
                    items.append({"type": "file", "file": sent[call["id"]]})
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
        self.agent = Agent(self.registry, self.store, self.settings)
        self.port = 0  # Set by the server
        self._sign_in = free.SignIn()
        self.busy = False
        self.recording = "off"
        self._record_action = ""
        self._downloads: tuple[float, int] | None = None
        for row in self.store.files(None):  # Attached before the last exit, but not sent
            self.forget_file(row["id"])
        self._sockets: set[WebSocket] = set()
        self._send_lock = asyncio.Lock()
        self._pending: dict[str, tuple[asyncio.Future, dict[str, Any]]] = {}
        self._tasks: set[asyncio.Task] = set()
        self.remote = RemoteLink(self)
        self.updater = Updater(
            self.broadcast, lambda: self.busy or self.recording != "off"
        )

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
        await self.listen_to(connection)

    async def listen_to(self, connection: WebSocket) -> None:
        """Send live events until the other side leaves."""
        async with self._send_lock:
            await connection.send_json(
                {
                    "type": "status",
                    "busy": self.busy,
                    "recording": self.recording,
                    "approvals": [event for _, event in self._pending.values()],
                }
            )
            self._sockets.add(connection)
        try:
            while True:
                await connection.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            self._sockets.discard(connection)

    # Approvals

    async def ask(self, request: ApprovalRequest) -> bool:
        identifier = secrets.token_hex(8)
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        event = {
            "type": "approval",
            "id": identifier,
            "tool": request.tool,
            # The rest of a description is advice for the AI model.
            "description": request.description.split("\n\n")[0],
            "arguments": json.loads(json.dumps(request.arguments, default=str)),
        }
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
        return history_items(self.store.messages(conversation), files)

    def start_chat(
        self,
        text: str,
        conversation: int | None,
        note: str = "",
        from_phone: bool = False,
        files: list[str] = (),
    ) -> int:
        text = text.strip()
        if not text and not files:
            raise AgentError("The message is empty.")
        if self.busy:
            raise AgentError("Another task is still running.")
        rows = [self.store.file(identifier) for identifier in files]
        for row in rows:
            # A file of another chat stays there, and one that was sent belongs to its task.
            if not row or row["call"] or row["conversation"] not in (None, conversation):
                raise AgentError("An attached file is no longer there. Attach it again.")
        if conversation is None or not self.has_conversation(conversation):
            title = text or ", ".join(row["name"] for row in rows)
            source = "phone" if from_phone else "computer"
            conversation = self.store.new_conversation(title, source)
        self.store.attach(list(files), conversation)
        self.busy = True
        self.start_work(self._chat(conversation, text, note, from_phone, rows))
        return conversation

    async def _chat(
        self, conversation: int, text: str, note: str, from_phone: bool,
        files: list[dict[str, Any]],
    ) -> None:
        details = {"conversation": conversation, "from_phone": from_phone}

        async def emit(event: dict[str, Any]) -> None:
            await self.broadcast({**event, **details})

        try:
            await self._tell_window(self.window.working, True)
            shown = [describe(row) for row in files]
            await emit({"type": "user", "text": text, "files": shown})
            text = with_files(text, [row["path"] for row in files])
            gate = PermissionGate(self.ask, self.settings.permission_mode)
            await self.agent.run(conversation, text, gate, emit, note)
        except AgentError as exc:
            await emit({"type": "error", "text": str(exc)})
        except Exception:
            log.exception("The task failed")
            await emit(
                {"type": "error", "text": "Something went wrong. Details are in the log."}
            )
        finally:
            await self._tell_window(self.window.working, False)
            self.busy = False
            await emit({"type": "idle"})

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
                if not self.busy and self.recording == "off":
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
            self.start_chat(item["task"], None, SCHEDULED_NOTE)
            text = f"Scheduled task started: {item['task'][:200]}"
        await self.broadcast({"type": "notice", "text": text})

    def stop(self) -> None:
        self.agent.stop()
        self._record_action = "cancel"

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
        recorder = Recorder()
        try:
            await asyncio.to_thread(recorder.start)
        except BaseException:
            self.recording = "off"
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
                self.start_chat(text, conversation, note, files=files)
            except AgentError as exc:
                await self.broadcast({"type": "notice", "text": str(exc)})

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
        if self.remote.available:
            self.start_work(self.apply_phone_access())

    async def set_effort(self, effort: Effort) -> None:
        """The only setting that a phone can change."""
        settings = self.settings.model_copy(update={"effort": effort})
        settings.save()
        self.settings = self.agent.settings = settings
        await self._show_speed()

    async def _show_speed(self) -> None:
        await self.broadcast({"type": "speed", "effort": self.settings.effort})

    def quit(self) -> None:
        self.stop()
        # After the answer, and on a thread that may wait for the window's own
        threading.Timer(0.3, self.window.quit).start()

    async def apply_phone_access(self) -> None:
        await (self.remote.start() if self.settings.phone_access else self.remote.stop())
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
        return await mcp.answer(message, self.registry, task.call)


async def _keep_alive(work: Any) -> AsyncIterator[str]:
    """One answer, with signs of life before it, because an approval can take long."""
    task = asyncio.ensure_future(work)
    try:
        while not (await asyncio.wait({task}, timeout=KEEP_ALIVE_SECONDS))[0]:
            yield ": waiting\n\n"
        yield f"event: message\ndata: {json.dumps(task.result())}\n\n"
    finally:
        task.cancel()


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
            text, status = "The free AI is connected. You can close this page.", 200
        except AgentError as exc:
            text, status = str(exc), 409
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
            _keep_alive(service.answer_mcp(message)), media_type="text/event-stream"
        )

    private = [Depends(authorise)]

    @app.get("/api/state", dependencies=private)
    async def state():
        return service.state()

    @app.put("/api/settings", dependencies=private)
    async def settings(body: Settings):
        service.update_settings(body)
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
        # Start again with the options this copy was started with
        service.start_work(service.updater.install(sys.argv[1:], service.quit))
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
        chat = service.start_chat(body.text, body.conversation, files=body.files)
        return {"conversation": chat}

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

    @app.post("/api/phone/disconnect", dependencies=private)
    async def disconnect_phones():
        await service.remote.disconnect()
        return {"ok": True}

    @app.post("/api/flyout", dependencies=private)
    async def flyout(body: FlyoutBody):
        await asyncio.to_thread(service.window.set_flyout, body.on)
        return {"ok": True}

    @app.post("/api/flyout/drag", dependencies=private)
    async def drag_flyout():
        await asyncio.to_thread(service.window.drag)
        return {"ok": True}

    @app.get("/api/conversations/{conversation}", dependencies=private)
    async def conversation_items(conversation: int):
        return service.history(conversation)

    @app.delete("/api/conversations/{conversation}", dependencies=private)
    async def delete_conversation(conversation: int):
        if service.busy:
            raise AgentError("Wait for the current task to finish first.")
        service.delete_conversation(conversation)
        return {"ok": True}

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
            try:
                await self._server.serve(sockets=[self._socket])
            finally:
                for task in background:
                    task.cancel()
                await self.service.remote.stop()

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

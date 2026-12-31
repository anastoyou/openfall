"""Control this computer from a phone or any browser, through a public address.

The phone gets its own small server on a second port, so the desktop interface and its
settings are never reachable from outside. The address reaches the phone in a QR code, with
a code that works once. After that the phone uses a token until it is removed.

There are two ways to get an address. With the user's free Tailscale account it stays the
same. The Cloudflare tunnel needs no account, but its address is new at every start, and the
phone finds it through relay.py. AI apps on the web need the permanent one. See apps.py.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import secrets
import socket
import time
import wave
import webbrowser
import zlib
from typing import TYPE_CHECKING, Annotated, Any, Literal

import httpx
import segno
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
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import mcp
from .apps import Apps
from .core import words
from .core.attachments import MAX_FILES
from .core.config import LANGUAGES, Effort, resource
from .core.devices import Device, DeviceStore, device_name
from .core.errors import AgentError
from .core.registry import ToolError
from .core.voice import spoken_note, synthesize, transcribe
from .desktop import desktop
from .handset import Answer
from .relay import RELAY, leave_note
from .tailscale import Tailscale
from .tunnel import Tunnel

if TYPE_CHECKING:
    from .server import Service

log = logging.getLogger(__name__)

WEB = resource("web")
WEB_FILES = {
    "phone.css": "text/css; charset=utf-8",
    "phone.js": "text/javascript; charset=utf-8",
    "common.js": "text/javascript; charset=utf-8",
    "assistant.js": "text/javascript; charset=utf-8",
    "icon.png": "image/png",
    **words.FILES,
}
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' blob:; media-src blob:; "
        f"connect-src 'self' {RELAY} https://*.trycloudflare.com "
        "https://*.ts.net; "
        "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
MAX_VOICE_BYTES = 8_000_000
MAX_TOKEN_BYTES = 200
MAX_MESSAGE_BYTES = 10_000_000  # Of an AI app on the web
LINK_SECONDS = 120
MOVE_SECONDS = 120
CLOSE_SECONDS = 2
NOTE_CHECK_SECONDS = 60
NOTE_SECONDS = 6 * 60 * 60  # The relay forgets a note after 12 hours
REMOVED, LEAVING = 4001, 1001  # Why a connection is closed. The page knows the first one
SCREEN_SIDE = 1440
SCREEN_QUALITY = 55
Fraction = Field(default=0, ge=0, le=1)


class PairBody(BaseModel):
    code: str = Field(max_length=200)


class ChatBody(BaseModel):
    text: str = Field(max_length=50_000)  # May be empty when there are files
    conversation: int | None = None
    note: str = Field(default="", max_length=20_000)  # What else may have been said
    files: list[str] = Field(default=[], max_length=MAX_FILES)
    # What the phone's own speech recognition understood, for each language
    heard: dict[str, list[Annotated[str, Field(max_length=2_000)]]] = Field(
        default={}, max_length=4
    )
    on: Literal["computer", "phone"] = "computer"  # What the task operates


class ApprovalBody(BaseModel):
    id: str
    approved: bool


class UndoBody(BaseModel):
    changes: list[int] = Field(min_length=1, max_length=1000)


class SpeedBody(BaseModel):
    effort: Effort


class SpeakBody(BaseModel):
    text: str = Field(max_length=20_000)
    language: str = Field(default="", max_length=10)


class InputBody(BaseModel):
    kind: Literal["move", "click", "double", "right", "scroll", "text", "keys"]
    x: float = Fraction
    y: float = Fraction
    monitor: int = Field(default=1, ge=1, le=16)
    notches: int = Field(default=0, ge=-20, le=20)
    text: str = Field(default="", max_length=5_000)


class RemoteLink:
    """The phone's server, tunnel and permissions. Used from the event loop thread."""

    def __init__(self, service: Service) -> None:
        self.service = service
        self.available = False  # True in the desktop app
        self.address = ""
        self.problem = ""
        self.port = 0
        self.devices = DeviceStore()
        self.apps = Apps()
        self._code = ""
        self._moves: dict[str, tuple[str, str, float]] = {}  # Device, token and end
        self._links: dict[str, tuple[str, str, float]] = {}  # Device, file and end
        self._sockets: dict[WebSocket, str] = {}  # And the device behind each
        self._notes: dict[str, tuple[str, float]] = {}  # What each was told, and when
        self._telling: asyncio.Task | None = None
        self._address_changed = asyncio.Event()
        self._server: uvicorn.Server | None = None
        self._serving: asyncio.Task | None = None
        self._tunnel: Tunnel | Tailscale | None = None
        self.joining: Tailscale | None = None  # Until its address works for the first time
        self._step = ""  # What the user has to do meanwhile
        self._opened = ""  # The page of Tailscale that was opened last

    # Starting and stopping

    async def start(self, tunnel: bool = True) -> None:
        if self._server is None:
            self._serve()
        if tunnel and self._tunnel is None:
            own = self.service.settings.tunnel == "tailscale"
            self._tunnel = self._open(Tailscale if own else Tunnel)

    def _serve(self) -> None:
        self._new_code()
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()  # Who comes before the server is ready waits instead of failing
        self.port = listener.getsockname()[1]
        self._server = uvicorn.Server(
            uvicorn.Config(
                create_phone_app(self),
                log_config=None,
                access_log=False,
                timeout_graceful_shutdown=1,
                ws_max_size=65_536,
            )
        )
        self._serving = asyncio.create_task(self._server.serve(sockets=[listener]))
        self._telling = asyncio.create_task(self._tell_devices())

    def _open(self, kind: type[Tunnel] | type[Tailscale]) -> Tunnel | Tailscale:
        loop = asyncio.get_running_loop()

        def report(address: str, problem: str) -> None:
            if not loop.is_closed():
                loop.call_soon_threadsafe(self._set_address, tunnel, address, problem)

        tunnel = kind(self.port, report)
        tunnel.start()
        return tunnel

    async def stop(self) -> None:
        if self._server is None:
            return
        for tunnel in filter(None, (self._tunnel, self.joining)):
            tunnel.stop()
        self.joining = None
        self._telling.cancel()
        self._moves.clear()
        self._links.clear()
        await self._close(list(self._sockets), LEAVING)
        self._server.should_exit = True
        await self._serving
        self._server = self._serving = self._tunnel = None
        self.address = self.problem = ""

    def _set_address(
        self, tunnel: Tunnel | Tailscale | None, address: str, problem: str
    ) -> None:
        if tunnel is not None and tunnel is self.joining:
            self._step = problem
            if not address:
                self._show_page(tunnel)
                self.changed()
                return
            if self._tunnel is not None:
                self._tunnel.stop()
            self._tunnel, self.joining = tunnel, None
            self.service.keep(tunnel="tailscale", phone_access=True)
        if tunnel is not self._tunnel:
            return  # A late report from a tunnel that was turned off
        self.address, self.problem = address, problem
        self._address_changed.set()
        self.changed()

    # The user's Tailscale account

    async def connect_tailscale(self) -> None:
        """What works now goes on until the new address works."""
        if not self.available:
            raise AgentError("Use the OpenFall app for this.")
        current = self.joining or self._tunnel
        if isinstance(current, Tailscale):
            self._opened = ""
            self._show_page(current)
            return
        await self.start(tunnel=False)
        self._step = self._opened = ""
        self.joining = self._open(Tailscale)
        self.changed()

    def _show_page(self, tunnel: Tailscale) -> None:
        if tunnel.page and tunnel.page != self._opened:
            self._opened = tunnel.page
            self.service.start_work(asyncio.to_thread(webbrowser.open, tunnel.page))

    async def leave_tailscale(self) -> None:
        """Use Cloudflare instead. The sign-in stays, and so does the address for later."""
        if self.joining:
            self.joining.stop()
            self.joining = None
        if isinstance(self._tunnel, Tailscale):
            self._tunnel.stop()
            self._tunnel = None
            self.address = self.problem = ""
        self.service.keep(tunnel="cloudflare")
        await self.service.apply_phone_access()

    @property
    def is_permanent(self) -> bool:
        return isinstance(self._tunnel, Tailscale)

    def connect_app(self, name: str) -> str:
        """A new private link for an AI app on the web."""
        if not self.is_permanent or not self.address:
            raise AgentError("Connect Tailscale first.")
        link = f"{self.address}/mcp/{self.apps.connect(name)}"
        self.changed()
        return link

    def changed(self) -> None:
        """Tell the desktop interface to fetch the new state. Phones ignore this."""
        self.service.start_work(self.service.broadcast({"type": "phone"}))

    async def _tell_devices(self) -> None:
        """Keep a note with the current address for each device."""
        while True:
            for device in self.devices.all if self.address else []:
                address, when = self._notes.get(device.id, ("", 0.0))
                # Not the monotonic clock, which can stop while the computer sleeps
                if address == self.address and 0 <= time.time() - when < NOTE_SECONDS:
                    continue
                try:
                    await self._tell(device.id, self.address)
                except httpx.HTTPError as exc:
                    log.info("A device could not be told the address yet: %s", exc)
                except Exception:
                    log.exception("A device could not be told the address")
            self._address_changed.clear()
            try:
                await asyncio.wait_for(self._address_changed.wait(), NOTE_CHECK_SECONDS)
            except TimeoutError:
                pass

    async def _tell(self, identifier: str, address: str) -> None:
        keys = await asyncio.to_thread(self.devices.keys, identifier)
        if keys and self.devices.has(identifier):
            await asyncio.to_thread(leave_note, *keys, address)
            self._notes[identifier] = address, time.time()

    # Permissions

    def _new_code(self) -> None:
        self._code = secrets.token_urlsafe(24)

    async def pair(self, code: str, agent: str = "", before: str = "") -> dict[str, Any]:
        """Let a device in with the code it scanned, or with the one from `move`."""
        if secrets.compare_digest(code.encode(), self._code.encode()):
            self._new_code()
            device, token = self.devices.add(device_name(agent))
            known = self.devices.find(before)
            if known:  # The same device again
                self.service.rename_device(known.id, device.id)
                await self.remove([known.id])
            log.info("A device was added: %s", device.name)
            identifier = device.id
        else:
            identifier, token, until = self._moves.pop(code, ("", "", 0.0))
            if until < time.monotonic() or not self.devices.has(identifier):
                raise HTTPException(401, "This QR code was already used. Scan the new one.")
        self.changed()
        keys = await asyncio.to_thread(self.devices.keys, identifier)
        find = {"topic": keys[0], "key": keys[1].hex()} if keys else None
        return {"token": token, "find": find}

    def move(self, token: str) -> str:
        """A code for a device that comes from an old address to this one.

        The token itself would stay in the history of its browser.
        """
        device = self.devices.find(token)
        if device is None:
            raise HTTPException(401, "This device was removed on the computer.")
        now = time.monotonic()
        self._moves = {key: item for key, item in self._moves.items() if item[2] > now}
        code = secrets.token_urlsafe(24)
        self._moves[code] = (device.id, token, now + MOVE_SECONDS)
        return code

    def link(self, identifier: str, device: Device) -> str:
        """An address that saves one file, because a phone's download cannot send a token.

        It works for a short time. The Android app asks twice: first the page, then the
        phone's own download service.
        """
        now = time.monotonic()
        self._links = {key: item for key, item in self._links.items() if item[2] > now}
        secret = secrets.token_urlsafe(32)
        self._links[secret] = (device.id, identifier, now + LINK_SECONDS)
        return f"/files/{secret}"

    def linked_file(self, secret: str) -> str:
        device, identifier, until = self._links.get(secret, ("", "", 0.0))
        if until < time.monotonic() or not self.devices.has(device):
            raise HTTPException(404, "This link has ended. Save the file again.")
        return identifier

    async def remove(self, identifiers: list[str]) -> None:
        """Withdraw access from these devices at once and for good."""
        self._new_code()  # A lost phone may have seen the old one on the computer's screen
        lost = [item for item, device in self._sockets.items() if device in identifiers]
        for connection in lost:
            self.service.stop_sending(connection)
            self.service.handset.disconnect(self._sockets[connection], connection)
        try:
            self.devices.remove(identifiers)
            await asyncio.to_thread(self.devices.forget_unused_secret)
        finally:
            self.service.forget_devices(identifiers)
            for identifier in identifiers:
                self._notes.pop(identifier, None)
            await self._close(lost, REMOVED)
            self.changed()

    async def _close(self, connections: list[WebSocket], reason: int) -> None:
        async def close(connection: WebSocket) -> None:
            try:  # A phone without a signal would not answer for a long time.
                await asyncio.wait_for(connection.close(reason), CLOSE_SECONDS)
            except (TimeoutError, RuntimeError, WebSocketDisconnect):
                pass  # It may also have left in this moment

        await asyncio.gather(*map(close, connections))

    async def connect(self, connection: WebSocket) -> None:
        """The first message must be the token, which keeps it out of addresses."""
        await connection.accept()
        try:
            token = await asyncio.wait_for(connection.receive_text(), 10)
        except (TimeoutError, KeyError, RuntimeError):
            token = ""
        device = self.devices.find(token)
        if device is None:
            await connection.close(REMOVED)
            return
        self._sockets[connection] = device.id
        self.devices.was_seen(device)
        self.changed()
        try:
            await self.service.listen_to(
                connection, lambda text: self._heard(connection, device.id, text)
            )
        finally:
            self.service.handset.disconnect(device.id, connection)
            self._sockets.pop(connection, None)
            self.changed()

    def _heard(self, connection: WebSocket, device: str, text: str) -> None:
        """The app says whether it may operate its phone."""
        try:
            message = json.loads(text)
            on = message["type"] == "handset" and message["on"] is True
        except (ValueError, KeyError, TypeError):
            return
        change = self.service.handset.connect if on else self.service.handset.disconnect
        change(device, connection)

    # For the desktop interface

    def state(self) -> dict[str, Any]:
        rows: list[str] = []
        link = ""
        if self.address:
            link = f"{self.address}/#{self._code}"
            code = segno.make(link, error="m", micro=False)
            rows = ["".join(map(str, row)) for row in code.matrix]
        return {
            "on": self._server is not None,
            "problem": self.problem,
            "tailscale": {
                "on": self.is_permanent,
                "address": self.address if self.is_permanent else "",
                "joining": self.joining is not None,
                "step": self._step if self.joining else "",
                "page": bool(getattr(self.joining or self._tunnel, "page", "")),
            },
            "apps": self.apps.state(),
            "qr": rows,
            "link": link,
            "devices": [
                {**device.model_dump(exclude={"token"}),
                 "connected": device.id in self._sockets.values()}
                for device in self.devices.all
            ],
            "connected": len(self._sockets),
            "can_remember": self.devices.can_remember,
        }


# Screen and input


def capture_screen(monitor: int, known: str) -> tuple[bytes, str, int]:
    """A picture of a monitor, its fingerprint and the number of monitors.

    The picture is empty when it matches the fingerprint the phone already has.
    """
    from .tools.screen import grab

    image, _, count = grab(monitor=monitor)
    mark = f"{min(monitor, count)}-{zlib.crc32(image.tobytes()):08x}"
    if mark == known:
        return b"", mark, count
    image.thumbnail((SCREEN_SIDE, SCREEN_SIDE))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=SCREEN_QUALITY)
    return buffer.getvalue(), mark, count


def do_input(body: InputBody) -> None:
    """Mouse and keyboard, used directly by the person holding the phone."""
    if body.kind == "text":
        desktop.type_text(body.text)
        return
    if body.kind == "keys":
        desktop.press(body.text)
        return
    import mss

    with mss.MSS() as capture:
        area = capture.monitors[min(body.monitor, len(capture.monitors) - 1)]
    x = area["left"] + round(body.x * (area["width"] - 1))
    y = area["top"] + round(body.y * (area["height"] - 1))
    if body.kind == "move":
        desktop.point(x, y)
        return
    if body.kind == "scroll":
        desktop.scroll(x, y, body.notches)
        return
    button = "right" if body.kind == "right" else "left"
    desktop.click(x, y, button, 2 if body.kind == "double" else 1)


# Server


def create_phone_app(phone: RemoteLink) -> FastAPI:
    service = phone.service
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "*.trycloudflare.com", "*.ts.net"],
    )

    async def authorise(x_openfall_token: str = Header("")) -> Device:
        device = phone.devices.find(x_openfall_token)
        if device is None:
            raise HTTPException(401, "Scan the QR code on the computer again.")
        return device

    @app.middleware("http")
    async def add_headers(request, call_next):
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    @app.exception_handler(AgentError)
    @app.exception_handler(ToolError)
    async def expected_error(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def not_understood(_, exc):
        """Without what was sent, because that may be a private text from the screen."""
        places = {".".join(str(part) for part in error["loc"]) for error in exc.errors()}
        log.warning("A phone sent something unexpected: %s", ", ".join(sorted(places)[:5]))
        return JSONResponse({"detail": "Check the values and try again."}, 422)

    @app.get("/")
    async def index():
        return FileResponse(WEB / "phone.html", media_type="text/html; charset=utf-8")

    @app.get("/web/{name}")
    async def web_file(name: str):
        if name not in WEB_FILES:
            raise HTTPException(404, "Not found")
        return FileResponse(WEB / name, media_type=WEB_FILES[name])

    @app.get("/worker.js")
    async def worker():
        """At the top, because a browser lets it answer only for addresses below its own."""
        return FileResponse(WEB / "worker.js", media_type="text/javascript; charset=utf-8")

    @app.post("/api/pair")
    async def pair(
        body: PairBody, user_agent: str = Header(""), x_openfall_token: str = Header("")
    ):
        return await phone.pair(body.code, user_agent, x_openfall_token)

    @app.post("/api/move")
    async def move(request: Request):
        """Called by our page at an old address, so another origin may read the answer."""
        headers = {"Access-Control-Allow-Origin": "*"}
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_TOKEN_BYTES:
                break  # Too long for a token, so it is refused below
        try:
            code = phone.move(data.decode(errors="replace"))
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, exc.status_code, headers)
        return JSONResponse({"code": code}, headers=headers)

    @app.websocket("/ws")
    async def events(websocket: WebSocket):
        await phone.connect(websocket)

    @app.post("/mcp/{secret}")
    async def tools(secret: str, request: Request):
        """For AI apps on the web, which show no sign of who they are but the link."""
        link = phone.apps.find(secret) if phone.is_permanent else None
        limit = MAX_MESSAGE_BYTES if link else MAX_TOKEN_BYTES
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > limit:
                break
        if link is None:
            raise HTTPException(404, "Not found")
        if len(data) > limit:
            raise HTTPException(413, "Check the values and try again.")
        try:
            message = json.loads(data)
        except ValueError:
            message = None
        if not isinstance(message, dict):
            raise HTTPException(400, "Check the values and try again.")
        if phone.apps.was_used(link):
            phone.changed()
        answer = service.answer_app(link.name, message)
        if message.get("method") == "tools/call":
            return StreamingResponse(
                mcp.keep_alive(answer), media_type="text/event-stream"
            )
        reply = await answer
        return JSONResponse(reply) if reply else Response(status_code=202)

    private = [Depends(authorise)]

    @app.get("/api/state", dependencies=private)
    async def state():
        chats = service.store.conversations()
        return {"conversations": [
            chat
            for source in ("phone", "computer")
            for chat in [row for row in chats if row["source"] == source][:50]
        ]}

    @app.get("/api/search", dependencies=private)
    async def search(text: str = Query(max_length=200)):
        return await asyncio.to_thread(service.store.search, text)

    @app.get("/api/conversations/{conversation}", dependencies=private)
    async def items(conversation: int):
        return service.history(conversation)

    @app.post("/api/chat")
    async def chat(body: ChatBody, x_openfall_token: str = Header("")):
        device = await authorise(x_openfall_token)
        note = spoken_note(body.heard) if body.heard else body.note
        return service.send(
            body.text, body.conversation, note, True, body.files, device.id,
            on_phone=body.on == "phone",
        )

    @app.post("/api/handset")
    async def handset(answer: Answer, x_openfall_token: str = Header("")):
        """The app answers after it did something on its phone."""
        device = await authorise(x_openfall_token)
        return {"ok": service.handset.answered(device.id, answer)}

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

    @app.post("/api/files/{identifier}/link")
    async def link(identifier: str, x_openfall_token: str = Header("")):
        device = await authorise(x_openfall_token)
        service.file(identifier)
        return {"link": phone.link(identifier, device)}

    @app.get("/files/{secret}")
    async def save_file(secret: str):
        return service.file_response(phone.linked_file(secret), download=True)

    @app.post("/api/stop", dependencies=private)
    async def stop():
        service.stop()
        return {"ok": True}

    @app.post("/api/approval", dependencies=private)
    async def approval(body: ApprovalBody):
        return {"ok": service.answer(body.id, body.approved)}

    @app.post("/api/voice", dependencies=private)
    async def voice(request: Request):
        """Turn a WAV recording into words, which the person checks before sending."""
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_VOICE_BYTES:
                raise HTTPException(413, "That recording is too long.")
        try:
            with wave.open(io.BytesIO(data)) as file:
                file.getnframes()
        except (wave.Error, EOFError) as exc:
            raise HTTPException(400, "The recording could not be read.") from exc
        text, note = await transcribe(bytes(data), service.settings)
        if not text:
            raise AgentError("I did not hear any words.")
        return {"text": text, "note": note}

    async def current_speed() -> dict[str, Any]:
        # Only Claude Code has this choice.
        available = (await service.engine()).get("provider") == "claude-code"
        return {"effort": service.settings.effort, "available": available}

    @app.get("/api/speed", dependencies=private)
    async def speed():
        return await current_speed()

    @app.put("/api/speed", dependencies=private)
    async def set_speed(body: SpeedBody):
        await service.set_effort(body.effort)
        return await current_speed()

    @app.post("/api/speak", dependencies=private)
    async def speak(body: SpeakBody):
        settings = service.settings
        if body.language in LANGUAGES and not body.language.startswith("en-"):
            chosen = {"language": body.language, "voice": "native"}
            settings = settings.model_copy(update=chosen)
        audio = await synthesize(body.text, settings)
        return Response(audio, media_type="audio/mpeg")

    @app.get("/api/screen", dependencies=private)
    async def screen(monitor: int = 1, known: str = ""):
        try:
            picture, mark, count = await asyncio.to_thread(
                capture_screen, max(1, monitor), known
            )
        except ToolError:
            raise
        except Exception as exc:
            log.warning("The screen could not be captured: %s", exc)
            text = "The screen is not available. The computer may be locked."
            raise AgentError(text) from exc
        headers = {"X-Screen": mark, "X-Monitors": str(count)}
        if not picture:
            return Response(status_code=204, headers=headers)
        return Response(picture, media_type="image/jpeg", headers=headers)

    @app.post("/api/input", dependencies=private)
    async def use_input(body: InputBody):
        await asyncio.to_thread(do_input, body)
        return {"ok": True}

    return app

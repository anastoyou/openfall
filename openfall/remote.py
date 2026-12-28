"""Control this computer from a phone or any browser, through a temporary address.

The phone gets its own small server on a second port, so the desktop interface and its
settings are never reachable from outside. The Cloudflare tunnel needs no account, domain
or shared Wi-Fi. Its address is new at every start and reaches the phone in a QR code, with
a code that works once. After that the phone uses a token that lasts until OpenFall closes.
"""

from __future__ import annotations

import asyncio
import io
import logging
import secrets
import socket
import time
import wave
import zlib
from typing import TYPE_CHECKING, Any, Literal

import segno
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .core.attachments import MAX_FILES
from .core.config import Effort, resource
from .core.errors import AgentError
from .core.registry import ToolError
from .core.voice import synthesize, transcribe
from .desktop import desktop
from .tunnel import Tunnel

if TYPE_CHECKING:
    from .server import Service

log = logging.getLogger(__name__)

WEB = resource("web")
WEB_FILES = {
    "phone.css": "text/css; charset=utf-8",
    "phone.js": "text/javascript; charset=utf-8",
    "common.js": "text/javascript; charset=utf-8",
    "icon.png": "image/png",
}
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' blob:; media-src blob:; "
        "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
MAX_VOICE_BYTES = 8_000_000
LINK_SECONDS = 120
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


class ApprovalBody(BaseModel):
    id: str
    approved: bool


class SpeedBody(BaseModel):
    effort: Effort


class SpeakBody(BaseModel):
    text: str = Field(max_length=20_000)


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
        self._code = ""
        self._tokens: set[str] = set()
        self._links: dict[str, tuple[str, float]] = {}
        self._sockets: set[WebSocket] = set()
        self._server: uvicorn.Server | None = None
        self._serving: asyncio.Task | None = None
        self._tunnel: Tunnel | None = None

    # Starting and stopping

    async def start(self, tunnel: bool = True) -> None:
        if self._server is not None:
            return
        self._new_code()
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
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
        if tunnel:
            loop = asyncio.get_running_loop()

            def report(address: str, problem: str) -> None:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(self._set_address, current, address, problem)

            self._tunnel = current = Tunnel(self.port, report)
            current.start()

    async def stop(self) -> None:
        if self._server is None:
            return
        if self._tunnel is not None:
            self._tunnel.stop()
        await self.disconnect()
        self._server.should_exit = True
        await self._serving
        self._server = self._serving = self._tunnel = None
        self.address = self.problem = ""

    def _set_address(self, tunnel: Tunnel, address: str, problem: str) -> None:
        if tunnel is not self._tunnel:
            return  # A late report from a tunnel that was turned off
        self.address, self.problem = address, problem
        self.changed()

    def changed(self) -> None:
        """Tell the desktop interface to fetch the new state. Phones ignore this."""
        self.service.start_work(self.service.broadcast({"type": "phone"}))

    # Permissions

    def _new_code(self) -> None:
        self._code = secrets.token_urlsafe(24)

    def pair(self, code: str) -> str:
        if not secrets.compare_digest(code.encode(), self._code.encode()):
            raise HTTPException(401, "This QR code was already used. Scan the new one.")
        self._new_code()
        token = secrets.token_urlsafe(32)
        self._tokens.add(token)
        log.info("A phone was connected")
        self.changed()
        return token

    def allows(self, token: str) -> bool:
        given = token.encode()
        return any(secrets.compare_digest(given, known.encode()) for known in self._tokens)

    def link(self, identifier: str) -> str:
        """An address that saves one file, because a phone's download cannot send a token.

        It works for a short time. The Android app asks twice: first the page, then the
        phone's own download service.
        """
        now = time.monotonic()
        self._links = {key: item for key, item in self._links.items() if item[1] > now}
        secret = secrets.token_urlsafe(32)
        self._links[secret] = (identifier, now + LINK_SECONDS)
        return f"/files/{secret}"

    def linked_file(self, secret: str) -> str:
        identifier, until = self._links.get(secret, ("", 0.0))
        if until < time.monotonic():
            raise HTTPException(404, "This link has ended. Save the file again.")
        return identifier

    async def disconnect(self) -> None:
        """Withdraw access from every phone."""
        self._tokens.clear()
        self._links.clear()
        self._new_code()
        for connection in list(self._sockets):
            try:
                await connection.close(4001)
            except RuntimeError:
                pass
        self.changed()

    async def connect(self, connection: WebSocket) -> None:
        """The first message must be the token, which keeps it out of addresses."""
        await connection.accept()
        try:
            token = await asyncio.wait_for(connection.receive_text(), 10)
        except (TimeoutError, KeyError, RuntimeError):
            token = ""
        if not self.allows(token):
            await connection.close(4001)
            return
        self._sockets.add(connection)
        self.changed()
        try:
            await self.service.listen_to(connection)
        finally:
            self._sockets.discard(connection)
            self.changed()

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
            "qr": rows,
            "link": link,
            "paired": len(self._tokens),
            "connected": len(self._sockets),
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
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "*.trycloudflare.com"]
    )

    async def authorise(x_openfall_token: str = Header("")) -> None:
        if not phone.allows(x_openfall_token):
            raise HTTPException(401, "Scan the QR code on the computer again.")

    @app.middleware("http")
    async def add_headers(request, call_next):
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    @app.exception_handler(AgentError)
    @app.exception_handler(ToolError)
    async def expected_error(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/")
    async def index():
        return FileResponse(WEB / "phone.html", media_type="text/html; charset=utf-8")

    @app.get("/web/{name}")
    async def web_file(name: str):
        if name not in WEB_FILES:
            raise HTTPException(404, "Not found")
        return FileResponse(WEB / name, media_type=WEB_FILES[name])

    @app.post("/api/pair")
    async def pair(body: PairBody):
        return {"token": phone.pair(body.code)}

    @app.websocket("/ws")
    async def events(websocket: WebSocket):
        await phone.connect(websocket)

    private = [Depends(authorise)]

    @app.get("/api/state", dependencies=private)
    async def state():
        chats = service.store.conversations()
        return {"conversations": [
            chat
            for source in ("phone", "computer")
            for chat in [row for row in chats if row["source"] == source][:50]
        ]}

    @app.get("/api/conversations/{conversation}", dependencies=private)
    async def items(conversation: int):
        return service.history(conversation)

    @app.post("/api/chat", dependencies=private)
    async def chat(body: ChatBody):
        chat = service.start_chat(
            body.text, body.conversation, body.note, from_phone=True, files=body.files
        )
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

    @app.post("/api/files/{identifier}/link", dependencies=private)
    async def link(identifier: str):
        service.file(identifier)
        return {"link": phone.link(identifier)}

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
        audio = await synthesize(body.text, service.settings)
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

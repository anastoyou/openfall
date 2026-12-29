"""The tools of other MCP servers, which the user adds in Settings.

A server is a program that this computer starts, or an address on the web. Its tools join
OpenFall's own, so every engine can use them and the user is asked in the same way. What a
server says about itself is not proof: a tool that it calls harmless is still treated as a
change, and every other one as risky.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import ipaddress
import itertools
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import subprocess
from collections import deque
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import keyring
from keyring.errors import KeyringError
from PIL import Image
from pydantic import BaseModel, TypeAdapter, ValidationError

from . import __version__
from .core.config import (
    APP,
    MACOS,
    WINDOWS,
    child_environment,
    data_dir,
    end_program,
    no_window,
)
from .core.errors import AgentError
from .core.permissions import Risk
from .core.registry import Tool, ToolError, ToolRegistry, ToolResult, simplify_schema
from .mcp import METHOD_NOT_FOUND, VERSIONS

log = logging.getLogger(__name__)

START_SECONDS = 90  # The first start may download the program
CALL_SECONDS = 300
CLOSE_SECONDS = 2
RETRY_SECONDS = (10, 30, 120, 300)  # The network may not be there yet
MAX_SERVERS = 20
MAX_TOOLS = 100  # Of one server
MAX_PAGES = 20
MAX_BYTES = 32 * 1024 * 1024  # One answer can hold a picture
MAX_DESCRIPTION = 1_500
MAX_NAME = 48  # Claude Code adds its own part, and 64 is the limit of all services
KEEP_ERRORS = 5  # Lines
NAME = re.compile(r"[A-Za-z0-9_-]{1,100}")


class SessionEnded(Exception):
    """A server on the web no longer knows us. It did not do what was asked."""


class Saved(BaseModel):
    """What is kept in a file. The values of the secrets are in the password store."""

    id: str
    name: str
    command: list[str] = []
    url: str = ""
    secrets: list[str] = []  # Their names

    @property
    def source(self) -> str:
        return self.url or subprocess.list2cmdline(self.command)


Entry = tuple[Saved, dict[str, str]]  # A new server and its secrets


# Reading what the user entered


def _split(command: str) -> list[str]:
    if not WINDOWS:
        try:
            return shlex.split(command)
        except ValueError as exc:
            raise AgentError("A quotation mark is missing in the command.") from exc
    import ctypes
    from ctypes import wintypes

    split = ctypes.windll.shell32.CommandLineToArgvW
    split.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    split.restype = ctypes.POINTER(wintypes.LPWSTR)
    count = ctypes.c_int()
    parts = split(command, ctypes.byref(count))
    try:
        return [parts[index] for index in range(count.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(parts, ctypes.c_void_p))


def _check_address(url: str) -> str:
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        _ = parts.port
    except ValueError:
        host = ""
    if not host or parts.scheme not in ("http", "https"):
        raise AgentError("The address is not valid. It starts with https://")
    if parts.username or parts.password:
        raise AgentError("Enter the password under Secrets, not in the address.")
    if parts.scheme == "https" or host == "localhost" or host.endswith(".local"):
        return url
    with contextlib.suppress(ValueError):
        if ipaddress.ip_address(host).is_private:  # Also this computer itself
            return url
    raise AgentError(
        "This address is not encrypted, so others could read along. Use one that starts "
        "with https://"
    )


def _read_secrets(text: str) -> dict[str, str]:
    """One in each line, as NAME=value or Name: value."""
    found = {}
    for line in filter(None, map(str.strip, text.splitlines())):
        parts = re.split(r"\s*[=:]\s*", line, maxsplit=1)
        if len(parts) != 2 or not NAME.fullmatch(parts[0]):
            raise AgentError("Write each secret in its own line, such as TOKEN=abc123.")
        found[parts[0]] = parts[1]
    return found


def _entry(name: str, command: list[str], url: str, values: dict[str, str]) -> Entry:
    if url:
        _check_address(url)
    elif not command or not command[0]:
        raise AgentError("Enter the command or the address of the server.")
    name = " ".join(name.split())[:40]
    if not name:  # A guess, such as "server-github" or "example.com"
        host = urlsplit(url).hostname if url else ""
        words = [part for part in command[1:] if not part.startswith("-")] or command
        name = host or re.split(r"[\\/]", words[0])[-1].split("@")[0] or "server"
    for item in values:
        if not NAME.fullmatch(item):
            raise AgentError(f"{item} is not a valid name for a secret.")
    saved = Saved(
        id=secrets.token_hex(4), name=name, command=command, url=url, secrets=list(values)
    )
    return saved, values


def _read_json(name: str, text: str, more: dict[str, str]) -> list[Entry]:
    """The form that nearly every server shows in its instructions."""
    try:
        data = json.loads(text)
        for key in ("mcpServers", "servers", "mcp"):
            data = data.get(key, data)
        if any(isinstance(data.get(key), str) for key in ("command", "url", "serverUrl")):
            data = {name: data}
        entries = []
        for key, item in data.items():
            command = [item["command"], *item.get("args", [])] if "command" in item else []
            url = item.get("url") or item.get("serverUrl") or ""
            values = {**(item.get("env") or {}), **(item.get("headers") or {}), **more}
            entries.append(_entry(
                name if name and len(data) == 1 else key, [str(part) for part in command],
                str(url), {str(k): str(v) for k, v in values.items()},
            ))
    except (ValueError, AttributeError, KeyError, TypeError) as exc:
        raise AgentError(
            "This JSON could not be read. Copy the whole part from { to } of the "
            "server's instructions."
        ) from exc
    if not entries:
        raise AgentError("There is no server in this JSON.")
    return entries


def read_entries(name: str, source: str, secret_lines: str) -> list[Entry]:
    source, values = source.strip(), _read_secrets(secret_lines)
    if source.startswith("{"):
        return _read_json(name, source, values)
    if re.match(r"https?://", source, re.I):
        return [_entry(name, [], source, values)]
    return [_entry(name, _split(source) if source else [], "", values)]


# Talking to a server


class _Link:
    """Requests and their answers. How they travel is up to the two kinds below."""

    def __init__(self, changed: Callable[[], None]) -> None:
        self.version = VERSIONS[0]
        self.closed = False
        self._changed = changed
        self._numbers = itertools.count(1)

    async def open(self) -> None:
        raise NotImplementedError

    async def ask(self, message: dict[str, Any]) -> dict[str, Any]:
        """Send a request and wait for the whole reply."""
        raise NotImplementedError

    async def tell(self, message: dict[str, Any]) -> None:
        """Send something that has no reply."""
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        number = next(self._numbers)
        message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
        try:
            reply = await self.ask(message)
        except asyncio.CancelledError:  # The user pressed stop, or it took too long
            params = {"requestId": number, "reason": "The user stopped it"}
            if method == "tools/call" and not self.closed:
                with contextlib.suppress(Exception):
                    told = self.notify("notifications/cancelled", params)
                    await asyncio.wait_for(told, 1)
            raise
        if "error" in reply:
            error = reply["error"] if isinstance(reply["error"], dict) else {}
            raise ToolError(f"The server says: {str(error.get('message'))[:1000]}")
        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        await self.tell({"jsonrpc": "2.0", "method": method, "params": params or {}})

    async def handle(self, message: dict[str, Any]) -> None:
        """Something that the server sent by itself."""
        if message.get("method") == "notifications/tools/list_changed":
            self._changed()
        if "id" not in message or "method" not in message:
            return
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        if message["method"] == "ping":
            reply["result"] = {}
        else:  # It may not use our AI, see our folders or question the user
            reply["error"] = {"code": METHOD_NOT_FOUND, "message": "Not supported"}
        await self.tell(reply)


def _find(program: str) -> str:
    """Apps started from an icon often lack the terminal's PATH."""
    path = child_environment().get("PATH", "")
    if not WINDOWS:
        more = [Path.home() / ".local/bin", Path("/usr/local/bin")]
        if MACOS:
            more.append(Path("/opt/homebrew/bin"))
        path = os.pathsep.join([path, *map(str, more)])
    found = shutil.which(program, path=path)
    if not found:
        if program in ("npx", "node"):
            raise AgentError(
                f"The program {program} was not found on this computer. It is a part of "
                "Node.js, which is free at nodejs.org."
            )
        if program in ("uvx", "uv"):
            raise AgentError(
                f"The program {program} was not found on this computer. It is a part of "
                "uv, which is free at docs.astral.sh/uv."
            )
        raise AgentError(f"The program {program} was not found on this computer.")
    return found


class _Program(_Link):
    """A program on this computer. It gets one message per line, and answers like that."""

    def __init__(
        self, command: list[str], values: dict[str, str], changed: Callable[[], None],
        ended: Callable[[str], None],
    ) -> None:
        super().__init__(changed)
        self._command = command
        self._values = values
        self._ended = ended
        self._waiting: dict[int, asyncio.Future] = {}
        self._errors: deque[str] = deque(maxlen=KEEP_ERRORS)
        self._process: asyncio.subprocess.Process | None = None
        self._readers: list[asyncio.Task] = []

    async def open(self) -> None:
        program = _find(self._command[0])
        env = {**child_environment(), **self._values}
        # A script such as npx needs the programs next to it.
        env["PATH"] = os.pathsep.join([env.get("PATH", ""), str(Path(program).parent)])
        try:
            self._process = await asyncio.create_subprocess_exec(
                program, *self._command[1:],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                limit=MAX_BYTES, env=env, cwd=Path.home(),
                start_new_session=not WINDOWS, **no_window(),
            )
        except (OSError, ValueError) as exc:
            raise AgentError(f"The program could not be started: {exc}") from exc
        self._readers = [
            asyncio.create_task(self._read()), asyncio.create_task(self._read_errors())
        ]

    async def _read(self) -> None:
        try:
            while line := await self._process.stdout.readline():
                try:
                    data = json.loads(line)
                except ValueError:
                    continue  # Some programs also print other things
                for message in data if isinstance(data, list) else [data]:
                    if not isinstance(message, dict):
                        continue
                    waiting = self._waiting.get(message.get("id"))
                    if "method" in message or waiting is None:
                        await self.handle(message)
                    elif not waiting.done():
                        waiting.set_result(message)
        except (ValueError, OSError) as exc:
            log.warning("Could not read from an MCP server: %s", exc)
        await self._stopped()

    async def _read_errors(self) -> None:
        with contextlib.suppress(ValueError, OSError):
            while line := await self._process.stderr.readline():
                if text := line.decode("utf-8", "replace").strip():
                    self._errors.append(text[:300])

    async def _stopped(self) -> None:
        if self.closed:
            return
        self.closed = True
        with contextlib.suppress(TimeoutError):  # Its last words say why
            await asyncio.wait_for(asyncio.shield(self._readers[1]), 1)
        problem = "The program stopped."
        if self._errors:
            problem = f"The program stopped. Its last message: {self._errors[-1]}"
        for future in self._waiting.values():
            if not future.done():
                future.set_exception(AgentError(problem))
        await end_program(self._process)
        self._ended(problem)

    async def ask(self, message: dict[str, Any]) -> dict[str, Any]:
        future = asyncio.get_running_loop().create_future()
        self._waiting[message["id"]] = future
        try:
            await self.tell(message)
            return await future
        finally:
            self._waiting.pop(message["id"], None)
            if future.done() and not future.cancelled():
                future.exception()  # It was reported by whoever waited

    async def tell(self, message: dict[str, Any]) -> None:
        if self.closed:
            raise AgentError("The program stopped.")
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):  # It ends then
            self._process.stdin.write(json.dumps(message).encode("utf-8") + b"\n")
            await self._process.stdin.drain()

    async def close(self) -> None:
        self.closed = True
        if self._process is None:
            return
        with contextlib.suppress(OSError):
            self._process.stdin.close()  # This asks it to leave
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._process.wait(), CLOSE_SECONDS)
        await end_program(self._process)
        for reader in self._readers:
            reader.cancel()


class _Address(_Link):
    """A server on the web, which gets each message as a request of its own."""

    def __init__(
        self, url: str, headers: dict[str, str], changed: Callable[[], None]
    ) -> None:
        super().__init__(changed)
        self._url = url
        self._session = ""
        # Redirects are not followed, because the secrets would go to another place.
        self._client = httpx.AsyncClient(
            headers={
                "User-Agent": f"openfall/{__version__}",
                **headers,
                "Accept": "application/json, text/event-stream",
            },
            timeout=httpx.Timeout(20, read=CALL_SECONDS),
        )

    async def open(self) -> None:
        pass  # The first request does it

    def _headers(self) -> dict[str, str]:
        headers = {"MCP-Protocol-Version": self.version}
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        return headers

    @contextlib.asynccontextmanager
    async def _send(self, message: dict[str, Any]) -> AsyncIterator[httpx.Response]:
        try:
            async with self._client.stream(
                "POST", self._url, json=message, headers=self._headers()
            ) as response:
                code = response.status_code
                if code == 404 and self._session:
                    raise SessionEnded
                if code in (401, 403):
                    raise AgentError(
                        "The server asks for a sign-in. Remove it, and add it again with "
                        "its key under Secrets, such as: Authorization: Bearer abc123"
                    )
                if code >= 300:
                    raise AgentError(
                        f"The server answered with the error {code}. Check the address."
                    )
                yield response
        except httpx.TimeoutException as exc:
            raise AgentError("The server did not answer in time.") from exc
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            log.info("An MCP server could not be reached: %s", type(exc).__name__)
            raise AgentError("The server could not be reached.") from exc

    async def ask(self, message: dict[str, Any]) -> dict[str, Any]:
        async with self._send(message) as response:
            if message["method"] == "initialize":
                self._session = response.headers.get("mcp-session-id", "")
            async for item in self._messages(response):
                if "method" not in item and item.get("id") == message["id"]:
                    return item
                await self.handle(item)
        raise AgentError("The connection ended before the answer was there.")

    async def _messages(self, response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
        """One JSON document, or a stream of events with one in each."""
        stream = response.headers.get("content-type", "").startswith("text/event-stream")
        size, data = 0, []
        async for line in response.aiter_lines():
            size += len(line)
            if size > MAX_BYTES:
                raise AgentError("The answer of the server is too large.")
            if not stream:
                data.append(line)
            elif line.startswith("data:"):
                data.append(line[5:])
            elif not line and data:
                for item in _objects("\n".join(data)):
                    yield item
                data = []
        for item in _objects("\n".join(data)):
            yield item

    async def tell(self, message: dict[str, Any]) -> None:
        async with self._send(message):
            pass

    async def close(self) -> None:
        self.closed = True
        if self._session:
            with contextlib.suppress(httpx.HTTPError):
                await self._client.delete(
                    self._url, headers=self._headers(), timeout=CLOSE_SECONDS
                )
        await self._client.aclose()


def _objects(text: str) -> list[dict[str, Any]]:
    if not text.strip():
        return []
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise AgentError(
            "This address did not answer like an MCP server. Check the address."
        ) from exc
    items = data if isinstance(data, list) else [data]
    return [item for item in items if isinstance(item, dict)]


# Tools


def _picture(data: Any) -> bytes | None:
    try:
        picture = Image.open(io.BytesIO(base64.b64decode(data)))
        picture.thumbnail((2000, 2000))
        output = io.BytesIO()
        picture.save(output, "PNG")
    except Exception as exc:  # Pillow raises many kinds for damaged pictures
        log.info("A picture of an MCP server could not be read: %s", exc)
        return None
    return output.getvalue()


def read_result(data: dict[str, Any]) -> ToolResult:
    texts, image = [], None
    for item in data.get("content") or []:
        kind = item.get("type")
        if kind == "text":
            texts.append(str(item.get("text", "")))
        elif kind == "image" and image is None:
            image = _picture(item.get("data"))
            texts.append("[A picture]" if image else "[A picture that cannot be read]")
        elif kind == "resource":
            resource = item.get("resource") or {}
            texts.append(str(resource.get("text") or resource.get("uri", "")))
        elif kind == "resource_link":
            texts.append(f"{item.get('name', '')}: {item.get('uri', '')}")
        else:
            texts.append(f"[{kind}, which cannot be shown here]")
    if not texts and data.get("structuredContent") is not None:
        texts.append(json.dumps(data["structuredContent"], ensure_ascii=False))
    failed = bool(data.get("isError"))
    text = "\n".join(texts) or ("It did not work." if failed else "Done. It said nothing.")
    return ToolResult(not failed, text, image)


def _word(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")


def _risk(item: dict[str, Any]) -> Risk:
    """What the tool gets leaves OpenFall, so even one that only reads is not safe."""
    hints = item.get("annotations")
    reads = isinstance(hints, dict) and hints.get("readOnlyHint") is True
    return Risk.CHANGE if reads else Risk.SENSITIVE


class Connection:
    """One server, its state and its tools."""

    def __init__(
        self, saved: Saved, values: dict[str, str], registry: ToolRegistry,
        changed: Callable[[], None],
    ) -> None:
        self.saved = saved
        self.problem = ""
        self.connecting = True
        self.tools: list[str] = []  # Their names in OpenFall
        self._values = values
        self._registry = registry
        self._changed = changed
        self._link: _Link | None = None
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self._keeper: asyncio.Task | None = None

    def start(self) -> None:
        """Connect in the background, and try again when that fails."""
        if self._keeper:
            self._keeper.cancel()
        self._keeper = asyncio.create_task(self._keep())

    async def _keep(self) -> None:
        for wait in (*RETRY_SECONDS, 0):
            try:
                await self._ready()
                return
            except AgentError:
                await asyncio.sleep(wait)

    async def _ready(self) -> _Link:
        async with self._lock:
            if self._link and not self._link.closed:
                return self._link
            self.connecting = True
            self._changed()
            link = self._new_link()
            try:
                async with asyncio.timeout(START_SECONDS):
                    await link.open()
                    await self._greet(link)
                    self._register(await self._list(link))
            except BaseException as exc:
                self.connecting = False
                await link.close()
                if isinstance(exc, SessionEnded | ToolError):
                    exc = AgentError(str(exc) or "The server ended the connection.")
                elif isinstance(exc, TimeoutError):
                    exc = AgentError("The server did not answer in time.")
                if isinstance(exc, AgentError):
                    log.info("The MCP server %s is not connected", self.saved.name)
                    self.problem = str(exc)
                    self._changed()
                raise exc from None
            self._link = link
            self.problem, self.connecting = "", False
            self._changed()
            return link

    def _new_link(self) -> _Link:
        if self.saved.url:
            return _Address(self.saved.url, self._values, self._look_again)
        return _Program(self.saved.command, self._values, self._look_again, self._ended)

    def _ended(self, problem: str) -> None:
        if self._link and self._link.closed:  # Else it did not even start
            self.problem = problem
            self._changed()

    async def _greet(self, link: _Link) -> None:
        result = await link.request("initialize", {
            "protocolVersion": VERSIONS[0], "capabilities": {},
            "clientInfo": {"name": "openfall", "version": __version__},
        })
        if result.get("protocolVersion") not in VERSIONS:
            raise AgentError("This server uses an unknown version of MCP.")
        link.version = result["protocolVersion"]
        await link.notify("notifications/initialized")

    async def _list(self, link: _Link) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        params: dict[str, Any] = {}
        for _ in range(MAX_PAGES):
            page = await link.request("tools/list", params)
            tools = page.get("tools")
            found += [
                item for item in (tools if isinstance(tools, list) else [])
                if isinstance(item, dict) and isinstance(item.get("name"), str)
            ]
            if not page.get("nextCursor") or len(found) >= MAX_TOOLS:
                break
            params = {"cursor": page["nextCursor"]}
        return found[:MAX_TOOLS]

    def _look_again(self) -> None:
        """The server has other tools now."""
        async def look() -> None:
            link = self._link
            if link and not link.closed:
                try:
                    self._register(await asyncio.wait_for(self._list(link), START_SECONDS))
                    self._changed()
                except (AgentError, ToolError, SessionEnded, TimeoutError) as exc:
                    log.info("Could not read the tools of an MCP server again: %s", exc)

        task = asyncio.create_task(look())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _register(self, found: list[dict[str, Any]]) -> None:
        self._unregister()
        start = _word(self.saved.name).lower()[:20] or "server"
        if start[0].isdigit():  # Not every service allows that
            start = "server_" + start
        for item in found:
            name = whole = f"{start}_{_word(item['name'])}"[:MAX_NAME].rstrip("_")
            for number in itertools.count(2):
                if self._registry.get(name) is None:
                    break
                name = f"{whole[:MAX_NAME - 4]}_{number}"
            text = str(item.get("description") or item["name"]).strip()[:MAX_DESCRIPTION]
            schema = item.get("inputSchema")
            schema = simplify_schema(schema) if isinstance(schema, dict) else {}
            self._registry.add_tool(Tool(
                name=name,
                # The user reads this too, when they are asked.
                description=f"With the connected server “{self.saved.name}”: {text}",
                function=self._caller(item["name"]),
                schema={"properties": {}, **schema, "type": "object"},
                risk=_risk(item),
                timeout=CALL_SECONDS,
                source=self.saved.name,
            ))
            self.tools.append(name)

    def _unregister(self) -> None:
        for name in self.tools:
            self._registry.remove(name)
        self.tools = []

    def _caller(self, name: str) -> Callable[..., Any]:
        async def call(**values: Any) -> ToolResult:
            for _ in range(2):
                try:
                    link = await self._ready()
                    params = {"name": name, "arguments": values}
                    return read_result(await link.request("tools/call", params))
                except SessionEnded:
                    await link.close()  # Nothing was done, so ask in a new session
                except AgentError as exc:
                    raise ToolError(str(exc)) from exc
            raise ToolError("The server ended the connection twice.")

        return call

    async def close(self) -> None:
        for task in (self._keeper, *self._tasks):
            if task:
                task.cancel()
        self._unregister()
        if self._link:
            await self._link.close()

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.saved.id, "name": self.saved.name, "source": self.saved.source,
            "secrets": self.saved.secrets, "tools": len(self.tools),
            "connecting": self.connecting, "problem": self.problem,
        }


class Connections:
    """All servers. Used from the event loop thread."""

    def __init__(self, registry: ToolRegistry, changed: Callable[[], None]) -> None:
        self._registry = registry
        self._changed = changed
        self._path = data_dir() / "servers.json"
        self.all: list[Connection] = []

    def _load(self) -> list[Saved]:
        if not self._path.exists():
            return []
        try:
            return TypeAdapter(list[Saved]).validate_json(self._path.read_bytes())
        except (ValidationError, OSError) as exc:
            log.warning("Could not read %s: %s", self._path, exc)
            return []

    def _save(self) -> None:
        part = self._path.with_suffix(".part")
        saved = [item.saved.model_dump() for item in self.all]
        part.write_text(json.dumps(saved, indent=2, ensure_ascii=False), encoding="utf-8")
        part.replace(self._path)

    def _open(self, saved: Saved, values: dict[str, str]) -> None:
        connection = Connection(saved, values, self._registry, self._changed)
        self.all.append(connection)
        connection.start()

    async def start(self) -> None:
        for saved in self._load():
            values = await asyncio.to_thread(_stored, saved)
            self._open(saved, values)

    async def add(self, name: str, source: str, secret_lines: str) -> None:
        entries = read_entries(name, source, secret_lines)
        if len(self.all) + len(entries) > MAX_SERVERS:
            raise AgentError(f"OpenFall connects up to {MAX_SERVERS} servers.")
        names = [item.saved.name.casefold() for item in self.all]
        for saved, _ in entries:
            if saved.name.casefold() in names:
                raise AgentError(f"A server named {saved.name} exists already.")
            names.append(saved.name.casefold())
        for saved, values in entries:
            await asyncio.to_thread(_store, saved, values)
            self._open(saved, values)
            self._save()
        self._changed()

    def get(self, identifier: str) -> Connection:
        for item in self.all:
            if item.saved.id == identifier:
                return item
        raise AgentError("This server was removed already.")

    async def remove(self, identifier: str) -> None:
        item = self.get(identifier)
        self.all.remove(item)
        self._save()
        await item.close()
        await asyncio.to_thread(_forget, item.saved)
        self._changed()

    async def close(self) -> None:
        await asyncio.gather(*(item.close() for item in self.all), return_exceptions=True)


# Secrets


def _key(saved: Saved, name: str) -> str:
    return f"mcp:{saved.id}:{name}"


def _stored(saved: Saved) -> dict[str, str]:
    try:
        return {
            name: keyring.get_password(APP, _key(saved, name)) or ""
            for name in saved.secrets
        }
    except KeyringError as exc:
        log.warning("The system's password store is not available: %s", exc)
        return {}


def _store(saved: Saved, values: dict[str, str]) -> None:
    try:
        for name, value in values.items():
            keyring.set_password(APP, _key(saved, name), value)
    except Exception as exc:  # Windows has its own kind for a text that is too long
        _forget(saved)
        if isinstance(exc, KeyringError):
            raise AgentError(
                "This computer has no password store to keep the secrets in. Set them as "
                "environment variables of your system instead, and leave Secrets empty."
            ) from exc
        raise AgentError("A secret could not be saved. It may be too long.") from exc


def _forget(saved: Saved) -> None:
    for name in saved.secrets:
        with contextlib.suppress(Exception):
            keyring.delete_password(APP, _key(saved, name))

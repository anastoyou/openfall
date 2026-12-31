"""OpenFall's tools for other programs, over the Model Context Protocol.

The same few messages serve two readers: Claude Code while it works for OpenFall (over
HTTP, on this computer only), and any MCP client that runs `openfall mcp` (over stdio).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from . import __version__
from .core.permissions import PermissionGate
from .core.registry import Tool, ToolRegistry, ToolResult

log = logging.getLogger(__name__)

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
KEEP_ALIVE_SECONDS = 15
# Runs a tool: its call's id, its name and its arguments
Call = Callable[[str, str, dict[str, Any]], Awaitable[ToolResult]]


def describe(tool: Tool) -> dict[str, Any]:
    return {
        "name": tool.name,
        "description": tool.description,
        "inputSchema": tool.parameters(),
        "annotations": {"readOnlyHint": tool.only_reads},
    }


def content(result: ToolResult) -> dict[str, Any]:
    items: list[dict[str, Any]] = [{"type": "text", "text": result.text()}]
    if result.image_png:
        data = base64.b64encode(result.image_png).decode("ascii")
        items.append({"type": "image", "data": data, "mimeType": "image/png"})
    return {"content": items, "isError": not result.ok}


async def answer(
    message: dict[str, Any], registry: ToolRegistry, call: Call
) -> dict[str, Any] | None:
    """The reply to one message. Notifications have none."""
    if "id" not in message or "method" not in message:
        return None
    method, params = message["method"], message.get("params") or {}
    reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
    if method == "initialize":
        asked = params.get("protocolVersion")
        result: dict[str, Any] = {
            "protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "openfall", "version": __version__},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [describe(tool) for tool in registry.all()]}
    elif method == "tools/call":
        name, arguments = params.get("name"), params.get("arguments") or {}
        if registry.get(name) is None or not isinstance(arguments, dict):
            error = {"code": INVALID_PARAMS, "message": f"Unknown tool: {name}"}
            return {**reply, "error": error}
        identifier = (params.get("_meta") or {}).get("claudecode/toolUseId")
        result = content(await call(str(identifier or message["id"]), name, arguments))
    else:
        error = {"code": METHOD_NOT_FOUND, "message": f"Unknown method: {method}"}
        return {**reply, "error": error}
    return {**reply, "result": result}


async def keep_alive(work: Awaitable[Any]) -> AsyncIterator[str]:
    """One answer, with signs of life before it, because an approval can take long."""
    task = asyncio.ensure_future(work)
    try:
        while not (await asyncio.wait({task}, timeout=KEEP_ALIVE_SECONDS))[0]:
            yield ": waiting\n\n"
        yield f"event: message\ndata: {json.dumps(task.result())}\n\n"
    finally:
        task.cancel()


async def serve_stdio(registry: ToolRegistry) -> None:
    """One JSON message per line. The client asks its user before it calls a tool."""
    registry.remove("send_file")  # There is no chat here to send it to
    gate = PermissionGate(mode="allow_all")
    running: set[asyncio.Task] = set()
    output = sys.stdout.buffer
    sys.stdout = sys.stderr  # A stray print must not break the protocol

    async def call(_: str, name: str, arguments: dict[str, Any]) -> ToolResult:
        return await registry.run(name, arguments, gate)

    async def respond(message: dict[str, Any]) -> None:
        reply = await answer(message, registry, call)
        if reply is not None:
            output.write(json.dumps(reply).encode("utf-8") + b"\n")
            output.flush()

    while line := await asyncio.to_thread(sys.stdin.buffer.readline):
        try:
            message = json.loads(line)
        except ValueError:
            log.warning("A message was not valid JSON")
            continue
        if isinstance(message, dict):
            task = asyncio.create_task(respond(message))
            running.add(task)
            task.add_done_callback(running.discard)
    if running:
        await asyncio.wait(running, timeout=5)

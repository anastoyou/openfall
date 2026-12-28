"""Uses the Claude Code program that is installed and signed in on this computer.

OpenFall starts the unmodified `claude` program in its documented print mode and offers it
one MCP server: OpenFall's own tools. Claude Code signs in by itself. OpenFall never reads,
copies or sends its login, and every person uses their own.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import shutil
import signal
import subprocess
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core.config import WINDOWS, child_environment, data_dir, no_window
from ..core.errors import AgentError
from .agent import Task
from .context import transcript
from .prompt import system_prompt

if TYPE_CHECKING:
    from .engines import Engine

log = logging.getLogger(__name__)

SERVER = "openfall"
TOOL_SEARCH = "ToolSearch"
MODELS = ["opus", "sonnet", "haiku"]
MAX_LINE = 64 * 1024 * 1024  # One line can hold a screenshot
# A Claude Code session that started OpenFall must not be mistaken for its parent.
SESSION_VARIABLES = {"CLAUDECODE", "CLAUDE_PID", "CLAUDE_AGENT_SDK_VERSION"}
KEPT_VARIABLES = {  # Ways to sign in that the user has set up
    "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_API_KEY_HELPER_TTL_MS",
    "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CODE_SKIP_VERTEX_AUTH",
    "CLAUDE_CODE_GIT_BASH_PATH",
}
NOT_SIGNED_IN = (
    "Claude Code is not signed in. Open a new chat, choose Sign in to Claude Code, and "
    "try again."
)


class SessionLost(Exception):
    """Claude Code no longer has the chat, so it has to be told what happened."""


def find_program() -> str:
    """The claude program. Apps started from an icon often lack the terminal's PATH."""
    found = shutil.which("claude")
    if found:
        return found
    home = Path.home()
    places = [home / ".local/bin/claude", home / ".claude/local/claude"]
    if WINDOWS:
        roaming = Path(os.environ.get("APPDATA", home))
        places = [home / ".local/bin/claude.exe", roaming / "npm/claude.cmd"]
    else:
        places += [Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")]
    return next((str(place) for place in places if place.is_file()), "")


def environment() -> dict[str, str]:
    return {
        name: value
        for name, value in child_environment().items()
        if name in KEPT_VARIABLES
        or not (name in SESSION_VARIABLES or name.startswith("CLAUDE_CODE_"))
    }


def workspace() -> Path:
    """An empty folder, so no project's instructions reach the assistant."""
    path = data_dir() / "claude-code"
    path.mkdir(exist_ok=True)
    return path


async def signed_in(program: str) -> bool:
    try:
        process = await asyncio.create_subprocess_exec(
            program, "auth", "status",
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=environment(), cwd=workspace(), **no_window(),
        )
        output, _ = await asyncio.wait_for(process.communicate(), 30)
        return bool(json.loads(output).get("loggedIn"))
    except (OSError, TimeoutError, ValueError, AttributeError) as exc:
        log.warning("Could not check the sign-in of Claude Code: %s", exc)
        return False


def forget_session(session: str) -> None:
    """Delete Claude Code's own copy of a chat that the user deleted."""
    if not session:
        return
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
    for path in (root / "projects").glob(f"*/{uuid.UUID(session)}.jsonl"):
        path.unlink(missing_ok=True)


# Running a task


async def work(task: Task, engine: Engine) -> str:
    session, seen = task.store.session(task.conversation)
    messages = task.store.messages(task.conversation)
    task.save({"role": "user", "content": task.text})
    try:
        return await _run(task, engine, session, messages[seen:])
    except SessionLost:
        return await _run(task, engine, "", messages)


def _command(engine: Engine, task: Task, session: str, new_session: str) -> list[str]:
    folder = workspace()
    system = folder / "instructions.txt"
    system.write_text(system_prompt(task.settings, task.store), encoding="utf-8")
    server = {
        "type": "http",
        "url": task.agent.tools_url,
        # Claude Code fills this in, so the token is not in a file or a command line.
        "headers": {"Authorization": "Bearer ${OPENFALL_TOOLS_TOKEN}"},
    }
    servers = folder / "tools.json"
    servers.write_text(json.dumps({"mcpServers": {SERVER: server}}), encoding="utf-8")
    command = [
        engine.program, "-p",
        "--output-format", "stream-json", "--verbose", "--include-partial-messages",
        "--system-prompt-file", str(system), "--system-prompt-snapshot", "off",
        # Only OpenFall's tools, which follow OpenFall's permissions, and the search that
        # loads a tool's description when it is needed. All 60 cost 7,000 tokens each time.
        "--tools", TOOL_SEARCH,
        "--strict-mcp-config", "--mcp-config", str(servers),
        "--allowedTools", f"mcp__{SERVER},{TOOL_SEARCH}", "--permission-mode", "dontAsk",
        "--setting-sources", "", "--disable-slash-commands",
        "--max-turns", str(task.settings.max_steps),
        "--effort", task.settings.effort,
    ]
    if engine.model:
        command += ["--model", engine.model]
    command += ["--resume", session] if session else ["--session-id", new_session]
    return command


async def _run(
    task: Task, engine: Engine, session: str, unseen: list[dict[str, Any]]
) -> str:
    new_session = str(uuid.uuid4())
    prompt = "\n\n".join(filter(None, (transcript(unseen), task.text, task.note)))
    task.agent.tools_token = token = secrets.token_urlsafe(32)
    process = await asyncio.create_subprocess_exec(
        *_command(engine, task, session, new_session),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        limit=MAX_LINE,
        cwd=workspace(),
        env={
            **environment(),
            "OPENFALL_TOOLS_TOKEN": token,
            # An approval card or wait_until can take hours.
            "MCP_TOOL_TIMEOUT": "86400000",
            "CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT": "0",
        },
        start_new_session=not WINDOWS,
        **no_window(),
    )
    errors = asyncio.create_task(process.stderr.read())
    reader = _Reader(task)
    try:
        try:
            process.stdin.write(prompt.encode("utf-8"))
            await process.stdin.drain()
            process.stdin.close()
        except (BrokenPipeError, ConnectionResetError):
            pass  # It ended early, and its output says why
        await task.or_stop(reader.read(process.stdout))
        await task.or_stop(process.wait())
    finally:
        task.agent.tools_token = ""
        if reader.started:
            task.store.start_session(task.conversation, session or new_session)
        if process.returncode is None:
            await _kill(process)
    problem = (await errors).decode("utf-8", "replace").strip()
    return reader.answer(problem)


async def _kill(process: asyncio.subprocess.Process) -> None:
    try:
        if WINDOWS:
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/f", "/t", "/pid", str(process.pid),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **no_window(),
            )
            await killer.wait()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    await process.wait()


class _Reader:
    """Follows the events that Claude Code prints, one JSON object per line."""

    def __init__(self, task: Task) -> None:
        self.task = task
        self.started = False
        self._text = ""  # The part of the answer that is being written
        self._result: dict[str, Any] = {}

    async def read(self, stream: asyncio.StreamReader) -> None:
        while line := await stream.readline():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            await self._handle(event)

    async def _handle(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            self.started = True
            for server in event.get("mcp_servers", []):
                if server.get("name") == SERVER and server.get("status") == "failed":
                    raise AgentError("Claude Code could not reach OpenFall's tools.")
        elif kind == "stream_event":
            delta = event["event"].get("delta", {})
            if delta.get("type") == "text_delta":
                self._text += delta["text"]
                await self.task.show_partial(self._text)
        elif kind == "assistant":
            await self._handle_message(event["message"])
        elif kind == "result":
            self._result = event
            await self._add_usage(event)

    async def _handle_message(self, message: dict[str, Any]) -> None:
        for block in message.get("content", []):
            if block["type"] != "tool_use" or block["name"] == TOOL_SEARCH:
                continue
            # What was said before a tool is progress, and belongs to that call.
            text, self._text = self._text.strip(), ""
            name = block["name"].removeprefix(f"mcp__{SERVER}__")
            arguments = json.dumps(block["input"], ensure_ascii=False)
            call = {
                "id": block["id"],
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            }
            self.task.save({"role": "assistant", "content": text, "tool_calls": [call]})
            await self.task.progress(text)

    async def _add_usage(self, event: dict[str, Any]) -> None:
        found, usage = event.get("usage") or {}, self.task.usage
        usage.requests += event.get("num_turns") or 0
        usage.output += found.get("output_tokens") or 0
        for name in (
            "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"
        ):
            usage.input += found.get(name) or 0
        usage.reused += found.get("cache_read_input_tokens") or 0
        if usage.requests:
            await self.task.show_usage()

    def answer(self, problem: str) -> str:
        result = self._result
        text = str(result.get("result") or "").strip()
        if result.get("subtype") == "error_max_turns":
            return self.task.paused()
        if result and not result.get("is_error"):
            return text or self._text.strip() or "Done."
        details = text or problem
        if "no conversation found" in details.lower():
            raise SessionLost
        log.warning("Claude Code failed: %s", details[:2000])
        lowered = details.lower()
        if "/login" in lowered or "not logged in" in lowered or "authenticat" in lowered:
            raise AgentError(NOT_SIGNED_IN)
        raise AgentError(
            f"Claude Code reported a problem: {details[:500]}"
            if details
            else "Claude Code ended without an answer. Try again."
        )


# Setting it up. Both steps are Anthropic's own and happen in a window the user sees.


def install_command() -> str:
    if WINDOWS:
        return "irm https://claude.ai/install.ps1 | iex"
    return "curl -fsSL https://claude.ai/install.sh | bash"


def open_setup(action: str) -> None:
    """Show Anthropic's installer or sign-in in a terminal window."""
    program = find_program()
    if action == "login" and not program:
        raise AgentError("Install Claude Code first.")
    if WINDOWS:
        command = install_command() if action == "install" else f"& '{program}' auth login"
        subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            env=environment(),
        )
        return
    command = install_command() if action == "install" else f"'{program}' auth login"
    if sys.platform == "darwin":
        quoted = command.replace("\\", "\\\\").replace('"', '\\"')
        script = f'tell application "Terminal"\nactivate\ndo script "{quoted}"\nend tell'
        subprocess.Popen(["osascript", "-e", script], env=environment())
        return
    shell = ["bash", "-c", f"{command}; echo; read -p 'Press Enter to close'"]
    for terminal in (
        ["x-terminal-emulator", "-e"], ["gnome-terminal", "--"], ["ptyxis", "--"],
        ["konsole", "-e"], ["xfce4-terminal", "-x"], ["xterm", "-e"],
    ):
        if shutil.which(terminal[0]):
            subprocess.Popen(
                [*terminal, *shell], env=environment(), start_new_session=True
            )
            return
    raise AgentError(f"Open a terminal and run: {command}")


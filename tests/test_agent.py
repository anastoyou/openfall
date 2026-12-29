"""Test the agent through the real OpenAI client against a local stand-in service."""

import asyncio
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from openfall.brain import engines
from openfall.brain.agent import STOPPED, Agent
from openfall.brain.context import prepare_history
from openfall.core.config import Settings, resource
from openfall.core.errors import AgentError
from openfall.core.memory import MemoryStore
from openfall.core.permissions import PermissionGate, Risk
from openfall.core.registry import (
    About,
    ToolError,
    ToolRegistry,
    ToolResult,
    simplify_schema,
    tool,
)
from openfall.handset import Handset

SIGNATURE = {"google": {"thought_signature": "abc123"}}


@tool()
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


@tool()
def picture() -> ToolResult:
    """Return an image."""
    return ToolResult(True, "taken", b"png-data")


@tool()
def broken() -> None:
    """Always fail."""
    raise ToolError("not found")


@tool(risk=Risk.SENSITIVE)
def erase() -> str:
    """Erase something."""
    return "erased"


@tool()
def slow() -> str:
    """Take a while."""
    time.sleep(1.5)
    return "finished"


def call(name, arguments="{}", number=1):
    return {
        "id": f"call_{number}",
        "type": "function",
        "function": {"name": name, "arguments": arguments},
        "extra_content": SIGNATURE,
    }


@pytest.fixture
def service():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            server.requests.append(json.loads(self.rfile.read(size)))
            answer = server.answers.pop(0)
            status = 200
            if isinstance(answer, int):
                status, body = answer, {"error": {"message": "refused"}}
            else:
                message = {"role": "assistant", "content": None}
                if isinstance(answer, str):
                    message["content"] = answer
                else:
                    message["tool_calls"] = answer
                body = {
                    "id": "1", "object": "chat.completion", "created": 1, "model": "m",
                    "choices": [
                        {"index": 0, "message": message, "finish_reason": "stop"}
                    ],
                }
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.requests, server.answers = [], []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def agent(service, tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "get_api_key", lambda _: "test-key")
    registry = ToolRegistry()
    for function in (add, picture, broken, erase, slow):
        registry.add(function)
    settings = Settings(
        provider="gemini", model="m",
        base_url=f"http://127.0.0.1:{service.server_port}/v1/"
    )
    yield Agent(registry, MemoryStore(tmp_path / "memory.db"), settings)
    registry.close()


def run(agent, text="go", gate=None, chat=None):
    chat = chat or agent.store.new_conversation(text)
    agent.prepare()
    return chat, asyncio.run(agent.run(chat, text, gate or PermissionGate()))


def test_multi_step_task_keeps_signatures(agent, service):
    agent.store.remember("Name is Anu")
    service.answers += [[call("add", '{"a": 2, "b": 3}')], "ഉത്തരം 5 ആണ്"]
    chat, reply = run(agent, "2 + 3 എത്രയാണ്?")
    assert reply == "ഉത്തരം 5 ആണ്"
    messages = service.requests[1]["messages"]
    assert "Name is Anu" in messages[0]["content"]
    assert messages[2]["tool_calls"][0]["extra_content"] == SIGNATURE
    assert messages[3]["content"] == "5"
    roles = [m["role"] for m in agent.store.messages(chat)]
    assert roles == ["user", "assistant", "tool", "assistant"]


def test_model_sees_screenshots_but_they_are_not_saved(agent, service):
    service.answers += [[call("picture")], "seen"]
    chat, _ = run(agent)
    image = service.requests[1]["messages"][-1]["content"][1]
    assert image["image_url"]["url"].startswith("data:image/png;base64,")
    assert "base64" not in json.dumps(agent.store.messages(chat))


def test_failures_go_back_to_the_model(agent, service):
    service.answers += [[call("broken", number=n)] for n in range(3)]
    service.answers += [[call("add", "not json", 9)], "gave up"]
    assert run(agent)[1] == "gave up"
    assert "failed 3 times" in service.requests[3]["messages"][-1]["content"]
    assert "not_valid_json" in service.requests[4]["messages"][-1]["content"]


def test_other_words_for_a_command_do_not_hide_that_it_keeps_failing(agent, service):
    @tool()
    def run_it(command: str, about: About = "") -> None:
        """Always fail."""
        raise ToolError("not found")

    agent.registry.add(run_it)
    for n in range(3):
        arguments = json.dumps({"command": "x", "about": f"Try number {n}"})
        service.answers.append([call("run_it", arguments, n)])
    service.answers.append("gave up")
    run(agent)
    assert "failed 3 times" in service.requests[3]["messages"][-1]["content"]


def test_every_tool_is_described_in_plain_words():
    registry = ToolRegistry()
    registry.load_package("openfall.tools")
    script = resource("web", "common.js").read_text(encoding="utf-8")
    table = script.split("const ACTIONS = {")[1].split("\n};")[0]
    known = sorted({*registry.names, *Handset().registry.names})
    assert sorted(re.findall(r"^  (\w+): ", table, re.MULTILINE)) == known
    registry.close()


def test_declined_action_does_not_run(agent, service):
    service.answers += [[call("erase")], "ok"]
    run(agent)
    assert "did not approve" in service.requests[1]["messages"][-1]["content"]


def test_emergency_stop_and_continue(agent, service):
    service.answers += [[call("slow"), call("add", '{"a": 1, "b": 1}', 2)]]
    chat = agent.store.new_conversation("stop")
    events = []

    async def emit(event):
        events.append((event["type"], time.monotonic()))

    async def scenario():
        task = asyncio.create_task(agent.run(chat, "go", PermissionGate(), emit))
        await asyncio.sleep(0.5)
        pressed = time.monotonic()
        agent.stop()
        return await task, pressed

    reply, pressed = asyncio.run(scenario())
    assert reply == STOPPED and len(service.requests) == 1
    # Only the first tool started, and it was given up at once. The reply comes later
    # when the disk is busy, because the chat is saved first.
    ended = [at for kind, at in events if kind == "tool_end"]
    assert len(ended) == 1 and ended[0] - pressed < 0.5

    service.answers.append("continuing")
    assert run(agent, "continue", chat=chat)[1] == "continuing"


def test_step_limit(agent, service):
    agent.settings.max_steps = 1
    service.answers += [[call("add", '{"a": 1, "b": 1}')]]
    assert "paused after 1" in run(agent)[1]


def test_rejected_key_is_explained(agent, service):
    service.answers.append(401)
    with pytest.raises(AgentError, match="API key"):
        run(agent)
    assert not agent.busy


def test_history_is_repaired_and_trimmed():
    old = [
        {"role": "user", "content": "x" * 250_000},
        {"role": "assistant", "content": "old"},
    ]
    current = [
        {"role": "user", "content": "new"},
        {"role": "assistant", "content": "", "tool_calls": [call("add")]},
    ]
    result = prepare_history(old + current, keep_signatures=False)
    assert [m["role"] for m in result] == ["user", "assistant", "tool"]
    assert "extra_content" not in result[1]["tool_calls"][0]
    assert "extra_content" in current[1]["tool_calls"][0]


def test_schema_keeps_argument_called_title():
    schema = {
        "title": "Arguments",
        "additionalProperties": False,
        "properties": {"title": {"title": "Title", "type": "string"}},
    }
    assert simplify_schema(schema) == {
        "properties": {"title": {"type": "string"}}
    }
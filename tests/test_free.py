"""Test the free AI: signing in, its place in the order, and that it never costs money."""

import asyncio
import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import openai
import pytest

from openfall import server as server_module
from openfall.brain import engines, free
from openfall.brain.agent import Agent
from openfall.core.config import Settings
from openfall.core.errors import AgentError
from openfall.core.memory import MemoryStore
from openfall.core.permissions import PermissionGate
from openfall.core.registry import ToolRegistry
from tests.test_engines import choose, computer  # noqa: F401
from tests.test_server import events, request, server, wait_for  # noqa: F401


@pytest.fixture
def openrouter(monkeypatch):
    """A stand-in for OpenRouter, and for the system's password store."""
    seen = {"keys": {}, "sent": [], "status": 200}

    def answer(call):
        if call.url.path == "/api/v1/key":
            today = {"used": 13, "limit": 50, "remaining": 37}
            return httpx.Response(200, json={"data": {"free_model_daily_requests": today}})
        seen["sent"].append(json.loads(call.content))
        return httpx.Response(seen["status"], json={"key": "sk-user"})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        free.httpx, "AsyncClient",
        lambda **options: real(transport=httpx.MockTransport(answer), **options),
    )
    monkeypatch.setattr(free, "set_api_key", seen["keys"].__setitem__)
    monkeypatch.setattr(free, "get_api_key", lambda name: seen["keys"].get(name, ""))
    return seen


def test_signing_in_saves_the_users_own_key(openrouter):
    sign_in = free.SignIn()
    query = {k: v[0] for k, v in parse_qs(urlsplit(sign_in.start(5123)).query).items()}
    assert query["callback_url"] == "http://localhost:5123/free/connected"
    asyncio.run(sign_in.finish("the-code", query["state"]))
    sent = openrouter["sent"][0]
    digest = hashlib.sha256(sent["code_verifier"].encode()).digest()
    assert query["code_challenge"] == base64.urlsafe_b64encode(digest).decode().rstrip("=")
    assert sent["code"] == "the-code" and openrouter["keys"] == {"free": "sk-user"}
    assert asyncio.run(free.requests_left()) == {"left": 37, "limit": 50}
    with pytest.raises(AgentError):  # An answer counts once
        asyncio.run(sign_in.finish("the-code", query["state"]))


def test_a_strange_late_or_refused_answer_saves_nothing(openrouter):
    sign_in = free.SignIn()
    with pytest.raises(AgentError):  # Nothing was started
        asyncio.run(sign_in.finish("code", ""))
    sign_in.start(1)
    with pytest.raises(AgentError):
        asyncio.run(sign_in.finish("code", "guess"))
    sign_in._until = 0
    with pytest.raises(AgentError):
        asyncio.run(sign_in.finish("code", sign_in._state))
    assert not openrouter["sent"]
    sign_in.start(1)
    openrouter["status"] = 403
    with pytest.raises(AgentError):
        asyncio.run(sign_in.finish("code", sign_in._state))
    assert not openrouter["keys"]


def test_it_is_only_used_when_nothing_else_is_found(computer):  # noqa: F811
    computer.keys = {"free": "k"}
    computer.program = "/bin/claude"  # Installed, but not signed in
    assert (choose().provider, choose().model) == ("free", "openrouter/free")
    computer.ollama = "qwen:8b"
    assert choose().provider == "ollama"
    computer.signed_in = True
    assert choose().provider == "claude-code"


def test_it_never_uses_a_paid_model(computer):  # noqa: F811
    computer.keys = {"free": "k"}
    assert choose(model="opus").model == "openrouter/free"
    assert choose(provider="free", model="a/paid").model == "openrouter/free"
    assert choose(provider="free", model="a/b:free").model == "a/b:free"


def test_a_task_pauses_early_with_the_free_ai(tmp_path, monkeypatch):
    from openfall.brain import api

    limits = []

    async def work(task, engine):
        limits.append(task.settings.max_steps)
        return "done"

    monkeypatch.setattr(api, "work", work)

    async def run():
        async def approve(_):
            return True

        store = MemoryStore(tmp_path / "chats.db")
        agent = Agent(ToolRegistry(), store, Settings())
        gate = PermissionGate(approve, "allow_all")
        await agent.run(store.new_conversation("x"), "x", gate)

    for provider in ("free", "openai"):
        async def pick(_, name=provider):
            return engines.Engine(name)

        monkeypatch.setattr(engines, "choose", pick)
        asyncio.run(run())
    assert limits == [20, 60]


def test_its_limit_is_explained():
    response = httpx.Response(429, request=httpx.Request("POST", "http://x.test"))
    error = openai.RateLimitError("limit", response=response, body=None)
    assert "midnight UTC" in str(engines.friendly_error(error, "free"))
    assert "midnight" not in str(engines.friendly_error(error, "openai"))


def test_the_browser_comes_back_to_the_app(server, openrouter, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(
        server_module.webbrowser, "open", lambda url: opened.append(url) or True
    )
    stranger = {"X-OpenFall-Token": ""}
    assert request(server, "POST", "/api/free/connect", headers=stranger)[0] == 401
    assert request(server, "POST", "/api/free/connect")[0] == 200
    query = parse_qs(urlsplit(opened[0]).query)
    back, state = urlsplit(query["callback_url"][0]), query["state"][0]
    assert back.port == server.port
    headers = {"X-OpenFall-Token": "", "Host": back.netloc}
    assert request(server, "GET", f"{back.path}?code=c&state=no", headers=headers)[0] == 409
    with events(server) as socket:
        wait_for(socket, "status")
        address = f"{back.path}?code=c&state={state}"
        assert request(server, "GET", address, headers=headers)[0] == 200
        wait_for(socket, "engine")
    assert openrouter["keys"] == {"free": "sk-user"}
    assert Settings.load().provider == "auto"  # So that Claude Code still comes first
    assert json.loads(request(server, "GET", "/api/free")[1])["left"] == 37

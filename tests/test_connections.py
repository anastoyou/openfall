"""Test the connection to other MCP servers, as a program and on the web."""

import asyncio
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import pytest

from openfall import connections
from openfall.brain import api
from openfall.connections import Connections, read_entries
from openfall.core.errors import AgentError
from openfall.core.permissions import PermissionGate, Risk
from openfall.core.registry import ToolRegistry
from openfall.remote import create_phone_app
from tests import fake_mcp
from tests.test_server import events, request, server, wait_for  # noqa: F401

FAKE = Path(fake_mcp.__file__)
COMMAND = subprocess.list2cmdline([sys.executable, str(FAKE)])
ALLOW = PermissionGate(mode="allow_all")


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "log.txt"
    monkeypatch.setenv("FAKE_MCP_LOG", str(path))
    return path


def read(log):
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


class Web(BaseHTTPRequestHandler):
    """The same server over HTTP. It answers in turns as JSON and as a stream."""

    protocol_version = "HTTP/1.1"
    sessions: set = set()
    seen: list = []

    def log_message(self, *_):
        pass

    def answer(self, code, body=b"", kind="application/json", **headers):
        self.send_response(code)
        for name, value in {"Content-Type": kind, "Content-Length": len(body),
                            **headers}.items():
            self.send_header(name.replace("_", "-"), str(value))
        self.end_headers()
        self.wfile.write(body)

    def do_DELETE(self):
        self.sessions.discard(self.headers["Mcp-Session-Id"])
        self.seen.append("left")
        self.answer(200)

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append((message, dict(self.headers)))
        if self.headers["Authorization"] != "Bearer top-secret":
            return self.answer(401)
        if self.path == "/moved":
            return self.answer(302, Location="http://127.0.0.1:1/")
        if self.path == "/page":
            return self.answer(200, b"<html>Welcome</html>", "text/html")
        if message["method"] == "initialize":
            session = f"s{len(self.seen)}"
            self.sessions.add(session)
            body = json.dumps(fake_mcp.answer(message)).encode()
            return self.answer(200, body, Mcp_Session_Id=session)
        if self.headers["Mcp-Session-Id"] not in self.sessions:
            return self.answer(404)
        reply = fake_mcp.answer(message)
        if reply is None:
            return self.answer(202)
        if message["method"] == "tools/list":
            return self.answer(200, json.dumps(reply).encode())
        note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {}}
        body = (f": hello\n\nid: 1\ndata: {json.dumps(note)}\n\n"
                f"event: message\ndata: {json.dumps(reply)}\n\n")
        self.answer(200, body.encode(), "text/event-stream")


@pytest.fixture
def web():
    Web.sessions, Web.seen = set(), []
    site = ThreadingHTTPServer(("127.0.0.1", 0), Web)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{site.server_port}"
    site.shutdown()
    site.server_close()


async def until(check, seconds=20):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "It took too long"
        await asyncio.sleep(0.02)


def use(work):
    """Run a test with its own servers and close them afterwards."""
    async def main():
        registry = ToolRegistry()
        servers = Connections(registry, lambda: None)
        try:
            await work(servers, registry)
        finally:
            await servers.close()
            registry.close()

    asyncio.run(main())


async def connected(servers):
    await until(lambda: servers.all and not servers.all[-1].connecting)
    assert not servers.all[-1].problem, servers.all[-1].problem
    return servers.all[-1]


# Reading what was entered


def test_a_command_is_split_like_in_a_terminal():
    command = 'npx -y "@some/server-files@1.0" "C:/My files"'
    [(saved, values)] = read_entries("", command, "")
    assert saved.command == ["npx", "-y", "@some/server-files@1.0", "C:/My files"]
    assert saved.name == "server-files"
    assert values == {}
    if sys.platform == "win32":
        [(saved, _)] = read_entries("Files", r"files.exe C:\Users\me", "")
        assert saved.command == ["files.exe", r"C:\Users\me"]


def test_secrets_are_read_for_programs_and_addresses():
    lines = "Authorization: Bearer a=b:c\n\nAPI_KEY = 12:3=\n"
    [(saved, values)] = read_entries("Mine", "https://example.com/mcp", lines)
    assert values == {"Authorization": "Bearer a=b:c", "API_KEY": "12:3="}
    assert saved.secrets == ["Authorization", "API_KEY"]
    assert "Bearer" not in saved.model_dump_json()
    with pytest.raises(AgentError, match="its own line"):
        read_entries("Mine", "npx x", "just-a-key")


def test_the_json_of_most_instructions_is_read():
    text = json.dumps({"mcpServers": {
        "GitHub": {"command": "npx", "args": ["-y", "gh"], "env": {"TOKEN": "t"}},
        "Web": {"url": "https://example.com/mcp", "headers": {"X-Key": "k"}},
    }})
    first, second = read_entries("", text, "")
    assert (first[0].name, first[0].command, first[1]) == (
        "GitHub", ["npx", "-y", "gh"], {"TOKEN": "t"})
    assert (second[0].name, second[0].url, second[1]) == (
        "Web", "https://example.com/mcp", {"X-Key": "k"})
    [(only, _)] = read_entries("Mine", '{"command": "uvx", "args": ["thing"]}', "")
    assert (only.name, only.command) == ("Mine", ["uvx", "thing"])
    for wrong in ('{"mcpServers": {', '{"a": 1}', "{}", '{"x": {"command": ""}}'):
        with pytest.raises(AgentError):
            read_entries("", wrong, "")


@pytest.mark.parametrize("address", [
    "http://example.com/mcp", "https://", "http://8.8.8.8/x", "https://me:pw@example.com",
    "https://example.com:port/",
])
def test_unsafe_or_wrong_addresses_are_refused(address):
    with pytest.raises(AgentError):
        read_entries("", address, "")


@pytest.mark.parametrize("address", [
    "https://example.com/mcp", "http://localhost:3000/mcp", "http://192.168.1.5:8123/api",
    "http://homeassistant.local:8123/api", "http://[::1]:80/",
])
def test_addresses_at_home_need_no_encryption(address):
    assert read_entries("", address, "")[0][0].url == address


# A program


def test_the_tools_of_a_program_join_the_others(log, password_store):
    async def work(servers, registry):
        await servers.add("My Files", COMMAND, "FAKE_SECRET=hush")
        item = await connected(servers)
        assert item.describe()["tools"] == 9
        assert "my_files_send_message" in registry.names
        assert "my_files_send_message_2" in registry.names
        tool = registry.get("my_files_look_up")
        assert "“My Files”: Look something up" in tool.description
        assert tool.parameters() == {
            "type": "object", "properties": {"words": {"type": "string"}},
            "required": ["words"],
        }
        found = await registry.run("my_files_look_up", {"words": "it"}, ALLOW)
        assert (found.ok, found.content) == (True, "Found it")
        told = await registry.run("my_files_secret", {}, ALLOW)
        assert told.content == "hush"
        shown = await registry.run("my_files_picture", {}, ALLOW)
        assert shown.image_png.startswith(b"\x89PNG")
        failed = await registry.run("my_files_fail", {}, ALLOW)
        assert not failed.ok and "moon" in failed.content
        # What it says is kept in a file, but no secret
        text = (connections.data_dir() / "servers.json").read_text(encoding="utf-8")
        assert "FAKE_SECRET" in text and "hush" not in text
        assert "hush" in password_store.saved.values()
        await servers.remove(item.saved.id)
        assert registry.names == [] and "hush" not in password_store.saved.values()

    use(work)
    assert read(log)[-1] == "left"  # It was asked to leave before it was ended


def test_the_user_is_asked_before_its_tools(log):
    asked = []

    async def ask(question):
        asked.append((question.tool, question.risk))
        return False

    async def work(servers, registry):
        await servers.add("Fake", COMMAND, "")
        await connected(servers)
        gate = PermissionGate(ask, "ask_sensitive")
        assert (await registry.run("fake_look_up", {"words": "a"}, gate)).ok
        assert not (await registry.run("fake_send_message", {"text": "a"}, gate)).ok
        # It did not say whether this one changes anything
        assert not (await registry.run("fake_secret", {}, gate)).ok
        gate = PermissionGate(ask, "ask_changes")
        assert not (await registry.run("fake_look_up", {"words": "a"}, gate)).ok

    use(work)
    assert asked == [
        ("fake_send_message", Risk.SENSITIVE), ("fake_secret", Risk.SENSITIVE),
        ("fake_look_up", Risk.CHANGE),
    ]


def test_new_tools_are_noticed_and_questions_answered(log):
    async def work(servers, registry):
        await servers.add("Fake", COMMAND, "")
        await connected(servers)
        assert (await registry.run("fake_grow", {}, ALLOW)).content == '{"name": "grow"}'
        await until(lambda: "fake_new_one" in registry.names)
        await until(lambda: any(m.get("id") == "q2" for m in read(log)))

    use(work)
    replies = {m["id"]: m for m in read(log) if m != "left" and "method" not in m}
    assert replies["q1"]["result"] == {} and "error" in replies["q2"]


def test_a_program_that_stopped_starts_again_when_needed(log):
    async def work(servers, registry):
        await servers.add("Fake", COMMAND, "")
        item = await connected(servers)
        crashed = await registry.run("fake_crash", {}, ALLOW)
        assert not crashed.ok and "Out of memory" in crashed.content
        await until(lambda: "Out of memory" in item.problem)
        found = await registry.run("fake_look_up", {"words": "it"}, ALLOW)
        assert found.content == "Found it" and not item.problem

    use(work)


def test_a_stopped_task_cancels_the_call(log):
    async def work(servers, registry):
        await servers.add("Fake", COMMAND, "")
        await connected(servers)
        call = asyncio.create_task(registry.run("fake_slow", {}, ALLOW))
        await until(lambda: "slow" in log.read_text())
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

    use(work)
    sent = [m for m in read(log) if isinstance(m, dict)]
    slow = next(m for m in sent if m.get("params", {}).get("name") == "slow")
    cancelled = next(m for m in sent if m.get("method") == "notifications/cancelled")
    assert cancelled["params"]["requestId"] == slow["id"]


def test_problems_are_explained(log):
    async def work(servers, registry):
        await servers.add("Broken", COMMAND + " broken", "")
        await until(lambda: servers.all[0].problem)
        assert "FAKE_FOLDER" in servers.all[0].problem
        await servers.add("Missing", "no-such-program-here x", "")
        await until(lambda: servers.all[1].problem)
        assert "was not found" in servers.all[1].problem
        assert registry.names == []
        with pytest.raises(AgentError, match="exists already"):
            await servers.add("broken", "npx x", "")

    use(work)


def test_a_program_that_does_not_leave_is_ended(log, monkeypatch):
    monkeypatch.setattr(connections, "CLOSE_SECONDS", 0.3)

    async def work(servers, registry):
        await servers.add("Fake", COMMAND + " stubborn", "")
        item = await connected(servers)
        process = item._link._process
        await servers.close()
        assert process.returncode is not None

    use(work)
    ours = [p for p in psutil.Process().children(recursive=True)
            if "fake_mcp" in " ".join(p.cmdline())]
    assert ours == []


def test_servers_are_there_again_after_a_restart(log):
    async def first(servers, registry):
        await servers.add("Fake", COMMAND, "FAKE_SECRET=hush")
        await connected(servers)

    async def second(servers, registry):
        await servers.start()
        await connected(servers)
        assert (await registry.run("fake_secret", {}, ALLOW)).content == "hush"

    use(first)
    use(second)


def test_no_secret_is_lost_or_saved_without_a_password_store(log, password_store):
    def refuse(*_):
        raise connections.KeyringError("none")

    password_store.set_password = refuse

    async def work(servers, registry):
        with pytest.raises(AgentError, match="no password store"):
            await servers.add("Fake", COMMAND, "FAKE_SECRET=hush")
        assert servers.all == [] and not (connections.data_dir() / "servers.json").exists()

    use(work)


# An address


def test_a_server_on_the_web(web):
    async def work(servers, registry):
        await servers.add("Web", web, "Authorization: Bearer top-secret")
        item = await connected(servers)
        assert item.describe()["tools"] == 9
        found = await registry.run("web_look_up", {"words": "it"}, ALLOW)
        assert found.content == "Found it"
        Web.sessions.clear()  # It was restarted
        found = await registry.run("web_send_message", {"text": "hi"}, ALLOW)
        assert found.content == "Sent hi"

    use(work)
    calls = [m["params"] for m, _ in filter(lambda s: s != "left", Web.seen)
             if m["method"] == "tools/call"]
    assert [c["name"] for c in calls] == ["look-up", "send.message", "send.message"]
    assert Web.seen[-1] == "left"
    assert Web.seen[2][1]["Mcp-Session-Id"] == "s1"
    assert Web.seen[2][1]["MCP-Protocol-Version"] == "2025-11-25"


@pytest.mark.parametrize(("path", "key", "problem"), [
    ("/", "wrong", "sign-in"), ("/moved", "top-secret", "error 302"),
    ("/page", "top-secret", "not answer like an MCP server"),
])
def test_problems_with_an_address_are_explained(web, path, key, problem):
    async def work(servers, registry):
        await servers.add("Web", web + path, f"Authorization: Bearer {key}")
        await until(lambda: servers.all[0].problem)
        assert problem in servers.all[0].problem

    use(work)


def test_an_address_that_is_not_there(monkeypatch):
    monkeypatch.setattr(connections, "RETRY_SECONDS", (0.01,))

    async def work(servers, registry):
        await servers.add("Web", "http://127.0.0.1:9/", "")
        await until(lambda: servers.all[0].problem)
        assert "could not be reached" in servers.all[0].problem

    use(work)


# The whole program


def test_servers_are_managed_on_this_computer_only(server, log):  # noqa: F811
    bad = {"X-OpenFall-Token": "wrong"}
    body = {"name": "Fake", "source": COMMAND, "secrets": "FAKE_SECRET=hush"}
    assert request(server, "POST", "/api/servers", body, bad)[0] == 401
    with events(server) as socket:
        status, data = request(server, "POST", "/api/servers", body)
        assert status == 200 and b"hush" not in data
        while not json.loads(request(server, "GET", "/api/servers")[1])[0]["tools"]:
            wait_for(socket, "servers")
        [item] = json.loads(request(server, "GET", "/api/servers")[1])
        assert item["name"] == "Fake" and not item["problem"]
        number = json.loads(request(server, "GET", "/api/state")[1])["tools"]
        assert request(server, "POST", f"/api/servers/{item['id']}/retry")[0] == 200
        assert request(server, "DELETE", f"/api/servers/{item['id']}")[0] == 200
        assert json.loads(request(server, "GET", "/api/servers")[1]) == []
        assert json.loads(request(server, "GET", "/api/state")[1])["tools"] == number - 9
        status, data = request(server, "DELETE", f"/api/servers/{item['id']}")
        assert status == 409 and b"removed already" in data


def test_the_phone_cannot_add_a_server(server):  # noqa: F811
    routes = create_phone_app(server.service.remote).routes
    paths = {getattr(route, "path", "") for route in routes}
    assert not any("servers" in path for path in paths)


def test_services_get_our_own_tools_first(log):
    async def work(servers, registry):
        await servers.add("A fake", COMMAND, "")
        await connected(servers)
        registry.load_package("openfall.tools")
        offered = sorted(registry.all(), key=lambda tool: bool(tool.source))
        names = [api.tool_schema(tool)["function"]["name"] for tool in offered]
        assert names[-1].startswith("a_fake_") and not names[0].startswith("a_fake_")
        assert all(len(name) <= connections.MAX_NAME for name in names)

    use(work)

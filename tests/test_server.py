"""Test the real local server over HTTP and WebSocket, with a stand-in AI."""

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from openfall import autostart
from openfall.core.config import Settings
from openfall.core.errors import AgentError
from openfall.core.permissions import Risk
from openfall.core.registry import ToolError
from openfall.desktop import Box, Window, desktop
from openfall.server import LocalServer, Service
from openfall.tools import input as input_tools
from tests.try_interface import StandIn


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFALL_DATA_DIR", str(tmp_path))
    ai = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
    threading.Thread(target=ai.serve_forever, daemon=True).start()
    Settings(
        provider="custom",
        model="stand-in",
        permission_mode="ask_sensitive",
        base_url=f"http://127.0.0.1:{ai.server_port}/v1/",
    ).save()
    result = LocalServer(Service())
    result.start()
    yield result
    result.close()
    ai.shutdown()
    ai.server_close()


def request(server, method, path, body=None, headers=None):
    call = urllib.request.Request(
        f"http://127.0.0.1:{server.port}{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "X-OpenFall-Token": server.service.token,
            **(headers or {}),
        },
    )
    try:
        with urllib.request.urlopen(call, timeout=40) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def events(server, token=None):
    token = server.service.token if token is None else token
    return connect(f"ws://127.0.0.1:{server.port}/ws?token={token}")


def wait_for(socket, kind):
    while True:
        event = json.loads(socket.recv(timeout=20))
        if event["type"] == kind:
            return event


def test_strangers_are_refused(server):
    assert request(server, "GET", "/")[0] == 200
    bad = {"X-OpenFall-Token": "wrong"}
    assert request(server, "GET", "/api/state", headers=bad)[0] == 401
    assert request(server, "GET", "/api/state", headers={"Host": "evil.test"})[0] == 400
    assert request(server, "GET", "/web/..%2Fserver.py")[0] == 404
    with pytest.raises(InvalidStatus):
        events(server, "wrong")


@pytest.mark.parametrize("approved", [True, False])
def test_chat_with_approval(server, approved):
    with events(server) as socket:
        body = {"text": "ask for permission"}
        status, data = request(server, "POST", "/api/chat", body)
        assert status == 200
        question = wait_for(socket, "approval")
        assert question["tool"] == "run_command"
        answer = {"id": question["id"], "approved": approved}
        request(server, "POST", "/api/approval", answer)
        assert wait_for(socket, "tool_end")["ok"] is approved
        wait_for(socket, "idle")
    chat = json.loads(data)["conversation"]
    items = json.loads(request(server, "GET", f"/api/conversations/{chat}")[1])
    assert [item["type"] for item in items] == ["user", "tool", "reply"]


def test_the_window_is_told_about_the_pin_and_tasks(server, monkeypatch):
    told = []
    for name in ("pin", "working", "attention"):
        monkeypatch.setattr(
            server.service.window, name, lambda on, name=name: told.append((name, on)),
            raising=False,
        )
    settings = {**server.service.settings.model_dump(), "keep_on_top": True}
    assert request(server, "PUT", "/api/settings", settings)[0] == 200
    assert Settings.load().keep_on_top
    while not told:
        time.sleep(0.01)
    with events(server) as socket:
        request(server, "POST", "/api/chat", {"text": "ask for permission"})
        question = wait_for(socket, "approval")
        answer = {"id": question["id"], "approved": False}
        request(server, "POST", "/api/approval", answer)
        wait_for(socket, "idle")
    assert told == [
        ("pin", True), ("working", True), ("attention", True), ("attention", False),
        ("working", False),
    ]


def test_an_update_that_cannot_be_installed_is_explained(server):
    status, answer = request(server, "POST", "/api/update")
    assert status == 409 and b"no new version" in answer


def test_an_update_shows_the_window_again(server, monkeypatch):
    given = []

    async def install(options, leave):
        given.append(options)

    monkeypatch.setattr(server.service.updater, "require_update", lambda: None)
    monkeypatch.setattr(server.service.updater, "install", install)
    monkeypatch.setattr(sys, "argv", ["openfall", "--hidden", "--browser"])
    assert request(server, "POST", "/api/update")[0] == 200
    while not given:
        time.sleep(0.01)
    assert given == [["--browser"]]


def test_starting_with_the_computer(server, monkeypatch):
    system = {"on": False}

    def turn(on):
        if on is system["on"]:
            raise AgentError("The system did not allow this change")
        system["on"] = on

    monkeypatch.setattr(autostart, "is_on", lambda: system["on"])
    monkeypatch.setattr(autostart, "turn", turn)
    bad = {"X-OpenFall-Token": "wrong"}
    assert request(server, "PUT", "/api/autostart", {"on": True}, bad)[0] == 401
    assert not system["on"]
    status, state = request(server, "PUT", "/api/autostart", {"on": True})
    assert status == 200 and json.loads(state)["autostart"] is True
    status, answer = request(server, "PUT", "/api/autostart", {"on": True})
    assert status == 409 and b"did not allow" in answer


def test_stop_withdraws_the_question(server):
    with events(server) as socket:
        request(server, "POST", "/api/chat", {"text": "ask for permission"})
        wait_for(socket, "approval")
        server.stop_task()
        wait_for(socket, "approval_done")
        assert "Stopped" in wait_for(socket, "reply")["text"]


def test_settings_are_checked_and_saved(server):
    settings = json.loads(request(server, "GET", "/api/state")[1])["settings"]
    assert request(server, "PUT", "/api/settings", {**settings, "max_steps": 0})[0] == 422
    assert request(server, "PUT", "/api/settings", {**settings, "max_steps": 7})[0] == 200
    assert Settings.load().max_steps == 7
    assert json.loads(request(server, "GET", "/api/models")[1]) == ["stand-in"]


def test_the_interface_opens_once_for_each_code(server):
    code = server.new_url().split("#")[1]
    assert request(server, "POST", "/api/open", {"code": "guess"})[0] == 401
    status, data = request(server, "POST", "/api/open", {"code": code})
    assert status == 200 and json.loads(data)["token"] == server.service.token
    assert request(server, "POST", "/api/open", {"code": code})[0] == 401


def test_the_engine_and_what_is_missing_are_reported(server):
    engine = json.loads(request(server, "GET", "/api/engine")[1])
    assert engine["ready"] and engine["provider"] == "custom"
    server.service.settings.base_url = ""
    engine = json.loads(request(server, "GET", "/api/engine")[1])
    assert not engine["ready"] and "address" in engine["problem"]


def test_tools_are_closed_to_others(server):
    for value in ("", "Bearer ", "Bearer wrong", f"Bearer {server.service.token}"):
        headers = {"Authorization": value}
        # Without a body, because the refusal comes before the server reads one
        assert request(server, "POST", "/mcp", None, headers)[0] == 401


def test_a_second_start_and_quit_reach_the_window(server, monkeypatch):
    asked = []
    window = server.service.window
    monkeypatch.setattr(window, "show", lambda: asked.append("show"), raising=False)
    monkeypatch.setattr(window, "quit", lambda: asked.append("quit"), raising=False)
    assert request(server, "POST", "/api/show")[0] == 200
    assert request(server, "POST", "/api/quit")[0] == 200
    time.sleep(1)
    assert asked == ["show", "quit"]


def a_window(title, process):
    return Window(1, title, "app", Box(0, 0, 10, 10), process, active=True)


def test_assistant_cannot_operate_its_own_window(monkeypatch):
    for window in (
        a_window("anything", os.getpid()), a_window("OpenFall", 1),
        a_window("OpenFall - Google Chrome", 1),
        a_window("OpenFall — Mozilla Firefox", 1),
    ):
        monkeypatch.setattr(desktop, "windows", lambda w=window: [w])
        monkeypatch.setattr(desktop, "window", lambda _, w=window: w)
        monkeypatch.setattr(desktop, "front", lambda w=window: w)
        monkeypatch.setattr(desktop, "window_at", lambda *_, w=window: w)
        monkeypatch.setattr(desktop, "wait_for_user", lambda: None)
        for use in (
            lambda: input_tools.type_text(1, "x"),
            lambda: input_tools.press_keys("enter"),
            lambda: input_tools.press_keys("enter", 1),
            lambda: input_tools.click_screen(5, 5, "Allow once"),
            lambda: input_tools.drag_mouse(5, 5, 9, 9),
        ):
            with pytest.raises(ToolError, match="own window"):
                use()
    assert not desktop.is_own(a_window("OpenFall notes.txt - Notepad", 1))


def test_shortcuts_check_the_front_window(monkeypatch):
    monkeypatch.setattr(desktop, "front", lambda: a_window("Shell", 1))
    risk = input_tools.press_keys.__openfall_tool__.risk_for
    for is_terminal, expected in ((True, Risk.SENSITIVE), (False, Risk.CHANGE)):
        monkeypatch.setattr(desktop, "runs_commands", lambda _, r=is_terminal: r)
        assert risk({"keys": "enter", "window": 0}) == expected
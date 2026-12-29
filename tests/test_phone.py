"""Test the phone's server without a tunnel."""

import asyncio
import io
import json
import socket
import sys
import urllib.error
import urllib.request
import wave

import pytest
from fastapi import HTTPException
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from openfall import remote as phone_module
from openfall import tunnel
from openfall.core.config import Settings
from tests.test_server import request, server, wait_for  # noqa: F401


class Events:
    """Live events. The first message is the token."""

    def __init__(self, port, token):
        self._connection = connect(f"ws://127.0.0.1:{port}/ws")
        self._token = token

    def __enter__(self):
        socket = self._connection.__enter__()
        socket.send(self._token)
        return socket

    def __exit__(self, *details):
        return self._connection.__exit__(*details)


class Phone:
    """What the phone app does, on the phone's own port."""

    def __init__(self, service, port, token=""):
        self.service, self.port, self.token = service, port, token

    def ask(self, method, path, body=None, **headers):
        headers = {"X-OpenFall-Token": self.token, **headers}
        return request(self, method, path, body, headers)

    def events(self, token=None):
        return Events(self.port, self.token if token is None else token)


def on_loop(server, work):  # noqa: F811
    return asyncio.run_coroutine_threadsafe(work, server.loop).result(10)


@pytest.fixture
def phone(server):  # noqa: F811
    link = server.service.remote
    on_loop(server, link.start(tunnel=False))
    yield Phone(server.service, link.port)
    if not server.loop.is_closed():  # Some tests close it
        on_loop(server, link.stop())


def pair(phone):
    code = phone.service.remote._code
    status, data = phone.ask("POST", "/api/pair", {"code": code})
    assert status == 200
    phone.token = json.loads(data)["token"]
    phone.find = json.loads(data)["find"]
    return code


def test_a_connection_before_the_server_is_ready_waits(server):  # noqa: F811
    link = server.service.remote

    async def start_and_connect():
        await link.start(tunnel=False)
        with socket.socket() as early:  # Nothing else ran on the loop yet
            early.settimeout(1)
            early.connect(("127.0.0.1", link.port))

    on_loop(server, start_and_connect())
    on_loop(server, link.stop())


def test_strangers_are_refused(phone, server):  # noqa: F811
    assert phone.ask("GET", "/")[0] == 200
    assert phone.ask("POST", "/api/pair", {"code": "guess"})[0] == 401
    for token in ("", "wrong", server.service.token):
        phone.token = token
        for method, path, body in (
            ("GET", "/api/state", None),
            ("GET", "/api/screen", None),
            ("POST", "/api/chat", {"text": "hi"}),
            ("POST", "/api/input", {"kind": "keys", "text": "enter"}),
            ("POST", "/api/approval", {"id": "x", "approved": True}),
        ):
            assert phone.ask(method, path, body)[0] == 401
        with phone.events() as socket, pytest.raises(ConnectionClosed):
            socket.recv(timeout=5)
    assert phone.ask("GET", "/", Host="evil.test")[0] == 400


def test_desktop_only_features_are_not_on_the_phone_port(phone):
    pair(phone)
    for path in ("/api/settings", "/api/keys/openai", "/api/phone", "/api/memories"):
        assert phone.ask("GET", path)[0] == 404
    assert phone.ask("PUT", "/api/autostart", {"on": True})[0] == 404
    assert phone.ask("GET", "/web/..%2Fremote.py")[0] == 404
    assert phone.ask("GET", "/web/app.js")[0] == 404


def test_a_code_works_once_and_access_can_be_withdrawn(phone, server):  # noqa: F811
    code = pair(phone)
    assert phone.ask("POST", "/api/pair", {"code": code})[0] == 401
    assert phone.ask("GET", "/api/state")[0] == 200
    # A phone's access does not open the desktop interface.
    headers = {"X-OpenFall-Token": phone.token}
    assert request(server, "GET", "/api/state", headers=headers)[0] == 401
    with phone.events() as socket:
        wait_for(socket, "status")
        assert server.service.remote.state()["connected"] == 1
        assert request(server, "DELETE", "/api/phone/devices")[0] == 200
        with pytest.raises(ConnectionClosed):
            while True:
                socket.recv(timeout=5)
    assert phone.ask("GET", "/api/state")[0] == 401


def test_chat_and_approval_from_the_phone(phone):
    pair(phone)
    with phone.events() as socket:
        status, data = phone.ask("POST", "/api/chat", {"text": "ask for permission"})
        assert status == 200
        assert wait_for(socket, "user")["from_phone"] is True
        question = wait_for(socket, "approval")
        phone.ask("POST", "/api/approval", {"id": question["id"], "approved": True})
        assert wait_for(socket, "tool_end")["ok"]
        wait_for(socket, "idle")
    chat = json.loads(data)["conversation"]
    items = json.loads(phone.ask("GET", f"/api/conversations/{chat}")[1])
    assert [item["type"] for item in items] == ["user", "tool", "reply"]


def test_the_phone_changes_the_speed_and_nothing_else(phone, server):  # noqa: F811
    assert phone.ask("PUT", "/api/speed", {"effort": "high"})[0] == 401
    pair(phone)
    before = server.service.settings.model_dump()
    with phone.events() as socket:
        body = {"effort": "high", "permission_mode": "allow_all"}
        status, data = phone.ask("PUT", "/api/speed", body)
        assert (status, json.loads(data)["effort"]) == (200, "high")
        assert wait_for(socket, "speed")["effort"] == "high"
    assert server.service.settings.model_dump() == {**before, "effort": "high"}
    assert server.service.agent.settings.effort == Settings.load().effort == "high"
    assert phone.ask("PUT", "/api/speed", {"effort": "enormous"})[0] == 422
    # The stand-in service has no such choice, so the phone does not offer it.
    assert json.loads(phone.ask("GET", "/api/speed")[1])["available"] is False


def test_voice_from_the_phone(phone, monkeypatch):
    async def heard(wav, settings):
        with wave.open(io.BytesIO(wav)) as file:
            return ("hello" if file.getnframes() else ""), "[note]"

    monkeypatch.setattr(phone_module, "transcribe", heard)
    pair(phone)
    def send(data):
        call = urllib.request.Request(
            f"http://127.0.0.1:{phone.port}/api/voice", data=data,
            headers={"X-OpenFall-Token": phone.token, "Content-Type": "audio/wav"},
        )
        try:
            return urllib.request.urlopen(call, timeout=10).status
        except urllib.error.HTTPError as exc:
            return exc.code

    def recording(frames):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(16000)
            file.writeframes(b"\0\0" * frames)
        return buffer.getvalue()

    assert send(b"not sound") == 400
    assert send(recording(0)) == 409
    # The words come back to the phone. Nothing starts until they are sent.
    assert send(recording(100)) == 200
    assert not phone.service.busy
    with phone.events() as socket:
        body = {"text": "hello", "note": "[note]"}
        assert phone.ask("POST", "/api/chat", body)[0] == 200
        assert wait_for(socket, "user")["text"] == "hello"
        wait_for(socket, "idle")


def test_screen_and_input(phone, monkeypatch, screen):
    pair(phone)
    status, picture = phone.ask("GET", "/api/screen")
    assert status == 200 and picture.startswith(b"\xff\xd8")
    done = []
    monkeypatch.setattr(phone_module, "do_input", done.append)
    body = {"kind": "click", "x": 0.5, "y": 0.25}
    assert phone.ask("POST", "/api/input", body)[0] == 200
    assert (done[0].x, done[0].y) == (0.5, 0.25)
    assert phone.ask("POST", "/api/input", {"kind": "click", "x": 2})[0] == 422


def test_moving_the_pointer_does_not_click(monkeypatch, screen):
    moved, clicked = [], []
    monkeypatch.setattr(phone_module.desktop, "point", lambda x, y: moved.append((x, y)))
    monkeypatch.setattr(phone_module.desktop, "click", lambda *a: clicked.append(a))
    phone_module.do_input(phone_module.InputBody(kind="move", x=0, y=0))
    assert len(moved) == 1 and not clicked


@pytest.mark.skipif(sys.platform != "win32", reason="Only Windows refuses like this")
def test_a_locked_computer_is_explained(phone, monkeypatch, screen):
    import win32api

    def refuse(place):
        raise win32api.error(0, "SetCursorPos", "No error message is available")

    monkeypatch.setattr(win32api, "SetCursorPos", refuse)
    pair(phone)
    status, data = phone.ask("POST", "/api/input", {"kind": "move"})
    assert status == 409 and "locked" in json.loads(data)["detail"]


def test_unchanged_screen_is_not_sent_again(screen):
    picture, mark, count = phone_module.capture_screen(1, "")
    assert picture and mark.startswith("1-") and count >= 1
    assert phone_module.capture_screen(99, "")[1].startswith(f"{count}-")


def test_qr_holds_the_address_and_changes_after_use(phone, server):  # noqa: F811
    link = phone.service.remote
    assert link.state()["qr"] == []
    link.address = "https://some-words.trycloudflare.com"
    first = link.state()["qr"]
    assert len(first) == len(first[0]) > 20
    assert link.state()["link"].startswith("https://some-words.trycloudflare.com/#")
    pair(phone)
    assert link.state()["qr"] != first
    with pytest.raises(HTTPException):
        on_loop(server, link.pair(""))


def test_tunnel_output_is_understood():
    line = "INF |  https://some-words-here.trycloudflare.com    |"
    assert tunnel.ADDRESS.search(line)[0] == "https://some-words-here.trycloudflare.com"

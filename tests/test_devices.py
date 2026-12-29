"""Remembered phones: what is stored, how they come back, and that a removed one cannot."""

import base64
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest
from fastapi import WebSocketDisconnect
from keyring.errors import KeyringError
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import sync_playwright
from websockets.exceptions import ConnectionClosed

from openfall import relay
from openfall import remote as phone_module
from openfall.core import devices
from openfall.core.config import data_dir
from openfall.core.devices import DeviceStore, device_name
from openfall.core.registry import ToolError
from openfall.server import LocalServer, Service
from tests.test_phone import Phone, on_loop, pair, phone  # noqa: F401
from tests.test_server import request, server, wait_for  # noqa: F401

ANDROID = "Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/AP1A; wv) Chrome/140 Mobile Safari"
WORDS = "https://new-words.trycloudflare.com"


def start_again(server):  # noqa: F811
    """OpenFall closes and starts, with the same data folder."""
    on_loop(server, server.service.remote.stop())
    server.close()
    again = LocalServer(Service())
    again.start()
    on_loop(again, again.service.remote.start(tunnel=False))
    return again


def set_address(server, address):  # noqa: F811
    async def work():
        link = server.service.remote
        link._set_address(link._tunnel, address, "")

    on_loop(server, work())


def wait_until(check):
    deadline = time.monotonic() + 10
    while not check():
        assert time.monotonic() < deadline, "It did not happen"
        time.sleep(0.02)


# The list


def test_only_a_fingerprint_is_stored(phone, password_store):  # noqa: F811
    pair(phone)
    text = (data_dir() / "devices.json").read_text()
    assert set(json.loads(text)[0]) == {"id", "name", "added", "seen", "token"}
    secret = password_store.saved["devices"]
    for private in (phone.token, phone.find["key"], phone.find["topic"], secret):
        assert private not in text
    state = json.dumps(phone.service.remote.state())
    assert phone.token not in state and json.loads(text)[0]["token"] not in state
    if sys.platform != "win32":
        assert (data_dir() / "devices.json").stat().st_mode & 0o077 == 0


def test_the_stored_fingerprint_does_not_open_anything(phone):  # noqa: F811
    pair(phone)
    phone.token = json.loads((data_dir() / "devices.json").read_text())[0]["token"]
    assert phone.ask("GET", "/api/state")[0] == 401


@pytest.mark.parametrize("content", [b"", b"[", b'{"id": 1}', b'[{"id": "x"}]', b"\xff"])
def test_a_damaged_list_lets_nobody_in(tmp_path, content):
    path = tmp_path / "devices.json"
    path.write_bytes(content)
    store = DeviceStore(path)
    assert store.all == [] and store.find("") is None
    device, token = store.add("Phone")  # And it can be used again
    assert DeviceStore(path).find(token).id == device.id


@pytest.mark.parametrize(
    ("agent", "expected"),
    [
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) Version/18 Safari/604",
         "iPhone, Safari"),
        ("Mozilla/5.0 (Linux; Android 10; K) Chrome/140 Mobile Safari", "Android, Chrome"),
        (f"{ANDROID} OpenFallPhone/1.1", "Pixel 8, OpenFall app"),
        ("Mozilla/5.0 (Windows NT 10.0; Win64) Chrome/140 Safari Edg/140", "Windows, Edge"),
        ("<b>x</b>" * 500, "Device, browser"),
        ("", "Device, browser"),
    ],
)
def test_a_device_gets_a_name_people_recognise(agent, expected):
    assert device_name(agent) == expected


def test_keys_are_different_for_each_device_and_stay_the_same(password_store):
    store = DeviceStore()
    first, second = store.keys("a"), store.keys("b")
    assert first == DeviceStore().keys("a")
    assert not set(first) & set(second)
    assert re.fullmatch(r"openfall-[0-9a-f]{40}", first[0]) and len(first[1]) == 32


def test_works_without_a_password_store(phone, monkeypatch):  # noqa: F811
    def refuse(*_):
        raise KeyringError("There is none")

    names = ("get_password", "set_password", "delete_password")
    monkeypatch.setattr(devices, "keyring", SimpleNamespace(**dict.fromkeys(names, refuse)))
    assert phone.service.remote.state()["can_remember"]
    pair(phone)
    assert phone.find is None and phone.ask("GET", "/api/state")[0] == 200
    assert not phone.service.remote.state()["can_remember"]  # Explained in the interface


# Coming back


def test_a_device_comes_back_after_a_restart(phone, server):  # noqa: F811
    pair(phone)
    known = phone.service.remote.devices.all[0]
    again = start_again(server)
    try:
        later = Phone(again.service, again.service.remote.port, phone.token)
        assert later.ask("GET", "/api/state")[0] == 200
        with later.events() as socket:
            wait_for(socket, "status")
            [device] = json.loads(request(again, "GET", "/api/phone")[1])["devices"]
            assert device["connected"] and device["id"] == known.id
    finally:
        on_loop(again, again.service.remote.stop())
        again.close()


def move(phone, token):  # noqa: F811
    response = httpx.post(f"http://127.0.0.1:{phone.port}/api/move", content=token)
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    return response


def test_an_old_page_gets_a_code_that_works_once(phone):  # noqa: F811
    pair(phone)
    code = move(phone, phone.token).json()["code"]
    assert phone.token not in code
    status, data = phone.ask("POST", "/api/pair", {"code": code})
    assert status == 200
    assert json.loads(data) == {"token": phone.token, "find": phone.find}
    assert phone.ask("POST", "/api/pair", {"code": code})[0] == 401
    assert len(phone.service.remote.devices.all) == 1
    for wrong in ("", "wrong", "x" * 100_000):
        assert move(phone, wrong).status_code == 401


def test_a_code_for_moving_ends(phone, monkeypatch):  # noqa: F811
    pair(phone)
    monkeypatch.setattr(phone_module, "MOVE_SECONDS", -1)
    code = move(phone, phone.token).json()["code"]
    assert phone.ask("POST", "/api/pair", {"code": code})[0] == 401


def test_scanning_again_does_not_add_the_same_device_twice(phone):  # noqa: F811
    pair(phone)
    before = phone.token
    pair(phone)
    assert len(phone.service.remote.devices.all) == 1 and phone.token != before
    assert phone.ask("GET", "/api/state")[0] == 200
    phone.token = before
    assert phone.ask("GET", "/api/state")[0] == 401


# Removing


def test_a_removed_device_cannot_come_back(phone, server, notes, monkeypatch):  # noqa: F811
    pair(phone)
    lost, find = phone.token, phone.find
    phone.token = ""
    pair(phone)  # Another one, which stays
    kept = phone.token
    link = phone.service.remote
    [first, second] = link.devices.all
    code = move(phone, lost).json()["code"]
    monkeypatch.setattr(phone.service, "file", lambda _: {})
    phone.token = lost
    saved = json.loads(phone.ask("POST", "/api/files/x/link")[1])["link"]
    shown = link._code  # The lost phone may have seen it on the computer's screen

    phone.token = kept
    with phone.events() as other, phone.events(lost) as socket:
        wait_for(other, "status")
        wait_for(socket, "status")
        assert request(server, "DELETE", f"/api/phone/devices/{first.id}")[0] == 200
        with pytest.raises(ConnectionClosed) as closed:
            while True:
                socket.recv(timeout=5)
        assert closed.value.rcvd.code == 4001
        assert phone.ask("GET", "/api/state")[0] == 200
        assert link.state()["connected"] == 1

    phone.token = lost
    assert phone.ask("GET", "/api/state")[0] == 401
    assert phone.ask("POST", "/api/input", {"kind": "keys", "text": "enter"})[0] == 401
    with phone.events() as socket, pytest.raises(ConnectionClosed):
        socket.recv(timeout=5)
    assert move(phone, lost).status_code == 401
    for used in (code, shown):
        assert phone.ask("POST", "/api/pair", {"code": used})[0] == 401
    assert phone.ask("GET", saved)[0] == 404
    assert first.id not in (data_dir() / "devices.json").read_text()

    again = start_again(server)
    try:
        link = again.service.remote
        later = Phone(again.service, link.port, lost)
        assert later.ask("GET", "/api/state")[0] == 401
        assert move(later, lost).status_code == 401
        assert move(later, kept).status_code == 200
        set_address(again, WORDS)
        wait_until(lambda: notes)
        time.sleep(0.2)
        assert [note[0] for note in notes] == [link.devices.keys(second.id)[0]]
        assert find["topic"] not in str(notes)  # It does not learn the new address
    finally:
        on_loop(again, link.stop())
        again.close()


def test_a_list_that_cannot_be_saved_still_refuses(phone, server, monkeypatch):  # noqa: F811
    pair(phone)
    [device] = phone.service.remote.devices.all
    path = f"/api/phone/devices/{device.id}"

    def full(*_):
        raise OSError("The disk is full")

    with monkeypatch.context() as change:
        change.setattr(devices.os, "open", full)
        status, answer = request(server, "DELETE", path)
        assert status == 409 and b"Try again" in answer
        assert phone.ask("GET", "/api/state")[0] == 401
    assert phone.service.remote.state()["devices"]  # So that it can be tried again
    assert request(server, "DELETE", path)[0] == 200
    assert DeviceStore().all == []


def test_a_later_save_does_not_bring_a_device_back(monkeypatch):
    store = DeviceStore()
    device, token = store.add("Lost")
    monkeypatch.setattr(devices.os, "open", lambda *_: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        store.remove([device.id])
    monkeypatch.undo()
    store.was_seen(device)
    assert store.find(token) is None and store.all == []


def test_nothing_is_kept_when_the_last_device_is_removed(phone, server, password_store):  # noqa: F811
    pair(phone)
    assert password_store.saved
    assert request(server, "DELETE", "/api/phone/devices")[0] == 200
    assert not password_store.saved
    assert json.loads((data_dir() / "devices.json").read_text()) == []


def test_a_phone_cannot_see_or_remove_devices(phone):  # noqa: F811
    pair(phone)
    [device] = phone.service.remote.devices.all
    for method, path in (
        ("GET", "/api/phone"), ("DELETE", "/api/phone/devices"),
        ("DELETE", f"/api/phone/devices/{device.id}"),
    ):
        assert phone.ask(method, path)[0] == 404


# Notes about the address


def test_a_note_is_left_when_needed(phone, server, notes, monkeypatch):  # noqa: F811
    monkeypatch.setattr(phone_module, "NOTE_CHECK_SECONDS", 0.05)
    now = [1000.0]
    monkeypatch.setattr(phone_module.time, "time", lambda: now[0])
    set_address(server, WORDS)
    time.sleep(0.3)
    assert not notes  # There is nobody to tell
    pair(phone)
    wait_until(lambda: len(notes) == 1)
    topic, key, address = notes[0]
    assert (topic, key.hex(), address) == (phone.find["topic"], phone.find["key"], WORDS)
    time.sleep(0.3)
    assert len(notes) == 1
    now[0] += phone_module.NOTE_SECONDS  # Before the relay forgets it
    wait_until(lambda: len(notes) == 2)
    set_address(server, "https://other.trycloudflare.com")
    wait_until(lambda: len(notes) == 3)
    set_address(server, "")
    time.sleep(0.3)
    assert len(notes) == 3


def test_a_failed_note_is_left_later(phone, server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(phone_module, "NOTE_CHECK_SECONDS", 0.05)
    tries = []

    def leave(*note):
        tries.append(note)
        if len(tries) < 3:
            raise [httpx.ConnectError("No network"), RuntimeError("Broken")][len(tries) - 1]

    monkeypatch.setattr(phone_module, "leave_note", leave)
    pair(phone)
    set_address(server, WORDS)
    wait_until(lambda: len(tries) == 3)


@pytest.fixture
def relay_server(monkeypatch):
    """A stand-in for ntfy.sh that keeps the newest message of each topic."""
    kept = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            kept[self.path.strip("/")] = self.rfile.read(size).decode(), dict(self.headers)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    result = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=result.serve_forever, daemon=True).start()
    monkeypatch.setattr(relay, "RELAY", f"http://127.0.0.1:{result.server_port}")
    yield kept
    result.shutdown()
    result.server_close()


def test_the_relay_cannot_read_a_note(relay_server):
    key = b"k" * 32
    relay.leave_note("topic", key, WORDS)
    message, headers = relay_server["topic"]
    data = base64.b64decode(message)
    assert b"trycloudflare" not in data and key not in data and WORDS not in str(headers)
    relay.leave_note("topic", key, WORDS)
    assert relay_server["topic"][0] != message  # Not even that the address is the same


# The page itself, in a browser


@pytest.fixture
def browser():
    channels = ["msedge", "chrome"] if sys.platform == "win32" else ["chrome", "msedge"]
    with sync_playwright() as playwright:
        for channel in channels:
            try:
                result = playwright.chromium.launch(channel=channel, headless=True)
            except BrowserError:
                continue
            yield result
            result.close()
            return
    pytest.skip("Neither Edge nor Chrome is installed")


class Network:
    """Sends the browser's requests for the relay and the new address to this computer."""

    def __init__(self, page):
        self.page, self.port, self.note = page, 0, ""
        self.seen = []
        page.context.route("https://ntfy.sh/**", self.relay)
        page.context.route(f"{WORDS}/**", self.computer)
        page.context.route_web_socket(re.compile("wss://new-words.*"), self.socket)

    def relay(self, route):
        event = {"event": "message", "message": self.note}
        self.seen.append(route.request.url)
        route.fulfill(
            body=json.dumps(event) + "\n" if self.note else "",
            headers={"Access-Control-Allow-Origin": "*"},
        )

    def computer(self, route):
        self.seen.append(route.request.url)
        url = route.request.url.replace(WORDS, f"http://127.0.0.1:{self.port}")
        headers = {**route.request.headers, "host": f"127.0.0.1:{self.port}"}
        route.fulfill(response=route.fetch(url=url, headers=headers))

    def socket(self, near):
        near.on_message(lambda _: near.send(json.dumps(
            {"type": "status", "busy": False, "recording": "off", "approvals": [],
             "queue": []})))


def test_an_old_tab_finds_the_restarted_computer(server, notes, browser):  # noqa: F811
    link = server.service.remote
    on_loop(server, link.start(tunnel=False))
    page = browser.new_page()
    page.clock.install()  # So that the page does not have to wait
    network = Network(page)
    old = f"http://127.0.0.1:{link.port}"
    page.goto(f"{old}/#{link._code}")
    page.locator("#status", has_text="Connected").wait_for()
    page.evaluate("navigator.serviceWorker.ready.then(() => 1)")
    assert link.devices.all[0].name.startswith(("Windows", "Mac", "Linux"))
    [device] = link.devices.all
    again = start_again(server)
    try:
        link = again.service.remote
        network.port = link.port
        page.reload()  # Nothing answers there any more, so this is the copy
        page.locator("#title", has_text="New chat").wait_for()
        network.note = relay.seal(b"x" * 32, WORDS)  # From somebody without the key
        with page.expect_request("https://ntfy.sh/**"):
            page.clock.fast_forward(3000)
        page.wait_for_timeout(300)
        assert page.url.startswith(old) and not any(WORDS in url for url in network.seen)

        network.note = relay.seal(link.devices.keys(device.id)[1], WORDS)
        page.clock.fast_forward(10_000)
        page.wait_for_url(f"{WORDS}/")
        page.locator("#status", has_text="Connected").wait_for()
        assert [item.id for item in link.devices.all] == [device.id]
        token = page.evaluate("localStorage.getItem('token')")
        assert link.devices.find(token) and not any(token in url for url in network.seen)

        on_loop(again, link.remove([device.id]))
        page.goto(old)
        page.clock.fast_forward(3000)
        page.locator("#pairing-text", has_text="removed").wait_for()
        assert page.evaluate("[localStorage.token, localStorage.find].join('')") == ""
    finally:
        on_loop(again, link.stop())
        again.close()


class Leaving:
    """The connection of a phone that goes away in the moment it is used."""

    async def close(self, *_):
        raise WebSocketDisconnect(1006)

    async def send_json(self, _):
        raise WebSocketDisconnect(1006)


def test_a_phone_that_leaves_in_the_same_moment_stops_nothing(phone, server):  # noqa: F811
    pair(phone)
    link, handset = server.service.remote, server.service.handset
    [device] = link.devices.all
    leaving = Leaving()
    handset.connect(device.id, leaving)
    handset.begin(device.id)
    with pytest.raises(ToolError, match="connection to the phone was lost"):
        on_loop(server, handset.do("screen"))
    link._sockets[leaving] = device.id
    on_loop(server, link.remove([device.id]))
    assert not link.devices.all
    on_loop(server, link.stop())
    assert not link.state()["on"]
    link._sockets.clear()

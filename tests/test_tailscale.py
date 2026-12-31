"""The permanent address: Tailscale's program, choosing it, and AI apps that use it."""

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from openfall import remote, tailscale
from openfall.apps import APPS, HIDDEN
from openfall.core.config import Settings, data_dir
from openfall.core.registry import tool
from openfall.tailscale import STEPS, Tailscale, sign_in_page
from tests.test_devices import browser, wait_until  # noqa: F401
from tests.test_phone import Phone, on_loop, pair  # noqa: F401
from tests.test_server import events, request, server, wait_for  # noqa: F401

ADDRESS = "https://openfall.tail1234.ts.net"
PAGE = "https://login.tailscale.com/a/abc"
WEB = Path(remote.__file__).parent / "web"


# Tailscale's program


@pytest.mark.parametrize(
    "url",
    ["", None, 5, "http://login.tailscale.com/a", "https://tailscale.com.evil.test/",
     "https://evil.test/tailscale.com", "https://login.tailscale.com@evil.test/",
     "file:///C:/x.exe", "https://[broken"],
)
def test_only_pages_of_tailscale_are_opened(url):
    assert sign_in_page(url) == ""
    assert sign_in_page(PAGE) == PAGE


def run_program(monkeypatch, code):
    """Use Python in place of the real program. It gets the same input and output."""
    start = subprocess.Popen
    seen = []

    def popen(command, **options):
        seen.append((command, options["env"]))
        return start([sys.executable, "-u", "-c", code], **options)

    monkeypatch.setattr(tailscale, "find_program", lambda: "helper")
    monkeypatch.setattr(tailscale.subprocess, "Popen", popen)
    return seen


def test_what_the_program_says_is_reported(monkeypatch):
    lines = [
        {"event": "starting"}, {"event": "login", "url": PAGE}, "not JSON", [1],
        {"event": "login", "url": "https://evil.test/"}, {"event": "from the future"},
        {"event": "certificate", "url": ADDRESS},
        {"event": "reachable", "url": "https://evil.test/"},
        {"event": "reachable", "url": ADDRESS},
    ]
    texts = [line if isinstance(line, str) else json.dumps(line) for line in lines]
    code = f"import sys\nfor line in {texts!r}: print(line)\nsys.stdin.read()"
    seen = run_program(monkeypatch, code)
    reports = []
    link = Tailscale(5, lambda *report: reports.append((*report, link.page)))
    link.start()
    wait_until(lambda: reports and reports[-1][0])
    assert reports == [
        ("", "", ""), ("", STEPS["login"], PAGE), ("", STEPS["login"], ""),
        ("", STEPS["certificate"], ""), (ADDRESS, "", ""),
    ]
    link.stop()
    link._thread.join(10)
    assert not link._thread.is_alive() and len(reports) == 5
    [(command, env)] = seen
    assert command[1:3] == ["-target", "http://127.0.0.1:5"]
    assert str(data_dir() / "tailscale") in command
    assert env["TS_NO_LOGS_NO_SUPPORT"] == "true"


def test_a_program_that_fails_is_tried_again_ever_more_slowly(monkeypatch):
    run_program(monkeypatch, "print('{\"event\": \"error\", \"text\": \"no\"}')")
    waits, reports = [], []
    link = Tailscale(5, lambda *report: reports.append(report))

    def wait(seconds):
        waits.append(seconds)
        if len(waits) == 4:
            link._stopped.set()

    monkeypatch.setattr(link._stopped, "wait", wait)
    link._run()
    assert waits == [10, 60, 300, 300]
    assert reports == [("", tailscale.FAILED)] * 4


def test_without_the_program_the_user_is_told(monkeypatch):
    monkeypatch.setattr(tailscale.shutil, "which", lambda _: None)
    monkeypatch.setattr(tailscale, "resource", lambda *_: Path("nowhere"))
    reports = []
    link = Tailscale(5, lambda *report: reports.append(report))
    monkeypatch.setattr(link._stopped, "wait", lambda _: link._stopped.set())
    link._run()
    assert "installer" in reports[0][1]


# Choosing it


class Stub:
    """A connection that works when the test says so."""

    page = ""

    def __init__(self, port, report):
        self.report, self.stopped = report, False
        type(self).made.append(self)

    def start(self):
        pass

    def stop(self):
        self.stopped = True


@pytest.fixture
def link(server, monkeypatch):  # noqa: F811
    result = server.service.remote
    result.available = True
    for name in ("Tailscale", "Tunnel"):
        monkeypatch.setattr(remote, name, type(name, (Stub,), {"made": []}))
    result.opened = []
    monkeypatch.setattr(remote.webbrowser, "open", result.opened.append)
    yield result
    if not server.loop.is_closed():
        on_loop(server, result.stop())


def ask(server, method, path, body=None):  # noqa: F811
    status, data = request(server, method, path, body)
    assert status == 200, data
    return json.loads(data)


def connect(server):  # noqa: F811
    ask(server, "POST", "/api/tailscale")
    remote.Tailscale.made[-1].report(ADDRESS, "")
    wait_until(lambda: server.service.remote.address == ADDRESS)


def test_cloudflare_works_until_tailscale_does(server, link):  # noqa: F811
    ask(server, "POST", "/api/phone/start")
    wait_until(lambda: remote.Tunnel.made)
    [old] = remote.Tunnel.made
    old.report("https://some-words.trycloudflare.com", "")
    ask(server, "POST", "/api/tailscale")
    [new] = remote.Tailscale.made
    new.page = PAGE
    for _ in range(2):  # Said twice, but opened once
        new.report("", STEPS["login"])
    wait_until(lambda: link.opened)
    state = ask(server, "GET", "/api/phone")
    assert state["tailscale"] == {
        "on": False, "address": "", "joining": True, "step": STEPS["login"], "page": True}
    assert "trycloudflare" in state["link"] and not old.stopped
    assert Settings.load().tunnel == ""  # Nothing is decided yet
    ask(server, "POST", "/api/tailscale")  # The button opens the page again
    wait_until(lambda: link.opened == [PAGE, PAGE])
    assert len(remote.Tailscale.made) == 1

    new.report(ADDRESS, "")
    wait_until(lambda: old.stopped)
    state = ask(server, "GET", "/api/phone")
    assert state["tailscale"]["on"] and state["link"].startswith(ADDRESS + "/#")
    old.report("https://late.trycloudflare.com", "")
    time.sleep(0.1)
    assert link.address == ADDRESS
    assert Settings.load().tunnel == "tailscale"

    # The page saves all settings, and may not know the new choice yet
    ask(server, "PUT", "/api/settings", {**Settings.load().model_dump(), "tunnel": ""})
    assert Settings.load().tunnel == "tailscale"

    state = ask(server, "DELETE", "/api/tailscale")
    assert new.stopped and not state["tailscale"]["on"] and not state["link"]
    assert Settings.load().tunnel == "cloudflare" and len(remote.Tunnel.made) == 2


def test_the_next_start_uses_what_was_chosen(server, link):  # noqa: F811
    server.service.keep(tunnel="tailscale", phone_access=True)
    on_loop(server, server.service.apply_phone_access())
    assert len(remote.Tailscale.made) == 1 and not remote.Tunnel.made
    # The sign-in ends after some months. No page opens before the user asks for it.
    remote.Tailscale.made[0].page = PAGE
    remote.Tailscale.made[0].report("", STEPS["login"])
    wait_until(lambda: link.problem)
    assert not link.opened and ask(server, "GET", "/api/phone")["tailscale"]["page"]
    ask(server, "POST", "/api/tailscale")
    wait_until(lambda: link.opened)


def test_not_now_leaves_nothing_running(server, link):  # noqa: F811
    ask(server, "POST", "/api/tailscale")
    settings = Settings.load().model_dump()
    ask(server, "PUT", "/api/settings", settings)  # Does not disturb the sign-in
    time.sleep(0.1)
    assert link.state()["on"] and link.joining
    ask(server, "DELETE", "/api/tailscale")
    assert remote.Tailscale.made[0].stopped and not link.state()["on"]
    assert not Settings.load().phone_access and not remote.Tunnel.made


def test_turning_it_on_also_turns_on_remote_access(server, link):  # noqa: F811
    assert not Settings.load().phone_access
    connect(server)
    assert Settings.load().phone_access and link.state()["on"]


def test_a_phone_cannot_change_any_of_this(server, link):  # noqa: F811
    connect(server)
    phone = Phone(server.service, link.port)
    pair(phone)
    for method, path in (("POST", "/api/tailscale"), ("DELETE", "/api/tailscale"),
                         ("POST", "/api/apps/claude"), ("DELETE", "/api/apps/claude")):
        assert phone.ask(method, path)[0] == 404
    assert phone.ask("GET", "/", Host="openfall.tail1234.ts.net")[0] == 200


def test_the_phone_page_moves_only_to_known_addresses():
    code = (WEB / "phone.js").read_text(encoding="utf-8")
    pattern = re.compile(re.search(r"const ADDRESS = /(.*)/;", code)[1].replace(r"\/", "/"))
    assert pattern.match(ADDRESS) and pattern.match("https://a-b.trycloudflare.com")
    for bad in ("https://ts.net", "https://x.ts.net", ADDRESS + ".evil.test",
                ADDRESS + "/x", "http" + ADDRESS[5:], "https://evil.test/a.b.ts.net"):
        assert not pattern.match(bad), bad
    assert "https://*.ts.net" in remote.HEADERS["Content-Security-Policy"]


# AI apps on the web


class WebApp:
    """What Claude, ChatGPT and Gemini do with the link."""

    def __init__(self, server, name="claude"):  # noqa: F811
        link = ask(server, "POST", f"/api/apps/{name}")["link"]
        assert link.startswith(ADDRESS + "/mcp/")
        self.path = link.removeprefix(ADDRESS)
        self.service, self.port = server.service, server.service.remote.port

    def send(self, method, **params):
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        headers = {"X-OpenFall-Token": "", "Host": ADDRESS.removeprefix("https://")}
        return request(self, "POST", self.path, body, headers)

    def use(self, name, **arguments):
        status, data = self.send("tools/call", name=name, arguments=arguments)
        assert status == 200
        [line] = [row for row in data.decode().splitlines() if row.startswith("data:")]
        return json.loads(line[5:])


def status_of(server, name="claude"):  # noqa: F811
    apps = ask(server, "GET", "/api/phone")["apps"]
    return next(app["status"] for app in apps if app["id"] == name)


def test_an_app_needs_the_permanent_address_and_its_link(server, link):  # noqa: F811
    assert request(server, "POST", "/api/apps/claude")[0] == 409
    connect(server)
    assert request(server, "POST", "/api/apps/other")[0] == 409
    app = WebApp(server)
    assert status_of(server) == "waiting"
    secret = app.path.rsplit("/", 1)[1]
    assert len(secret) > 40 and secret not in (data_dir() / "apps.json").read_text()

    reply = json.loads(app.send("initialize", protocolVersion="2025-06-18")[1])
    assert reply["result"]["serverInfo"]["name"] == "openfall"
    assert [status_of(server, name) for name in APPS] == ["connected", "", ""]
    assert app.send("notifications/initialized")[0] == 200  # It has an id here
    headers = {"X-OpenFall-Token": ""}
    for body, status in (([], 400), ("x", 400), ({"method": "ping"}, 202)):
        assert request(app, "POST", app.path, body, headers)[0] == status
    assert request(app, "GET", app.path, headers=headers)[0] == 405
    for wrong in ("/mcp/", "/mcp/guess", app.path + "x"):
        assert request(app, "POST", wrong, {}, headers)[0] == 404

    # The link opens nothing but the tools
    for name in ("X-OpenFall-Token", "Authorization"):
        given = {**headers, name: secret}
        assert request(app, "GET", "/api/state", headers=given)[0] == 401

    ask(server, "DELETE", "/api/tailscale")
    on_loop(server, link.start(tunnel=False))
    app.port = link.port
    assert app.send("ping")[0] == 404  # Not through Cloudflare


def test_a_link_can_be_withdrawn(server, link):  # noqa: F811
    connect(server)
    first, other = WebApp(server), WebApp(server, "chatgpt")
    second = WebApp(server)
    assert first.send("ping")[0] == 404 and second.send("ping")[0] == 200
    ask(server, "DELETE", "/api/apps/claude")
    assert second.send("ping")[0] == 404 and other.send("ping")[0] == 200
    assert status_of(server) == ""


def test_an_app_gets_only_openfalls_own_tools(server, link):  # noqa: F811
    connect(server)
    app = WebApp(server)
    registry = server.service.registry

    @tool()
    def of_another_server() -> str:
        """Something."""
        return "private"

    made = of_another_server.__openfall_tool__
    registry.add_tool(type(made)(**{**vars(made), "source": "GitHub"}))
    tools = json.loads(app.send("tools/list")[1])["result"]["tools"]
    names = {item["name"] for item in tools}
    assert HIDDEN <= set(registry.names) and not names & HIDDEN
    assert "of_another_server" not in names and len(names) == 64 - len(HIDDEN)
    for name in ("of_another_server", "schedule_task", "", None):
        assert "error" in app.use(name)
    assert "memory_total_gb" in str(app.use("system_info")["result"]["content"])


@pytest.mark.parametrize("answer", ["yes", "no", "stop"])
def test_risky_tools_ask_even_if_never_was_chosen(server, link, answer):  # noqa: F811
    connect(server)
    server.service.keep(permission_mode="allow_all")
    app = WebApp(server)
    results = []
    with events(server) as socket:
        work = threading.Thread(
            target=lambda: results.append(app.use("run_command", command="echo hello"))
        )
        work.start()
        question = wait_for(socket, "approval")
        assert question["app"] == "Claude" and question["tool"] == "run_command"
        if answer == "stop":
            request(server, "POST", "/api/stop")
        else:
            body = {"id": question["id"], "approved": answer == "yes"}
            request(server, "POST", "/api/approval", body)
        work.join(30)
    result = results[0]["result"]
    assert result["isError"] is (answer != "yes")
    assert ("hello" in str(result)) is (answer == "yes")
    after = app.use("system_info")["result"]
    assert after["isError"] is (answer == "stop")  # It does not just go on


def test_an_app_waits_for_a_running_task(server, link):  # noqa: F811
    connect(server)
    app = WebApp(server)
    with events(server) as socket:
        request(server, "POST", "/api/chat", {"text": "ask for permission"})
        question = wait_for(socket, "approval")
        assert question["app"] == ""
        assert "another task" in str(app.use("system_info"))
        body = {"id": question["id"], "approved": False}
        request(server, "POST", "/api/approval", body)
        wait_for(socket, "idle")
    assert not app.use("system_info")["result"]["isError"]


# The interface


def test_the_interface(server, link, browser):  # noqa: F811
    context = browser.new_context(permissions=["clipboard-read", "clipboard-write"])
    page = context.new_page()
    page.goto(server.new_url())
    page.click("#tailscale-later")  # It asked at the first start
    page.locator("#tailscale").wait_for(state="hidden")
    assert Settings.load().tunnel == "cloudflare"
    page.reload()
    page.locator("#messages .welcome").wait_for()
    page.wait_for_timeout(300)
    assert not page.locator("#tailscale").is_visible()  # And not again
    assert not page.locator("#connection").is_visible()

    page.click("#open-phone")
    page.locator("#phone .spinner").wait_for()
    page.click("#close-phone")
    page.locator("#connection .spinner").wait_for()  # Cloudflare takes long
    page.click("#open-settings")
    page.locator("#settings").wait_for()
    apps = page.locator("#apps button")
    assert apps.count() == 3 and all(item.is_disabled() for item in apps.all())
    page.click("#close-settings")

    page.click("#connection-action")
    page.click("#tailscale-connect")
    page.locator("#tailscale-step").wait_for()
    remote.Tailscale.made[0].report(ADDRESS, "")
    page.locator("#tailscale").wait_for(state="hidden")
    page.locator("#connection").wait_for(state="hidden")

    page.click("#open-settings")
    page.locator("#tailscale-row", has_text=ADDRESS).wait_for()
    assert page.locator("[name=phone_access]").is_checked()
    page.click("#apps li:has-text('Claude') button")
    page.locator("#apps li", has_text="No sign-in").wait_for()
    copied = page.evaluate("navigator.clipboard.readText()")
    assert copied.startswith(ADDRESS + "/mcp/")
    wait_until(lambda: link.opened == [APPS["claude"].page])
    app = Phone(server.service, link.port)
    message = {"id": 1, "method": "ping"}
    assert app.ask("POST", copied.removeprefix(ADDRESS), message)[0] == 200
    page.locator("#apps li:has-text('Claude') .done").wait_for()
    context.close()

"""The phone page in a browser: what it shows when it is opened, how it connects, and the
guide to Android's settings with a stand-in for the app."""

import json
import re
import time

import pytest

from openfall import relay
from tests.test_devices import WORDS, Network, start_again
from tests.test_phone import on_loop, pair, phone  # noqa: F401
from tests.test_read_aloud import browser  # noqa: F401
from tests.test_server import request, server, wait_for  # noqa: F401
from tests.test_words import ANDROID, JAVA

# What the Android app offers the page. The test changes what about() says.
BRIDGE = (JAVA / "Bridge.java").read_text(encoding="utf-8")
METHODS = re.findall(r"@JavascriptInterface\s+public \w+ (\w+)\(", BRIDGE)
APP = """
window.fake = {calls: [], about: %s};
window.OpenFallApp = {};
for (const name of %s) OpenFallApp[name] = (...values) => {
  if (name === 'about') return JSON.stringify(fake.about);
  if (name === 'apps') return '[]';
  if (name !== 'show') fake.calls.push([name, ...values]);
};
"""
ABOUT = {
    "popup": False, "can_control": True, "control": False, "assistant": True, "wake": False,
    "wake_note": "", "pictures": True, "speech": True, "language": "en-US", "help": "",
    "control_name": "OpenFall: control this phone", "samsung": False, "restricted": False,
}


def until(page, condition, value=None):
    """The page allows no wait_for_function, because it runs no code from strings."""
    end = time.monotonic() + 20
    while not page.evaluate(f"value => Boolean({condition})", value):
        assert time.monotonic() < end, condition
        page.wait_for_timeout(30)


@pytest.fixture
def open_page(phone, browser):  # noqa: F811
    """Opens the page as a phone. One phone keeps what it saved from page to page."""
    pair(phone)
    context = browser.new_context(locale="en-US", viewport={"width": 390, "height": 760})
    problems = []

    def open_one(**about):
        page = context.new_page()
        page.on("pageerror", lambda error: problems.append(str(error)))
        if about:
            every = {**ABOUT, **about}
            told = {name: value for name, value in every.items() if value is not None}
            page.add_init_script(APP % (json.dumps(told), json.dumps(METHODS)))
        code = "" if open_one.paired else f"#{phone.service.remote._code}"
        page.goto(f"http://127.0.0.1:{phone.port}/{code}")
        open_one.paired = True
        until(page, "connected && chats && !document.querySelector('#messages .skeleton')")
        return page

    open_one.paired = False
    yield open_one
    context.close()
    assert problems == []


def chat(phone, text, conversation=None):  # noqa: F811
    with phone.events() as socket:
        wait_for(socket, "status")
        body = {"text": text, "conversation": conversation}
        data = phone.ask("POST", "/api/chat", body)[1]
        wait_for(socket, "idle")
    return json.loads(data)["conversation"]


def shown(page):
    return page.evaluate("[conversation, $('title').textContent]")


# What is shown when the app is opened


def test_without_chats_there_is_a_new_one(open_page):
    page = open_page()
    page.wait_for_selector(".welcome strong")
    assert shown(page) == [None, "New chat"]
    assert page.locator("#notice").is_hidden()


def test_the_last_chat_is_shown(phone, open_page):  # noqa: F811
    first, second = chat(phone, "The first one"), chat(phone, "The second one")
    page = open_page()  # Nothing was opened here yet, so the newest one
    assert shown(page) == [second, "The second one"]
    page.locator(".message.user", has_text="The second one").wait_for()
    page.evaluate("id => openChat(id)", first)
    page.close()
    page = open_page()
    assert shown(page) == [first, "The first one"]
    # A new chat is still one tap away, and stays when the connection is lost for a moment
    page.click("header .new-chat")
    page.wait_for_selector(".welcome strong")
    page.evaluate("connected = false; socket.close()")
    until(page, "connected")
    page.wait_for_timeout(300)
    assert shown(page) == [None, "New chat"]
    page.fill("#input", "The third one")
    page.click("#send")
    until(page, "!busy && document.querySelector('.message.reply')")
    third = page.evaluate("conversation")
    assert third not in (None, first, second)
    page.reload()
    until(page, "conversation === value", third)


def test_a_deleted_chat_is_no_problem(phone, server, open_page):  # noqa: F811
    first, second = chat(phone, "The first one"), chat(phone, "The second one")
    page = open_page()
    page.evaluate("id => openChat(id)", first)
    # It is deleted on the computer while the page is open, and then written to
    request(server, "DELETE", f"/api/conversations/{first}")
    page.fill("#input", "Is anybody there?")
    page.click("#send")
    until(page, "conversation > value && !busy", second)
    page.locator(".message.user", has_text="Is anybody there?").wait_for()
    third = page.evaluate("conversation")
    # Deleted while the connection is lost
    request(server, "DELETE", f"/api/conversations/{third}")
    page.evaluate("connected = false; socket.close()")
    until(page, "connected && conversation === null")
    assert page.locator("#notice").is_hidden()
    page.close()
    # Deleted while the app is closed. The other chat is there instead, and then none.
    page = open_page()
    assert shown(page) == [second, "The second one"]
    assert page.locator("#notice").is_hidden()
    page.close()
    request(server, "DELETE", f"/api/conversations/{second}")
    page = open_page()
    page.wait_for_selector(".welcome strong")
    assert shown(page) == [None, "New chat"]
    assert page.locator("#notice").is_hidden()


def test_a_running_task_is_shown_with_its_progress(phone, open_page):  # noqa: F811
    old = chat(phone, "Finished long ago")
    page = open_page()
    assert shown(page)[0] == old
    page.close()
    with phone.events() as socket:
        body = {"text": "ask for permission"}
        running = json.loads(phone.ask("POST", "/api/chat", body)[1])["conversation"]
        question = wait_for(socket, "approval")
        page = open_page()
        assert shown(page) == [running, "ask for permission"]
        # The step that waits for an answer has not failed, and is there once
        assert page.locator(".work.running .step.running").count() == 1
        assert page.locator(".step").count() == 1
        assert page.text_content("#status") == "Waiting for you"
        assert page.locator(".approval").count() == 1
        # The small window is for quick requests, so it begins with a new chat
        popup = open_page(popup=True)
        assert shown(popup)[0] is None
        phone.ask("POST", "/api/approval", {"id": question["id"], "approved": True})
        page.locator(".message.reply", has_text="Finished").wait_for()
        until(page, "!busy")
        assert page.locator(".step.running, .step.retry").count() == 0
        assert page.locator(".step").count() == 1


def test_only_the_current_step_runs(phone, server):  # noqa: F811
    """Steps after it have not begun, and older ones without a result were interrupted."""
    def step(*names):
        what = {"name": "wait", "arguments": "{}"}
        calls = [{"id": name, "function": what} for name in names]
        return {"role": "assistant", "content": "", "tool_calls": calls}

    service = server.service
    number = service.store.new_conversation("Steps", "phone")
    for message in (
        {"role": "user", "content": "one"}, step("old"), {"role": "user", "content": "two"},
        step("a", "b", "c"), {"role": "tool", "tool_call_id": "a", "content": "done"},
    ):
        service.store.add_message(number, message)

    def steps():
        return [(item["id"], item.get("running", False))
                for item in service.history(number) if item["type"] == "tool"]

    assert steps() == [("old", False), ("a", False), ("b", False), ("c", False)]
    service.current = type("Message", (), {"conversation": number})
    try:
        assert steps() == [("old", False), ("a", False), ("b", True)]
        service.current.conversation = number + 1
        assert len(steps()) == 4
    finally:
        service.current = None


def test_coming_back_after_a_long_time_counts_as_opening(phone, open_page):  # noqa: F811
    first = chat(phone, "The first one")
    page = open_page()
    page.click("header .new-chat")
    back = "leftAt = Date.now() - %s; document.dispatchEvent(new Event('visibilitychange'))"
    page.evaluate(back % "1000")
    page.wait_for_timeout(300)
    assert shown(page)[0] is None
    page.fill("#input", "Not sent yet")  # What was written stays where it is
    page.evaluate(back % "AGAIN_MS - 1")
    page.wait_for_timeout(300)
    assert shown(page)[0] is None and page.input_value("#input") == "Not sent yet"
    page.fill("#input", "")
    page.evaluate(back % "AGAIN_MS - 1")
    until(page, "conversation === value", first)


# Connecting. Scanning is only for a phone that is not paired, or that waited for long.


class Computer:
    """Whether the computer answers. The page has a clock that the test moves."""

    def __init__(self, page):
        self.page, self.answers = page, True
        page.route_web_socket(re.compile("/ws$"), self.connect)
        page.clock.install()

    def connect(self, socket):
        if self.answers:
            socket.connect_to_server()
        else:
            socket.close()

    def later(self, seconds):
        self.page.clock.fast_forward(seconds * 1000)
        self.page.wait_for_timeout(150)


def is_asked_to_scan(page):
    return page.locator("#pairing").is_visible()


def test_a_paired_phone_waits_without_the_scan_screen(phone, open_page):  # noqa: F811
    number = chat(phone, "The first one")
    page = open_page()
    computer = Computer(page)
    computer.answers = False
    page.reload()
    page.locator(".welcome", has_text="Connecting to your computer").wait_for()
    for _ in range(3):  # A slow connection
        computer.later(15)
        assert not is_asked_to_scan(page)
        assert page.locator(".welcome .spinner").is_visible()
    computer.answers = True
    computer.later(2)
    until(page, "connected && conversation === value", number)  # Straight to the chat
    assert not is_asked_to_scan(page)


def test_scanning_is_offered_late_and_the_page_goes_on(phone, open_page):  # noqa: F811
    number = chat(phone, "The first one")
    page = open_page()
    computer = Computer(page)
    computer.answers = False
    page.reload()
    page.locator(".welcome", has_text="Connecting to your computer").wait_for()
    computer.later(61)
    assert is_asked_to_scan(page) and "does not answer" in page.inner_text("#pairing-text")
    # Coming back from the scanner changes nothing, but later it waits again at first
    back = "leftAt = Date.now() - %s; document.dispatchEvent(new Event('visibilitychange'))"
    page.evaluate(back % "5000")
    assert is_asked_to_scan(page)
    page.evaluate(back % "LOST_MS - 1")
    assert not is_asked_to_scan(page)
    computer.later(61)
    assert is_asked_to_scan(page)
    computer.answers = True
    computer.later(2)
    until(page, "connected && conversation === value", number)
    assert not is_asked_to_scan(page)


def test_a_phone_without_access_is_asked_to_scan(  # noqa: F811
    phone, server, browser  # noqa: F811
):
    context = browser.new_context(user_agent="Android OpenFallPhone/1.2", locale="en-US")
    page = context.new_page()
    address = f"http://127.0.0.1:{phone.port}/"
    page.goto(address)  # Never paired
    page.locator("#scan").wait_for()
    assert "scan the code" in page.inner_text("#pairing-text")
    page.goto("about:blank")
    page.goto(f"{address}#{phone.service.remote._code}")
    until(page, "connected")
    assert not is_asked_to_scan(page)
    page.goto("about:blank")  # Removed while the app is closed
    link = server.service.remote
    on_loop(server, link.remove([device.id for device in link.devices.all]))
    page.goto(address)
    page.locator("#pairing-text", has_text="removed").wait_for()
    assert page.locator("#scan").is_visible()
    context.close()


def test_a_code_is_tried_until_the_computer_answers(phone, browser):  # noqa: F811
    context = browser.new_context()
    page = context.new_page()
    computer = Computer(page)
    tries = []

    def answer(route):
        tries.append(route.request.url)
        if len(tries) == 1:
            route.abort()
        elif len(tries) < 4:
            route.fulfill(status=530, body="The tunnel is not ready")
        else:
            route.continue_()

    context.route("**/api/pair", answer)
    address = f"http://127.0.0.1:{phone.port}/"
    page.goto(f"{address}#{phone.service.remote._code}")
    computer.later(2)
    assert len(tries) == 2 and not is_asked_to_scan(page)
    page.goto(address)  # The app was closed meanwhile
    computer.later(2)
    computer.later(2)
    until(page, "connected")
    assert len(tries) == 4 and page.evaluate("localStorage.getItem('code')") is None
    context.close()


@pytest.mark.parametrize("refuses", [False, True])
def test_the_computer_has_a_new_address(  # noqa: F811
    phone, server, browser, refuses  # noqa: F811
):
    """The choices go along. An older app refuses such a link, and then they stay behind."""
    context = browser.new_context(locale="en-US")
    page = context.new_page()
    network = Network(page)
    page.goto(f"http://127.0.0.1:{phone.port}/#{phone.service.remote._code}")
    until(page, "connected")
    page.evaluate("navigator.serviceWorker.ready.then(() => 1)")
    page.evaluate("Object.assign(localStorage, {speak: 'yes', language: 'ar-SA'})")
    [device] = server.service.remote.devices.all
    page.clock.install()
    again = start_again(server)
    try:
        link = again.service.remote
        network.port = link.port
        network.note = relay.seal(link.devices.keys(device.id)[1], WORDS)
        page.reload()  # The copy on the phone
        page.locator(".welcome", has_text="Connecting to your computer").wait_for()
        if refuses:
            page.evaluate("""window.links = [];
                navigation.addEventListener('navigate', event => {
                  links.push(event.destination.url);
                  if (event.destination.url.includes('&')) event.preventDefault();
                })""")
        page.clock.fast_forward(3000)
        if refuses:
            until(page, "links.length === 1")
            assert page.evaluate("links[0]").endswith("&speak=yes&language=ar-SA")
            page.wait_for_timeout(200)
            assert not is_asked_to_scan(page)
            page.clock.fast_forward(30_000)
        page.wait_for_url(f"{WORDS}/")
        until(page, "connected")
        assert not is_asked_to_scan(page)
        assert [item.id for item in link.devices.all] == [device.id]
        choices = page.evaluate("[localStorage.speak, localStorage.language].join()")
        assert choices == ("," if refuses else "yes,ar-SA")
    finally:
        context.unroute_all(behavior="wait")  # The page may still load files for its copy
        context.close()
        on_loop(again, link.stop())
        again.close()


def link_patterns():
    java = (JAVA / "Choices.java").read_text(encoding="utf-8")
    java = re.search(r"Pattern CODE =\s+Pattern\.compile\((.*?)\);", java, re.S)[1]
    swift = (ANDROID.parents[2] / "ios/App/Page.swift").read_text(encoding="utf-8")
    swift = re.search(r"func isLink.*?range\(of: (.*?),\s+options", swift, re.S)[1]
    return {
        "Android": "".join(re.findall(r'"([^"]*)"', java)).replace("\\\\", "\\"),
        "iPhone": "".join(re.findall(r'#"([^"]*)"#', swift)),
    }


@pytest.mark.parametrize("app", ["Android", "iPhone"])
def test_the_apps_accept_links_of_the_page_and_no_other_address(app):
    pattern = re.compile(link_patterns()[app], re.ASCII)
    code = "#" + "aB3_-" * 6
    good = "https://some-words.trycloudflare.com/"
    own = "https://openfall.tail1234.ts.net/"  # With Tailscale
    for choices in ("", "&speak=no", "&speak=yes&language=ar-SA&interface=ml"):
        assert pattern.fullmatch(good + code + choices), choices
        assert pattern.fullmatch(own + code + choices), choices
    for bad in (
        good, good + "#short",
        good + code + "&", good + code + "&speak=", good + code + "&=x",
        good + code + "&speak=a b", good + code + "&speak=%2F", good + code + "\n",
        good + code + "&next=https://evil.test/", good + "x" + code, good + "?a=b" + code,
        good.replace("https", "http") + code, "https://evil.test/" + code,
        "https://some-words.trycloudflare.com.evil.test/" + code,
        "https://evil.test/https://some-words.trycloudflare.com/" + code,
        "https://me@some-words.trycloudflare.com/" + code,
        "https://some-words.trycloudflare.com:81/" + code,
        "https://a.some-words.trycloudflare.com/" + code,
        "https://openfall.ts.net/" + code, "https://a.b.tail1234.ts.net/" + code,
        "https://openfall.tail1234.ts.net.evil.test/" + code,
    ):
        assert not pattern.fullmatch(bad), bad


# The guide to the switch for "Control this phone"


def steps(page):
    return page.locator("#guide li").all_inner_texts()


def test_the_app_tells_what_the_guide_needs():
    assert ABOUT.keys() == set(re.findall(r'\.put\("(\w+)", ', BRIDGE)) - {"type"}


def test_the_guide_names_what_to_tap(open_page):
    page = open_page(samsung=True, restricted=True)
    page.evaluate("openPhoneSettings()")
    page.click("#phone-choices .setting:has-text('Control this phone')")
    assert page.evaluate("fake.calls") == []  # The guide comes before the settings
    texts = steps(page)
    assert "Installed apps" in texts[1] and "OpenFall: control this phone" in texts[2]
    assert not page.locator("#guide details").evaluate("item => item.open")
    page.click("#guide-steps > .button")
    assert page.evaluate("fake.calls") == [["ask", "control"]]
    # Back, and Android has refused
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    assert "still off" in page.inner_text("#guide .off")
    assert any("Allow restricted settings" in text for text in steps(page))
    page.click("#guide details .button")
    assert page.evaluate("fake.calls.at(-1)") == ["ask", "info"]
    # The app tells when the switch is on
    page.evaluate("fake.about.control = true; fromApp({type: 'about', control: true})")
    assert "It is on" in page.inner_text("#guide .on") and steps(page) == []
    page.click("#guide .button")
    assert page.locator("#guide").is_hidden()
    assert page.locator("[aria-checked=true]", has_text="Control this phone").count() == 1
    # Turning it off needs no guide
    page.click("#phone-choices .setting:has-text('Control this phone')")
    assert page.evaluate("fake.calls.at(-1)") == ["set", "control", False]


def test_other_phones_and_older_apps(open_page):
    page = open_page(can_control=True)
    page.click("#target [value=phone]")
    texts = steps(page)
    assert "Downloaded apps" in texts[1] and not any("Installed" in text for text in texts)
    assert page.locator("#guide details").count() == 0
    page.close()
    # An app from before the guide tells neither its name there nor how it was installed
    page = open_page(control_name=None, samsung=None, restricted=None, help="An older hint")
    page.click("#target [value=phone]")
    assert "Tap OpenFall." in steps(page)[1]
    assert page.locator("#guide p", has_text="An older hint").count() == 1


def test_the_guide_in_the_small_window(open_page):
    page = open_page(popup=True, restricted=True)
    page.click("#target [value=phone]")
    assert any("Tap the orb" in text for text in steps(page))
    page.click("#guide-steps > .button")
    assert page.evaluate("fake.calls") == [["ask", "control"]]
    # A tap on the orb asks the page to listen, but first it tells how it went
    page.evaluate("fromApp({type: 'wake'})")
    assert "still off" in page.inner_text("#guide .off")
    assert ["listen", ""] not in page.evaluate("fake.calls")
    # When it is turned on, the window opens by itself, once
    page.click("#guide-steps > .button")
    page.evaluate("fake.about.control = true")
    for _ in range(2):
        page.evaluate("fromApp({type: 'about', control: true})")
    assert page.evaluate("fake.calls.filter(([name]) => name === 'open').length") == 1
    assert "It is on" in page.inner_text("#guide .on")
    # Whoever goes on without closing it is heard
    page.evaluate("fromApp({type: 'wake'})")
    assert page.locator("#guide").is_hidden()
    assert page.evaluate("fake.calls.at(-1)") == ["listen", ""]


@pytest.mark.parametrize("language", ["en", "ar", "hi", "ml"])
def test_the_guide_fits_in_every_language(open_page, language):
    page = open_page(popup=True, samsung=True, restricted=True)
    page.evaluate("code => localStorage.setItem('interface', code)", language)
    page.set_viewport_size({"width": 320, "height": 420})
    page.reload()
    page.wait_for_selector(f"html[lang={language}]")
    until(page, "connected")
    page.click("#target [value=phone]")
    page.click("#guide-steps > .button")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    assert len(steps(page)) == 9
    assert page.evaluate("$('guide').scrollWidth <= $('guide').clientWidth")
    assert "**" not in page.inner_text("#guide") and "{" not in page.inner_text("#guide")
    if language != "en":
        assert "Tap" not in page.inner_text("#guide")

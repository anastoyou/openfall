"""Test tasks that operate a phone, with a stand-in for the app on it."""

import base64
import io
import json
import threading
import time

import pytest
from PIL import Image

from openfall import handset
from openfall.core.config import Settings
from openfall.core.permissions import Risk
from openfall.core.registry import ToolError
from openfall.handset import Element, Handset, Screen, label_risk
from tests.test_claude_code import log, server  # noqa: F401
from tests.test_phone import pair, phone, wait_for  # noqa: F401
from tests.test_server import events, request

ELEMENTS = [
    {"n": 1, "kind": "button", "text": "Chats", "box": [0, 0, 100, 100]},
    {"n": 2, "kind": "button", "about": "Send", "box": [900, 1800, 1000, 2000]},
    {"n": 3, "kind": "field", "about": "Message", "marks": ["has the cursor"],
     "box": [0, 1800, 900, 2000]},
    {"n": 4, "kind": "field", "about": "PIN", "marks": ["password"], "box": [0, 0, 1, 1]},
]
SCREEN = {"app": "Chat", "package": "org.chat", "size": [1000, 2000], "elements": ELEMENTS}


class App:
    """What the OpenFall app does when it may operate its phone."""

    def __init__(self, phone):  # noqa: F811
        self.phone, self.done, self.answers = phone, [], {}
        self.events = []
        self.silent = False
        self._socket = phone.events()

    def __enter__(self):
        self.socket = self._socket.__enter__()
        self.socket.send(json.dumps({"type": "handset", "on": True}))
        self._thread = threading.Thread(target=self._listen, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *details):
        self._socket.__exit__(*details)
        self._thread.join(5)

    def _listen(self):
        try:
            for message in self.socket:
                event = json.loads(message)
                self.events.append(event)
                if event["type"] == "do":
                    self.done.append(event)
                    if not self.silent:
                        self.answer(event["id"], **self.answers.get(event["action"], {}))
        except Exception:
            pass  # Closed

    def answer(self, identifier, **more):
        body = {"id": identifier, "ok": True, "screen": SCREEN, **more}
        return self.phone.ask("POST", "/api/handset", body)


def ask(phone, socket, *lines, on="phone"):  # noqa: F811
    """Run these tools as Claude Code would, and return what it was told."""
    text = "\n".join(["Do this on my phone:", *lines])
    status, data = phone.ask("POST", "/api/chat", {"text": text, "on": on})
    assert status == 200, data
    return socket


def reply(socket):
    text = wait_for(socket, "reply")["text"]
    wait_for(socket, "idle")
    return text


@pytest.fixture
def app(phone):  # noqa: F811
    pair(phone)
    with App(phone) as result:
        yield result


def test_a_task_on_the_phone_has_only_the_phones_tools(server, app, phone, log):  # noqa: F811
    with events(server) as socket:
        ask(phone, socket, "phone_screen", 'phone_tap {"element": 1}')
        assert wait_for(socket, "user")["on_phone"] is True
        text = reply(socket)
    names = text.splitlines()[0].split()[1:]
    assert "phone_tap" in names and "remember" in names
    assert not {"run_command", "click_screen", "delete_item", "look_at_screen"} & {*names}
    assert '[2] button ("Send")' in text and "App: Chat" in text
    assert [item["action"] for item in app.done] == ["screen", "tap"]
    assert (app.done[1]["element"], app.done[1]["box"]) == (1, [0, 0, 100, 100])
    assert app.done[0]["task"] == app.done[1]["task"] != ""
    sent = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert "Android phone" in sent["system"] and "run_command" not in sent["system"]
    assert sent["arguments"][sent["arguments"].index("--tools") + 1] == ""


def test_a_task_on_the_computer_cannot_reach_the_phone(server, app, phone):  # noqa: F811
    with events(server) as socket:
        text = reply(ask(phone, socket, "phone_screen", on="computer"))
    assert "run_command" in text and "Unknown tool" not in text.splitlines()[0]
    assert "phone_tap" not in text.splitlines()[0]
    assert not app.done


@pytest.mark.parametrize("mode", ["allow_all", "ask_sensitive"])
def test_sending_needs_approval_also_when_the_computer_never_asks(  # noqa: F811
    server, app, phone, mode  # noqa: F811
):
    server.service.settings.permission_mode = mode
    with events(server) as socket:
        ask(phone, socket, "phone_screen", 'phone_tap {"element": 2}',
            'phone_press {"key": "enter"}')
        for approved in (True, False):
            question = wait_for(socket, "approval")
            assert [item["action"] for item in app.done][1:] == ["tap"] * (not approved)
            # Named as on the screen, because a number says nothing to the user
            asked = 'Tap "Send" in Chat' if approved else "Press enter in Chat"
            assert asked in question["description"] and not question["arguments"]
            body = {"id": question["id"], "approved": approved}
            phone.ask("POST", "/api/approval", body)
        text = reply(socket)
    assert "did not approve" in text
    assert [item["action"] for item in app.done] == ["screen", "tap"]


def test_the_risk_of_a_tap_comes_from_the_screen(server, app):  # noqa: F811
    hand = Handset()
    hand.screen = Screen(**SCREEN)
    risk = {tool.name: tool.risk_for for tool in hand.registry.all()}
    assert risk["phone_tap"]({"element": 1}) == Risk.CHANGE
    assert risk["phone_tap"]({"element": 2}) == Risk.SENSITIVE
    # The AI calls it harmless, but the list says that Send is there.
    place = {"x": 950, "y": 950, "target": "picture"}
    assert risk["phone_tap_picture"](place) == Risk.SENSITIVE
    assert risk["phone_tap_picture"]({**place, "x": 10, "y": 10}) == Risk.CHANGE
    assert risk["phone_press"]({"key": "enter"}) == Risk.SENSITIVE
    assert risk["phone_press"]({"key": "back"}) == Risk.CHANGE
    hand.screen.elements[2].about = "Search or type URL"
    assert risk["phone_press"]({"key": "enter"}) == Risk.CHANGE
    with pytest.raises(ToolError, match="no \\[9\\]"):
        risk["phone_tap"]({"element": 9})


@pytest.mark.parametrize(("label", "risk"), [
    ("Call", 2), ("Recall", 1), ("Share", 2), ("Facebook", 1), ("Pay now", 2),
    ("إرسال", 2), ("भेजें", 2), ("अभी कॉल करें", 2), ("അയയ്ക്കുക", 2), ("വിളിക്കുക", 2),
    ("Settings", 1), ("الإعدادات", 1), ("सेटिंग", 1), ("ക്രമീകരണം", 1),
])
def test_risky_labels(label, risk):
    assert label_risk(label) == risk


def test_passwords_and_odd_links_are_refused(server, app, phone):  # noqa: F811
    with events(server) as socket:
        text = reply(ask(
            phone, socket, "phone_screen", 'phone_type {"text": "1234", "element": 4}',
            'phone_open_link {"link": "intent://x#Intent;end"}',
            'phone_open_link {"link": "javascript:alert(1)"}',
        ))
    assert "password field" in text and text.count("links can open") == 2
    assert [item["action"] for item in app.done] == ["screen"]


def picture(size=(720, 1600), kind="JPEG"):
    buffer = io.BytesIO()
    Image.new("RGB", size, "red").save(buffer, kind)
    return base64.b64encode(buffer.getvalue()).decode()


def test_a_picture_reaches_the_ai(server, app, phone):  # noqa: F811
    app.answers["screen"] = {"picture": picture()}
    with events(server) as socket:
        text = reply(ask(phone, socket, 'phone_screen {"picture": true}'))
    assert "text+image: App: Chat" in text


@pytest.mark.parametrize("data", ["not base64!", "aGVsbG8=", picture(kind="PNG"),
                                  picture((9000, 10))])
def test_a_bad_picture_is_explained(data):
    with pytest.raises(ToolError, match="could not be read"):
        handset._picture(data)


def test_odd_texts_on_the_screen_cost_nothing(server, app, phone, caplog):  # noqa: F811
    """An older app cut long texts in the middle of an emoji. Then the AI saw nothing."""
    row = {"n": 5, "kind": "item", "text": "Good morning \ud83d\ude18 \ud83d…",
           "about": "x" * 5_000, "name": "an-id-of-a-web-page" * 50, "marks": ["\ud83d"]}
    app.answers["tap"] = {"screen": {**SCREEN, "app": "Chat \ude18", "elements": [row]}}
    with events(server) as socket:
        text = reply(ask(phone, socket, "phone_screen", 'phone_tap {"element": 1}'))
    assert '[5] item "Good morning \U0001f618 …"' in text and "did not answer" not in text
    assert text.encode()  # Can be stored and sent


def test_what_cannot_be_understood_is_not_written_to_the_log(  # noqa: F811
    server, app, phone, caplog  # noqa: F811
):
    screen = {**SCREEN, "elements": [{"n": 0, "text": "a private message"}]}
    status, data = app.answer("guess", screen=screen)
    assert status == 422 and b"private" not in data
    assert "body.screen.elements.0.n" in caplog.text and "private" not in caplog.text


def test_when_the_screen_has_changed_the_ai_gets_the_new_list(server, app, phone):  # noqa: F811
    moved = [{"n": 1, "kind": "item", "text": "Another chat"}]
    app.answers["tap"] = {"ok": False, "text": "Nothing was done.",
                          "screen": {**SCREEN, "elements": moved}}
    with events(server) as socket:
        text = reply(ask(phone, socket, "phone_screen", 'phone_tap {"element": 1}'))
    assert "Nothing was done." in text and '[1] item "Another chat"' in text
    assert server.service.handset.screen.element(1).text == "Another chat"


def test_only_the_phone_that_was_asked_can_answer(server, app, phone):  # noqa: F811
    app.silent = True
    with events(server) as socket:
        ask(phone, socket, "phone_screen")
        while not app.done:
            time.sleep(0.01)
        identifier = app.done[0]["id"]
        mine = phone.token
        phone.token = "wrong"
        assert app.answer(identifier)[0] == 401
        code = server.service.remote._code
        phone.token = ""
        data = phone.ask("POST", "/api/pair", {"code": code})[1]
        phone.token = json.loads(data)["token"]  # Another phone
        assert json.loads(app.answer(identifier)[1])["ok"] is False
        phone.token = mine
        assert json.loads(app.answer("guess")[1])["ok"] is False
        assert json.loads(app.answer(identifier, text="Right")[1])["ok"] is True
        assert "Right" in reply(socket)


def test_a_stop_does_not_wait_for_the_phone(server, app, phone):  # noqa: F811
    app.silent = True
    with events(server) as socket:
        ask(phone, socket, "phone_screen")
        while not app.done:
            time.sleep(0.01)
        began = time.monotonic()
        assert phone.ask("POST", "/api/stop")[0] == 200
        assert "Stopped" in reply(socket)
        assert time.monotonic() - began < 5
        app.silent = False
        ask(phone, socket, "phone_screen")
        assert "Stopped" not in reply(socket)  # The next task is not stopped with it
    assert not server.service.handset._waiting


def test_without_the_app_the_ai_is_told_what_to_do(server, phone, monkeypatch):  # noqa: F811
    monkeypatch.setattr(handset, "RETURN_SECONDS", 0.2)
    pair(phone)
    with events(server) as socket:
        assert "Control this phone" in reply(ask(phone, socket, "phone_screen"))
        with App(phone) as app:
            app.socket.send("not json")
            app.socket.send(json.dumps({"type": "handset", "on": False}))
            assert "Control this phone" in reply(ask(phone, socket, "phone_screen"))


def test_a_lost_connection_comes_back(server, phone):  # noqa: F811
    pair(phone)
    with events(server) as socket:
        ask(phone, socket, "phone_screen")
        wait_for(socket, "tool_start")
        with App(phone):
            assert "App: Chat" in reply(socket)


def test_a_removed_phone_is_no_longer_operated(server, app, phone):  # noqa: F811
    app.silent = True
    with events(server) as socket:
        ask(phone, socket, "phone_screen")
        while not app.done:
            time.sleep(0.01)
        assert request(server, "DELETE", "/api/phone/devices")[0] == 200
        assert "Stopped" in wait_for(socket, "reply")["text"]
    assert not server.service.handset._links
    assert app.answer(app.done[0]["id"])[0] == 401


def test_words_of_the_phones_own_recognition(server, phone, log):  # noqa: F811
    pair(phone)
    with events(server) as socket:
        body = {"text": "hello", "heard": {"ml-IN": ["ഹലോ", "ഹലോ ഹലോ"]}}
        assert phone.ask("POST", "/api/chat", body)[0] == 200
        reply(socket)
    prompt = json.loads(log.read_text(encoding="utf-8").splitlines()[0])["prompt"]
    assert "This message was spoken" in prompt and "ഹലോ ഹലോ" in prompt


def test_long_lists_are_shortened_for_the_ai():
    screen = Screen(more=3, elements=[Element(n=1, kind="text", text="a\n b" * 200)])
    lines = screen.describe().splitlines()
    assert lines[0] == "App: unknown" and lines[2] == "3 more things are not listed."
    assert lines[1].startswith('[1] text "a ba b') and len(lines[1]) < 230
    assert "Ask for the picture" in Screen().describe()
    assert Settings().permission_mode == "ask_sensitive"
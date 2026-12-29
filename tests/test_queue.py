"""Test the queue of messages that were sent while a task was running."""

import json
import time

import pytest

from openfall import server as server_module
from openfall.core import attachments
from tests.test_files import upload
from tests.test_phone import on_loop, pair, phone  # noqa: F401
from tests.test_server import events, request, server, wait_for  # noqa: F401

ASK = "ask for permission"


def say(server, text, **more):  # noqa: F811
    status, data = request(server, "POST", "/api/chat", {"text": text, **more})
    assert status == 200, data
    return json.loads(data)


def queue(server):  # noqa: F811
    with events(server) as socket:
        return wait_for(socket, "status")["queue"]


def answer(server, socket, approved=False):  # noqa: F811
    body = {"id": wait_for(socket, "approval")["id"], "approved": approved}
    request(server, "POST", "/api/approval", body)


@pytest.fixture
def busy(server):  # noqa: F811
    """The live events of a computer whose task waits for an answer."""
    with events(server) as socket:
        say(server, ASK)
        wait_for(socket, "user")
        yield socket


def test_messages_start_in_order_when_the_task_is_done(server, busy):  # noqa: F811
    first = say(server, "one")
    assert first["queued"] and first["conversation"]
    say(server, "two", conversation=first["conversation"])
    assert [item["text"] for item in queue(server)] == ["one", "two"]
    answer(server, busy)
    for text in ("one", "two"):
        event = wait_for(busy, "user")
        assert (event["text"], event["conversation"]) == (text, first["conversation"])
        assert event["queued"]
    wait_for(busy, "idle")
    assert queue(server) == []
    items = server.service.store.messages(first["conversation"])
    assert [item["content"] for item in items if item["role"] == "user"] == ["one", "two"]


def test_after_a_stop_nothing_starts_until_the_user_goes_on(server, busy):  # noqa: F811
    say(server, "one")
    say(server, "two")
    server.stop_task()
    wait_for(busy, "idle")
    time.sleep(0.3)
    assert not server.service.busy
    assert [item["held"] for item in queue(server)] == [True, True]
    # A new message is wanted now, and does not bring the held ones back.
    assert not say(server, "new")["queued"]
    wait_for(busy, "idle")
    assert len(queue(server)) == 2 and not server.service.busy
    assert request(server, "POST", "/api/queue/continue")[0] == 200
    assert [wait_for(busy, "user")["text"] for _ in range(2)] == ["one", "two"]
    wait_for(busy, "idle")


def test_a_stop_ends_reading_aloud_everywhere(server, busy, phone):  # noqa: F811
    pair(phone)
    with phone.events() as other:
        wait_for(other, "status")
        server.stop_task()
        wait_for(busy, "silence")
        wait_for(other, "silence")
    wait_for(busy, "idle")


def test_after_a_problem_the_others_wait(server, busy, monkeypatch):  # noqa: F811
    async def fail(*_):
        raise RuntimeError("Broken")

    say(server, "one")
    say(server, "two")
    monkeypatch.setattr(server.service.agent, "run", fail)
    answer(server, busy)
    assert wait_for(busy, "error")["conversation"]
    wait_for(busy, "idle")
    assert [(item["text"], item["held"]) for item in queue(server)] == [("two", True)]


def test_a_stop_before_the_task_has_begun_is_kept(server):  # noqa: F811
    service = server.service

    async def both():
        service.send("one", None)
        service.stop()

    with events(server) as socket:
        on_loop(server, both())
        assert "Stopped" in wait_for(socket, "reply")["text"]
        wait_for(socket, "idle")


def test_a_removed_message_leaves_nothing(server, busy):  # noqa: F811
    file = upload(server.port, server.service.token, "a.txt", b"x")[1]
    chat = say(server, "", files=[file["id"]])["conversation"]
    say(server, "stays")
    [item, other] = queue(server)
    assert item["files"] == ["a.txt"]
    assert request(server, "DELETE", f"/api/queue/{item['id']}")[0] == 200
    assert queue(server) == [other]
    assert not list(attachments.uploads_folder().iterdir())
    assert not server.service.has_conversation(chat)
    answer(server, busy)
    assert wait_for(busy, "user")["text"] == "stays"
    wait_for(busy, "idle")


def test_a_waiting_file_that_is_gone_is_explained(server, busy):  # noqa: F811
    file = upload(server.port, server.service.token, "a.txt", b"x")[1]
    say(server, "read it", files=[file["id"]])
    request(server, "DELETE", f"/api/files/{file['id']}")
    answer(server, busy)
    assert "no longer there" in wait_for(busy, "notice")["text"]
    assert not server.service.busy


def test_the_queue_has_an_end(server, busy, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server_module, "MAX_WAITING", 1)
    say(server, "one")
    before = len(server.service.store.conversations())
    status, data = request(server, "POST", "/api/chat", {"text": "two"})
    assert status == 409 and b"wait already" in data
    assert len(server.service.store.conversations()) == before


def test_a_deleted_chat_and_the_end_of_the_program_drop_messages(  # noqa: F811
    server, busy  # noqa: F811
):
    chat = say(server, "one")["conversation"]
    say(server, "two")
    server.stop_task()
    wait_for(busy, "idle")
    assert request(server, "DELETE", f"/api/conversations/{chat}")[0] == 200
    assert [item["text"] for item in queue(server)] == ["two"]
    server.close()
    titles = [item["title"] for item in server.service.store.conversations()]
    assert titles == [ASK]


def test_a_phone_uses_the_queue_until_it_is_removed(server, busy, phone):  # noqa: F811
    say(server, "from the computer")
    assert phone.ask("POST", "/api/queue/continue")[0] == 401
    assert phone.ask("DELETE", "/api/queue/x")[0] == 401
    pair(phone)
    for text in ("one", "two"):
        assert phone.ask("POST", "/api/chat", {"text": text})[0] == 200
    with phone.events() as socket:
        items = wait_for(socket, "status")["queue"]
    assert phone.ask("DELETE", f"/api/queue/{items[1]['id']}")[0] == 200
    assert [item["text"] for item in queue(server)] == ["from the computer", "two"]

    pair(phone)  # The same phone again keeps what it asked for
    assert len(queue(server)) == 2
    request(server, "DELETE", "/api/phone/devices")
    assert [item["text"] for item in queue(server)] == ["from the computer"]
    assert server.service.busy  # The computer's own task goes on
    answer(server, busy)
    wait_for(busy, "idle")


def test_a_task_ends_when_its_phone_is_removed(server, phone):  # noqa: F811
    pair(phone)
    with events(server) as socket:
        phone.ask("POST", "/api/chat", {"text": ASK})
        wait_for(socket, "approval")
        request(server, "DELETE", "/api/phone/devices")
        assert "Stopped" in wait_for(socket, "reply")["text"]
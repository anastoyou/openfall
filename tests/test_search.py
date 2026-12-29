"""Test the search in all chats."""

import json
from urllib.parse import quote

import pytest

from openfall.core.attachments import with_files
from openfall.core.memory import MemoryStore
from tests.test_phone import pair, phone  # noqa: F401
from tests.test_server import request, server  # noqa: F401


@pytest.fixture
def store(tmp_path):
    result = MemoryStore(tmp_path / "memory.db")
    chats = [
        ("Trip to Kochi", "computer", "A cheap FLIGHT, please", "I found a **flight**."),
        ("വാർത്തകൾ", "phone", "ഇന്നത്തെ വാർത്ത കാണിക്കൂ", "ഇതാ ഇന്നത്തെ വാർത്തകൾ."),
        ("الطقس", "phone", "ما هو الطقس اليوم؟", "الطقس مشمس."),
        ("Report", "computer", with_files("Hi", ["C:\\files\\ab\\Budget 2026.pdf"]), "Ok"),
    ]
    for title, source, said, answer in chats:
        chat = result.new_conversation(title, source)
        call = {"id": "c", "function": {"name": "x", "arguments": "{}"}}
        result.add_message(chat, {"role": "user", "content": said})
        step = {"role": "assistant", "content": None, "tool_calls": [call]}
        result.add_message(chat, step)
        result.add_message(
            chat, {"role": "tool", "tool_call_id": "c", "content": "secretword"}
        )
        result.add_message(chat, {"role": "assistant", "content": answer})
    return result


@pytest.mark.parametrize(("text", "titles"), [
    ("flight", ["Trip to Kochi"]),
    ("  cheap, Flight! ", ["Trip to Kochi"]),
    ("kochi", ["Trip to Kochi"]),
    ("വാർത്ത", ["വാർത്തകൾ"]),
    ("الطقس", ["الطقس"]),
    ("budget pdf", ["Report"]),
    ("ﬂight", ["Trip to Kochi"]),  # The letters fl as one sign
    ("ab", []),  # Only in the folder of the attached file
    ("secretword", []),
    ("flight budget", []),
    ("%", []),
    (" ,. ", []),
])
def test_words_find_their_chats(store, text, titles):
    assert [chat["title"] for chat in store.search(text)] == titles


def test_the_newest_match_is_shown_with_some_words_around_it(store):
    chat = store.new_conversation("Long")
    before, after = "word " * 100, " more" * 100
    for text in ("the needle first", f"{before}\n\nneedle here{after}"):
        store.add_message(chat, {"role": "user", "content": text})
    found = store.search("needle")[0]["found"]
    assert "needle here" in found and found.startswith("…") and found.endswith("…")
    assert len(found) < 100
    assert store.search("long")[0]["found"] == ""


def test_the_computer_and_phones_can_search(server, phone):  # noqa: F811
    chat = server.service.store.new_conversation("Trip")
    server.service.store.add_message(chat, {"role": "user", "content": "മഴ & flight"})
    path = "/api/search?text=" + quote("മഴ &")
    assert request(server, "GET", path, headers={"X-OpenFall-Token": "wrong"})[0] == 401
    assert phone.ask("GET", path)[0] == 401
    pair(phone)
    for answer in (request(server, "GET", path), phone.ask("GET", path)):
        assert [row["id"] for row in json.loads(answer[1])] == [chat]
    assert request(server, "GET", "/api/search?text=" + "x" * 201)[0] == 422

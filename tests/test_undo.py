"""Undo for files that were moved, renamed or deleted, with the real trash."""

import asyncio
import json
from pathlib import Path

import pytest

from openfall.core.memory import MemoryStore
from openfall.core.permissions import PermissionGate, Risk
from openfall.core.registry import ToolError, ToolRegistry
from openfall.desktop import desktop
from openfall.tools import files
from tests.test_phone import pair, phone  # noqa: F401
from tests.test_server import events, request, server, wait_for  # noqa: F401
from tests.try_interface import StandIn


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """Not inside the data folder, which is protected."""
    monkeypatch.setenv("OPENFALL_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    result = tmp_path / "work"
    result.mkdir()
    return result.resolve()


def make_file(path, text="hello"):
    path.write_text(text, encoding="utf-8")
    return path


def test_a_move_and_a_rename_are_undone_newest_first(folder):
    file = make_file(folder / "a.txt")
    files.move_item(str(file), str(folder / "new" / "b.txt"))
    files.move_item(str(folder / "new" / "b.txt"), str(folder / "new" / "c.txt"))
    assert [row["undone"] for row in files.list_file_changes()] == [False, False]
    older = files.list_file_changes()[1]["change"]
    with pytest.raises(ToolError, match="no longer at"):
        files.undo_file_change(older)
    files.undo_file_change()
    assert (folder / "new" / "b.txt").exists()
    files.undo_file_change()
    assert file.read_text() == "hello"
    with pytest.raises(ToolError, match="no such change"):
        files.undo_file_change()
    with pytest.raises(ToolError, match="already undone"):
        files.undo_file_change(older)


@pytest.mark.parametrize("name", ["report %41 (1).txt", "വാർത്ത & ملف.txt"])
def test_a_deleted_file_comes_back_from_the_real_trash(folder, name):
    other = make_file(folder / f"other {name}")
    file = make_file(folder / name, "first")
    results = [files.delete_item(str(item)) for item in (other, file)]
    assert not file.exists() and all("cannot be undone" not in r.content for r in results)
    rows = MemoryStore().changes()
    place = Path(rows[0]["now"])
    note = desktop.trash_note(place)
    assert place.exists() and (note is None or note.exists())
    make_file(file, "a new one")
    with pytest.raises(ToolError, match="something else is there"):
        files.undo_file_change(rows[0]["id"])
    assert file.read_text() == "a new one"
    file.unlink()
    files.undo_file_change(rows[0]["id"])
    assert file.read_text() == "first"
    assert not place.exists() and (note is None or not note.exists())
    files.undo_file_change()
    assert other.read_text() == "hello"


def test_a_deleted_folder_comes_back_with_its_content(folder):
    inside = folder / "photos" / "2026"
    inside.mkdir(parents=True)
    make_file(inside / "a.txt")
    files.delete_item(str(folder / "photos"))
    assert not (folder / "photos").exists()
    files.undo_file_change()
    assert (inside / "a.txt").read_text() == "hello"


def test_what_cannot_be_undone_is_said(folder, monkeypatch):
    file = make_file(folder / "a.txt")
    monkeypatch.setattr(desktop, "trash", lambda path: path.unlink())  # As on some drives
    assert "cannot be undone" in files.delete_item(str(file)).content
    with pytest.raises(ToolError, match="did not go to the trash"):
        files.undo_file_change()


def test_undo_asks_where_a_move_would_ask(folder):
    risk = files.undo_file_change.__openfall_tool__.risk_for
    store = MemoryStore()
    for place, expected in (
        (folder / "a.txt", Risk.CHANGE), (folder / ".ssh" / "key", Risk.SENSITIVE),
        (folder / "Startup" / "x.bat", Risk.SENSITIVE),
    ):
        number = store.add_change("deleted", place, folder / "trash" / "x")
        assert risk({"change": number}) == expected
    registry = ToolRegistry()
    registry.add(files.undo_file_change)
    result = asyncio.run(registry.run("undo_file_change", {}, PermissionGate()))
    assert not result.ok and "did not approve" in result.content
    registry.close()


def test_only_the_newest_changes_are_kept(folder, monkeypatch):
    monkeypatch.setattr("openfall.core.memory.MAX_CHANGES", 3)
    store = MemoryStore()
    numbers = [store.add_change("moved", folder / "a", folder / "b") for _ in range(5)]
    assert [row["id"] for row in store.changes()] == numbers[:1:-1]


@pytest.fixture
def moving(tmp_path_factory, monkeypatch):
    """An AI that moves a file and deletes another one."""
    folder = tmp_path_factory.mktemp("work").resolve()
    target = str(folder / "new" / "a.txt")
    moved, deleted = make_file(folder / "a.txt"), make_file(folder / "b.txt")
    seen = []

    def reply(self, body):
        if "choices" in body and seen[-1][-1]["role"] != "tool":
            calls = [
                ("move_item", {"source": str(moved), "destination": target}),
                ("delete_item", {"path": str(deleted)}),
            ] if "tidy" in str(seen[-1][-1]["content"]) else []
            body["choices"][0]["message"] = {
                "role": "assistant", "content": None if calls else "Hello",
                **({"tool_calls": [
                    {"id": f"c{n}", "type": "function",
                     "function": {"name": name, "arguments": json.dumps(arguments)}}
                    for n, (name, arguments) in enumerate(calls)
                ]} if calls else {}),
            }
        send(self, body)

    send = StandIn.reply
    monkeypatch.setattr("tests.try_interface.choose_answer",
                        lambda messages: seen.append(messages) or {"content": "Done"})
    monkeypatch.setattr(StandIn, "reply", reply)
    return moved, deleted, seen


@pytest.mark.parametrize("from_phone", [False, True])
def test_the_button_puts_everything_back(moving, server, phone, from_phone):  # noqa: F811
    moved, deleted, seen = moving
    server.service.settings.permission_mode = "allow_all"
    pair(phone)
    with events(server) as socket:
        request(server, "POST", "/api/chat", {"text": "tidy up"})
        shown = wait_for(socket, "changes")
        wait_for(socket, "idle")
        assert [(row["kind"], row["name"], row["can_undo"]) for row in shown["items"]] == [
            ("moved", "a.txt", True), ("deleted", "b.txt", True)
        ]
        assert not moved.exists() and not deleted.exists()
        chat = shown["conversation"]
        items = json.loads(request(server, "GET", f"/api/conversations/{chat}")[1])
        kinds = [item["type"] for item in items]
        assert kinds == ["user", "tool", "tool", "reply", "changes"]
        assert items[-1]["items"] == shown["items"]

        numbers = [row["id"] for row in shown["items"]]
        bad = {"X-OpenFall-Token": "wrong"}
        body = {"changes": numbers}
        assert request(server, "POST", "/api/changes/undo", body, bad)[0] == 401
        if from_phone:
            assert phone.ask("POST", "/api/changes/undo", body)[0] == 200
        else:
            assert request(server, "POST", "/api/changes/undo", body)[0] == 200
        assert wait_for(socket, "undone")["changes"] == numbers[::-1]
        assert moved.exists() and deleted.exists()
        status, answer = request(server, "POST", "/api/changes/undo", body)
        assert status == 409 and b"already undone" in answer

        # The AI hears about it once, because it still thinks the files are elsewhere.
        for expected in (2, 0):
            request(server, "POST", "/api/chat", {"text": "hi", "conversation": chat})
            wait_for(socket, "idle")
            assert str(seen[-1][-1]["content"]).count("pressed Undo") == expected
    server.service.delete_conversation(chat)
    assert not server.service.store.changes()


def test_undo_waits_for_the_task(moving, server):  # noqa: F811
    with events(server) as socket:
        request(server, "POST", "/api/chat", {"text": "tidy up"})
        wait_for(socket, "approval")  # The deletion. The file was already moved
        number = server.service.store.changes()[0]["id"]
        status, answer = request(server, "POST", "/api/changes/undo", {"changes": [number]})
        assert status == 409 and b"current task" in answer
        request(server, "POST", "/api/stop")
        assert [row["kind"] for row in wait_for(socket, "changes")["items"]] == ["moved"]

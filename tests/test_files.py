"""Test files in a chat, and the separate lists of chats."""

import json
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

from openfall import remote as phone_module
from openfall import server as server_module
from openfall import update
from openfall.core import attachments
from openfall.core.memory import MemoryStore
from openfall.tools import files as file_tools
from tests.test_phone import pair, phone  # noqa: F401
from tests.test_server import events, request, server, wait_for  # noqa: F401


def upload(port, token, name, data):
    call = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/files", data=data, method="POST",
        headers={"X-OpenFall-Token": token, "X-File-Name": urllib.parse.quote(name)},
    )
    try:
        with urllib.request.urlopen(call, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


@pytest.mark.parametrize(("given", "wanted"), [
    ("report.pdf", "report.pdf"),
    ("../../evil.txt", "evil.txt"),
    ("C:\\Windows\\x.dll", "x.dll"),
    ("..", "file"),
    ("", "file"),
    ("con.txt", "_con.txt"),
    ("a\nb<>.txt", "a_b__.txt"),
    ("photo\u202egpj.exe", "photo_gpj.exe"),
    ("റിപ്പോർട്ട്.pdf", "റിപ്പോർട്ട്.pdf"),
    ("x" * 300 + ".pdf", "x" * 100 + ".pdf"),
])
def test_names_are_made_safe(given, wanted):
    assert attachments.clean_name(urllib.parse.quote(given)) == wanted


def test_an_attached_file_reaches_the_ai_and_goes_with_its_chat(server):  # noqa: F811
    port, token = server.port, server.service.token
    # Without content, because Windows drops the connection if that comes after the refusal
    assert upload(port, "wrong", "a.txt", b"")[0] == 401
    status, file = upload(port, token, "my notes.txt", b"hello")
    assert status == 200 and (file["name"], file["size"]) == ("my notes.txt", 5)
    with events(server) as socket:
        body = {"text": "", "files": [file["id"]]}
        number = json.loads(request(server, "POST", "/api/chat", body)[1])["conversation"]
        assert wait_for(socket, "user")["files"] == [file]
        wait_for(socket, "idle")
    message = server.service.store.messages(number)[0]["content"]
    path = Path(message.splitlines()[-1].removeprefix("- "))
    assert path.read_bytes() == b"hello"
    items = json.loads(request(server, "GET", f"/api/conversations/{number}")[1])
    assert items[0] == {"type": "user", "text": "", "files": [file]}
    assert server.service.store.conversations()[0]["title"] == "my notes.txt"
    # A file of this chat cannot be used in another one, nor removed as if it were not sent.
    other = {"text": "hi", "files": [file["id"]]}
    assert request(server, "POST", "/api/chat", other)[0] == 409
    request(server, "DELETE", f"/api/files/{file['id']}")
    assert path.exists()
    assert request(server, "DELETE", f"/api/conversations/{number}")[0] == 200
    assert not path.exists()
    assert request(server, "GET", f"/api/files/{file['id']}")[0] == 404


def test_large_and_removed_files_leave_nothing(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(attachments, "MAX_BYTES", 10)
    port, token = server.port, server.service.token
    status, answer = upload(port, token, "big.bin", b"x" * 11)
    assert status == 409 and "too large" in answer["detail"]
    file = upload(port, token, "small.bin", b"x")[1]
    assert len(list(attachments.uploads_folder().iterdir())) == 1
    assert request(server, "DELETE", f"/api/files/{file['id']}")[0] == 200
    assert not list(attachments.uploads_folder().iterdir())


def test_a_sent_file_is_shown_and_never_deleted(  # noqa: F811
    server, phone, tmp_path, monkeypatch,  # noqa: F811
):
    report = tmp_path / "വാർത്ത.txt"
    report.write_text("news", encoding="utf-8")
    result = file_tools.send_file(str(report))
    store = server.service.store
    number = store.new_conversation("send it", "phone")
    call = {"id": "c1", "function": {"name": "send_file", "arguments": "{}"}}
    store.add_message(number, {"role": "assistant", "content": "", "tool_calls": [call]})
    done = {"role": "tool", "tool_call_id": "c1", "content": result.text()}
    store.add_message(number, done)
    row = store.add_file("some-id", Path(result.file), number, "c1")

    pair(phone)
    items = json.loads(phone.ask("GET", f"/api/conversations/{number}")[1])
    assert [item["type"] for item in items] == ["tool", "file"]
    assert items[1]["file"]["name"] == report.name and "path" not in items[1]["file"]
    assert phone.ask("POST", "/api/files/unknown/link")[0] == 404
    link = json.loads(phone.ask("POST", f"/api/files/{row['id']}/link")[1])["link"]
    phone.token = ""  # The phone's own download service has no token
    for _ in range(2):
        with urllib.request.urlopen(f"http://127.0.0.1:{phone.port}{link}") as answer:
            assert answer.read() == b"news"
            assert answer.headers["Content-Disposition"].startswith("attachment")
    assert phone.ask("GET", "/files/guess")[0] == 404
    monkeypatch.setattr(phone_module, "LINK_SECONDS", -1)
    pair(phone)
    link = json.loads(phone.ask("POST", f"/api/files/{row['id']}/link")[1])["link"]
    assert phone.ask("GET", link)[0] == 404
    server.service.delete_conversation(number)
    assert report.exists()


def test_chats_remember_where_they_were_started(server, phone):  # noqa: F811
    pair(phone)
    for ask in (lambda body: request(server, "POST", "/api/chat", body),
                lambda body: phone.ask("POST", "/api/chat", body)):
        with events(server) as socket:
            assert ask({"text": "hi"})[0] == 200
            wait_for(socket, "idle")
    chats = json.loads(phone.ask("GET", "/api/state")[1])["conversations"]
    assert [chat["source"] for chat in chats] == ["phone", "computer"]


def test_old_chats_are_kept_as_those_of_the_computer(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE conversations "
                   "(id INTEGER PRIMARY KEY, title TEXT NOT NULL, updated TEXT NOT NULL)")
        db.execute("INSERT INTO conversations VALUES (1, 'old', '2026-01-01')")
    db.close()
    for _ in range(2):
        chat = MemoryStore(path).conversations()[0]
        assert (chat["title"], chat["source"]) == ("old", "computer")


def test_pictures_can_be_seen(tmp_path):
    picture = tmp_path / "a.png"
    Image.new("RGBA", (3000, 1000), "red").save(picture)
    result = file_tools.view_image(str(picture))
    assert result.image_png.startswith(b"\x89PNG")
    assert result.content == {"width": 3000, "height": 1000}
    (tmp_path / "b.png").write_text("no picture")
    with pytest.raises(file_tools.ToolError):
        file_tools.view_image(str(tmp_path / "b.png"))


def test_the_number_of_downloads_is_real_and_optional(server, monkeypatch):  # noqa: F811
    class Answer:
        def raise_for_status(self):
            pass

        def json(self):
            def release(count, nightly=False):
                files = [("app.exe", count), ("SHA256SUMS.txt", 1000)]
                assets = [{"name": name, "download_count": n} for name, n in files]
                return {"prerelease": nightly, "assets": assets}
            return [release(500, True), release(30), release(21)]

    monkeypatch.setattr(update.httpx, "get", lambda *_, **__: Answer())
    assert update.count_downloads() == 51
    monkeypatch.setattr(server_module, "count_downloads", lambda: 51)
    server.service.settings.check_updates = False
    assert json.loads(request(server, "GET", "/api/downloads")[1]) == {"count": None}
    server.service.settings.check_updates = True
    assert json.loads(request(server, "GET", "/api/downloads")[1]) == {"count": 51}

"""Finding, downloading and installing a new version, with releases from this computer."""

import asyncio
import hashlib
import json
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from openfall import update
from openfall.core.errors import AgentError
from openfall.update import Place, Release, Updater

FILE = "OpenFall-windows.zip"
DATA = b"new version" * 1000


@pytest.fixture
def releases(monkeypatch):
    """A stand-in for GitHub. Change its asset to offer something else."""
    asset = {
        "name": FILE,
        "size": len(DATA),
        "digest": f"sha256:{hashlib.sha256(DATA).hexdigest()}",
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            release = {"tag_name": "v9.0.0", "html_url": address, "assets": [asset]}
            body = DATA if self.path == "/file" else json.dumps(release).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}"
    asset["browser_download_url"] = f"{address}/file"
    monkeypatch.setattr(update, "ADDRESS", f"{address}/latest")
    yield asset
    server.shutdown()
    server.server_close()


@pytest.fixture
def updater(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENFALL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(Place, "find", lambda: Place("zip", tmp_path / "app"))
    events = []

    async def tell(event):
        events.append(event)

    result = Updater(tell, lambda: False)
    result.events = events
    return result


def test_compares_versions():
    assert update.is_newer("0.10.0", "0.9.3")
    assert not update.is_newer("0.2.0", "0.2.0")
    assert not update.is_newer("0.1.9", "0.2.0")


def test_a_copy_from_source_does_not_replace_itself(releases):
    assert Place.find().kind == "source"
    found = update.latest(Place.find().file)
    assert found.version == "9.0.0" and not found.digest


def test_downloads_and_installs_when_no_task_is_running(updater, releases, monkeypatch):
    installed = []
    monkeypatch.setattr(update, "install", lambda *given: installed.append(given))
    busy = iter([True, True, False])
    updater._is_busy = lambda: next(busy)

    async def work():
        await updater.check()
        assert updater.state()["can_install"]
        await updater.install(["--browser"], lambda: installed.append("left"))

    asyncio.run(work())
    (place, version, file, arguments), left = installed
    assert (version, arguments, left) == ("9.0.0", ["--browser"], "left")
    assert file.read_bytes() == DATA
    kinds = [event["status"] for event in updater.events]
    assert kinds[-1] == "installing" and "downloading" in kinds


def test_refuses_a_download_that_was_changed(updater, releases, monkeypatch):
    releases["digest"] = "sha256:" + "0" * 64
    monkeypatch.setattr(update, "install", lambda *_: pytest.fail("It was installed"))

    async def work():
        await updater.check()
        await updater.install([], lambda: pytest.fail("The app has quit"))

    asyncio.run(work())
    state = updater.state()
    assert "damaged" in state["problem"] and not state["status"]
    assert not (update.updates_folder() / FILE).exists()


def test_no_connection_is_explained(updater, monkeypatch):
    monkeypatch.setattr(update, "ADDRESS", "http://127.0.0.1:9/")
    with pytest.raises(AgentError, match="Could not look"):
        asyncio.run(updater.check())


@pytest.fixture
def folders(tmp_path):
    """The installed app with a file of the user, and the new version."""
    old, new = tmp_path / "old", tmp_path / "new"
    for folder, text in ((old, "old"), (new, "new")):
        (folder / "_internal").mkdir(parents=True)
        (folder / "_internal" / f"{text}.txt").write_text(text)
        (folder / "openfall").write_text(text)
    (new / "added.txt").write_text("new")
    (old / "notes.txt").write_text("from the user")
    return old, new


def names(folder):
    return sorted(str(p.relative_to(folder).as_posix()) for p in folder.rglob("*"))


def test_replaces_the_files_of_the_app_and_keeps_others(folders):
    old, new = folders
    update.take_place(new, old)
    expected = ["_internal", "_internal/new.txt", "added.txt", "notes.txt", "openfall"]
    assert names(old) == expected
    assert (old / "openfall").read_text() == "new"


def test_a_failed_update_leaves_the_old_version(folders, monkeypatch):
    old, new = folders
    before = names(old)

    def broken(source, target, **_):
        update.Path(target).mkdir()
        raise OSError("The disk is full")

    monkeypatch.setattr(update.shutil, "copytree", broken)
    with pytest.raises(OSError, match="full"):
        update.take_place(new, old)
    assert names(old) == before
    assert (old / "openfall").read_text() == "old"


def test_the_new_version_takes_over_after_the_old_one(folders, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFALL_DATA_DIR", str(tmp_path / "data"))
    started = []
    monkeypatch.setattr(update, "start_app", lambda *given: started.append(given))
    old, new = folders
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
    threading.Thread(target=process.wait).start()
    update.updates_folder().mkdir()
    plan = {"pid": process.pid, "folder": str(old), "new": str(new), "arguments": ["-x"]}
    (update.updates_folder() / "plan.json").write_text(json.dumps(plan))
    assert update.finish() == 0
    assert process.poll() is not None
    assert (old / "openfall").read_text() == "new"
    assert started == [(old, ["-x"])]


def test_a_problem_is_shown_after_the_restart(updater, folders, monkeypatch):
    monkeypatch.setattr(update, "start_app", lambda *_: None)
    monkeypatch.setattr(update, "_wait_for_end", lambda _: False)
    update.updates_folder().mkdir(parents=True)
    plan = {"pid": 1, "folder": str(folders[0]), "new": str(folders[1]), "arguments": []}
    (update.updates_folder() / "plan.json").write_text(json.dumps(plan))
    assert update.finish() == 1
    assert (folders[0] / "openfall").read_text() == "old"
    assert "did not close" in Updater(None, None).state()["problem"]
    assert not Updater(None, None).state()["problem"]  # Only once


def test_unpacks_only_the_app(tmp_path):
    program = update.program_in(update.Path("OpenFall"))
    for name, content in (("good.zip", str(program)), ("bad.zip", "OpenFall/else.txt")):
        with zipfile.ZipFile(tmp_path / name, "w") as archive:
            archive.writestr(content.replace("\\", "/"), "program")
    assert update.unpack(tmp_path / "good.zip", tmp_path / "one").name == "OpenFall"
    with pytest.raises(AgentError, match="does not contain"):
        update.unpack(tmp_path / "bad.zip", tmp_path / "two")


def test_the_windows_installer_starts_the_app_again(tmp_path, monkeypatch):
    commands = []
    monkeypatch.setattr(update, "_start", lambda *command: commands.append(command))
    place = Place("setup", tmp_path)
    update.install(place, "9.0.0", tmp_path / "setup.exe", ["--browser"])
    assert "/startagain=app --browser" in commands[0]


def test_nothing_to_install(updater):
    updater.release = Release("9.0.0", "page")
    with pytest.raises(AgentError, match="no new version"):
        asyncio.run(updater.install([], lambda: None))

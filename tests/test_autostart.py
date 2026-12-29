"""Starting with the computer. The real list of the system is never changed here."""

import plistlib
import runpy
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from openfall import __main__, __version__, autostart, background
from openfall.core.errors import AgentError
from openfall.instance import Instance
from openfall.update import Place
from openfall.window.browser import BrowserWindow
from openfall.window.macos import MacWindow

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Only for Windows")


@pytest.fixture
def own_list(tmp_path, monkeypatch):
    """A list of programs for this test, in place of the user's."""
    if sys.platform != "win32":
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        yield
        return
    import winreg

    base = rf"Software\OpenFall-test-{uuid.uuid4().hex}"
    monkeypatch.setattr(autostart, "RUN", rf"{base}\Run")
    monkeypatch.setattr(autostart, "APPROVED", rf"{base}\Approved")
    yield
    for key in (rf"{base}\Run", rf"{base}\Approved", base):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        except FileNotFoundError:
            pass


def test_turns_on_and_off(own_list, monkeypatch):
    assert not autostart.is_on()
    autostart.turn(False)  # Nothing to remove is not a problem
    autostart.turn(True)
    autostart.turn(True)
    assert autostart.is_on()
    monkeypatch.setattr(autostart, "command", lambda: ["/another/copy", "--hidden"])
    assert not autostart.is_on()  # This copy would not be the one that starts
    autostart.turn(True)
    assert autostart.is_on()
    autostart.turn(False)
    assert not autostart.is_on()


@windows_only
def test_follows_the_task_manager(own_list):
    import winreg

    def set_approved(first):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, autostart.APPROVED) as key:
            value = bytes([first]) + bytes(11)
            winreg.SetValueEx(key, "OpenFall", 0, winreg.REG_BINARY, value)

    autostart.turn(True)
    set_approved(3)
    assert not autostart.is_on()
    set_approved(2)
    assert autostart.is_on()
    set_approved(3)
    autostart.turn(True)  # Otherwise Windows would still leave it out
    assert autostart.is_on()


@windows_only
def test_a_path_that_windows_would_ignore_is_refused(own_list, monkeypatch):
    monkeypatch.setattr(autostart, "command", lambda: ["C:\\" + "x" * 260, "--hidden"])
    with pytest.raises(AgentError, match="long path"):
        autostart.turn(True)
    assert not autostart.is_on()


def test_a_change_that_is_not_allowed_is_explained(own_list, monkeypatch):
    def refuse(*_):
        raise PermissionError("access denied")

    monkeypatch.setattr(autostart, "_write_registry", refuse)
    monkeypatch.setattr(autostart, "_write_file", refuse)
    with pytest.raises(AgentError, match="did not allow this change: access denied"):
        autostart.turn(True)


# The files for macOS and Linux can be checked on every system


def test_the_mac_file(tmp_path):
    path = tmp_path / "LaunchAgents" / "openfall.plist"
    wanted = ["/usr/bin/open", "/Applications/Open & Fall.app", "--args", "--hidden"]
    assert not autostart._agent_has(path, wanted)
    autostart._write_file(path, autostart._agent(wanted))
    agent = plistlib.loads(path.read_bytes())
    assert agent["ProgramArguments"] == wanted and agent["RunAtLoad"] is True
    assert "KeepAlive" not in agent  # Quitting OpenFall has to work
    assert autostart._agent_has(path, wanted)
    path.write_bytes(plistlib.dumps({**agent, "Disabled": True}))
    assert not autostart._agent_has(path, wanted)
    autostart._write_file(path, None)
    assert not list(path.parent.iterdir())


@pytest.mark.parametrize(
    "folder",
    ["/Volumes/OpenFall/OpenFall.app",
     "/private/var/folders/x/AppTranslocation/1/d/OpenFall.app"],
)
def test_a_mac_app_in_a_temporary_place_is_refused(folder):
    with pytest.raises(AgentError, match="Applications folder"):
        autostart._agent(["/usr/bin/open", folder, "--args", "--hidden"])


def test_the_linux_file(tmp_path):
    path = tmp_path / "autostart" / "openfall.desktop"
    wanted = ["/opt/openfall/openfall", "--hidden"]
    assert not autostart._entry_has(path, wanted)
    autostart._write_file(path, autostart._entry(wanted))
    lines = path.read_text().splitlines()
    assert lines[0] == "[Desktop Entry]"
    assert "Exec=/opt/openfall/openfall --hidden" in lines
    assert "TryExec=/opt/openfall/openfall" in lines
    assert autostart._entry_has(path, wanted)
    for off in ("Hidden=true", "X-GNOME-Autostart-enabled = false"):
        path.write_text("\n".join([*lines, off]))
        assert not autostart._entry_has(path, wanted)


@pytest.mark.parametrize(
    ("program", "expected"),
    [
        ("/home/me/My Apps/openfall", '"/home/me/My Apps/openfall"'),
        ("/a$b/`c`", r'"/a\\$b/\\`c\\`"'),
        ('/a"b', r'"/a\\"b"'),
    ],
)
def test_unusual_linux_paths_are_quoted(program, expected):
    entry = autostart._entry([program, "--hidden"]).decode()
    assert f"Exec={expected} --hidden" in entry.splitlines()


@pytest.mark.parametrize("program", ["/100%/openfall", "/a\\b", "/a\nExec=evil"])
def test_a_path_that_linux_would_ignore_is_refused(program):
    with pytest.raises(AgentError, match="in its path"):
        autostart._entry([program, "--hidden"])


@pytest.mark.parametrize("content", [b"", b"<plist>", b"\xff\xfe\x00broken"])
def test_a_damaged_file_counts_as_off(own_list, monkeypatch, tmp_path, content):
    path = tmp_path / "damaged"
    path.write_bytes(content)
    monkeypatch.setattr(autostart, "WINDOWS", False)
    monkeypatch.setattr(autostart, "_agent_file", lambda: path)
    monkeypatch.setattr(autostart, "_entry_file", lambda: path)
    for mac in (True, False):
        monkeypatch.setattr(autostart, "MACOS", mac)
        assert not autostart.is_on()


def test_a_packaged_app_starts_itself(monkeypatch):
    monkeypatch.setattr(Place, "find", lambda: Place("app", Path("/Applications/O.app")))
    folder = str(Path("/Applications/O.app"))
    assert autostart.command() == ["/usr/bin/open", folder, "--args", "--hidden"]
    monkeypatch.setattr(Place, "find", lambda: Place("zip", Path("folder")))
    program, option = autostart.command()
    # Not openfall-cli, which would open a terminal
    assert Path(program).stem.lower() == "openfall" and option == "--hidden"


# Starting without a window


def test_a_hidden_start_does_not_show_a_running_copy(monkeypatch):
    asked = []
    monkeypatch.setattr(__main__, "_log_to_file", lambda _: None)
    monkeypatch.setattr(Instance, "ask", lambda _, action: asked.append(action) or True)
    running = Instance()
    assert running.claim()
    try:
        assert __main__.run_app(False, False, hidden=True) == 0 and not asked
        assert __main__.run_app(False, False) == 0 and asked == ["show"]
    finally:
        running.release()


@pytest.mark.parametrize("hidden", [True, False])
def test_the_browser_opens_only_when_wanted(monkeypatch, hidden):
    view = BrowserWindow()
    opened = []
    monkeypatch.setattr(BrowserWindow, "_open", lambda _: opened.append("shown"))
    view.quit()
    view.run(lambda: "http://127.0.0.1/", False, hidden)
    assert opened == ([] if hidden else ["shown"])


@pytest.mark.parametrize("hidden", [True, False])
def test_the_mac_window_waits_in_the_dock(monkeypatch, hidden):
    windows = []
    webview = SimpleNamespace(
        create_window=lambda *_, **options: windows.append(options), start=lambda **_: None
    )
    monkeypatch.setitem(sys.modules, "webview", webview)
    MacWindow().run(lambda: "http://127.0.0.1/", False, hidden)
    assert windows[0]["minimized"] is hidden


def test_the_start_from_source_passes_options_on(monkeypatch):
    started = []
    monkeypatch.setattr(
        background.subprocess, "Popen", lambda command, **_: started.append(command)
    )
    monkeypatch.setattr(sys, "argv", ["background", "--hidden"])
    monkeypatch.delitem(sys.modules, "openfall.background")
    runpy.run_module("openfall.background", run_name="__main__")
    assert started[0][1:] == ["-P", "-m", "openfall", "--hidden"]


def test_starts_from_a_folder_with_misleading_files(monkeypatch, tmp_path):
    """The system chooses the folder. In C:\\Windows, Python took "System" for a module."""
    monkeypatch.setattr(Place, "find", lambda: Place("source", tmp_path))
    program, *options = autostart.command()
    (tmp_path / "json.py").write_text("raise SystemExit(5)")
    (tmp_path / "openfall.py").write_text("raise SystemExit(6)")
    options = ["--version" if part == "--hidden" else part for part in options]
    options = ["openfall" if part == "openfall.background" else part for part in options]
    done = subprocess.run([sys.executable, *options], cwd=tmp_path, capture_output=True)
    assert done.returncode == 0 and done.stdout.decode().strip() == __version__

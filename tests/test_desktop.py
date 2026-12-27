"""Run the tools against the real desktop, using only temporary items."""

import asyncio
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from openfall.core.permissions import PermissionGate, Risk
from openfall.core.registry import ToolError, ToolRegistry
from openfall.desktop import base, desktop

HERE = Path(__file__).parent
WINDOWS, LINUX = sys.platform == "win32", sys.platform.startswith("linux")
# Set in the automatic builds, so that a desktop that is not reachable is a failure.
NEEDS_SCREEN = bool(os.environ.get("OPENFALL_NEEDS_SCREEN"))


@pytest.fixture(scope="module")
def registry():
    desktop.prepare()
    result = ToolRegistry()
    result.load_package("openfall.tools")
    yield result
    result.close()


def call(registry, name, **arguments):
    result = asyncio.run(registry.run(name, arguments, PermissionGate()))
    assert result.ok, result.content
    return result.content


def wait_for_window(registry, title, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        for row in call(registry, "list_windows").splitlines():
            if f'"{title}"' in row:
                return int(row.split()[0])
        time.sleep(0.2)
    pytest.fail(f"The window {title} did not open")


@pytest.fixture
def sample(registry, screen):
    title = f"Sample {uuid.uuid4().hex[:8]}"
    if WINDOWS:
        command = ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
                   "-File", str(HERE / "sample_window.ps1"), title]
        options = {"creationflags": subprocess.CREATE_NO_WINDOW}
    elif LINUX:
        command = ["/usr/bin/python3", str(HERE / "sample_window.py"), title]
        options = {"env": {**os.environ, "GDK_BACKEND": "x11"}}
        try:
            desktop.windows()
        except ToolError as exc:
            if NEEDS_SCREEN:
                raise
            pytest.skip(str(exc))
        check = [command[0], "-c", "import gi; gi.require_version('Gtk', '3.0')"]
        if subprocess.run(check, stderr=subprocess.DEVNULL).returncode:
            assert not NEEDS_SCREEN
            pytest.skip("GTK 3 for Python is not installed")
    else:
        pytest.skip("There is a separate test for macOS")
    process = subprocess.Popen(command, **options)
    try:
        yield wait_for_window(registry, title), process
    finally:
        process.kill()
        process.wait()


def element(registry, window, search):
    text = call(registry, "inspect_window", window=window, search=search)
    found = re.match(r'(\d+) [\w ]+ "(.*?)".* -?\d+,-?\d+', text)
    assert found, f"{search} was not found: {text}"
    return int(found[1]), found[2]


def test_controls_a_real_window(registry, sample):
    window, process = sample
    box = element(registry, window, "SampleBox")[0]
    call(registry, "set_element_text", element=box, text="Hello ")
    if LINUX:
        call(registry, "focus_window", window=window)
        x, y = center(registry, window, "SampleBox")
        call(registry, "click_screen", x=x, y=y, target="SampleBox")
        box = element(registry, window, "SampleBox")[0]
    call(registry, "press_keys", keys="end", window=window)
    call(registry, "type_text", window=window, text="നമസ്കാരം")
    time.sleep(0.5)
    assert call(registry, "read_element", element=box) == "Hello നമസ്കാരം"

    button = element(registry, window, "SampleButton" if WINDOWS else "Apply")[0]
    call(registry, "click_element", element=button)
    time.sleep(0.5)
    assert element(registry, window, "SampleButton" if WINDOWS else "Appl")[1] == "Applied"

    call(registry, "close_window", window=window)
    process.wait(5)


def center(registry, window, search):
    text = call(registry, "inspect_window", window=window, search=search)
    return tuple(map(int, re.search(r"(-?\d+),(-?\d+)", text).groups()))


def test_arranges_a_real_window(registry, sample):
    window, _ = sample
    call(registry, "move_window", window=window, x=120, y=130, width=500, height=300)
    time.sleep(0.5)
    left, top, right, bottom = desktop.window(window).box
    # Window managers may count the frame differently.
    assert abs(left - 120) < 40 and abs(top - 130) < 60
    assert abs(right - left - 500) < 40 and abs(bottom - top - 300) < 60
    x, y = desktop.window(window).box.center
    call(registry, "focus_window", window=window)
    assert desktop.window_at(x, y).id == window
    call(registry, "set_window_state", window=window, state="minimize")
    time.sleep(0.7)
    assert desktop.window(window).minimized
    call(registry, "focus_window", window=window)
    assert desktop.front().id == window and not desktop.window(window).minimized


@pytest.mark.skipif(sys.platform != "darwin", reason="Only for macOS")
def test_controls_a_mac_window(registry, screen, tmp_path):
    import ApplicationServices

    if not ApplicationServices.AXIsProcessTrusted():
        pytest.skip("macOS has not allowed this program to control others")
    file = tmp_path / f"sample-{uuid.uuid4().hex[:8]}.txt"
    file.write_text("Hello ")
    call(registry, "open_target", target=str(file))
    try:
        window = wait_for_window(registry, file.name, 30)
        call(registry, "press_keys", keys="cmd+down", window=window)
        call(registry, "type_text", window=window, text="നമസ്കാരം")
        time.sleep(1)
        text = call(registry, "inspect_window", window=window, search="TextArea")
        area = int(text.split()[0])
        assert call(registry, "read_element", element=area) == "Hello നമസ്കാരം"
        call(registry, "set_element_text", element=area, text="replaced")
        assert call(registry, "read_element", element=area) == "replaced"
        call(registry, "move_window", window=window, x=100, y=100, width=600, height=400)
        assert abs(desktop.window(window).box.left - 100) < 20
    finally:
        subprocess.run(["pkill", "-9", "-x", "TextEdit"], check=False)


def test_mouse(registry, screen):
    before = desktop.cursor()
    desktop_or_skip(lambda: desktop._place(*before))
    try:
        desktop._place(200, 210)
        time.sleep(0.1)
        assert desktop.cursor() == (200, 210)
    finally:
        desktop._place(*before)


def test_the_assistant_waits_for_the_users_mouse(monkeypatch):
    places = iter([(0, 0), (5, 5), (9, 9)])
    last = [(0, 0)]

    def cursor():
        last[0] = next(places, last[0])
        return last[0]

    monkeypatch.setattr(desktop, "cursor", cursor)
    monkeypatch.setattr(base, "USER_PAUSE", 0.3)
    started = time.monotonic()
    desktop.wait_for_user()
    assert time.monotonic() - started >= 0.3
    started = time.monotonic()
    desktop.wait_for_user()  # The mouse rests now
    assert time.monotonic() - started < 0.2


def test_clipboard(registry):
    before = desktop_or_skip(desktop.read_clipboard)
    try:
        call(registry, "write_clipboard", text="copied നമസ്കാരം")
        assert desktop.read_clipboard() == "copied നമസ്കാരം"
        long = "അ1 " * 200_000
        desktop.write_clipboard(long)
        assert desktop.read_clipboard() == long
    finally:
        desktop.write_clipboard(before)


@pytest.mark.skipif(not WINDOWS, reason="Only Windows locks the clipboard")
def test_waits_for_a_clipboard_in_use(monkeypatch):
    import pywintypes

    from openfall.desktop import windows

    class Clipboard:
        text, busy, is_open = "", 3, False

        def OpenClipboard(self):
            if self.busy:
                self.busy -= 1
                raise pywintypes.error(5, "OpenClipboard", "Access is denied.")
            self.is_open = True

        def CloseClipboard(self):
            self.is_open = False

        def EmptyClipboard(self):
            assert self.is_open

        def SetClipboardData(self, _, text):
            self.text = text

    clipboard = Clipboard()
    monkeypatch.setattr(windows, "win32clipboard", clipboard)
    desktop.write_clipboard("copied")
    assert clipboard.text == "copied" and not clipboard.is_open
    clipboard.busy = 10**6
    with pytest.raises(ToolError, match="Another program"):
        desktop.write_clipboard("again")


def desktop_or_skip(work):
    try:
        return work()
    except ToolError as exc:
        pytest.skip(str(exc))


def test_files(registry, tmp_path):
    file = tmp_path / "കുറിപ്പ്.txt"
    call(registry, "write_text_file", path=str(file), text="മലയാളം")
    assert call(registry, "read_text_file", path=str(file))["text"] == "മലയാളം"
    call(registry, "copy_item", source=str(file), destination=str(tmp_path / "b.txt"))
    call(
        registry, "move_item", source=str(tmp_path / "b.txt"),
        destination=str(tmp_path / "sub" / "c.txt"),
    )
    found = call(registry, "find_files", folder=str(tmp_path), name_contains="c.txt")
    assert len(found["results"]) == 1


def test_risky_actions_need_approval(registry, tmp_path):
    file = tmp_path / "keep.txt"
    file.write_text("keep", encoding="utf-8")
    home = Path.home()
    startup = home / (".config/autostart/x" if not WINDOWS else "Startup/x.bat")
    for name, arguments in (
        ("delete_item", {"path": str(file)}),
        ("write_text_file", {"path": str(file), "text": "replaced"}),
        ("write_text_file", {"path": str(startup), "text": "runs at login"}),
        ("write_text_file", {"path": str(home / ".ssh" / "new"), "text": "x"}),
        ("read_text_file", {"path": str(home / ".claude" / ".credentials.json")}),
        ("copy_item", {"source": str(home / ".ssh"), "destination": str(tmp_path)}),
        ("run_command", {"command": "exit"}),
        ("open_target", {"target": str(tmp_path / "setup.exe")}),
        ("open_target", {"target": "/Applications/Some.app"}),
        ("press_keys", {"keys": "shift+delete"}),
        ("click_screen", {"x": 0, "y": 0, "target": "Delete all"}),
    ):
        assert registry.get(name).risk_for({"window": 0, **arguments}) == Risk.SENSITIVE
    denied = asyncio.run(
        registry.run("delete_item", {"path": str(file)}, PermissionGate())
    )
    assert not denied.ok
    assert file.read_text(encoding="utf-8") == "keep"


def test_commands_and_system_state(registry):
    gate = PermissionGate(mode="allow_all")
    done = asyncio.run(registry.run("run_command", {"command": "echo hello"}, gate))
    assert done.content == {"exit_code": 0, "output": "hello\n", "errors": ""}
    assert call(registry, "system_info")["memory_total_gb"] > 0
    assert call(registry, "list_processes")
    assert Path(call(registry, "user_folders")["Desktop"]).is_absolute()
    for work in (desktop.apps, desktop.services, desktop.volume):
        try:
            work()
        except ToolError as exc:  # Build machines have no speakers
            assert LINUX or work == desktop.volume, exc

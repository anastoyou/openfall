"""Linux, through X11 for windows and input, and AT-SPI for the controls inside them.

Wayland keeps apps from seeing or controlling each other. There, only apps that share their
controls through AT-SPI can be operated, and the other desktop tools say why they cannot.
"""

from __future__ import annotations

import configparser
import os
import shlex
import shutil
import subprocess
import zlib
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import psutil

from ..core.config import child_environment
from ..core.registry import ToolError
from .base import Box, Control, Desktop, Window

WAYLAND = (
    "This desktop uses Wayland, which does not let apps see or control other windows. "
    "inspect_window, click_element and set_element_text still work, and so do commands, "
    "files and the browser_ tools. For full control, choose an X11 (Xorg) session at login."
)
WAYLAND_CLIPBOARD = "On Wayland the clipboard needs the package wl-clipboard. Install it."
XDG_NAMES = {
    "Desktop": "DESKTOP", "Documents": "DOCUMENTS", "Downloads": "DOWNLOAD",
    "Pictures": "PICTURES", "Music": "MUSIC", "Videos": "VIDEOS",
}
ACCESSIBLE = "org.a11y.atspi.Accessible"
COMPONENT = "org.a11y.atspi.Component"
ENABLED, SENSITIVE = 1 << 8, 1 << 24


def is_wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) and (
        os.environ.get("XDG_SESSION_TYPE") != "x11"
    )


def _trashes(path: Path) -> Iterator[tuple[Path, Path]]:
    """The folders that can be the trash of a file, and what paths in them start from."""
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    yield data / "Trash", data
    for parent in path.parents:  # Other drives have their own
        yield parent / f".Trash-{os.getuid()}", parent
        yield parent / ".Trash" / str(os.getuid()), parent


class _Accessibility:
    """AT-SPI, the accessibility service of Linux desktops, over D-Bus."""

    def __init__(self) -> None:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        self._address, self._new_call = DBusAddress, new_method_call
        try:
            session = open_dbus_connection(bus="SESSION")
            bus = DBusAddress("/org/a11y/bus", "org.a11y.Bus", "org.a11y.Bus")
            address = session.send_and_get_reply(
                new_method_call(bus, "GetAddress"), timeout=5
            ).body[0]
            self._connection = open_dbus_connection(bus=address)
            session.close()
        except (OSError, KeyError, ValueError, TimeoutError, IndexError) as exc:
            raise ToolError(
                "The accessibility service (AT-SPI) is not running, so controls cannot "
                "be listed. Use look_at_screen, or install at-spi2-core."
            ) from exc

    def call(
        self, item: tuple[str, str], interface: str, method: str, signature: str = "",
        *body: Any,
    ) -> tuple[Any, ...]:
        address = self._address(item[1], item[0], interface)
        message = self._new_call(address, method, signature or None, body)
        reply = self._connection.send_and_get_reply(message, timeout=2)
        if reply.header.message_type.name == "error":
            raise ToolError(f"The app refused: {reply.body[0] if reply.body else method}")
        return reply.body

    def name(self, item: tuple[str, str]) -> str:
        properties = "org.freedesktop.DBus.Properties"
        return str(self.call(item, properties, "Get", "ss", ACCESSIBLE, "Name")[0][1])

    def children(self, item: tuple[str, str]) -> list[tuple[str, str]]:
        return [tuple(child) for child in self.call(item, ACCESSIBLE, "GetChildren")[0]]

    def box(self, item: tuple[str, str]) -> Box:
        left, top, width, height = self.call(item, COMPONENT, "GetExtents", "u", 0)[0]
        return Box(left, top, left + width, top + height)

    def process(self, item: tuple[str, str]) -> int:
        bus = ("org.freedesktop.DBus", "/org/freedesktop/DBus")
        return self.call(bus, bus[0], "GetConnectionUnixProcessID", "s", item[0])[0]

    def frames(self) -> list[tuple[tuple[str, str], str, str, int]]:
        """Every top window: its element, title, app and process."""
        root = ("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
        result = []
        for app in self.children(root):
            try:
                name, process = self.name(app), self.process(app)
                for frame in self.children(app):
                    result.append((frame, self.name(frame), name, process))
            except (ToolError, TimeoutError):
                continue  # An app that does not answer
        return result

    def describe(self, item: tuple[str, str]) -> Control:
        kind = str(self.call(item, ACCESSIBLE, "GetRoleName")[0])
        states = self.call(item, ACCESSIBLE, "GetState")[0]
        try:
            box = self.box(item)
        except (ToolError, TimeoutError):
            box = Box(0, 0, 0, 0)
        bits = states[0] | (states[1] << 32 if len(states) > 1 else 0)
        return Control(
            kind=kind,
            name=self.name(item),
            identifier="",
            box=box,
            enabled=bool(bits & (ENABLED | SENSITIVE)),
            handle=item,
        )


class LinuxDesktop(Desktop):
    name = "Linux"
    shell_name = "bash"
    protected = (
        "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/boot", "/opt", "/var",
        str(Path.home() / ".config" / "autostart"),
        str(Path.home() / ".config" / "systemd"),
    )
    terminals = frozenset(
        {
            "gnome-terminal", "gnome-terminal-server", "org.gnome.ptyxis", "ptyxis",
            "konsole", "org.kde.konsole", "xterm", "uxterm", "xfce4-terminal", "kitty",
            "alacritty", "tilix", "terminator", "com.mitchellh.ghostty",
            "org.wezfurlong.wezterm", "x-terminal-emulator",
        }
    )
    settings_pages = {
        "home": "", "display": "display", "sound": "sound", "wifi": "wifi",
        "bluetooth": "bluetooth", "network": "network", "apps": "applications",
        "battery": "power", "language": "region", "privacy": "privacy",
        "notifications": "notifications", "personalization": "background",
        "microphone": "sound", "accounts": "user-accounts",
    }

    def __init__(self) -> None:
        super().__init__()
        if is_wayland():
            self.limits = WAYLAND
        self._x11: Any = None
        self._copied: Any = None
        self._access: _Accessibility | None = None
        self._frames: dict[int, tuple[str, str]] = {}  # Only used on Wayland

    # Apps, files and commands

    def _in_trash(self, path: Path, since: float) -> Path | None:
        found: list[tuple[float, Path]] = []
        for trash, start in _trashes(path):
            for note in (trash / "info").glob("*.trashinfo"):
                try:
                    when = note.stat().st_mtime
                    if when < since:
                        continue
                    lines = note.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                name = next((line[5:] for line in lines if line.startswith("Path=")), "")
                item = trash / "files" / note.name.removesuffix(".trashinfo")
                if start / unquote(name) == path and os.path.lexists(item):
                    found.append((when, item))
        return max(found)[1] if found else None

    def trash_note(self, place: Path) -> Path | None:
        return place.parent.parent / "info" / (place.name + ".trashinfo")

    def apps(self) -> dict[str, str]:
        roots = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
        folders = [
            *(Path(root) / "applications" for root in roots.split(":") if root),
            Path("/var/lib/flatpak/exports/share/applications"),
            Path("/var/lib/snapd/desktop/applications"),
            Path.home() / ".local/share/flatpak/exports/share/applications",
            Path.home() / ".local/share/applications",  # The user's own come last
        ]
        result = {}
        for path in (path for folder in folders for path in folder.glob("*.desktop")):
            entry = self._entry(path)
            hidden = entry.get("NoDisplay", "").lower() == "true"
            if entry.get("Name") and entry.get("Exec") and not hidden:
                result[entry["Name"]] = str(path)
        return result

    @staticmethod
    def _entry(path: Path) -> dict[str, str]:
        parser = configparser.RawConfigParser(strict=False)
        parser.optionxform = str
        try:
            parser.read(path, encoding="utf-8")
            return dict(parser["Desktop Entry"])
        except (configparser.Error, KeyError, OSError, UnicodeDecodeError):
            return {}

    def launch(self, app: str) -> None:
        entry = self._entry(Path(app))
        # Codes such as %U stand for files, and none are given.
        command = [
            part.replace("%%", "%")
            for part in shlex.split(entry.get("Exec", ""))
            if not (len(part) == 2 and part[0] == "%" and part != "%%")
        ]
        if not command:
            raise ToolError("That app has no command to start it.")
        if entry.get("Terminal", "").lower() == "true":
            command = ["x-terminal-emulator", "-e", *command]
        self._start(command)

    @staticmethod
    def _start(command: list[str]) -> None:
        try:
            subprocess.Popen(
                command, env=child_environment(), start_new_session=True,
                cwd=Path.home(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            raise ToolError(f"Could not start {command[0]}: {exc.strerror}") from exc

    def open(self, target: str) -> None:
        if not shutil.which("xdg-open"):
            raise ToolError("This needs the program xdg-open, from xdg-utils.")
        self._start(["xdg-open", target])

    def folders(self) -> dict[str, str]:
        result = super().folders()
        if shutil.which("xdg-user-dir"):
            for name, code in XDG_NAMES.items():
                result[name] = self.program("xdg-user-dir", code).strip() or result[name]
        return result

    def shell_command(self, command: str) -> list[str]:
        return ["bash", "-c", command]

    # Windows

    @property
    def _x(self) -> Any:
        if is_wayland():
            raise ToolError(WAYLAND)
        if self._x11 is None:
            from .x11 import X11

            self._x11 = X11()
        return self._x11

    @property
    def _a11y(self) -> _Accessibility:
        if self._access is None:
            self._access = _Accessibility()
        return self._access

    def windows(self) -> list[Window]:
        if not is_wayland():
            return self._x.windows()
        self._frames = {}
        result = []
        for frame, title, app, process in self._a11y.frames():
            number = zlib.crc32("".join(frame).encode())
            self._frames[number] = frame
            result.append(Window(number, title, app, self._a11y.box(frame), process))
        return result

    def runs_commands(self, window: Window) -> bool:
        if super().runs_commands(window):
            return True
        try:
            return psutil.Process(window.process).name().casefold() in self.terminals
        except (psutil.Error, ValueError):
            return False

    def bring_to_front(self, window: Window) -> None:
        # 2 marks a request on behalf of the user, which window managers follow.
        self._x.ask(window, "_NET_ACTIVE_WINDOW", 2)

    def set_state(self, window: Window, state: str) -> None:
        if state == "minimize":
            self._x.ask(window, "WM_CHANGE_STATE", 3)
            return
        wide = self._x.atom("_NET_WM_STATE_MAXIMIZED_HORZ")
        high = self._x.atom("_NET_WM_STATE_MAXIMIZED_VERT")
        if state == "restore" and window.minimized:
            self.bring_to_front(window)
            return
        self._x.ask(window, "_NET_WM_STATE", int(state == "maximize"), wide, high, 2)

    def move(self, window: Window, x: int, y: int, width: int, height: int) -> None:
        self.set_state(window, "restore")
        self._x.move(window, x, y, width, height)

    def close(self, window: Window) -> None:
        self._x.ask(window, "_NET_CLOSE_WINDOW", 0, 2)

    # Controls inside windows

    def _frame(self, window: Window) -> tuple[str, str]:
        if window.id in self._frames:
            return self._frames[window.id]
        frames = [found for found in self._a11y.frames() if found[3] == window.process]
        exact = [found for found in frames if found[1] == window.title]
        if not (exact or frames):
            raise ToolError(
                "This app does not share its controls. Use look_at_screen and "
                "click_screenshot instead."
            )
        return (exact or frames)[0][0]

    def controls(self, window: Window) -> Iterator[Control]:
        queue = deque([self._frame(window)])
        while queue:
            item = queue.popleft()
            try:
                control = self._a11y.describe(item)
                queue.extend(self._a11y.children(item))
            except (ToolError, TimeoutError):
                continue  # Controls can disappear while the window is being read
            yield control

    def activate(self, control: Control) -> bool:
        try:
            action = "org.a11y.atspi.Action"
            return bool(self._a11y.call(control.handle, action, "DoAction", "i", 0)[0])
        except (ToolError, TimeoutError):
            return False

    def set_text(self, control: Control, text: str) -> None:
        editable = "org.a11y.atspi.EditableText"
        try:
            done = self._a11y.call(
                control.handle, editable, "SetTextContents", "s", text
            )[0]
        except (ToolError, TimeoutError):
            done = False
        if not done:
            raise ToolError(
                "This control does not accept text directly. Click it, then use "
                "type_text."
            )

    def read_text(self, control: Control) -> str:
        try:
            text = "org.a11y.atspi.Text"
            return self._a11y.call(control.handle, text, "GetText", "ii", 0, -1)[0]
        except (ToolError, TimeoutError):
            return control.name

    # Mouse and keyboard

    def cursor(self) -> tuple[int, int]:
        return self._x.cursor()

    def _place(self, x: int, y: int, dragging: bool = False) -> None:
        self._x.place(x, y)

    def _button(self, name: str, down: bool, clicks: int = 1) -> None:
        self._x.button(name, down)

    def _wheel(self, notches: int) -> None:
        self._x.wheel(notches)

    def _press(self, names: list[str]) -> None:
        self._x.press(names)

    def _type(self, text: str) -> None:
        self._x.type(text)

    # Sound, display and power

    def volume(self) -> tuple[int, bool]:
        if shutil.which("wpctl"):
            words = self.program("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@").split()
            return round(float(words[1]) * 100), "[MUTED]" in words
        level = self.program("pactl", "get-sink-volume", "@DEFAULT_SINK@")
        muted = self.program("pactl", "get-sink-mute", "@DEFAULT_SINK@")
        percent = next(word for word in level.split() if word.endswith("%"))
        return int(percent[:-1]), "yes" in muted

    def set_volume(self, percent: int, muted: bool) -> None:
        if shutil.which("wpctl"):
            sink = "@DEFAULT_AUDIO_SINK@"
            self.program("wpctl", "set-volume", sink, f"{percent}%")
            self.program("wpctl", "set-mute", sink, str(int(muted)))
            return
        self.program("pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{percent}%")
        self.program("pactl", "set-sink-mute", "@DEFAULT_SINK@", str(int(muted)))

    def set_brightness(self, percent: int) -> None:
        self.program("brightnessctl", "set", f"{max(percent, 1)}%")

    def set_theme(self, theme: str) -> None:
        self.program(
            "gsettings", "set", "org.gnome.desktop.interface", "color-scheme",
            "prefer-dark" if theme == "dark" else "default",
        )

    def open_settings(self, page: str) -> None:
        panel = self.settings_pages[page]
        if shutil.which("gnome-control-center"):
            self._start(["gnome-control-center", *([panel] if panel else [])])
        elif shutil.which("systemsettings"):
            self._start(["systemsettings"])
        else:
            raise ToolError("No settings app was found.")

    @property
    def _clipboard(self) -> Any:
        if self._copied is None:
            from .x11 import Clipboard

            self._copied = Clipboard()
        return self._copied

    def read_clipboard(self) -> str:
        if not is_wayland():
            return self._clipboard.read()
        if not shutil.which("wl-paste"):
            raise ToolError(WAYLAND_CLIPBOARD)
        try:
            return self.program("wl-paste", "--no-newline", "--type", "text")
        except ToolError:
            return ""  # Empty, or something other than text

    def write_clipboard(self, text: str) -> None:
        if not is_wayland():
            self._clipboard.write(text)
            return
        if not shutil.which("wl-copy"):
            raise ToolError(WAYLAND_CLIPBOARD)
        # The program stays running to hold the text, so its output is not waited for.
        subprocess.run(
            ["wl-copy"], input=text.encode("utf-8"), check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
            env=child_environment(),
        )

    def services(self) -> list[dict[str, str]]:
        lines = self.program(
            "systemctl", "list-units", "--type=service", "--all", "--plain",
            "--no-legend", "--no-pager",
        ).splitlines()
        rows = [line.split(None, 4) for line in lines]
        return [
            {
                "name": row[0].removesuffix(".service"),
                "title": row[4],
                "state": "running" if row[3] == "running" else "not running",
            }
            for row in rows
            if len(row) == 5
        ]

    def power(self, action: str) -> str:
        if action == "lock":
            self.program("loginctl", "lock-session")
        else:
            words = {"sleep": "suspend", "restart": "reboot", "shut_down": "poweroff"}
            self.program("systemctl", words[action])
        return "Done"

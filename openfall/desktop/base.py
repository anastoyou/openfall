"""What every desktop can do. A system overrides the parts it supports."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from send2trash import send2trash

from ..core.config import child_environment, no_window
from ..core.registry import ToolError

log = logging.getLogger(__name__)

# Also the browser tab that shows OpenFall on Linux: "OpenFall - Google Chrome"
OWN_TITLE = re.compile(r"OpenFall( [-—–] .*)?")
MEDIA_KEYS = {
    "volumemute", "volumedown", "volumeup", "nexttrack", "previoustrack", "playpause",
    "printscreen",
}
USER_PAUSE = 1.2  # Seconds without mouse movement before the assistant goes on
MAX_USER_WAIT = 30
TRASH_TRIES = 15


class Box(NamedTuple):
    left: int
    top: int
    right: int
    bottom: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


@dataclass
class Window:
    id: int
    title: str
    app: str
    box: Box
    process: int = 0
    active: bool = False
    minimized: bool = False


@dataclass
class Control:
    """A button, field or text inside a window."""

    kind: str
    name: str
    identifier: str
    box: Box
    enabled: bool
    handle: Any


def split_keys(keys: str) -> list[str]:
    return [part.strip().lower() for part in keys.split("+") if part.strip()]


class Desktop:
    name = "this system"
    shell_name = "sh"
    main_key = "ctrl"
    limits = ""  # Told to the AI model
    protected: tuple[str, ...] = ()  # Folders where a change could break the system
    terminals: frozenset[str] = frozenset()  # Apps where typed text can run commands
    settings_pages: dict[str, str] = {}

    def __init__(self) -> None:
        # Moves the app's own small window away from a point. Set by the desktop app.
        self.step_aside: Callable[[int, int], None] = lambda x, y: None

    def prepare(self) -> None:
        """Called once, before any window opens."""

    def require_screen(self) -> None:
        """Refuse to take a picture that the system would leave empty."""
        if self.limits:
            raise ToolError(self.limits)

    def _missing(self, what: str) -> ToolError:
        return ToolError(f"{what} is not available on {self.name}.")

    # Apps, files and commands

    def apps(self) -> dict[str, str]:
        """Names of the installed apps, with what launch() needs."""
        raise self._missing("The list of apps")

    def launch(self, app: str) -> None:
        raise self._missing("Starting apps")

    def open(self, target: str) -> None:
        """Open an address, file or folder in its default app."""
        raise self._missing("Opening files")

    def reveal(self, path: Path) -> None:
        """Show a file in the file manager, without opening the file itself."""
        self.open(str(path.parent))

    def trash(self, path: Path) -> Path | None:
        """Move to the trash. Returns where it is there, or None when that is unknown."""
        started = time.time() - 3  # Some file systems count in steps of two seconds
        send2trash(str(path))
        for _ in range(TRASH_TRIES):  # A virus scanner may still hold what is new there
            place = self._in_trash(path, started)
            if place:
                return place
            time.sleep(0.1)
        return None

    def _in_trash(self, path: Path, since: float) -> Path | None:
        return None

    def trash_note(self, place: Path) -> Path | None:
        """The file in which the trash keeps where an item came from."""
        return None

    def forget_trashed(self, place: Path) -> None:
        """After an item was put back, the trash must not list it any more."""
        note = self.trash_note(place)
        for left in reversed(range(TRASH_TRIES)):
            try:
                if note:
                    note.unlink(missing_ok=True)
                return
            except OSError:
                if not left:
                    log.warning("The trash still lists something that was put back")
                time.sleep(0.1)

    def folders(self) -> dict[str, str]:
        home = Path.home()
        names = ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")
        return {"Home": str(home), **{name: str(home / name) for name in names}}

    def shell_command(self, command: str) -> list[str]:
        return ["/bin/sh", "-c", command]

    def run(self, command: str, timeout: float) -> dict[str, Any]:
        try:
            done = subprocess.run(
                self.shell_command(command),
                capture_output=True,
                stdin=subprocess.DEVNULL,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=child_environment(),
                cwd=Path.home(),
                **no_window(),
            )
        except subprocess.TimeoutExpired as exc:
            raise ToolError(
                f"The command was stopped after {timeout:g} seconds."
            ) from exc
        return {
            "exit_code": done.returncode,
            "output": done.stdout[-10_000:],
            "errors": done.stderr[-4_000:],
        }

    def program(self, *command: str, text: str | None = None) -> str:
        """Run a system program and return its output, or explain what went wrong."""
        try:
            done = subprocess.run(
                command, input=text, capture_output=True, encoding="utf-8",
                errors="replace", timeout=20, env=child_environment(), **no_window(),
            )
        except FileNotFoundError as exc:
            raise ToolError(f"This needs the program {command[0]}. Install it.") from exc
        except subprocess.TimeoutExpired as exc:
            raise ToolError(f"{command[0]} did not answer.") from exc
        if done.returncode:
            details = (done.stderr or done.stdout).strip()[:500]
            raise ToolError(f"{command[0]} failed: {details}")
        return done.stdout

    # Windows

    def windows(self) -> list[Window]:
        """Open windows from front to back."""
        raise self._missing("The list of windows")

    def window(self, identifier: int) -> Window:
        for window in self.windows():
            if window.id == identifier:
                return window
        raise ToolError(f"Window {identifier} no longer exists. Call list_windows again.")

    def front(self) -> Window | None:
        return next((window for window in self.windows() if window.active), None)

    def window_at(self, x: int, y: int) -> Window | None:
        for window in self.windows():
            if not window.minimized and window.box.contains(x, y):
                return window
        return None

    def bring_to_front(self, window: Window) -> None:
        raise self._missing("Changing the active window")

    def set_state(self, window: Window, state: str) -> None:
        raise self._missing("Changing windows")

    def move(self, window: Window, x: int, y: int, width: int, height: int) -> None:
        raise self._missing("Moving windows")

    def close(self, window: Window) -> None:
        raise self._missing("Closing windows")

    def is_own(self, window: Window) -> bool:
        """The assistant must not operate its own settings or approval buttons."""
        return window.process == os.getpid() or bool(OWN_TITLE.fullmatch(window.title))

    def other_window(self, identifier: int) -> Window:
        return self.require_other(self.window(identifier))

    def require_other(self, window: Window) -> Window:
        if self.is_own(window):
            raise ToolError(
                "That is the assistant's own window, which it may not operate. If it is "
                "in the way, minimize it with set_window_state."
            )
        return window

    def runs_commands(self, window: Window) -> bool:
        """True when text typed into this window could run as a command."""
        return window.app.casefold() in self.terminals

    def focus(self, identifier: int) -> Window:
        """Bring a window to the front and confirm that it is there."""
        window = self.other_window(identifier)
        for _ in range(8):
            front = self.front()
            if front and front.id == identifier:
                return front
            self.bring_to_front(window)
            time.sleep(0.15)
        raise ToolError(
            "That window did not come to the front. It may have a dialog open, or run "
            "with higher rights than OpenFall."
        )

    # Controls inside windows

    def controls(self, window: Window) -> Iterator[Control]:
        raise self._missing("Reading the controls of a window")

    def activate(self, control: Control) -> bool:
        """Press a control without the mouse. False when it has to be clicked."""
        return False

    def set_text(self, control: Control, text: str) -> None:
        raise self._missing("Setting the text of a control")

    def read_text(self, control: Control) -> str:
        return control.name

    # Mouse and keyboard. These parts differ between systems:

    def cursor(self) -> tuple[int, int]:
        raise self._missing("The mouse")

    def _place(self, x: int, y: int, dragging: bool = False) -> None:
        raise self._missing("The mouse")

    def _button(self, name: str, down: bool, clicks: int = 1) -> None:
        raise self._missing("The mouse")

    def _wheel(self, notches: int) -> None:
        raise self._missing("The mouse")

    def _press(self, names: list[str]) -> None:
        raise self._missing("The keyboard")

    def _type(self, text: str) -> None:
        raise self._missing("The keyboard")

    # And these are the same everywhere:

    def wait_for_user(self) -> None:
        """Hold back while the user moves the mouse, so both do not fight over it."""
        here = self.cursor()
        time.sleep(0.05)
        if self.cursor() == here:
            return
        started = quiet_since = time.monotonic()
        while time.monotonic() - quiet_since < USER_PAUSE:
            time.sleep(0.05)
            now = self.cursor()
            if now != here:
                here, quiet_since = now, time.monotonic()
            if time.monotonic() - started > MAX_USER_WAIT:
                raise ToolError("The user is using the mouse. Try again a little later.")

    def require_other_at(self, x: int, y: int) -> None:
        self.step_aside(x, y)
        window = self.window_at(x, y)
        if window:
            self.require_other(window)

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        self.step_aside(x, y)
        self._place(x, y)
        time.sleep(0.05)
        for count in range(1, clicks + 1):
            self._button(button, True, count)
            self._button(button, False, count)
            time.sleep(0.05)

    def point(self, x: int, y: int) -> None:
        """Move the pointer without clicking."""
        self._place(x, y)

    def drag(self, start: tuple[int, int], end: tuple[int, int]) -> None:
        self._place(*start)
        time.sleep(0.05)
        self._button("left", True)
        try:
            for step in range(1, 21):
                x, y = (a + (b - a) * step // 20 for a, b in zip(start, end, strict=True))
                self._place(x, y, dragging=True)
                time.sleep(0.015)
        finally:
            self._button("left", False)

    def scroll(self, x: int, y: int, notches: int) -> None:
        """A positive number scrolls up."""
        self.step_aside(x, y)
        self._place(x, y)
        for _ in range(abs(notches)):
            self._wheel(1 if notches > 0 else -1)
            time.sleep(0.01)

    def press(self, keys: str) -> None:
        names = split_keys(keys)
        if not names:
            raise ToolError("No keys were given.")
        self._press(names)

    def type_text(self, text: str) -> None:
        self._type(text.replace("\r\n", "\n"))

    def is_system_shortcut(self, names: list[str]) -> bool:
        """Shortcuts the system handles itself, whichever window is in front."""
        return names == ["alt", "tab"] or set(names) <= MEDIA_KEYS

    # Sound, display and power

    def volume(self) -> tuple[int, bool]:
        """Percent, and whether it is muted."""
        raise self._missing("The volume")

    def set_volume(self, percent: int, muted: bool) -> None:
        raise self._missing("The volume")

    def set_brightness(self, percent: int) -> None:
        raise self._missing("Changing the brightness")

    def set_theme(self, theme: str) -> None:
        raise self._missing("Changing the theme")

    def open_settings(self, page: str) -> None:
        raise self._missing("Opening the settings")

    def read_clipboard(self) -> str:
        raise self._missing("The clipboard")

    def write_clipboard(self, text: str) -> None:
        raise self._missing("The clipboard")

    def services(self) -> list[dict[str, str]]:
        raise self._missing("The list of services")

    def power(self, action: str) -> str:
        raise self._missing("Changing the power state")

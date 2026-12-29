"""macOS, through the Accessibility API and Quartz events.

The user has to allow OpenFall once, in System Settings > Privacy & Security, under
Accessibility (control) and Screen Recording (screenshots).
"""

from __future__ import annotations

import subprocess
import time
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import ApplicationServices as AX
import Quartz
from AppKit import NSRunningApplication

from ..core.config import child_environment
from ..core.registry import ToolError
from .base import Box, Control, Desktop, Window

APP_FOLDERS = (
    "/Applications", "/Applications/Utilities", "/System/Applications",
    "/System/Applications/Utilities", str(Path.home() / "Applications"),
)
SETTINGS = "x-apple.systempreferences:com.apple."
# Virtual key codes. They name positions on the keyboard, not letters.
KEYS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
    "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "plus": 24, "9": 25, "7": 26,
    "-": 27, "minus": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33,
    "i": 34, "p": 35, "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41,
    "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49,
    "`": 50, "backspace": 51, "escape": 53, "esc": 53, "f5": 96, "f6": 97, "f7": 98,
    "f3": 99, "f8": 100, "f9": 101, "f11": 103, "f10": 109, "f12": 111, "home": 115,
    "pageup": 116, "delete": 117, "f4": 118, "end": 119, "f2": 120, "pagedown": 121,
    "f1": 122, "left": 123, "right": 124, "down": 125, "up": 126,
}
MODIFIERS = {
    "cmd": (55, Quartz.kCGEventFlagMaskCommand),
    "win": (55, Quartz.kCGEventFlagMaskCommand),
    "super": (55, Quartz.kCGEventFlagMaskCommand),
    "shift": (56, Quartz.kCGEventFlagMaskShift),
    "alt": (58, Quartz.kCGEventFlagMaskAlternate),
    "option": (58, Quartz.kCGEventFlagMaskAlternate),
    "ctrl": (59, Quartz.kCGEventFlagMaskControl),
}
MOUSE = {
    "left": (
        Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp,
        Quartz.kCGMouseButtonLeft,
    ),
    "right": (
        Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp,
        Quartz.kCGMouseButtonRight,
    ),
    "middle": (
        Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp,
        Quartz.kCGMouseButtonCenter,
    ),
}
NOT_ALLOWED = (
    "macOS has not allowed this yet. Ask the user to turn on OpenFall in System "
    "Settings > Privacy & Security > Accessibility, then start OpenFall again."
)
NO_PICTURES = (
    "macOS has not allowed pictures of the screen yet. Ask the user to turn on OpenFall "
    "in System Settings > Privacy & Security > Screen & System Audio Recording, then "
    "start OpenFall again."
)


def _get(element: Any, attribute: str) -> Any:
    error, value = AX.AXUIElementCopyAttributeValue(element, attribute, None)
    return value if error == 0 else None


def _box(element: Any) -> Box:
    position, size = _get(element, "AXPosition"), _get(element, "AXSize")
    if position is None or size is None:
        return Box(0, 0, 0, 0)
    _, point = AX.AXValueGetValue(position, AX.kAXValueCGPointType, None)
    _, area = AX.AXValueGetValue(size, AX.kAXValueCGSizeType, None)
    left, top = int(point.x), int(point.y)
    return Box(left, top, left + int(area.width), top + int(area.height))


def _require_access() -> None:
    if not AX.AXIsProcessTrusted():
        raise ToolError(NOT_ALLOWED)


class MacDesktop(Desktop):
    name = "macOS"
    shell_name = "zsh"
    main_key = "cmd"
    protected = (
        "/System", "/Library", "/Applications", "/usr", "/bin", "/sbin", "/etc",
        "/private/etc",
    )
    terminals = frozenset(
        {"terminal", "iterm2", "warp", "kitty", "alacritty", "wezterm", "ghostty"}
    )
    settings_pages = {
        "home": "", "display": SETTINGS + "Displays-Settings.extension",
        "sound": SETTINGS + "Sound-Settings.extension",
        "wifi": SETTINGS + "wifi-settings-extension",
        "bluetooth": SETTINGS + "BluetoothSettings",
        "network": SETTINGS + "Network-Settings.extension",
        "updates": SETTINGS + "Software-Update-Settings.extension",
        "battery": SETTINGS + "Battery-Settings.extension",
        "storage": SETTINGS + "settings.Storage",
        "language": SETTINGS + "Localization-Settings.extension",
        "privacy": SETTINGS + "settings.PrivacySecurity.extension",
        "accessibility": SETTINGS
        + "settings.PrivacySecurity.extension?Privacy_Accessibility",
        "notifications": SETTINGS + "Notifications-Settings.extension",
        "personalization": SETTINGS + "Appearance-Settings.extension",
        "microphone": SETTINGS + "settings.PrivacySecurity.extension?Privacy_Microphone",
        "accounts": SETTINGS + "Users-Groups-Settings.extension",
    }

    def __init__(self) -> None:
        super().__init__()
        self._elements: dict[int, Any] = {}  # Windows, by the numbers given to them
        self._next = 1

    def require_screen(self) -> None:
        if not Quartz.CGPreflightScreenCaptureAccess():
            Quartz.CGRequestScreenCaptureAccess()  # macOS asks the user, but only once
            raise ToolError(NO_PICTURES)

    # Apps, files and commands

    def apps(self) -> dict[str, str]:
        return {
            path.stem: str(path)
            for folder in APP_FOLDERS
            for path in Path(folder).glob("*.app")
        }

    def launch(self, app: str) -> None:
        self.program("open", "-a", app)

    def open(self, target: str) -> None:
        self.program("open", target)

    def reveal(self, path: Path) -> None:
        self.program("open", "-R", str(path))

    def trash(self, path: Path) -> Path | None:
        """As in send2trash, but this also tells where the item is in the Trash."""
        from Foundation import NSURL, NSFileManager

        manager = NSFileManager.defaultManager()
        done, place, error = manager.trashItemAtURL_resultingItemURL_error_(
            NSURL.fileURLWithPath_(str(path)), None, None
        )
        if not done:
            raise ToolError(str(error.localizedDescription()))
        return Path(place.path()) if place else None

    def folders(self) -> dict[str, str]:
        result = super().folders()
        result["Videos"] = str(Path.home() / "Movies")
        return result

    def shell_command(self, command: str) -> list[str]:
        return ["/bin/zsh", "-lc", command]

    # Windows

    def _number(self, element: Any) -> int:
        for number, known in self._elements.items():
            if known == element:
                return number
        number, self._next = self._next, self._next + 1
        self._elements[number] = element
        return number

    @staticmethod
    def _running() -> list[Any]:
        """Apps with windows, from front to back.

        NSWorkspace has a list too, but it only changes while the program shows a window
        of its own, which `openfall mcp` does not.
        """
        options = (
            Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements
        )
        rows = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or ()
        processes = dict.fromkeys(
            int(row[Quartz.kCGWindowOwnerPID]) for row in rows
            if row[Quartz.kCGWindowLayer] == 0
        )
        found = NSRunningApplication.runningApplicationWithProcessIdentifier_
        apps = [found(process) for process in processes]
        return [app for app in apps if app is not None and app.activationPolicy() == 0]

    def windows(self) -> list[Window]:
        _require_access()
        focus = _get(AX.AXUIElementCreateSystemWide(), "AXFocusedApplication")
        front_id = AX.AXUIElementGetPid(focus, None)[1] if focus is not None else 0
        running = self._running()
        running.sort(key=lambda app: app.processIdentifier() != front_id)
        result = []
        for app in running:
            process = app.processIdentifier()
            element = AX.AXUIElementCreateApplication(process)
            AX.AXUIElementSetMessagingTimeout(element, 2.0)
            focused = _get(element, "AXFocusedWindow") if process == front_id else None
            for window in _get(element, "AXWindows") or ():
                result.append(
                    Window(
                        id=self._number(window),
                        title=str(_get(window, "AXTitle") or app.localizedName() or ""),
                        app=str(app.localizedName() or ""),
                        box=_box(window),
                        process=process,
                        active=focused is not None and window == focused,
                        minimized=bool(_get(window, "AXMinimized")),
                    )
                )
        return result

    def window_at(self, x: int, y: int) -> Window | None:
        _require_access()
        everything = AX.AXUIElementCreateSystemWide()
        error, element = AX.AXUIElementCopyElementAtPosition(everything, x, y, None)
        if error or element is None:
            return None
        _, process = AX.AXUIElementGetPid(element, None)
        window = _get(element, "AXWindow") or element
        title = str(_get(window, "AXTitle") or "")
        return Window(0, title, "", _box(window), process)

    def _element(self, window: Window) -> Any:
        return self._elements[window.id]

    def bring_to_front(self, window: Window) -> None:
        element = self._element(window)
        if window.minimized:
            AX.AXUIElementSetAttributeValue(element, "AXMinimized", False)
        AX.AXUIElementPerformAction(element, "AXRaise")
        AX.AXUIElementSetAttributeValue(element, "AXMain", True)
        app = AX.AXUIElementCreateApplication(window.process)
        AX.AXUIElementSetAttributeValue(app, "AXFrontmost", True)
        time.sleep(0.2)

    def set_state(self, window: Window, state: str) -> None:
        element = self._element(window)
        if state == "maximize":
            # The zoom button, because full screen would hide every other app
            button = _get(element, "AXZoomButton")
            if button is None:
                raise ToolError("That window cannot be maximized.")
            AX.AXUIElementPerformAction(button, "AXPress")
            return
        AX.AXUIElementSetAttributeValue(element, "AXMinimized", state == "minimize")

    def move(self, window: Window, x: int, y: int, width: int, height: int) -> None:
        element = self._element(window)
        place = AX.AXValueCreate(AX.kAXValueCGPointType, Quartz.CGPointMake(x, y))
        size = AX.AXValueCreate(AX.kAXValueCGSizeType, Quartz.CGSizeMake(width, height))
        AX.AXUIElementSetAttributeValue(element, "AXPosition", place)
        if AX.AXUIElementSetAttributeValue(element, "AXSize", size):
            raise ToolError("That window cannot be resized.")

    def close(self, window: Window) -> None:
        button = _get(self._element(window), "AXCloseButton")
        if button is None:
            raise ToolError("That window has no close button.")
        AX.AXUIElementPerformAction(button, "AXPress")

    # Controls inside windows

    def controls(self, window: Window) -> Iterator[Control]:
        queue = deque([self._element(window)])
        while queue:
            item = queue.popleft()
            role = str(_get(item, "AXRole") or "")
            name = _get(item, "AXTitle") or _get(item, "AXDescription")
            if not name and role == "AXStaticText":
                name = _get(item, "AXValue")
            enabled = _get(item, "AXEnabled")
            queue.extend(_get(item, "AXChildren") or ())
            yield Control(
                kind=role.removeprefix("AX"),
                name=str(name or ""),
                identifier=str(_get(item, "AXIdentifier") or ""),
                box=_box(item),
                enabled=enabled is None or bool(enabled),
                handle=item,
            )

    def activate(self, control: Control) -> bool:
        error, actions = AX.AXUIElementCopyActionNames(control.handle, None)
        if error or "AXPress" not in (actions or ()):
            return False
        return AX.AXUIElementPerformAction(control.handle, "AXPress") == 0

    def set_text(self, control: Control, text: str) -> None:
        if AX.AXUIElementSetAttributeValue(control.handle, "AXValue", text):
            raise ToolError(
                "This control does not accept text directly. Click it, then use "
                "type_text."
            )

    def read_text(self, control: Control) -> str:
        value = _get(control.handle, "AXValue")
        return control.name if value is None else str(value)

    # Mouse and keyboard

    def cursor(self) -> tuple[int, int]:
        place = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        return int(place.x), int(place.y)

    def _place(self, x: int, y: int, dragging: bool = False) -> None:
        _require_access()
        kind = Quartz.kCGEventLeftMouseDragged if dragging else Quartz.kCGEventMouseMoved
        event = Quartz.CGEventCreateMouseEvent(
            None, kind, (x, y), Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        time.sleep(0.02)

    def _button(self, name: str, down: bool, clicks: int = 1) -> None:
        pressed, released, button = MOUSE[name]
        event = Quartz.CGEventCreateMouseEvent(
            None, pressed if down else released, self.cursor(), button
        )
        Quartz.CGEventSetIntegerValueField(
            event, Quartz.kCGMouseEventClickState, clicks
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    def _wheel(self, notches: int) -> None:
        event = Quartz.CGEventCreateScrollWheelEvent(
            None, Quartz.kCGScrollEventUnitLine, 1, 3 * notches
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    def _press(self, names: list[str]) -> None:
        _require_access()
        if set(names) & {"volumemute", "volumedown", "volumeup"}:
            raise ToolError("Use set_volume instead.")
        unknown = [name for name in names if name not in KEYS and name not in MODIFIERS]
        if unknown:
            raise ToolError(f"Unknown key: {unknown[0]!r}")
        flags, pressed = 0, []
        for name in names:
            code, flag = MODIFIERS.get(name, (KEYS.get(name, 0), 0))
            flags |= flag
            self._key(code, True, flags)
            pressed.append((code, flag))
            time.sleep(0.02)
        for code, flag in reversed(pressed):
            flags &= ~flag
            self._key(code, False, flags)

    @staticmethod
    def _key(code: int, down: bool, flags: int) -> None:
        event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(event, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    def _type(self, text: str) -> None:
        _require_access()
        for index, line in enumerate(text.split("\n")):
            if index:
                self._press(["enter"])
            for start in range(0, len(line), 10):
                part = line[start : start + 10]
                size = len(part.encode("utf-16-le")) // 2
                for down in (True, False):
                    event = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
                    Quartz.CGEventKeyboardSetUnicodeString(event, size, part)
                    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
                time.sleep(0.01)

    def is_system_shortcut(self, names: list[str]) -> bool:
        return names in (["cmd", "tab"], ["cmd", "space"], ["ctrl", "up"])

    # Sound, display and power

    def _script(self, text: str) -> str:
        return self.program("osascript", "-e", text).strip()

    def volume(self) -> tuple[int, bool]:
        level = self._script("output volume of (get volume settings)")
        if not level.isdigit():
            raise ToolError("The current speakers have no volume control.")
        return int(level), self._script("output muted of (get volume settings)") == "true"

    def set_volume(self, percent: int, muted: bool) -> None:
        self._script(f"set volume output volume {percent} output muted {muted}".lower())

    def set_theme(self, theme: str) -> None:
        self._script(
            'tell application "System Events" to tell appearance preferences to set '
            f"dark mode to {'true' if theme == 'dark' else 'false'}"
        )

    def open_settings(self, page: str) -> None:
        address = self.settings_pages[page]
        where = [address] if address else ["-b", "com.apple.systempreferences"]
        self.program("open", *where)

    def read_clipboard(self) -> str:
        return self.program("pbpaste")

    def write_clipboard(self, text: str) -> None:
        # pbcopy uses this to understand letters outside English.
        env = {**child_environment(), "LC_CTYPE": "UTF-8"}
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), env=env, check=True)

    def services(self) -> list[dict[str, str]]:
        rows = [
            line.split("\t") for line in self.program("launchctl", "list").splitlines()[1:]
        ]
        return [
            {
                "name": row[2],
                "title": row[2],
                "state": "not running" if row[0] == "-" else "running",
            }
            for row in rows
            if len(row) == 3
        ]

    def power(self, action: str) -> str:
        if action == "lock":
            self._press(["ctrl", "cmd", "q"])
        elif action == "sleep":
            self.program("pmset", "sleepnow")
        else:
            word = "restart" if action == "restart" else "shut down"
            self._script(f'tell application "System Events" to {word}')
        return "Done"

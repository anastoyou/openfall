"""Windows 10 and 11, through the Win32 API and UI Automation."""

from __future__ import annotations

import ctypes
import os
import subprocess
import time
import winreg
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from typing import Any

import psutil
import pywintypes
import win32api
import win32clipboard
import win32con
import win32file
import win32gui
import win32process
import win32security

from ..core.registry import ToolError
from .base import MEDIA_KEYS, Box, Control, Desktop, Window

PER_MONITOR_AWARE_V2 = -4
CLOAKED = 14
THEME_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
TERMINAL_CLASSES = {
    "ConsoleWindowClass",
    "CASCADIA_HOSTING_WINDOW_CLASS",
    "mintty",
    "#32770",  # Standard dialogs, including the Run dialog
}
STATES = {
    "minimize": win32con.SW_MINIMIZE,
    "maximize": win32con.SW_MAXIMIZE,
    "restore": win32con.SW_RESTORE,
}
KEYS = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "cmd": 0x5B, "super": 0x5B,
    "enter": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "plus": 0xBB, "minus": 0xBD,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "nexttrack": 0xB0, "previoustrack": 0xB1, "playpause": 0xB3,
    **{f"f{number}": 0x6F + number for number in range(1, 25)},
}
EXTENDED = {0x5B, 0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28}
BUTTONS = {
    "left": (win32con.MOUSEEVENTF_LEFTDOWN, win32con.MOUSEEVENTF_LEFTUP),
    "right": (win32con.MOUSEEVENTF_RIGHTDOWN, win32con.MOUSEEVENTF_RIGHTUP),
    "middle": (win32con.MOUSEEVENTF_MIDDLEDOWN, win32con.MOUSEEVENTF_MIDDLEUP),
}
KEYEVENTF_UNICODE = 0x0004


class _KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class _MouseInput(ctypes.Structure):  # Only here because it is the largest member
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [("ki", _KeyboardInput), ("mi", _MouseInput)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _InputUnion)]


def _is_cloaked(handle: int) -> bool:
    """True for windows Windows hides, such as suspended Store apps."""
    value = ctypes.c_int(0)
    ctypes.windll.dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(handle), CLOAKED, ctypes.byref(value), ctypes.sizeof(value)
    )
    return bool(value.value)


def _recycle_bins(path: Path) -> list[Path]:
    """This user's Recycle Bin on the drive of a file. Drives without users have one bin."""
    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(), win32con.TOKEN_QUERY
    )
    user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    folder = Path(win32file.GetVolumePathName(str(path)), "$Recycle.Bin")
    return [folder / win32security.ConvertSidToStringSid(user), folder]


def _original_path(note: bytes) -> str:
    """What a $I file of the Recycle Bin says. Windows 10 writes the length first."""
    name = note[28:] if note[:1] == b"\2" else note[24:]
    return name.decode("utf-16-le", errors="replace").split("\0")[0]


def _key_code(name: str) -> int:
    if name in KEYS:
        return KEYS[name]
    if len(name) == 1:
        if name.isascii() and name.isalnum():
            return ord(name.upper())  # The same on every keyboard layout
        code = win32api.VkKeyScan(name)
        if code != -1:
            return code & 0xFF
    raise ToolError(f"Unknown key: {name!r}")


class WindowsDesktop(Desktop):
    name = "Windows"
    shell_name = "PowerShell"
    settings_pages = {
        "home": "", "display": "display", "sound": "sound", "wifi": "network-wifi",
        "bluetooth": "bluetooth", "network": "network", "apps": "appsfeatures",
        "updates": "windowsupdate", "battery": "batterysaver",
        "storage": "storagesense", "language": "regionlanguage", "privacy": "privacy",
        "notifications": "notifications", "personalization": "personalization",
        "microphone": "privacy-microphone", "accounts": "yourinfo",
    }

    def __init__(self) -> None:
        super().__init__()
        names = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
        self.protected = tuple(filter(None, map(os.environ.get, names)))

    def prepare(self) -> None:
        """Make coordinates match real screen pixels on scaled displays."""
        function = ctypes.windll.user32.SetProcessDpiAwarenessContext
        function.argtypes = [ctypes.c_void_p]
        function(PER_MONITOR_AWARE_V2)  # Fails harmlessly if it was already set

    # Apps, files and commands

    def apps(self) -> dict[str, str]:
        import win32com.client

        shell = win32com.client.Dispatch("Shell.Application")
        items = shell.NameSpace("shell:AppsFolder").Items()
        return {item.Name: item.Path for item in items}

    def launch(self, app: str) -> None:
        os.startfile("shell:AppsFolder\\" + app)

    def open(self, target: str) -> None:
        os.startfile(target)

    def reveal(self, path: Path) -> None:
        # A file name on Windows cannot contain a quotation mark.
        subprocess.Popen(f'explorer.exe /select,"{path}"')

    def _in_trash(self, path: Path, since: float) -> Path | None:
        found: list[tuple[float, Path]] = []
        for folder in _recycle_bins(path.parent):
            for note in folder.glob("$I*"):
                try:
                    when = note.stat().st_mtime
                    if when < since:
                        continue
                    original = _original_path(note.read_bytes())
                except OSError:
                    continue
                # The item itself has the same name, with $R instead of $I.
                item = folder / ("$R" + note.name[2:])
                if original.casefold() == str(path).casefold() and item.exists():
                    found.append((when, item))
        return max(found)[1] if found else None

    def trash_note(self, place: Path) -> Path | None:
        return place.with_name("$I" + place.name[2:])

    def folders(self) -> dict[str, str]:
        from win32com.shell import shell, shellcon

        result = super().folders()
        for name in result.keys() - {"Home"}:
            identifier = getattr(shellcon, f"FOLDERID_{name}")
            result[name] = shell.SHGetKnownFolderPath(identifier, 0, None)
        return result

    def shell_command(self, command: str) -> list[str]:
        script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]

    # Windows

    def _describe(self, handle: int, foreground: int) -> Window:
        process = win32process.GetWindowThreadProcessId(handle)[1]
        try:
            app = psutil.Process(process).name()
        except (psutil.Error, ValueError):
            app = "unknown"
        return Window(
            id=handle,
            title=win32gui.GetWindowText(handle),
            app=app,
            box=Box(*win32gui.GetWindowRect(handle)),
            process=process,
            active=handle == foreground,
            minimized=bool(win32gui.IsIconic(handle)),
        )

    def windows(self) -> list[Window]:
        handles: list[int] = []
        win32gui.EnumWindows(lambda handle, _: handles.append(handle) or True, None)
        foreground = win32gui.GetForegroundWindow()
        result = []
        for handle in handles:
            try:
                if (
                    win32gui.GetWindowText(handle)
                    and win32gui.IsWindowVisible(handle)
                    and not _is_cloaked(handle)
                ):
                    result.append(self._describe(handle, foreground))
            except pywintypes.error:
                continue  # It closed in the meantime
        return result

    def window(self, identifier: int) -> Window:
        if not win32gui.IsWindow(identifier):
            raise ToolError(
                f"Window {identifier} no longer exists. Call list_windows again."
            )
        return self._describe(identifier, win32gui.GetForegroundWindow())

    def front(self) -> Window | None:
        handle = win32gui.GetForegroundWindow()
        return self.window(handle) if handle else None

    def window_at(self, x: int, y: int) -> Window | None:
        handle = win32gui.WindowFromPoint((x, y))
        root = win32gui.GetAncestor(handle, win32con.GA_ROOT) if handle else 0
        return self.window(root or handle) if handle else None

    def runs_commands(self, window: Window) -> bool:
        return win32gui.GetClassName(window.id) in TERMINAL_CLASSES

    def bring_to_front(self, window: Window) -> None:
        if win32gui.IsIconic(window.id):
            win32gui.ShowWindow(window.id, win32con.SW_RESTORE)
        try:
            win32gui.SetForegroundWindow(window.id)
        except pywintypes.error:
            # Windows allows a focus change after recent keyboard input.
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)

    def set_state(self, window: Window, state: str) -> None:
        win32gui.ShowWindow(window.id, STATES[state])

    def move(self, window: Window, x: int, y: int, width: int, height: int) -> None:
        if win32gui.IsIconic(window.id) or (
            win32gui.GetWindowPlacement(window.id)[1] == win32con.SW_SHOWMAXIMIZED
        ):
            win32gui.ShowWindow(window.id, win32con.SW_RESTORE)
        win32gui.MoveWindow(window.id, x, y, width, height, True)

    def close(self, window: Window) -> None:
        win32gui.PostMessage(window.id, win32con.WM_CLOSE, 0, 0)

    # Controls inside windows

    def controls(self, window: Window) -> Iterator[Control]:
        from pywinauto import Desktop as Automation

        root = Automation(backend="uia").window(handle=window.id).wrapper_object()
        queue = deque([root])
        while queue:
            item = queue.popleft()
            try:
                info = item.element_info
                box = item.rectangle()
                control = Control(
                    kind=info.control_type or "",
                    name=info.name or "",
                    identifier=info.automation_id or "",
                    box=Box(box.left, box.top, box.right, box.bottom),
                    enabled=item.is_enabled(),
                    handle=item,
                )
                queue.extend(item.children())
            except Exception:
                continue  # Controls can disappear while the window is being read
            yield control

    def activate(self, control: Control) -> bool:
        for interface, method in (
            ("iface_invoke", "Invoke"),
            ("iface_toggle", "Toggle"),
            ("iface_selection_item", "Select"),
            ("iface_expand_collapse", "Expand"),
        ):
            try:
                pattern = getattr(control.handle, interface)
            except Exception:
                continue  # This control does not support the pattern
            getattr(pattern, method)()
            return True
        self.focus(control.handle.top_level_parent().handle)
        return False

    def set_text(self, control: Control, text: str) -> None:
        try:
            pattern = control.handle.iface_value
        except Exception as exc:
            raise ToolError(
                "This control does not accept text directly. Click it, then use "
                "type_text."
            ) from exc
        if pattern.CurrentIsReadOnly:
            raise ToolError("That field is read-only.")
        pattern.SetValue(text)

    def read_text(self, control: Control) -> str:
        try:
            return control.handle.iface_value.CurrentValue
        except Exception:
            pass
        try:
            return control.handle.iface_text.DocumentRange.GetText(20_000)
        except Exception:
            return control.name

    # Mouse and keyboard

    def cursor(self) -> tuple[int, int]:
        try:
            return win32api.GetCursorPos()
        except pywintypes.error as exc:
            raise ToolError("The screen is locked.") from exc

    def _place(self, x: int, y: int, dragging: bool = False) -> None:
        try:
            win32api.SetCursorPos((x, y))
        except pywintypes.error as exc:
            raise ToolError(
                "The mouse cannot be used now. The computer may be locked or asking for "
                "permission."
            ) from exc

    def _button(self, name: str, down: bool, clicks: int = 1) -> None:
        win32api.mouse_event(BUTTONS[name][0 if down else 1], 0, 0, 0, 0)

    def _wheel(self, notches: int) -> None:
        win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, 120 * notches, 0)

    def _press(self, names: list[str]) -> None:
        pressed = []
        try:
            for code in [_key_code(name) for name in names]:
                flags = win32con.KEYEVENTF_EXTENDEDKEY if code in EXTENDED else 0
                win32api.keybd_event(code, win32api.MapVirtualKey(code, 0), flags, 0)
                pressed.append((code, flags))
                time.sleep(0.02)
        finally:
            for code, flags in reversed(pressed):
                win32api.keybd_event(
                    code,
                    win32api.MapVirtualKey(code, 0),
                    flags | win32con.KEYEVENTF_KEYUP,
                    0,
                )

    def _type(self, text: str) -> None:
        """Type text in any language, independent of the keyboard layout."""
        encoded = text.replace("\n", "\r").encode("utf-16-le")
        units = [
            int.from_bytes(encoded[i : i + 2], "little")
            for i in range(0, len(encoded), 2)
        ]
        for start in range(0, len(units), 50):
            chunk = units[start : start + 50]
            events = (_Input * (len(chunk) * 2))()
            for index, unit in enumerate(chunk):
                for offset, flags in enumerate((0, win32con.KEYEVENTF_KEYUP)):
                    event = events[index * 2 + offset]
                    event.type = 1  # Keyboard
                    event.union.ki.wScan = unit
                    event.union.ki.dwFlags = KEYEVENTF_UNICODE | flags
            sent = ctypes.windll.user32.SendInput(
                len(events), events, ctypes.sizeof(_Input)
            )
            if sent != len(events):
                raise ToolError("Windows blocked the keyboard input for this window.")
            time.sleep(0.01)

    def is_system_shortcut(self, names: list[str]) -> bool:
        return "win" in names or names == ["alt", "tab"] or set(names) <= MEDIA_KEYS

    # Sound, display and power

    @staticmethod
    def _speakers() -> Any:
        from comtypes import COMError
        from pycaw.pycaw import AudioUtilities

        try:
            device = AudioUtilities.GetSpeakers()
        except COMError:
            device = None
        if device is None:
            raise ToolError("No speakers were found.")
        return device.EndpointVolume

    def volume(self) -> tuple[int, bool]:
        speakers = self._speakers()
        level = round(speakers.GetMasterVolumeLevelScalar() * 100)
        return level, bool(speakers.GetMute())

    def set_volume(self, percent: int, muted: bool) -> None:
        speakers = self._speakers()
        speakers.SetMasterVolumeLevelScalar(percent / 100, None)
        speakers.SetMute(int(muted), None)

    def set_brightness(self, percent: int) -> None:
        import screen_brightness_control

        try:
            screen_brightness_control.set_brightness(percent)
        except Exception as exc:
            raise ToolError(f"This display does not allow it: {exc}") from exc

    def set_theme(self, theme: str) -> None:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, THEME_KEY) as key:
            for name in ("AppsUseLightTheme", "SystemUsesLightTheme"):
                value = int(theme == "light")
                winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, value)
        win32gui.SendMessageTimeout(
            win32con.HWND_BROADCAST, win32con.WM_SETTINGCHANGE, 0, "ImmersiveColorSet",
            win32con.SMTO_ABORTIFHUNG, 1000,
        )

    def open_settings(self, page: str) -> None:
        os.startfile("ms-settings:" + self.settings_pages[page])

    @contextmanager
    def _clipboard(self) -> Iterator[None]:
        """Other programs, such as the clipboard history, can hold it for a moment."""
        deadline = time.monotonic() + 2
        while True:
            try:
                win32clipboard.OpenClipboard()
                break
            except pywintypes.error as exc:
                if time.monotonic() > deadline:
                    raise ToolError("Another program is using the clipboard.") from exc
                time.sleep(0.02)
        try:
            yield
        finally:
            win32clipboard.CloseClipboard()

    def read_clipboard(self) -> str:
        with self._clipboard():
            if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                return ""
            return win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)

    def write_clipboard(self, text: str) -> None:
        with self._clipboard():
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)

    def services(self) -> list[dict[str, str]]:
        import win32service

        manager = win32service.OpenSCManager(
            None, None, win32service.SC_MANAGER_ENUMERATE_SERVICE
        )
        try:
            found = win32service.EnumServicesStatus(manager)
        finally:
            win32service.CloseServiceHandle(manager)
        return [
            {
                "name": name,
                "title": title,
                "state": "running"
                if status[1] == win32service.SERVICE_RUNNING
                else "not running",
            }
            for name, title, status in found
        ]

    def power(self, action: str) -> str:
        if action == "lock":
            if not ctypes.windll.user32.LockWorkStation():
                raise ToolError("Windows could not lock the computer.")
        elif action == "sleep":
            if not ctypes.windll.powrprof.SetSuspendState(0, 0, 0):
                raise ToolError("Windows could not go to sleep.")
        else:
            flag = "/r" if action == "restart" else "/s"
            done = subprocess.run(
                ["shutdown", flag, "/t", "10"], capture_output=True, text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if done.returncode:
                raise ToolError(done.stderr.strip() or "Windows refused the request.")
            return "Starting in 10 seconds. Running 'shutdown /a' cancels it."
        return "Done"

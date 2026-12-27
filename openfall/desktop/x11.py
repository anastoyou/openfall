"""Windows, mouse and keyboard of an X11 desktop."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from Xlib import XK, X, Xatom, display, error
from Xlib.ext import xtest
from Xlib.protocol import event

from ..core.registry import ToolError
from .base import Box, Window

BUTTONS = {"left": 1, "middle": 2, "right": 3}
WHEEL_UP, WHEEL_DOWN = 4, 5
KEY_NAMES = {
    "ctrl": "Control_L", "shift": "Shift_L", "alt": "Alt_L", "win": "Super_L",
    "cmd": "Super_L", "super": "Super_L", "enter": "Return", "escape": "Escape",
    "esc": "Escape", "tab": "Tab", "space": "space", "backspace": "BackSpace",
    "delete": "Delete", "insert": "Insert", "home": "Home", "end": "End",
    "pageup": "Page_Up", "pagedown": "Page_Down", "up": "Up", "down": "Down",
    "left": "Left", "right": "Right", "printscreen": "Print", "menu": "Menu",
    "capslock": "Caps_Lock", "volumemute": "XF86_AudioMute",
    "volumedown": "XF86_AudioLowerVolume", "volumeup": "XF86_AudioRaiseVolume",
    "nexttrack": "XF86_AudioNext", "previoustrack": "XF86_AudioPrev",
    "playpause": "XF86_AudioPlay", "plus": "plus", "minus": "minus",
}
CONTROL_CHARACTERS = {"\n": "Return", "\t": "Tab"}
# Apps read the new keyboard layout only after they are told about it.
LAYOUT_SECONDS = 0.15
PART_BYTES = 100_000  # A request to the X server has a size limit
XK.load_keysym_group("xf86")


def symbol_of(character: str) -> int:
    """X11's number for a character."""
    if character in CONTROL_CHARACTERS:
        return XK.string_to_keysym(CONTROL_CHARACTERS[character])
    code = ord(character)
    return code if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF else 0x01000000 | code


class X11:
    def __init__(self) -> None:
        self.errors = (error.XError, error.ConnectionClosedError)
        try:
            self.display = display.Display()
        except (error.DisplayError, OSError) as exc:
            raise ToolError("There is no graphical desktop to control.") from exc
        self.root = self.display.screen().root

    # Windows, as the window manager describes them

    def atom(self, name: str) -> int:
        return self.display.intern_atom(name)

    def get(self, window: Any, name: str) -> Any:
        found = window.get_full_property(self.atom(name), X.AnyPropertyType)
        return found.value if found else None

    def ask(self, window: Window, name: str, *data: int) -> None:
        """Ask the window manager for something."""
        message = event.ClientMessage(
            window=self.object(window),
            client_type=self.atom(name),
            data=(32, (*data, 0, 0, 0, 0, 0)[:5]),
        )
        mask = X.SubstructureRedirectMask | X.SubstructureNotifyMask
        self.root.send_event(message, event_mask=mask)
        self.display.sync()

    def object(self, window: Window) -> Any:
        return self.display.create_resource_object("window", window.id)

    def _describe(self, identifier: int, active: int) -> Window:
        window = self.display.create_resource_object("window", identifier)
        title = self.get(window, "_NET_WM_NAME")
        title = title.decode("utf-8", "replace") if title else window.get_wm_name() or ""
        names = window.get_wm_class() or ("", "")
        process = self.get(window, "_NET_WM_PID")
        area = window.get_geometry()
        place = self.root.translate_coords(window, 0, 0)
        states = self.get(window, "_NET_WM_STATE")
        hidden = self.atom("_NET_WM_STATE_HIDDEN")
        return Window(
            id=identifier,
            title=str(title),
            app=names[1] or names[0],
            box=Box(place.x, place.y, place.x + area.width, place.y + area.height),
            process=int(process[0]) if process else 0,
            active=identifier == active,
            minimized=states is not None and hidden in states,
        )

    def windows(self) -> list[Window]:
        found = self.get(self.root, "_NET_CLIENT_LIST_STACKING")
        if found is None:
            found = self.get(self.root, "_NET_CLIENT_LIST")
        if found is None:
            raise ToolError("The window manager does not share its list of windows.")
        active = self.get(self.root, "_NET_ACTIVE_WINDOW")
        front = int(active[0]) if active is not None and len(active) else 0
        result = []
        for identifier in reversed(list(found)):
            try:
                result.append(self._describe(int(identifier), front))
            except self.errors:
                continue  # It closed in the meantime
        return result

    def move(self, window: Window, x: int, y: int, width: int, height: int) -> None:
        self.object(window).configure(x=x, y=y, width=width, height=height)
        self.display.sync()

    # Mouse

    def _send(self, kind: int, detail: int = 0, **place: int) -> None:
        xtest.fake_input(self.display, kind, detail, **place)
        self.display.sync()

    def cursor(self) -> tuple[int, int]:
        place = self.root.query_pointer()
        return place.root_x, place.root_y

    def place(self, x: int, y: int) -> None:
        self._send(X.MotionNotify, x=x, y=y)

    def button(self, name: str, down: bool) -> None:
        self._send(X.ButtonPress if down else X.ButtonRelease, BUTTONS[name])

    def wheel(self, notches: int) -> None:
        number = WHEEL_UP if notches > 0 else WHEEL_DOWN
        self._send(X.ButtonPress, number)
        self._send(X.ButtonRelease, number)

    # Keyboard

    def _find(self, symbol: int, exact: bool) -> tuple[int, bool] | None:
        """The key for a symbol, and whether it needs Shift.

        A user can have two layouts, such as English and Arabic. Text needs the key of the
        layout in use now, while shortcuts work with the key of either.
        """
        layout = self.root.query_pointer().mask >> 13 & 3
        found = sorted(self.display.keysym_to_keycodes(symbol), key=lambda pair: pair[1])
        for code, column in found:
            if column // 2 == layout:
                return code, bool(column % 2)
        for code, column in found:
            if not exact and column < 4:
                return code, bool(column % 2)
        return None

    def _tap(self, code: int, shift: bool) -> None:
        shift_key = self.display.keysym_to_keycode(XK.XK_Shift_L)
        if shift:
            self._send(X.KeyPress, shift_key)
        self._send(X.KeyPress, code)
        self._send(X.KeyRelease, code)
        if shift:
            self._send(X.KeyRelease, shift_key)

    def press(self, names: list[str]) -> None:
        """Hold the keys down in order, then let go."""
        codes = []
        for name in names:
            known = KEY_NAMES.get(name)
            if known is None and name[0] == "f" and name[1:].isdecimal():
                known = name.upper()
            if known is None and len(name) != 1:
                raise ToolError(f"Unknown key: {name!r}")
            symbol = XK.string_to_keysym(known) if known else symbol_of(name)
            key = self._find(symbol, exact=False)
            if key is None:
                raise ToolError(f"This keyboard layout has no key for {name!r}.")
            shift_key = self.display.keysym_to_keycode(XK.XK_Shift_L)
            if key[1] and shift_key not in codes:
                codes.append(shift_key)
            codes.append(key[0])
        pressed = []
        try:
            for code in codes:
                self._send(X.KeyPress, code)
                pressed.append(code)
                time.sleep(0.02)
        finally:
            for code in reversed(pressed):
                self._send(X.KeyRelease, code)

    def _spare_keys(self) -> tuple[list[int], int]:
        """Key numbers without a meaning, and the columns each key has."""
        first = self.display.display.info.min_keycode
        count = self.display.display.info.max_keycode - first + 1
        rows = self.display.get_keyboard_mapping(first, count)
        spare = [first + number for number, row in enumerate(rows) if not any(row)]
        return spare, len(rows[0])

    def _assign(self, keys: dict[int, int], columns: int) -> None:
        for code, symbol in keys.items():
            self.display.change_keyboard_mapping(code, [[symbol] * columns])
        self.display.sync()
        time.sleep(LAYOUT_SECONDS)

    def type(self, text: str) -> None:
        """Type any text. Characters the layout lacks borrow keys that have no meaning."""
        spare, columns = self._spare_keys()
        capitals = bool(self.root.query_pointer().mask & X.LockMask)
        waiting: list[tuple[int, bool]] = []
        borrowed: dict[int, int] = {}  # Symbol to key

        def send() -> None:
            if borrowed:
                self._assign({code: symbol for symbol, code in borrowed.items()}, columns)
            try:
                for code, shift in waiting:
                    self._tap(code, shift)
                    time.sleep(0.004)
            finally:
                if borrowed:
                    time.sleep(LAYOUT_SECONDS)
                    self._assign(dict.fromkeys(borrowed.values(), 0), columns)
            waiting.clear()
            borrowed.clear()

        for character in text:
            symbol = symbol_of(character)
            key = self._find(symbol, exact=True)
            if key is not None:
                shift = key[1] != (capitals and character.isalpha())
                waiting.append((key[0], shift))
                continue
            if symbol not in borrowed:
                if not spare:
                    raise ToolError(f"This keyboard layout cannot type {character!r}.")
                if len(borrowed) == len(spare):
                    send()
                borrowed[symbol] = spare[len(borrowed)]
            waiting.append((borrowed[symbol], False))
        send()


class Clipboard:
    """The text clipboard. X11 has none: the app that copied a text keeps it and hands it
    out to whoever asks, so a thread does that here until another app copies something.
    """

    @staticmethod
    def _open() -> tuple[Any, Any]:
        screen = display.Display()
        root = screen.screen().root
        mask = X.PropertyChangeMask
        return screen, root.create_window(0, 0, 1, 1, 0, X.CopyFromParent, event_mask=mask)

    def read(self) -> str:
        screen, window = self._open()
        place = screen.intern_atom("OPENFALL_CLIPBOARD")

        def wait(kind: int) -> Any:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                while screen.pending_events():
                    found = screen.next_event()
                    if found.type == kind and getattr(found, "state", 0) == 0:
                        return found
                time.sleep(0.005)
            return None

        try:
            clipboard = screen.intern_atom("CLIPBOARD")
            text = screen.intern_atom("UTF8_STRING")
            window.convert_selection(clipboard, text, place, X.CurrentTime)
            answer = wait(X.SelectionNotify)
            if answer is None or answer.property == X.NONE:
                return ""  # Empty, or something other than text
            found = window.get_full_property(place, X.AnyPropertyType)
            if found is None:
                return ""
            if found.property_type != screen.intern_atom("INCR"):
                return bytes(found.value).decode("utf-8", "replace")
            parts = []  # A long text comes in parts, each after the last one is deleted
            while True:
                window.delete_property(place)
                if wait(X.PropertyNotify) is None:
                    break
                found = window.get_full_property(place, X.AnyPropertyType)
                if found is None or not len(found.value):
                    break
                parts.append(bytes(found.value))
            return b"".join(parts).decode("utf-8", "replace")
        finally:
            screen.close()

    def write(self, text: str) -> None:
        screen, window = self._open()
        clipboard = screen.intern_atom("CLIPBOARD")
        window.set_selection_owner(clipboard, X.CurrentTime)
        if screen.get_selection_owner(clipboard) != window:
            screen.close()
            raise ToolError("Another app is using the clipboard. Try again.")
        data = text.encode("utf-8")
        threading.Thread(target=self._serve, args=(screen, data), daemon=True).start()

    @staticmethod
    def _serve(screen: Any, data: bytes) -> None:
        targets = screen.intern_atom("TARGETS")
        kinds = [
            screen.intern_atom(name)
            for name in ("UTF8_STRING", "text/plain;charset=utf-8", "text/plain", "STRING")
        ]
        while True:
            request = screen.next_event()
            if request.type == X.SelectionClear:
                screen.close()
                return
            if request.type != X.SelectionRequest:
                continue
            place = request.property or request.target
            client = request.requestor
            if request.target == targets:
                client.change_property(place, Xatom.ATOM, 32, [targets, *kinds])
            elif request.target in kinds:
                client.change_property(place, request.target, 8, b"")
                for start in range(0, len(data), PART_BYTES):
                    part = data[start:start + PART_BYTES]
                    client.change_property(
                        place, request.target, 8, part, mode=X.PropModeAppend
                    )
            else:
                place = X.NONE
            client.send_event(
                event.SelectionNotify(
                    time=request.time, requestor=client, selection=request.selection,
                    target=request.target, property=place,
                )
            )
            screen.flush()


def watch_shortcut(pressed: Callable[[], None]) -> None:
    """Wait for Ctrl+Alt+Q. This does not return."""
    screen = display.Display()
    code = screen.keysym_to_keycode(XK.XK_q)
    failed = error.CatchError(error.BadAccess)
    # Caps Lock and Num Lock count as held keys, so each combination is asked for.
    for locks in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):
        screen.screen().root.grab_key(
            code, X.ControlMask | X.Mod1Mask | locks, False,
            X.GrabModeAsync, X.GrabModeAsync, onerror=failed,
        )
    screen.sync()
    if failed.get_error():
        raise OSError("another app already uses this shortcut")
    while True:
        if screen.next_event().type == X.KeyPress:
            pressed()

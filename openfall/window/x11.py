"""The interface in the browser of a Linux desktop with X11.

There, the window manager can keep the browser's window above others, which Wayland does not
allow. The page itself makes the small hands-free window, see floatPage in web/app.js.
"""

from __future__ import annotations

import re
import threading
from typing import Any

from ..core.registry import ToolError
from ..desktop.base import Window
from ..desktop.x11 import X11
from .browser import BrowserWindow

MARGIN = 16
REMOVE, ADD = 0, 1
# Such as "OpenFall - Google Chrome" or "OpenFall — Mozilla Firefox"
PAGE = re.compile(r"OpenFall( [-–—] .+)?")


class X11Window(BrowserWindow):
    def __init__(self) -> None:
        super().__init__()
        self._x = X11()
        self._lock = threading.Lock()  # The connection serves one thread at a time
        known = self._x.get(self._x.root, "_NET_SUPPORTED")
        self.can_pin = known is not None and self._above in known
        self._window: Window | None = None  # The one that was put above others
        self._attention = False
        self._pinned = False
        self._working = False

    @property
    def _above(self) -> int:
        return self._x.atom("_NET_WM_STATE_ABOVE")

    def _windows(self) -> tuple[list[Window], list[Window]]:
        """The browser's windows that show the page, and the small one."""
        pages, small = [], []
        for window in self._x.windows():
            if PAGE.fullmatch(window.title):
                (small if self._is_small(window) else pages).append(window)
        return pages, small

    def _is_small(self, window: Window) -> bool:
        """Browsers mark a small window that they keep above others."""
        states = self._x.get(self._x.object(window), "_NET_WM_STATE")
        is_above = states is not None and self._above in states
        return is_above and (self._window is None or window.id != self._window.id)

    def opened(self) -> None:
        self._update()

    def show(self) -> None:
        if not (self.has_page() and self._try(self._bring_to_front)):
            super().show()

    def _bring_to_front(self) -> bool:
        pages, _ = self._windows()
        if pages:
            self._x.ask(pages[0], "_NET_ACTIVE_WINDOW", 2)  # 2: the user wants it
        return bool(pages)

    def pin(self, on: bool) -> None:
        self._pinned = on
        self._update()

    def working(self, on: bool) -> None:
        self._working = on
        self._update()

    def attention(self, needed: bool) -> None:
        self._attention = needed
        self._update()

    def _update(self) -> None:
        # While the assistant works, it must be able to reach what is underneath.
        above = self._attention or (self._pinned and not self._working)
        if self.can_pin and (above or self._window is not None):
            self._try(self._keep_above if above else self._let_go)

    def _keep_above(self) -> bool:
        pages, _ = self._windows()
        if pages and (self._window is None or pages[0].id != self._window.id):
            self._let_go()
            self._window = pages[0]
        if self._window is not None:
            self._change(self._window, ADD)
        return self._window is not None

    def _let_go(self) -> bool:
        if self._window is not None:
            self._change(self._window, REMOVE)
            self._window = None
        return True

    def _change(self, window: Window, change: int) -> None:
        self._x.ask(window, "_NET_WM_STATE", change, self._above, 0, 2)

    def step_aside(self, x: int, y: int) -> None:
        """Uncover a point the assistant wants to click."""
        self._try(lambda: self._move_small(x, y))

    def _move_small(self, x: int, y: int) -> bool:
        for window in self._windows()[1]:
            box = window.box
            if not (box.left <= x < box.right and box.top <= y < box.bottom):
                continue
            area = self._x.get(self._x.root, "_NET_WORKAREA")
            screen = self._x.root.get_geometry()
            top, height = (area[1], area[3]) if area is not None else (0, screen.height)
            in_lower_half = box.top + box.bottom > 2 * top + height
            place = top + 2 * MARGIN if in_lower_half else (
                top + height - MARGIN - (box.bottom - box.top)
            )
            self._x.move(
                window, box.left, place, box.right - box.left, box.bottom - box.top
            )
        return True

    def _try(self, work: Any) -> bool:
        """The window can close at any moment, which is no problem here."""
        with self._lock:
            try:
                return work()
            except (ToolError, *self._x.errors):
                return False

"""The macOS app window: normal size, or a small flyout above other apps.

Closing it quits the app, and it can be minimized."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from .base import NoWindow

FLYOUT_SIZE = (360, 84)
MARGIN = 16
MAX_DRAG_SECONDS = 60
MAX_WAIT_SECONDS = 5
# As in AppKit, whose module exists only on a Mac
BORDERLESS, FULL_SCREEN = 0, 1 << 14
ON_EVERY_DESKTOP, ABOVE_FULL_SCREEN = 1 << 0, 1 << 8
HIDDEN_IN_CAPTURES = 0


class MacWindow(NoWindow):
    """Callable from any thread. AppKit counts from the bottom left of the main screen."""

    can_float = True
    can_pin = True

    def __init__(self) -> None:
        self.window: Any = None
        self.flyout = False
        self._attention = False
        self._pinned = False
        self._working = False
        self._normal: dict[str, Any] = {}
        self._frame: Any = None
        self._was_minimized = False
        self._position: tuple[float, float] | None = None

    def run(
        self, new_url: Callable[[], str], debug: bool, hidden: bool = False
    ) -> None:
        import webview

        self.window = webview.create_window(
            "OpenFall", new_url(), width=1080, height=760, min_size=(420, 520),
            on_top=self._pinned,
            minimized=hidden,  # Without an icon near the clock, it has to stay in the Dock
        )
        webview.start(debug=debug)

    def show(self) -> None:
        if self.window is not None:
            self._was_minimized = False
            self.window.restore()
            self.window.show()

    def quit(self) -> None:
        if self.window is not None:
            self.window.destroy()

    def attention(self, needed: bool) -> None:
        self._attention = needed
        if needed and self.window is not None:
            self.window.restore()
        self._update()

    def pin(self, on: bool) -> None:
        self._pinned = on
        self._update()

    def working(self, on: bool) -> None:
        self._working = on
        self._update()

    def _update(self) -> None:
        if self.window is not None:
            # While the assistant works, it must be able to reach what is underneath.
            pinned = self._pinned and not self._working
            self.window.on_top = self.flyout or self._attention or pinned

    # The small window

    def _run(self, work: Callable[[], None]) -> None:
        """AppKit may only be used on the main thread."""
        from Foundation import NSThread
        from PyObjCTools import AppHelper

        if NSThread.isMainThread():
            work()
            return
        done = threading.Event()
        problems: list[Exception] = []

        def step() -> None:
            try:
                work()
            except Exception as exc:
                problems.append(exc)
            done.set()

        AppHelper.callAfter(step)
        done.wait(MAX_WAIT_SECONDS)
        if problems:
            raise problems[0]

    def set_flyout(self, on: bool) -> None:
        if on == self.flyout or self.window is None:
            return
        if on and self.window.native.styleMask() & FULL_SCREEN:
            return  # It cannot shrink there, and covers the other apps anyway
        self._run(self._shrink if on else self._expand)
        self.flyout = on
        self._update()

    def _shrink(self) -> None:
        native = self.window.native
        self._was_minimized = self._was_minimized or bool(native.isMiniaturized())
        if native.isMiniaturized():
            native.deminiaturize_(None)
        self._normal = {
            "setStyleMask_": native.styleMask(),
            "setCollectionBehavior_": native.collectionBehavior(),
            "setSharingType_": native.sharingType(),
            "setMinSize_": native.minSize(),
        }
        self._frame = native.frame()
        native.setMinSize_(FLYOUT_SIZE)
        native.setStyleMask_(BORDERLESS)
        native.setCollectionBehavior_(ON_EVERY_DESKTOP | ABOVE_FULL_SCREEN)
        # The assistant's screenshots show what is under it.
        native.setSharingType_(HIDDEN_IN_CAPTURES)
        if self._position is None:  # At first, bottom right
            (x, y), (width, _) = self._work_area(self._frame.origin)
            self._position = x + width, y
        self._place(*self._position)
        native.orderFrontRegardless()  # Without taking the focus

    def _expand(self) -> None:
        native = self.window.native
        self._position = tuple(native.frame().origin)
        for change, value in self._normal.items():
            getattr(native, change)(value)
        native.setTitle_("OpenFall")  # Lost together with the title bar
        native.setFrame_display_(self._frame, True)
        if self._was_minimized and not self._attention:  # A question has to be seen
            self._was_minimized = False
            native.miniaturize_(None)

    @staticmethod
    def _screens() -> list[Any]:
        from AppKit import NSScreen

        return list(NSScreen.screens())  # The main one comes first

    def _work_area(self, point: tuple[float, float]) -> Any:
        """The screen at this point, without the menu bar and the Dock."""
        screens = self._screens()
        for screen in screens:
            (x, y), (width, height) = screen.frame()
            if x <= point[0] <= x + width and y <= point[1] <= y + height:
                return screen.visibleFrame()
        return screens[0].visibleFrame()

    def _place(self, left: float, bottom: float) -> None:
        """Put the flyout on the screen at this point, fully visible."""
        (x, y), (width, height) = self._work_area((left, bottom))
        own_width, own_height = FLYOUT_SIZE
        left = max(x + MARGIN, min(left, x + width - own_width - MARGIN))
        bottom = max(y + MARGIN, min(bottom, y + height - own_height - MARGIN))
        self.window.native.setFrame_display_(((left, bottom), FLYOUT_SIZE), True)

    def drag(self) -> None:
        """Move with the mouse until its button is released."""
        if not self.flyout:
            return
        from AppKit import NSEvent

        native = self.window.native
        left, bottom = native.frame().origin
        start = NSEvent.mouseLocation()
        place = left, bottom
        deadline = time.monotonic() + MAX_DRAG_SECONDS
        while NSEvent.pressedMouseButtons() & 1 and time.monotonic() < deadline:
            now = NSEvent.mouseLocation()
            place = left + now.x - start.x, bottom + now.y - start.y
            self._run(lambda place=place: native.setFrameOrigin_(place))
            time.sleep(0.01)
        self._run(lambda: self._place(*place))

    def step_aside(self, x: int, y: int) -> None:
        """Uncover a point the assistant wants to click. It counts from the top."""
        if self.flyout:
            self._run(lambda: self._uncover(x, y))

    def _uncover(self, x: int, y: int) -> None:
        y = self._screens()[0].frame().size.height - y
        (left, bottom), (width, height) = self.window.native.frame()
        if not (left <= x <= left + width and bottom <= y <= bottom + height):
            return
        (_, low), (_, tall) = self._work_area((x, y))
        in_lower_half = bottom + height / 2 < low + tall / 2
        self._place(left, low + tall if in_lower_half else low)

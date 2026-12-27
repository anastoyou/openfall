"""The macOS app window. Closing it quits the app, and it can be minimized."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .base import NoWindow


class MacWindow(NoWindow):
    can_pin = True

    def __init__(self) -> None:
        self.window: Any = None
        self._attention = False
        self._pinned = False
        self._working = False

    def run(self, new_url: Callable[[], str], debug: bool) -> None:
        import webview

        self.window = webview.create_window(
            "OpenFall", new_url(), width=1080, height=760, min_size=(420, 520),
            on_top=self._pinned,
        )
        webview.start(debug=debug)

    def show(self) -> None:
        if self.window is not None:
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
            self.window.on_top = self._attention or pinned

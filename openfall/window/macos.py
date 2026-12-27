"""The macOS app window. Closing it quits the app, and it can be minimized."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .base import NoWindow


class MacWindow(NoWindow):
    def __init__(self) -> None:
        self.window: Any = None

    def run(self, new_url: Callable[[], str], debug: bool) -> None:
        import webview

        self.window = webview.create_window(
            "OpenFall", new_url(), width=1080, height=760, min_size=(420, 520)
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
        if self.window is None:
            return
        if needed:
            self.window.restore()
        self.window.on_top = needed

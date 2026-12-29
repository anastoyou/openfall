"""What the server can ask of a window."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class NoWindow:
    """Used when the interface runs without the desktop app, as in the tests."""

    can_float = False
    can_pin = False
    flyout = False  # Is it the small window now?
    send: Callable[[dict[str, Any]], None] = staticmethod(lambda event: None)
    has_page: Callable[[], bool] = staticmethod(lambda: False)  # Is the interface open?

    def run(
        self, new_url: Callable[[], str], debug: bool, hidden: bool = False
    ) -> None:
        """Show the interface, unless hidden, and wait until the user quits."""

    def show(self) -> None:
        pass

    def opened(self) -> None:
        """Told when the interface has opened."""

    def quit(self) -> None:
        pass

    def attention(self, needed: bool) -> None:
        """Stay visible while a question waits for the user."""

    def pin(self, on: bool) -> None:
        """Keep the window above others, because the user wants it there."""

    def working(self, on: bool) -> None:
        """Told when a task starts and ends."""

    def set_flyout(self, on: bool) -> None:
        pass

    def drag(self) -> None:
        pass

    def step_aside(self, x: int, y: int) -> None:
        pass

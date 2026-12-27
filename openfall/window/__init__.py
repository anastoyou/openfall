"""Where the interface is shown: an app window, or the user's browser on Linux."""

from __future__ import annotations

import sys

from .base import NoWindow


def create(in_browser: bool = False) -> NoWindow:
    if sys.platform == "win32" and not in_browser:
        from .windows import WindowsWindow

        return WindowsWindow()
    if sys.platform == "darwin" and not in_browser:
        from .macos import MacWindow

        return MacWindow()
    from .browser import BrowserWindow

    return BrowserWindow()


__all__ = ["NoWindow", "create"]

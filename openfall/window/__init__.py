"""Where the interface is shown: an app window, or the user's browser on Linux."""

from __future__ import annotations

import sys

from ..core.registry import ToolError
from .base import NoWindow


def create(in_browser: bool = False) -> NoWindow:
    if sys.platform == "win32" and not in_browser:
        from .windows import WindowsWindow

        return WindowsWindow()
    if sys.platform == "darwin" and not in_browser:
        from .macos import MacWindow

        return MacWindow()
    from .browser import BrowserWindow

    if sys.platform.startswith("linux"):
        from ..desktop.linux import is_wayland

        if not is_wayland():
            from .x11 import X11Window

            try:
                return X11Window()
            except ToolError:
                pass  # No desktop, so the page is opened from another computer
    return BrowserWindow()


__all__ = ["NoWindow", "create"]

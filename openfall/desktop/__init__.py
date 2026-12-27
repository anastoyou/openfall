"""Control of the desktop, with one implementation for each operating system."""

from __future__ import annotations

import sys

from .base import Box, Control, Desktop, Window


def _load() -> Desktop:
    if sys.platform == "win32":
        from .windows import WindowsDesktop

        return WindowsDesktop()
    if sys.platform == "darwin":
        from .macos import MacDesktop

        return MacDesktop()
    from .linux import LinuxDesktop

    return LinuxDesktop()


desktop = _load()

__all__ = ["Box", "Control", "Desktop", "Window", "desktop"]

"""Ctrl+Alt+Q stops the current task from anywhere, whichever app is in front."""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)

problem = ""  # Why the shortcut does not work, shown in Settings


def _watch_windows(stop: Callable[[], None]) -> None:
    import ctypes
    from ctypes import wintypes

    import win32con

    user32 = ctypes.WinDLL("user32")
    keys = win32con.MOD_CONTROL | win32con.MOD_ALT
    if not user32.RegisterHotKey(None, 1, keys, ord("Q")):
        raise OSError("another app already uses it")
    message = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        if message.message == win32con.WM_HOTKEY:
            stop()


def _watch_mac(stop: Callable[[], None]) -> None:
    """Key events reach a global monitor only after the user allowed Accessibility."""
    from AppKit import (
        NSEvent,
        NSEventMaskKeyDown,
        NSEventModifierFlagControl,
        NSEventModifierFlagOption,
    )
    from PyObjCTools import AppHelper

    wanted = NSEventModifierFlagControl | NSEventModifierFlagOption

    def pressed(event):
        if event.keyCode() == 12 and event.modifierFlags() & wanted == wanted:  # Q
            stop()

    AppHelper.callAfter(
        NSEvent.addGlobalMonitorForEventsMatchingMask_handler_, NSEventMaskKeyDown, pressed
    )


def _watch_linux(stop: Callable[[], None]) -> None:
    from .desktop.linux import is_wayland
    from .desktop.x11 import watch_shortcut

    if is_wayland():
        raise OSError("Wayland does not allow it")
    watch_shortcut(stop)


def watch(stop: Callable[[], None]) -> None:
    """Start listening. Without it, the Stop button still works."""
    work = {"win32": _watch_windows, "darwin": _watch_mac}.get(sys.platform, _watch_linux)

    def run() -> None:
        global problem
        try:
            work(stop)
        except Exception as exc:
            problem = f"Ctrl+Alt+Q does not work: {exc}."
            log.warning(problem)

    threading.Thread(target=run, daemon=True).start()

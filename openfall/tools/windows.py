"""Find, arrange and close windows."""

from __future__ import annotations

from typing import Literal

from openfall.core.permissions import Risk
from openfall.core.registry import tool
from openfall.desktop import desktop


@tool()
def list_windows() -> str:
    """List open windows from front to back, with the number other tools need.

    Each line has the number, "title", app and rectangle left,top,right,bottom.
    """
    rows = []
    for window in desktop.windows():
        row = f'{window.id} "{" ".join(window.title.split())}" {window.app}'
        row += " minimized" if window.minimized else " " + ",".join(map(str, window.box))
        rows.append(row + " active" if window.active else row)
    return "\n".join(rows) or "No windows are open."


@tool(risk=Risk.CHANGE)
def focus_window(window: int) -> str:
    """Bring a window to the front."""
    return f"Active window: {desktop.focus(window).title}"


@tool(risk=Risk.CHANGE)
def set_window_state(
    window: int, state: Literal["minimize", "maximize", "restore"]
) -> str:
    """Minimize, maximize or restore a window."""
    desktop.set_state(desktop.window(window), state)
    return f"Requested: {state}"


@tool(risk=Risk.CHANGE)
def move_window(window: int, x: int, y: int, width: int, height: int) -> str:
    """Move and resize a window, in screen pixels."""
    desktop.move(desktop.window(window), x, y, max(width, 100), max(height, 100))
    return f"Window rectangle: {tuple(desktop.window(window).box)}"


@tool(risk=Risk.CHANGE)
def close_window(window: int) -> str:
    """Ask a window to close. The app may first ask about unsaved work."""
    desktop.close(desktop.other_window(window))
    return "Close requested. Call list_windows to check whether it closed."

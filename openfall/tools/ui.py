"""Read and operate the controls inside apps through the accessibility service."""

from __future__ import annotations

import time
from typing import Any

from openfall.core.permissions import Risk
from openfall.core.registry import ToolError, tool
from openfall.desktop import Control, desktop

from .input import label_risk

MAX_ELEMENTS = 300
MAX_SECONDS = 15
MAX_ID = 40
_controls: dict[int, Control] = {}
_next_id = 1


def _label(control: Control) -> str:
    return f"{control.name} {control.identifier}".strip()


def _control(element: int) -> Control:
    if element not in _controls:
        raise ToolError("Unknown element. Call inspect_window again.")
    return _controls[element]


def _click_risk(arguments: dict[str, Any]) -> Risk:
    control = _controls.get(arguments["element"])
    return label_risk(_label(control) if control else "")


@tool()
def inspect_window(window: int, search: str = "") -> str:
    """List the buttons, fields, menus and text in a window, with element numbers.

    Each line has the number, type, "name", #id and center x,y. Numbers from an earlier
    call stop working after each new call. Use search to get a short list.
    """
    global _next_id
    root = desktop.other_window(window)
    _controls.clear()
    deadline = time.monotonic() + MAX_SECONDS
    rows: list[str] = []
    complete = True
    for control in desktop.controls(root):
        if len(rows) >= MAX_ELEMENTS or time.monotonic() > deadline:
            complete = False
            break
        text = f"{control.name} {control.kind} {control.identifier}"
        is_field = control.kind.casefold() in ("textfield", "textarea", "text", "entry")
        if not (control.name or control.identifier or is_field):
            continue
        if search.casefold() not in text.casefold():
            continue
        number, _next_id = _next_id, _next_id + 1
        _controls[number] = control
        row = f'{number} {control.kind} "{" ".join(control.name.split())[:200]}"'
        # Some apps use long internal names as ids. They matter only without a name.
        if control.identifier and (not control.name or len(control.identifier) <= MAX_ID):
            row += f" #{control.identifier[-MAX_ID:]}"
        row += " {},{}".format(*control.box.center)
        rows.append(row if control.enabled else row + " disabled")
    if not complete:
        rows.append("[The list is not complete. Use search.]")
    return "\n".join(rows) or "Nothing found."


@tool(risk=_click_risk)
def click_element(element: int) -> str:
    """Activate a control listed by inspect_window."""
    control = _control(element)
    if not control.enabled:
        raise ToolError("That control is disabled.")
    label = _label(control)[:100]
    if desktop.activate(control):
        return f"Activated {label}"
    x, y = control.box.center
    desktop.wait_for_user()
    desktop.require_other_at(x, y)
    desktop.click(x, y)
    return f"Clicked {label}"


@tool(risk=Risk.CHANGE)
def set_element_text(element: int, text: str) -> str:
    """Replace the text in a field listed by inspect_window."""
    desktop.set_text(_control(element), text)
    return "Text set"


@tool()
def read_element(element: int) -> str:
    """Read the full text or value of a control listed by inspect_window."""
    return desktop.read_text(_control(element))

"""See the screen, and click positions on what was seen."""

from __future__ import annotations

import io
from typing import Annotated, Any, Literal

import mss
from mss.exception import ScreenShotError
from PIL import Image
from pydantic import Field

from openfall.core.registry import ToolError, ToolResult, tool
from openfall.desktop import desktop

from .input import click_screen, label_risk

MAX_IMAGE_SIDE = 1600
Position = Annotated[int, Field(ge=0, le=1000)]
_last_area: dict[str, int] | None = None


def grab(area: dict[str, int] | None = None, monitor: int = 1) -> tuple[Any, Any, int]:
    """The picture of an area or monitor, the area itself, and how many monitors."""
    if desktop.limits:
        raise ToolError(desktop.limits)
    try:
        with mss.MSS() as capture:
            count = len(capture.monitors) - 1
            full = area or capture.monitors[max(1, min(monitor, count))]
            area = {key: full[key] for key in ("left", "top", "width", "height")}
            shot = capture.grab(area)
    except ScreenShotError as exc:
        raise ToolError(
            "The screen could not be captured. It may be locked, or the system has not "
            "allowed screen recording for OpenFall yet."
        ) from exc
    return Image.frombytes("RGB", shot.size, shot.rgb), area, count


def _window_area(number: int) -> dict[str, int]:
    window = desktop.window(number)
    if window.minimized:
        raise ToolError("That window is minimized. Call focus_window first.")
    with mss.MSS() as capture:
        screen = capture.monitors[0]
    left = max(window.box.left, screen["left"])
    top = max(window.box.top, screen["top"])
    right = min(window.box.right, screen["left"] + screen["width"])
    bottom = min(window.box.bottom, screen["top"] + screen["height"])
    if right <= left or bottom <= top:
        raise ToolError("That window is outside the visible screen.")
    return {"left": left, "top": top, "width": right - left, "height": bottom - top}


@tool()
def look_at_screen(
    window: Annotated[
        int, Field(description="Window to capture, or 0 for the main screen")
    ] = 0,
) -> ToolResult:
    """Take a screenshot to see what is visible.

    A window covered by another one is captured as it appears on the screen, so
    call focus_window first. Use click_screenshot to click something in the image.
    """
    global _last_area
    image, area, _ = grab(_window_area(window) if window else None)
    image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    _last_area = area
    return ToolResult(True, {"screen_area": area}, buffer.getvalue())


@tool(risk=lambda arguments: label_risk(arguments["target"]))
def click_screenshot(
    x: Annotated[Position, Field(description="0 is the left edge, 1000 the right")],
    y: Annotated[Position, Field(description="0 is the top edge, 1000 the bottom")],
    target: Annotated[str, Field(description="The visible label of what is clicked")],
    button: Literal["left", "right", "middle"] = "left",
    clicks: Annotated[int, Field(ge=1, le=3)] = 1,
) -> str:
    """Click a position in the latest screenshot, on a scale of 0 to 1000.

    Prefer click_element when inspect_window lists the control.
    """
    if _last_area is None:
        raise ToolError("Call look_at_screen first.")
    screen_x = _last_area["left"] + x * (_last_area["width"] - 1) // 1000
    screen_y = _last_area["top"] + y * (_last_area["height"] - 1) // 1000
    return click_screen(screen_x, screen_y, target, button, clicks)

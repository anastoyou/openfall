"""System information and settings."""

from __future__ import annotations

import platform
from datetime import datetime
from typing import Annotated, Any, Literal

import psutil
from pydantic import Field

from openfall.core.permissions import Risk
from openfall.core.registry import ToolError, tool
from openfall.desktop import desktop

Percent = Annotated[int, Field(ge=0, le=100)]


@tool()
def system_info() -> dict[str, Any]:
    """Get the date and time, system version, processor, memory, disks and battery."""
    memory = psutil.virtual_memory()
    # Some computers have no battery sensor at all
    battery = getattr(psutil, "sensors_battery", lambda: None)()
    disks = []
    for part in psutil.disk_partitions():
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        disks.append(
            {
                "drive": part.mountpoint,
                "free_gb": round(usage.free / 1024**3, 1),
                "total_gb": round(usage.total / 1024**3, 1),
            }
        )
    return {
        "now": datetime.now().astimezone().isoformat(timespec="seconds"),
        "system": platform.platform(),
        "computer": platform.node(),
        "cpu_percent": psutil.cpu_percent(0.3),
        "logical_processors": psutil.cpu_count(),
        "memory_used_percent": memory.percent,
        "memory_total_gb": round(memory.total / 1024**3, 1),
        "disks": disks[:20],
        "battery": battery
        and {"percent": round(battery.percent), "charging": battery.power_plugged},
        "started": datetime.fromtimestamp(psutil.boot_time()).isoformat(
            timespec="minutes"
        ),
    }


@tool()
def get_volume() -> dict[str, Any]:
    """Get the speaker volume."""
    percent, muted = desktop.volume()
    return {"percent": percent, "muted": muted}


@tool(risk=Risk.CHANGE)
def set_volume(percent: Percent, muted: bool = False) -> str:
    """Set the speaker volume."""
    desktop.set_volume(percent, muted)
    return f"Volume {percent}%" + (", muted" if muted else "")


@tool(risk=Risk.CHANGE)
def set_brightness(percent: Percent) -> str:
    """Set the screen brightness."""
    desktop.set_brightness(percent)
    return f"Brightness {percent}%"


@tool(risk=Risk.CHANGE)
def set_theme(theme: Literal["light", "dark"]) -> str:
    """Switch the system and its apps between light and dark mode."""
    desktop.set_theme(theme)
    return f"Theme set to {theme}"


@tool(risk=Risk.CHANGE)
def open_settings(
    page: Annotated[
        str, Field(description="One of: " + ", ".join(desktop.settings_pages))
    ],
) -> str:
    """Open a page of the system's settings app."""
    if page not in desktop.settings_pages:
        raise ToolError(f"Unknown page. Choose one of: {list(desktop.settings_pages)}")
    desktop.open_settings(page)
    return f"Opened {page} settings"


@tool(risk=Risk.SENSITIVE)
def read_clipboard() -> str:
    """Read text from the clipboard, which may contain private information."""
    return desktop.read_clipboard()


@tool(risk=Risk.CHANGE)
def write_clipboard(text: str) -> str:
    """Put text on the clipboard."""
    desktop.write_clipboard(text)
    return "Copied"


@tool()
def list_services(search: str = "") -> list[dict[str, str]]:
    """List system services and whether they are running."""
    return [
        row
        for row in desktop.services()
        if search.casefold() in f"{row['name']} {row['title']}".casefold()
    ]


@tool(risk=Risk.SENSITIVE)
def power_action(action: Literal["lock", "sleep", "restart", "shut_down"]) -> str:
    """Lock the computer, put it to sleep, restart it or shut it down."""
    return desktop.power(action)

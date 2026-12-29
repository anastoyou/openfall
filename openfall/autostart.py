"""Starts OpenFall when the user signs in, if they turned that on in Settings.

Every system has its own list of such programs, which the user can also change outside
OpenFall. So the choice is not saved in our settings: the system's list is asked each time.
All of this belongs to one user and needs no administrator rights.
"""

from __future__ import annotations

import logging
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path
from xml.parsers.expat import ExpatError

from .core.config import APP, MACOS, WINDOWS
from .core.errors import AgentError
from .update import Place, program_in

log = logging.getLogger(__name__)

HIDDEN = "--hidden"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Task Manager and Windows Settings keep here what the user turned off
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
MAX_RUN_LENGTH = 260  # Windows ignores longer commands
BUNDLE = "io.github.openfall"
DESKTOP_OFF = {"hidden=true", "x-gnome-autostart-enabled=false"}


def command() -> list[str]:
    """What starts this copy of the app without opening its window."""
    place = Place.find()
    if place.kind == "source":
        # With -P, files in the folder it is started in cannot replace parts of Python.
        if WINDOWS:
            python = Path(sys.executable).with_name("pythonw.exe")
            return [str(python), "-P", "-m", "openfall.background", HIDDEN]
        return [sys.executable, "-P", "-m", "openfall", HIDDEN]
    if place.kind == "app":  # Through the system, as if the user had opened it
        return ["/usr/bin/open", str(place.folder), "--args", HIDDEN]
    return [str(program_in(place.folder)), HIDDEN]


def is_on() -> bool:
    """Whether the system will start this copy. An entry for another copy does not count."""
    try:
        if WINDOWS:
            return _registry_has(command())
        if MACOS:
            return _agent_has(_agent_file(), command())
        return _entry_has(_entry_file(), command())
    except (OSError, ValueError, ExpatError, plistlib.InvalidFileException) as exc:
        log.warning("Could not read what starts with the computer: %s", exc)
        return False


def turn(on: bool) -> None:
    try:
        if WINDOWS:
            _write_registry(command() if on else None)
        elif MACOS:
            _write_file(_agent_file(), _agent(command()) if on else None)
        else:
            _write_file(_entry_file(), _entry(command()) if on else None)
    except OSError as exc:
        raise AgentError(f"The system did not allow this change: {exc}") from exc
    log.info("Starting with the computer was turned %s", "on" if on else "off")


def _write_file(path: Path, content: bytes | None) -> None:
    if content is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_bytes(content)
    part.chmod(0o644)  # macOS ignores a file that others may change
    part.replace(path)


# Windows: a value in the user's part of the registry


def _registry_value(key: str) -> str | bytes | None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as opened:
            return winreg.QueryValueEx(opened, APP)[0]
    except FileNotFoundError:
        return None


def _registry_has(wanted: list[str]) -> bool:
    found, approved = _registry_value(RUN), _registry_value(APPROVED)
    if isinstance(approved, bytes) and approved and approved[0] % 2:
        return False  # An odd first byte means that the user turned it off there
    line = subprocess.list2cmdline(wanted)
    return isinstance(found, str) and found.casefold() == line.casefold()


def _write_registry(wanted: list[str] | None) -> None:
    import winreg

    if wanted is not None:
        line = subprocess.list2cmdline(wanted)
        if len(line) > MAX_RUN_LENGTH:
            raise AgentError(
                "Windows cannot start OpenFall from a folder with such a long path. Move "
                "it to a shorter one, then try again."
            )
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as opened:
            winreg.SetValueEx(opened, APP, 0, winreg.REG_SZ, line)
    for key in (APPROVED,) if wanted is not None else (RUN, APPROVED):
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE
            ) as opened:
                winreg.DeleteValue(opened, APP)
        except FileNotFoundError:
            pass


# macOS: a launch agent. The system reads it at the next login


def _agent_file() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{BUNDLE}.plist"


def _agent(wanted: list[str]) -> bytes:
    if any("/AppTranslocation/" in part or part.startswith("/Volumes/") for part in wanted):
        raise AgentError(
            "OpenFall runs from a place that is gone after a restart. Move it to the "
            "Applications folder and open it there, then try again."
        )
    return plistlib.dumps(
        {
            "Label": BUNDLE,
            "ProgramArguments": wanted,
            "RunAtLoad": True,
            "ProcessType": "Interactive",
            # The name that System Settings shows for it
            "AssociatedBundleIdentifiers": BUNDLE,
        }
    )


def _agent_has(path: Path, wanted: list[str]) -> bool:
    if not path.exists():
        return False
    agent = plistlib.loads(path.read_bytes())
    if not isinstance(agent, dict) or agent.get("Disabled"):
        return False
    return agent.get("ProgramArguments") == wanted


# Linux: a desktop entry, which GNOME, KDE, Xfce and most other desktops start


def _entry_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "autostart" / "openfall.desktop"


def _exec(wanted: list[str]) -> str:
    """Desktop entries have quoting rules of their own."""
    parts = []
    for part in wanted:
        if not re.fullmatch(r"[\w@+=:,./-]+", part):
            part = '"' + re.sub(r'(["`$\\])', r"\\\1", part) + '"'
        parts.append(part)
    return " ".join(parts).replace("\\", "\\\\")  # As in every value of such a file


def _entry(wanted: list[str]) -> bytes:
    if re.search(r"[%\\\n]", wanted[0]):  # Desktops ignore these, even if quoted
        raise AgentError(
            "Linux desktops cannot start OpenFall from a folder with % or \\ in its path. "
            "Move it to another one, then try again."
        )
    lines = (
        "[Desktop Entry]",
        "Type=Application",
        "Name=OpenFall",
        "Comment=Tell your computer what to do",
        f"Exec={_exec(wanted)}",
        f"TryExec={wanted[0]}",  # Ignored once OpenFall is removed
        "Terminal=false",
    )
    return ("\n".join(lines) + "\n").encode()


def _entry_has(path: Path, wanted: list[str]) -> bool:
    if not path.exists():
        return False
    lines = path.read_text(encoding="utf-8").splitlines()
    if DESKTOP_OFF & {line.replace(" ", "").casefold() for line in lines}:
        return False  # Turned off in the settings of the desktop
    return f"Exec={_exec(wanted)}" in lines

"""File and folder management."""

from __future__ import annotations

import io
import os
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from openfall.core.attachments import uploads_folder
from openfall.core.config import data_dir
from openfall.core.memory import MemoryStore
from openfall.core.permissions import Risk
from openfall.core.registry import ToolError, ToolResult, tool
from openfall.desktop import desktop

PRIVATE_NAMES = {
    ".ssh", ".aws", ".gnupg", ".env", ".netrc", ".claude", ".kube", "credentials",
    "login data", "keychains",
}
# Files and folders whose content runs by itself
STARTUP_NAMES = {
    "startup", "autostart", "launchagents", ".bashrc", ".bash_profile", ".profile",
    ".zshrc", ".zprofile", ".zshenv",
}
MAX_READ_BYTES = 200_000
IMAGE_SIDE = 1568  # AI services make larger pictures smaller


def _path(value: str) -> Path:
    path = Path(os.path.expandvars(os.path.expanduser(value)))
    if not path.is_absolute():
        raise ToolError("Use a full path. user_folders lists the common ones.")
    return path.resolve()


def _existing(value: str) -> Path:
    path = _path(value)
    if not path.exists():
        raise ToolError(f"Not found: {path}")
    return path


def _names(path: Path) -> set[str]:
    return {part.casefold() for part in path.parts}


def _is_protected(path: Path) -> bool:
    """Places where a change could affect the system, startup or this app's safety."""
    if uploads_folder().resolve() in path.parents:
        return False  # Copies that the user attached to a chat
    roots = [data_dir().resolve(), *(Path(root).resolve() for root in desktop.protected)]
    if any(path.is_relative_to(root) for root in roots):
        return True
    return bool(_names(path) & STARTUP_NAMES)


def _read_risk(arguments: dict[str, Any]) -> Risk:
    is_private = _names(_path(arguments["path"])) & PRIVATE_NAMES
    return Risk.SENSITIVE if is_private else Risk.SAFE


def _write_risk(arguments: dict[str, Any]) -> Risk:
    path = _path(arguments["path"])
    if path.exists() or _is_protected(path) or _names(path) & PRIVATE_NAMES:
        return Risk.SENSITIVE
    return Risk.CHANGE


def _transfer_risk(arguments: dict[str, Any]) -> Risk:
    paths = (_path(arguments["source"]), _path(arguments["destination"]))
    risky = any(_is_protected(path) or _names(path) & PRIVATE_NAMES for path in paths)
    return Risk.SENSITIVE if risky else Risk.CHANGE


def _change(number: int) -> dict[str, Any]:
    """A change by its number. 0 stands for the newest one that is not undone."""
    for row in MemoryStore().changes():
        if row["id"] == number or not (number or row["undone"]):
            return row
    raise ToolError("There is no such change to undo. list_file_changes shows them.")


def _undo_risk(arguments: dict[str, Any]) -> Risk:
    row = _change(arguments["change"])
    paths = [_path(row["before"])]
    if row["kind"] == "moved":
        paths.append(_path(row["now"]))
    risky = any(_is_protected(path) or _names(path) & PRIVATE_NAMES for path in paths)
    return Risk.SENSITIVE if risky else Risk.CHANGE


def _new_destination(source: Path, destination: str) -> Path:
    target = _path(destination)
    if target.is_dir():
        target = target / source.name
    if target.exists():
        raise ToolError(f"Already exists: {target}")
    if source.is_dir() and target.is_relative_to(source):
        raise ToolError("A folder cannot be placed inside itself.")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


@tool()
def user_folders() -> dict[str, str]:
    """Get the real paths of Desktop, Documents, Downloads and similar folders."""
    return desktop.folders()


@tool()
def list_folder(path: str) -> dict[str, Any]:
    """List the files and folders inside a folder (up to 500)."""
    folder = _existing(path)
    if not folder.is_dir():
        raise ToolError("That is a file, not a folder.")
    rows = []
    entries = sorted(folder.iterdir(), key=lambda e: e.name.casefold())
    for entry in entries[:500]:
        try:
            details = entry.stat()
        except OSError:
            continue
        rows.append(
            {
                "name": entry.name,
                "folder": entry.is_dir(),
                "bytes": details.st_size,
                "modified": datetime.fromtimestamp(details.st_mtime).isoformat(
                    timespec="minutes"
                ),
            }
        )
    return {"path": str(folder), "total": len(entries), "items": rows}


@tool()
def find_files(folder: str, name_contains: str) -> dict[str, Any]:
    """Search a folder and its subfolders by name (up to 100 results)."""
    root = _existing(folder)
    wanted = name_contains.casefold()
    deadline = time.monotonic() + 40
    found: list[str] = []
    for current, folders, files in os.walk(root):
        for name in folders + files:
            if wanted in name.casefold():
                found.append(os.path.join(current, name))
                if len(found) == 100:
                    return {"results": found, "complete": False}
        if time.monotonic() > deadline:
            return {"results": found, "complete": False}
    return {"results": found, "complete": True}


@tool(risk=_read_risk)
def read_text_file(path: str) -> dict[str, Any]:
    """Read a text file."""
    file = _existing(path)
    if not file.is_file():
        raise ToolError("That is a folder, not a file.")
    with file.open("rb") as stream:
        data = stream.read(MAX_READ_BYTES + 1)
    truncated = len(data) > MAX_READ_BYTES
    data = data[:MAX_READ_BYTES]
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", errors="replace")
    elif b"\0" in data:
        raise ToolError("That is not a text file.")
    else:
        text = data.decode("utf-8-sig", errors="replace")
    return {"text": text, "truncated": truncated}


@tool(risk=_read_risk)
def view_image(path: str) -> ToolResult:
    """Look at a picture file."""
    file = _existing(path)
    try:
        with Image.open(file) as picture:
            size = picture.size
            picture.thumbnail((IMAGE_SIDE, IMAGE_SIDE))
            buffer = io.BytesIO()
            ImageOps.exif_transpose(picture).convert("RGB").save(buffer, "PNG")
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ToolError("That is not a picture that can be opened.") from exc
    return ToolResult(True, {"width": size[0], "height": size[1]}, buffer.getvalue())


@tool(risk=_read_risk)
def send_file(path: str) -> ToolResult:
    """Show a file in the chat, where the user can save it, also on their phone.

    Only files that the user asked for. Put several files or a folder in a zip file first.
    """
    file = _existing(path)
    if not file.is_file():
        raise ToolError("That is a folder. Put it in a zip file, then send that.")
    return ToolResult(True, f"The user now sees {file.name} in the chat.", file=str(file))


@tool(risk=_write_risk)
def write_text_file(path: str, text: str) -> str:
    """Create a text file, or replace all the text in an existing one."""
    file = _path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return f"Saved {file}"


@tool(risk=_write_risk)
def create_folder(path: str) -> str:
    """Create a folder."""
    folder = _path(path)
    folder.mkdir(parents=True, exist_ok=True)
    return f"Folder ready: {folder}"


@tool(risk=_transfer_risk, timeout=600)
def copy_item(source: str, destination: str) -> str:
    """Copy a file or folder. Never overwrites."""
    item = _existing(source)
    target = _new_destination(item, destination)
    if item.is_dir():
        shutil.copytree(item, target, symlinks=True)
    else:
        shutil.copy2(item, target)
    return f"Copied to {target}"


@tool(risk=_transfer_risk, timeout=600)
def move_item(source: str, destination: str) -> ToolResult:
    """Move or rename a file or folder. Never overwrites. Can be undone."""
    item = _existing(source)
    target = _new_destination(item, destination)
    shutil.move(item, target)
    change = MemoryStore().add_change("moved", item, target)
    return ToolResult(True, f"Moved to {target}", change=change)


@tool(risk=Risk.SENSITIVE, timeout=300)
def delete_item(path: str) -> ToolResult:
    """Move a file or folder to the Recycle Bin or Trash. Can be undone."""
    item = _existing(path)
    home = Path.home().resolve()
    if item == Path(item.anchor) or home.is_relative_to(item) or _is_protected(item):
        raise ToolError("That location is protected and cannot be deleted.")
    place = desktop.trash(item)
    change = MemoryStore().add_change("deleted", item, place)
    text = f"Moved to the trash: {item}" if place else (
        f"Deleted: {item}. It was not found in the trash, so this cannot be undone."
    )
    return ToolResult(True, text, change=change)


@tool()
def list_file_changes() -> list[dict[str, Any]]:
    """The last 50 changes by move_item and delete_item, newest first."""
    return [
        {"change": row["id"], "kind": row["kind"], "from": row["before"],
         "to": row["now"] if row["kind"] == "moved" else "trash",
         "time": row["created"][:16], "undone": bool(row["undone"])}
        for row in MemoryStore().changes()[:50]
    ]


@tool(risk=_undo_risk, timeout=600)
def undo_file_change(change: int = 0) -> str:
    """Put a moved, renamed or deleted file or folder back where it was. Never overwrites.

    0 undoes the newest change. Undo several changes one by one, the newest first.
    """
    row = _change(change)
    before, now = _path(row["before"]), Path(row["now"])
    deleted = row["kind"] == "deleted"
    if row["undone"]:
        raise ToolError("That was already undone.")
    if not row["now"]:
        raise ToolError(f"{before.name} did not go to the trash, so it cannot be put back.")
    if os.path.lexists(before):
        raise ToolError(f"Not undone, because something else is there now: {before}")
    if not os.path.lexists(now):
        if deleted:
            raise ToolError(
                f"{before.name} is no longer in the trash, so it cannot be put back."
            )
        raise ToolError(f"{before.name} is no longer at {now}, so it cannot be put back.")
    try:
        before.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(now, before)
    except OSError as exc:
        reason = exc.strerror or exc
        if deleted:
            raise ToolError(
                f"{before.name} could not be put back: {reason}. Restore it in the trash "
                "yourself."
            ) from exc
        raise ToolError(f"{before.name} could not be put back: {reason}.") from exc
    MemoryStore().mark_undone(row["id"])
    if deleted:
        desktop.forget_trashed(now)
    return f"Put back: {before}"

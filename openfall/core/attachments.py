"""Files in a chat: those the user attaches, and those the assistant sends.

An attached file is copied into this app's folder and deleted with its chat. A file that the
assistant sends stays where it is.
"""

from __future__ import annotations

import re
import secrets
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .config import data_dir
from .errors import AgentError

MAX_BYTES = 100_000_000  # Cloudflare's limit for one request from a phone
MAX_FILES = 10
MAX_PREVIEW_BYTES = 10_000_000
# Pictures that a browser can show without running anything in them
PICTURES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp",
}
RESERVED = {"con", "prn", "aux", "nul"}  # Names that Windows keeps for devices
RESERVED |= {f"{name}{i}" for name in ("com", "lpt") for i in range(10)}
# Also the signs that change the direction of writing, which can hide an ending
UNSAFE = re.compile(
    r'[<>:"|?*\x00-\x1f\x7f-\x9f\u200e\u200f\u2028-\u202e\u2066-\u2069]'
)
# Part of the message, so that every AI learns where the files are
MARK = "\n\n[The user attached these files:]\n"


def uploads_folder() -> Path:
    return data_dir() / "files"


def clean_name(name: str) -> str:
    """A safe file name. It keeps its letters in any language, and its ending."""
    name = re.split(r"[\\/]", unquote(name))[-1]
    name = UNSAFE.sub("_", name).strip(" .")
    path = Path(name)
    suffix = path.suffix[:20]
    stem = name[: len(name) - len(path.suffix)][:100].strip(" .") or "file"
    if stem.split(".")[0].casefold() in RESERVED:
        stem = "_" + stem
    return stem + suffix


async def save_upload(name: str, chunks: AsyncIterator[bytes]) -> tuple[str, Path]:
    """Copy a file into this app's folder. Returns its id and its place."""
    identifier = secrets.token_urlsafe(12)
    folder = uploads_folder() / identifier
    path = folder / clean_name(name)
    size = 0
    try:
        folder.mkdir(parents=True)
        with path.open("xb") as file:
            async for chunk in chunks:
                size += len(chunk)
                if size > MAX_BYTES:
                    raise AgentError("That file is too large. The limit is 100 MB.")
                file.write(chunk)
    except OSError as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise AgentError("The file could not be saved. The disk may be full.") from exc
    except BaseException:  # Also when the phone goes away in the middle
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return identifier, path


def remove_upload(path: str) -> None:
    """Delete an attached file. Never touches a file anywhere else."""
    folder = Path(path).parent
    if folder.parent == uploads_folder():
        shutil.rmtree(folder, ignore_errors=True)


def with_files(text: str, paths: list[str]) -> str:
    return text + MARK + "\n".join(f"- {path}" for path in paths) if paths else text


def split_files(content: str) -> tuple[str, list[str]]:
    text, mark, rest = content.rpartition(MARK)
    if not mark:
        return content, []
    return text, [line.removeprefix("- ") for line in rest.splitlines()]


def describe(row: dict[str, Any]) -> dict[str, Any]:
    """What the interface may know about a file."""
    picture = Path(row["name"]).suffix.lower() in PICTURES
    return {
        "id": row["id"], "name": row["name"], "size": row["size"],
        "picture": picture and row["size"] <= MAX_PREVIEW_BYTES,
    }

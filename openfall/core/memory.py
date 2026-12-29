"""Long-term memory and conversation history in a local SQLite database."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .attachments import split_files
from .config import data_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY, text TEXT NOT NULL UNIQUE, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY, title TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    conversation INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS checkpoints (
    conversation INTEGER PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
    summary TEXT NOT NULL, covered INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
    conversation INTEGER PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
    session TEXT NOT NULL, seen INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    conversation INTEGER REFERENCES conversations(id) ON DELETE CASCADE,
    call TEXT NOT NULL, name TEXT NOT NULL, path TEXT NOT NULL, size INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation INTEGER REFERENCES conversations(id) ON DELETE CASCADE,
    call TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL, before TEXT NOT NULL,
    now TEXT NOT NULL, created TEXT NOT NULL, undone INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS messages_by_conversation ON messages(conversation, id);
"""
MAX_CHANGES = 1000


def _words(text: str) -> list[str]:
    # Split on spaces and punctuation only: \w would break the vowel signs of Indian
    # languages.
    return [word for word in re.split(r"[\s.,;:!?\"'()]+", _plain(text)) if word]


def _plain(text: str) -> str:
    """The same letters look the same, however they were typed."""
    return unicodedata.normalize("NFKC", text).casefold()


def _around(text: str, word: str, length: int = 90) -> str:
    """The part of a text with this word, for the list of results."""
    text = " ".join(text.split())
    start = max(0, _plain(text).find(word) - length // 3)
    part = text[start : start + length].strip()
    before, after = "…" if start else "", "…" if start + length < len(text) else ""
    return before + part + after


def _now() -> str:
    return datetime.now(UTC).isoformat()


class MemoryStore:
    """Opens a connection per operation, so any thread may use it."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or data_dir() / "memory.db"
        with self._connect() as db:
            db.executescript(SCHEMA)
            columns = db.execute("PRAGMA table_info(conversations)")
            if "source" not in {row["name"] for row in columns}:  # Chats from before 0.4.0
                db.execute(
                    "ALTER TABLE conversations "
                    "ADD COLUMN source TEXT NOT NULL DEFAULT 'computer'"
                )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def remember(self, text: str) -> int:
        text = text.strip()
        if not text:
            raise ValueError("There is nothing to remember")
        with self._connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO memories (text, created) VALUES (?, ?)",
                (text, _now()),
            )
            row = db.execute("SELECT id FROM memories WHERE text = ?", (text,))
            return row.fetchone()["id"]

    def recall(self, search: str = "", limit: int = 20) -> list[dict[str, Any]]:
        """Best matches first. Without search words, the newest memories."""
        with self._connect() as db:
            rows = [
                dict(row) for row in db.execute("SELECT * FROM memories ORDER BY id DESC")
            ]
        words = _words(search)
        if words:
            scored = [
                (sum(word in _plain(row["text"]) for word in words), row)
                for row in rows
            ]
            scored.sort(key=lambda pair: -pair[0])
            rows = [row for score, row in scored if score]
        return rows[:limit]

    def forget(self, memory: int) -> bool:
        with self._connect() as db:
            return db.execute("DELETE FROM memories WHERE id = ?", (memory,)).rowcount > 0

    def new_conversation(self, title: str, source: str = "computer") -> int:
        """The source is where the chat was started: "computer" or "phone"."""
        with self._connect() as db:
            return db.execute(
                "INSERT INTO conversations (title, updated, source) VALUES (?, ?, ?)",
                (title.strip()[:80] or "New chat", _now(), source),
            ).lastrowid

    def conversations(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM conversations ORDER BY updated DESC, id DESC")
            return [dict(row) for row in rows]

    def search(self, text: str, limit: int = 50) -> list[dict[str, Any]]:
        """Chats with all these words in the title or in one message, newest first.

        What tools returned is left out, because it is long and nobody wrote it.
        """
        words = _words(text)
        if not words:
            return []
        found: dict[int, str] = {}
        with self._connect() as db:
            rows = db.execute(
                "SELECT conversation, json_extract(data, '$.content') AS content "
                "FROM messages WHERE json_extract(data, '$.role') IN ('user', 'assistant') "
                "ORDER BY id"
            )
            for row in rows:
                said, files = split_files(row["content"] or "")
                said = " ".join([said, *(re.split(r"[\\/]", path)[-1] for path in files)])
                plain = _plain(said)
                if all(word in plain for word in words):
                    found[row["conversation"]] = _around(said, words[0])
        return [
            {**chat, "found": found.get(chat["id"], "")}
            for chat in self.conversations()
            if chat["id"] in found or all(word in _plain(chat["title"]) for word in words)
        ][:limit]

    def add_message(self, conversation: int, message: dict[str, Any]) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO messages (conversation, data) VALUES (?, ?)",
                (conversation, json.dumps(message, ensure_ascii=False)),
            )
            db.execute(
                "UPDATE conversations SET updated = ? WHERE id = ?",
                (_now(), conversation),
            )

    def messages(self, conversation: int) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT data FROM messages WHERE conversation = ? ORDER BY id",
                (conversation,),
            )
            return [json.loads(row["data"]) for row in rows]

    # Files. The call is the tool call that sent the file, or empty for an attached one.

    def add_file(
        self, identifier: str, path: Path, conversation: int | None = None, call: str = ""
    ) -> dict[str, Any]:
        row = (identifier, conversation, call, path.name, str(path), path.stat().st_size)
        with self._connect() as db:
            db.execute("INSERT INTO files VALUES (?, ?, ?, ?, ?, ?)", row)
        return self.file(identifier)

    def file(self, identifier: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM files WHERE id = ?", (identifier,)).fetchone()
        return dict(row) if row else None

    def files(self, conversation: int | None) -> list[dict[str, Any]]:
        """The files of a chat. None stands for those that were never sent."""
        with self._connect() as db:
            query = "SELECT * FROM files WHERE conversation IS ?"
            rows = db.execute(query, (conversation,))
            return [dict(row) for row in rows]

    def attach(self, identifiers: list[str], conversation: int) -> None:
        with self._connect() as db:
            db.executemany(
                "UPDATE files SET conversation = ? WHERE id = ?",
                [(conversation, identifier) for identifier in identifiers],
            )

    def forget_file(self, identifier: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM files WHERE id = ?", (identifier,))

    # Files that were moved or deleted, so that this can be undone

    def add_change(self, kind: str, before: Path, now: Path | None) -> int:
        """The kind is "moved" or "deleted", and now is where the file is after it."""
        with self._connect() as db:
            identifier = db.execute(
                "INSERT INTO changes (kind, before, now, created) VALUES (?, ?, ?, ?)",
                (kind, str(before), str(now or ""), _now()),
            ).lastrowid
            db.execute("DELETE FROM changes WHERE id <= ?", (identifier - MAX_CHANGES,))
        return identifier

    def link_change(self, identifier: int, conversation: int, call: str) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE changes SET conversation = ?, call = ? WHERE id = ?",
                (conversation, call, identifier),
            )

    def changes(self, conversation: int | None = None) -> list[dict[str, Any]]:
        """Newest first, of one chat or of all."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM changes WHERE ?1 IS NULL OR conversation = ?1 "
                "ORDER BY id DESC", (conversation,),
            )
            return [dict(row) for row in rows]

    def mark_undone(self, identifier: int) -> None:
        with self._connect() as db:
            db.execute("UPDATE changes SET undone = 1 WHERE id = ?", (identifier,))

    def checkpoint(self, conversation: int) -> tuple[str, int]:
        """The summary of the oldest messages, and how many messages it covers."""
        with self._connect() as db:
            row = db.execute(
                "SELECT summary, covered FROM checkpoints WHERE conversation = ?",
                (conversation,),
            ).fetchone()
        return (row["summary"], row["covered"]) if row else ("", 0)

    def save_checkpoint(self, conversation: int, summary: str, covered: int) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO checkpoints VALUES (?, ?, ?)",
                (conversation, summary, covered),
            )

    def session(self, conversation: int) -> tuple[str, int]:
        """Claude Code's id for this chat, and how many messages it has seen."""
        with self._connect() as db:
            row = db.execute(
                "SELECT session, seen FROM sessions WHERE conversation = ?",
                (conversation,),
            ).fetchone()
        return (row["session"], row["seen"]) if row else ("", 0)

    def start_session(self, conversation: int, session: str) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO sessions VALUES (?, ?, 0) "
                "ON CONFLICT(conversation) DO UPDATE SET session = excluded.session",
                (conversation, session),
            )

    def mark_seen(self, conversation: int) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE sessions SET seen = (SELECT COUNT(*) FROM messages "
                "WHERE messages.conversation = sessions.conversation) "
                "WHERE conversation = ?",
                (conversation,),
            )

    def delete_conversation(self, conversation: int) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM conversations WHERE id = ?", (conversation,))
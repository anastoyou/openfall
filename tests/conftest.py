"""Tests never touch the user's real chats, settings or AI."""

import os

import pytest

from openfall import connections, remote
from openfall.core import devices
from openfall.core.registry import ToolError
from openfall.tools.screen import grab


@pytest.fixture(autouse=True)
def own_folder(tmp_path_factory, monkeypatch):
    if "OPENFALL_DATA_DIR" not in os.environ:
        monkeypatch.setenv("OPENFALL_DATA_DIR", str(tmp_path_factory.mktemp("data")))


class PasswordStore:
    """In place of the user's own."""

    def __init__(self):
        self.saved = {}

    def get_password(self, app, name):
        return self.saved.get(name)

    def set_password(self, app, name, text):
        self.saved[name] = text

    def delete_password(self, app, name):
        self.saved.pop(name, None)


@pytest.fixture(autouse=True)
def password_store(monkeypatch):
    store = PasswordStore()
    for module in (devices, connections):
        monkeypatch.setattr(module, "keyring", store)
    return store


@pytest.fixture(autouse=True)
def notes(monkeypatch):
    """What would be left at the relay. Tests never use the real one."""
    left = []
    monkeypatch.setattr(remote, "leave_note", lambda *note: left.append(note))
    return left


@pytest.fixture
def screen():
    """For tests that need a visible desktop."""
    try:
        grab()
    except (ToolError, OSError) as exc:
        if os.environ.get("OPENFALL_NEEDS_SCREEN"):
            raise
        pytest.skip(f"No screen: {exc}")

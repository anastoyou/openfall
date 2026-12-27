"""Tests never touch the user's real chats, settings or AI."""

import os

import pytest

from openfall.core.registry import ToolError
from openfall.tools.screen import grab


@pytest.fixture(autouse=True)
def own_folder(tmp_path_factory, monkeypatch):
    if "OPENFALL_DATA_DIR" not in os.environ:
        monkeypatch.setenv("OPENFALL_DATA_DIR", str(tmp_path_factory.mktemp("data")))


@pytest.fixture
def screen():
    """For tests that need a visible desktop."""
    try:
        grab()
    except (ToolError, OSError) as exc:
        if os.environ.get("OPENFALL_NEEDS_SCREEN"):
            raise
        pytest.skip(f"No screen: {exc}")

import asyncio
import time
import uuid

import pytest

from openfall.brain.api import tool_schema
from openfall.core import config
from openfall.core.errors import AgentError
from openfall.core.permissions import PermissionGate, Risk
from openfall.core.registry import ToolError, ToolRegistry, tool


@tool()
def add(a: int, b: int = 2) -> int:
    """Add two numbers."""
    return a + b


@tool(risk=Risk.SENSITIVE)
def erase() -> str:
    """Pretend to erase something."""
    return "erased"


@tool()
def fail() -> None:
    """Always fail."""
    raise ToolError("window not found")


@tool(timeout=0.1)
def hang() -> None:
    """Take too long."""
    time.sleep(0.5)


@pytest.fixture
def registry():
    result = ToolRegistry()
    for function in (add, erase, fail, hang):
        result.add(function)
    yield result
    result.close()


def run(registry, name, arguments=None, gate=None):
    return asyncio.run(registry.run(name, arguments or {}, gate or PermissionGate()))


def test_runs_tool_and_builds_schema(registry):
    assert run(registry, "add", {"a": 1}).content == 3
    schema = tool_schema(registry.get("add"))["function"]
    assert schema["parameters"]["required"] == ["a"]


def test_bad_calls_are_reported(registry):
    assert not run(registry, "add", {"a": "x"}).ok
    assert not run(registry, "add", {"a": 1, "extra": 1}).ok
    assert not run(registry, "missing").ok
    assert run(registry, "fail").content == "window not found"


def test_sensitive_tool_needs_approval(registry):
    async def approve(_):
        return True

    assert not run(registry, "erase").ok
    assert run(registry, "erase", gate=PermissionGate(approve)).content == "erased"


def test_ask_changes_mode():
    assert not PermissionGate().needs_approval(Risk.CHANGE)
    assert PermissionGate(mode="ask_changes").needs_approval(Risk.CHANGE)


def test_full_control_never_asks(registry):
    gate = PermissionGate(mode="allow_all")
    assert run(registry, "erase", gate=gate).content == "erased"


def test_recovers_after_timeout(registry):
    assert not run(registry, "hang").ok
    assert run(registry, "add", {"a": 1}).ok


def test_emergency_stop(registry):
    registry.stop_event.set()
    assert not run(registry, "add", {"a": 1}).ok


def test_broken_plugin_does_not_block_others(tmp_path):
    (tmp_path / "broken.py").write_text("raise RuntimeError('bad')", encoding="utf-8")
    (tmp_path / "good.py").write_text(
        "from openfall.core.registry import tool\n\n"
        "@tool()\ndef greet(name: str) -> str:\n"
        '    """Greet in Malayalam."""\n'
        "    return 'നമസ്കാരം ' + name\n",
        encoding="utf-8",
    )
    registry = ToolRegistry()
    assert list(registry.load_plugins(tmp_path)) == ["broken.py"]
    assert run(registry, "greet", {"name": "Anu"}).content == "നമസ്കാരം Anu"
    registry.close()


def test_settings_round_trip(tmp_path):
    path = tmp_path / "settings.json"
    config.Settings(provider="ollama", max_steps=5).save(path)
    assert config.Settings.load(path).provider == "ollama"
    path.write_text("not json", encoding="utf-8")
    assert config.Settings.load(path) == config.Settings()


def test_api_key_round_trip():
    provider = f"test-{uuid.uuid4().hex}"
    try:
        try:
            config.set_api_key(provider, "secret-value")
        except AgentError:
            pytest.skip("This computer has no password store")
        assert config.get_api_key(provider) == "secret-value"
    finally:
        config.delete_api_key(provider)
    assert config.get_api_key(provider) == ""


def test_keys_are_found_in_the_environment(monkeypatch):
    monkeypatch.setattr(config, "stored_key", lambda _: "")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", " from-environment ")
    assert config.get_api_key("gemini") == "from-environment"
    monkeypatch.setattr(config, "stored_key", lambda _: "typed-in")
    assert config.get_api_key("gemini") == "typed-in"


@pytest.mark.parametrize(
    ("system", "expected"),
    [("ml-IN", ["ml-IN", "en-US"]), ("de_AT.UTF-8", ["de-DE", "en-US"]),
     ("en-KW", ["en-US"]), ("en_GB.UTF-8", ["en-GB"]), ("C", ["en-US"]), ("", ["en-US"])],
)
def test_speech_follows_the_system_language(monkeypatch, system, expected):
    monkeypatch.setattr(config, "_system_locale", lambda: system)
    assert config.spoken_languages(config.Settings()) == expected
    assert config.spoken_languages(config.Settings(language="fr-FR")) == ["fr-FR", "en-US"]


def test_a_tool_error_in_the_risk_check_is_an_answer_and_not_a_question():
    def risk(_):
        raise ToolError("that window has closed")

    @tool(risk=risk)
    def click_it() -> str:
        """Click."""
        return "clicked"

    async def never(_):
        raise AssertionError("The user was asked")

    registry = ToolRegistry()
    registry.add(click_it)
    result = run(registry, "click_it", gate=PermissionGate(never))
    assert not result.ok and result.content == "that window has closed"
    registry.close()

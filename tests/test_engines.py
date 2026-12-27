"""Test how OpenFall finds an AI by itself."""

import asyncio

import pytest

from openfall.brain import claude_code, engines
from openfall.core.config import Settings
from openfall.core.errors import AgentError


@pytest.fixture
def computer(monkeypatch):
    """A computer without any AI. Tests add what they need."""

    class Computer:
        program = ""
        signed_in = False
        keys: dict = {}
        ollama = ""

    found = Computer()

    async def signed_in(_):
        return found.signed_in

    async def ollama():
        return found.ollama

    async def models(engine):
        return ["claude-sonnet-4-5", "claude-sonnet-5-6", "claude-sonnet-5-6-20261001",
                "claude-opus-5-6", "gpt-5", "gpt-6.1", "gpt-6.1-mini", "gpt-image-9"]

    monkeypatch.setattr(claude_code, "find_program", lambda: found.program)
    monkeypatch.setattr(claude_code, "signed_in", signed_in)
    monkeypatch.setattr(engines, "get_api_key", lambda name: found.keys.get(name, ""))
    monkeypatch.setattr(engines, "_ollama_model", ollama)
    monkeypatch.setattr(engines, "_model_names", models)
    engines.forget()
    yield found
    engines.forget()


def choose(**settings):
    return asyncio.run(engines.choose(Settings(**settings)))


def test_nothing_found(computer):
    with pytest.raises(AgentError, match="No AI was found"):
        choose()


def test_the_order_of_the_automatic_choice(computer):
    computer.ollama = "qwen:8b"
    assert choose().provider == "ollama" and choose().model == "qwen:8b"
    computer.keys = {"openai": "k"}
    assert (choose().provider, choose().model) == ("openai", "gpt-6.1")
    computer.keys = {"openai": "k", "anthropic": "k"}
    assert (choose().provider, choose().model) == ("anthropic", "claude-sonnet-5-6")
    computer.program = "/bin/claude"  # Installed, but not signed in
    assert choose().provider == "anthropic"
    computer.signed_in = True
    assert choose().provider == "claude-code"


def test_an_installed_but_signed_out_program_is_explained(computer):
    computer.program = "/bin/claude"
    with pytest.raises(AgentError, match="not signed in"):
        choose()


def test_a_chosen_service_is_kept(computer):
    computer.program, computer.signed_in = "/bin/claude", True
    with pytest.raises(AgentError, match="key"):
        choose(provider="openai")
    computer.keys = {"openai": "k"}
    assert choose(provider="openai", model="gpt-x").model == "gpt-x"
    with pytest.raises(AgentError, match="address"):
        choose(provider="custom")


def test_an_address_belongs_to_the_chosen_service_only(computer):
    computer.keys = {"openai": "secret"}
    engine = choose(base_url="http://elsewhere.test/v1")
    assert engine.base_url == "https://api.openai.com/v1/"


def test_versions_are_compared_as_numbers():
    names = ["gemini-3.9-flash", "gemini-3.10-flash", "gemini-3.10-pro"]
    assert engines.pick_newest(names, r"gemini-\d+(\.\d+)?-flash") == "gemini-3.10-flash"
    assert engines.pick_newest([], "x") == ""

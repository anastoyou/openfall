"""Finds an AI by itself: Claude Code, then a key, then Ollama, then the free AI."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any

import httpx
import openai

from ..core.config import Settings, get_api_key
from ..core.errors import AgentError
from . import claude_code, free

OLLAMA = "http://127.0.0.1:11434"


@dataclass(frozen=True)
class Provider:
    label: str
    base_url: str = ""
    model: str = ""  # Used as it is
    newest: str = ""  # Otherwise the newest model whose name matches this
    needs_key: bool = True


PROVIDERS = {
    "claude-code": Provider("Claude Code", needs_key=False),
    "anthropic": Provider(
        "Anthropic API", "https://api.anthropic.com/v1/", newest=r"claude-sonnet-[\d-]+"
    ),
    "openai": Provider(
        "OpenAI API", "https://api.openai.com/v1/", newest=r"gpt-\d+(\.\d+)?"
    ),
    "gemini": Provider(
        "Google Gemini API",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        newest=r"gemini-\d+(\.\d+)?-flash",
    ),
    "openrouter": Provider(
        "OpenRouter", "https://openrouter.ai/api/v1/", model="openrouter/auto"
    ),
    "ollama": Provider("Ollama (on this computer)", OLLAMA + "/v1/", needs_key=False),
    free.NAME: Provider(
        "Free AI (OpenRouter)", "https://openrouter.ai/api/v1/", model=free.MODEL
    ),
    "custom": Provider("Another OpenAI-compatible service", needs_key=False),
}


@dataclass(frozen=True)
class Engine:
    provider: str
    model: str = ""
    program: str = ""  # Claude Code
    base_url: str = ""  # Every other service
    key: str = ""

    def describe(self) -> dict[str, Any]:
        label = PROVIDERS[self.provider].label
        return {"ready": True, "provider": self.provider, "label": label,
                "model": self.model}


_newest: dict[str, str] = {}  # The model found for a provider, until the app closes
_signed_in: set[str] = set()  # Programs whose sign-in was confirmed


def forget() -> None:
    """Look again, because settings or sign-ins may have changed."""
    _newest.clear()
    _signed_in.clear()


async def choose(settings: Settings) -> Engine:
    """The engine to use now, or an error that says what is missing."""
    if settings.provider != "auto":
        return await _engine(settings.provider, settings)
    program = claude_code.find_program()
    if program and await _is_signed_in(program):
        return Engine("claude-code", settings.model, program=program)
    for name in ("anthropic", "openai", "gemini", "openrouter"):
        if get_api_key(name):
            return await _engine(name, settings)
    model = await _ollama_model()
    if model:
        return Engine("ollama", settings.model or model, base_url=OLLAMA + "/v1/")
    if get_api_key(free.NAME):
        return await _engine(free.NAME, settings)
    if program:
        raise AgentError(claude_code.NOT_SIGNED_IN)
    raise AgentError(
        "No AI was found on this computer. Install Claude Code or Ollama, connect the "
        "free AI, or add an API key in Settings."
    )


async def _engine(name: str, settings: Settings) -> Engine:
    if name == "claude-code":
        program = claude_code.find_program()
        if not program:
            raise AgentError("Claude Code is not installed. Open a new chat to install it.")
        if not await _is_signed_in(program):
            raise AgentError(claude_code.NOT_SIGNED_IN)
        return Engine(name, settings.model, program=program)
    details = PROVIDERS[name]
    # An address the user entered belongs to the chosen service only.
    override = settings.base_url if name == settings.provider else ""
    base_url = override or details.base_url
    if not base_url:
        raise AgentError("Enter the address of the AI service in Settings.")
    key = get_api_key(name)
    if name == free.NAME and not key:
        raise AgentError("The free AI is not connected yet.")
    if details.needs_key and not key:
        raise AgentError(f"Add your {details.label} key in Settings first.")
    model = settings.model or details.model
    if name == free.NAME:
        model = free.allowed_model(model)
    if not model and name == "ollama" and not override:
        model = await _ollama_model()
        if not model:
            raise AgentError("Ollama is not running, or has no model that can use tools.")
    if not model and details.newest:
        model = await _newest_model(name, base_url, key, details.newest)
    if not model:
        raise AgentError("Choose an AI model in Settings first.")
    return Engine(name, model, base_url=base_url, key=key)


async def _is_signed_in(program: str) -> bool:
    if program not in _signed_in and await claude_code.signed_in(program):
        _signed_in.add(program)
    return program in _signed_in


def create_client(engine: Engine) -> openai.AsyncOpenAI:
    return openai.AsyncOpenAI(
        api_key=engine.key or "not-needed", base_url=engine.base_url, timeout=300,
        # Failed requests count towards the daily limit of the free AI.
        max_retries=1 if engine.provider == free.NAME else 3,
    )


def pick_newest(names: list[str], pattern: str) -> str:
    """The highest version among the matching names. Dated copies count as older."""
    found = [name for name in names if re.fullmatch(pattern, name)]

    def version(name: str) -> tuple[tuple[int, ...], int]:
        numbers = [int(part) for part in re.findall(r"\d+", name)]
        return tuple(n for n in numbers if n < 10_000), -len(name)

    return max(found, key=version, default="")


async def _newest_model(name: str, base_url: str, key: str, pattern: str) -> str:
    if name not in _newest:
        models = await _model_names(Engine(name, base_url=base_url, key=key))
        found = pick_newest(models, pattern)
        if found:
            _newest[name] = found
    return _newest.get(name, "")


async def _model_names(engine: Engine) -> list[str]:
    client = create_client(engine)
    try:
        page = await client.models.list()
        names = sorted(item.id.removeprefix("models/") for item in page.data)
        if engine.provider == free.NAME:
            return [free.MODEL, *(name for name in names if name.endswith(":free"))]
        return names
    except openai.OpenAIError as exc:
        raise friendly_error(exc, engine.provider) from exc
    finally:
        await client.close()


async def _ollama_model() -> str:
    """The most recently changed local model that can use tools."""
    try:
        async with httpx.AsyncClient(base_url=OLLAMA, timeout=3, trust_env=False) as http:
            models = (await http.get("/api/tags")).json().get("models", [])
            names = [item["name"] for item in models[:20]]
            details = await asyncio.gather(
                *(http.post("/api/show", json={"model": name}) for name in names)
            )
    except (httpx.HTTPError, ValueError, KeyError):
        return ""
    for name, answer in zip(names, details, strict=True):
        if answer.status_code == 200 and "tools" in answer.json().get("capabilities", []):
            return name
    return ""


async def list_models(settings: Settings) -> list[str]:
    """Models the current engine can use. Also serves as a connection test."""
    forget()
    engine = await choose(settings)
    if engine.provider == "claude-code":
        return claude_code.MODELS
    return await _model_names(engine)


def friendly_error(exc: Exception, provider: str = "") -> AgentError:
    is_free = provider == free.NAME
    if is_free and isinstance(exc, openai.AuthenticationError):
        text = "The free AI is no longer connected. Connect it again in Settings."
    elif is_free and isinstance(exc, openai.RateLimitError):
        text = (
            "The free AI's limit was reached. Wait a minute and try again. If no requests "
            "are left today, it works again after midnight UTC."
        )
    elif is_free and isinstance(exc, openai.NotFoundError):
        text = (
            "No free AI model is available now. Try again later, or allow free models at "
            "openrouter.ai/settings/privacy."
        )
    elif isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
        text = "The AI service rejected the API key. Check it in Settings."
    elif isinstance(exc, openai.RateLimitError):
        text = "The AI service's usage limit was reached. Wait a while, then try again."
    elif isinstance(exc, openai.NotFoundError):
        text = "The AI model was not found. Choose another one in Settings."
    elif isinstance(exc, openai.APITimeoutError):
        text = "The AI service took too long to answer. Try again."
    elif isinstance(exc, openai.APIConnectionError):
        text = "Could not reach the AI service. Check the internet connection."
    else:
        text = f"The AI service reported a problem: {str(exc)[:500]}"
    return AgentError(text)

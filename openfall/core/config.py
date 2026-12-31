"""Settings, folders and keys. Nothing here has to be filled in by the user."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from typing import Literal

import keyring
from keyring.errors import KeyringError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import AgentError

log = logging.getLogger(__name__)

APP = "OpenFall"
WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")

# Keys are read from the variables other programs already use.
KEY_VARIABLES = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "free": ("OPENROUTER_API_KEY",),
}

# Languages of the free speech service. The first one of a language is its default.
LANGUAGES = {
    "en-US": "English (US)", "en-GB": "English (UK)", "en-IN": "English (India)",
    "ar-SA": "العربية", "bn-IN": "বাংলা", "cs-CZ": "Čeština", "da-DK": "Dansk",
    "de-DE": "Deutsch", "el-GR": "Ελληνικά", "es-ES": "Español",
    "es-MX": "Español (México)", "fa-IR": "فارسی", "fi-FI": "Suomi",
    "fil-PH": "Filipino", "fr-FR": "Français", "gu-IN": "ગુજરાતી", "he-IL": "עברית",
    "hi-IN": "हिन्दी", "hu-HU": "Magyar", "id-ID": "Bahasa Indonesia",
    "it-IT": "Italiano", "ja-JP": "日本語", "kn-IN": "ಕನ್ನಡ", "ko-KR": "한국어",
    "ml-IN": "മലയാളം", "mr-IN": "मराठी", "ms-MY": "Bahasa Melayu", "nb-NO": "Norsk",
    "nl-NL": "Nederlands", "pl-PL": "Polski", "pt-BR": "Português (Brasil)",
    "pt-PT": "Português", "ro-RO": "Română", "ru-RU": "Русский", "sv-SE": "Svenska",
    "ta-IN": "தமிழ்", "te-IN": "తెలుగు", "th-TH": "ไทย", "tr-TR": "Türkçe",
    "uk-UA": "Українська", "ur-PK": "اردو", "vi-VN": "Tiếng Việt", "zh-CN": "中文",
    "zh-TW": "中文 (台灣)",
}


def data_dir() -> Path:
    """Folder for settings, chats, logs, plugins and skills."""
    override = os.environ.get("OPENFALL_DATA_DIR")
    if override:
        path = Path(override)
    elif WINDOWS:
        path = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / APP
    elif MACOS:
        path = Path.home() / "Library" / "Application Support" / APP
    else:
        base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
        path = Path(base) / "openfall"
    path.mkdir(parents=True, exist_ok=True)
    if not WINDOWS:
        path.chmod(0o700)  # Chats are private to this user
    return path


def resource(*parts: str) -> Path:
    """A file that ships with the app, also inside the packaged version."""
    root = getattr(sys, "_MEIPASS", None)
    base = Path(root) / "openfall" if root else Path(__file__).resolve().parent.parent
    return base.joinpath(*parts)


def child_environment() -> dict[str, str]:
    """The environment for other programs.

    The packaged Linux app points this variable at its own libraries, which would break
    the programs it starts.
    """
    env = dict(os.environ)
    if getattr(sys, "frozen", False) and LINUX:
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        env.pop("LD_LIBRARY_PATH", None)
        if original:
            env["LD_LIBRARY_PATH"] = original
    return env


def no_window() -> dict[str, int]:
    """Options that keep console programs from flashing a window on Windows."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}


async def end_program(process: asyncio.subprocess.Process) -> None:
    """End a program with all that it started. Elsewhere than on Windows, it needs a
    session of its own."""
    try:
        if not WINDOWS:
            os.killpg(process.pid, signal.SIGKILL)
        elif process.returncode is None:
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/f", "/t", "/pid", str(process.pid),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **no_window(),
            )
            await killer.wait()
    except OSError:
        pass  # It ended by itself
    await process.wait()


Effort = Literal["low", "medium", "high"]


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore", validate_assignment=True)

    provider: Literal[
        "auto", "claude-code", "anthropic", "openai", "gemini", "openrouter",
        "ollama", "free", "custom",
    ] = "auto"
    model: str = ""
    base_url: str = ""
    permission_mode: Literal["allow_all", "ask_sensitive", "ask_changes"] = (
        "ask_sensitive"
    )
    # How long Claude Code thinks before each step. Less is faster and uses fewer tokens.
    effort: Effort = "low"
    max_steps: int = Field(default=60, ge=1, le=1000)
    interface: str = "auto"  # The language of the menus. `language` is the spoken one
    language: str = "auto"
    speak_replies: bool = True
    voice: str = "en-US-AvaMultilingualNeural"
    wake_word: bool = False
    phone_access: bool = False
    # How the phone reaches this computer. Empty until the user was asked
    tunnel: Literal["", "tailscale", "cloudflare"] = ""
    keep_on_top: bool = False
    check_updates: bool = True

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        path = path or data_dir() / "settings.json"
        if not path.exists():
            return cls()
        try:
            return cls.model_validate_json(path.read_text(encoding="utf-8"))
        except (ValidationError, OSError, UnicodeDecodeError) as exc:
            log.warning("Could not read %s, using default settings: %s", path, exc)
            return cls()

    def save(self, path: Path | None = None) -> None:
        path = path or data_dir() / "settings.json"
        part = path.with_suffix(".part")
        part.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        part.replace(path)


# Keys


def stored_key(provider: str) -> str:
    try:
        return keyring.get_password(APP, provider) or ""
    except KeyringError as exc:
        log.info("The system's password store is not available: %s", exc)
        return ""


def get_api_key(provider: str) -> str:
    """A key saved in the app, or else one from the environment."""
    found = stored_key(provider)
    for name in KEY_VARIABLES.get(provider, ()):
        found = found or os.environ.get(name, "").strip()
    return found


def set_api_key(provider: str, key: str) -> None:
    try:
        keyring.set_password(APP, provider, key)
    except KeyringError as exc:
        names = " or ".join(KEY_VARIABLES.get(provider, ("an environment variable",)))
        raise AgentError(
            f"This computer has no password store to keep the key in. Set {names} instead."
        ) from exc


def delete_api_key(provider: str) -> None:
    try:
        keyring.delete_password(APP, provider)
    except KeyringError:
        pass  # It was not saved


# Language


def system_locale() -> str:
    if WINDOWS:
        import ctypes

        buffer = ctypes.create_unicode_buffer(85)
        ctypes.windll.kernel32.GetUserDefaultLocaleName(buffer, 85)
        return buffer.value
    if MACOS:
        done = subprocess.run(
            ["defaults", "read", "-g", "AppleLocale"], capture_output=True, text=True
        )
        return done.stdout.strip()
    return os.environ.get("LC_ALL") or os.environ.get("LANG", "")


def closest_language(name: str) -> str:
    """The supported language for a system name such as de_AT.UTF-8 or en-KW."""
    name = re.split(r"[.@]", name)[0].replace("_", "-")
    if name in LANGUAGES:
        return name
    short = name.split("-")[0].lower()
    return next((code for code in LANGUAGES if code.split("-")[0] == short), "en-US")


def spoken_languages(settings: Settings) -> list[str]:
    """The user's language, and English because app names are often English."""
    chosen = settings.language
    main = closest_language(system_locale() if chosen == "auto" else chosen)
    return [main] if main.startswith("en-") else [main, "en-US"]

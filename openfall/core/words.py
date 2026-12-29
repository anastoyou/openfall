"""The interface in other languages.

The code holds the English words. `web/words-ar.json` and the others hold what they are in
one language each, and common.js puts them on the page. This is for the few words outside
the pages, such as the menu of the icon near the clock.
"""

from __future__ import annotations

import json
import logging
from functools import cache

from .config import Settings, resource, system_locale

log = logging.getLogger(__name__)

FOLDER = resource("web")
FILES = {path.name: "application/json" for path in FOLDER.glob("words-*.json")}


@cache
def _words(language: str) -> dict[str, str]:
    name = f"words-{language}.json"
    if name not in FILES:
        return {}  # Such as English
    try:
        return json.loads((FOLDER / name).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("Could not read %s: %s", name, exc)
        return {}


def translate(text: str, settings: Settings) -> str:
    chosen = settings.interface
    if chosen == "auto":
        chosen = system_locale().replace("_", "-").split("-")[0].lower()
    return _words(chosen).get(text, text)

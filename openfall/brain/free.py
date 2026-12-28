"""Free AI for people who have none: they sign in to their own OpenRouter account.

The browser brings back a code, which is exchanged for a key of that account (OAuth with
PKCE). So OpenFall contains no shared key, and nobody has to copy one.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from ..core.config import get_api_key, set_api_key
from ..core.errors import AgentError

NAME = "free"
SITE = "https://openrouter.ai"
MODEL = "openrouter/free"  # Picks a free model that can do what the request needs
MAX_STEPS = 20  # One task must not use up the requests of a whole day
SIGN_IN_SECONDS = 10 * 60  # The code is not valid for longer either
FAILED = "The free AI could not be connected. Choose “Connect free AI” again."


def allowed_model(name: str) -> str:
    """Never a model that costs money, even if one was chosen for another service."""
    return name if name.endswith(":free") else MODEL


class SignIn:
    """Remembers the latest sign-in until the browser comes back."""

    def __init__(self) -> None:
        self._state = self._verifier = ""
        self._until = 0.0

    def start(self, port: int) -> str:
        """The page where the user signs in and agrees."""
        self._state = secrets.token_urlsafe(32)
        self._verifier = secrets.token_urlsafe(48)
        self._until = time.monotonic() + SIGN_IN_SECONDS
        digest = hashlib.sha256(self._verifier.encode()).digest()
        return f"{SITE}/auth?" + urlencode(
            {
                # OpenRouter accepts this name, but does not promise to accept 127.0.0.1.
                "callback_url": f"http://localhost:{port}/free/connected",
                "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
                "code_challenge_method": "S256",
                "key_label": "OpenFall",
                "state": self._state,
            }
        )

    async def finish(self, code: str, state: str) -> None:
        """Save the key. Only an answer to the sign-in that was started here counts."""
        known = self._state and secrets.compare_digest(state.encode(), self._state.encode())
        if not known or not code or time.monotonic() > self._until:
            raise AgentError(FAILED)
        verifier, self._state, self._verifier = self._verifier, "", ""
        body = {
            "code": code, "code_verifier": verifier, "code_challenge_method": "S256",
        }
        try:
            async with httpx.AsyncClient(timeout=30) as http:
                answer = await http.post(f"{SITE}/api/v1/auth/keys", json=body)
                key = answer.raise_for_status().json()["key"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise AgentError(FAILED) from exc
        set_api_key(NAME, key)


async def requests_left() -> dict[str, int] | None:
    """Today's free requests, or nothing if OpenRouter does not say."""
    key = get_api_key(NAME)
    if not key:
        return None
    try:
        async with httpx.AsyncClient(timeout=10) as http:
            answer = await http.get(
                f"{SITE}/api/v1/key", headers={"Authorization": f"Bearer {key}"}
            )
            details: Any = answer.raise_for_status().json()["data"]
            today = details["free_model_daily_requests"]
            return {"left": max(0, int(today["remaining"])), "limit": int(today["limit"])}
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None

"""The phones and browsers that may control this computer.

`devices.json` has a name, two dates and a fingerprint of the token for each of them. The
token itself is only on the device, so the file lets nobody in. The keys that help a device
to find this computer again come from one secret in the system's password store.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

import keyring
from keyring.errors import KeyringError
from pydantic import BaseModel, TypeAdapter, ValidationError

from .config import APP, data_dir
from .errors import AgentError

log = logging.getLogger(__name__)

SECRET = "devices"  # Its name in the password store
SYSTEMS = {
    "iPhone": "iPhone", "iPad": "iPad", "Android": "Android", "Windows": "Windows",
    "Macintosh": "Mac", "CrOS": "Chromebook", "Linux": "Linux",
}
# The order matters, because most browsers also claim to be another one.
BROWSERS = {
    "OpenFallPhone": "OpenFall app", "Edg": "Edge", "SamsungBrowser": "Samsung Internet",
    "Firefox": "Firefox", "FxiOS": "Firefox", "CriOS": "Chrome", "Chrome": "Chrome",
    "Safari": "Safari",
}


class Device(BaseModel):
    id: str
    name: str
    added: str
    seen: str  # When it last connected
    token: str  # Only the fingerprint


DEVICES = TypeAdapter(list[Device])


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _fingerprint(token: str) -> str:
    """A token is long and random, so a fast hash is enough."""
    return hashlib.sha256(token.encode()).hexdigest()


def device_name(agent: str) -> str:
    """Something a person recognises, from what the browser says about itself."""
    system = next((name for mark, name in SYSTEMS.items() if mark in agent), "Device")
    browser = next((name for mark, name in BROWSERS.items() if mark in agent), "browser")
    # Many browsers hide the model and say K instead.
    model = re.search(r"Android [\d.]+; ([\w .()+-]{2,40}?)(?: Build/|[;)])", agent)
    return f"{model[1] if model else system}, {browser}"


class DeviceStore:
    """The list is used from one thread only, so that no save can bring a device back."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or data_dir() / "devices.json"
        self._removed: set[str] = set()
        self._secret = b""
        self._secret_lock = threading.Lock()
        self.can_remember = True  # False when there is no password store
        self.all: list[Device] = []
        try:
            self.all = DEVICES.validate_json(self._path.read_bytes())
        except FileNotFoundError:
            pass
        except (OSError, ValidationError) as exc:
            log.warning("Could not read %s, so devices have to scan again: %s",
                        self._path, exc)

    def _save(self, devices: list[Device]) -> None:
        """Only this user may read it. A removed device is never written again."""
        devices = [device for device in devices if device.id not in self._removed]
        part = self._path.with_suffix(".part")
        part.unlink(missing_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(part, flags, 0o600), "wb") as file:
            file.write(DEVICES.dump_json(devices, indent=2))
        part.replace(self._path)
        self.all = devices

    def add(self, name: str, seen: bool = True) -> tuple[Device, str]:
        """Returns the token too, which cannot be read again later."""
        token = secrets.token_urlsafe(32)
        device = Device(
            id=secrets.token_hex(8), name=name, added=_now(),
            seen=_now() if seen else "", token=_fingerprint(token),
        )
        try:
            self._save([*self.all, device])
        except OSError as exc:
            raise AgentError(f"The computer could not save this device: {exc}") from exc
        return device, token

    def has(self, identifier: str) -> bool:
        return identifier not in self._removed and any(
            device.id == identifier for device in self.all
        )

    def find(self, token: str) -> Device | None:
        given = _fingerprint(token)
        for device in self.all:
            if hmac.compare_digest(device.token, given) and self.has(device.id):
                return device
        return None

    def was_seen(self, device: Device) -> None:
        device.seen = _now()
        try:
            self._save(self.all)
        except OSError as exc:
            log.warning("Could not save when a device was last connected: %s", exc)

    def remove(self, identifiers: Iterable[str]) -> None:
        """Refuses these devices from now on, even when the file cannot be changed."""
        self._removed.update(identifiers)
        try:
            self._save(self.all)
        except OSError as exc:
            raise AgentError(
                "The device is refused now, but the list could not be saved, so it could "
                f"connect again after a restart. Try again. ({exc})"
            ) from exc

    # Keys. The password store can be slow, so these may be called on another thread

    def forget_unused_secret(self) -> None:
        with self._secret_lock:
            if self.all:
                return
            self._secret = b""
            try:
                keyring.delete_password(APP, SECRET)
            except KeyringError:
                pass  # It was not saved

    def _load_secret(self) -> bytes:
        with self._secret_lock:
            if self._secret:
                return self._secret
            try:
                text = keyring.get_password(APP, SECRET)
                if not text:
                    text = secrets.token_hex(32)
                    keyring.set_password(APP, SECRET, text)
                self._secret = bytes.fromhex(text)
            except (KeyringError, ValueError) as exc:
                log.warning("The key for remembered devices is not available: %s", exc)
            self.can_remember = bool(self._secret)
            return self._secret

    def keys(self, identifier: str) -> tuple[str, bytes] | None:
        """Where this device looks for the computer's address, and the key to read it.

        Every device has its own, so a removed one learns nothing new.
        """
        secret = self._load_secret()
        if not secret:
            return None

        def derive(purpose: str) -> bytes:
            return hmac.digest(secret, f"{purpose} {identifier}".encode(), "sha256")

        return f"openfall-{derive('topic').hex()[:40]}", derive("key")

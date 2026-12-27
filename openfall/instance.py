"""Makes sure that only one copy runs, and lets a second start talk to it."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

from .core.config import WINDOWS, data_dir


class Instance:
    """Holds a lock file while the app runs. The system frees it, even after a crash."""

    def __init__(self) -> None:
        self._details = data_dir() / "running.json"
        self._file: Any = None

    def claim(self) -> bool:
        """True when no other copy is running."""
        self._file = (data_dir() / "running.lock").open("a+b")
        try:
            if WINDOWS:
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._file.close()
            return False
        return True

    def publish(self, port: int, token: str) -> None:
        """Tell later starts how to reach this copy. Only this user may read it."""
        self._details.unlink(missing_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(self._details, flags, 0o600), "w") as file:
            json.dump({"port": port, "token": token}, file)

    def ask(self, action: str) -> bool:
        """Ask the running copy to show its window or to quit."""
        try:
            details = json.loads(self._details.read_text(encoding="utf-8"))
            response = httpx.post(
                f"http://127.0.0.1:{details['port']}/api/{action}",
                headers={"X-OpenFall-Token": details["token"]},
                timeout=10,
                trust_env=False,
            )
            return response.status_code == 200
        except (OSError, ValueError, KeyError, httpx.HTTPError):
            return False  # It is still starting or already closing

    def release(self) -> None:
        self._details.unlink(missing_ok=True)
        self._file.close()

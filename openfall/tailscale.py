"""A permanent address through the user's own free Tailscale account.

Tailscale is built into a small program, whose code is in `helper/`. It signs in, asks for
what the account has to allow, and passes on what arrives at the address. The packaged app
contains it. When OpenFall runs from its source code, it is built with Go.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .core.config import WINDOWS, child_environment, data_dir, no_window, resource
from .tunnel import end_with_this_app

log = logging.getLogger(__name__)

SOURCE = Path(__file__).resolve().parent.parent / "helper"
ADDRESS = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net")
# Between tries. Tailscale and Let's Encrypt, which makes the certificate, limit them.
RETRY_SECONDS = (10, 60, 300)
PREPARING = "Preparing your address. The first time this can take a few minutes."
STEPS = {
    "starting": "",
    "login": "Sign in to Tailscale in your browser and choose Connect.",
    "device_approval": "Approve this computer on the Tailscale page in your browser.",
    "approval": "Allow Funnel on the Tailscale page in your browser.",
    "certificate": PREPARING,
    "online": PREPARING,
    "unreachable": "Your address cannot be reached yet. Still trying…",
    "offline": "The connection to Tailscale was lost. Trying again…",
}
FAILED = "Tailscale could not connect. Trying again…"


def program_name() -> str:
    return "openfall-helper.exe" if WINDOWS else "openfall-helper"


def build(folder: Path) -> Path:
    """Make the program from its source code. Without changes this takes a moment."""
    go = shutil.which("go")
    if not go or not SOURCE.is_dir():
        raise FileNotFoundError("Go is not installed")
    path = folder / program_name()
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [go, "build", "-trimpath", "-ldflags", "-s -w", "-o", str(path), "."],
        cwd=SOURCE, env={**child_environment(), "CGO_ENABLED": "0"}, check=True,
        **no_window(),
    )
    return path


def find_program() -> str:
    included = resource("bin", program_name())
    return str(included if included.exists() else build(data_dir() / "helper"))


def sign_in_page(url: Any) -> str:
    """Only pages of Tailscale itself are ever opened."""
    try:
        parts = urlsplit(str(url or ""))
        host = parts.hostname or ""
    except ValueError:
        return ""
    known = host == "tailscale.com" or host.endswith(".tailscale.com")
    return str(url) if parts.scheme == "https" and known else ""


def read_event(line: str) -> dict[str, Any]:
    try:
        event = json.loads(line)
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}


class Tailscale:
    """Keeps the program running on its own thread, like `Tunnel` does for Cloudflare."""

    def __init__(self, port: int, report: Callable[[str, str], None]) -> None:
        self.page = ""  # Where the user has to sign in or allow something
        self._port = port
        self._report = report  # Called with an address, or with "" and what happens now
        self._stopped = threading.Event()
        self._process: subprocess.Popen | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        if self._process is not None:
            self._end(self._process)

    @staticmethod
    def _end(process: subprocess.Popen) -> None:
        try:
            process.stdin.close()  # The program then says goodbye to Tailscale and ends
        except OSError:
            pass

    def _run(self) -> None:
        tries = 0
        while not self._stopped.is_set():
            problem = FAILED
            try:
                if self._serve(find_program()):
                    tries = 0
            except FileNotFoundError as exc:
                log.warning("Tailscale is not available: %s", exc)
                problem = "Tailscale is missing here. Use the OpenFall installer."
            except (OSError, subprocess.CalledProcessError) as exc:
                log.warning("Tailscale could not start: %s", exc)
            if self._stopped.is_set():
                return
            self.page = ""
            self._report("", problem)
            self._stopped.wait(RETRY_SECONDS[min(tries, len(RETRY_SECONDS) - 1)])
            tries += 1

    def _serve(self, program: str) -> bool:
        """Run it once. Returns whether the address worked."""
        folder = data_dir() / "tailscale"  # The identity of this computer, with its keys
        folder.mkdir(mode=0o700, exist_ok=True)
        with open(data_dir() / "tailscale.log", "wb") as errors:  # Only if it crashes
            self._process = process = subprocess.Popen(
                [program, "-target", f"http://127.0.0.1:{self._port}",
                 "-state-dir", str(folder)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                encoding="utf-8", errors="replace", cwd=data_dir(),
                # Without this it would send its own log to Tailscale
                env={**child_environment(), "TS_NO_LOGS_NO_SUPPORT": "true"},
                **no_window(),
            )
        job = end_with_this_app(process) if WINDOWS else None
        worked = False
        try:
            if self._stopped.is_set():
                return False
            for line in process.stdout:
                worked = self._tell(read_event(line)) or worked
        finally:
            self._end(process)
            process.wait()
            if job is not None:
                job.Close()
        return worked

    def _tell(self, event: dict[str, Any]) -> bool:
        kind = event.get("event")
        if self._stopped.is_set():
            return False
        if kind == "reachable" and ADDRESS.fullmatch(str(event.get("url"))):
            self.page = ""
            self._report(event["url"], "")
            return True
        if kind in STEPS:
            waits = kind in ("login", "device_approval", "approval")
            self.page = sign_in_page(event.get("url")) if waits else ""
            self._report("", STEPS[kind])
        elif kind == "error":
            log.warning("Tailscale ended: %s", event.get("text"))
        return False

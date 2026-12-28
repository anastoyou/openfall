"""Cloudflare's tunnel program: finding it, checking it and keeping it running.

The packaged app contains cloudflared. When OpenFall runs from its source code, the same
version is downloaded once and compared with the checksum below.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from .core.config import WINDOWS, child_environment, data_dir, no_window, resource

log = logging.getLogger(__name__)

VERSION = "2026.12.2"
RELEASES = "https://github.com/cloudflare/cloudflared/releases/download"
# From the release page. Update them together with VERSION.
CHECKSUMS = {
    "cloudflared-windows-amd64.exe": (
        "6957105acaf646bd45a85f651057bde93738a7124dc41d6324f8abfe530a7264"
    ),
    "cloudflared-darwin-amd64.tgz": (
        "f64432dc7b116f78f70853900cc2bb2fd8bc2d9b38acd704b23dcdce2cacfa97"
    ),
    "cloudflared-darwin-arm64.tgz": (
        "9a01239dc2fbdb1af4b7ea7230db612069ae2e6a2ca4466ee70e18b04b7156e3"
    ),
    "cloudflared-linux-amd64": (
        "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2"
    ),
    "cloudflared-linux-arm64": (
        "4dcab96c353485a9b7f3919c2762f2875560553469460c821a696b6f16e2d947"
    ),
}
ADDRESS = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
CONNECTED = "Registered tunnel connection"
DNS_CHECK = "https://1.1.1.1/dns-query"
RETRY_SECONDS = 10
# Cloudflare can take ten minutes or more until a new address works. Another one would have
# to wait again.
DNS_SECONDS = 30 * 60
NO_DNS_SECONDS = 40  # Some networks block the check itself. Then the address is just shown
# Ends the tunnel when OpenFall ends, even if it crashes: its input closes then.
WATCHER = (
    'exec 3<&0; "$@" 3<&- </dev/null & child=$!; '
    '{ cat <&3 >/dev/null; kill $child; } 2>/dev/null >/dev/null & wait $child'
)


def program_name() -> str:
    return "cloudflared.exe" if WINDOWS else "cloudflared"


def release_file() -> str:
    """The file for this computer. Windows on ARM runs the usual Intel version."""
    machine = platform.machine().lower()
    arm = machine in ("arm64", "aarch64") and not WINDOWS
    kind = "arm64" if arm else "amd64"
    if WINDOWS:
        return f"cloudflared-windows-{kind}.exe"
    if sys.platform == "darwin":
        return f"cloudflared-darwin-{kind}.tgz"
    return f"cloudflared-linux-{kind}"


def download(folder: Path) -> Path:
    """Fetch cloudflared into a folder, and refuse a file that was changed."""
    name = release_file()
    log.info("Downloading %s %s", name, VERSION)
    response = httpx.get(
        f"{RELEASES}/{VERSION}/{name}", follow_redirects=True, timeout=120
    )
    response.raise_for_status()
    data = response.content
    if hashlib.sha256(data).hexdigest() != CHECKSUMS[name]:
        raise OSError(f"The checksum of {name} is wrong, so it is not used")
    if name.endswith(".tgz"):
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            data = archive.extractfile("cloudflared").read()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / program_name()
    part = path.with_suffix(".part")
    part.write_bytes(data)
    part.chmod(0o755)
    part.replace(path)
    return path


def find_program() -> str:
    """The version inside the app, then an installed one, then a download."""
    included = resource("bin", program_name())
    if included.exists():
        return str(included)
    installed = shutil.which("cloudflared")
    if installed:
        return installed
    path = data_dir() / f"cloudflared-{VERSION}" / program_name()
    return str(path if path.exists() else download(path.parent))


def _end_with_this_app(process: subprocess.Popen) -> Any:
    """Windows ends the tunnel when OpenFall ends, even if OpenFall crashes."""
    import win32job

    job = win32job.CreateJobObject(None, "")
    kind = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(job, kind)
    limits["BasicLimitInformation"]["LimitFlags"] |= (
        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    )
    win32job.SetInformationJobObject(job, kind, limits)
    win32job.AssignProcessToJobObject(job, int(process._handle))
    return job  # The limit applies while this handle is open


def _exists(host: str) -> bool | None:
    """Whether the address is known. Nothing if that cannot be checked here."""
    try:
        answer = httpx.get(
            DNS_CHECK, params={"name": host, "type": "A"},
            headers={"accept": "application/dns-json"}, timeout=5,
        )
        return bool(answer.raise_for_status().json().get("Answer"))
    except (httpx.HTTPError, ValueError, AttributeError):
        return None


def _wait_for_dns(host: str, wait: Callable[[float], bool]) -> bool:
    """Whether a phone can find the address. One that asks too early remembers a "no"."""
    started = time.monotonic()
    checked = False
    while True:
        known = _exists(host)
        if known:
            return True
        checked = checked or known is False
        passed = time.monotonic() - started
        if not checked and passed > NO_DNS_SECONDS:
            return True
        if passed > DNS_SECONDS or wait(2 if passed < 30 else 10):
            return False


class Tunnel:
    """Keeps cloudflared running on its own thread and reports each new address."""

    def __init__(self, port: int, report: Callable[[str, str], None]) -> None:
        self._port = port
        self._report = report  # Called with an address, or with "" and a problem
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
        if WINDOWS:
            process.kill()
            return
        try:
            process.stdin.close()  # The watcher ends the tunnel
        except OSError:
            pass

    def _run(self) -> None:
        while not self._stopped.is_set():
            problem = "The connection to Cloudflare ended. Trying again…"
            try:
                self._serve(find_program())
            except (OSError, httpx.HTTPError, KeyError, tarfile.TarError) as exc:
                log.warning("The tunnel could not start: %s", exc)
                problem = "Could not reach Cloudflare. Check the internet connection."
            if self._stopped.is_set():
                return
            self._report("", problem)
            self._stopped.wait(RETRY_SECONDS)

    def _announce(self, address: str, process: subprocess.Popen) -> None:
        """Report the address when it works. Another one is tried if it never does."""
        def wait(seconds: float) -> bool:
            return self._stopped.wait(seconds) or process.poll() is not None

        works = _wait_for_dns(address.removeprefix("https://"), wait)
        if self._stopped.is_set() or process.poll() is not None:
            return
        if works:
            self._report(address, "")
        else:
            log.warning("The new address did not start to work, so another one is used")
            self._end(process)

    def _serve(self, program: str) -> None:
        # Settings for the user's own tunnels would stop a quick tunnel from working.
        settings = data_dir() / "tunnel.yml"
        settings.write_text("", encoding="utf-8")
        command = [
            program, "tunnel", "--config", str(settings), "--no-autoupdate",
            "--url", f"http://127.0.0.1:{self._port}",
        ]
        if not WINDOWS:
            command = ["/bin/sh", "-c", WATCHER, "openfall-tunnel", *command]
        env = {k: v for k, v in child_environment().items() if k[:7] != "TUNNEL_"}
        self._process = process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL if WINDOWS else subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=os.path.dirname(settings),
            **no_window(),
        )
        job = _end_with_this_app(process) if WINDOWS else None
        address = ""
        try:
            if self._stopped.is_set():
                return
            for line in process.stderr:
                found = ADDRESS.search(line)
                if found and not address and "api.trycloudflare.com" not in line:
                    address = found[0]
                if address and CONNECTED in line:
                    # Beside this loop, which has to notice when cloudflared ends
                    threading.Thread(
                        target=self._announce, args=(address, process), daemon=True
                    ).start()
                    break
            for _ in process.stderr:  # Keep reading, or cloudflared would block
                pass
        finally:
            self._end(process)
            process.wait()
            if job is not None:
                job.Close()

"""Finds new versions on GitHub, and lets the packaged app replace itself.

The running app downloads the new version and checks it. Then it starts the new version once
with `finish-update` and quits. That waits until the old one has ended, takes its place and
starts the app again. If something fails, the old version stays. The Windows installer does
these steps by itself.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx
import psutil

from . import __version__
from .core.config import MACOS, WINDOWS, child_environment, data_dir, no_window, resource
from .core.errors import AgentError

log = logging.getLogger(__name__)

ADDRESS = "https://api.github.com/repos/anastoyou/openfall/releases/latest"
TEST_ADDRESS = "OPENFALL_UPDATE_TEST"  # packaging/check.py offers a version of its own
FIRST_CHECK = 20  # Seconds after the start
NEXT_CHECK = 6 * 60 * 60
END_SECONDS = 60
RENAME_SECONDS = 20
DEB_FOLDER = Path("/opt/openfall")
ASIDE = ".old-version"
IN_USE = (
    "The update was not installed, because files of OpenFall are in use. Close other "
    "programs that use its tools, then try again."
)


# This copy of the app


def program_in(folder: Path, terminal: bool = False) -> Path:
    if WINDOWS:
        return folder / ("openfall-cli.exe" if terminal else "OpenFall.exe")
    if MACOS:
        return folder / "Contents/MacOS" / ("openfall-cli" if terminal else "OpenFall")
    return folder / "openfall"


@dataclass(frozen=True)
class Place:
    """Where this copy of the app is, and how it got there."""

    kind: str  # "source", "setup", "zip", "app", "deb" or "tar"
    folder: Path

    @classmethod
    def find(cls) -> Place:
        program = Path(sys.executable).resolve()
        folder = program.parent
        if not getattr(sys, "frozen", False):
            return cls("source", resource())
        if WINDOWS:
            installed = any(folder.glob("unins*.exe"))
            return cls("setup" if installed else "zip", folder)
        if MACOS:
            return cls("app", program.parents[2])
        return cls("deb" if folder == DEB_FOLDER else "tar", folder)

    @property
    def file(self) -> str:
        """The file of a release that belongs to this copy."""
        arm = platform.machine().lower() in ("arm64", "aarch64")
        linux = f"OpenFall-linux-{'arm64' if arm else 'amd64'}"
        return {
            "setup": "OpenFall-windows-setup.exe",
            "zip": "OpenFall-windows.zip",
            "app": f"OpenFall-macos-{'apple-silicon' if arm else 'intel'}.dmg",
            "deb": f"{linux}.deb",
            "tar": f"{linux}.tar.gz",
        }.get(self.kind, "")


# The newest release


@dataclass(frozen=True)
class Release:
    version: str
    page: str
    url: str = ""  # These two are empty when this copy cannot update itself
    digest: str = ""
    size: int = 0


def latest(file: str) -> Release:
    response = httpx.get(
        os.environ.get(TEST_ADDRESS) or ADDRESS,
        headers={"Accept": "application/vnd.github+json"},
        follow_redirects=True,
        timeout=20,
    )
    response.raise_for_status()
    data = response.json()
    release = Release(data["tag_name"].removeprefix("v"), data["html_url"])
    for asset in data["assets"]:
        kind, _, digest = (asset.get("digest") or "").partition(":")
        if asset["name"] == file and kind == "sha256":
            url = asset["browser_download_url"]
            return replace(release, url=url, digest=digest, size=asset["size"])
    return release


def count_downloads() -> int:
    """All downloads of all releases. The nightly build starts from 0 each time."""
    response = httpx.get(
        ADDRESS.removesuffix("/latest"), params={"per_page": 100}, timeout=20,
        headers={"Accept": "application/vnd.github+json"}, follow_redirects=True,
    )
    response.raise_for_status()
    return sum(
        asset["download_count"]
        for release in response.json() if not release["prerelease"]
        for asset in release["assets"] if asset["name"] != "SHA256SUMS.txt"
    )


def is_newer(version: str, than: str = __version__) -> bool:
    def numbers(text: str) -> list[int]:
        return [int(part) for part in re.findall(r"\d+", text)]

    return bool(os.environ.get(TEST_ADDRESS)) or numbers(version) > numbers(than)


# Installing it


def updates_folder() -> Path:
    return data_dir() / "updates"


def download(release: Release, path: Path, progress: Callable[[int], None]) -> None:
    """Fetch the new version, and refuse a file that is not the published one."""
    digest = hashlib.sha256()
    done = 0
    with (
        httpx.stream("GET", release.url, follow_redirects=True, timeout=60) as response,
        path.open("wb") as file,
    ):
        response.raise_for_status()
        for part in response.iter_bytes(1 << 20):
            file.write(part)
            digest.update(part)
            done += len(part)
            progress(min(100, done * 100 // max(release.size, 1)))
    if digest.hexdigest() != release.digest:
        path.unlink()
        raise AgentError("The download was damaged, so it was not used. Try again.")


def unpack(file: Path, folder: Path) -> Path:
    """Returns the app inside a zip, tar.gz or dmg file."""
    folder.mkdir()
    if file.suffix == ".zip":
        with zipfile.ZipFile(file) as archive:
            archive.extractall(folder)
    elif file.suffix == ".gz":
        with tarfile.open(file) as archive:
            archive.extractall(folder, filter="data")
    else:
        disk = file.with_name("disk")
        disk.mkdir()
        _run("hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", disk, file)
        try:
            _run("ditto", disk / "OpenFall.app", folder / "OpenFall.app")
        finally:
            _run("hdiutil", "detach", "-force", disk)
    for app in folder.iterdir():
        if program_in(app).exists():
            return app
    raise AgentError("The download does not contain OpenFall.")


def _run(*command: str | Path) -> str:
    done = subprocess.run(
        [str(part) for part in command], env=_environment(), stdin=subprocess.DEVNULL,
        capture_output=True, encoding="utf-8", errors="replace", timeout=600, **no_window(),
    )
    if done.returncode:
        details = (done.stderr or done.stdout).strip()[-300:]
        raise AgentError(f"{Path(command[0]).name} failed: {details or done.returncode}")
    return done.stdout


def _environment() -> dict[str, str]:
    """Otherwise the new version would take itself for a part of the old one."""
    return {**child_environment(), "PYINSTALLER_RESET_ENVIRONMENT": "1"}


def _start(*command: str | Path) -> None:
    """Start a program that goes on when this one ends."""
    options: dict[str, Any] = {"start_new_session": True}
    if WINDOWS:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        options = {"creationflags": flags}
    subprocess.Popen(
        [str(part) for part in command], env=_environment(), cwd=Path.home(),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        **options,
    )


def start_app(folder: Path, arguments: list[str]) -> None:
    if not MACOS:
        return _start(program_in(folder), *arguments)
    # Through the system, so that it treats the app as one the user has opened
    ours = [f"{k}={v}" for k, v in os.environ.items() if k.startswith("OPENFALL_")]
    env = [part for item in ours for part in ("--env", item)]
    _start("open", "-n", *env, folder, "--args", *arguments)


def install(place: Place, version: str, file: Path, arguments: list[str]) -> None:
    """Start what replaces this app. The app has to quit right after this."""
    if place.kind == "setup":
        return _start(
            file, "/SILENT", "/SUPPRESSMSGBOXES", "/NOCANCEL", "/NORESTART", "/SP-",
            f"/startagain={' '.join(['app', *arguments])}",
        )
    plan = {"pid": os.getpid(), "folder": str(place.folder), "arguments": arguments}
    if place.kind == "deb":
        _install_deb(file)
        helper = program_in(place.folder)
    else:
        try:
            tempfile.TemporaryFile(dir=place.folder).close()
        except OSError as exc:
            raise AgentError(
                f"OpenFall may not change its own folder {place.folder}. Download the new "
                "version from its page instead."
            ) from exc
        new = unpack(file, file.with_name("new"))
        # Before the old version closes, make sure that the new one runs here
        if _run(program_in(new, terminal=True), "--version").strip() != version:
            raise AgentError("The download is not the expected version.")
        plan["new"] = str(new)
        helper = program_in(new)
    (updates_folder() / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    _start(helper, "finish-update")


def _install_deb(file: Path) -> None:
    if not shutil.which("pkexec"):
        raise AgentError(f"Install the new version with: sudo apt install {file}")
    done = subprocess.run(
        ["pkexec", "apt-get", "install", "-y", str(file)], env=child_environment(),
        stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
    )
    if done.returncode in (126, 127):
        raise AgentError("The update was not installed, because it was not allowed.")
    if done.returncode:
        raise AgentError(f"The update was not installed: {done.stderr.strip()[-300:]}")


# After the old version has quit. The files of a plan come from the version before this one


def finish() -> int:
    folder = updates_folder()
    plan = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
    app = Path(plan["folder"])
    problem = ""
    if not _wait_for_end(plan["pid"]):
        problem = "The update was not installed, because the old version did not close."
    elif plan.get("new"):
        try:
            take_place(Path(plan["new"]), app)
        except OSError:
            log.exception("The files could not be replaced")
            problem = IN_USE
    if problem:
        (folder / "problem.txt").write_text(problem, encoding="utf-8")
    start_app(app, plan["arguments"])
    return 1 if problem else 0


def _wait_for_end(pid: int) -> bool:
    deadline = time.monotonic() + END_SECONDS
    while time.monotonic() < deadline:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.2)
    return False


def take_place(new: Path, folder: Path) -> None:
    """Replace the app's own files and keep all others. Undone if a step fails."""
    aside = folder / ASIDE
    shutil.rmtree(aside, ignore_errors=True)
    aside.mkdir()
    names: list[str] = []
    try:
        for item in new.iterdir():
            place = folder / item.name
            if os.path.lexists(place):
                _rename(place, aside / item.name)
            names.append(item.name)
            if item.is_dir():
                shutil.copytree(item, place, symlinks=True)
            else:
                shutil.copy2(item, place)
    except OSError:
        for name in names:
            _remove(folder / name)
        for old in aside.iterdir():
            _rename(old, folder / old.name)
        aside.rmdir()  # Only when everything is back
        raise
    shutil.rmtree(aside, ignore_errors=True)


def _rename(path: Path, target: Path) -> None:
    """Windows still holds files for a moment after a program has ended."""
    deadline = time.monotonic() + RENAME_SECONDS
    while True:
        try:
            path.rename(target)
            return
        except OSError:
            if not WINDOWS or time.monotonic() > deadline:
                raise
        time.sleep(0.5)


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


# For the running app


class Updater:
    """Looks for new versions, and installs one when the user asks for it."""

    def __init__(
        self,
        tell: Callable[[dict[str, Any]], Awaitable[None]],
        is_busy: Callable[[], bool],
    ) -> None:
        self._tell = tell
        self._is_busy = is_busy
        self.place = Place.find()
        self.release: Release | None = None  # Only a newer one
        self.status = ""  # "downloading" or "installing"
        self.progress = 0
        self.problem = ""
        left = updates_folder() / "problem.txt"
        if left.exists():
            self.problem = left.read_text(encoding="utf-8")
            left.unlink()

    def state(self) -> dict[str, Any]:
        release = self.release
        return {
            "version": release.version if release else "",
            "page": release.page if release else "",
            "can_install": bool(release and release.digest),
            "status": self.status,
            "progress": self.progress,
            "problem": self.problem,
        }

    async def _changed(self) -> None:
        await self._tell({"type": "update", **self.state()})

    async def watch(self, wanted: Callable[[], bool]) -> None:
        await asyncio.sleep(FIRST_CHECK)
        await asyncio.to_thread(self._clean)
        while True:
            if wanted():
                try:
                    await self.check()
                except AgentError as exc:
                    log.info("%s", exc)
            await asyncio.sleep(NEXT_CHECK)

    def _clean(self) -> None:
        """Remove what an earlier update has left."""
        if not self.status:
            shutil.rmtree(updates_folder(), ignore_errors=True)
            shutil.rmtree(self.place.folder / ASIDE, ignore_errors=True)

    async def check(self) -> None:
        if self.status:
            return
        try:
            release = await asyncio.to_thread(latest, self.place.file)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise AgentError(f"Could not look for a new version: {exc}") from exc
        self.release = release if is_newer(release.version) else None
        await self._changed()

    def require_update(self) -> Release:
        if self.status:
            raise AgentError("The update has already started.")
        if self.release is None or not self.release.digest:
            raise AgentError("There is no new version that OpenFall can install here.")
        return self.release

    async def install(self, arguments: list[str], leave: Callable[[], None]) -> None:
        release = self.require_update()
        self.status, self.progress, self.problem = "downloading", 0, ""
        try:
            await self._changed()
            file = await self._download(release)
            self.status = "installing"
            await self._changed()
            while self._is_busy():
                await asyncio.sleep(0.5)
            await asyncio.to_thread(install, self.place, release.version, file, arguments)
        except (
            AgentError, OSError, httpx.HTTPError, subprocess.SubprocessError,
            tarfile.TarError, zipfile.BadZipFile,
        ) as exc:
            log.exception("The update failed")
            reason = str(exc) if isinstance(exc, AgentError) else f"It failed: {exc}"
            self.status, self.problem = "", reason
            await self._changed()
        else:
            leave()

    async def _download(self, release: Release) -> Path:
        def show(percent: int) -> None:
            self.progress = percent

        def work() -> Path:
            folder = updates_folder()
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir(parents=True, exist_ok=True)
            file = folder / self.place.file
            download(release, file, show)
            return file

        task = asyncio.create_task(asyncio.to_thread(work))
        while not task.done():
            await asyncio.wait({task}, timeout=0.5)
            await self._changed()
        return task.result()

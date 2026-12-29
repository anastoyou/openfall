"""Shows the interface in the user's browser. Used on Linux, and with --browser."""

from __future__ import annotations

import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable

from ..core.config import child_environment
from .base import NoWindow


class BrowserWindow(NoWindow):
    def __init__(self) -> None:
        self._finished = threading.Event()
        self._new_url: Callable[[], str] | None = None

    def run(
        self, new_url: Callable[[], str], debug: bool, hidden: bool = False
    ) -> None:
        self._new_url = new_url
        if not hidden:
            self._open()
        print("OpenFall is running. Press Ctrl+C here to quit.", flush=True)
        try:
            while not self._finished.wait(1):
                pass
        except KeyboardInterrupt:
            pass

    def show(self) -> None:
        self._open()

    def _open(self) -> None:
        if self._new_url is None:
            return
        url = self._new_url()  # It works once, so nobody can reuse it later
        opened = False
        if sys.platform.startswith("linux"):
            try:
                subprocess.Popen(
                    ["xdg-open", url], env=child_environment(), start_new_session=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                opened = True
            except OSError:
                pass
        if not opened and not webbrowser.open(url):
            print(f"Open this address in a browser: {url}", flush=True)

    def quit(self) -> None:
        self._finished.set()

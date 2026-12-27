"""Let a packaged app update itself from a release that this script offers.

Run: python packaging/check_update.py APP FILE
APP is the folder of the app, or OpenFall.app. FILE is the download that belongs to it.
An app that no installer has put there is copied first, so the build stays as it is.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openfall import __version__  # noqa: E402
from openfall.update import TEST_ADDRESS, program_in  # noqa: E402


def offer(file: Path) -> str:
    """A release page like GitHub's, with this file."""
    data = file.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            address = f"http://127.0.0.1:{self.server.server_port}"
            asset = {
                "name": file.name,
                "size": len(data),
                "digest": f"sha256:{hashlib.sha256(data).hexdigest()}",
                "browser_download_url": f"{address}/file",
            }
            release = {"tag_name": f"v{__version__}", "html_url": address}
            text = json.dumps({**release, "assets": [asset]})
            body = data if self.path == "/file" else text.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/latest"


def main() -> None:
    app, file = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    installed = file.suffix in (".exe", ".deb")
    folder = Path(tempfile.mkdtemp())
    data = folder / "data"
    if not installed:
        app = Path(shutil.copytree(app, folder / app.name, symlinks=True))
    old = next(path for path in (app / "_internal", app / "Contents") if path.is_dir())
    if file.suffix != ".deb":  # Which only root may change
        (old / "left-over.txt").write_text("from the old version")
        (app / "notes.txt").write_text("from the user")
    env = {**os.environ, "OPENFALL_DATA_DIR": str(data), TEST_ADDRESS: offer(file)}
    subprocess.Popen([program_in(app), "--browser"], env=env)
    details: dict = {}

    def wait_for(what: str, ready) -> None:
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            try:
                if ready():
                    print(f"{time.monotonic() - started:5.1f}s  {what}", flush=True)
                    return
            except (OSError, ValueError):
                pass  # Between two copies there is no file and no server
            time.sleep(0.3)
        for log in data.glob("*.log"):
            print(f"--- {log.name}\n{log.read_text('utf-8', errors='replace')[-3000:]}")
        sys.exit(f"Not reached: {what}")

    def ask(method: str, path: str) -> dict:
        call = urllib.request.Request(
            f"http://127.0.0.1:{details['port']}/api/{path}", method=method,
            headers={"X-OpenFall-Token": details["token"]},
        )
        with urllib.request.urlopen(call, timeout=30) as response:
            return json.load(response)

    def is_running() -> bool:
        details.update(json.loads((data / "running.json").read_text()))
        return ask("GET", "state")["version"] == __version__

    started = time.monotonic()
    wait_for("the app runs", is_running)
    first = details["token"]
    assert ask("POST", "update/check")["can_install"], "The update was not offered"
    ask("POST", "update")

    def is_new() -> bool:
        is_running()  # Finds the copy that runs now
        problem = ask("GET", "state")["update"]["problem"]
        if problem:
            sys.exit(f"The update failed: {problem}")
        return details["token"] != first

    wait_for("the new version runs", is_new)
    if file.suffix != ".deb":
        assert not (old / "left-over.txt").exists(), "The old files are still there"
        assert (app / "notes.txt").exists(), "A file of the user was removed"
    assert not (app / ".old-version").exists()
    ask("POST", "quit")
    wait_for("it has quit", lambda: not (data / "running.json").exists())
    print("The app can update itself.")


if __name__ == "__main__":
    main()

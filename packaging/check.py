"""Try a packaged app through its MCP interface, the way another program would use it.

Run: python packaging/check.py PROGRAM [--no-browser]
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Page(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<title>Packed</title><button>Press me</button>")

    def log_message(self, *_) -> None:
        pass


def main() -> None:
    program = sys.argv[1]
    folder = tempfile.mkdtemp()
    env = {**os.environ, "OPENFALL_DATA_DIR": folder, "OPENFALL_HEADLESS": "1"}
    report = subprocess.run(
        [program, "doctor"], env=env, check=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE,
    ).stdout
    print(report)
    assert "[ok] Tunnel: included, cloudflared version" in report
    assert "[ok] Tailscale: included, Tailscale" in report
    assert "[ok] Wake word" in report
    process = subprocess.Popen(
        [program, "mcp"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        encoding="utf-8",
    )
    number = 0

    def ask(method: str, **params) -> dict:
        nonlocal number
        number += 1
        message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()
        return json.loads(process.stdout.readline())["result"]

    def use(name: str, **arguments) -> list[dict]:
        started = time.monotonic()
        result = ask("tools/call", name=name, arguments=arguments)
        text = result["content"][0].get("text", "")
        seconds = time.monotonic() - started
        print(f"{name} ({seconds:.1f}s): {text[:150]!r}", flush=True)
        # A build machine cannot give the permissions that a Mac asks its user for.
        if result.get("isError") and not (sys.platform == "darwin" and "allowed" in text):
            sys.exit(f"{name} failed: {text}")
        return result["content"]

    ask("initialize", protocolVersion="2025-06-18")
    tools = ask("tools/list")["tools"]
    print(len(tools), "tools")
    assert len(tools) == 63
    use("system_info")
    use("run_command", command="echo hello")
    windows = use("list_windows")[0]["text"]
    screen = use("look_at_screen")
    assert sys.platform == "darwin" or screen[-1]["type"] == "image"
    if windows[:1].isdigit() and sys.platform == "win32":
        use("inspect_window", window=int(windows.split()[0]))
    if "--no-browser" not in sys.argv:
        site = ThreadingHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        page = use("browser_open", url=f"http://127.0.0.1:{site.server_port}/")
        assert "Press me" in page[0]["text"]
    process.stdin.close()
    process.wait(20)
    print("The packaged app works.")


if __name__ == "__main__":
    main()

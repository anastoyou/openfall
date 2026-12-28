"""Test the parts that deal with other programs: MCP clients, the tunnel, other copies."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from openfall import tunnel
from openfall.instance import Instance

ROOT = Path(__file__).parent.parent


def test_mcp_over_stdio(tmp_path):
    messages = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {"id": 3, "method": "tools/call",
         "params": {"name": "system_info", "arguments": {}}},
        {"id": 4, "method": "tools/call", "params": {"name": "nothing"}},
        {"id": 5, "method": "server/discover"},
        {"id": 6, "method": "tools/call",
         "params": {"name": "read_text_file", "arguments": {"path": "relative"}}},
    ]
    text = "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)
    done = subprocess.run(
        [sys.executable, "-m", "openfall", "mcp"], input=text + "not json\n",
        capture_output=True, encoding="utf-8", timeout=60, cwd=ROOT,
        env={**os.environ, "OPENFALL_DATA_DIR": str(tmp_path)},
    )
    replies = {row["id"]: row for row in map(json.loads, done.stdout.splitlines())}
    assert sorted(replies) == [1, 2, 3, 4, 5, 6], done.stderr
    assert replies[1]["result"]["protocolVersion"] == "2025-06-18"
    tools = {tool["name"]: tool for tool in replies[2]["result"]["tools"]}
    assert len(tools) == 61
    assert tools["list_windows"]["annotations"]["readOnlyHint"]
    assert not tools["delete_item"]["annotations"]["readOnlyHint"]
    assert tools["type_text"]["inputSchema"]["required"] == ["window", "text"]
    assert "memory_total_gb" in replies[3]["result"]["content"][0]["text"]
    assert "error" in replies[4] and replies[5]["error"]["code"] == -32601
    assert replies[6]["result"]["isError"]


def test_only_one_copy_runs():
    first, second = Instance(), Instance()
    assert first.claim() and not second.claim()
    first.publish(1, "secret")
    first.publish(9, "secret")  # Also when the file was left behind
    details = Instance()._details
    if sys.platform != "win32":
        assert details.stat().st_mode & 0o077 == 0
    assert not second.ask("show")  # Nothing answers there
    first.release()
    assert not details.exists()
    third = Instance()
    assert third.claim()
    third.release()


@pytest.mark.parametrize("is_genuine", [True, False])
def test_the_tunnel_program_is_checked(monkeypatch, tmp_path, is_genuine):
    monkeypatch.setattr(tunnel, "release_file", lambda: "cloudflared-linux-amd64")
    data = b"a program"
    checksum = hashlib.sha256(data if is_genuine else b"other").hexdigest()
    monkeypatch.setitem(tunnel.CHECKSUMS, "cloudflared-linux-amd64", checksum)

    class Response:
        content = data

        def raise_for_status(self):
            pass

    monkeypatch.setattr(tunnel.httpx, "get", lambda *_, **__: Response())
    if is_genuine:
        assert tunnel.download(tmp_path).read_bytes() == data
    else:
        with pytest.raises(OSError, match="checksum"):
            tunnel.download(tmp_path)
        assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("answers", "works"),
    [
        ([False, False, None, True], True),  # Slow, and one check failed
        ([False] * 9, False),  # It never starts to work
        ([None] * 9, True),  # The check is blocked on this network
    ],
)
def test_an_address_is_shown_when_it_works(monkeypatch, answers, works):
    clock = [0.0]
    left = list(answers)
    monkeypatch.setattr(tunnel.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(tunnel, "_exists", lambda host: left.pop(0))

    def wait(seconds):
        clock[0] += 300 if works is False else 9
        return False

    assert tunnel._wait_for_dns("x.trycloudflare.com", wait) is works
    if True in answers:
        assert not left


@pytest.mark.parametrize("ending", ["works", "never works", "ended", "stopped"])
def test_only_a_working_address_is_reported(monkeypatch, ending):
    reports, killed = [], []
    link = tunnel.Tunnel(1, lambda *report: reports.append(report))

    class Process:
        def poll(self):
            return 1 if ending == "ended" else None

    if ending == "stopped":
        link._stopped.set()
    monkeypatch.setattr(tunnel, "_wait_for_dns", lambda *_: ending != "never works")
    monkeypatch.setattr(link, "_end", killed.append)
    link._announce("https://x.trycloudflare.com", Process())
    assert reports == ([("https://x.trycloudflare.com", "")] if ending == "works" else [])
    assert bool(killed) == (ending == "never works")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses a job object")
def test_the_tunnel_ends_with_the_app(tmp_path):
    import time

    import psutil

    command = ["/bin/sh", "-c", tunnel.WATCHER, "x", "sleep", "60"]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(0.5)
    children = psutil.Process(process.pid).children(recursive=True)
    sleeper = next(child for child in children if child.name() == "sleep")
    process.stdin.close()  # What the system does when the app ends
    process.wait(5)
    assert not sleeper.is_running() or sleeper.status() == psutil.STATUS_ZOMBIE


@pytest.mark.skipif(sys.platform != "win32", reason="Only Windows opens terminals")
def test_starts_without_a_terminal(tmp_path):
    from openfall import background

    code = """import ctypes, sys, fastapi
window = ctypes.windll.kernel32.GetConsoleWindow()
open(sys.argv[1], "w").write(f"{window} {sys.prefix}")"""
    file = tmp_path / "result"
    assert background.start("-c", code, str(file)).wait(30) == 0
    assert file.read_text() == f"0 {sys.prefix}"

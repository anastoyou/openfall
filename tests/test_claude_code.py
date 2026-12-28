"""Test the Claude Code engine with a stand-in program that follows the same protocol."""

import json
import os
import shlex
import sys
import time
from pathlib import Path

import pytest

from openfall.brain import claude_code, engines
from openfall.core.config import Settings
from openfall.server import LocalServer, Service
from tests.test_server import events, request, wait_for

FAKE = Path(__file__).with_name("fake_claude.py")


@pytest.fixture
def log(tmp_path, monkeypatch):
    """Put the stand-in on the PATH, under the name of the real program."""
    folder = tmp_path / "programs with spaces"
    folder.mkdir()
    if sys.platform == "win32":
        program = folder / "claude.cmd"
        program.write_text(f'@"{sys.executable}" "{FAKE}" %*\n')
    else:
        program = folder / "claude"
        command = shlex.join([sys.executable, str(FAKE)])
        program.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
        program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "log.txt"))
    monkeypatch.setenv("CLAUDECODE", "1")  # As when it is started from Claude Code
    engines.forget()
    yield tmp_path / "log.txt"
    engines.forget()


@pytest.fixture
def server(log):
    Settings().save()  # Everything automatic
    result = LocalServer(Service())
    result.start()
    yield result
    result.close()


def read(log):
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def chat(server, text, conversation=None):
    body = {"text": text, "conversation": conversation}
    status, data = request(server, "POST", "/api/chat", body)
    assert status == 200, data
    return json.loads(data)["conversation"]


def test_it_is_found_and_answers_without_any_setup(server, log):
    engine = json.loads(request(server, "GET", "/api/engine")[1])
    assert engine["ready"] and engine["provider"] == "claude-code"
    with events(server) as socket:
        number = chat(server, "hi there")
        assert wait_for(socket, "partial")["text"] == "Hello! അതെ"
        usage = wait_for(socket, "usage")
        assert (usage["requests"], usage["input"], usage["output"]) == (2, 105, 7)
        assert usage["reused"] == 100
        assert wait_for(socket, "reply")["text"] == "Hello! അതെ"
        wait_for(socket, "idle")
    sent = read(log)[0]
    assert sent["prompt"].startswith("hi there\n\n[The program adds the current time: ")
    assert sent["session"] and not sent["resume"]
    assert "You are OpenFall" in sent["system"]
    # Otherwise the chat would have to be read again every minute
    assert "current time" not in sent["system"]
    assert sent["token_hidden"] and not sent["nested"]
    tools = sent["arguments"][sent["arguments"].index("--tools") + 1]
    assert tools == "ToolSearch"  # None of Claude Code's tools that do something
    assert server.service.store.session(number) == (sent["session"], 2)


def test_the_chosen_speed_is_used(server, log):
    settings = server.service.settings.model_dump()
    with events(server) as socket:
        chat(server, "the usual speed")
        wait_for(socket, "idle")
        body = {**settings, "effort": "high"}
        assert request(server, "PUT", "/api/settings", body)[0] == 200
        chat(server, "more careful")
        wait_for(socket, "idle")
    used = [sent["arguments"] for sent in read(log)]
    assert [item[item.index("--effort") + 1] for item in used] == ["low", "high"]
    body = {**settings, "effort": "enormous"}
    assert request(server, "PUT", "/api/settings", body)[0] == 422


@pytest.mark.parametrize("approved", [True, False])
def test_risky_tools_ask_first(server, approved):
    with events(server) as socket:
        number = chat(server, "ask for permission")
        assert wait_for(socket, "progress")["text"] == "Let me do that."
        question = wait_for(socket, "approval")
        assert question["tool"] == "run_command"
        answer = {"id": question["id"], "approved": approved}
        request(server, "POST", "/api/approval", answer)
        assert wait_for(socket, "tool_end")["ok"] is approved
        reply = wait_for(socket, "reply")["text"]
        assert ("hello" in reply) is approved
        wait_for(socket, "idle")
    items = json.loads(request(server, "GET", f"/api/conversations/{number}")[1])
    kinds = [item["type"] for item in items]
    assert kinds == ["user", "progress", "tool", "reply"]
    assert items[2]["ok"] is approved


def test_the_chat_goes_on_and_survives_a_lost_session(server, log):
    with events(server) as socket:
        number = chat(server, "first message")
        wait_for(socket, "idle")
        chat(server, "second message", number)
        wait_for(socket, "idle")
        chat(server, "it is lost now", number)
        wait_for(socket, "idle")
    first, second, refused, fresh = read(log)
    assert second["resume"] == refused["resume"] == first["session"]
    assert second["prompt"].startswith("second message")  # Only what is new is sent
    assert fresh["session"] and not fresh["resume"]
    assert "USER: first message" in fresh["prompt"]
    assert "it is lost now" in fresh["prompt"]
    assert server.service.store.session(number) == (fresh["session"], 6)


def test_it_learns_what_another_engine_did(server, log):
    with events(server) as socket:
        number = chat(server, "first message")
        wait_for(socket, "idle")
        store = server.service.store
        store.add_message(number, {"role": "user", "content": "asked elsewhere"})
        store.add_message(number, {"role": "assistant", "content": "answered elsewhere"})
        chat(server, "and now", number)
        wait_for(socket, "idle")
    prompt = read(log)[1]["prompt"]
    assert "asked elsewhere" in prompt and "answered elsewhere" in prompt
    assert "first message" not in prompt


def test_stop_ends_the_program(server):
    with events(server) as socket:
        chat(server, "please hang")
        wait_for(socket, "partial")
        started = time.monotonic()
        server.stop_task()
        assert "Stopped" in wait_for(socket, "reply")["text"]
        assert time.monotonic() - started < 5


def test_a_lost_sign_in_is_explained(server, monkeypatch):
    with events(server) as socket:
        chat(server, "signed out")
        assert "not signed in" in wait_for(socket, "error")["text"]
        wait_for(socket, "idle")
    engines.forget()
    monkeypatch.setenv("FAKE_CLAUDE_OUT", "1")
    server.service.settings.provider = "claude-code"
    engine = json.loads(request(server, "GET", "/api/engine")[1])
    assert not engine["ready"] and engine["claude_code"]


def test_deleting_a_chat_deletes_the_programs_copy(server, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    with events(server) as socket:
        number = chat(server, "hi")
        wait_for(socket, "idle")
    session, _ = server.service.store.session(number)
    folder = tmp_path / "config" / "projects" / "some-folder"
    folder.mkdir(parents=True)
    ours, other = folder / f"{session}.jsonl", folder / "other.jsonl"
    ours.touch()
    other.touch()
    assert request(server, "DELETE", f"/api/conversations/{number}")[0] == 200
    assert not ours.exists() and other.exists()


def test_sign_ins_the_user_set_up_are_kept(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "parent")
    environment = claude_code.environment()
    assert environment["CLAUDE_CODE_USE_BEDROCK"] == "1"
    assert "CLAUDE_CODE_SESSION_ID" not in environment

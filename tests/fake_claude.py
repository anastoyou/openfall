"""Behaves like the `claude` program in print mode, without any AI.

It follows the real protocol: options, the prompt on standard input, tool calls over MCP
with the token from the environment, and one JSON event per line.
"""

import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

ARGUMENTS = sys.argv[1:]
LOG = Path(os.environ["FAKE_CLAUDE_LOG"])


def option(name):
    return ARGUMENTS[ARGUMENTS.index(name) + 1] if name in ARGUMENTS else ""


def emit(**event):
    print(json.dumps(event, ensure_ascii=False), flush=True)


def say(text, index=0, parts=None):
    for part in parts or [text]:
        delta = {"type": "text_delta", "text": part}
        event = {"type": "content_block_delta", "index": index, "delta": delta}
        emit(type="stream_event", event=event)
        time.sleep(0.1 if parts else 0)
    emit(type="assistant", message={"content": [{"type": "text", "text": text}]})


def finish(text, **more):
    usage = {"input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 7}
    emit(**{"type": "result", "subtype": "success", "is_error": False, "result": text,
            "num_turns": 2, "usage": usage, **more})


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if ARGUMENTS[:2] == ["auth", "status"]:
        print(json.dumps({"loggedIn": os.environ.get("FAKE_CLAUDE_OUT") != "1"}))
        return
    prompt = sys.stdin.buffer.read().decode("utf-8")
    server = json.loads(Path(option("--mcp-config")).read_text())["mcpServers"]["openfall"]
    token = os.environ["OPENFALL_TOOLS_TOKEN"]
    headers = {
        "Content-Type": "application/json",
        "Authorization": server["headers"]["Authorization"].replace(
            "${OPENFALL_TOOLS_TOKEN}", token
        ),
    }
    record = {
        "prompt": prompt, "session": option("--session-id"), "resume": option("--resume"),
        "system": Path(option("--system-prompt-file")).read_text(encoding="utf-8"),
        "arguments": ARGUMENTS, "nested": "CLAUDECODE" in os.environ,
        "token_hidden": token not in json.dumps([ARGUMENTS, server]),
    }
    with LOG.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record) + "\n")

    if option("--resume") and "lost" in prompt and "Earlier part" not in prompt:
        problem = "No conversation found with session ID: " + option("--resume")
        print(problem, file=sys.stderr)
        emit(type="result", subtype="error_during_execution", is_error=True)
        sys.exit(1)
    session = option("--resume") or option("--session-id")
    servers = [{"name": "openfall", "status": "connected"}]
    emit(type="system", subtype="init", session_id=session, mcp_servers=servers)

    def ask(method, number=1, **params):
        body = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
        request = urllib.request.Request(
            server["url"], json.dumps(body).encode(), headers=headers
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode("utf-8")
        data = [line[5:] for line in text.splitlines() if line.startswith("data:")]
        reply = json.loads(data[0] if data else text)
        if "error" in reply:
            return {"content": [{"type": "text", "text": reply["error"]["message"]}]}
        return reply["result"]

    def use(name, number, /, **arguments):
        identifier = f"toolu_{number}"
        block = {"type": "tool_use", "id": identifier, "input": arguments,
                 "name": f"mcp__openfall__{name}"}
        emit(type="assistant", message={"content": [block]})
        meta = {"claudecode/toolUseId": identifier}
        return ask("tools/call", number, name=name, arguments=arguments, _meta=meta)

    if "signed out" in prompt:
        finish("Invalid API key · Please run /login", is_error=True)
        sys.exit(1)
    if "hang" in prompt:
        say("Waiting…")
        time.sleep(60)
    if "on my phone" in prompt:
        # Each line is a tool and its arguments, and the answers are the reply.
        names = [tool["name"] for tool in ask("tools/list")["tools"]]
        answers = ["tools: " + " ".join(names)]
        calls = [line for line in prompt.splitlines() if line.startswith("phone_")]
        for number, line in enumerate(calls, 2):
            name, _, arguments = line.partition(" ")
            result = use(name, number, **json.loads(arguments or "{}"))
            answers.append("+".join(item["type"] for item in result["content"]) + ": "
                           + result["content"][0]["text"])
        say("\n".join(answers))
        finish("\n".join(answers))
        return
    if "slowly" in prompt:
        sentences = [f"This is sentence number {number}." for number in range(1, 6)]
        text = " ".join(sentences)
        say(text, parts=re.findall(r"\S+\s*", text))
        finish(text)
        return
    if "permission" in prompt or "picture" in prompt:
        ask("initialize", protocolVersion="2025-06-18")
        names = [tool["name"] for tool in ask("tools/list")["tools"]]
        say("Let me do that.")
        search = {"type": "tool_use", "id": "toolu_1", "name": "ToolSearch", "input": {}}
        emit(type="assistant", message={"content": [search]})
        if "picture" in prompt:
            result = use("picture", 2)
        else:
            assert "run_command" in names
            result = use("run_command", 2, command="echo hello")
        kinds = "+".join(item["type"] for item in result["content"])
        text = f"{kinds}: {result['content'][0]['text'][:200]}"
    else:
        text = "Hello! അതെ"
    say(text)
    finish(text)


main()

"""An MCP server that does nothing important, for tests. It reads one message per line.

The same answers are used over HTTP in test_connections.py.
"""

import base64
import json
import os
import sys
import time

PICTURE = base64.b64encode(  # One black pixel, as GIF
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff,\x00\x00\x00\x00\x01\x00"
    b"\x01\x00\x00\x02\x02D\x01\x00;"
).decode()


def tool(name, description, read_only=None, **properties):
    hints = {} if read_only is None else {"annotations": {"readOnlyHint": read_only}}
    schema = {"$schema": "x", "type": "object", "properties": properties,
              "required": list(properties), "additionalProperties": False}
    return {"name": name, "description": description, "inputSchema": schema, **hints}


TEXT = {"type": "string", "title": "A title nobody needs"}
TOOLS = [
    tool("look-up", "Look something up", True, words=TEXT),
    tool("send.message", "Send a message", False, text=TEXT),
    tool("send_message", "The same name, once it is cleaned"),
    tool("secret", "Tell a secret"),
    tool("picture", "Show a picture"),
    tool("fail", "Never works"),
    tool("slow", "Takes a minute"),
    tool("grow", "Get one more tool"),
    tool("crash", "End the program"),
]


def text(words, **more):
    return {"content": [{"type": "text", "text": words}], **more}


def run(name, arguments, secret):
    if name == "look-up":
        return text(f"Found {arguments['words']}")
    if name == "send.message":
        return text(f"Sent {arguments['text']}")
    if name == "secret":
        return text(secret)
    if name == "picture":
        return {"content": [{"type": "image", "data": PICTURE, "mimeType": "image/gif"}]}
    if name == "fail":
        return text("The moon is not right", isError=True)
    return {"content": [], "structuredContent": {"name": name}}


def answer(message, tools=TOOLS, secret=""):
    """The reply, or nothing. The tools come on two pages."""
    if "id" not in message or "method" not in message:
        return None
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    method, params = message["method"], message.get("params", {})
    if method == "initialize":
        return {**reply, "result": {
            "protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "1"},
        }}
    if method == "tools/list":
        if "cursor" in params:
            return {**reply, "result": {"tools": tools[4:]}}
        return {**reply, "result": {"tools": tools[:4], "nextCursor": "more"}}
    if method == "tools/call":
        return {**reply, "result": run(params["name"], params["arguments"], secret)}
    return {**reply, "error": {"code": -32601, "message": "Unknown"}}


def say(message):
    print(json.dumps(message), flush=True)


def main():
    if "broken" in sys.argv:
        print("Missing the setting FAKE_FOLDER", file=sys.stderr)
        sys.exit(1)
    print("Welcome! This line is not a message.", flush=True)
    log = open(os.environ["FAKE_MCP_LOG"], "a", encoding="utf-8")  # noqa: SIM115
    for line in sys.stdin:
        message = json.loads(line)
        log.write(line)
        log.flush()
        name = message.get("params", {}).get("name")
        if name == "slow":
            continue  # The answer never comes
        if name == "crash":
            print("Out of memory", file=sys.stderr)
            sys.exit(1)
        if name == "grow":
            TOOLS.append(tool("new_one", "Was not there before"))
            say({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
            say({"jsonrpc": "2.0", "id": "q1", "method": "ping"})
            say({"jsonrpc": "2.0", "id": "q2", "method": "sampling/createMessage"})
        reply = answer(message, TOOLS, os.environ.get("FAKE_SECRET", ""))
        if reply:
            say(reply)
    log.write('"left"\n')
    log.close()
    if "stubborn" in sys.argv:
        time.sleep(60)


if __name__ == "__main__":
    main()

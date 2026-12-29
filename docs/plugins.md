# Skills, plugins and MCP servers

Skills and plugins live in OpenFall's data folder:

| System | Folder |
| --- | --- |
| Windows | `%LOCALAPPDATA%\OpenFall` |
| macOS | `~/Library/Application Support/OpenFall` |
| Linux | `~/.local/share/openfall` |

## Skills

A skill is a text file with instructions, `skills/send-report/SKILL.md`:

```
---
name: send-report
description: Send the weekly sales report
---

1. Open ...
```

The folder's name is the skill's name: small English letters, digits and hyphens. OpenFall
reads the instructions when a task fits the description. You can also say "save this as a
skill". Changes apply from the next message.

Read a skill from someone else before you add it, because OpenFall follows it.

## Plugins

A plugin is a Python file in the folder `plugins`. Restart OpenFall to load it. Files whose
names start with `_` are skipped.

```python
from pathlib import Path

from openfall.core.permissions import Risk
from openfall.core.registry import ToolError, tool


@tool(risk=Risk.CHANGE)
def add_note(text: str) -> str:
    """Add a line to the user's notes file."""
    if not text.strip():
        raise ToolError("The note is empty.")
    with (Path.home() / "notes.txt").open("a", encoding="utf-8") as file:
        file.write(text + "\n")
    return "Note added"
```

- Every argument needs a type. The docstring tells the AI when to use the tool.
- Names must be unique, also among the built-in tools.
- Raise `ToolError` with a message that helps the AI to go on.
- Return text or data that fits in JSON. For a picture, return
  `ToolResult(True, details, png_bytes)`.
- `@tool(timeout=300)` allows more time than the usual 60 seconds.

| Risk level | Use it for | OpenFall asks first |
| --- | --- | --- |
| `Risk.SAFE` | Reading information | Never |
| `Risk.CHANGE` | Changes that are easy to undo | If you chose "every change" |
| `Risk.SENSITIVE` | Deleting, sending, buying, private data | Unless you chose "never" |

`risk` can also be a function that receives the arguments and returns a level.

A plugin has all of your permissions. Install only code you trust. If one fails to load,
Settings shows the reason. The packaged app contains only the Python packages that OpenFall
itself uses. Run OpenFall from source if your plugin needs others.

## MCP servers

Many services and programs offer their tools as an MCP server. OpenFall can use these too, with
any AI. Choose **Settings > Connected servers (MCP) > Add a server** and enter what the
instructions of the server say, in one of three forms:

| Form | Example |
| --- | --- |
| A command | `npx -y @modelcontextprotocol/server-memory` |
| An address | `https://example.com/mcp` |
| JSON, with one or more servers | `{"mcpServers": {"memory": {"command": "npx", "args": [...]}}}` |

Keys belong under **Secrets**, one in each line. A program gets them as environment variables,
such as `API_KEY=abc123`, and an address as headers, such as `Authorization: Bearer abc123`.
Values under `env` and `headers` in JSON are kept as secrets too. Do not put a key into the
command, because the command is saved in a file.

The tools can be used from the next message. If a server does not connect, Settings shows the
reason and **Try again**.

- Commands with `npx` need [Node.js](https://nodejs.org), and those with `uvx` need
  [uv](https://docs.astral.sh/uv/). Both are free.
- Some addresses want you to sign in with a browser, which OpenFall cannot do by itself. The
  free program `mcp-remote` does it: `npx -y mcp-remote https://example.com/mcp`.
- Servers that only know the old "HTTP+SSE" way of 2024 are not supported as an address.
  `mcp-remote` helps here as well.
- OpenFall uses the tools of a server, not its prompts and resources.
- A tool has five minutes for its answer.

A server that you add as a command is a program with all of your permissions. Add only those you
trust. OpenFall asks before each of their tools, unless the server marks it as one that only
reads.

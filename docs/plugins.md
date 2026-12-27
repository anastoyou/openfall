# Skills and plugins

Both live in OpenFall's data folder:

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

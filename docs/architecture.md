# How OpenFall works

```
Interface (web/)            Phone or browser elsewhere (web/phone.*)
    |  this computer only       |  Cloudflare tunnel (tunnel.py)
server.py ------------------ remote.py
    |
brain/   an engine runs the task
    |    claude_code.py: the user's own `claude` program
    |    api.py: any service with OpenAI's format, or Ollama
    |
core/registry.py ---- core/permissions.py: ask first?
    |
tools/   62 tools, plus plugins
    |
desktop/ windows.py, macos.py, linux.py with x11.py
```

| Folder | Contents |
| --- | --- |
| `openfall/brain` | Choosing an AI, running a task, keeping requests small |
| `openfall/core` | Settings, chats, voice, schedules, skills, tool registry, permissions |
| `openfall/desktop` | One class per system with the same methods. `base.py` lists them |
| `openfall/tools` | What the AI can do. Most tools are the same on every system |
| `openfall/window` | The app's window. Linux shows it in a browser |
| `openfall/web` | Interface for the computer and the phone, without a build step |
| `mobile` | Android app: a QR scanner and a view of the phone page |
| `packaging` | Installers |
| `site` | The project's page |

## A task

1. The message is saved, and `engines.choose` picks the AI. The free one (`free.py`) comes last.
2. The AI answers or calls tools. Each call is checked, given a risk level and, if needed,
   shown to the user for approval.
3. Results and errors go back to the AI, which goes on or tries another way.
4. The task ends with an answer, a stop, or the step limit in Settings.

## Files in a chat

An attached file is copied to `files` in the data folder, and its place is added to the
message, so every AI can find it. The copy is deleted with its chat. `send_file` shows a file
in the chat without copying it. A phone saves it from an address that works for two minutes.

## Claude Code as the engine

OpenFall starts the unmodified `claude` program in its documented print mode (`claude -p`),
with events as JSON lines. It turns off Claude Code's own tools and gives it one MCP server:
OpenFall's tools, on the local server. Only the search for tools stays on, so a request holds
the names of the tools and the descriptions of those that are used, not all 60 of them. So every action goes through OpenFall's permissions
and shows up in the chat.

The address needs a token that is made for each task and passed as an environment variable,
so it is in no file or command line. Claude Code keeps the conversation as a session. If the
session is lost, or another engine answered in between, OpenFall sends what was missed.

Claude Code signs in by itself. Please keep it that way: code that reads, copies or
forwards its login will not be accepted.

## Other engines

Every step sends the chat again, so its size decides the cost. `brain/context.py` therefore
shortens old tool results, sends only the latest screenshots, and replaces old messages with
a summary when a chat gets long. The saved chat does not change.

## Updates

`update.py` asks GitHub for the newest release and downloads the file for this kind of
installation. The Windows installer and the .deb package replace the app themselves. For the
others, the new version is started once with `finish-update`: it waits until the old one has
ended, takes its place and opens the app. If that fails, the old files come back.

## Controlling apps

The AI is told to use direct tools first, then the names of buttons and fields, and
screenshots last, because names do not depend on where things are.

| | Windows | macOS | Linux |
| --- | --- | --- | --- |
| Buttons and fields | UI Automation | Accessibility API | AT-SPI over D-Bus |
| Windows | Win32 | Accessibility API, Quartz | EWMH over X11 |
| Mouse and keyboard | `SendInput` | Quartz events | XTEST |

Tools share one worker thread, because browser and accessibility objects belong to the
thread that made them.

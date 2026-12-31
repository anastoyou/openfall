# How OpenFall works

```
Interface (web/)            Phone or browser elsewhere (web/phone.*, web/worker.js)
    |                           |    and AI apps on the web (apps.py)
    |  this computer only       |  Tailscale (tailscale.py) or Cloudflare (tunnel.py)
server.py ------------------ remote.py
    |
brain/   an engine runs the task
    |    claude_code.py: the user's own `claude` program
    |    api.py: any service with OpenAI's format, or Ollama
    |
core/registry.py ---- core/permissions.py: ask first?
    |
tools/   63 tools, plus plugins          handset.py: tools for a phone
    |    and connections.py: tools of other MCP servers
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
| `helper` | The program with Tailscale inside, in Go |
| `mobile` | Android app: the phone page, a floating assistant and control of the phone |
| `mobile/ios` | iPhone app: the phone page, Siri, Shortcuts and the share menu |
| `packaging` | Installers |
| `site` | The project's page |

## A task

1. The message is saved, and `engines.choose` picks the AI. The free one (`free.py`) comes last.
2. The AI answers or calls tools. Each call is checked, given a risk level and, if needed,
   shown to the user for approval.
3. Results and errors go back to the AI, which goes on or tries another way.
4. The task ends with an answer, a stop, or the step limit in Settings.

A message that arrives while a task is running waits in `Service._waiting`, on the computer
only and until OpenFall closes. The next one starts when a task is done. After a stop or an
error the rest is held, because it may no longer be what the user wants.

When the phone page is opened, or comes back after ten minutes, `showLast` in `web/phone.js`
shows the chat of the running task, else the chat that was open last on this phone, else the
newest one of any phone. The event `status` names the running chat. In the history of a running
task, the step without a result has the mark `running`. The app's small window begins with a
new chat.

## A task on a phone

The AI and its engine always run on the computer. A phone task differs in three things:
`handset.py` gives it other tools and instructions, and the permission mode is never less
than "ask before risky actions".

1. The app says on the connection of the page that it may operate its phone.
2. A tool sends one action, such as `tap` with a number, to the device that started the task.
3. `web/assistant.js` passes it to `ControlService.java`, which does it, waits until the
   screen is quiet, and answers with a numbered list of what is there now.

A number of the list is only good for what it stood for. Apps use the rows of a list again, so
after a new message the same row can be another chat. `ScreenReader.find` compares the words
before each tap, looks for them elsewhere, and otherwise nothing is tapped and the AI gets the
new list. Scrolling goes by the direction an area really has, because tabs are often larger than
the list inside them.

The texts come from any app and can hold anything. `handset.py` shortens and repairs them,
because an answer that is refused as a whole looks to the AI like a phone that is gone.

| `mobile/app` | |
| --- | --- |
| `MainActivity` | The page, the QR code and Android's questions for permission |
| `AssistantService` | The orb and the small window, which shows the same page |
| `Bridge` | What the page can ask of the app, as `OpenFallApp` |
| `ControlService`, `ScreenReader` | Doing one action, reading the screen |
| `Speech`, `WakeWord` | The phone's speech recognition, and Vosk for "Hey OpenFall" |

**Turning it on.** Only the user can turn on an accessibility service. Android's page with
nothing but our switch (`ACCESSIBILITY_DETAILS_SETTINGS`) needs a permission that only the
system's own apps get. So `Bridge.openControl` opens the list of services and names our row in
the extra `:settings:fragment_args_key`. Android then scrolls to it and highlights it, and a
phone that does not know the extra ignores it. Samsung has a page of its own for installed
apps. Its address is not documented, so the list is next in line, and then the start of the
settings. An app cannot ask whether Android has restricted its switch, only how it was
installed (`Bridge.mayBeRestricted`). The guide with the steps is in `web/assistant.js`, so the
app and the small window share it.

`mobile/ios` offers the page the same `OpenFallApp`, without what Apple does not allow. An
iPhone app cannot open the saved page of an old address, so it reads the note of `relay.py`
itself.

**Credits.** These projects were studied for the assistant. The numbered list of the screen
follows Mobilerun and mobile-harness by droidrun (MIT). Mobilerun Portal and
judejulius/jarvis are under the GPL and krinry/Jarvis-android reserves all rights, so nothing
was copied from them. "Hey OpenFall" uses Vosk (Apache 2.0).

## Files in a chat

An attached file is copied to `files` in the data folder, and its place is added to the
message, so every AI can find it. The copy is deleted with its chat. `send_file` shows a file
in the chat without copying it. A phone saves it from an address that works for two minutes.

## Undo

`move_item` and `delete_item` write down where an item was and where it is now, in the table
`changes`. `undo_file_change` moves it back, for the AI and for the button. After a task the
chat shows what it changed. When the user pressed the button, the AI is told with the next
message, because it would look in the wrong place.

The system does not say where a deleted item is in the trash, except on a Mac. So `_in_trash`
looks for the note that Windows (`$I...`) and Linux (`.trashinfo`) keep for it.

## Claude Code as the engine

OpenFall starts the unmodified `claude` program in its documented print mode (`claude -p`),
with events as JSON lines. It turns off Claude Code's own tools and gives it one MCP server:
OpenFall's tools, on the local server. Only the search for tools stays on, so a request holds
the names of the tools and the descriptions of those that are used, not all of them. So every action goes through OpenFall's permissions and
shows up in the chat.

The address needs a token that is made for each task and passed as an environment variable,
so it is in no file or command line. Claude Code keeps the conversation as a session. If the
session is lost, or another engine answered in between, OpenFall sends what was missed.

Claude Code signs in by itself. Please keep it that way: code that reads, copies or
forwards its login will not be accepted.

## Other MCP servers

`connections.py` is a small client for servers that the user adds. One kind is a program that
gets a JSON message per line, the other an address that gets each message as an HTTP request.
Their tools join the same registry, so approval, the chat and every engine treat them like
OpenFall's own. Claude Code does not connect to them itself. Otherwise their tools would go
around OpenFall's permissions.

A server gets no tools or data of OpenFall: it cannot use the AI, list folders or question the
user. `servers.json` in the data folder has the command or address and the names of the
secrets. The values are in the password store. When a program stops, the next call starts it
again. A tool is named after its server, such as `github_create_issue`, and services other than
Claude Code get at most 128 tools, OpenFall's own first.

## Other engines

Every step sends the chat again, so its size decides the cost. `brain/context.py` therefore
shortens old tool results, sends only the latest screenshots, and replaces old messages with
a summary when a chat gets long. The saved chat does not change.

## Updates

`update.py` asks GitHub for the newest release and downloads the file for this kind of
installation. The Windows installer and the .deb package replace the app themselves. For the
others, the new version is started once with `finish-update`: it waits until the old one has
ended, takes its place and opens the app. If that fails, the old files come back.

## Starting with the computer

`autostart.py` adds OpenFall to the system's own list of startup programs, with the option
`--hidden`. The list is the only place where this choice is kept, because the user can also
change it outside OpenFall.

| Windows | macOS | Linux |
| --- | --- | --- |
| `Run` key of the user in the registry | Launch agent in `~/Library/LaunchAgents` | Desktop entry in `~/.config/autostart` |

An entry that starts another copy of OpenFall is shown as off. Windows and Linux desktops
mark an entry that the user turned off, and OpenFall respects that. macOS does not tell.

## The permanent address

`helper/` contains Tailscale as a library (tsnet), so nothing has to be installed. It signs in,
asks for what the account has to allow, gets a certificate and passes on what arrives through
Tailscale Funnel to the server of `remote.py`. It tells `tailscale.py` each step as a JSON line,
and `STEPS` has the text for it. It ends when its input closes, so it never outlives OpenFall.

While the user signs in, `RemoteLink.joining` holds the new connection and Cloudflare goes on.
`_set_address` changes over when the address was reached from the internet, and only then is the
choice saved in `Settings.tunnel`. An empty value means that the user was not asked yet.

Funnel stays switched on in Tailscale's settings after OpenFall ends. Otherwise the name would
disappear from the public DNS, and the address would not work for minutes after the next start.

## AI apps on the web

`apps.py` gives Claude, ChatGPT and Gemini each a private link, `/mcp/<secret>`, on the permanent
address. They have no other way to sign in that needs no server of ours. The answers come from
the same `mcp.py` as for `openfall mcp`, but each call goes through `Service.answer_app`: it
asks before risky tools whatever the settings say, and refuses while a task runs or after a stop.
`OwnTools` leaves out what belongs to OpenFall alone.

## Remembered devices

A phone gets a token when it scans the code, and `core/devices.py` keeps its fingerprint. With
Tailscale that is all, because the address stays. But every start gives Cloudflare's tunnel a
new address, and a browser keeps what it saves for one address
only. So three more parts bring a device back:

1. `web/worker.js` keeps a copy of the page on the phone. An old tab, bookmark or address in
   the Android app still opens it when nothing answers there any more.
2. `relay.py` leaves a note with the new address at ntfy.sh. Each device has its own topic
   and key, both derived from one secret in the password store.
3. The page reads the note, sends its token to the new address and gets a code that works
   once. It opens the new address with that code, so the token is in no address or history.

The link to the new address also carries the user's choices, such as `&speak=yes`, because the
new page starts without them. Both apps check the whole link before they open it
(`Choices.CODE` and `Page.isLink`).

A paired phone never sees the scan screen at first. The page (`expectComputer`) and the apps
(`MainActivity.open` and `Page.begin`) show that they are connecting, and offer to scan after 60
seconds without an answer. They go on trying behind it. At once it is only offered to a phone
that was never paired or was removed.

Old pages stay on phones for a long time. Keep the format of the note, `/api/move` and
`/api/pair` working for them.

## The small window

Hands-free shows `#flyout`, a small part of the page, above other apps:

- **Windows and macOS:** `window/windows.py` and `window/macos.py` shrink the app's own window
  and hide it from screenshots. They bring everything back afterwards.
- **In a browser:** `floatPage` in `web/app.js` moves `#flyout` into a window that the browser
  keeps above others (Document Picture-in-Picture). Browsers allow it only after a click, so
  not after "Hey OpenFall". A question then waits in the page, and the small window gets a
  button that leads there.

On Linux with X11, `window/x11.py` finds the browser's window by its title, and asks the window
manager to pin it, to bring it to the front, or to move the small one out of the way of a click.

## Languages

The code holds the English texts. Each other language is one file, `web/words-<code>.json`,
from the English text to the translated one. In the pages:

- `t('Text with {name}', {name})` gives a text of the page, and `loadInterface` translates what
  is written in the HTML when the page opens.
- `said(text)` translates a message that Python or the phone app wrote in English. A message
  with parts that change is found by its pattern, where the parts are called `{1}` and `{2}`.
  So write such a message as one whole sentence, not in pieces.
- Text that people or the AI wrote gets `dir="auto"`. The styles use `inline-start` and
  `inline-end` instead of left and right. The computer's screen on the phone never turns around.

`core/words.py` does the same for the few texts outside the pages, such as the tray menu. The
Android app keeps its own texts in `res/values-<code>/strings.xml`. What the AI and the MCP
tools read stays English.

To add a language, copy a `words-*.json` and a `strings.xml`, translate them, and add its name to
`INTERFACES` in `web/common.js`, and to `FROM_THE_RIGHT` if it is written that way.
`tests/test_words.py` reads the code and names every text that is missing or no longer used.

## Reading aloud

`web/common.js` reads replies aloud for both pages. Claude Code sends its text while it writes,
as `partial` events that hold everything written so far. `readAnswer` takes the sentences that
are complete and were not read yet, and `playSpeech` plays them one after another. While one
part is played, the next three are loaded, because the voice service can take seconds for a
sentence. The first sentences are parts of their own, and later short ones are joined. Code is
left out. The complete text at the end adds only what is missing. Other engines send no `partial` events, so the same code gets the whole
answer at once.

Stop, a new message and speaking call `stopSpeaking`. It ends the sound at once and ignores the
rest of that answer. The server also sends `silence` on a stop, so that the button works
for a reply that another device reads. A message that waited is read after the answer before it,
unless that one was stopped.

## "Hey OpenFall"

`core/wake.py` keeps the microphone open while nothing else happens, and gives the sound to
Vosk with a short list of phrases. This costs about 1.5% of one processor core and 130 MB of
memory. A first match is checked again with the last two seconds, where every word has to be
certain. With 190 recordings of artificial voices, it heard 40 of 47 calls and mistook 3 of 144
sentences that were chosen because they sound alike, such as "They opened four hotels".

`Service._wake_up` plays the short sound and tells the page, which knows the open chat and
starts the usual recording. On Windows the page first opens the small window, unless the user
is looking at the page already.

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

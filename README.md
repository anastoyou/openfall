<img src="openfall/web/icon.png" width="72" alt="">

# OpenFall

Tell your computer what to do, by typing or speaking, and it does it. OpenFall opens apps,
clicks, types, browses, handles files and changes settings on **Windows, macOS and Linux**.
You can also use it from your phone.

It is free and open source, and needs no setup: it uses the AI you already have, such as
Claude Code.

![An example chat: OpenFall moves three PDFs into a new folder and sends the newest one to the chat](site/app-light.png)

## Download

| System | File |
| --- | --- |
| Windows 10 and 11 | [Installer](https://github.com/anastoyou/openfall/releases/latest/download/OpenFall-windows-setup.exe) or [zip](https://github.com/anastoyou/openfall/releases/latest/download/OpenFall-windows.zip) |
| macOS 14 or newer | [Apple silicon](https://github.com/anastoyou/openfall/releases/latest/download/OpenFall-macos-apple-silicon.dmg) or [Intel](https://github.com/anastoyou/openfall/releases/latest/download/OpenFall-macos-intel.dmg) |
| Linux (x64, glibc 2.35 or newer) | [.deb](https://github.com/anastoyou/openfall/releases/latest/download/OpenFall-linux-amd64.deb) or [.tar.gz](https://github.com/anastoyou/openfall/releases/latest/download/OpenFall-linux-amd64.tar.gz) |
| Android 8 or newer | [APK](https://github.com/anastoyou/openfall/releases/latest/download/OpenFall-android.apk) |
| iPhone and iPad | No app needed: scan the QR code with the camera |

The files are not signed with a paid certificate, so your system warns you the first time:

- **Windows:** choose **More info**, then **Run anyway**.
- **macOS:** open the app once, then go to **System Settings > Privacy & Security** and
  choose **Open Anyway**. macOS also asks you to allow **Accessibility** and **Screen
  Recording**, which OpenFall needs to click, type and see the screen.
- **Android:** allow installing apps from your browser when it asks.

### Updates

OpenFall looks for a new version when it starts and every six hours, and tells you when there
is one. **Update now** downloads it, checks it and opens the app again. You can turn this off
or look yourself under **Settings > About**. Versions before 0.2.0 cannot do this, so replace
them by hand once. On a Mac, allow Accessibility and Screen Recording again after an update.

## The AI

OpenFall looks for an AI on your computer and uses the first one it finds:

1. **Claude Code**, if it is installed and signed in
2. An **API key** in the usual environment variables, or one you enter in Settings:
   Anthropic, OpenAI, Gemini or OpenRouter
3. **Ollama** with a model that can use tools, which runs on your computer
4. The **free AI**, if you connected it

If there is none, OpenFall offers to install Claude Code for you, or to **connect a free AI**.
For that you sign in to your own free OpenRouter account in the browser. It allows about 50
requests a day, each step of a task uses one, and a task pauses after 20 steps. Free AI
services may keep what you send and train on it.

OpenFall has no server in between. OpenFall starts the `claude` program that you installed, which signs in
by itself, so OpenFall never sees your login. Your plan's limits and Anthropic's terms apply.

## What it can do

- **Apps and windows:** open, arrange, click and type in any app, using the names of its
  buttons and fields when it can, and screenshots when it cannot
- **Browser:** open pages, read them and fill in forms, in a separate browser window
- **Files, commands and settings:** find, read, write and move files, run commands, change
  the volume, brightness and theme
- **Files in the chat:** attach files on the computer or the phone, or say "Send me the
  newest invoice" and save it on your phone
- **Voice:** speak instead of typing, in 39 languages, also hands-free
- **Later and repeatedly:** "Every morning at 8, open my mail", or "Tell me when the
  download is done"
- **Memory and skills:** it remembers what you ask it to, and follows
  [instructions you write once](docs/plugins.md#skills)
- **Plugins:** add a tool with [a few lines of Python](docs/plugins.md)

## Phone and remote access

Choose **Phone & remote** and scan the QR code with an iPhone or Android phone, or open the
link in a browser on another computer. You can chat, speak, see the screen and move the mouse,
from any network. Cloudflare's tunnel is included and needs no account.

You do not need an app for this: the web page works in the browser of any phone, tablet or
computer. OpenFall has to stay running on the computer you control.

A connected device can do everything you can do, so treat the code like a password. Each
code works once, and access ends when you quit OpenFall.

## You stay in control

- OpenFall **asks first** before anything risky, such as deleting, running a command, sending
  or buying. You can make it ask more often, or never.
- **Ctrl+Alt+Q** or the Stop button ends a task at once.
- While you move the mouse, it waits.
- It collects nothing. [Security and privacy](SECURITY.md) lists what goes to the AI, speech
  and tunnel services, and the risks that remain.

## Use the tools in Claude Code and other programs

OpenFall's 61 tools also work without its window, in any program that speaks MCP:

```
claude mcp add openfall -- openfall mcp
```

If `openfall` is not found, give the full path instead:

| Installed with | Program |
| --- | --- |
| Windows installer | `%LOCALAPPDATA%\Programs\OpenFall\openfall-cli.exe` |
| macOS | `/Applications/OpenFall.app/Contents/MacOS/openfall-cli` |
| Linux .deb | `/usr/bin/openfall` |

`openfall doctor` shows what works on your computer and what is missing.

## What works where

| | Windows | macOS | Linux X11 | Linux Wayland |
| --- | --- | --- | --- | --- |
| Chat, voice, files, commands, browser | ✓ | ✓ | ✓ | ✓ |
| Chat from a phone | ✓ | ✓ | ✓ | ✓ |
| Buttons and fields by name | ✓ | ✓ | most apps | most apps |
| Mouse, keyboard, windows, screen | ✓ | ✓ | ✓ | – |
| Pin the window above other apps | ✓ | ✓ | – | – |
| Hands-free in a small window above other apps | ✓ | – | – | – |

Wayland does not let one app control another. Choose an "Xorg" session at login if your
system offers one.

## Run it from source

```
git clone https://github.com/anastoyou/openfall
cd openfall
.\start.bat      # Windows
./start.sh       # macOS and Linux
```

The first start downloads Python and the packages, and needs no administrator rights. To
change the code, see [CONTRIBUTING.md](CONTRIBUTING.md) and
[how it works](docs/architecture.md).

## License

[MIT](LICENSE). OpenFall is an independent project, not affiliated with Anthropic or
Cloudflare. The downloads include the licences of the software they contain.

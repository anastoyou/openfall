# Security and privacy

OpenFall lets an AI model operate your computer. This page says what protects you, what
leaves your computer, and what can still go wrong.

## Report a problem

Please report a vulnerability privately with **Security > Report a vulnerability** on
GitHub, not in a public issue.

## Protections

- **Approval:** by default OpenFall asks before risky actions: deleting, overwriting,
  running commands, reading private files, power actions, and clicks on buttons such as
  Send, Buy or Delete. Settings can change this to every change, or to never.
- **Own window:** the tools refuse to click or type in OpenFall's window, so the assistant
  cannot approve its own requests.
- **Stop:** Ctrl+Alt+Q or the Stop button ends the task. An action that has already started
  may still finish. Settings says so if another app uses the shortcut.
- **Your mouse comes first:** while you move it, the assistant waits.
- **Local server:** the interface listens on 127.0.0.1 only and needs a random token that
  changes at every start.
- **Your AI login:** OpenFall starts your own `claude` program, which signs in by itself.
  OpenFall does not read, copy or send its login. API keys you enter are kept in the
  system's password store, not in a file.
- **Free AI:** you sign in on OpenRouter's own page. OpenFall receives a key for your account,
  keeps it in the password store, and uses only free models with it.
- **Files:** deleting moves items to the trash. Copying and moving never overwrite.
- **Updates:** nothing is installed until you choose **Update now**. The download has to
  match the checksum that GitHub lists for it. That protects you from a damaged or swapped
  file, but not if somebody takes over the project's GitHub account.
- **Downloads:** the tunnel program is compared with a fixed checksum. Every release lists
  checksums and has a signed record of the build: `gh attestation verify FILE --repo
  anastoyou/openfall`.

## Phone and remote access

It is off until you open **Phone & remote** for the first time. After that it starts with
OpenFall, until you turn it off in Settings.

- A connected device can do everything you can do on the computer, including approving
  risky actions. Treat the QR code and the link like a password.
- Each code works once and connects one device. Access ends when you quit OpenFall or choose
  **Disconnect all**.
- Settings, keys and saved facts cannot be reached from outside.
- The connection is encrypted, but it passes through Cloudflare, which could technically
  read it.

## What leaves your computer

| Data | Goes to |
| --- | --- |
| Messages, tool results, screenshots, saved facts | The AI service you use. With Ollama, nobody. With the free AI, OpenRouter and the service it picks, which may keep them and train on them |
| Voice recordings | Google's free web speech service, without an account |
| Replies read aloud | Microsoft's online voice service |
| Phone and remote access | Cloudflare, only while it is on |
| Looking for a new version | GitHub, which sees your IP address. Settings can turn it off |

OpenFall itself has no server and collects nothing. The two speech services are free but
unofficial, so they may change or stop. Chats and saved facts are stored unencrypted on
your computer, and include the text of files that were read:

| System | Folder |
| --- | --- |
| Windows | `%LOCALAPPDATA%\OpenFall` |
| macOS | `~/Library/Application Support/OpenFall` |
| Linux | `~/.local/share/openfall` |

## Remaining risks

- Files you attach are copied to OpenFall's folder until you delete the chat, and what the
  AI reads of them goes to the AI service. A connected phone can save files from this computer
  through the chat.
- Web pages and documents can contain text that is meant to trick an AI model. The model is
  told to ignore such instructions, but that is not a guarantee. Approval is what protects
  you, so think before you choose "never".
- The risk of a click is judged from the button's label. For clicks on a screenshot the
  model supplies that label, and it can be wrong. Choose "every change" for important work.
- An approved command has all of your permissions, and so do plugins. Do not run OpenFall
  as administrator or root.
- `openfall mcp` does not ask by itself. The program that uses it, such as Claude Code, asks
  you before it calls a tool.
- Hands-free keeps the microphone on. It can take speech from other people or a video for a
  command.
- Scheduled tasks can run while nobody is there. Risky steps then wait for your approval,
  unless you chose "never".

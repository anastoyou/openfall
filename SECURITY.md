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
  may still finish. Settings says so if another app uses the shortcut. Messages that wait
  for their turn stay there until you choose **Continue** or remove them.
- **Your mouse comes first:** while you move it, the assistant waits.
- **Local server:** the interface listens on 127.0.0.1 only and needs a random token that
  changes at every start.
- **Your AI login:** OpenFall starts your own `claude` program, which signs in by itself.
  OpenFall does not read, copy or send its login. API keys you enter are kept in the
  system's password store, not in a file.
- **Free AI:** you sign in on OpenRouter's own page. OpenFall receives a key for your account,
  keeps it in the password store, and uses only free models with it.
- **Files:** deleting moves items to the trash. Copying and moving never overwrite. **Undo**
  puts moved and deleted files back, and asks first where a move would. For this, OpenFall
  keeps the paths of the last 1000 changes with your chats, until you delete the chat.
- **Updates:** nothing is installed until you choose **Update now**. The download has to
  match the checksum that GitHub lists for it. That protects you from a damaged or swapped
  file, but not if somebody takes over the project's GitHub account.
- **Start with the computer:** off until you turn it on. It adds one entry to your own
  account's list of startup programs, and needs no administrator rights. Turning it off
  removes the entry.
- **"Hey OpenFall":** off until you turn it on. Then the microphone stays on while OpenFall
  runs, except during a task. The sound is recognised on this computer, is not saved and goes
  nowhere. Only what you say after the short sound goes to the speech service. Similar words
  can start it by mistake. Without speech, it stops listening after 8 seconds.
- **Other MCP servers:** none until you add one, which only works on the computer itself.
  Their keys are in the system's password store. OpenFall asks before each of their tools.
  The exception is a tool that its server marks as only reading: that one asks when you chose
  "every change". An address outside your home has to be encrypted, and redirects are refused.
- **Downloads:** the tunnel program and the speech model are each compared with a fixed
  checksum. Every release lists checksums and has a signed record of the build:
  `gh attestation verify FILE --repo anastoyou/openfall`.

## Phone and remote access

It is off until you open **Phone & remote** for the first time. After that it starts with
OpenFall, until you turn it off in Settings. If OpenFall starts with the computer, so does
remote access, and the devices in your list can connect.

- A connected device can do everything you can do on the computer, including approving
  risky actions. Treat the QR code and the link like a password.
- Each code works once and connects one device. OpenFall remembers it until you remove it,
  also after a restart.
- **Phone & remote** and Settings list all devices, with the time each one last connected.
  **Remove** ends a device's connection at once, and its access and unused codes stop working
  for good. A task that it has started stops, and its messages that wait are removed.
- The computer keeps a name, two dates and a fingerprint of each device's token, in a file
  that lets nobody in. The token itself is only on the device. Whoever can use the unlocked
  device can use your computer, so lock your phone.
- With Cloudflare, the connection has a new address after every restart. To tell your devices
  the address, also when you change to Tailscale, OpenFall leaves a note for each at ntfy.sh, a
  free public service. The note is encrypted and signed with a
  key that only your computer and that device have. The computer's part of it is in the
  system's password store. Without one, devices have to scan again after a restart.
- Settings, keys and saved facts cannot be reached from outside.
- A Cloudflare connection is encrypted, but Cloudflare could technically read it. With
  Tailscale the encryption ends on this computer, and Tailscale only passes it on.

### With Tailscale

- It is off until you connect your own account, on Tailscale's own page. OpenFall never sees
  your login. It opens no other site for this than `tailscale.com`.
- The address is permanent and public. It has your network's name in it and is listed in the
  public record of certificates, so strangers can find it. Without a code, a remembered device
  or a private link they get nothing but the empty page.
- The keys of this computer are in the folder `tailscale` of OpenFall's data, in a file and not
  in the password store. Whoever copies them can pretend to be this computer in your network.
- **Disconnect** in Settings goes back to Cloudflare and keeps the sign-in for later. To end it
  completely, also remove the device `openfall` on Tailscale's
  [Machines page](https://console.tailscale.com/admin/machines).

### AI apps on the web

- Claude, ChatGPT and Gemini get nothing until you connect them. Each has its own private link,
  and OpenFall keeps only its fingerprint. **Whoever has the link can use the tools**, so do not
  share it. The app's provider stores it with your account.
- Deleting, commands, private files and the other risky actions wait for your approval on the
  computer or a connected phone, also when you chose "never". The question names the app.
- Without a question, these apps can look at the screen, list and read ordinary files, open
  apps and pages, click and type. What they see goes to their provider. Choose "every change"
  to approve more, though looking and reading never ask.
- They cannot reach your chats, saved facts, skills, schedule, settings or the tools of other
  MCP servers.
- **Disconnect** ends a link at once. **Stop** refuses these apps for a minute.

## The assistant on the phone

Everything here is off in the Android app until you turn it on.

- **Control this phone** uses Android's accessibility service, which can read the screen and
  touch it. OpenFall uses it only while a task that you started for **This phone** is running.
  What is on the screen then goes to your computer and to the AI service.
- Such a task has only the tools for the phone, and none for the computer. Only the phone that
  started it is operated, and nothing can start one from the computer.
- Your approval is needed before a tap on buttons such as Send, Call, Buy or Delete, and
  before Enter outside a search. "Never ask" in the settings of the computer does not count
  for the phone. The question names the button, the app and the text.
- The AI does not see or touch **private apps**, password fields or OpenFall itself. You can
  also turn off **Pictures of the screen**.
- **Stop** on the orb or in the notification works on the phone itself, even when the
  computer does not answer. A locked phone is never used.
- **"Hey OpenFall"** is recognised on the phone. The sound is not saved and goes nowhere, but
  Android shows that the microphone is on. The speech model is compared with a fixed checksum.
- The iPhone app keeps the access to your computer in the iPhone's keychain, so Siri can
  use it while the phone is locked. Turn off Siri on the lock screen if others can reach your
  phone.

## What leaves your computer

| Data | Goes to |
| --- | --- |
| Messages, tool results, screenshots, saved facts | The AI service you use. With Ollama, nobody. With the free AI, OpenRouter and the service it picks, which may keep them and train on them |
| Voice recordings | Google's free web speech service, without an account |
| What you say in the apps for Android and iPhone | The speech service of the phone, usually Google's or Apple's |
| The screen of the phone, during a task for it | Your computer through Cloudflare or Tailscale, then the AI service |
| The speech model for "Hey OpenFall" | Downloaded once from alphacephei.com, which sees your IP address. The sound stays here |
| Replies read aloud | Microsoft's online voice service |
| Phone and remote access | Cloudflare or Tailscale, only while it is on. Tailscale knows your account, this computer's name there and its IP addresses |
| The permanent address | Let's Encrypt, which makes its certificate, and the public list of certificates |
| What an AI app on the web asks for | That app: Anthropic, OpenAI or Google |
| The encrypted address for remembered devices | ntfy.sh, only while remote access is on. It sees the IP addresses of your computer and devices, and keeps a note for 12 hours |
| What the AI gives to a tool of an MCP server that you added | That server, and whoever runs it |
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
- An MCP server that runs as a program has all of your permissions, whether or not its tools
  are used, and can lie about what a tool does. Its descriptions and answers go to the AI and
  can try to trick it. Add only servers you trust.
- An approved command has all of your permissions, and so do plugins. Do not run OpenFall
  as administrator or root.
- `openfall mcp` does not ask by itself. The program that uses it, such as Claude Code, asks
  you before it calls a tool.
- Text on the phone's screen, such as a message from a stranger, can try to trick the AI in the
  same way as a web page. The risk of a tap is judged from its label there too, and an app can
  label its buttons badly.
- Hands-free keeps the microphone on. It can take speech from other people or a video for a
  command.
- Scheduled tasks can run while nobody is there. Risky steps then wait for your approval,
  unless you chose "never".

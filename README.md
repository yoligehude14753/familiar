<div align="center">

<img src="web/public/mili/icon.png" width="84" alt="mili, Familiar’s yellow chick" />

# Familiar

**A personal agent that picks up where you left off and follows through.**

**English** · [简体中文](README.zh-CN.md)

<p>
  <a href="https://github.com/yoligehude14753/familiar/releases/tag/v0.6.2"><img src="https://img.shields.io/badge/Release-v0.6.2-FFC857?labelColor=493629" alt="Release v0.6.2" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL--3.0-487568?labelColor=493629" alt="License: GPL-3.0" /></a>
  <img src="https://img.shields.io/badge/macOS%20%C2%B7%20Windows%20%C2%B7%20Android-695443" alt="macOS · Windows · Android" />
</p>

<h3>
  <a href="https://github.com/yoligehude14753/familiar/releases/tag/v0.6.2">Download for macOS / Windows / Android →</a>
  &nbsp; · &nbsp;
  <a href="#why-familiar">Explore features ↓</a>
</h3>

Familiar turns your own computer into a **local-first personal Agent Computer**.<br />
Start with a chat, leave a task running, and review the finished draft on your phone.<br />
Open source, with desktop apps for macOS and Windows and a native Android app.

<img src="docs/readme/hero.webp" width="100%" alt="In Familiar’s illustrated world, mili stands beside a sunlit desktop with interview notes and a question about what to try first." />

<sub>Meet <strong>mili</strong>, the little chick in the white eggshell. These illustrations tell a few stories from mili’s desk.</sub>

</div>

<table>
  <tr>
    <td width="25%" align="center" valign="top">
      <strong>Local first</strong><br />
      <sub>Keep your chats, memory and files on a computer you control.</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>One memory</strong><br />
      <sub>Switch assistants or devices without retelling the whole story.</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>Follow-through</strong><br />
      <sub>Get a draft to review when something changes.</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>Your call</strong><br />
      <sub>Choose the model, the tools and when to ask for approval.</sub>
    </td>
  </tr>
</table>

## Why Familiar?

<table>
  <tr>
    <td width="43%" valign="middle">
      <h3>Pick up where you left off</h3>
      <p><em>“Do these four interviews tell us what all our users need?”</em></p>
      <p>Even if you worked through the notes with different assistants, Familiar can draw on the local conversations you let it read. Here, it spots a gap: all four people work in technical roles.</p>
      <p><strong>Try asking:</strong> “Who should we talk to next?”</p>
    </td>
    <td width="57%" valign="middle">
      <img src="docs/readme/desk-cards.webp" width="100%" alt="mili checks a note listing two developers, an IT specialist and a field application engineer against the researcher’s question." />
    </td>
  </tr>
  <tr>
    <td valign="middle">
      <h3>Take the conversation with you</h3>
      <p>Ask for a copy of a spreadsheet without the cost column. On your way out, ask from your phone: <em>“Did you leave the original alone?”</em></p>
      <p>Both devices connect to the same Core, directly or through a relay. You can turn off access to individual sources whenever you like.</p>
    </td>
    <td valign="middle">
      <img src="docs/readme/same-memory.webp" width="100%" alt="Desktop switches let you choose which assistant histories to read. On the phone, mili confirms the original spreadsheet is untouched." />
    </td>
  </tr>
  <tr>
    <td valign="middle">
      <h3>Have the next step ready</h3>
      <p>Opt in to proactive messages and Familiar can flag a change of plans. If the equipment for a site visit changes, it can prepare a fresh checklist and offer to draft a confirmation.</p>
      <p>Keep it as a draft, or require approval before sending and review the message first.</p>
    </td>
    <td valign="middle">
      <img src="docs/readme/proactive.webp" width="100%" alt="mili has the paperwork checklist ready and asks whether to turn it into a single confirmation message." />
    </td>
  </tr>
  <tr>
    <td valign="middle">
      <h3>Your computer, your models</h3>
      <p>Run Core on your everyday computer or a machine you keep on. While you step away, it can keep checking references or preparing a revised draft.</p>
      <p>Choose a local model or a remote API. Running Core at home doesn’t automatically run the model there.</p>
    </td>
    <td valign="middle">
      <img src="docs/readme/local-compute.webp" width="100%" alt="An illustrated desktop tower keeps working through interview revisions, reference checks and a project copy beside a stack of books." />
    </td>
  </tr>
</table>

**Which assistants can Familiar read from?** Claude Code, Codex, DSH (DeepSeek Harness), Cursor, Qoder, WorkBuddy, Gemini CLI and [more](core/src/pam/agent_ingest/sources.py).
Choose which local histories to share. Familiar reads the records available on your machine, not your entire account history.

### A little more room to work

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>Keep a goal in sight</strong>
      <p>Group related tasks under one goal. Open a side chat to explore a question without losing your place in the main conversation.</p>
    </td>
    <td width="50%" valign="top">
      <strong>Wake up to a briefing</strong>
      <p>Schedule a weekday check on projects you follow. Read the highlights in your feed, open the sources or ask about one change.</p>
    </td>
  </tr>
  <tr>
    <td valign="top">
      <strong>See how the work got done</strong>
      <p>Let Familiar use files, a browser or a connected device within the limits you set. Review the task history and preview the files it made.</p>
    </td>
    <td valign="top">
      <strong>Make mili yours</strong>
      <p>Give your assistant a name and a way of speaking. Pick an outfit from mili’s eggshell wardrobe or let mili dress for the day.</p>
    </td>
  </tr>
</table>

## Download Familiar

**[Get Familiar v0.6.2 →](https://github.com/yoligehude14753/familiar/releases/tag/v0.6.2)** &nbsp; · &nbsp; [SHA256SUMS-v0.6.2.txt](https://github.com/yoligehude14753/familiar/releases/download/v0.6.2/SHA256SUMS-v0.6.2.txt)

| Platform | Edition | Download |
| :--- | :--- | :--- |
| macOS · Apple Silicon | Chinese · signed app | [Familiar-zh-v0.6.2.app.zip](https://github.com/yoligehude14753/familiar/releases/download/v0.6.2/Familiar-zh-v0.6.2.app.zip) |
| Windows x64 | English · seed installer | [Familiar-windows-en-v0.6.2.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.2/Familiar-windows-en-v0.6.2.exe) |
| Windows x64 | Chinese · seed installer | [Familiar-windows-zh-v0.6.2.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.2/Familiar-windows-zh-v0.6.2.exe) |
| Android 10+ | Global · release APK | [Familiar-android-global-v0.6.2.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.2/Familiar-android-global-v0.6.2.apk) |
| Android 10+ | CN · release APK | [Familiar-android-cn-v0.6.2.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.2/Familiar-android-cn-v0.6.2.apk) |

Compare your download’s SHA-256 checksum with the entry for that filename before installing. If they differ, stop.

- **macOS:** Unzip the app and drag it to Applications. It’s Developer ID signed but not notarized by Apple, so macOS may block it from opening.
- **Windows:** Both seed installers include the Core runtime for first-time setup. They’re unsigned, so SmartScreen may show a warning.
- **Android:** Pick one channel and use it for updates. CN and Global have different app IDs.

### Your first handoff

1. **On your computer**, start Core or connect to one you already host. Choose a model source.
2. **In chat**, try a task with a clear finish line:

   > Turn these interview notes into three questions for the next round. Save them in a new file and leave my notes alone.

3. **On Android**, scan the pairing QR code to connect to the same Core. Open the conversation and ask why it picked those questions.

## Run from source

To try Familiar in a browser, you only need Core and the web interface.
Install **Python 3.12+**, **uv**, **Node.js** and **npm** first.

### 1. Build the English interface

```bash
git clone https://github.com/yoligehude14753/familiar.git
cd familiar/web
npm ci
npm run build:en
```

### 2. Start Core on localhost

Continue in the same terminal:

```bash
cd ../core
uv sync
uv run pam init
uv run pam owner set-passphrase
uv run pam serve --host 127.0.0.1 --port 18810 --web-dir web/dist-en
```

Open <http://127.0.0.1:18810>, sign in with the passphrase you just set and configure a model source.
Core resolves `--web-dir` from the repository root. This example accepts connections only from your computer.

For development, see the [Core guide](core/README.md), [web scripts](web/package.json) and [project docs](docs/).

## How it works

Core is the part of Familiar that remembers the conversation, runs tasks and calls tools.
Your apps give you different ways to reach it.

```text
macOS · Windows · Web · Android
              │
       direct or relay
              │
          Your Core
              ├── Memory, chats, tasks and files
              ├── Models on your machine or via API
              └── Tools subject to your permissions
```

You can close a client while a background task runs. Keep Core awake and any tools or devices the task needs available.

| Repository | What’s inside |
| :--- | :--- |
| [core/](core/) | Python agent, gateway, scheduler, memory and tools |
| [web/](web/) | React and Vite interface for browsers and desktop apps |
| [macos/](macos/) · [windows/](windows/) | SwiftUI and Electron desktop shells |
| [android/](android/) | Native Kotlin and Compose client |
| [proto/](proto/CONTRACT.md) | Protocol shared by Core and its clients |

## Privacy and safety

- **Know where your data lives.** By default, Core stores its data in `~/.pam` on the host running it. If you connect to another machine, that’s where your history lives.
- **Choose what leaves the host.** A remote model provider may receive conversation excerpts and file contents as context. Check your provider, relay and remote tool settings before using sensitive material.
- **Give each task only the access it needs.** Limit sources and folders. Allow, deny or require approval for tool actions. Check recipients and file paths before approving changes.
- **Review the result.** Models can make mistakes. Check important claims against the originals and keep backups of files you care about.

## Contributing

Found a bug or have an idea? [Open an issue](https://github.com/yoligehude14753/familiar/issues) or send a pull request.
For bigger changes, please start with an issue so we can talk through the design together.

Include your platform, version, steps to reproduce and any relevant test results.
Use examples with made-up data. Never post secrets, private conversations or real logs.

[Changelog](CHANGELOG.md) · [Architecture and features](ARCHITECTURE_FEATURE_LEDGER.md) · [Design system](DESIGN_SYSTEM.md)

## License

Familiar is open source under the [GNU GPL-3.0](LICENSE).
See [third-party notices](THIRD_PARTY_NOTICES.md) for the licenses and credits of included components and artwork.

---

<p align="center">
  <strong>Leave a little work on mili’s desk.</strong><br />
  <a href="https://github.com/yoligehude14753/familiar">Familiar on GitHub</a> &nbsp; · &nbsp; <a href="#download-familiar">Download ↑</a>
</p>

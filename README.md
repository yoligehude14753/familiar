<div align="center">

<img src="web/public/mili/icon.png" width="84" alt="mili, Familiar's yellow chick in a white eggshell" />

# Familiar

**An AI assistant that remembers your projects**

**English** · [简体中文](README.zh-CN.md)

<p>
  <a href="https://github.com/yoligehude14753/familiar/releases/tag/v0.6.3"><img src="https://img.shields.io/badge/Release-v0.6.3-FFC857?labelColor=493629" alt="Release v0.6.3" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL--3.0-487568?labelColor=493629" alt="License: GPL-3.0" /></a>
  <img src="https://img.shields.io/badge/Platforms-macOS%20%C2%B7%20Windows%20%C2%B7%20Linux%20%C2%B7%20Android%20%C2%B7%20Web-695443" alt="Platforms: macOS, Windows, Linux, Android, Web" />
  <a href="https://familiar.yoliyoli.uk"><img src="https://img.shields.io/badge/Website-familiar.yoliyoli.uk-A54C0B?labelColor=493629" alt="Website: familiar.yoliyoli.uk" /></a>
</p>

<a href="#why-familiar">Why Familiar</a> · <a href="#core-capabilities">Core capabilities</a> · <a href="#architecture">Architecture</a> · <a href="#download-quick-start">Download &amp; quick start</a> · <a href="#run-from-source">Run from source</a> · <a href="#privacy-security">Privacy &amp; security</a> · <a href="#faq">FAQ</a> · <a href="#contributing-docs-license">Contributing</a>

<img src="docs/readme/hero-en.webp" width="100%" alt="Familiar remembers where you left off, with three ready files and mili standing beside them" />

</div>

Familiar runs on your own computer and turns it into a local-first **Agent Computer**: it brings chats from different AI assistants together by project, picks up unfinished work, and lets you check progress from your phone. Core is Python; the clients are native macOS (SwiftUI), Windows (Electron), Android (Compose), and Web (React + Vite). Everything is open source under GPL-3.0.

<a id="why-familiar"></a>

## Why Familiar

<table>
  <tr>
    <td width="25%" align="center" valign="top">
      <strong>Local-first Agent Computer</strong><br /><br />
      <sub>Core runs on your Mac, Windows PC, Linux host, or a server you keep. Chats, memory, tasks, files, and model keys live in the data directory you choose.</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>Unified project memory across agents</strong><br /><br />
      <sub>Read-only ingest from 20 local AI tools, grouped by project. Turn sources off per tool and per computer, or delete what was already read.</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>Optional proactive help, explicit approvals</strong><br /><br />
      <sub>Travel reminders, restock nudges, update briefs, and finished deliverables. Pause or turn off proactive messages; outbound actions wait for your approval.</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>Across devices, direct or encrypted</strong><br /><br />
      <sub>Connect over LAN or Tailscale; fall back to a Noise end-to-end encrypted relay when you are away. One Core serves every device.</sub>
    </td>
  </tr>
</table>

<a id="core-capabilities"></a>

## Core capabilities

### Memory

<a id="memory"></a>

Familiar reads the local session files that AI coding and chat tools leave on your computer. It leaves the original files untouched, links conversations that belong to the same project, and keeps the working state: what was finished, where work stopped, and what comes next. When you switch agents, the next session can start from that context without replaying the whole story.

Familiar supports read-only ingest across **20 local AI tools** including **Claude Code, Codex, Cursor, Antigravity, DSH, Gemini CLI, OpenCode, WorkBuddy, Kimi Code, and Cline** (defined in [`core/src/pam/agent_ingest/sources.py`](core/src/pam/agent_ingest/sources.py); Cursor's JSONL transcripts and IDE chat database share one switch).

<details>
<summary>View all 20 supported local AI tools and paths</summary>

| AI tool | Local records read (read-only) | Notes |
| :--- | :--- | :--- |
| Claude Code | `~/.claude/projects/**/*.jsonl` | `CLAUDE_CONFIG_DIR` overrides the root |
| Codex | `~/.codex/sessions/`, `~/.codex/archived_sessions/` | `.jsonl` and `.jsonl.zst`, `rollout-` prefix; `CODEX_HOME` supported |
| Cursor | `~/.cursor/projects/**/agent-transcripts/**/*.jsonl` and the IDE chat store `state.vscdb` | SQLite store under `Library/Application Support/Cursor/...` on macOS, `~/.config/Cursor/...` on Linux, `%APPDATA%\Cursor\...` on Windows |
| Gemini CLI | `~/.gemini/tmp/**/chats/session-*.json` | JSON |
| Antigravity | `~/.gemini/antigravity-cli/brain/**/transcript.jsonl`, `~/.gemini/antigravity/brain/**/transcript.jsonl` | JSONL |
| DSH | `~/.dsh/sessions/**/session*.jsonl.zstd` | DeepSeek Harness; `DSH_HOME` supported |
| GitHub Copilot CLI | `~/.copilot/session-state/**/*.jsonl` | `COPILOT_HOME` supported |
| OpenCode | `~/.local/share/opencode/opencode.db` (XDG) | SQLite; Windows `%LOCALAPPDATA%\opencode\opencode.db` |
| Muse CLI | `~/.local/share/muse/sessions/**/session.jsonl` | `MUSE_SESSIONS_DIR` supported |
| Grok CLI | `~/.grok/sessions/**/chat_history.jsonl` | `GROK_HOME` supported |
| Hermes | `~/.hermes/sessions/session_*.json` | JSON |
| Kimi Code | `~/.kimi-code/sessions/**/wire.jsonl`, `~/.kimi/sessions/**/wire.jsonl` | `KIMI_CODE_HOME` supported |
| Qoder | `~/.qoder/projects/**/*.jsonl` | JSONL |
| WorkBuddy | `~/.workbuddy-ai/projects/**/*.jsonl`, `~/.workbuddy/projects/**/*.jsonl` | Skips `sessions`, `traces`, `workspace`, `audit-log` subfolders |
| CodeBuddy | `~/.codebuddy/projects/**/*.jsonl` | JSONL |
| Devin CLI | `~/.local/share/devin/cli/sessions.db` (XDG), Windows `%APPDATA%\devin\cli\sessions.db` | SQLite; `DEVIN_HOME` supported |
| Factory Droid | `~/.factory/sessions/`, `~/.factory/projects/` | JSONL |
| Cline | `~/.cline/data/sessions/**/*.messages.json` | JSON; `CLINE_SESSION_DATA_DIR` supported |
| OpenClaw | `~/.openclaw/agents/**/sessions/**/*.jsonl`, `~/.clawdbot/agents/**/sessions/**/*.jsonl` | `OPENCLAW_STATE_DIR` supported |
| Pi | `~/.pi/agent/sessions/**/*.jsonl`, `~/.omp/agent/sessions/**/*.jsonl` | `PI_CODING_AGENT_DIR` supported |

</details>

- **Read-only by default.** Familiar reads records saved locally; it does not modify the originals and does not fetch conversations that exist only in a provider's cloud account. Session-end hooks in Claude Code, Codex, and Cursor are not installed unless you explicitly turn them on. Read-only scanning is on by default.
- **Per-tool and per-device control.** In **Settings › Data sources**, each tool has a read switch and its own progress row. When a tool is found on several computers, every computer gets its own row with an independent switch and progress. Turning a switch off stops new reads; deleting a source removes what was already read and the memories derived only from it.
- **Multiple computers, one memory.** When Core runs on the same Mac or Windows machine, it reads local files directly. When Core runs elsewhere (for example on a Linux server), Mac and Windows clients send only the new parts of local session files to Core, which parses and aggregates them under the same project. Cursor's JSONL transcripts and IDE database share one logical switch so one entry point cannot bypass the other.

### Proactive help

Familiar can speak first when there is something worth telling you. Examples from the current product:

- **Travel and schedule reminders** — it watches upcoming calendar items and proposes a concrete next step, such as moving a flight when a dinner lands on the same day. It asks before booking, changing, or sending anything.
- **Recurring restock and follow-ups** — purchase intervals, orders, and promised follow-ups become nudges at the right time. It checks the facts first, and "not now" or "don't remind me again" is recorded.
- **Project and tool updates** — scheduled briefs and the Feed watch the projects, tools, and topics you follow, with sources attached. You can open a brief in chat and ask how a change affects your current version.
- **Finished deliverables** — meeting notes, an interview brief, a client copy of a spreadsheet, or a short video can be prepared in the background and delivered as a ready file. Work happens in a copy or a new file; merging it back into your original project is your decision.

Proactive messages are off/on, paused, or tuned in **Settings › Proactive messages**: volume (few / normal / many, with overflow held rather than dropped), quiet hours, source switches, category controls, and a list of things you said not to remind you about. A thumbs-down cools that category. Paid API keys and friends' shared compute are not used for background work unless you explicitly enable that option. External actions — sending a message, calling, paying, placing an order, removing a device, installing an engine, or running a dangerous command — still go through the approval flow before they execute.

### Across devices and compute

<img src="docs/readme/devices-en.webp" width="100%" alt="Step away. Stay in the loop: mili stands on a host computer while a desktop, laptop, and phone show the same three finished files" />

**One Agent Computer, many screens.** Core is the long-running service that owns sessions, memory, scheduled tasks, approvals, and files. Clients connect to it from anywhere:

- **LAN / Tailscale direct** — devices on the same network talk to Core directly.
- **Noise end-to-end encrypted relay** — when you are away and have no public entry, a relay carries Noise ciphertext. The relay does not see plaintext, tokens, or files; clients pin Core's public key. See [`relay/`](relay/) and [`docs/self-host-relay.md`](docs/self-host-relay.md) if you want to run your own.

**Choose where the model runs.** Running Core and running the model are separate decisions:

- **Local models** — Familiar discovers Ollama, LM Studio, vLLM, llama.cpp, SGLang, and similar OpenAI-compatible engines on this machine or the LAN. On supported hardware it can install an engine for you; if you already run Ollama or LM Studio, connect it in **Settings › Models**.
- **Your own API keys** — add OpenAI, Anthropic, DeepSeek, OpenRouter, or any compatible endpoint. Add several sources in priority order with automatic fallback. Custom sources can use **Fetch from upstream** to read `<base_url>/models` and pick from the provider's live model list. Keys are sealed locally and masked in logs and exports.
- **Shared compute** — generate a compute link and send it to a friend. One link works for one device; you can set daily and total quotas, expiry (30 days or long-lived), member limits, and concurrency, and revoke a link or a member at any time. The recipient does not join your Familiar and cannot read your chats, memory, or files; requests go through the shared channel to your machine, so your server can see the request content. Background work uses shared compute only if you turn that on.
- **Annual Report** — ask for **usage** to see the year's tokens, estimated cost, and coverage across tools, or generate a self-contained five-screen portrait HTML report ("Year in Review") from Familiar's own records and the other AI tools you allowed. It respects source switches, blocked folders, forgotten topics, and sensitive memories; unknown models show token counts without a made-up price. You can share a read-only link and revoke it later.

<a id="architecture"></a>

## Architecture

Core is a single-writer Python service per data directory (`core.lock`). It keeps state in SQLite plus a git-backed workspace, broadcasts an ordered event stream for reconnect, and rotates models through a router. Clients do not call model providers directly; they talk to Core over HTTP/WebSocket or the encrypted `/v1/noise` channel.

```mermaid
flowchart TB
  subgraph clients["Clients"]
    mac["macOS · SwiftUI"]
    win["Windows · Electron"]
    android["Android · Compose"]
    web["Web · React SPA"]
  end

  subgraph transport["Transport"]
    direct["LAN / Tailscale direct"]
    relay["Noise E2E relay"]
  end

  subgraph core["pam-core · Python"]
    gateway["Gateway · HTTP / WebSocket / Noise"]
    memory["Memory · SQLite · Workspace"]
    ingest["Agent Ingest · read-only"]
    scheduler["Scheduler · Tasks · Proactive"]
    approval["Tool Approval · Permissions"]
    router["Model Router"]
  end

  subgraph upstream["Models and tools"]
    local["Local Ollama / LM Studio"]
    byo["BYO API providers"]
    shared["Shared compute"]
    tools["Device tools · files · browser"]
  end

  mac --> direct
  win --> direct
  android --> direct
  web --> direct
  mac --> relay
  win --> relay
  android --> relay
  web --> relay
  direct <--> gateway
  relay <--> gateway
  gateway <--> memory
  gateway <--> ingest
  gateway <--> scheduler
  gateway <--> approval
  gateway <--> router
  router --> local
  router --> byo
  router --> shared
  approval --> tools
  tools -.->|node commands| mac
  tools -.->|node commands| android
```

### Monorepo layout

| Path | What is inside |
| :--- | :--- |
| [`core/`](core/) | Python Agent Core: HTTP/WebSocket gateway, Agent loop, tools, memory, ingestion, scheduler, approvals, model routing, annual report. Development guide: [`core/README.md`](core/README.md). |
| [`web/`](web/) | React 19 + Vite 8 SPA used by browsers and the desktop shells. `npm run build:zh` writes `web/dist`, `npm run build:en` writes `web/dist-en`. |
| [`macos/`](macos/) | SwiftUI macOS app, local Core installer and launchd service, Noise client, computer tools, dictation. |
| [`windows/`](windows/) | Electron Windows app, local Core keeper, NSIS installer, Linux `.deb` / AppImage build scripts. |
| [`android/`](android/) | Kotlin + Compose Android app, device node tools, phone automation, accessibility service, background helper. |
| [`cli/`](cli/) | `@yoliyoli/familiar` Node CLI for install, uninstall, and owner recovery commands. See [`cli/README.md`](cli/README.md). |
| [`relay/`](relay/) | Cloudflare Worker + Durable Object Noise relay and the shared-compute relay. |
| [`proto/`](proto/) | Client ↔ Core protocol contract, shared JSON vectors, and generated tables. See [`proto/CONTRACT.md`](proto/CONTRACT.md). |
| [`ops/`](ops/) | Deployment, release, backup, CI ratchets, monitoring, and migration scripts. |
| [`docs/`](docs/) | Feature index, design documents, user manual, and architecture records. Start at [`docs/features/README.md`](docs/features/README.md). |

<a id="download-quick-start"></a>

## Download and quick start

### Platform support and downloads (v0.6.3)

**[GitHub Releases · v0.6.3](https://github.com/yoligehude14753/familiar/releases/tag/v0.6.3)** · **[SHA256SUMS-v0.6.3.txt](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/SHA256SUMS-v0.6.3.txt)** · **[Official download page](https://familiar.yoliyoli.uk/download)**

| Platform | Requirements | Download / how to run |
| :--- | :--- | :--- |
| macOS · Apple Silicon | macOS 14 or later, arm64 (no Intel build) | [Familiar-zh-v0.6.3.app.zip](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-zh-v0.6.3.app.zip) — Chinese build, Developer ID signed but not notarized. English builds are published on the official download page and can be built from source. |
| Windows x64 | Windows 10 or 11, x64 | Chinese: [Familiar-windows-zh-v0.6.3.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-windows-zh-v0.6.3.exe) · English: [Familiar-windows-en-v0.6.3.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-windows-en-v0.6.3.exe). Seed installers, unsigned. |
| Linux x64 | x64 Linux host, `curl` and `python3`, 1 GB+ RAM, 5 GB+ free disk, systemd optional | The v0.6.3 GitHub release does not attach `.deb` / `.AppImage`. Run Familiar as an always-on host with the server installer under [Path B](#download-quick-start) (add `-- --no-systemd` if needed), or run Core from source below. |
| Android 10+ | Android 10 or later, ARM64 | CN: [Familiar-android-cn-v0.6.3.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-android-cn-v0.6.3.apk) · Global: [Familiar-android-global-v0.6.3.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-android-global-v0.6.3.apk). Pick one channel; CN and Global use different app IDs. |
| iPhone | iOS Safari (web client) | No native app. Open your Familiar URL in Safari to chat. It cannot read notifications from other apps and does not receive system push. |
| Web | A modern browser | Served by Core at `http://<host>:18810` using the `web/dist` (zh) or `web/dist-en` (en) build. |

<details>
<summary>Verify downloads with SHA256SUMS-v0.6.3.txt</summary>

Download [SHA256SUMS-v0.6.3.txt](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/SHA256SUMS-v0.6.3.txt) from the release page, compute the hash of your local installer, and compare every character before installing:

macOS / Linux:

```bash
shasum -a 256 Familiar-zh-v0.6.3.app.zip
# or: sha256sum Familiar-zh-v0.6.3.app.zip
```

Windows PowerShell:

```powershell
Get-FileHash .\Familiar-windows-zh-v0.6.3.exe -Algorithm SHA256
```

</details>

Install notes:

- **macOS**: unzip, drag Familiar to Applications, and open it. The app is Developer ID signed but not notarized; on macOS 15 use System Settings › Privacy & Security › Open Anyway, or Control-click › Open on macOS 14.
- **Windows**: run the installer. It is unsigned, so SmartScreen may warn; verify the file hash and source before choosing More info › Run anyway.
- **Android**: allow installs from the browser/file manager if prompted. Keep one channel installed; CN and Global cannot upgrade each other.

### Path A: make your desktop the Agent Computer

1. Install Familiar for macOS or Windows from the table above and open it.
2. On the first screen, choose **Make this computer my Agent Computer**. Familiar prepares and starts a local Core on port `18820` with data in `~/.pam-solo` (`%USERPROFILE%\.pam-solo` on Windows). Running Ollama or LM Studio engines are connected automatically; otherwise add an API key, a local engine, or a friend's compute link in **Settings › Models**.
3. Connect your phone and other computers: in Familiar open **Settings › Devices › Add phone or computer**. On Android, tap **Scan to join** and scan the QR code; on another computer (or in a browser), choose **Connect my existing Agent Computer** and paste the join link. Each join link works once and is valid for 24 hours by default.
4. Keep the computer awake and Core running for background work: tasks pause when the computer sleeps. If you want an always-on machine, use Path B.

### Path B: self-host Core on an always-on Linux or Mac host

**One-line server install (Linux x64 with systemd):**

```bash
curl -fsSL https://familiar.yoliyoli.uk/install | bash
```

The installer creates `~/pam-own` for code and `~/.pam-own` for data, starts the `pam-core-own.service` user unit (or use `bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" -- --no-systemd` when systemd is unavailable), and prints a QR code and join link for the first device. Then:

```bash
# Check what the running Core sees
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup status

# Generate one join link per additional device (24 hours, single use)
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own pair
```

`pam pair` prints a terminal QR code and a `familiar://join#...` link; `--ttl <seconds>` accepts 60–86400, `--no-qr` prints only the link, and `--link-only` prints one link line for scripts. Scan it with Familiar on Android, or paste it into a desktop/browser first-run page. To connect a model, use **Settings › Models** or:

```bash
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup autosetup
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup discover --lan
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup adopt http://<host>:<port>
```

For a Mac mini, installing the Mac app and choosing **Make this computer my Agent Computer** gives you the same role; for a headless Mac or a custom setup, run Core from source as described below. For multi-device access away from home, keep at least one reachable entry: LAN/Tailscale, a public tunnel, or the relay.

<a id="run-from-source"></a>

## Run from source and development

Prerequisites: Git, **Python 3.12+**, [uv](https://docs.astral.sh/uv/), **Node.js 22** and npm. Optional: Ollama or LM Studio for local models; Android Studio / JDK / Android SDK for Android; Xcode for macOS; Node 22 + Electron toolchain for Windows.

### Build the Web UI and start Core

```bash
git clone https://github.com/yoligehude14753/familiar.git
cd familiar/web
npm ci
npm run build:zh        # Chinese bundle → web/dist
npm run build:en        # English bundle → web/dist-en

cd ../core
uv sync
uv run pam init
uv run pam serve --host 127.0.0.1 --port 18810 --web-dir web/dist
```

Open <http://127.0.0.1:18810>. Relative `--web-dir` paths resolve from the repository root, so use `web/dist` or `web/dist-en` (not `../web/dist`). On a fresh data directory, `[auth] auto_login` defaults to `false`: paste a one-time join link generated by `pam pair`, or for localhost-only development set `auto_login = true` under `[auth]` in `~/.pam/config.toml` before starting `pam serve`, keeping `--host 127.0.0.1`.

Generate a join link in a second terminal (the running Core handles the command) and paste it into the Web first-run page:

```bash
cd core
uv run pam pair
# optional: uv run pam pair --no-qr --ttl 3600
```

To connect a model, open **Settings › Models** (local engine, API key, or compute link), or ask the running Core:

```bash
cd core
uv run pam setup status
```

For a browser development server with hot reload, run Core as above and start Vite with the Core URL:

```bash
cd web
PAM_CORE=http://127.0.0.1:18810 npm run dev     # Chinese UI; use npm run dev:en for English
```

### Useful commands

| Area | Command | Notes |
| :--- | :--- | :--- |
| Core tests (all) | `scripts/test_all.sh` | From repo root; runs the fake-model Core suite with the repo's fd-limit wrapper. |
| Core tests (targeted) | `cd core && uv run pytest -q tests/test_agent_ingest.py` | Add `-k <name>` to narrow further. |
| Core setup probe | `cd core && uv run pam setup status` | Requires a running Core; also `setup autosetup`, `setup discover --lan`, `setup adopt <url>`. |
| Web tests | `cd web && npm test` | Runs `web/test/run_all.sh`; needs `web/node_modules`. |
| Web checks | `cd web && npm run check:i18n && npm run check:bundle` | i18n and bundle-size checks. |
| CLI tests | `cd cli && npm test` | Node 18+; uses fake HOME and fake services. |
| macOS build | `macos/scripts/build_app.sh --locale zh` | Also `--locale en`; requires macOS/Xcode. |
| Windows build | `cd windows && npm ci && npm run build` | Package with `npm run dist`; Linux packages with `npm run dist:linux`. |
| Android tests / build | `cd android && ./gradlew testCnDebugUnitTest` | Release APKs: `./gradlew assembleCnRelease assembleGlobalRelease`. |
| End-to-end tests | `scripts/test_all.sh e2e` | Needs a real model provider; e2e runner checks for one before starting. |

<a id="privacy-security"></a>

## Privacy, security and trust boundaries

| Boundary | What is true | Where to control or verify it |
| :--- | :--- | :--- |
| **Data at rest** | Default data directory is `~/.pam` (override with `--data-dir` or `$PAM_HOME`). Desktop local cores use `~/.pam-solo` (`%USERPROFILE%\.pam-solo` on Windows); the server installer uses `~/.pam-own`. One Core process owns a data directory at a time (`core.lock`). | Back up the data directory; use **Settings › Data controls** for export, restore, and reset. Exports exclude login tokens and device credentials, and mask recognized secrets and API keys. Model API keys are sealed with a local key file (`<data_dir>/secrets/models.seal`, mode `0600`) and must be re-entered after moving to another host. |
| **Local AI record reading** | Session files in the [supported tool table](#memory) are read locally and never modified. Cloud-only history is not fetched. Session-end hooks are off unless you enable them. | **Settings › Data sources**: per-tool switches, per-computer rows with independent switches, progress, and **Delete read content**. Deleting removes observations and memories derived only from that source. |
| **Transport** | Devices prefer LAN / Tailscale direct connections. Remote connections use Noise (`Noise_XX_25519_AESGCM_SHA256`, `/v1/noise`); clients pin Core's public key. The relay forwards ciphertext only and does not see plaintext, tokens, or files. Core refuses to bind `0.0.0.0`. Join links are single-use and expire (24 hours by default), and devices are bound to one Core `host_id`. | **Settings › Devices** to add or remove devices; each device has its own credentials. Self-host the relay from [`relay/`](relay/) and read [`docs/self-host-relay.md`](docs/self-host-relay.md) to change endpoints. |
| **Tool approvals and permissions** | Outward sends, payments, calls, device removal, engine/system changes, dangerous commands, and execution outside the workspace produce an approval card first. Cards offer allow once, scoped allow-always, or deny; payment cards are per payment; unattended runs hold instead of approving silently. Models cannot approve their own acceptance rules. | In-chat approval cards, **Settings › Permissions** (remembered choices, task-scoped grants, revoke), and OS permission controls for native capabilities (for example, ask / always allow / deny rows in the macOS app). |
| **External model APIs** | When you add an API provider, the task context that the model needs — conversation excerpts, attachments, tool results — is sent to that provider. Keys stay on the Core host, sealed and redacted from logs and exports. Multiple sources are tried in order with fallback. | **Settings › Models** to add, test, reorder, disable, or remove a source. **Background tasks use paid keys too** is off by default and asks once; you can set a daily limit. |
| **Shared compute** | A friend's compute link sends requests through the shared relay to the sharer's machine, which runs the model. The sharer's server can technically see request content; the sharer cannot read your chats, memory, or files and does not join your Familiar. Background work does not use shared compute unless you enable it. | **Settings › Models › Share my compute** to create links, set quotas/expiry/concurrency/members, and revoke. Remove a shared source to stop using it. Do not redeem links from people you do not trust. |

Nothing here replaces checking the actual data flow for your setup: a remote model provider, a self-hosted relay, or a shared-compute host is outside your machine, and its operator can see what it receives. Review the provider and relay settings before sending sensitive material.

<a id="faq"></a>

## FAQ

**Which devices can I use?**

Familiar runs on Macs with Apple silicon and macOS 14 or later, Windows 10 or 11 (x64), and Linux (x64). Connect your phone to the computer running Familiar: use the Android app on Android 10 or later (ARM64), or chat in Safari on iPhone (no native app; Safari cannot read notifications from other apps). The Web client works in a modern browser against your Core.

**Which AI chats can Familiar read?**

By default, Familiar reads chats that tools such as Claude Code, Codex, and Antigravity save on your computer; the full supported list is the [20-tool table above](#memory). It leaves the originals untouched and does not read cloud-only account history. In **Settings › Data sources**, you can turn off reading per tool (and per computer when a tool appears on multiple machines), or delete what Familiar has already read. Session-end hooks are off unless you enable them.

**What if my computer can't run a large model?**

Use an external model provider's API, or computing power shared by a friend. To see what your computer can run, go to **Settings › Models**; you can also connect Familiar to Ollama or LM Studio if you already use either one. On machines with compatible hardware, Familiar offers an engine install. For custom API endpoints, **Fetch from upstream** can load the provider's model list.

**Where is my data stored, and who can see it?**

Your chats, memories, and files stay on the computer or server you choose (`~/.pam`, `~/.pam-solo`, or `~/.pam-own` depending on how you run it). When you use an external model, its provider receives the content it needs for the task. If you use shared computing power, the host can also see your request content. The Noise relay only forwards ciphertext. See [Privacy, security and trust boundaries](#privacy-security) for the full map.

**Can I self-host everything without the official site or relay?**

Yes. Core is in [`core/`](core/) and can run on your own Linux or Mac host; devices can connect directly over LAN or Tailscale. The official relay and site addresses are configuration values, not hardcoded requirements; details for running your own relay and shared-compute relay are in [`docs/self-host-relay.md`](docs/self-host-relay.md). You can also run the installer from source or start with `pam serve` as shown above.

**How do I switch hosts or move to a new computer?**

One Core owns its data. To move, export from **Settings › Data controls → Download your data** on the old host, restore that archive on the new host, then generate new join links on the new host and join each device. Export masks API keys and excludes login tokens and device credentials, so re-enter model keys and reconnect devices. Clients pin the Core's `host_id`; joining a different Familiar asks before switching, so devices will not silently connect to another host.

<a id="contributing-docs-license"></a>

## Contributing, documentation and license

**Contributions.** Bug reports, ideas, and pull requests are welcome in the [GitHub repository](https://github.com/yoligehude14753/familiar). For larger changes, open an issue first so scope and design can be discussed before code is written. Include your platform, Familiar version, steps to reproduce, expected and actual behavior, and the relevant test output. Use made-up data in examples; never post secrets, private conversations, or unredacted logs. Run the tests for the area you changed: `scripts/test_all.sh` for Core, `cd web && npm test` for Web, and the client-specific commands above.

**Security reports.** Do not open a public issue for a security vulnerability. Report it privately to the maintainer via GitHub ([@yoligehude14753](https://github.com/yoligehude14753)) through a private channel or GitHub's private vulnerability reporting if it is enabled for the repository. Include the affected version, platform, impact, and minimal reproduction steps, and avoid sending live credentials or private user data.

**Documentation.**

| Document | What it covers |
| :--- | :--- |
| [`core/README.md`](core/README.md) | Core commands, architecture modules, deployment, backups, OTA, and validation. |
| [`proto/CONTRACT.md`](proto/CONTRACT.md) | Client ↔ Core protocol: auth, WebSocket/RPC, Noise, HTTP routes, events, and data shapes. |
| [`docs/features/README.md`](docs/features/README.md) | Feature index: what each capability is, where its code and design live, and known limits. |
| [`ARCHITECTURE_FEATURE_LEDGER.md`](ARCHITECTURE_FEATURE_LEDGER.md) | Current architecture and feature state, decisions, and evidence boundaries. |
| [`DESIGN_SYSTEM.md`](DESIGN_SYSTEM.md) | Visual design system, tokens, iconography, and motion rules. |
| [`CHANGELOG.md`](CHANGELOG.md) | User-visible changes by release and the unreleased queue. |

**License.** Familiar is free software under the [GNU General Public License v3.0](LICENSE). Third-party components, prompts, icons, and artwork are listed in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) with their own licenses.

---

<p align="center">
  <strong>Familiar</strong> · <a href="https://familiar.yoliyoli.uk">familiar.yoliyoli.uk</a> · <a href="#download-quick-start">Download v0.6.3 ↑</a>
</p>

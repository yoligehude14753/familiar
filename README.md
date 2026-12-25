<div align="center">

<img src="web/public/mili/icon.png" width="84" alt="mili, Familiar's yellow chick in a white eggshell" />

# Familiar

**The AI assistant that remembers your projects and moves them forward**

**English** · [简体中文](README.zh-CN.md)

<p>
  <a href="#download-quick-start"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/readme/cta-download-en-dark.svg" /><img src="docs/readme/cta-download-en-light.svg" height="82" alt="Download Familiar v0.6.3" /></picture></a>&nbsp;<a href="https://github.com/yoligehude14753/familiar"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/readme/cta-star-en-dark.svg" /><img src="docs/readme/cta-star-en-light.svg" height="82" alt="Like Familiar? Star on GitHub" /></picture></a>
</p>

<p>
  <a href="https://github.com/yoligehude14753/familiar/stargazers"><img src="https://img.shields.io/github/stars/yoligehude14753/familiar?style=flat&amp;logo=github&amp;label=Star&amp;color=FFC857&amp;labelColor=493629" alt="GitHub Stars" /></a>
  <a href="https://github.com/yoligehude14753/familiar/releases/tag/v0.6.3"><img src="https://img.shields.io/badge/Release-v0.6.3-FFC857?labelColor=493629" alt="Release v0.6.3" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL--3.0-487568?labelColor=493629" alt="License: GPL-3.0" /></a>
  <img src="https://img.shields.io/badge/Platforms-macOS%20%C2%B7%20Windows%20%C2%B7%20Linux%20%C2%B7%20Android%20%C2%B7%20iOS%20%C2%B7%20Web-695443" alt="Platforms: macOS, Windows, Linux, Android, iOS, Web" />
  <a href="https://familiar.yoliyoli.uk"><img src="https://img.shields.io/badge/Website-familiar.yoliyoli.uk-A54C0B?labelColor=493629" alt="Website: familiar.yoliyoli.uk" /></a>
  <a href="#community"><img src="https://img.shields.io/badge/WeChat-Community-07C160?logo=wechat&amp;logoColor=white&amp;labelColor=493629" alt="Familiar WeChat Group" /></a>
</p>

<a href="#why-familiar">Why Familiar</a> · <a href="#showcase">Product tour</a> · <a href="#download-quick-start">Download &amp; 30-second start</a> · <a href="#core-capabilities">Capabilities</a> · <a href="#privacy-security">Privacy &amp; control</a> · <a href="#run-from-source">Build from source</a> · <a href="#community">Community</a> · <a href="#contributing-docs-license">Open source</a>

<img src="docs/readme/hero-en-v2.webp" width="100%" alt="Familiar remembers where you left off, with three ready files and mili standing beside them" />

</div>

Familiar turns your own computer into a **local-first Agent Computer**: one home for your AI conversations, project memory, scheduled work, and files. Pick up any project exactly where you left off, stay in control from your phone, and let Familiar prepare the next deliverable while you get on with your day. Open source under GPL-3.0.

<a id="why-familiar"></a>

## Why Familiar

<table>
  <tr>
    <td width="25%" align="center" valign="top">
      <strong>Local-first Agent Computer</strong><br /><br />
      <sub>Core runs on your Mac, Windows PC, Linux host, or your own server. Chats, memory, tasks, files, and model keys live in the data directory you choose.</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>One memory across every agent</strong><br /><br />
      <sub>Bring 20 local AI tools into a single project view. Read-only by default, with per-tool and per-device switches plus one-click cleanup.</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>Automation that keeps you ahead</strong><br /><br />
      <sub>Travel reminders, restock nudges, update briefs, and finished deliverables. Every external action waits for your approval.</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>Every screen, one Core</strong><br /><br />
      <sub>LAN, Tailscale, and a Noise end-to-end encrypted relay connect every device to the same Core, at home or away.</sub>
    </td>
  </tr>
</table>

<a id="showcase"></a>

## Product tour

<img src="docs/readme/devices-en-v2.webp" width="100%" alt="Step away. Stay in the loop: mili stands on a host computer while a desktop, laptop, and phone show the same three finished files" />

**Your computer does the work. Your phone shows the result.** Leave Familiar running on your host while desktop, laptop, and phone stay in sync on the same finished files. Ask for something from your phone, check the result on your laptop, and pick up the same thread whenever you are back at your desk.

<a id="download-quick-start"></a>

## Download and 30-second start

**v0.6.3** · **[GitHub Releases](https://github.com/yoligehude14753/familiar/releases/tag/v0.6.3)** · **[SHA256SUMS-v0.6.3.txt](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/SHA256SUMS-v0.6.3.txt)** · **[Official download page](https://familiar.yoliyoli.uk/download)**

### Pick your platform

| Platform | Requirements | Download / get started |
| :--- | :--- | :--- |
| macOS · Apple Silicon | macOS 14+ | Chinese: [Familiar-zh-v0.6.3.app.zip](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-zh-v0.6.3.app.zip) · English: [Familiar-en-v0.6.3.app.zip](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-en-v0.6.3.app.zip) |
| Windows | Windows 10/11 (x64) | Chinese: [Familiar-windows-zh-v0.6.3.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-windows-zh-v0.6.3.exe) · English: [Familiar-windows-en-v0.6.3.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-windows-en-v0.6.3.exe) |
| Linux | x64 Linux host, systemd supported | One command to deploy an always-on host — see [Path B](#path-b). |
| Android | Android 10+ (ARM64) | CN: [Familiar-android-cn-v0.6.3.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-android-cn-v0.6.3.apk) · EN: [Familiar-android-en-v0.6.3.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-android-en-v0.6.3.apk) |
| iPhone | iOS Safari | Open your Familiar link in Safari to chat and use your devices anytime. Add it to your Home Screen for a full-screen, one-tap launch — just like a native app. |
| Web | Modern browser | Served by Core at `http://<host>:18810` with `web/dist` (Chinese) or `web/dist-en` (English). |

### 30-second quick start

1. **Install and open Familiar** for macOS or Windows from the table above.
2. **Choose Make this computer my Agent Computer.** Familiar prepares and starts a local Core on port `18820` with data in `~/.pam-solo` (`%USERPROFILE%\.pam-solo` on Windows). Running Ollama or LM Studio engines connect automatically; add an API key, a local engine, or a friend's compute link in **Settings › Models**.
3. **Add your devices.** Open **Settings › Devices › Add phone or computer**. On Android, tap **Scan to join** and scan the QR code. On iPhone, open your Familiar link in Safari and add it to your Home Screen. On another computer or browser, choose **Connect my existing Agent Computer** and paste the join link. Each join link is single-use and valid for 24 hours by default.

**Want 24/7 uptime?** Deploy Familiar to an always-on Linux or Mac host with [Path B](#path-b) — one command and you are done.

<a id="path-b"></a>

### Path B: always-on host, 24/7

**One-line server install (Linux x64 with systemd):**

```bash
curl -fsSL https://familiar.yoliyoli.uk/install | bash
```

The installer creates `~/pam-own` for code and `~/.pam-own` for data, starts `pam-core-own.service` as a user unit, and prints a QR code and join link for your first device. Prefer a plain process instead of systemd? Use:

```bash
bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" -- --no-systemd
```

Then manage the running Core:

```bash
# Check Core and model status
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup status

# Generate a single-use join link for another device
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own pair
```

`pam pair` prints a terminal QR code and a `familiar://join#...` link; `--ttl <seconds>` sets 60–86400, `--no-qr` prints the link alone, and `--link-only` prints one link line for scripts. Scan with Familiar on Android, or paste it into a desktop or browser first-run page. Connect a model in **Settings › Models** or from the CLI:

```bash
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup autosetup
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup discover --lan
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup adopt http://<host>:<port>
```

Mac mini owners can install the Mac app and choose **Make this computer my Agent Computer** for the same always-on role. Away from home, devices reach Core through LAN/Tailscale, a public tunnel, or the built-in Noise relay.

<a id="core-capabilities"></a>

## Core capabilities

### Memory

<a id="memory"></a>

Familiar reads the local session files left by your AI coding and chat tools, keeps every original untouched, groups conversations by project, and preserves the working state: what is finished, where you stopped, and what comes next. Switch agents and the next session starts with full context.

**One memory across 20 local AI tools**, including **Claude Code, Codex, Cursor, Antigravity, DSH, Gemini CLI, OpenCode, WorkBuddy, Kimi Code, and Cline** (full list and environment overrides in [`core/src/pam/agent_ingest/sources.py`](core/src/pam/agent_ingest/sources.py); Cursor's JSONL transcripts and IDE chat database share one switch).

<details>
<summary>View all 20 local AI tools and their record paths</summary>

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

- **Read-only by default.** Familiar reads the records saved locally and leaves the originals untouched. Session-end hooks for Claude Code, Codex, and Cursor are installed only when you explicitly turn them on.
- **Per-tool and per-device control.** In **Settings › Data sources**, each tool has a read switch and its own progress row. When a tool is found on several computers, every computer gets its own row with an independent switch and progress. Turning a switch off stops new reads; deleting a source removes what was already read and the memories derived only from it.
- **Multiple computers, one memory.** When Core runs on the same Mac or Windows machine, it reads local files directly. When Core runs elsewhere (for example on a Linux server), Mac and Windows clients send the new parts of local session files to Core, which parses and aggregates them under the same project. Cursor's JSONL transcripts and IDE database share one logical switch.

### Proactive help

Familiar speaks up when something is worth your attention and turns recurring work into finished results:

- **Travel and schedule reminders** — it watches upcoming calendar items and proposes a concrete next step, such as moving a flight when a dinner lands on the same day. It asks before booking, changing, or sending anything.
- **Recurring restock and follow-ups** — purchase intervals, orders, and promised follow-ups become nudges at the right time. It checks the facts first and remembers your choices for later.
- **Project and tool updates** — scheduled briefs and the Feed watch the projects, tools, and topics you follow, with sources attached. Open a brief in chat and ask how a change affects your current version.
- **Finished deliverables** — meeting notes, an interview brief, a client copy of a spreadsheet, or a short video can be prepared in the background and delivered as a ready file. Work happens in a copy or a new file; merging it back into your original project is your decision.

Shape every detail in **Settings › Proactive messages**: volume (few / normal / many, with overflow held and folded into one later message), quiet hours, source and category switches, and your muted-reminder list. A thumbs-down cools that category. External actions — sending a message, calling, paying, placing an order, removing a device, installing an engine, or running a dangerous command — always pass through an approval card first.

### Across devices and compute

**One Agent Computer, many screens.** Core is the long-running service that owns sessions, memory, scheduled tasks, approvals, and files. Apps for macOS, Windows, and Android, plus Web and iPhone Safari, connect to the same Core from anywhere:

- **LAN / Tailscale direct** — devices on the same network talk to Core directly.
- **Noise end-to-end encrypted relay** — when you are away, a relay carries Noise ciphertext. The relay sees no plaintext, tokens, or files; clients pin Core's public key. See [`relay/`](relay/) and [`docs/self-host-relay.md`](docs/self-host-relay.md) to run your own.

**Choose where the model runs.** Running Core and running the model are separate decisions:

- **Local models** — Familiar discovers Ollama, LM Studio, vLLM, llama.cpp, SGLang, and similar OpenAI-compatible engines on this machine or the LAN. On supported hardware it can install an engine for you; if you already run Ollama or LM Studio, connect it in **Settings › Models**.
- **Your own API keys** — add OpenAI, Anthropic, DeepSeek, OpenRouter, or any compatible endpoint. Add several sources in priority order with automatic fallback. Custom sources can use **Fetch from upstream** to read `<base_url>/models` and pick from the provider's live model list. Keys are sealed locally and masked in logs and exports.
- **Shared compute** — generate a compute link and send it to a friend. One link works for one device; set daily and total quotas, expiry (30 days or long-lived), member limits, and concurrency, and revoke a link or a member at any time. The recipient does not join your Familiar and never sees your chats, memory, or files. You decide when background work can use shared compute.
- **Annual Report** — ask for **usage** to see the year's tokens, estimated cost, and coverage across tools, or generate a self-contained five-screen portrait HTML report ("Year in Review") from Familiar's own records and the other AI tools you allowed. It respects source switches, blocked folders, forgotten topics, and sensitive memories. Share a read-only link and revoke it whenever you like.

<a id="privacy-security"></a>

## Privacy and local control

**Your Agent Computer is yours.** Data, keys, and approvals stay in your hands, with local-first defaults built into every layer.

| You stay in control | Built in by design |
| :--- | :--- |
| **Your data, your disk** | Chats, memory, tasks, and files live in the data directory you choose (`~/.pam`, `~/.pam-solo`, or `~/.pam-own`). Export, restore, or reset from **Settings › Data controls** whenever you like. |
| **Read-only memory** | Local session files are read while originals stay untouched. Turn reading off per tool and per computer, or delete what was read plus memories derived only from that source. |
| **Private connections** | Devices prefer LAN / Tailscale direct links; remote sessions use Noise (`Noise_XX_25519_AESGCM_SHA256`, `/v1/noise`) with pinned Core public keys. Join links are single-use and expire after 24 hours by default, and every device carries its own credentials. |
| **Approvals before action** | Outward sends, payments, calls, device removal, engine or system changes, dangerous commands, and execution outside the workspace produce an approval card first. Allow once, scoped allow-always, or deny. |
| **Sealed model keys** | API keys stay on your Core host, sealed in `<data_dir>/secrets/models.seal` (mode `0600`) and masked in logs and exports. Add multiple sources in priority order with automatic fallback. |
| **Self-host every layer** | Run your own Core, relay, and download endpoints. The relay forwards ciphertext; see [`relay/`](relay/) and [`docs/self-host-relay.md`](docs/self-host-relay.md) to run your own. |

**Bring your own models.** Run local engines for private work on your own hardware, or connect the API providers you already use — Familiar keeps keys on your host and routes each request through the source order you choose.

<a id="run-from-source"></a>

## Build from source

**Prerequisites:** Git, **Python 3.12+**, [uv](https://docs.astral.sh/uv/), **Node.js 22**, and npm. Optional toolchains: Ollama or LM Studio for local models; Android Studio, JDK, and Android SDK for Android; Xcode for macOS; Node 22 and Electron for Windows.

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

Open <http://127.0.0.1:18810>. `--web-dir` resolves from the repository root (`web/dist` or `web/dist-en`). Generate a one-time join link in a second terminal and paste it into the first-run page:

```bash
cd core
uv run pam pair
```

For hot reload, keep Core running and start Vite against it:

```bash
cd web
PAM_CORE=http://127.0.0.1:18810 npm run dev     # Chinese UI; use npm run dev:en for English
```

<a id="community"></a>

## Community

👋 **Welcome to the Familiar Community!**

Connect with other users and developers to share workflows, suggest features, report issues, and help shape Familiar together.

- <img src="docs/readme/wechat.svg" alt="" width="18" /> **WeChat Group**: scan the QR code below to join the `familiar` group chat. WeChat group QR codes expire every 7 days — if this code has expired, please [open a GitHub Issue](https://github.com/yoligehude14753/familiar/issues/new) and we will refresh it.
- 💬 **Feedback & Issues**: report bugs, request features, or share your setup in [GitHub Issues](https://github.com/yoligehude14753/familiar/issues).
- 🔔 **Stay Updated**: select **Watch → Custom → Releases** at the top of this repository to receive new version notifications (starring alone does not subscribe you to release alerts).

<div align="center">
<table>
<tr>
  <td align="center">
    <strong><img src="docs/readme/wechat.svg" alt="" width="18" /> Familiar WeChat Group</strong><br />
    <sub>Scan with WeChat to join the community, ask questions, and share feedback</sub><br /><br />
    <img src="docs/readme/wechat-group-qr.png" alt="Familiar WeChat group QR code" width="260" />
  </td>
</tr>
</table>
</div>

<p align="center">
  <a href="https://github.com/yoligehude14753/familiar"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/readme/star-card-en-dark.svg" /><img src="docs/readme/star-card-en-light.svg" width="640" alt="If Familiar helps you, give it a star — tap ★ Star at the top of the repo page so more people can discover Familiar." /></picture></a>
</p>

## Star History

<p align="center">
  <a href="https://www.star-history.com/#yoligehude14753/familiar&amp;Date">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=yoligehude14753/familiar&amp;type=Date&amp;theme=dark" />
      <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=yoligehude14753/familiar&amp;type=Date" width="600" />
    </picture>
  </a>
</p>

<a id="contributing-docs-license"></a>

## Open source, docs and license

**Contributions.** Bug reports, ideas, and pull requests are welcome in the [GitHub repository](https://github.com/yoligehude14753/familiar). For larger changes, open an issue first so scope and design can be discussed before code is written. Include your platform, Familiar version, reproduction steps, expected and actual behavior, and relevant test output. Run the tests for the area you changed: `scripts/test_all.sh` for Core and `cd web && npm test` for Web.

**Security reports.** Report vulnerabilities privately to the maintainer ([@yoligehude14753](https://github.com/yoligehude14753)) and include the affected version, platform, impact, and minimal reproduction steps.

**Documentation:** [Core guide](core/README.md) · [Protocol contract](proto/CONTRACT.md) · [Feature index](docs/features/README.md) · [Architecture & feature ledger](ARCHITECTURE_FEATURE_LEDGER.md) · [Design system](DESIGN_SYSTEM.md) · [Changelog](CHANGELOG.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)

**License.** Familiar is free software under the [GNU General Public License v3.0](LICENSE). Third-party components, prompts, icons, and artwork are listed in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) with their own licenses.

---

<p align="center">
  <strong>Familiar</strong> · <a href="https://familiar.yoliyoli.uk">familiar.yoliyoli.uk</a> · <a href="#community">Community</a> · <a href="https://github.com/yoligehude14753/familiar">★ Star on GitHub</a> · <a href="#download-quick-start">Download v0.6.3 ↑</a>
</p>

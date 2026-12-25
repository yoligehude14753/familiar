<div align="center">

<img src="web/public/mili/icon.png" width="84" alt="Familiar 的小黄鸡 mili，穿着白色蛋壳" />

# Familiar

**记得你做到哪一步，也替你向前推进的本地 AI 助手**

[English](README.md) · **简体中文**

<p>
  <a href="#download-quick-start"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/readme/cta-download-zh-dark.svg" /><img src="docs/readme/cta-download-zh-light.svg" height="82" alt="下载安装 Familiar v0.6.3" /></picture></a>&nbsp;<a href="https://github.com/yoligehude14753/familiar"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/readme/cta-star-zh-dark.svg" /><img src="docs/readme/cta-star-zh-light.svg" height="82" alt="觉得好用？点个 Star" /></picture></a>
</p>

<p>
  <a href="https://github.com/yoligehude14753/familiar/stargazers"><img src="https://img.shields.io/github/stars/yoligehude14753/familiar?style=flat&amp;logo=github&amp;label=Star&amp;color=FFC857&amp;labelColor=493629" alt="GitHub Stars" /></a>
  <a href="https://github.com/yoligehude14753/familiar/releases/tag/v0.6.3"><img src="https://img.shields.io/badge/Release-v0.6.3-FFC857?labelColor=493629" alt="Release v0.6.3" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL--3.0-487568?labelColor=493629" alt="License: GPL-3.0" /></a>
  <img src="https://img.shields.io/badge/Platforms-macOS%20%C2%B7%20Windows%20%C2%B7%20Linux%20%C2%B7%20Android%20%C2%B7%20iOS%20%C2%B7%20Web-695443" alt="Platforms: macOS, Windows, Linux, Android, iOS, Web" />
  <a href="https://familiar.yoliyoli.uk"><img src="https://img.shields.io/badge/Website-familiar.yoliyoli.uk-A54C0B?labelColor=493629" alt="Website: familiar.yoliyoli.uk" /></a>
  <a href="#community"><img src="https://img.shields.io/badge/WeChat-%E4%BA%A4%E6%B5%81%E7%BE%A4-07C160?logo=wechat&amp;logoColor=white&amp;labelColor=493629" alt="Familiar 微信交流群" /></a>
</p>

<a href="#why-familiar">为什么是 Familiar</a> · <a href="#showcase">界面一览</a> · <a href="#download-quick-start">下载与 30 秒上手</a> · <a href="#core-capabilities">核心能力</a> · <a href="#privacy-security">隐私与本地掌控</a> · <a href="#run-from-source">源码运行</a> · <a href="#community">社区交流</a> · <a href="#contributing-docs-license">开源与协议</a>

<img src="docs/readme/hero-zh-v2.webp" width="100%" alt="Familiar 记得你做到哪一步：右侧是今天整理好的 3 份资料和 mili" />

</div>

Familiar 把你自己的一台电脑变成 **本地优先的 Agent Computer**：把 AI 对话、项目记忆、定时任务和文件收进同一个地方。任何项目都能从上次停下的位置接着做，在手机上随时掌握进度，还可以让 Familiar 在后台把下一份成品准备好。项目以 GPL-3.0 开源。

<a id="why-familiar"></a>

## 为什么是 Familiar

<table>
  <tr>
    <td width="25%" align="center" valign="top">
      <strong>本地优先的 Agent Computer</strong><br /><br />
      <sub>Core 跑在你的 Mac、Windows 电脑、Linux 主机或自己的服务器上。聊天、记忆、任务、文件和模型密钥都保存在你选的数据目录。</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>跨 Agent 的统一项目记忆</strong><br /><br />
      <sub>20 个本地 AI 工具汇成一份项目视图。默认只读采集，可按工具、按电脑开关，也能一键清理已读内容。</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>替你提前一步的自动化</strong><br /><br />
      <sub>行程提醒、周期补货、动态简报、交付成品。所有对外动作都先过你的审批。</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>多端接入，一台 Core</strong><br /><br />
      <sub>局域网、Tailscale 与 Noise 端到端加密中继，让所有设备在家在外都连到同一台 Core。</sub>
    </td>
  </tr>
</table>

<a id="showcase"></a>

## 界面一览

<img src="docs/readme/devices-zh-v2.webp" width="100%" alt="电脑接着做，手机上看结果：mili 站在主机上，桌面、笔记本和手机显示同一份整理好的三件事" />

**电脑接着做，手机上看结果。** 主机上的 Familiar 持续工作，桌面、笔记本和手机同步看到同一份整理好的文件。在手机上交代一句，在笔记本上查看结果，回到桌前继续同一段对话。

<a id="download-quick-start"></a>

## 下载与 30 秒上手

**v0.6.3** · **[GitHub Releases](https://github.com/yoligehude14753/familiar/releases/tag/v0.6.3)** · **[SHA256SUMS-v0.6.3.txt](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/SHA256SUMS-v0.6.3.txt)** · **[官网下载页](https://familiar.yoliyoli.uk/download)**

### 选择你的平台

| 平台 | 系统要求 | 下载 / 开始使用 |
| :--- | :--- | :--- |
| macOS · Apple 芯片 | macOS 14 起 | 中文：[Familiar-zh-v0.6.3.app.zip](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-zh-v0.6.3.app.zip) · 英文：[Familiar-en-v0.6.3.app.zip](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-en-v0.6.3.app.zip) |
| Windows | Windows 10/11（x64） | 中文：[Familiar-windows-zh-v0.6.3.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-windows-zh-v0.6.3.exe) · 英文：[Familiar-windows-en-v0.6.3.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-windows-en-v0.6.3.exe) |
| Linux | x64 Linux 主机，支持 systemd | 一条命令部署常驻主机，见[路径 B](#path-b)。 |
| Android | Android 10+（ARM64） | CN：[Familiar-android-cn-v0.6.3.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-android-cn-v0.6.3.apk) · EN：[Familiar-android-en-v0.6.3.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-android-en-v0.6.3.apk) |
| iPhone | iOS Safari | 在 Safari 打开你的 Familiar 链接，随时对话、调用设备；添加到主屏幕后全屏一键打开，像原生 App 一样顺手。 |
| Web | 现代浏览器 | Core 在 `http://<host>:18810` 托管前端，中文用 `web/dist`，英文用 `web/dist-en`。 |

### 30 秒快速上手

1. **安装并打开 Familiar**：从上方表格选择 macOS 或 Windows 版本。
2. **点「将这台电脑设为我的 Agent Computer」**。Familiar 会在本机准备并启动 Core（端口 `18820`，数据目录 `~/.pam-solo`，Windows 为 `%USERPROFILE%\.pam-solo`）。本机运行中的 Ollama 或 LM Studio 会自动接上；也可以在 **设置 › 模型** 添加 API Key、本地引擎或朋友的算力链接。
3. **接入你的设备**：打开 **设置 › 设备 › 添加手机或电脑**。Android 点 **扫码加入** 扫二维码；iPhone 用 Safari 打开你的 Familiar 链接并添加到主屏幕；另一台电脑或浏览器点 **连接我已有的 Agent Computer** 粘贴加入链接。每条加入链接默认 24 小时有效、单次使用。

**想要 7×24 小时常开？** 用[路径 B](#path-b) 一条命令部署到常开的 Linux 或 Mac 主机。

<a id="path-b"></a>

### 路径 B：7×24 常驻主机

**服务器一键安装（Linux x64，支持 systemd）：**

```bash
curl -fsSL https://familiar.yoliyoli.uk/install | bash
```

安装脚本创建代码目录 `~/pam-own` 和数据目录 `~/.pam-own`，启动 `pam-core-own.service` 用户服务，并打印第一台设备的二维码和加入链接。偏好普通进程运行？用：

```bash
bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" -- --no-systemd
```

之后管理正在运行的 Core：

```bash
# 查看 Core 和模型来源状态
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup status

# 为另一台设备生成一条单次使用的加入链接
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own pair
```

`pam pair` 在终端打印二维码和 `familiar://join#...` 加入链接；`--ttl <秒>` 可设 60–86400，`--no-qr` 只打印链接，`--link-only` 只输出一行供脚本使用。Android 用 Familiar 扫码，桌面端或浏览器首屏粘贴链接。接模型可以在 **设置 › 模型** 里完成，也可以用命令：

```bash
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup autosetup
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup discover --lan
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup adopt http://<主机>:<端口>
```

Mac mini 也可以安装 Mac 版并选「将这台电脑设为我的 Agent Computer」，获得同样的常驻主机角色。出门在外时，设备可通过局域网 / Tailscale、公网隧道或内置 Noise 中继连回 Core。

<a id="core-capabilities"></a>

## 核心能力

### 记忆

<a id="memory"></a>

Familiar 读取 AI 编程与对话工具留在电脑上的本地会话，原文件保持原样，把属于同一个项目的对话归在一起，并保留工作状态：做完了什么、停在哪里、下一步接什么。换一个 Agent 继续做时，它可以从这份上下文直接接手。

**20 个本地 AI 工具，汇成一份记忆**，包括 **Claude Code、Codex、Cursor、Antigravity、DSH、Gemini CLI、OpenCode、WorkBuddy、Kimi Code、Cline** 等（完整清单与环境变量覆盖见 [`core/src/pam/agent_ingest/sources.py`](core/src/pam/agent_ingest/sources.py)，Cursor 的 JSONL 会话与 IDE 聊天库共用同一个开关）。

<details>
<summary>查看全部 20 个本地 AI 工具与读取路径</summary>

| AI 工具 | 读取的本地记录（只读） | 说明 |
| :--- | :--- | :--- |
| Claude Code | `~/.claude/projects/**/*.jsonl` | `CLAUDE_CONFIG_DIR` 可换根目录 |
| Codex | `~/.codex/sessions/`、`~/.codex/archived_sessions/` | `.jsonl` 与 `.jsonl.zst`，`rollout-` 前缀；支持 `CODEX_HOME` |
| Cursor | `~/.cursor/projects/**/agent-transcripts/**/*.jsonl`，以及 IDE 聊天库 `state.vscdb` | SQLite 位于 macOS `Library/Application Support/Cursor/...`、Linux `~/.config/Cursor/...`、Windows `%APPDATA%\Cursor\...` |
| Gemini CLI | `~/.gemini/tmp/**/chats/session-*.json` | JSON |
| Antigravity | `~/.gemini/antigravity-cli/brain/**/transcript.jsonl`、`~/.gemini/antigravity/brain/**/transcript.jsonl` | JSONL |
| DSH | `~/.dsh/sessions/**/session*.jsonl.zstd` | DeepSeek Harness；支持 `DSH_HOME` |
| GitHub Copilot CLI | `~/.copilot/session-state/**/*.jsonl` | 支持 `COPILOT_HOME` |
| OpenCode | `~/.local/share/opencode/opencode.db`（XDG） | SQLite；Windows 为 `%LOCALAPPDATA%\opencode\opencode.db` |
| Muse CLI | `~/.local/share/muse/sessions/**/session.jsonl` | 支持 `MUSE_SESSIONS_DIR` |
| Grok CLI | `~/.grok/sessions/**/chat_history.jsonl` | 支持 `GROK_HOME` |
| Hermes | `~/.hermes/sessions/session_*.json` | JSON |
| Kimi Code | `~/.kimi-code/sessions/**/wire.jsonl`、`~/.kimi/sessions/**/wire.jsonl` | 支持 `KIMI_CODE_HOME` |
| Qoder | `~/.qoder/projects/**/*.jsonl` | JSONL |
| WorkBuddy | `~/.workbuddy-ai/projects/**/*.jsonl`、`~/.workbuddy/projects/**/*.jsonl` | 跳过 `sessions`、`traces`、`workspace`、`audit-log` 子目录 |
| CodeBuddy | `~/.codebuddy/projects/**/*.jsonl` | JSONL |
| Devin CLI | `~/.local/share/devin/cli/sessions.db`（XDG），Windows 为 `%APPDATA%\devin\cli\sessions.db` | SQLite；支持 `DEVIN_HOME` |
| Factory Droid | `~/.factory/sessions/`、`~/.factory/projects/` | JSONL |
| Cline | `~/.cline/data/sessions/**/*.messages.json` | JSON；支持 `CLINE_SESSION_DATA_DIR` |
| OpenClaw | `~/.openclaw/agents/**/sessions/**/*.jsonl`、`~/.clawdbot/agents/**/sessions/**/*.jsonl` | 支持 `OPENCLAW_STATE_DIR` |
| Pi | `~/.pi/agent/sessions/**/*.jsonl`、`~/.omp/agent/sessions/**/*.jsonl` | 支持 `PI_CODING_AGENT_DIR` |

</details>

- **默认只读。** 读取电脑上实际保存的本地记录，原文件保持原样。Claude Code、Codex、Cursor 的会话结束回调（hooks）只在你明确开启后才会安装。
- **按工具、按设备控制。** 在 **设置 › 数据源** 里，每个工具有读取开关和自己的进度行。同一工具在多台电脑上出现时，每台电脑单独一行，各有开关和进度。关掉开关停止新读取；删除来源会一并删除已读内容，以及只从这里得出的记忆。
- **多台电脑汇总到一份记忆。** Core 跑在本机 Mac/Windows 上时直接读本地文件；Core 在别处（例如 Linux 服务器）时，Mac/Windows 客户端把本地会话的新增部分传给 Core 解析和汇总，同一项目归在一起。Cursor 的 JSONL 会话与 IDE 聊天库共享同一个逻辑开关。

### 主动跟进

Familiar 会在值得告诉你的时候主动开口，也把重复的事变成已经完成的成果：

- **行程与日程提醒** — 关注临近的日程，提出具体的下一步，例如饭局撞上机票时问要不要改签；订票、改签、发送之前先问你。
- **周期性补货与跟进** — 按购买间隔、订单和答应过的跟进，在合适的时间提醒。先核实事实，并记住你对每一条提醒的选择。
- **项目与工具动态简报** — 定时简报和动态关注你追踪的项目、工具与话题，附上来源链接。可以在聊天里展开某条变化，问它会不会影响当前版本。
- **交付成品** — 会议纪要、访谈简报、客户版周报、短片这类成品可以在后台备好，作为文件交付。改动发生在副本或新文件里，是否合回原项目由你决定。

主动消息在 **设置 › 主动消息** 里可开关、静音和细调：条数（少 / 正常 / 多，滚动 24 小时超出的先存着、之后合成一条发送，紧急的照常送达）、安静时段、来源开关、类别开关，以及「已静音提醒」清单；点 👎 会让对应细类冷却。对外发送、拨号、付款、下单、移除设备、安装引擎、危险命令等有后果的动作，都会先出审批卡再执行。

### 跨设备与算力

**一台 Agent Computer，多块屏幕。** Core 是常驻服务，管理会话、记忆、定时任务、审批和文件。macOS、Windows、Android 有原生客户端，Web 和 iPhone Safari 也可以直接使用。各端连到同一台 Core：

- **局域网 / Tailscale 直连** — 同一网络内的设备直接和 Core 通信。
- **Noise 端到端加密中继** — 出门在外时，由中继转发 Noise 密文。中继看不到明文、令牌和文件，客户端钉住 Core 公钥。想自建中继见 [`relay/`](relay/) 与 [`docs/self-host-relay.md`](docs/self-host-relay.md)。

**模型跑在哪里，可以单独选择。** 运行 Core 和运行模型是两件事：

- **本地模型** — 自动发现本机或局域网上的 Ollama、LM Studio、vLLM、llama.cpp、SGLang 等 OpenAI 兼容引擎。硬件满足条件时可以在设置里安装推理引擎；已经跑着 Ollama 或 LM Studio 的话，在 **设置 › 模型** 里一键接上。
- **自己的 API Key** — 添加 OpenAI、Anthropic、DeepSeek、OpenRouter 或任意兼容端点。多个来源按优先级排列、自动兜底；自定义来源可用 **从上游获取** 调用 `<base_url>/models` 拉取服务商的实时模型清单再勾选。密钥在本机封存，日志和导出中会遮盖。
- **朋友共享的算力** — 生成一条算力链接发给朋友。一条链接只给一台设备用；可设每日与总量额度、有效期（30 天或长期）、成员数和并发，随时收回整条链接或把某个人移出去。接收方不会加入你的 Familiar，也看不到你的聊天、记忆和文件。后台工作是否使用共享算力由你决定。
- **年度 AI 使用回顾** — 问「用量」可以看今年各工具的 token、估算费用和覆盖情况；也可以生成一份自包含的竖版五屏 HTML 年报（Year in Review），统计 Familiar 自己和当前允许读取的其他 AI 工具记录。它遵守来源开关、屏蔽目录、遗忘词和敏感记忆，可生成只读分享链接，之后也能撤销。

<a id="privacy-security"></a>

## 隐私与本地掌控

**你的 Agent Computer，由你掌控。** 数据、密钥和审批都在你手里，每一层都按本地优先设计。

| 你掌控什么 | 内置设计 |
| :--- | :--- |
| **数据留在本机** | 聊天、记忆、任务和文件保存在你选的数据目录（`~/.pam`、`~/.pam-solo` 或 `~/.pam-own`），随时可在 **设置 › 数据控制** 导出、恢复或重置。 |
| **只读记忆** | 本地会话文件只读采集，原文件保持原样；可按工具、按电脑关闭读取，也能删除已读内容和只从该来源得出的记忆。 |
| **私密连接** | 设备优先走局域网 / Tailscale 直连；远程会话使用 Noise（`Noise_XX_25519_AESGCM_SHA256`，`/v1/noise`）并钉住 Core 公钥。加入链接默认 24 小时有效、单次使用，每台设备都有自己的凭据。 |
| **动作先审批** | 对外发送、付款、拨号、移除设备、安装引擎或改系统服务、危险命令、在工作区外执行，都会先出审批卡：允许一次、按范围长期允许或拒绝。 |
| **模型密钥封存** | API Key 留在 Core 主机上，封存在 `<data_dir>/secrets/models.seal`（权限 `0600`），日志和导出中自动遮盖；多个来源按优先级排列并自动兜底。 |
| **每一层都能自托管** | Core、中继和下载入口都可以自己运行。中继只转发密文；自建方式见 [`relay/`](relay/) 与 [`docs/self-host-relay.md`](docs/self-host-relay.md)。 |

**模型由你选。** 可以在本机跑本地引擎处理私密工作，也可以接入你常用的 API 服务商；密钥始终留在你的主机上，请求按你设定的来源顺序路由。

<a id="run-from-source"></a>

## 从源码运行

**前置条件：** Git、**Python 3.12+**、[uv](https://docs.astral.sh/uv/)、**Node.js 22** 与 npm。可选工具链：Ollama 或 LM Studio（本地模型）；Android Studio、JDK 与 Android SDK（Android）；Xcode（macOS）；Node 22 与 Electron（Windows）。

```bash
git clone https://github.com/yoligehude14753/familiar.git
cd familiar/web
npm ci
npm run build:zh        # 中文构建 → web/dist
npm run build:en        # 英文构建 → web/dist-en

cd ../core
uv sync
uv run pam init
uv run pam serve --host 127.0.0.1 --port 18810 --web-dir web/dist
```

打开 <http://127.0.0.1:18810>。`--web-dir` 从仓库根目录解析（写 `web/dist` 或 `web/dist-en`）。在另一个终端生成一次性加入链接，粘进首次页面即可：

```bash
cd core
uv run pam pair
```

需要热更新时，保持 Core 运行，再让 Vite 连上它：

```bash
cd web
PAM_CORE=http://127.0.0.1:18810 npm run dev     # 中文界面；英文用 npm run dev:en
```

<a id="community"></a>

## 社区交流

👋 **欢迎加入 Familiar 社区！**

与其他用户和开发者交流使用心得、分享工作流、提出功能建议或反馈问题，一起把 Familiar 做得更好。

- <img src="docs/readme/wechat.svg" alt="" width="18" /> **微信交流群**：扫描下方二维码加入「群聊：familiar」。微信群二维码每 7 天更新一次；若二维码已过期，欢迎提一个 [GitHub Issue](https://github.com/yoligehude14753/familiar/issues/new) 告知我们换新。
- 💬 **反馈与建议**：欢迎在 [GitHub Issues](https://github.com/yoligehude14753/familiar/issues) 提交 Bug、想法或你的使用场景。
- 🔔 **订阅版本更新**：点仓库页顶部的 **Watch → Custom → Releases** 即可收到新版本通知（仅点 Star 不会自动订阅发布通知）。

<div align="center">
<table>
<tr>
  <td align="center">
    <strong><img src="docs/readme/wechat.svg" alt="" width="18" /> Familiar 微信交流群</strong><br />
    <sub>扫码进群交流使用体验、反馈问题与获取最新动态</sub><br /><br />
    <img src="docs/readme/wechat-group-qr.png" alt="Familiar 微信交流群二维码（群聊：familiar）" width="260" />
  </td>
</tr>
</table>
</div>

<p align="center">
  <a href="https://github.com/yoligehude14753/familiar"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/readme/star-card-zh-dark.svg" /><img src="docs/readme/star-card-zh-light.svg" width="640" alt="如果 Familiar 帮到了你，点个 Star 吧——点仓库页顶部的 ★ Star，让更多人找到 Familiar。" /></picture></a>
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

## 开源、文档与许可证

**贡献。** 欢迎在 [GitHub 仓库](https://github.com/yoligehude14753/familiar) 提交 Issue、想法和 Pull Request。较大的改动建议先开 Issue 讨论范围和设计，再写代码。报告问题时附上平台、Familiar 版本、复现步骤、预期与实际结果，以及相关测试输出。改动后跑对应测试：Core 用 `scripts/test_all.sh`，Web 用 `cd web && npm test`。

**安全漏洞。** 请通过 GitHub（[@yoligehude14753](https://github.com/yoligehude14753)）私下联系维护者，并说明受影响版本、平台、影响和最小复现步骤。

**文档：** [Core 开发指南](core/README.md) · [协议约定](proto/CONTRACT.md) · [功能索引](docs/features/README.md) · [架构与功能现状](ARCHITECTURE_FEATURE_LEDGER.md) · [设计系统](DESIGN_SYSTEM.md) · [更新日志](CHANGELOG.md) · [第三方声明](THIRD_PARTY_NOTICES.md)

**许可证。** Familiar 以 [GNU 通用公共许可证 v3.0](LICENSE) 开源。第三方组件、提示词、图标和素材及其各自许可证列在 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

---

<p align="center">
  <strong>Familiar</strong> · <a href="https://familiar.yoliyoli.uk">familiar.yoliyoli.uk</a> · <a href="#community">社区交流</a> · <a href="https://github.com/yoligehude14753/familiar">★ 点个 Star</a> · <a href="#download-quick-start">下载 v0.6.3 ↑</a>
</p>

<div align="center">

<img src="web/public/mili/icon.png" width="84" alt="Familiar 的小黄鸡 mili，穿着白色蛋壳" />

# Familiar

**记得你做到哪一步的本地 AI 助手**

[English](README.md) · **简体中文**

<p>
  <a href="https://github.com/yoligehude14753/familiar/releases/tag/v0.6.3"><img src="https://img.shields.io/badge/Release-v0.6.3-FFC857?labelColor=493629" alt="Release v0.6.3" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL--3.0-487568?labelColor=493629" alt="License: GPL-3.0" /></a>
  <img src="https://img.shields.io/badge/Platforms-macOS%20%C2%B7%20Windows%20%C2%B7%20Linux%20%C2%B7%20Android%20%C2%B7%20Web-695443" alt="Platforms: macOS, Windows, Linux, Android, Web" />
  <a href="https://familiar.yoliyoli.uk"><img src="https://img.shields.io/badge/Website-familiar.yoliyoli.uk-A54C0B?labelColor=493629" alt="Website: familiar.yoliyoli.uk" /></a>
</p>

<a href="#why-familiar">为什么是 Familiar</a> · <a href="#core-capabilities">核心能力</a> · <a href="#architecture">系统架构</a> · <a href="#download-quick-start">下载与快速上手</a> · <a href="#run-from-source">源码运行</a> · <a href="#privacy-security">隐私与安全</a> · <a href="#faq">常见问题</a> · <a href="#contributing-docs-license">贡献与文档</a>

<img src="docs/readme/hero-zh.webp" width="100%" alt="Familiar 记得你做到哪一步：右侧是今天整理好的 3 份资料和 mili" />

</div>

Familiar 运行在你自己的电脑上，把一台电脑变成本地优先的 **Agent Computer**：把不同 AI 助手的会话按项目整理，接着处理没做完的事，让你在手机上看到进度和结果。Core 用 Python 编写，客户端包括 macOS（SwiftUI）、Windows（Electron）、Android（Compose）与 Web（React + Vite）。项目以 GPL-3.0 开源。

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
      <sub>只读采集 20 个本地 AI 工具的会话，按项目归在一起。可按工具、按电脑关闭读取，也能删除已读内容。</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>可选的主动跟进与审批边界</strong><br /><br />
      <sub>行程提醒、周期性补货、项目动态简报、交付成品。主动消息可以暂停或关闭，对外动作先过审批。</sub>
    </td>
    <td width="25%" align="center" valign="top">
      <strong>多端直连与加密中继</strong><br /><br />
      <sub>同一局域网或 Tailscale 直连；出门在外改走 Noise 端到端加密中继。一台 Core 服务所有设备。</sub>
    </td>
  </tr>
</table>

<a id="core-capabilities"></a>

## 核心能力

### 记忆

<a id="memory"></a>

Familiar 读取 AI 编程与对话工具留在电脑上的本地会话，不改动原文件，把属于同一个项目的对话归在一起，并保留工作状态：做完了什么、停在哪里、下一步接什么。换一个 Agent 继续做时，它可以从这份上下文接手，不用你重讲来龙去脉。

目前支持只读采集 **Claude Code、Codex、Cursor、Antigravity、DSH、Gemini CLI、OpenCode、WorkBuddy、Kimi Code、Cline** 等 **20 个本地 AI 工具**（完整清单与环境变量覆盖定义在 [`core/src/pam/agent_ingest/sources.py`](core/src/pam/agent_ingest/sources.py)，Cursor 的 JSONL 与 IDE 聊天库共用同一个开关）。

<details>
<summary>查看全部 20 个支持读取的本地 AI 工具与路径</summary>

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

- **默认只读。** 读取电脑上实际保存的本地记录，不改原始文件，也不去服务商云端补拉只存在云端的对话。Claude Code、Codex、Cursor 的会话结束回调（hooks）默认不装，只有你明确开启才会写入。只读扫描默认开启。
- **按工具、按设备控制。** 在 **设置 › 数据源** 里，每个工具有读取开关和自己的进度行。同一工具在多台电脑上出现时，每台电脑单独一行，各有开关和进度。关掉开关只停止新读取；删除来源会删掉已读到的内容，以及只从这里得出的记忆。
- **多台电脑汇总到一份记忆。** Core 跑在本机 Mac/Windows 上时直接读本地文件；Core 在别处（例如 Linux 服务器）时，Mac/Windows 客户端只把本地会话的新增部分传给 Core 解析和汇总，同一项目归在一起。Cursor 的 JSONL 会话与 IDE 聊天库服从同一个逻辑开关，关掉一个入口不会让另一个入口继续读。

### 主动性

有值得告诉你的变化时，Familiar 可以先开口。当前产品里的几类场景：

- **行程与日程提醒** — 关注临近的日程，提出具体的下一步，例如饭局撞上机票时问要不要改签；订票、改签、发送之前先问你。
- **周期性补货与跟进** — 按购买间隔、订单和答应过的跟进，在合适的时间提醒。先核实事实；点「先不用」或在聊天里说「这周不买」会记下来，明确「不再提醒」才长期收起。
- **项目与工具动态简报** — 定时简报和动态关注你追踪的项目、工具与话题，附上来源链接。可以在聊天里展开某条变化，问它会不会影响当前版本。
- **交付成品** — 会议纪要、访谈简报、客户版周报、短片这类成品可以在后台备好，作为文件交付。改动发生在副本或新文件里，是否合回原项目由你决定。

主动消息在 **设置 › 主动消息** 里可开关、暂停和细调：条数（少 / 正常 / 多，滚动 24 小时超出的先存着、之后合成一条发，紧急的照常送达）、安静时段、来源开关、类别开关，以及「你说过不要的事」清单；点 👎 会让对应细类冷却。付费 API Key 和朋友分享的算力默认不用于后台任务，需要你明确打开。对外发送、拨号、付款、下单、移除设备、安装引擎、危险命令等有后果的动作，仍然先走审批卡再执行。

### 跨设备与算力

<img src="docs/readme/devices-zh.webp" width="100%" alt="电脑接着做，手机上看结果：mili 站在主机上，桌面、笔记本和手机显示同一份整理好的三件事" />

**一台 Agent Computer，多块屏幕。** Core 是常驻服务，管理会话、记忆、定时任务、审批和文件。各端连到同一台 Core：

- **局域网 / Tailscale 直连** — 同一网络内的设备直接和 Core 通信。
- **Noise 端到端加密中继** — 出门在外又没有公网入口时，由中继转发 Noise 密文。中继看不到明文、令牌和文件，客户端钉住 Core 公钥。想自建中继见 [`relay/`](relay/) 与 [`docs/self-host-relay.md`](docs/self-host-relay.md)。

**模型跑在哪里，可以单独选择。** 运行 Core 和运行模型是两件事：

- **本地模型** — 自动发现本机或局域网上的 Ollama、LM Studio、vLLM、llama.cpp、SGLang 等 OpenAI 兼容引擎。硬件满足条件时可以在设置里安装推理引擎；已经跑着 Ollama 或 LM Studio 的话，在 **设置 › 模型** 里一键接上。
- **自己的 API Key** — 添加 OpenAI、Anthropic、DeepSeek、OpenRouter 或任意兼容端点。多个来源按优先级排列、自动兜底；自定义来源可用 **从上游获取** 调用 `<base_url>/models` 拉取服务商的实时模型清单再勾选。密钥在本机封存，日志和导出中会遮盖。
- **朋友共享的算力** — 生成一条算力链接发给朋友。一条链接只给一台设备用；可设每日与总量额度、有效期（30 天或长期）、成员数和并发，随时收回整条链接或把某个人移出去。接收方不会加入你的 Familiar，看不到你的聊天、记忆和文件；请求经共享通道转到你的机器上，所以你的服务器能看到请求内容。后台工作默认不用共享算力，打开后才用。
- **年度 AI 使用回顾** — 问「用量」可以看今年各工具的 token、估算费用和覆盖情况；也可以生成一份自包含的竖版五屏 HTML 年报（Year in Review），统计 Familiar 自己和当前允许读取的其他 AI 工具记录。它遵守来源开关、屏蔽目录、遗忘词和敏感记忆；未知模型保留 token 数，不编造价格。可生成只读分享链接，之后也能撤销。

<a id="architecture"></a>

## 系统架构

Core 在每个数据目录上是单写者 Python 服务（`core.lock`）。状态保存在 SQLite 和受 git 管理的工作区里，通过有序事件流支持断线续推，模型调用经统一路由分发。客户端不直接调用模型服务商，只通过 HTTP/WebSocket 或加密的 `/v1/noise` 通道和 Core 通信。

```mermaid
flowchart TB
  subgraph clients["客户端"]
    mac["macOS · SwiftUI"]
    win["Windows · Electron"]
    android["Android · Compose"]
    web["Web · React SPA"]
  end

  subgraph transport["传输层"]
    direct["LAN / Tailscale 直连"]
    relay["Noise 端到端加密中继"]
  end

  subgraph core["pam-core · Python"]
    gateway["Gateway · HTTP / WebSocket / Noise"]
    memory["Memory · SQLite · 工作区"]
    ingest["Agent Ingest · 只读"]
    scheduler["调度器 · 任务 · 主动消息"]
    approval["工具审批 · 权限"]
    router["模型路由"]
  end

  subgraph upstream["模型与工具"]
    local["本地 Ollama / LM Studio"]
    byo["外部 API 来源"]
    shared["共享算力"]
    tools["设备工具 · 文件 · 浏览器"]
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
  tools -.->|设备命令| mac
  tools -.->|设备命令| android
```

### Monorepo 目录

| 路径 | 内容 |
| :--- | :--- |
| [`core/`](core/) | Python Agent Core：HTTP/WebSocket 网关、Agent 循环、工具、记忆、数据采集、调度、审批、模型路由、年度报告。开发说明见 [`core/README.md`](core/README.md)。 |
| [`web/`](web/) | React 19 + Vite 8 单页应用，供浏览器和桌面壳使用。`npm run build:zh` 输出 `web/dist`，`npm run build:en` 输出 `web/dist-en`。 |
| [`macos/`](macos/) | SwiftUI macOS 应用、本机 Core 安装器与 launchd 服务、Noise 客户端、电脑操作工具、听写。 |
| [`windows/`](windows/) | Electron Windows 应用、本机 Core 看护、NSIS 安装包、Linux `.deb` / AppImage 构建脚本。 |
| [`android/`](android/) | Kotlin + Compose Android 应用、设备节点工具、手机操作、无障碍服务、后台助手。 |
| [`cli/`](cli/) | `@yoliyoli/familiar` Node CLI：安装、卸载、owner 恢复命令。见 [`cli/README.md`](cli/README.md)。 |
| [`relay/`](relay/) | Cloudflare Worker + Durable Object 的 Noise 中继与共享算力中继。 |
| [`proto/`](proto/) | 客户端 ↔ Core 协议约定、跨端共享 JSON 用例与生成表。见 [`proto/CONTRACT.md`](proto/CONTRACT.md)。 |
| [`ops/`](ops/) | 部署、发版、备份、CI 棘轮、监控与迁移脚本。 |
| [`docs/`](docs/) | 功能索引、设计文档、使用手册与架构记录。入口见 [`docs/features/README.md`](docs/features/README.md)。 |

<a id="download-quick-start"></a>

## 下载与快速上手

### 平台支持与下载（v0.6.3）

**[GitHub Releases · v0.6.3](https://github.com/yoligehude14753/familiar/releases/tag/v0.6.3)** · **[SHA256SUMS-v0.6.3.txt](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/SHA256SUMS-v0.6.3.txt)** · **[官网下载页](https://familiar.yoliyoli.uk/download)**

| 平台 | 系统要求 | 下载 / 运行方式 |
| :--- | :--- | :--- |
| macOS · Apple 芯片 | macOS 14 起，arm64（没有 Intel 版） | [Familiar-zh-v0.6.3.app.zip](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-zh-v0.6.3.app.zip)：中文版，Developer ID 签名，尚未通过 Apple 公证。英文版在官网下载页发布，也可以从源码构建。 |
| Windows x64 | Windows 10 或 11，x64 | 中文：[Familiar-windows-zh-v0.6.3.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-windows-zh-v0.6.3.exe) · 英文：[Familiar-windows-en-v0.6.3.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-windows-en-v0.6.3.exe)。离线首装包，未签名。 |
| Linux x64 | x64 Linux 主机、`curl` 和 `python3`、内存 1 GB 以上、可用磁盘 5 GB 以上，systemd 可选 | v0.6.3 GitHub Release 未附 `.deb` / `.AppImage`。用 [路径 B](#download-quick-start) 的服务器安装脚本作为常开主机运行（没有 systemd 时加 `-- --no-systemd`），或按下方源码运行 Core。 |
| Android 10+ | Android 10 起，ARM64 | CN：[Familiar-android-cn-v0.6.3.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-android-cn-v0.6.3.apk) · Global：[Familiar-android-global-v0.6.3.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/Familiar-android-global-v0.6.3.apk)。两个渠道包名不同，选一个渠道使用。 |
| iPhone | iOS Safari（网页版） | 没有独立 App。用 Safari 打开你的 Familiar 地址聊天；读不到其他 App 的通知，也不接收系统推送。 |
| Web | 现代浏览器 | Core 在 `http://<host>:18810` 托管前端，中文用 `web/dist`，英文用 `web/dist-en`。 |

<details>
<summary>如何用 SHA256SUMS-v0.6.3.txt 校验下载文件</summary>

先从当前 Release 下载同名清单 [SHA256SUMS-v0.6.3.txt](https://github.com/yoligehude14753/familiar/releases/download/v0.6.3/SHA256SUMS-v0.6.3.txt)，再计算本地安装包哈希并与清单逐位比对（不一致请勿安装）：

macOS / Linux：

```bash
shasum -a 256 Familiar-zh-v0.6.3.app.zip
# 或：sha256sum Familiar-zh-v0.6.3.app.zip
```

Windows PowerShell：

```powershell
Get-FileHash .\Familiar-windows-zh-v0.6.3.exe -Algorithm SHA256
```

</details>

安装说明：

- **macOS**：解压后把 Familiar 拖进「应用程序」并打开。应用已用 Developer ID 签名，尚未通过 Apple 公证；macOS 15 在 系统设置 › 隐私与安全性 里点「仍要打开」，macOS 14 在 Familiar 上右键 › 打开。
- **Windows**：运行安装程序。安装包未签名，SmartScreen 可能提示风险；先核对文件哈希和来源，再选「更多信息」›「仍要运行」。
- **Android**：按系统提示允许从浏览器或文件管理器安装。固定使用一个渠道，CN 与 Global 不能互相覆盖升级。

### 路径 A：把桌面端设成 Agent Computer

1. 从上面的表格安装 macOS 或 Windows 版 Familiar 并打开。
2. 首屏点 **将这台电脑设为我的 Agent Computer**。Familiar 会在本机准备并启动 Core（端口 `18820`，数据目录 `~/.pam-solo`，Windows 为 `%USERPROFILE%\.pam-solo`）。本机在跑的 Ollama 或 LM Studio 会自动接上；否则到 **设置 › 模型** 添加 API Key、本地引擎或朋友的算力链接。
3. 在 Familiar 打开 **设置 › 设备 › 添加手机或电脑**。Android 首屏点 **扫码加入** 扫二维码；另一台电脑（或浏览器）点 **连接我已有的 Agent Computer** 粘贴加入链接。加入链接默认 24 小时有效、只能用一次，每台设备各用一条。
4. 要让后台任务继续跑，电脑保持唤醒、Core 保持运行。电脑休眠时任务会暂停；需要一台常开的机器，就用路径 B。

### 路径 B：在常开的 Linux 或 Mac 主机上自托管 Core

**服务器一键安装（Linux x64，带 systemd）：**

```bash
curl -fsSL https://familiar.yoliyoli.uk/install | bash
```

安装脚本创建代码目录 `~/pam-own` 和数据目录 `~/.pam-own`，启动 `pam-core-own.service` 用户服务（没有 systemd 时用 `bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" -- --no-systemd`），并打印第一台设备的二维码和加入链接。之后：

```bash
# 看正在运行的 Core 和模型来源状态
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup status

# 为每台新设备生成一条加入链接（默认 24 小时、一次性）
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own pair
```

`pam pair` 在终端打印二维码和 `familiar://join#...` 加入链接；`--ttl <秒>` 可设 60–86400，`--no-qr` 只打印链接，`--link-only` 只输出一行供脚本使用。Android 用 Familiar 扫码，桌面端或浏览器首屏粘贴链接。接模型可以在 **设置 › 模型** 里做，也可以用命令：

```bash
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup autosetup
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup discover --lan
~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup adopt http://<主机>:<端口>
```

Mac mini 可以安装 Mac 版并选 **将这台电脑设为我的 Agent Computer**，角色相同；无界面的 Mac 或自定义部署可以按下一节从源码运行 Core。要在外面访问，至少保留一条可达入口：局域网 / Tailscale、公网隧道或中继。

<a id="run-from-source"></a>

## 源码运行与本地开发

前置条件：Git、**Python 3.12+**、[uv](https://docs.astral.sh/uv/)、**Node.js 22** 与 npm。可选：Ollama 或 LM Studio（本地模型）；Android Studio / JDK / Android SDK（Android）；Xcode（macOS）；Node 22 与 Electron 工具链（Windows）。

### 构建前端并启动 Core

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

打开 <http://127.0.0.1:18810>。相对路径的 `--web-dir` 从仓库根目录解析，所以写 `web/dist` 或 `web/dist-en`（不要写 `../web/dist`）。新数据目录的 `[auth] auto_login` 默认是 `false`：粘贴一条 `pam pair` 生成的一次性加入链接进入即可；只在本机做浏览器开发时，也可以在启动 `pam serve` 前把 `~/.pam/config.toml` 的 `[auth]` 下改成 `auto_login = true`，同时保持 `--host 127.0.0.1`。

在另一个终端生成加入链接（运行中的 Core 会处理这条命令），把它粘进 Web 首次页面：

```bash
cd core
uv run pam pair
# 可选：uv run pam pair --no-qr --ttl 3600
```

接模型时打开 **设置 › 模型**（本地引擎、API Key 或算力链接），也可以问运行中的 Core：

```bash
cd core
uv run pam setup status
```

需要带热更新的浏览器开发服务器时，先按上面启动 Core，再让 Vite 连它：

```bash
cd web
PAM_CORE=http://127.0.0.1:18810 npm run dev     # 中文界面；英文用 npm run dev:en
```

### 常用命令

| 区域 | 命令 | 说明 |
| :--- | :--- | :--- |
| Core 全量测试 | `scripts/test_all.sh` | 在仓库根运行；用脚本里的 fd 上限包装跑假模型 Core 测试。 |
| Core 单测 | `cd core && uv run pytest -q tests/test_agent_ingest.py` | 可加 `-k <名字>` 缩小范围。 |
| Core 模型检查 | `cd core && uv run pam setup status` | 需要 Core 正在运行；另有 `setup autosetup`、`setup discover --lan`、`setup adopt <url>`。 |
| Web 测试 | `cd web && npm test` | 跑 `web/test/run_all.sh`；需要 `web/node_modules`。 |
| Web 检查 | `cd web && npm run check:i18n && npm run check:bundle` | i18n 与包体积检查。 |
| CLI 测试 | `cd cli && npm test` | Node 18+；使用假 HOME 和假服务。 |
| macOS 构建 | `macos/scripts/build_app.sh --locale zh` | 也支持 `--locale en`；需要 macOS/Xcode。 |
| Windows 构建 | `cd windows && npm ci && npm run build` | 打包用 `npm run dist`；Linux 包用 `npm run dist:linux`。 |
| Android 测试 / 构建 | `cd android && ./gradlew testCnDebugUnitTest` | 发布 APK 用 `./gradlew assembleCnRelease assembleGlobalRelease`。 |
| 端到端测试 | `scripts/test_all.sh e2e` | 需要真实模型来源；e2e 启动前会先检查。 |

<a id="privacy-security"></a>

## 隐私、安全与信任边界

| 边界 | 事实 | 控制与查看位置 |
| :--- | :--- | :--- |
| **数据落盘** | 默认数据目录是 `~/.pam`（`--data-dir` 或 `$PAM_HOME` 可覆盖）。桌面本机核用 `~/.pam-solo`（Windows 为 `%USERPROFILE%\.pam-solo`）；服务器一键安装用 `~/.pam-own`。同一个数据目录同一时间只允许一个 Core 进程（`core.lock`）。 | 备份数据目录；在 **设置 › 数据控制** 导出、恢复和重置。导出包不含登录令牌和设备凭据，会遮盖识别出的密码和 API Key。模型 API Key 用本机密钥文件封存（`<data_dir>/secrets/models.seal`，权限 0600），换主机后要重新填写。 |
| **本地会话采集** | 只读取[支持列表](#memory)里的本地会话文件，不改原文件，也不去云端拉取只在服务商处保存的历史。会话结束回调默认不装。 | **设置 › 数据源**：按工具开关、每台电脑各自的开关与进度、**删除读到的内容**。删除会一起去掉只从该来源得出的记忆。 |
| **传输** | 设备优先走局域网 / Tailscale 直连；远程连接走 Noise（`Noise_XX_25519_AESGCM_SHA256`，`/v1/noise`），客户端钉住 Core 公钥。中继只转发密文，看不到明文、令牌和文件。Core 拒绝监听 `0.0.0.0`。加入链接一次性、默认 24 小时有效，设备绑定一台 Core 的 `host_id`。 | **设置 › 设备** 添加或移除设备，每台设备有自己的凭据。自建中继见 [`relay/`](relay/)，地址配置说明见 [`docs/self-host-relay.md`](docs/self-host-relay.md)。 |
| **工具审批与权限** | 对外发送、付款、拨号、移除设备、安装引擎或改系统服务、危险命令、在工作区外执行，都会先出审批卡。卡上可允许一次、按范围长期允许或拒绝；付款每笔一张卡；无人值守时先挂起，不会静默放行。模型不能给自己的验收规则放行。 | 聊天里的审批卡、**设置 › 权限**（记住的选择、任务内授权、撤销），以及原生能力的系统权限（例如 macOS 原生 App 里的每次询问 / 始终允许 / 始终拒绝）。 |
| **外部模型 API** | 添加 API 服务商后，任务所需的上下文（对话片段、附件、工具结果）会发给该服务商。密钥留在 Core 主机上封存，日志和导出中遮盖；多个来源按顺序兜底。 | **设置 › 模型** 添加、测试、调整顺序、停用或移除来源。**后台也用付费 key** 默认关闭、首次会询问，可设每日上限。 |
| **共享算力** | 朋友的算力链接把请求经共享中继送到分享方机器上跑模型。分享方的服务器技术上能看到请求内容；分享方看不到你的聊天、记忆和文件，也不会加入你的 Familiar。后台任务默认不用共享算力，打开后才用。 | **设置 › 模型 › 分享我的算力** 生成链接、设额度 / 有效期 / 并发 / 成员并随时收回；移除来源即可停止使用。只用你信任的人分享的算力。 |

具体到你的部署，仍要按实际数据流判断：外部模型服务商、自建中继或共享算力的主机都在你的机器之外，运营方能看到它收到的内容。发送敏感资料前，先检查模型来源、中继和共享设置。

<a id="faq"></a>

## 常见问题

**我的电脑和手机能用吗？**

桌面版支持 Apple 芯片的 Mac（macOS 14 起）、Windows 10 或 11（x64）和 Linux（x64）。手机需要连上运行 Familiar 的电脑：Android 10 及以上（ARM64）可装客户端；iPhone 用 Safari 聊天（没有独立 App，也读不到其他 App 的通知）；Web 版可在现代浏览器里使用。

**Familiar 会读哪些 AI 对话？**

安装后，Familiar 默认读取 Claude Code、Codex、Antigravity 等工具保存在电脑上的会话，完整 20 个工具见[上方表格](#memory)。它不改动原记录，也不读只存在服务商云端的历史。在 **设置 › 数据源** 里可以按工具关闭读取（同一工具在多台电脑上时可再按电脑关闭），也可以删除已读内容。会话结束回调默认不装，需要你明确开启。

**电脑跑不动大模型怎么办？**

可以接入外部模型 API，或使用朋友分享的算力。想在本机跑模型，可以在 **设置 › 模型** 里检查电脑配置，也可以接入已有的 Ollama 或 LM Studio；硬件满足条件时设置里会提供安装推理引擎的入口。自定义 API 来源可以用 **从上游获取** 拉取服务商的模型清单。

**聊天和文件存在哪里？谁能看到？**

聊天、记忆和文件保存在你选择的电脑或服务器上（按运行方式分别是 `~/.pam`、`~/.pam-solo` 或 `~/.pam-own`）。使用外部模型时，服务商会收到任务所需的内容；使用共享算力时，分享方的服务器也能看到请求内容。Noise 中继只转发密文。完整说明见[隐私、安全与信任边界](#privacy-security)。

**能不能不用官网和中继，完全自托管？**

可以。Core 在 [`core/`](core/)，可以跑在自己的 Linux 或 Mac 主机上，设备可经局域网或 Tailscale 直连。官网和中继地址都是可配置项，没有写死在代码里；自建中继和共享算力中继见 [`docs/self-host-relay.md`](docs/self-host-relay.md)。也可以按上面的源码运行方式直接启动 Core。

**换主机或换到另一台电脑怎么做？**

一台 Core 拥有一份数据。先在旧主机的 **设置 › 数据控制 › 下载你的数据** 导出，在新主机恢复这份数据，再在新主机生成新的加入链接，逐台接入设备。导出会遮盖 API Key，也不含登录令牌和设备凭据，所以迁移后要重填模型密钥并重新连接设备。客户端钉住 Core 的 `host_id`，加入另一台 Familiar 前会先询问，不会静默切换主机。

<a id="contributing-docs-license"></a>

## 贡献、文档与许可证

**贡献。** 欢迎在 [GitHub 仓库](https://github.com/yoligehude14753/familiar) 提交 Issue、想法和 Pull Request。较大的改动建议先开 Issue 讨论范围和设计，再写代码。报告问题时附上平台、Familiar 版本、复现步骤、预期与实际结果，以及相关测试输出。示例使用虚构数据；不要贴密钥、私人对话或未脱敏日志。改动后跑对应测试：Core 用 `scripts/test_all.sh`，Web 用 `cd web && npm test`，客户端用上表里的构建/测试命令。

**安全漏洞。** 不要在公开 Issue 里报告安全漏洞。请通过 GitHub（[@yoligehude14753](https://github.com/yoligehude14753)）的私下渠道联系维护者；如果仓库启用了 GitHub 的私下漏洞报告，也可以走该入口。说明受影响版本、平台、影响和最小复现步骤，不要附带真实凭据或用户数据。

**文档。**

| 文档 | 内容 |
| :--- | :--- |
| [`core/README.md`](core/README.md) | Core 命令、模块结构、部署、备份、OTA 与验证方式。 |
| [`proto/CONTRACT.md`](proto/CONTRACT.md) | 客户端 ↔ Core 协议：登录、WebSocket/RPC、Noise、HTTP 路由、事件与数据结构。 |
| [`docs/features/README.md`](docs/features/README.md) | 功能索引：每项能力是什么、代码和设计在哪、已知限制。 |
| [`ARCHITECTURE_FEATURE_LEDGER.md`](ARCHITECTURE_FEATURE_LEDGER.md) | 当前架构与功能现状、决策和证据边界。 |
| [`DESIGN_SYSTEM.md`](DESIGN_SYSTEM.md) | 视觉设计系统、设计变量、图标与动效规则。 |
| [`CHANGELOG.md`](CHANGELOG.md) | 各版本用户可见变化与未发布队列。 |

**许可证。** Familiar 以 [GNU 通用公共许可证 v3.0](LICENSE) 开源。第三方组件、提示词、图标和素材及其各自许可证列在 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

---

<p align="center">
  <strong>Familiar</strong> · <a href="https://familiar.yoliyoli.uk">familiar.yoliyoli.uk</a> · <a href="#download-quick-start">下载 v0.6.3 ↑</a>
</p>

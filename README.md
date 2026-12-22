<h1 align="center">Familiar</h1>

<p align="center">
  <strong>接过去，一路跟到办完的个人 Agent</strong><br>
  The personal agent that takes a task and follows it through.
</p>

<p align="center">
  <a href="https://github.com/yoligehude14753/familiar/releases/tag/v0.6.1"><img alt="Release v0.6.1" src="https://img.shields.io/badge/Release-v0.6.1-F2B84B"></a>
  <a href="LICENSE"><img alt="License GPL-3.0" src="https://img.shields.io/badge/License-GPL--3.0-417C6C"></a>
  <img alt="macOS · Windows · Android" src="https://img.shields.io/badge/Platforms-macOS%20%7C%20Windows%20%7C%20Android-525866">
</p>

<p align="center">
  <a href="#下载与安装">下载安装</a> · <a href="#信息摄取与-2026-年终总结">2026 年终总结</a> · <a href="#从源码开始">从源码开始</a> · <a href="docs/features/README.md">功能索引</a>
</p>

Familiar 把你自己的电脑变成一台**本地优先的个人 Agent Computer**。你选择在哪里运行它、接入哪个模型、开放哪些工具和目录。macOS、Windows 和 Android 都可以连接同一个 Core，接着上次的进度办事。

比如，你可以在电脑上交代一句：

> 每个工作日早上九点，整理我关注的几个开源项目的新版本。列出可能影响我的变化，附上原文链接，放进动态。

只要 Core 在运行，定时任务就能按计划执行。出门后，你可以在手机上看简报、追问某条变化，或查看这次任务的运行记录。需要你批准的操作，会在执行前交给你决定。

如果一件事需要反复跟进、跨设备处理，或最后要交付一份文件，Familiar 能把对话、执行记录和产物留在一起。它的工作范围也不限于代码仓库。

## 下载与安装

**v0.6.1 是 Familiar 正式开源的起点。** 以下为本版提供的首装文件，可在 [Releases · v0.6.1](https://github.com/yoligehude14753/familiar/releases/tag/v0.6.1) 下载，并在发布说明中核对 SHA-256 与安装说明。

| 平台 | 版本 | 文件名 |
| :--- | :--- | :--- |
| Windows x64 | 中文 · seed | `Familiar-windows-zh-v0.6.1.exe` |
| Windows x64 | English · seed | `Familiar-windows-en-v0.6.1.exe` |
| macOS · Apple Silicon | 中文 · 已签名 | `Familiar-zh-v0.6.1.app.zip` |
| Android 10+ | CN · release | `Familiar-android-cn-v0.6.1.apk` |
| Android 10+ | Global · release | `Familiar-android-global-v0.6.1.apk` |

- **Windows**：seed 安装包内含 Core 运行时，适合首次安装。安装包未签名，SmartScreen 可能提示风险。请先核对 SHA-256，再决定是否运行。
- **macOS**：解压后将 Familiar 拖到「应用程序」。应用已用 Developer ID 签名，未经过 Apple 公证，系统可能提示或阻止打开。
- **Android**：按渠道选择一个 APK。CN（`dev.yoli.pam`）和 Global（`dev.yoli.pam.global`）包名不同，请勿混装，也不要跨渠道覆盖升级。

在 Windows PowerShell 中校验中文安装包：

```powershell
Get-FileHash .\Familiar-windows-zh-v0.6.1.exe -Algorithm SHA256
```

将输出与发布页上**同名文件**的校验值逐位比对。来源不明或校验不符时，请停止安装。

首次使用时，先在电脑上启动本机 Core，或连接你已部署的 Core。配置好模型来源后，试着发起一次对话，再让手机扫码连接同一台 Agent Computer。

## Familiar 能做什么

- **从对话到目标**：把长期事项放进目标，跟踪进展和关联任务。临时问题可以另开旁聊，不打断主线。
- **定时执行，回看结果**：让 Core 定期整理简报，把结果同步到动态。可以沿着来源继续讨论，也可以查看任务历史、预览生成的文件。
- **实际调用工具**：在授权范围内读写文件、操作浏览器或调用已连接设备的能力。遇到审批请求，可以检查参数、批准或拒绝。
- **记忆与人格**：在本地管理长期记忆，调整助手的名字和表达偏好。小鸡 mili 有自己的蛋壳衣橱，可以按心情每日换装，也可以由你手选并跨端同步。
- **选择模型来源**：接入本机运行的模型服务，或配置远程模型提供方。可以查看来源的可用状态，按需切换。运行本机 Core 不等于模型也在本机推理。
- **多端与自托管**：Core 可以留在日常使用的电脑上，也可以部署到自己管理的常在线主机。设备可以直连，网络条件受限时可配置中继。

| 在聊天中审阅待发送的内容 | 在动态中展开来源、继续讨论 |
| :---: | :---: |
| ![聊天中的消息发送审批卡与授权选项](web/screenshots/v2/07-chat-approval-decision-menu.jpg) | ![展开的动态卡片与信息来源](web/screenshots/v2/18-feed-expanded-sources-why-love.jpg) |

以上为早期 Web 界面截图，使用示例数据。当前版本的助手形象与配色见[设计系统](DESIGN_SYSTEM.md)。

## 信息摄取与 2026 年终总结

这一年，你在哪些项目上花了最多精力？最忙的那天，你和几个不同的 AI 工具一起工作过？

Familiar 可以从 **12+ 种本地 AI 工具来源**读取已有记录，包括 Claude Code、Codex、DSH（DeepSeek Harness）、Cursor、Qoder、WorkBuddy 和 Gemini CLI 等。你可以先查用量，再决定是否制作完整年报。

### 从本机记录到五屏年报

1. **选择范围。** 开启想纳入的来源，检查目录授权和排除项。扫描以本机能读取的记录为准，不代表服务商账户的全部历史。
2. **先看统计。** 在聊天里问「我在 2026 年用了多少 AI？」查看可统计的活跃天数、对话、项目和用量。不同工具保留的字段可能不同。
3. **确认生成。** 说「生成我的 2026 年终总结」，确认后即可预览一份自包含的五屏 HTML 年报。可以保存文件，离线打开阅读。
4. **换个视角。** 用四种视角重新解读同一组年度事实，看看收官海报上的年度称号和短评有什么不同。选好后再决定是否分享。

**怎样处理不完整的数据？** 有些工具只上报部分模型调用的用量。Familiar 区分已记录与缺失的部分，不把缺失的 Token 补成完整账单，也不把无法定价的模型算成免费。费用估算不能替代服务商账单。

以 WorkBuddy 为例，年报分别统计人的请求和模型调用：一句话可能触发多次调用。年报还收录了 Wake 所列的 **24 款 Agent 品牌标识**，方便辨认工具。图标覆盖范围与可读取的数据来源是两份不同的清单。

分享前请检查项目名、原话和其他可能识别个人的信息。可以撤销已生成的分享链接，但无法收回他人已保存的文件或截图。

[支持的来源与路径](core/src/pam/agent_ingest/sources.py) · [年报实现](core/src/pam/annual_report/) · [隐私检查](core/src/pam/annual_report/privacy.py)

## 架构一览

```text
macOS / Windows 桌面壳 + Web 界面      Android 原生客户端
                └───────────┬───────────┘
                       直连或中继
                            ↓
                 你的 Core（本机或自托管）
                 ├── 模型 → 本机引擎 / 远程服务
                 ├── 工具 → 权限检查与审批 → 文件、浏览器、设备
                 └── 本地数据 → 会话、记忆、任务、产物
```

客户端负责交互和设备侧能力，Core 负责调度、模型调用与状态保存。关闭客户端后，如果需要继续执行后台任务，请保持 Core 主机运行并确保所需工具可用。

| 目录 | 内容 |
| :--- | :--- |
| [core/src/pam/](core/src/pam/) | Python Agent Core、网关、任务、记忆、工具与年报 |
| [web/](web/) | React / Vite 界面与年报查看器 |
| [macos/](macos/) | SwiftUI 桌面应用与系统集成 |
| [windows/](windows/) | Electron 桌面应用与安装包构建 |
| [android/](android/) | Kotlin / Compose 客户端与设备侧工具 |
| [proto/](proto/) | 客户端和 Core 的[接口契约](proto/CONTRACT.md) |
| [docs/](docs/) | 功能索引、设计与开发文档 |

## 从源码开始

只想体验对话和任务，可以先运行 Web 与 Core，不必构建所有客户端。

```bash
git clone https://github.com/yoligehude14753/familiar.git
cd familiar
```

准备 Python 3.12+、uv、Node.js 和 npm。依赖以 [Core 项目配置](core/pyproject.toml)、[uv.lock](core/uv.lock) 和各端的 `package-lock.json` 为准。以下各段命令均从仓库根目录开始。

### 1. 构建 Web

```bash
cd web
npm ci
npm run build
```

默认生成中文界面 `web/dist`。开发时可用 `npm run dev`，英文构建使用 `npm run build:en`。

### 2. 启动本机 Core

```bash
cd core
uv sync
uv run pam init
uv run pam owner set-passphrase
uv run pam serve --host 127.0.0.1 --port 18810 --web-dir ../web/dist
```

打开 <http://127.0.0.1:18810>，用刚设置的口令登录并配置模型。该示例只监听本机，不对外开放。可在另一个终端进入 `core/`，运行 `uv run pam setup status` 检查模型来源。

### 3. 按需构建客户端

**macOS** · 安装 Xcode 与 Swift 工具链。以下使用本地临时签名，不是发布签名。

```bash
PAM_SIGN_IDENTITY=- bash macos/scripts/build_app.sh --profile open --locale zh debug
```

**Windows** · 使用 Node.js 编译 Electron 壳。制作 x64 安装包还需要目标平台的 uv，跨平台构建要求见[打包脚本](windows/scripts/build_win.mjs)。

```bash
cd windows
npm ci
npm run build
node scripts/build_win.mjs --profile open --locale zh
```

桌面打包示例未嵌入运行时种子。制作 seed 首装包时，按 [macOS 脚本](macos/scripts/build_app.sh) 或 Windows 打包脚本的说明传入 `--seed` 和对应平台的运行时归档。

**Android** · 准备 JDK 17 和 Android SDK（compileSdk 36），使用仓库内的 Gradle Wrapper。下面构建本地调试包，不需要发布密钥。

```bash
cd android
BUILD=$(( ($(git log -1 --format=%ct) - 1767225600) / 60 ))
./gradlew -PpamBuild="$BUILD" assembleCnDebug
```

### 定向测试

例如，修改信息摄取或年报分享逻辑后，可以单独运行相关测试：

```bash
cd core
uv run pytest -q tests/test_agent_ingest.py tests/test_annual_report_relay_share.py
```

## 隐私与安全

- **先确认数据在哪台机器上。** Core 默认将数据保存在运行它的主机上（通常为 `~/.pam`）。连接远端 Core 时，这台主机不是你手里的手机或电脑。
- **只开放任务所需的范围。** 按需授权数据源、目录与设备权限。工具按配置分级处理，可以放行、要求审批或拒绝。对外发送和修改文件前，请核对目标与内容。
- **检查哪些内容会离开本机。** 使用远程模型时，请求中所需的上下文可能发往提供方。启用中继、远程工具或公开分享前，请确认服务配置与数据边界。
- **核实关键结果。** 模型可能出错。请自行评估安装包来源、模型服务条款与费用，并为重要数据保留备份。

## 文档导航

[更新日志](CHANGELOG.md) · [架构与功能现状](ARCHITECTURE_FEATURE_LEDGER.md) · [设计系统](DESIGN_SYSTEM.md) · [文档目录](docs/) · [Core 运行说明](core/README.md)

## 贡献与安全反馈

欢迎通过 [Issues](https://github.com/yoligehude14753/familiar/issues) 报告问题或提出建议，也欢迎提交 Pull Request。较大的改动请先开 Issue 讨论范围和设计。

请附上复现步骤、平台、版本和相关测试结果。提交前移除密钥、令牌、个人会话、真实年报和未经脱敏的日志。

发现安全漏洞时，请通过 GitHub 私下联系维护者，不要在公开 Issue 中披露敏感细节。

## 许可证与致谢

Familiar 以 [GNU GPL-3.0](LICENSE) 开源。第三方组件与素材遵循各自的许可，相关商标归各自权利人所有。详见[第三方声明](THIRD_PARTY_NOTICES.md)。

感谢 Wake 和 lobe-icons 等项目为年报品牌标识提供的参考与素材。各图标的来源、许可说明和处理方式见[品牌标识记录](core/src/pam/annual_report/brand_marks.py)。

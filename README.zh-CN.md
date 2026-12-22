<div align="center">

[English](README.md) · **简体中文**

<img src="web/public/mili/icon.png" width="96" alt="Familiar 的小黄鸡 mili，穿着白色蛋壳">

# Familiar

**接手你忙到一半的事，一路跟到办完的个人 Agent。**

<p>
  <a href="https://github.com/yoligehude14753/familiar/releases/tag/v0.6.1"><img alt="Release v0.6.1" src="https://img.shields.io/badge/Release-v0.6.1-F2B84B"></a>
  <a href="LICENSE"><img alt="GPL-3.0" src="https://img.shields.io/badge/License-GPL--3.0-417C6C"></a>
  <img alt="macOS · Windows · Android" src="https://img.shields.io/badge/macOS%20%C2%B7%20Windows%20%C2%B7%20Android-574638">
</p>

Familiar 在你自己的电脑上运行。它能接着你和其他 AI 助手做过的工作往下做，<br>
有了新进展，帮你把材料备好。出门后，拿起手机就能接着聊。

**[下载 Familiar →](https://github.com/yoligehude14753/familiar/releases/tag/v0.6.1)**

[看看它能做什么](#它能做什么) · [选择安装包](#下载与安装) · [从源码开始](#从源码开始)

<img src="docs/readme/hero.webp" width="100%" alt="mili 站在书桌旁，陪你从几份访谈笔记里挑出值得先试的场景">

<sub>本页为 Familiar 产品概念插画，展示 mili 和你一起工作的情景。</sub>

</div>

<table>
  <tr>
    <td width="33%" valign="top">
      <strong>换个助手，不用从头讲</strong>
      <p>选好允许读取的会话，让 Familiar 顺着上次的决定，接着做下一步。</p>
    </td>
    <td width="33%" valign="top">
      <strong>离开书桌，事情照办</strong>
      <p>电脑继续跑任务。手机连上同一个 Core，就能看进度、改草稿。</p>
    </td>
    <td width="33%" valign="top">
      <strong>到了关键一步，等你点头</strong>
      <p>把发送消息等操作设为需要审批，先看发给谁、发什么，再决定。</p>
    </td>
  </tr>
</table>

## 它能做什么

### 接手别的 AI 助手做了一半的工作

<table>
  <tr>
    <td width="55%">
      <img src="docs/readme/desk-cards.webp" width="100%" alt="mili 翻出四位受访者的岗位记录，发现他们都来自技术团队">
    </td>
    <td width="45%" valign="middle">
      <p><strong>「这四位受访者，能代表所有用户吗？」</strong></p>
      <p>访谈笔记在一个助手里，试点方案在另一个助手里。让 Familiar 对照两边的记录，就能看出这次访谈漏了谁。</p>
      <p>四位都在技术岗位。下一轮，不妨找每天要用这套系统接单的同事聊聊。</p>
    </td>
  </tr>
</table>

Familiar 可以读取 Claude Code、Codex、Cursor、Gemini CLI 等助手留在本机的会话记录。
你可以逐个开启来源，指定允许访问的目录，排除不想带进来的项目。

它能接上的，是这些目录里实际保存的记录，不包括只在服务商云端留存的对话。
查看[支持的来源与路径](core/src/pam/agent_ingest/sources.py)。

### 从电脑到手机，接着同一段对话

<table>
  <tr>
    <td width="45%" valign="middle">
      <p><strong>「对外那份明细，成本价删了吗？」</strong></p>
      <p>出门前，你让 Familiar 另存一份明细。路上想起还有一列要核对，直接在手机上问就好。</p>
      <p>可以接着让它对照原表和副本，列出改动，等你看完再发。</p>
    </td>
    <td width="55%">
      <img src="docs/readme/same-memory.webp" width="100%" alt="电脑上选择允许读取的助手记录，手机上继续核对明细副本">
    </td>
  </tr>
</table>

**Core 是运行 Familiar 的核心服务。** macOS、Windows 和 Android 连上同一个 Core，就能共用那里的会话、长期记忆和任务进度。
设备可以直连，网络受限时也可以配置中继。

### 主动跟进，把清单和草稿备好

<table>
  <tr>
    <td width="55%">
      <img src="docs/readme/proactive.webp" width="100%" alt="mili 列好验收要带的记录和单据，询问是否要起草确认消息">
    </td>
    <td width="45%" valign="middle">
      <p><strong>「明天验收换了设备，能帮忙确认一下要带什么吗？」</strong></p>
      <p>开启主动消息后，mili 可以根据你授权的项目资料，提醒你核对设备变更，列出要带的验证记录和验收单。</p>
      <p>让它先拟一条回复。需要审批时，消息会等你确认后再发。</p>
    </td>
  </tr>
</table>

有些事适合按时跟进。比如，把下面这句话交给 Familiar：

> 每个工作日早上九点，看看我关注的几个开源项目有没有发新版本。
> 只列出可能影响我们项目的变化，附上原文链接，放进动态。

打开「动态」，你可以展开来源，接着问「这条变化会影响我们现在用的版本吗？」
想知道它查过什么，还可以回看任务记录和生成的文件。

### 用自己的电脑，让它接着做

<table>
  <tr>
    <td width="45%" valign="middle">
      <p><strong>「对照新访谈修一下方案，原稿留着。」</strong></p>
      <p>把日常用的电脑或常开的小主机变成一台本地优先的个人 Agent Computer。</p>
      <p>只要主机保持唤醒、Core 仍在运行，所需的模型和工具都可用，离开书桌后，任务也能继续。</p>
    </td>
    <td width="55%">
      <img src="docs/readme/local-compute.webp" width="100%" alt="常开的小主机旁摆着访谈修订稿、待核对的引文和项目副本">
    </td>
  </tr>
</table>

**在哪里跑 Core，用哪个模型，是两个独立的选择。**
你可以接入本机模型服务，利用自己的算力，也可以选择外部模型服务，查看可用状态并按需切换。
使用外部模型时，请求所需的上下文可能会发送给服务提供方。

### 越用越熟悉的 mili

| 功能 | 你可以这样用 |
| :--- | :--- |
| **目标与旁聊** | 把「完成下一轮访谈」设为目标，关联招募、提纲和整理任务。临时想弄懂一个术语，开个旁聊就好。 |
| **工具与审批** | 授权它读写文件、操作浏览器或使用已连接的设备。按工具设置允许、询问或拒绝，审批时可查看调用参数。 |
| **长期记忆** | 在本地管理想让助手记住的事，比如项目里的简称、写简报时习惯先看结论还是先看依据。 |
| **名字与个性** | 给助手起个名字，调整它和你说话的方式。 |
| **蛋壳衣橱** | 给小黄鸡 mili 挑一件喜欢的蛋壳，也可以让它每天按心情换装。选好的装扮会在设备间同步。 |

[浏览功能索引](docs/features/README.md) · [认识 Familiar 的视觉设计](DESIGN_SYSTEM.md)

## 下载与安装

在 [GitHub Releases · v0.6.1](https://github.com/yoligehude14753/familiar/releases/tag/v0.6.1) 查看发布说明，或直接下载适合你设备的安装包。

| 平台 | 版本 | 下载安装包 |
| :--- | :--- | :--- |
| Windows x64 | 中文版 | [Familiar-windows-zh-v0.6.1.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.1/Familiar-windows-zh-v0.6.1.exe) |
| Windows x64 | 英文版 | [Familiar-windows-en-v0.6.1.exe](https://github.com/yoligehude14753/familiar/releases/download/v0.6.1/Familiar-windows-en-v0.6.1.exe) |
| macOS · Apple Silicon | 中文版 | [Familiar-zh-v0.6.1.app.zip](https://github.com/yoligehude14753/familiar/releases/download/v0.6.1/Familiar-zh-v0.6.1.app.zip) |
| Android 10+ | CN 渠道 | [Familiar-android-cn-v0.6.1.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.1/Familiar-android-cn-v0.6.1.apk) |
| Android 10+ | Global 渠道 | [Familiar-android-global-v0.6.1.apk](https://github.com/yoligehude14753/familiar/releases/download/v0.6.1/Familiar-android-global-v0.6.1.apk) |

安装前，请对照 [SHA256SUMS-v0.6.1.txt](https://github.com/yoligehude14753/familiar/releases/download/v0.6.1/SHA256SUMS-v0.6.1.txt) 核对同名文件的 SHA-256。校验不符，请勿安装。

- **Windows**：首装包包含 Core 运行时。安装包未签名，SmartScreen 可能提示风险。
- **macOS**：解压后将 Familiar 拖入「应用程序」。中文版已用 Developer ID 签名，尚未通过 Apple 公证，系统可能阻止打开。
- **Android**：CN 与 Global 的包名不同。请只选一个渠道，不要混装或跨渠道覆盖升级。

<details>
<summary>如何在 Windows 上校验下载的文件？</summary>

在下载目录打开 PowerShell，以中文安装包为例：

```powershell
Get-FileHash .\Familiar-windows-zh-v0.6.1.exe -Algorithm SHA256
```

将输出的 `Hash` 与校验清单中该文件对应的值逐位比对。

</details>

### 第一次使用

1. **启动 Core。** 在电脑上启动本机 Core，或连接你已部署好的 Core。
2. **选好模型。** 配置本机或外部模型服务，发一句话试试。需要处理文件时，再授权相应目录。
3. **带上手机。** 在 Android 上扫码连接同一个 Core，打开刚才的对话，接着聊。

## 从源码开始

先跑起来只需要 Web 界面和 Core，无需构建桌面或手机客户端。
准备好 Git、Python 3.12+、uv、Node.js 和 npm，在同一个终端依次执行以下命令。

**取回源码，构建中文界面：**

```bash
git clone https://github.com/yoligehude14753/familiar.git
cd familiar/web
npm ci
npm run build
```

**初始化 Core，设置登录口令并启动服务：**

```bash
cd ../core
uv sync
uv run pam init
uv run pam owner set-passphrase
uv run pam serve --host 127.0.0.1 --port 18810 --web-dir ../web/dist
```

打开 <http://127.0.0.1:18810>，用刚设置的口令登录，配置模型来源。
此示例只监听本机，手机无法直接连接。

如需检查模型是否可用，在另一个终端进入仓库的 `core/` 目录，运行 `uv run pam setup status`。

[Core 运行说明](core/README.md) · [Python 依赖](core/pyproject.toml) · [客户端接口约定](proto/CONTRACT.md)

## 架构与代码目录

客户端负责交互和设备操作。Core 调度任务、调用模型和工具，保存会话、记忆与生成的文件。

```text
macOS / Windows 桌面应用 · Web 界面 · Android 客户端
                         │
                    直连或中继
                         │
                  Core（本机或自托管）
                    ├─ 模型：本机服务或外部服务
                    ├─ 工具：权限检查与审批 → 文件、浏览器、设备
                    └─ 数据：会话、记忆、任务、文件
```

| 目录 | 内容 |
| :--- | :--- |
| [core/src/pam/](core/src/pam/) | Python 核心服务、网关、任务调度、记忆和工具 |
| [web/](web/) | React 与 Vite 构建的交互界面 |
| [macos/](macos/) | SwiftUI 桌面应用与系统集成 |
| [windows/](windows/) | Electron 桌面应用与安装包构建 |
| [android/](android/) | Kotlin 与 Compose 客户端、设备端工具 |
| [proto/](proto/) | 客户端与 Core 之间的通信协议 |
| [docs/](docs/) | 功能、设计与开发文档 |

## 隐私与安全

- **确认数据存在哪里。** 默认数据目录是运行 Core 的主机上的 `~/.pam`。如果你连接的是远端 Core，数据就保存在那台主机上。
- **只开放必要的权限。** 按需选择会话来源、目录和设备能力。建议将对外发送、修改重要文件等操作设为需要审批。
- **留意数据去向。** 使用外部模型、中继或远程工具前，检查服务配置和数据处理方式。重要文件请保留备份，关键结果请自行核实。

## 反馈与贡献

欢迎在 [Issues](https://github.com/yoligehude14753/familiar/issues) 分享使用场景、提出建议或报告问题，也欢迎提交 Pull Request。
较大的改动，建议先开一个 Issue 讨论设计和范围。

报告问题时，请附上平台、版本和复现步骤。提交前请移除私人对话、密钥和日志中的敏感信息。
发现安全漏洞，请通过 GitHub 私下联系维护者，不要在公开讨论中披露细节。

[功能索引](docs/features/README.md) · [架构与功能现状](ARCHITECTURE_FEATURE_LEDGER.md) · [更新日志](CHANGELOG.md) · [隐私与安全](#隐私与安全)

## 许可证

Familiar 采用 [GNU GPL-3.0](LICENSE) 开源。第三方组件和素材遵循各自的许可证，详见[第三方声明](THIRD_PARTY_NOTICES.md)。

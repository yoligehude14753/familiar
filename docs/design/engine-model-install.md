# 推理引擎与 Core：两个体系的情况矩阵、现状与功能清单

调查日期 2026-11-15（第二版：按用户更正重做结构），只读。基线：`发布分支` @ `8eca2ec1b`（worktree `claude/engine-model-install-doc`，本版开始时已是发布线最新头），线上 core-src `0.3.9.73+458386`；上游 Strata 取 GitHub Releases `v0.2.13`（2026-11-09）。
没有改产品代码、没有 push、没有在真实机器上装卸；线上和 GitHub 只做了公开接口 GET / HEAD。每条结论带 `文件:行号` 或报告出处；**推断**单独标明；没找到的写「没找到」。

> 状态记号：✅ 已实现且有实测记录｜🟡 已实现、只有离线 / 假引擎测试，没有真机记录｜🔶 部分（有缺口）｜❌ 没有｜❓ 没找到。
>
> **本版（claude/strata-multiplatform）之后的实现状态在 §10**：Strata 各平台的「装 + 权重 + 启动 + 登记 + 卸载」都已实现，只有 Linux NVIDIA 在 备用服务器 上有真机只读记录，其余平台是离线 / 假 strata 测试（🟡）。下文 §0–§9 是实现前的调查记录，被 §10 改掉的地方在行内标了「→ §10」。

## 0. 一页结论

**Strata 支持 Mac 和 Windows 吗？** 支持，不是 Linux 专属。上游 `<owner>/Strata`（MIT 许可、公开仓库）的 `v0.2.13` 发布里同时有 **macOS arm64（Apple Silicon，Metal 引擎，需要 macOS 15 以上，Intel Mac 不支持）**、**Windows x64（NVIDIA CUDA 12/13、AMD HIP RDNA2/RDNA3/RX 9070，Windows on ARM 不支持）**、**Linux x86_64（NVIDIA、AMD、Intel Arc/SYCL）** 和 **Linux ARM64（仅 DGX Spark）** 的引擎包、Terminal 和桌面 App；Terminal 安装方式是 Linux / Mac 用 `install.sh`、Windows 用 `install.ps1`。**只有 Familiar 这一侧是 Linux-only**：`install_engine.sh` 要 `nvidia-smi` + `systemctl`，Mac / Windows 本机核的包里连这个脚本都没有。没找到的是：Strata 有没有纯 CPU 构建（资产里没有，README 硬件表里也没有）、24 GB 内存的 Mac 能不能用（官方 Mac 文档只测到 32 GB）。详见 §3。

**两个体系，互相独立、可同机可异机。**
- **Core 体系**：Core 跑在哪台机器（Linux 服务器 / 云主机、Mac 本机、Windows 本机）；手机和网页是瘦客户端，不跑 Core。
- **推理体系**：模型从哪来——同机引擎、局域网另一台机器的引擎、隧道后的远端引擎、云 API（自己的 key）、朋友共享的算力（口令）；ASR / TTS 是单独的一类（§6）。
- 两者在代码里的唯一接口就是 Core 的「模型来源」列表（`model_sources.py`）：一个来源 = 一个 OpenAI 兼容地址（或一个共享口令兑换出的会话）。引擎装在哪、Core 装在哪，Core 都不关心，只关心「这个地址能不能通过回复 + 工具调用两项测试」（`engines.py` `adopt`，`model_sources.py` `models.test`）。
- **不再有「默认引擎」**：引擎是可选的，可以多个并存，Core 启动时自动检测并登记本机已经在跑的（`engines.attach`，`gateway.py:2251`），局域网里的只列候选、等用户点。

**情况矩阵摘要（行 = Core 所在平台，列 = 推理所在位置；详见 §5，每格的接法、证据和断点在 §5.3 的 C1–C16）**

| Core 所在 | 同机引擎 | 局域网另一台机器的引擎 | 隧道 / 反代后的远端引擎 | 云 API（自己的 key） | 朋友共享算力（口令） |
|---|---|---|---|---|---|
| **Linux 服务器 / 云主机** | Strata：✅ 检测登记（备用服务器 实测）、🟡 可一键装（Linux NVIDIA / AMD / DGX Spark；→ §10，`--plan` 在 备用服务器 真机只读验证过，没真装）；其他引擎：✅ 检测登记（假 vLLM 实测） | 🔶 云主机出口是公网地址时不扫局域网，要手填地址；在局域网里的 Linux Core 可扫描后点选 | ✅ 用户自有的 主服务器 / 备用服务器 链路在线上跑；新用户没有自动路径 | ✅ | ✅ |
| **Mac 本机** | 🟡 Strata（Metal）：一键装 + launchd 登录项 + 登记（→ §10，24 GB 本机只做了 `--plan`，没下载）；Ollama / LM Studio：仍只检测登记「已经在跑」的 | 🔶 「让 Familiar 帮我配」扫描 + 点选，或手填；✅ 用户自己的 Mac→主服务器 隧道 | ✅ 用户自有 `heyi_model_tunnel.sh`（launchd，只有 Mac 版） | 🟡 | 🟡 |
| **Windows 本机** | 🟡 Strata（CUDA / HIP）：一键装（`engine_win.py`）+ 登录项 + 登记（→ §10，**没有真 Windows 机器，全部 NOT RUN**）；其他引擎同 Mac | 🔶 同 Mac（扫描是跨平台的 Python 代码） | ❌ 没找到 Windows 版的隧道脚本 | 🟡 没找到填 key 的实测记录 | ✅ 办公网测试机 实测 备用服务器 定向口令兑换后聊天通；🔶 默认没设共享中继（W-G5，是否已修没核实） |
| **手机 / 网页（瘦客户端）** | ❌ 手机不跑引擎（不做） | — | — | 经所连的 Core | 经所连的 Core；手机上的口令要先到电脑完成配置 |

**要补的功能（只列空白格；分级和验收见 §7）**：
- **必须**（否则某一类用户拿不到模型或卡死）：① Strata Terminal / 引擎包的国内备用下载源（国内 Linux GPU 服务器装引擎第一步就可能卡死）；② 本机核（Mac / Windows）的录音 / 视频转文字模型（现在只在有安卓设备连上或 Core 有公网入口时才放，本机核没有）；③ 核实并修掉 Windows 本机核默认没设共享中继（无 GPU 用户的主路径之一是朋友口令）；④ 卸载联动：只清带 Familiar 标记的引擎和模型（已定，随 `npx @yoliyoli/familiar uninstall` 做）——**已实现，→ §10.4**。
- **建议**：已装引擎的自动拉起（Mac / Windows 本机核）；~~探测端口补上 Strata 常见默认端口~~（已加 8095，→ §10）；~~GPU 判断认 Apple Silicon / AMD~~（已做，→ §10）；~~失败分类~~（已做，→ §10.3）；安装入口装完之后仍可达；引擎只听 127.0.0.1 时异机接不上的提示。
- **后置**：~~Strata 在 Mac / Windows / Linux-AMD 上的「装 + 启动」~~（已做，→ §10）；llama.cpp 等其他引擎的安装；TTS。

**要用户拍板的问题（只列真正的产品决策，已定的不再问；详见 §8）**：Q1 Strata 下载件要不要镜像到自己的下载口；Q2 多个来源并存时的使用顺序；Q3 本机核的识别模型何时下载；Q4 朗读 / 语音通话（TTS）进不进路线。

## 1. 范围、方法，以及本版相对上一版的更正

**用户的更正与决定（原话大意）和本版怎么落实：**

| 用户的话 | 本版落实 |
|---|---|
| 这是两个体系：模型推理（要支持 Linux / Win / Mac）和 Core / 云主机（也要支持 Linux / Win / Mac），可能同机也可能异机 | §2 总图把两体系拆开；§5 做成「Core 所在平台 × 推理所在位置」矩阵，逐格写同机 / 异机 |
| 为什么要有默认引擎？可以先 Strata，llama.cpp 也行但后置；先摸清楚，不用全做 | 全文删掉「默认引擎」；改为「可选、可并存、自动检测登记」；Strata 以外的安装全部列「后置」 |
| Strata 不支持 Mac 吗？ | §3 逐平台查清（结论：支持，见 §0）；上一版只写了「上游 install.sh 声明支持 macOS」，没有查资产和限制，本版补全 |
| 没有 GPU 就用云 API 或朋友共享，不要小模型，ASR / TTS 例外 | 删掉上一版 M1 / M4 / Q3 / Q5 里「Mac / Windows 小机器装本机小模型」「≥16 GB 推荐本机小模型」「小模型自动装」；§6 单独写 ASR / TTS |
| 卸载只清带 Familiar 标记的引擎和模型 | 已定，列为必须功能，不再问 |
| 完全本地、免费、尽量降低使用成本、不要说明 / 同意类文案、中继地址可替换、将来开源 | §7 每项功能按这六条过一遍 |

**上一版结论里被本版推翻或改写的：** ①「Strata 许可没找到」→ 找到了，MIT；②「默认引擎选谁」→ 取消这个问题；③ M1「按硬件给本机小模型推荐」→ 删除，改成「GPU 判断 + 文案改准」（建议）；④「Mac 24 GB 的 M4 被判『跑不了』可能不对」→ 保留这一点作为文案问题，但不再推荐装小模型；⑤ 上一版把「本机核没有 `core/scripts`」当作主要断点，本版降级——在「无 GPU → 云 API / 口令」的原则下，这对拿到聊天模型不是必须。

**方法：** 读代码和文档（引用见各处）；只读实测：本机（Apple M4 / 24 GB）跑 `install_engine.sh --plan`、`detect_engines.sh`、两个离线测试；用 `gh api repos/<owner>/Strata/…` 和 `curl` 取 Releases 列表、资产名、`install.sh`、`install.ps1`、`latest.json`、`install-manifest.txt`、README、`docs/MAC.md`、`docs/TERMINAL.md`（未下载引擎包和模型）；PyPI JSON 只读查 `sherpa-onnx` 的轮子平台。Mac / Windows 线上安装包没有逐个解包。

## 2. 两个体系和它们的接口

```mermaid
flowchart LR
  subgraph CORE["Core 体系：Core 跑在哪"]
    CL["Linux 服务器 / 云主机<br/>(curl｜bash, systemd)"]
    CM["Mac 本机<br/>(mac-solo, launchd, 18820)"]
    CW["Windows 本机<br/>(win-solo, 18820)"]
    TC["手机 / 网页<br/>瘦客户端，连上面某个 Core"]
  end
  subgraph INFER["推理体系：模型从哪来"]
    E1["同机引擎<br/>Strata / Ollama / LM Studio / llama.cpp / vLLM…"]
    E2["局域网另一台机器的引擎"]
    E3["隧道 / 反代后的远端引擎<br/>( 里用户自有)"]
    K["云 API<br/>自己的 key / OpenAI 兼容端点"]
    S["朋友共享的算力<br/>口令 → 中继 → 对方的 Core"]
    V["ASR / TTS 专用<br/>sherpa-onnx、系统听写（单独一类）"]
  end
  SRC["Core 的「模型来源」列表<br/>model_sources.py：每项 = 一个 OpenAI 兼容地址 或 一个共享会话<br/>通过 models.test（回复 + 工具调用）才保存"]
  CL --> SRC
  CM --> SRC
  CW --> SRC
  TC -. 不跑 Core，用所连 Core 的来源 .-> SRC
  E1 -->|本机在跑：自动登记 autosetup| SRC
  E2 -->|扫 /24 候选，用户点；或手填地址| SRC
  E3 -->|手填 / 组配置| SRC
  K -->|填 key| SRC
  S -->|models.share_redeem| SRC
  V -.-> CL
  V -.-> CM
  V -.-> CW
  V -.-> TC
```

关键事实（证据）：
- **来源是统一的**：`model_sources.py` 的 `PRESETS`（OpenAI / Anthropic / 百炼 / DeepSeek / Kimi / OpenRouter / 自定义，第 46-56 行）、引擎登记（`engines.adopt` `engines.py:233`）、共享口令（`model_sources.py:32,395-404` `share_redeem`）都落成同一种来源。
- **同机 vs 异机的差别只在「怎么发现」**：本机在跑的引擎 `autosetup` 自动登记；局域网的引擎只列候选（`engines.py:5` 注释；`lan_hosts()` `engines.py:142-154`，只扫 Core 出口网卡所在的 RFC 1918 /24，出口是公网地址就返回空）；更远的只能手填地址或走隧道。
- **Core 平台决定「谁来装引擎、谁来发现引擎」**：`install_engine.sh` 只能在 Core 所在的机器上跑（`engines.install_start` `engines.py:455`），所以「Core 在 Mac、引擎在另一台 Linux」时 Familiar 的安装器够不着那台 Linux；Mac 的做法是 ssh 过去，把 **Core** 装到那台 Linux 上（`OwnMachineInstaller.swift`），变成「Core 与引擎同机」。
- **独立本机核（`mac-solo` / `win-solo`）默认没有任何 provider**：`deploy_config.py:58-60` 注释「没有云主机、没有引擎，providers 留空，模型来源由用户在设置里填 API / 兑换口令」。

## 3. Strata 到底支持哪些平台

### 3.1 来源与证据

- 仓库：`github.com/<owner>/Strata`，`private=false`，`license=MIT`，账号类型 User（`gh api repos/<owner>/Strata`）；仓库描述写的是「Qwen3.8-Flash-Next on any consumer hardware: one-click install for Windows / Linux」（描述里没提 Mac，但发布资产里有）。**谁是 `<owner>`、与用户和团队是什么关系：没找到**（内部规格文档（未随仓库发布） 把它称作「自建 Strata」，没有进一步说明）。
- 发布历史（`gh api repos/<owner>/Strata/releases`，资产名）：`v0.1.37`–`v0.1.45`（2026-10-02 起）只有 Windows 压缩包（`strata-windows-x64{,-cuda12,-hip}.zip`）；`v0.2.0-beta`（2026-10-19）起同时有 Linux AppImage、**`Strata-0.2.0-beta-mac.dmg`**、Windows 安装包、`strata-engine-*-macos-arm64-metal.tar.gz`；当前最新 `v0.2.13`（2026-11-09），`install.sh` / `install.ps1` / 签名 feed（`strata-feed.json{,.sig}`）随发布放出。
- 官方文档：README「Hardware」表、`docs/MAC.md`、`docs/MODELS.md`、`docs/TERMINAL.md`（`gh api …/contents/…` 只读）；安装脚本 `install.sh` 头注释与 `case "$os-$arch"`、`install.ps1` 头注释与架构检查（2026-11-15 下载只读，`/tmp/engdoc-probe2/`）。
- Familiar 仓库里的用法：`docs/own-machine-备用服务器-test.md`（备用服务器 上探测到 Strata `127.0.0.1:18099`，复用，不起新模型）、`core/scripts/install_engine.sh`、`core/src/pam/model/engines.py`、`model_sources.py`（`engine_facts` 读 Strata 自报并发）、`model_peer_proxy.py`（Strata 前的 Bearer 鉴权反代，头注释 1 行）、`heyi_model_tunnel.sh`（Mac→主服务器 的 ssh 隧道，launchd）。

### 3.2 平台 × 硬件 × 构建（`v0.2.13` 资产名；引擎包版本 `0.1.59`）

| 平台 | 硬件 / 后端 | 引擎包资产（`strata-engine-0.1.59-…`） | Terminal 安装 | 备注 |
|---|---|---|---|---|
| **Linux x86_64** | NVIDIA（RTX 20/30/40/50 等） | `linux-x86_64-cuda-cuda12`、`-cuda13` | `install.sh`（`Linux-x86_64`） | README「NVIDIA GeForce RTX 20 / 30 / 40 / 50」 |
| Linux x86_64 | AMD Radeon（RX 7700/7800/7900、RX 9060/9070、AI PRO R9700；RX 6000 实验性）、Strix Halo | `-hip-rx7900`、`-hip-rx9070`、`-hip-rx6000`、`-hip-halo` | 同上 | |
| Linux x86_64 | Intel Arc（SYCL） | `-sycl` | 同上 | 0.2.13.1 说明：桌面 App 还不能为 Arc 下载模型，要选「Use your own GGUF…」 |
| **Linux ARM64** | 仅 NVIDIA DGX Spark | `linux-aarch64-cuda-cuda13` | `install.sh`（`Linux-aarch64`）；其他 ARM Linux 只提示，不强拦 | |
| **macOS arm64** | Apple Silicon（M1 及以上，Metal） | `macos-arm64-metal` | `install.sh`（`Darwin-arm64`）；桌面 App `Strata-0.2.13-macos-arm64.dmg` / `Strata.app.tar.gz` | 需要 **macOS 15 以上**；**Intel Mac 明确不支持**（`install.sh` 报「this Mac has an Intel processor」）；`docs/MAC.md` 标「Status: new」 |
| **Windows x64** | NVIDIA（CUDA 12 / 13） | `windows-x86_64-cuda-cuda12`、`-cuda13` | `install.ps1`（PowerShell 5.1+，装到 `%LOCALAPPDATA%\Strata`，不要管理员权限）；桌面 App `Strata-0.2.13-windows-x64-setup.exe` | |
| Windows x64 | AMD Radeon（RDNA2 / RDNA3 / RX 9070）、Strix Halo | `-hip-rdna2`、`-hip-rdna3`、`-hip-rx9070` | 同上 | README 写 Strix Halo 在 Windows |
| Windows on ARM | — | 没有 | `install.ps1` 直接拒绝「Windows on ARM PC … no engine for ARM processors」 | |
| **无独显 / 纯 CPU** | — | **没找到**：资产里没有 CPU 构建；README 硬件表没有 CPU 项；`install.ps1` 的报错写「needs an NVIDIA or AMD graphics card」 | — | 与用户「没有 GPU 就用云 API 或朋友共享」一致 |

### 3.3 Mac 上具体能跑什么（官方文档，非 Familiar 实测）

- `docs/MAC.md`：Mac 用自己的 Metal 引擎（NVIDIA 的核函数换成了 `metal/` 里的）；「The `.dmg` has it inside and the Terminal fetches it as an engine component. Nothing is built on your Mac」，装 Terminal 后 `strata launch` 选模型时才拉引擎。
- 内存要求按统一内存算（`MAC.md`「What you need」表）：Q2_0 文件 37.6 GB，需要约 46 GB，推荐 64 GB 起；IQ3_XXS 推荐 74 GB；IQ3_S（96 GB 起默认）；Gyro-S 约 38 GB、推荐 48 GB，**以下改为从 SSD 流式读专家**；「A Mac whose memory cannot hold the pack (32 to 48 GB)」一节写明流式。测过：M5 Max 128 GB、M4 Mac mini 32 GB、M1 Max 34 GB；「Other chips are untested」。**24 GB 的 Mac 能不能用：没找到**（文档的档位从 32 GB 起；24 GB 是否可行未见记录）。
- 下载量：「The original Q2_0 and IQ3 packs download roughly 66 to 84 GB」，另有 Unsloth 等更大的包。**这些模型对「尽量降低使用成本」的无 GPU 用户不适用**（下载几十 GB），与用户「没有 GPU 就云 API / 朋友共享」的决定一致。
- 另有 `Qwen3.6-35B-A3B`（Unsloth UD-Q4_K_XL / UD-Q6_K_XL / Q8_0）和 `DeepSeekV4.1-Flash`（Mac 需 64 GB 以上，`DEEPSEEK_MAC.md`）两个模型族；各自体量这次没有逐个核对。

### 3.4 Terminal 的运行形态（对 Familiar 将来怎么拉起引擎有影响）

- `docs/TERMINAL.md:61`：`strata serve` 是前台形态（关终端就停）；**`strata runtime start` 是后台服务形态（终端关了继续跑，`strata runtime stop` 才停）**，文档里写了「CLOSING.md 说明每个系统上各种结束方式」。也就是说上游自己有一个跨平台的后台形态，Familiar 现在用的是自己写的 Linux `systemd --user` 单元（`install_engine.sh:256-289`）。**上游的 `runtime start` 在 Mac / Windows 上的实际行为：没找到实测，只读了文档一句话。**
- 默认 API 地址：Mac 源码构建文档写 `http://127.0.0.1:8080/v1`（`MAC.md:107`）；Terminal 文档里的例子是 `--port 8095`（`TERMINAL.md:13`）；桌面 App 和 `strata launch` 的默认端口：**没找到**。Familiar 探测表里 Strata 是 18099（Familiar / 备用服务器 自己的约定，`engines.py:32-33`）、llama.cpp 有 8080 和 9931。**→ §10 更新：上游 `strata serve` 不指定 `--port` 时默认 8095（`TERMINAL_LAUNCH.md` / `strata launch` 同），已加进 `engines.PORTS`。** 下面是调查当时的推断：Strata 跑在 8080 时，`probe()` 的 `/v1/models` 没有 `owned_by` 就会再查 `/health`（`engines.py:113-117`），会被识别成 Strata；跑在 8095 等端口则不在探测表里，只能「让 Familiar 帮我配」扫不到、要手填。没有运行验证。

### 3.5 Familiar 里对 Strata 的依赖点，哪些是 Linux-only

| 依赖点 | 位置 | 平台属性 |
|---|---|---|
| 读显卡 / 显存 | `install_engine.sh`（detect 段）、`detect_engines.sh`（`detect_gpu_extra`）、`engine_win.py` | **→ §10 已改**：NVIDIA（nvidia-smi）、AMD / Intel Arc（Linux 读 `/sys/class/drm`，Windows 读显示适配器注册表）、Apple 芯片（sysctl，统一内存）；GB10 的显存列是 `[N/A]`，按统一内存处理 |
| 读内存 | `install_engine.sh`、`engine_win.py`（`GlobalMemoryStatusEx`） | **→ §10 已改**：Linux `/proc/meminfo`、Mac `sysctl hw.memsize`、Windows ctypes；本机 Mac 实测 `mem_gb:24` |
| 守护进程 | `install_engine.sh` 的 `install_systemd` / `install_launchd` / `install_runtime`；`engine_win.py` 写 HKCU Run 键 | **→ §10 已改**：Linux `systemd --user`（兼容原单元）、Mac launchd（`uk.yoliyoli.pam-engine`，`strata launch --preset`）、Windows 登录项（HKCU Run，不用计划任务）、没有 systemd 退到 `strata runtime start` |
| 引擎只听本机：`--host 127.0.0.1` | `install_engine.sh:271` | 平台无关，但意味着 Familiar 装出来的引擎局域网扫不到 |
| 脚本在不在包里 | Mac `package_core.sh` 现在把 `install_engine.sh`、`detect_engines.sh` 拷进 `core/scripts/`；Windows 走 `python -m pam.model.engine_win`（在 `core/src` 里，随包） | **→ §10 已改**：Mac / Windows 本机核都带装机入口；`engines._script()` 在 Windows 用 `engine_win.detect` |
| 探测与登记：`/v1/models`、`/health`、`/v1/status`（并发路数、`machine.gpu.name`、`activity.in_flight`） | `engines.py:80-120`；`engine_probe.py:91-110,148-154` | **纯 HTTP，平台无关**；Mac / Windows 上的 Strata 是否也填 `machine.gpu.name` 等字段：没找到 |
| 并发估算：显存带宽表 | `model_gate.py:190-193`（只有 NVIDIA 卡，没有 Apple / AMD） | 平台相关：Mac / AMD 取默认值 |
| `setup.engine start / stop / restart` | `setup_tools.py`、`engines.control_cmds` | **→ §10 已改**：Familiar 装的引擎按标记起停（launchd kickstart / `strata launch --stop` / `strata runtime`）；systemd 仍走原来的 `systemctl --user` |
| 日志目录 | 标记里的 `state_dir` | **→ §10 已改**：Linux / Mac `~/.local/state/strata`；Windows `%LOCALAPPDATA%\Strata\logs` |
| 用户自有运维脚本 | `install_model_guard.sh`（`strata.service`，systemd）、`model_peer_proxy.py`（平台无关的 Python 反代）、`heyi_model_tunnel.sh`（macOS launchd） | 不随 Familiar 分发 |

## 4. Familiar 认哪些引擎（不再有「默认引擎」）

端口探测表 `engines.PORTS`（`engines.py:32-33`）：Strata 18099、vLLM 8000、SGLang 30000、LM Studio 1234、llama.cpp 8080 / 9931、Ollama 11434。`detect_engines.sh` 再按进程名 / systemd 单元 / docker 镜像认停着的（`detect_engines.sh:31-41`），多一个 TGI。

| 引擎 | 怎么认 | 登记 | Familiar 会不会装 | 会不会拉起 | 会不会下模型 |
|---|---|---|---|---|---|
| Strata | `/v1/models` + `/health` 里 `service=="strata"`（`engines.py:113-117`） | 是 | 会（仅 Linux+NVIDIA+systemd，`install_engine.sh`） | 会（写 systemd 单元） | 会（`strata install --source huggingface｜modelscope`，`install_engine.sh:196-202`） |
| Ollama | `owned_by=="library"` / `/api/ps`（`engines.py:97`） | 是 | 仅 agent `setup.engine install` 或 AI 助手文档（Linux，官方脚本，`setup_tools.py:23,326-341`） | 仅识别到 systemd / docker 时 `setup.engine start`（每次问） | 不会 |
| LM Studio | `/api/v0/models`（`engines.py:104-110`） | 是 | 不会 | 不会 | 不会 |
| llama.cpp | `owned_by=="llamacpp"` / `/props` | 是 | 不会 | 不会 | 不会 |
| vLLM / SGLang / TGI | `owned_by` / 进程名 | 是 | 不会 | 不会 | 不会 |
| 任意 OpenAI 兼容端点 | `/v1/models` 有 `data[]` | 是（`models.adopt`） | — | — | — |

「认出来 → 登记」的统一动作：`engines.adopt()` 走 `models.set`，真实请求（回复 + 工具调用必过，`json_schema` 不必过）通过才保存；`autosetup()`（`engines.py:292`）只自动登记**本机在跑的**，局域网的列候选等用户点。**这些在 Mac / Windows 本机核上同样生效**（纯 Python + HTTP），断的只是「装了没开」的发现（脚本不在包里）和「装 / 下」。

## 5. 情况矩阵（核心产出）

### 5.1 体系 A：Core 在哪

| Core 所在 | 怎么装 Core | 引擎相关的随包物 | 引擎发现 | 备注 |
|---|---|---|---|---|
| Linux 服务器 / 云主机 | `curl｜bash` → `install_core.sh`（preflight→download→install→detect→register→start） | `core-src.zip` 含整个 `core/`（含 `install_engine.sh`、`detect_engines.sh`） | 启动时 `engines.attach`；安装时 `--detect` | 云主机的出口地址常是公网 → 不扫局域网 |
| Mac 本机（`mac-solo`） | App 内「在这台 Mac 上运行」，launchd，端口 18820 | 只有 `core/src`、`diary/src`（`package_core.sh:20-31`）；`install_engine.sh` 只拷到 `Resources/` 给 ssh 上传用（`build_app.sh:142-144`） | `engines.attach` / `autosetup`（本机在跑的）；`discover lan=True` | providers 默认空 |
| Windows 本机（`win-solo`） | 壳内「在这台电脑上运行」，Python 3.12 + uv，端口 18820 | 只有 `core/src`、`diary/src`、uv（`package_core.mjs:35-36`） | 同 Mac；没有 bash，`detect_engines.sh` 永远不跑 | providers 默认空 |
| 手机 / 网页 | App / 浏览器 | 无 Core | 无；用所连 Core 的来源 | iPhone 是瘦客户端（`docs/design/ios-node.md:3`）；手机上输了口令只提示「请先在电脑上打开 Familiar 完成配置」（`onboarding.md` 返工段） |

### 5.2 体系 B：推理在哪、怎么接

| 推理位置 | 同机 / 异机 | 现在怎么接上 | Strata 能不能是这一类 |
|---|---|---|---|
| 同机本机引擎 | 同机 | 自动检测并登记（在跑的）；没跑的：服务器 / Mac ssh 流程能识别并拉起，本机核不能 | 能，上游 Mac / Windows / Linux 都有（§3） |
| 局域网另一台机器的引擎 | 异机 | 「让 Familiar 帮我配」扫 /24 → 候选 → 用户点；或手填地址 | 能；但 Familiar 装出来的引擎只听 `127.0.0.1`（`install_engine.sh:271`） |
| 隧道 / 反代后的远端引擎 | 异机 | 手填地址（隧道本地端口）；用户自有链路用组配置（`deploy_core.sh` 的 `HA_MODEL_URL_*` / `HA_MODEL_TUNNEL_*`，`model_peer_proxy.py`、`heyi_model_tunnel.sh`） | 能（主服务器 / 备用服务器 就是这样） |
| 云 API | 异机 | 设置 › 模型 选预设填 key，或「自定义」填 OpenAI 兼容地址 | — |
| 朋友共享算力 | 异机（对方的 Core） | 粘口令 → `models.share_redeem`（`FAMILIAR-` + 80 bit，`compute_share/codes.py`） | 对方的来源可以是 Strata，对本机透明 |
| ASR / TTS 专用 | 看平台 | §6 | 不适用 |

### 5.3 逐种情况（C1–C16）

每条：**同机 / 异机 · 接上方式 · 现状 · 证据 · 断点 · 用户为了拿到一个能聊天的模型要做什么**。

**Core 在 Linux（服务器 / 云主机）**

- **C1 Linux Core + 同机 Strata（备用服务器 型）** — 同机 · 启动自动登记 · ✅ · `docs/own-machine-备用服务器-test.md`（2026-11-06 两轮：`--detect` 探测到 Strata 18099，复用，不起新模型；providers 写 `127.0.0.1:18099`）；`engines.py:363-377` · 断点：没有 · 用户要做：什么都不用做（引擎本来就在跑）。
- **C2 Linux Core + 同机其他引擎（Ollama / vLLM / llama.cpp / SGLang）** — 同机 · 自动登记 · ✅（假 vLLM 在 8000 报 `my-local-7b`，provider `local-vllm` + `upstream` 映射，Core 选路实际发 `my-local-7b`，同上文档第二轮）；真 Ollama / llama.cpp 的实测记录：❓没找到 · 断点：引擎在跑但没有模型权重时，`detect_engines.sh` 只打印「先 `ollama pull …` / `huggingface-cli download …`」（`detect_engines.sh:679-689`），没有任何代码替用户下载 · 用户要做：自己先把引擎和模型装好。
- **C3 Linux Core + 同机无引擎 + NVIDIA** — 同机 · 用户点「安装推理引擎」（web 就绪页 `OwnMachine.tsx:156`、Mac ssh 流程 `EnginesView.swift:81`、agent `setup.engine install` 每次审批）→ `install_engine.sh` 六步 → 装完自动登记 · 🟡（`e2e/own_machine/test_install_engine.sh` 全通过，是假 strata、不下载；真 GPU 机器完整安装没有记录）· 断点：Strata Terminal 只走 GitHub（`install_engine.sh:32`，无国内备用，本机 6 次访问 github.com 4 次 SSL 失败，单机单次观测）；最小模型 58 GB（Familiar 的选型表要内存+显存 ≥ 31.6 GB，`install_engine.sh:54-61,71-78`）；失败只有「哪一步 + 日志最后一条」（`:240`）；入口只在首次就绪页，聊天条和设置 › 模型没有；systemd 单元参数与 备用服务器 现用值不同（`--parallel 4 --context 131072 --offline` 对 `--kv int8 --kv-resident --spec`，影响没实测，`install_engine.sh:256-271`） · 用户要做：点一次按钮，等几十分钟到数小时（预计时间由脚本给出）。
- **C4 Linux Core + 无引擎 + 无 NVIDIA** — 没有 GPU：走云 API / 口令。`detect_engines.sh:667-675` 的文案已经是「没有 NVIDIA 显卡，也没检测到推理引擎 …填一个服务商的 API key 或朋友分享的共享算力口令就能开始；局域网里别的机器上有引擎的话，「让 Familiar 帮我配」会把它找出来」 · ✅（与用户的新原则一致）。**有 AMD / Intel Arc 显卡的 Linux**：Strata 上游支持（§3.2），Familiar 的 `install_engine.sh` 因 `nvidia-smi` 空而拒绝（`:139`）· ❌（后置）· 用户要做：填 key / 口令；或自己装 Strata 后让 Core 自动认出。
- **C5 Linux 云主机 Core + 异机 GPU 引擎** — 异机 · 新用户：设置 › 模型手填地址（「自定义」来源，可带 key）；云主机出口是公网地址时 `lan_hosts()` 返回空，不扫局域网（`engines.py:142-154`）；用户自有 主服务器 / 备用服务器：组配置 `HA_MODEL_URL_<node>`（经 `model_peer_proxy.py` 的 Bearer 鉴权反代 + cloudflared）或 `HA_MODEL_TUNNEL_<node>`（ssh 转发，`deploy_core.sh:3,30,138`；`deploy_config.py:38-41` `peer_providers`） · 手填：✅ 代码（实际「云主机 Core 连新用户异机 GPU」的记录❓没找到）；自有链路：✅ 线上运行（`docs/archive/network-optimization.md` §4.2–4.3 记录多路径探测和隧道保活） · 断点：Strata 本身没有鉴权（`deploy_config.py:16-17` 注「无鉴权」），暴露到公网要自己加反代；`model_peer_proxy.py` 不随 Familiar 分发；云主机到家里 GPU 的网络可达性 Familiar 不负责 · 用户要做：自己把引擎地址（和 key）告诉 Core，网络自己打通。
- **C6 Linux Core 无任何推理** — 云 API / 口令 · ✅ · `NoModelEntry.tsx`（就绪页和聊天条两个 variant）· 断点：没有 · 用户要做：填 key 或粘口令。

**Core 在 Mac 本机**

- **C7 Mac Core + 同机 Strata（Metal）** — 同机 · Familiar 能检测并登记已经在跑的（纯 HTTP）；不装、不拉起 · 🔶：登记路径 ✅ 代码；「Mac + Strata + Familiar」组合的实测❓没找到 · 断点：用户要自己装并启动 Strata（上游 Mac 支持，§3），且端口要在探测表里（§3.4）；Familiar 的 `install_engine.sh` 不支持 Mac；官方文档里的 Mac 模型需要约 46 GB 起的统一内存（§3.3）；本机（M4 / 24 GB）`install_engine.sh --plan` 实测 `ok:false`、`mem_gb:0`（读不到 `/proc/meminfo`，且 `nvidia-smi` 空） · 用户要做：没有 GPU 级别内存的 Mac 填 key / 口令；内存够的用户自己装 Strata 再让 Core 认出（Familiar 不引导）。
- **C8 Mac Core + 同机其他引擎（Ollama / LM Studio / llama.cpp）** — 同机 · 同 C7 · 🔶 · 本机（M4）`detect_engines.sh` 实测：`engines:[]`、`guide.case=no_engine`、「这台机器没有 NVIDIA 显卡，也没检测到推理引擎，跑不了本地大模型」；装了 Ollama.app 的 Mac 上的实测❓没找到 · 断点：`detect_engines.sh` 的 GPU 判断只认 NVIDIA（`:362-364`），对 Apple Silicon 一律「没有显卡」；脚本不在本机核包里，所以「装了没开」看不到（**推断**，由脚本不在包里推出） · 用户要做：自己先启动引擎。
- **C9 Mac Core + 局域网 Linux GPU 机的引擎** — 异机 · 「让 Familiar 帮我配」/ 设置 › 模型「查找模型引擎」（`models.discover {lan:true}`，`web/src/pages/Models.tsx`）→ 扫 /24 候选 → 点选；或手填地址 · ✅ 代码（`engines.py:167-190` `_scan_lan`）；Mac→主服务器 的 ssh 隧道（`heyi_model_tunnel.sh`，端口 18794 → 主服务器 18099）是用户自有链路，在线运行 · 断点：Familiar 装出来的 Strata 只听 `127.0.0.1`，局域网扫不到（`install_engine.sh:271`）——所以「Mac Core + Familiar 装的 Linux 引擎」走的是「ssh 把 Core 装到那台 Linux 上」而不是跨机连引擎 · 用户要做：让那台机器上的引擎监听局域网地址再扫描，或手填。
- **C10 Mac Core + 云 API / 口令** — 异机 · 填 key / 粘口令 · 🟡：代码路径通（四端共用同一个 Core），**Mac 干净机上的填 key 实测记录：❓没找到** · 断点：没有 · 用户要做：填 key 或粘口令。

**Core 在 Windows 本机**

- **C11 Windows Core + 同机引擎（Strata Windows / Ollama / LM Studio）** — 同机 · 同 C7 · 🔶：Strata 上游有 Windows 构建（CUDA / HIP，§3.2）和 `install.ps1`；Familiar 一侧没有引擎安装、没有 bash（`engines.py:130`）；办公网测试机 实测：装完进主界面无任何模型（`verify-win-fresh-1630.md` §9.3–9.4） · 断点：同 C7，另外 Windows 日志目录 `%LOCALAPPDATA%\Strata` 与 `setup_tools.py:24-26` 不一致 · 用户要做：同 C7。
- **C12 Windows Core + 远端引擎（局域网 / 隧道）** — 异机 · 扫描（`_scan_lan` 是跨平台 Python）+ 点选，或手填 · ✅ 代码；隧道：Windows 版隧道脚本❓没找到（`heyi_model_tunnel.sh` 是 macOS launchd） · 断点：Windows 没有现成的「把远端引擎引到本机端口」的脚本 · 用户要做：手填远端地址。
- **C13 Windows Core + 朋友口令** — 异机（对方 Core） · 粘口令 · ✅ 办公网测试机 实测（`verify-win-fresh-1630.md` §11：备用服务器 定向分享兑换后聊天通）· 断点：「新用户的本机核默认没设共享中继：模型页写『还没设置共享中继，口令兑换不了』，要先点『采用』再确认」（§9.4、W-G5）；**在当前代码里是否已修：没核实** · 用户要做：粘口令（若 W-G5 仍在，还要先「采用」中继）。
- **C14 Windows Core + 云 API** — 异机 · 填 key · 🟡：代码通；填 key 的 Windows 实测记录❓没找到。

**手机 / 网页**

- **C15 手机 / 网页作为瘦客户端** — 不跑引擎，不跑 Core；用所连的 Core（电脑或服务器）的模型 · 手机上粘了朋友口令：提示「请先在电脑上打开 Familiar 完成配置，再用这个口令」· ✅（`onboarding.md` 返工段）· 断点：没有（设计如此）· 端侧 ASR 是例外，见 §6。

**跨平台组合**

- **C16 Core 在 Linux / 云主机，引擎在另一台 Mac / Windows（如家里 Mac Studio 跑 Strata Metal）** — 异机 · 同 C5 手填地址 · 🔶：Strata 本身支持（§3）；Familiar 没有任何针对「Mac / Windows 做引擎机」的引导或脚本；Strata 默认是否听局域网地址：❓没找到 · 用户要做：自己起引擎并让它能被 Core 访问。

### 5.4 矩阵里的空白格（汇总）

| 空白 | 涉及情况 | 性质 |
|---|---|---|
| 本机核没有「装了没开」的引擎发现（脚本不在包里） | C7 / C8 / C11 | 建议 |
| 探测端口没覆盖 Strata 常见默认端口（8095 等），桌面 App 默认端口没找到 | C7 / C11 | 建议（先核实） |
| GPU 判断只认 NVIDIA，Apple Silicon / AMD 一律「没有显卡」，文案「跑不了本地大模型」不准 | C4 / C8 | 建议 |
| Strata Terminal / 引擎包没有国内备用下载源 | C3 | **必须** |
| Strata 在 Mac / Windows / Linux-AMD 上的安装与拉起 | C4 / C7 / C11 | 后置 |
| 失败只有「哪一步 + 日志一行」，无类别 | C3 | 建议 |
| 装引擎入口只在首次就绪页 | C3 | 建议 |
| 引擎只听 127.0.0.1，局域网异机接不上，且无提示 | C9 / C16 | 建议 |
| Windows 本机核默认没设共享中继（W-G5） | C13 | **必须**（先核实是否已修） |
| 本机核没有录音 / 视频转文字模型 | §6 | **必须** |
| 卸载不清 Familiar 装的引擎 / 模型 | C3 | **必须**（已定） |
| Windows 没有远端引擎的隧道脚本 | C12 | 后置 |

## 6. ASR / TTS（唯一允许「小模型」的一类）

### 6.1 现状表

| 能力 | 平台 | 引擎 / 模型 | 模型从哪来 | 随包？要下载？ | 国内镜像 | 失败 / 不可用的表达 |
|---|---|---|---|---|---|---|
| 输入栏语音输入（听写） | **Mac 壳** | 系统 `SFSpeechRecognizer` + `requiresOnDeviceRecognition`，音频不出本机，不退回服务器（`macos/Sources/PamMac/Dictation.swift:1-3`） | 系统自带，语言包由系统管 | 不随包；不由 Familiar 下载 | 不适用 | 原因码：`unsupported_locale` / `no_on_device` / `mic_denied` / `speech_denied` / `restricted` / `no_input` / `busy` / `failed`（`Dictation.swift:1-6`），文案在 `web/src/lib/dictation.ts` |
| 同上 | **Windows 壳 / 浏览器** | 浏览器 Web Speech 且 `processLocally`（`web/src/lib/dictation.ts:1-5`）；Windows 壳是 Electron（`windows/package.json:5`） | 浏览器自带 / 可下载语言包（状态 `preparing`、`install_failed`） | 不随包 | 不适用 | `unsupported_browser` 等。**Windows 壳（Electron）里 Web Speech 的 `processLocally` 是否可用：❓没找到**（`windows/src/navigation.ts:54` 只处理麦克风权限）；**推断**可能不可用，没验证 |
| 同上 | **Android** | 自带 sherpa-onnx 流式模型为主（`streaming-zipformer-multi-zh-hans int8`，三个 onnx 合计约 76 MB，`asr_dist.py:49-58`），卡 / 配置差 / 引擎起不来时交给自己的 Core 识别（`voice/stream_asr.py`，CPU）；系统本机识别不参与 | 用户点「下载」后，按握手 `hello_ok.voice.asr_models` 里每个文件的 `urls`（Core 自己有这份才列，再公开镜像）取（`AsrModel.kt`，Range 续传，sha256）；Core 自己那份用到时才从 hf-mirror → HuggingFace 取（`asr_dist.py`，`PAM_ASR_MIRRORS` 可换） | 不随 APK（sherpa-onnx 原生库随 APK，arm64 only，`build.gradle.kts:58,124`）；模型要下载 | hf-mirror 优先；换镜像用 `PAM_ASR_MIRRORS`（没有构建参数了） | 「自动 / 只用手机 / 只用服务器」三档切换，条件：模型没下完 / 引擎起不来 / 内存低 / 跟不上语速 → 服务器；服务器不可用 → 留在本机；两边都不行如实说原因（`AsrRoute.kt:1-9`）；服务器侧原因：`off` / `no_engine` / `no_model` / `engine_failed`（`stream_asr.py:45-46`） |
| 同上 | **iPhone** | ❓没找到（`rg SFSpeech` 只命中 `macos/`） | — | — | — | — |
| 录音 / 视频转文字（`media_text`） | 设备（Android）上传 PCM；转写在 **Core**（CPU） | `sherpa-onnx==2.0.1`（`core/pyproject.toml:27`）+ `dist/asr/` 里的同一个模型（`media_text.py` 头注释：「用 Core 上的识别模型（voice/stream_asr，CPU）」） | 同上：Core 启动时在后台放进 `<PAM_HOME>/dist/asr/`（hf-mirror → HF，Range + sha256） | Core 的依赖随 `uv.lock`；**模型要下载**（约 76 MB） | 同上 | 识别组件 / 模型不可用时保留音频和队列，下次作业再转（`media_text.py` 头注释）；`status()` 给原因 |
| 手动放置识别模型 | Linux / Mac 运维 | `asr_model_stage.sh`（把 sherpa-onnx 模型目录放进 `dist/asr/`） | — | — | — | — |

### 6.2 各平台缺什么

- **Linux 服务器 Core**：识别模型清单在握手里常驻下发（带公开镜像地址），手机直接从公开镜像或 Core 取；Core 自己那份用到时才下（有端要 Core 识别、或有录音 / 视频待转），不再启动即放；国内走 hf-mirror 优先。下载失败有类别（`Stager.fail_reason`）并在 `voice.server.model.error` 里给出，隔一小时可再试。
- **Mac / Windows 本机核（`mac-solo` / `win-solo`）**：同样用到时才下，不依赖有没有安卓设备连上；桌面壳不内置识别引擎（Mac 先用苹果系统识别，不可用交给 Core；Windows 直接交给 Core）。依赖 `sherpa-onnx` 本身没有平台问题：PyPI `2.0.1` 有 `win_amd64`、`macosx_11_0_arm64`、`manylinux x86_64 / aarch64` 轮子（只读 `pypi.org/pypi/sherpa-onnx/2.0.1/json`）。
- **Mac 壳听写**：系统本机识别，Familiar 不下载任何东西；缺的只有系统本机包没装时的引导（只回原因码）。
- **Windows 壳听写**：没找到可用实现（见上表），可能整块缺失。
- **Android**：本机 + 服务器自动切换已完整；国内下载走 Core 的 hf-mirror。缺：Core 是本机核时模型不在（同上）。
- **iPhone**：听写没找到。
- **TTS**：全平台无可用实现；默认关、「不在支持范围内」。

## 7. 要补的功能（只列功能，不估工期；按「必须 / 建议 / 后置」分）

对每项过了用户的六条原则：完全本地、免费、尽量降低使用成本、不要说明 / 同意类文案、中继 / 下载地址可替换、将来开源。**所有「无 GPU」的情况只走云 API / 朋友共享，不装小模型（ASR / TTS 除外）。**

### 7.1 必须（否则某一类用户拿不到模型或卡死）

| # | 空白格 | 功能 | 用户可见效果 | 验收（可测） |
|---|---|---|---|---|
| M1 | C3 Strata Terminal / 引擎包只走 GitHub | `STRATA_FEED` 支持多个备用下载地址，按实测速度排序、慢了 / 失败自动换下一个（同 `deps-mirror` 的做法：源列表写 policy、用户可覆盖）；进度文字里写用了哪个源 | 国内 Linux GPU 服务器点「安装推理引擎」不再因 github.com 连不上卡在第一步 | 把主源指向一个不可达地址、备用指向本地假 feed：`terminal` 步成功，进度文字带源名；两源都不通：失败行带类别（见 S4） |
| M2 | §6 本机核没有识别模型 | Mac / Windows 本机核在用户打开「录音和视频转成文字」（默认开）且确有录音 / 视频源时，按需把识别模型放进 `dist/asr/`（hf-mirror → HF，Range + sha256，沿用 `asr_dist.py`）；不依赖有没有安卓设备连上 | 本机核上录音 / 视频转文字能用；不开这个功能的用户不下载 | 本机核（回环、无中继）打开开关后 `voice.server.available` 变真，`media_text` 转出一条；关掉开关不下载；断网重连从 `.part` 续 |
| M3 | C13 Windows 本机核默认没设共享中继（W-G5） | 先核实当前代码是否已修（`relay_suggest` / 共享中继默认值，`share_relay.py:4,20`（`RECOMMENDED` 官方中继「用户点『采用』才写进设置」）、`model_sources.py:395-404` 的 `share_redeem(relay=…)`）；仍在则：新用户粘口令后直接兑换，不要求先「采用」 | 无 GPU 的 Windows 用户粘一个朋友口令就能聊，不出现「还没设置共享中继」 | 全新 `win-solo` 数据目录下，用定向口令一次兑换成功并 `models.test` 通过；界面无「共享中继」字样（呼应「不要说明类文案」） |
| M4 ✅ | C3 卸载不清引擎和模型（**已实现，→ §10.4**） | 给 Familiar 装的东西打标记（`strata.service` 描述里已有「Familiar 自动安装」，`install_engine.sh:258`），`npx @yoliyoli/familiar uninstall` / `machine.uninstall` 时只清带标记的引擎、单元、`~/.local/share/strata`、`~/.local/state/strata`、HF / ModelScope 缓存里 Familiar 下的那部分；用户自己装的 Ollama / LM Studio / Strata 不动（**已定**） | 卸载后不留数十 GB 残留，也不删用户自己的东西 | 假 HOME 下装（`ENGINE_FAKE_INSTALL`）再卸载：标记的目录和单元清空；预先存在的无标记引擎目录原样保留 |

### 7.2 建议

| # | 空白格 | 功能 | 用户可见效果 | 验收 |
|---|---|---|---|---|
| S1 | C7 / C8 / C11 本机核看不到「装了没开」的引擎 | 把「停着的引擎」发现与拉起的 Python 实现放进 Core（不依赖 bash）：Mac 认 Ollama.app / LM Studio / `strata`，Windows 认已装的 Strata / Ollama / LM Studio，认出来直接拉起并登记（拉起的是用户自己装的引擎，不要确认文案） | 用户自己装了引擎但没启动，Familiar 自动把它拉起并接上 | 用假的可执行文件做单测：「引擎已装未启动」→ Core 拉起 → `models.list.usable=true`；没装的不报错 |
| S2 ✅ | C7 / C11 探测端口没覆盖 Strata 常见端口（**已加 8095，→ §10**） | 先核实 Strata 桌面 App 和 `strata launch` 的默认端口；把它们加进 `engines.PORTS`；识别仍靠 `/health service=="strata"` | 用户自己装的 Strata 不用手填地址就被认出 | 假 Strata 服务（`/health` 返回 `service:"strata"`）监听新端口时 `discover` 能认出并 `kind=strata` |
| S3 ✅ | C4 / C8 GPU 判断只认 NVIDIA（**已认 Apple / AMD / Intel Arc，→ §10**） | `detect_engines.sh` 与 `engines` 的机器信息认 Apple Silicon（统一内存）和 AMD / Intel；`guide` 文案不再对 Mac / AMD 说「没有 NVIDIA 显卡，跑不了本地大模型」，改成「这台机器没检测到推理引擎」；没有 GPU 的文案保持现在的「填 key / 口令」 | Mac / AMD 用户不被错误告知「没显卡」 | `test_detect_engines.sh` 增 Apple / AMD 用例：`guide` 文案不含「没有 NVIDIA 显卡」；`mem_gb` 在 macOS 读对 |
| S4 ✅ | C3 失败无类别（**已实现 `FAILURE:` 行，→ §10.3；类别和原设想略有不同**） | `STEP:fail:<步>:<类别>:<说明>`，类别：网络 / 磁盘 / 权限 / 显存不足 / 引擎崩溃 / 用户取消；各端按类别给下一步动作（重试 / 换源 / 清磁盘） | 失败时看到原因类别和可点的下一步，而不是日志一行 | 6 类各一个单测；web / Mac / Android 解析器都认类别 |
| S5 | C3 入口只在首次就绪页 | 设置 › 模型 和聊天里「还没有可用的模型」条，在 `engine_plan.ok`（有 NVIDIA 的 Linux Core）时也出现「安装推理引擎」；Android 也能显示进度（读 `models.engine_progress`） | 装完首次配置之后仍能找到装引擎的入口 | web 单测：`variant="chat"` 和设置页在 `engine_plan.ok` 时出现入口；Android 单测：进度文字来自 `engine_progress` |
| S6 | C9 / C16 引擎只听 127.0.0.1，局域网异机接不上，且无提示 | `engines.discover` 对「同一台局域网机器的 127.0.0.1 引擎」无法扫到这件事，在候选列表底部给一条「引擎需要监听局域网地址」的提示（只在用户点了「查找」且无结果时出现）；`install_engine.sh` 可选 `--host` | 用户知道为什么扫不到 | 假引擎只听回环时 `discover(lan=True)` 无候选且带 `hint`；`install_engine.sh --plan --host 0.0.0.0` 输出的单元带 `--host 0.0.0.0` |
| S7 | C3 单元参数与 备用服务器 不一致 | `install_engine.sh` 的 `--parallel` / `--kv` / `--kv-resident` / `--spec` 做成 `ENGINE_*` 变量，默认对齐 备用服务器 现用值；真机对照后再定默认 | 新装引擎的并发 / 速度与自家机器一致 | 假安装测试里单元文件带这些参数；真机对照（NOT RUN） |
| S8 | C12 Windows 没有远端引擎隧道脚本 | `heyi_model_tunnel.sh` 的 Windows 版（计划任务 / 服务），或把「保活 ssh 隧道」做进 Core 的来源配置 | Windows 用户能稳定连到远端引擎 | 断开后 N 秒内自动重连（对照 `archive/network-optimization.md` §4.3 的判死参数） |
| S9 | AI 助手文档（`ai-server.md`）只会装 Ollama | 与「没有 GPU → 云 API / 口令」和「有 NVIDIA → 可装 Strata」对齐；去掉与「不要同意类文案」冲突的规则 7 的确认话术（或明确它只针对 sudo） | 助手路径与应用内路径一致 | `site/agent-prompt/gen.py --check` 通过；Codex 复测「没有引擎」分支 |

### 7.3 后置（先把情况摸清楚，不一上来全做）

- **~~Strata 在 Mac（Metal）/ Windows（CUDA / HIP）/ Linux-AMD / Linux-Intel Arc 上的「装 + 启动」~~（已实现，→ §10；Intel Arc 上游不替用户下权重，只能给出原因和下一步）**：当时要补的是平台与硬件识别（Apple 统一内存、macOS ≥ 15、Windows CUDA / HIP）、守护方式（用上游 `strata runtime start`，或 launchd / 计划任务，替代 `systemd --user`）、Windows / Mac 日志目录、`install.ps1` 通路、国内 feed。前提是 §3 里没找到的几项先实测（24 GB Mac、`runtime start` 的行为、`/v1/status` 在 Mac / Windows 的字段、默认端口）。
- **llama.cpp 等其他引擎**：只在「检测并登记」层面保留，不做安装。
- **TTS / 朗读 / 语音通话**：见 Q4。
- 多卡拆分、Intel Mac、Windows on ARM（Strata 上游也不支持）。
- 手机本地模型；把几十 GB 的模型打进安装包；官方云 / 账号体系。

## 8. 需要用户拍板的问题

只列真正的产品决策。「卸载只清带 Familiar 标记的」「无 GPU 走云 API / 朋友共享」「不要默认小模型」「Strata 与 llama.cpp 都可以、后置」已经定过，不再问。

| # | 问题 | 选项 | 推荐 | 理由 |
|---|---|---|---|---|
| Q1 | Strata 下载件（Terminal、引擎包，几百 MB；不含 58–92 GB 模型）要不要镜像到自己的下载口 | (a) 不镜像，只把下载源做成可替换（现状 `STRATA_FEED` + M1 的备用源）；(b) 镜像 Terminal / `install.sh` / feed 到自己的下载口，作为备用源之一；(c) 连引擎包一起镜像 | **(b)** | 上游是 MIT（可再分发，需保留版权声明），feed 带签名（`strata-feed.json.sig`，`install.sh` 在装完后用 Terminal 自己验）；国内 github.com 不稳（本机 6 次访问 4 次 SSL 失败，单次观测）；模型走 ModelScope / hf-mirror，不进你的带宽。(c) 带宽成本高，与「尽量降低使用成本」相冲 |
| Q2 | 同时有多个来源（本机引擎、朋友共享、云 API 自己的 key）时的默认使用顺序和故障切换 | (a) 用户自己拖顺序，新来源排最后（现状）；(b) 默认「本机引擎 > 朋友共享 > 自己的付费 key」，新登记的本机引擎自动排第一；(c) 保持现状，只在用户有付费 key 时问一次（已有 `models.paid_fallback`：ask / allow / never，`model_sources.py:41-42`） | **(b)** | 与「尽量降低使用成本」一致：本机免费 > 朋友共享免费 > 付费；已有付费兜底开关管花钱这一半，缺的是「新引擎自动排前面」。需要你确认「朋友共享排在本机引擎之后」是不是你要的 |
| Q3 | 本机核（Mac / Windows）的识别模型（约 76 MB）什么时候下 | (a) 不下，录音 / 视频转文字在本机核上不可用（现状）；(b) 用户第一次有录音 / 视频要转时才下（M2）；(c) 装 Core 时就一起下 | **(b)** | 76 MB 体量小，按需下载不需要确认文案；(c) 对不用这个功能的用户是白占流量；(a) 让「Windows 本机服务没有转写组件」成为常态 |
| Q4 | TTS / 朗读 / 语音通话要不要进路线 | (a) 继续「不在支持范围内」；(b) 先做系统自带 TTS（Mac `AVSpeechSynthesizer`、Android `TextToSpeech`，不下载模型）；(c) 装开源 TTS 小模型（与 ASR 一样随 Core 放） | **(b)** | 用户说小模型只有 ASR / TTS 例外；系统 TTS 不下载、零成本、不需要说明文案；(c) 体量和各平台推理引擎适配都要新做。系统 TTS 在各平台是否够用属**推断**，没验证 |

## 9. 上一版功能 / 问题清单的去向

| 上一版条目 | 本版 |
|---|---|
| M1 按硬件推荐本机小模型 | **删除**（用户：不要默认小模型）；其中「GPU 判断认 Apple / AMD、文案改准」保留为 S3 |
| M2 模型下载器（多镜像、续传） | 拆开：Strata 自己的权重下载（HF→ModelScope 8 秒探测，续传靠 Strata）保持现状，不另造；Terminal / 引擎包备用源 → M1；识别模型 → M2（本版） |
| M3 Terminal 国内备用源 | 本版 M1 |
| M4 Mac / Windows 本机核引擎发现 + 拉起 + 装小模型 | 「发现 + 拉起」→ S1（建议）；「装小模型」**删除** |
| M5 入口装完之后也能找到 | 本版 S5 |
| M6 失败分类 | 本版 S4 |
| M7 卸载联动 | 本版 M4（已定） |
| S1 评估 Strata 在 Mac / Windows 的支持 | 已查清（§3），实测项列入后置 |
| S2 `GPU_BW_GBPS` 加 Apple / AMD | 并入 S3（并发估算）——保留为建议的子项 |
| S3 单元参数对齐 | 本版 S7 |
| S4 `ai-server.md` | 本版 S9 |
| S5 guide 文案分档 | 并入 S3 |
| S6 安装前确认 | 并入 S9 与 Q1 之外的原则；`install_engine.sh:179` 的 `[y/N]` 只在 TTY 保留 |
| Q1 默认引擎 | **取消** |
| Q2 分发 / 镜像 Strata | 改写为 Q1（许可已找到） |
| Q3 无 GPU 默认小模型 | **取消**（已决定） |
| Q4 模型下载镜像顺序 | 并入 M1 / M2 的「按实测速度排序」，不再单独问 |
| Q5 自动装 vs 点按钮 | 取消（后置；Strata 安装当前只对 Linux+NVIDIA，点按钮保持现状） |
| Q6 卸载清不清 | 已定 |
| Q7 Strata 与 Familiar 的关系 | 合并进 Q1（许可 MIT 已查到；与你团队的关系仍没找到，但不影响镜像决定） |

---

## 附录 A. 脚本与代码清单（上一版 §3，保留并修正）

### A.1 core/（Core 随包 / 服务器）

| 位置 | 做什么 | 平台 / 引擎 | 类别 |
|---|---|---|---|
| `core/scripts/install_engine.sh`（312 行） | 6 步：`detect`（nvidia-smi、`/proc/meminfo`、`df`）→ `plan`（`PLAN_TABLE` + `plan_pick` 按内存+显存选模型）→ `terminal`（官方 install.sh）→ `model`（`strata install … --no-start`，10 秒一行 `PROGRESS`）→ `unit`（systemd user 单元 + `enable-linger`）→ `wait`（等 `/v1/models`，最多 1800 秒）。`--plan` 只输出一行 JSON；`--dry-run`；`--yes`；`--model` | **仅 Linux + NVIDIA + systemd**；仅 Strata | **装** |
| `core/scripts/detect_engines.sh`（831 行） | 在跑的端口 → 停着的 systemd 单元 → 停着的 docker 容器；机器信息（GPU / 内存 / 磁盘）；每个引擎的 `local_models`、`auto_start`；`guide`（`no_engine` / `no_weights`）。纯 bash，缺 python3 也能出 JSON | Linux（读 `/proc/meminfo`）；macOS 也能跑（本机实测 `mem_gb: 24`） | 检 |
| `core/scripts/install_core.sh`（809 行） | 装 Core：`preflight → download → install → detect → register → start`。`detect` 步只调 `detect_engines.sh`，输出 `DETECT_RESULT:<base64>` 给进度页；**不装引擎、不下模型** | Linux + systemd；国内自动换 uv / Python / Chromium 镜像 | 检 |
| `core/scripts/uv_sync_mirrors.sh`、`core_env.py` | 依赖（**不是模型**）按测速选 PyPI / 清华 / 阿里云，慢了换源，装不上用上一版环境 | Linux / Mac / Windows 本机核 | 装（只装 Python 依赖） |
| `core/scripts/deploy_mac_local.sh` | Mac 本机核 launchd 安装（调 `macos/scripts/install_core.py`） | macOS | 装 Core，不装引擎 |
| `core/src/pam/model/engines.py`（550 行） | `PORTS/NAMES`（32-34）、`probe`（80）、`discover`（193，含 `lan` 扫 /24）、`adopt`（233）、`autosetup`（292，30 秒节流，`kick` 342，`attach` 363 在 `gateway.py:2251` 启动时调）、`install_plan/progress/start/cancel`（390/415/455/482，起新会话 `bash install_engine.sh --yes`，日志 `<data>/logs/engine-install.log`，Core 重启后接着盯）、RPC `models.discover/adopt/autosetup/engine_plan/engine_install/engine_progress/engine_cancel`（owner 设备才行） | Core 所在平台；**`SCRIPT` / `INSTALL_SCRIPT` 都指 `parents[2]/scripts/…`，包里没有就退化** | 检/登/装（装 = 调上面的脚本） |
| `core/src/pam/tools/setup/__init__.py` | agent 工具 `setup`：`status / probe / logs / connect / test / tune / engine / module / entry`。`engine {plan, progress}` 不问；`install / upgrade / start / stop / restart` **每次问**（`_engine_approval`，313）。`INSTALLERS = {"ollama": "curl -fsSL https://ollama.com/install.sh｜sh"}`（23）；别的引擎回「只会装 Strata 和 Ollama」（333） | Linux；Strata / Ollama | 装 |
| `core/src/pam/cli_setup.py` | `pam setup status｜discover｜autosetup｜adopt`，给 AI 助手和命令行用，调同一批 RPC | — | 登 |
| `core/src/pam/model/engine_probe.py` | 登记后的自检：`engine_facts`（91-110：Strata `/v1/status` → `concurrency.serving`、`machine.gpu.name`；llama.cpp `/props total_slots`）、`engine_info`（上下文 / 加载状态 / 在跑请求数）、`run_all`（输出上限 / 上下文 / 闲置卸载 / 取消；全部 `required=false`，不挡登记） | 所有引擎 | 检 |
| `core/src/pam/model/model_sources.py` | 来源登记表；`PRESETS`（48-56：OpenAI / Anthropic / 百炼 / DeepSeek / Kimi / OpenRouter / 自定义）；`models.test` 三项；`share_receive` 兑换朋友口令；保存来源时读引擎自报并发（`engine_facts`，808） | — | 登 |
| `core/src/pam/model/model_gate.py` | `GPU_BW_GBPS` 显存带宽表（190-193，**没有 Apple 芯片**）、`best_estimate`（并发 = 带宽 ÷ (`bytes_per_token_gb` 5.6 × `target_tok_s` 80)，不超过引擎自报路数）。**这是并发估算，不是选模型** | — | — |
| `core/src/pam/voice/asr_dist.py` | **仓库里唯一的「国内镜像下载 + 断点续传 + sha256 校验」实现**（语音模型）：先 `hf-mirror.com` 再 `huggingface.co`，`.part/`、Range 续传，大小和 sha256 对上才放行；`PAM_ASR_MIRRORS` 环境变量可换托管地址（119 行）——「下载源可替换」的现成先例 | 所有 | 装（语音模型，非 LLM） |
| `core/src/pam/datalife/uninstall.py` | `machine.uninstall`：解除中继、停服务、删整个数据目录。**不碰** `~/.local/share/strata`、`~/.local/state/strata`、`strata.service`、HF / ModelScope 缓存 | systemd / launchd / 进程 | — |
| `core/src/pam/conf/deploy_config.py` | 写 config.toml；预设节点 主服务器 / 备用服务器 默认 `127.0.0.1:18099` Strata；`--engine-url/--engine-model/--engine-kind` 兜底（老安装包） | — | 登 |

### A.2 （用户自己的 主服务器 / 备用服务器，**不随 Familiar 分发**）

| 位置 | 做什么 |
|---|---|
| `model_guard.py` + `install_model_guard.sh` | 每分钟发极小文字 + 读图请求，连续失败重启 `strata.service`（`GUARD_UNIT` 默认值） |
| `model_peer_proxy.py`、`model_peer_tunnels.sh`、`model_peer_probe.sh` | 给 Strata 前面加 Bearer 鉴权反代 + cloudflared，组内备用 |
| `heyi_model_tunnel.sh`、`scripts/probe_heyi_model.sh` | Mac→主服务器 的 Strata ssh 隧道（18794→18099）和探测 |
| `asr_model_stage.sh`、`mirror_probe.py`、`public_cn_dl.sh` | 语音模型手动放置；国内下载口探测（安装包，不是模型） |
| `self_host.sh` | `install_core.sh` 的无问题外壳；不装引擎 |

### A.3 端侧

| 位置 | 做什么 | 平台 |
|---|---|---|
| `macos/scripts/package_core.sh:20-31` | 打 App 内 Core：只拷 `core/src`、`diary/src`、uv、`run-core`、`install-core`；**没有 `core/scripts/`** | macOS |
| `macos/scripts/build_app.sh:142-144` | 把 `install_core.sh`、`install_engine.sh` 拷到 `Resources/` 根（供 Mac **ssh 到别的服务器**时上传执行，不是给本机核用） | macOS |
| `macos/scripts/run_core.sh` / `install_core.py` | 本机核 `mac-solo`：`~/.pam-solo`、端口 18820、launchd；Python 3.12 + 依赖按测速选镜像。**不涉及引擎和模型** | macOS |
| `macos/Sources/PamMac/OwnMachineInstaller.swift:240-306` | ssh 上传 `/tmp/pam_install_engine.sh`；`enginePlan()`、`installEngine()`（`bash … --yes`）、`cancelEngineInstall()`（按进程组 TERM→KILL） | macOS → 远端 Linux |
| `macos/Sources/PamMac/OwnMachineModel.swift:482,732-770` / `EnginesView.swift:81,153` | 检测结果里 `auto_start==true` 且没在跑的引擎直接起；`has_nvidia && engines.isEmpty` 时出「安装推理引擎（约 N 分钟、占 X GB）」按钮；装完把 Strata 补进检测结果 | macOS ssh 流程 |
| `macos/Sources/PamMac/FirstOpenView.swift:285` | 「在这台 Mac 上运行」页文案：「没有显卡也可以：模型用自己的 API」 | macOS |
| `windows/scripts/package_core.mjs:35-36` / `windows/src/local-core.ts` | Windows 本机核 `win-solo`：包里只有 `core/src`、`diary/src`、uv.exe；起 Python → `core_env.py ensure` → `pam serve`。**没有 `core/scripts/`、没有 bash** | Windows |
| `core/src/pam/model/engines.py:130,390-393` | `_script()` 对 `os.name == "nt"` 直接返回 `{}`；`install_plan()` 在 `INSTALL_SCRIPT` 不存在时回 `{ok:false, reason:"这台 Familiar 不带引擎安装脚本"}`（390-393） | Windows / Mac 本机核 |
| `web/src/components/NoModelEntry.tsx:82-190` + `web/src/lib/engineSetup.ts:91-115` | `variant="ready"`（就绪页）里的 `EngineInstall`：`models.engine_plan` → 按钮「安装推理引擎（约 N 分钟、占 X GB）」→ `engine_install` → 每 5 秒 `engine_progress` → `engine_cancel`；`variant="chat"`（聊天条）只有「让 Familiar 帮我配 / 填 key 或口令」，**没有安装入口** | web / Windows 壳内嵌页 / Mac 壳内嵌页 |
| `web/src/pages/OwnMachine.tsx:156` | 唯一挂 `NoModelEntry variant="ready"` 的页面（「接上我的服务器」就绪步） | web |
| `web/src/pages/Models.tsx:448-` | 设置 › 模型 的「查找模型引擎」（`models.discover {lan:true}`）和「让 Familiar 帮我配」；**没有安装入口** | web |
| `android/…/ownmachine/OwnMachineSetup.kt`、`InstallProgress.kt` | ssh 代装 Core（`install_core.sh --background` + `--poll`），解析 `STEP:` / `DETECT_RESULT`；就绪页接 `models.autosetup` 候选。**Android 里没有任何 `engine_install` / `install_engine`**（`rg` 零命中） | Android |
| `site/public/download/ai-server.md:135-168` | AI 助手路径第 5 步：`pam setup autosetup / discover --lan / adopt`；没有引擎时第 3 条：先问用户，同意后装 Ollama（官方脚本，要 sudo）再 `ollama pull` | Linux 服务器 |
| `site/public/download/ai-server.md:35,218` | 「情况 C」这台是 Mac / Windows：**不装服务端**，Ollama / LM Studio 在跑会被自动接上，没接上去设置 › 模型 › 查找模型引擎 | Mac / Windows |

### A.4 测试

- `e2e/own_machine/test_install_engine.sh`：假 strata / systemctl / curl，隔离 HOME，覆盖 `--plan`（有 / 无 GPU、磁盘不够、错误 id）、全流程、`strata install` 失败、选型分档。**本次重跑全部通过**。
- `core/tests/test_detect_engines.sh`：74 通过。
- `core/tests/test_engines.py`、`test_engine_selftest.py`、`test_setup_tools.py`：本次没跑（需要 uv 环境）。
- **真下载、真断点续传、真 GPU 机器上的完整安装：本调查没跑**（见附录 F NOT RUN）。

## 附录 B. 现状总表（上一版 §4，保留）

| 能力 | 状态 | 位置 | 备注 |
|---|---|---|---|
| 认出在跑的引擎并零问题登记 | ✅ 代码里有，四端共用一个 Core 实现 | `engines.py` | Mac/Windows 本机核也有（端口探测）；没有 `detect_engines.sh` 补充 |
| 认出停着的引擎 | 仅服务器 / Linux | `detect_engines.sh` | 本机核包不带脚本（推断：Mac/Windows 看不到「装了没开」的 Ollama.app / LM Studio） |
| 拉起停着的引擎 | Mac ssh 流程自动起 `auto_start`；Core 侧只能 agent `setup.engine start`（每次问） | `OwnMachineModel.swift:482`；`setup_tools.py:313` | journey 3.15 的「问不问」分歧在代码里是两个答案并存 |
| 按硬件选模型尺寸 | 仅 Strata，Linux+NVIDIA | `install_engine.sh:71-78` | 内存+显存 −5 分档，最小档要「内存+显存 ≥ 31.6 GB」 |
| 并发估算 | ✅ | `model_gate.py:190-` | 带宽表无 Apple 芯片 |
| 装引擎 | 仅 Strata，仅 Linux+NVIDIA；Ollama 仅 agent / AI 助手 | 见上 | 无 Mac / Windows / Android |
| 下载模型 | 仅 Strata（`strata install`）；其余引擎只打印命令 | `install_engine.sh:196-202`；`detect_engines.sh:679-685` | |
| 国内镜像 | 模型权重：`ENGINE_SOURCE=auto` → HF 8 秒连不上就 ModelScope；Strata Terminal 只走 GitHub（`STRATA_FEED` 可换，无默认备用）；Python 依赖有测速选源 | `install_engine.sh:28,32,199` | 见附录 D |
| 进度 | `STEP:` 六步 + 每 10 秒 `PROGRESS` JSON（已下 / 速度 / 还要几分钟，文字脚本拼好各端原样显示） | `install_engine.sh:205-239` | |
| 失败分类 | **只有「哪一步 + 日志最后一条报错」**，没有类别码 | `install_engine.sh:240` | `install_core.sh` 有按原因分（磁盘 / 权限 / 下载 Python / 网络） |
| 中断 / 续装 | 取消：进程组 TERM→KILL；重试「接着已下好的」依赖 Strata 自己断点续传；Core 重启后接着盯 | `engines.py:482-509,363-377` | 续传靠 `strata install`，**真机没验**（测试用假 strata） |
| 登记成来源 | ✅ 装完 `_watch_install` → `kick` → `autosetup` | `engines.py:450-453` | |
| 卸载清理引擎 / 模型 | ❌ | `uninstall.py` | 不碰 Strata 的任何目录和缓存 |


## 附录 C. 甲类新用户各平台的现状路径图（上一版 §5，保留）

> 注：本附录按「甲类用户从下载链接来」逐平台画路径。按用户更正，「没有 GPU 的机器走云 API / 朋友共享、不装小模型」，所以下列路径里的「没有装引擎 / 下模型」不再是断点，只有 Linux+NVIDIA 的安装路径（C-4 服务器一节）里的断点仍然成立。

### C-1 Mac

```mermaid
flowchart TD
  A[下载链接 → familiar-mac.zip] --> B[首次打开分流页]
  B -->|在这台 Mac 上运行| C[SoloCore: launchd + Core 18820]
  B -->|接上我的服务器 ssh| S[服务器路径 见 C-4]
  C --> D{127.0.0.1 上有在跑的引擎?}
  D -->|有 Ollama/LM Studio/llama.cpp…| E[autosetup 零问题登记 → 能聊天]
  D -->|没有| F[聊天条: 还没有可用的模型]
  F --> G[让 Familiar 帮我配 → 局域网扫描候选]
  F --> H[填 API key / 输朋友口令]
  F -.无.-> X[✗ 没有装引擎 / 下模型]
```

- **现状一句话**：能装 Core、能认已在跑的本机引擎，但不会装任何本机引擎，也不会下模型；页面文案自己写「没有显卡也可以：模型用自己的 API」。
- **证据**：`FirstOpenView.swift:285`；`package_core.sh:20-31`（只拷 `core/src`）；`engines.py:390-393`（`install_plan` 在没脚本时 `ok:false`）；本机实测（Apple M4 / 24 GB）：`install_engine.sh --plan` → `ok:false, reason:"没检测到 NVIDIA 显卡…跑不动 Strata"`，且 `mem_gb:0`（读不到 `/proc/meminfo`）；`detect_engines.sh` → `engines:[]`, `guide.case=no_engine`, 文案「这台机器没有 NVIDIA 显卡，也没检测到推理引擎，跑不了本地大模型」。
- **断点**：① 本机核没有「装 / 下」；② 脚本不在包里，Mac 上连「装了没开」都看不到（推断，由脚本不在包里推出）；③ `detect_engines.sh` 的 GPU 判断只认 NVIDIA，对 Apple Silicon 一律说「没有 NVIDIA 显卡 …跑不了本地大模型」；按用户更正，「没有 GPU 走云 API / 朋友共享、不装小模型」，所以这条文案对无 GPU 的 Mac 是对的，对内存足够跑 Strata Metal 的 Apple Silicon 是不准的（§5.4、S3）；④ `GPU_BW_GBPS` 没有 Apple 芯片，并发只能落默认值 2。
- **ssh 到别的 Linux 服务器**：Mac 上传 `install_core.sh` → 检测；有 NVIDIA 且没引擎出「安装推理引擎」按钮，用户点了才装（`EnginesView.swift:81`）。

### C-2 Windows

```mermaid
flowchart TD
  A[下载链接 → Familiar-Setup.exe] --> B[首次打开: 分流 / 口令页]
  B -->|我没有服务器 → 在这台电脑上运行| C[win-solo: core_env.py ensure → pam serve 18820]
  C --> D[进主界面]
  D --> E{本机 Ollama/LM Studio 在跑?}
  E -->|是| F[autosetup 登记]
  E -->|否| G[还没有可用的模型]
  G --> H[手动: 填 key / 输朋友口令 / 采用中继再兑换]
  G -.无.-> X[✗ 没有装引擎 / 下模型; 没有 bash, 没有 ssh 代装]
```

- **现状一句话**：办公网测试机 实测装完进主界面没有任何模型，只有手动加来源或朋友口令；之后用 备用服务器 的定向分享口令才聊上。
- **证据**：内部规格文档（未随仓库发布） §9.3「第二次在这台电脑上运行 —— 通过」后 §9.4「新用户的本机核**默认没设共享中继**：模型页写『还没设置共享中继，口令兑换不了』，要先点『采用』…」、§11「办公网测试机 经运行中的 Core RPC 兑换，新来源…」；`windows/scripts/package_core.mjs:35-36`；`engines.py:130`；`docs/design/onboarding.md` §5「Windows 壳没有 SSH 代装」。
- **断点**：同 Mac；另外 ① `_script()` 对 `nt` 返回空，Windows 上 `detect_engines.sh` 永远不会跑；② 没有 bash，`install_engine.sh` 即使进了包也跑不起来；③ 首次装依赖在慢网下 20 分钟以上没装完（W-G1，办公网测试机 §9.2）。后来 `docs/design/deps-mirror.md` 做了测速选源 + 慢了换源，**但那是 Python 依赖，不是模型**；④ W-G5「默认没设共享中继」在当前代码里是否已改，没核实。

### C-3 Android / iPhone

```mermaid
flowchart TD
  A[下载链接 → APK / TestFlight] --> B[首次打开]
  B -->|有电脑上的 Familiar| C[扫码 / 粘贴加入链接, 用电脑的 Core 和模型]
  B -->|有 Linux 服务器| D[Android: ssh 代装 Core, install_core.sh --background]
  B -->|只有朋友口令| E[提示: 请先在电脑上打开 Familiar 完成配置, 再用这个口令]
  D --> F[就绪页: models.autosetup 候选 / 填 key / 口令]
  D -.无.-> X[✗ 没有装引擎按钮]
```

- **现状一句话**：手机是瘦客户端，不配服务、不装引擎、不下模型。
- **证据**：`docs/design/ios-node.md:3`（iPhone 是连 Core 的瘦客户端）；`docs/design/onboarding.md` 返工段「手机……不尝试配置，只提示『请先在电脑上打开 Familiar 完成配置，再用这个口令。』」；`android/…/ownmachine/*.kt` 里 `rg engine_install|install_engine` 零命中。
- **断点**：Android 代装 Core 时看得到 `detect` 步结果和 autosetup 候选，但 GPU 服务器上没引擎时没有「安装推理引擎」入口（Mac ssh 流程有，Android 没有）。

### C-4 服务器（`curl｜bash` 装 Core）

```mermaid
flowchart TD
  A[bash -c curl familiar.yoliyoli.uk/install] --> B[preflight → download → install → detect → register → start]
  B --> C[detect: 只检测 DETECT_RESULT]
  C --> D[Core 启动: engines.attach → autosetup]
  D -->|有在跑的引擎| E[登记 → 能聊天]
  D -->|没有| F[Core 在跑, 无模型]
  F --> G{入口}
  G -->|web 就绪页 OwnMachine| H[安装推理引擎 按钮: 有 NVIDIA 才出]
  G -->|agent setup.engine install| I[审批卡 → Strata 或 Ollama]
  G -->|AI 助手文档| J[问用户 → 装 Ollama + ollama pull]
  G -->|填 key / 朋友口令| K[能聊天]
  H --> L[install_engine.sh: Strata + 60–90GB 模型 → systemd → autosetup 登记]
```

- **现状一句话**：服务器上引擎本来就在跑才有模型；没有的话要用户去 web 就绪页点按钮（有 NVIDIA 时），或让 agent / AI 助手装。无 GPU 机器只剩 key / 口令。
- **证据**：`install_core.sh:554-589`（detect 只检测）；`NoModelEntry.tsx:190`（按钮只在 `variant="ready"`）；`engines.py:455-480`；`detect_engines.sh:669-671`（有 / 无 NVIDIA 的 guide 文案）；`ai-server.md:166`。
- **断点**：① 入口只在首次接服务器的那一刻，之后聊天条和设置 › 模型里都没有；② 非 NVIDIA（AMD、无卡）没有路；③ Strata Terminal 只走 GitHub。

### C-5 「让 AI 助手帮我装」

- 甲文档 `https://familiar.yoliyoli.uk/download/ai-server.md`（线上同源 `site/public/download/ai-server.md`）：三种情况——远程 Linux、这台是 Linux、这台是 Mac / Windows（走本机核，Ollama / LM Studio 在跑会被自动接上，`ai-server.md:35,218`）。规则 7：「模型引擎（Ollama 等）…不算『Familiar 本身』：说明要装什么、多大、要不要 sudo，用户明确同意才装」（`ai-server.md:25`）。
- 没有引擎时：看显卡 → 用户同意后装 Ollama（`curl … ollama.com/install.sh｜sh`，要 sudo，会建系统服务）→ `ollama pull <模型名>`（模型名由助手按显存定）→ `pam setup autosetup`（`ai-server.md:166`）。
- 没写：Strata、Mac / Windows 本机引擎、国内镜像。
- 实测：onboarding.md §3.4 记 2026-11-11 Codex 照文档在 备用服务器 新建的普通用户上一次过，但那台**引擎本来就在跑**（Strata 18099），没有验「没有引擎要装」的分支。


## 附录 D. 硬件判断、镜像、进度、失败、续装（上一版 §6，保留）

| 项 | 现状 | 证据 |
|---|---|---|
| 选模型 | 只有 Strata 有：`t = 内存 + 最大单卡显存 − 5`，≥62 → IQ3_S；≥46 → IQ3_XXS；≥38 → Swift IQ2_XS；内存≥44 → Q2_0；内存≥28 → Coder IQ1_M；内存+显存≥39 → Gyro-M；≥31.6 → Gyro-S；再小装不了。**最小的模型也是 58 GB 的 MoE**；Familiar 的选型表要内存+显存 ≥ 31.6 GB。注意这是 Familiar 自己的表：Strata 官方 Mac 文档写 32–48 GB 的 Mac 可以从 SSD 流式读专家（`MAC.md`），所以「24–32 GB 就装不了」不是上游的结论 | `install_engine.sh:71-78`；本机 `--plan` 实测 |
| 磁盘 | 下载量 + 15 GB 余量（+ 低内存模式再加专家拷贝）；不够 `ok:false` | `install_engine.sh:66,153` |
| 停着的引擎能否拉起 | `detect_engines.sh` 的 `auto_start`：所选模型权重 × `AUTO_START_MEM_FACTOR`(1.2) ≤ 空闲显存之和（没卡比 `MemAvailable`）；已有引擎在跑则一律 `false` | `detect_engines.sh:14,586-620` |
| 并发（不是选模型） | 显存带宽 ÷ (5.6 × 80)；5090 / 5090 D = 1792 GB/s → 4；表里 A100 / H100 / 4090 / 3090 等，**无 Apple、无 AMD**；认不出显卡按引擎开的路数 //2，再没有按默认 2 | `model_gate.py:190-250`；`runs.toml:8-19`；`docs/compute-share-capacity.md:94-97` |
| 模型下载源 | `ENGINE_SOURCE=auto`：8 秒内连得上 `huggingface.co` 用 `huggingface`，否则 `modelscope`；`strata install --source …` 自己下载并校验 SHA；估时：每分钟 1 GB（`ENGINE_DL_MBPS=16.7`）+ 8 分钟准备 | `install_engine.sh:28,199-201` |
| Strata Terminal 下载源 | `STRATA_FEED` 默认 `https://github.com/<owner>/Strata/releases/latest/download`，**无国内备用**；本机本次访问 github.com 6 次、2 次成功、4 次 `SSL_ERROR_SYSCALL`（另 `api.github.com` 两次无响应）；这是单机单次观测，不代表国内普遍情况，`hf-mirror.com` 200、`huggingface.co` 200（1.4 s）、`modelscope.cn` 302 | `install_engine.sh:32`；本次探测 |
| 其他镜像 | `deps-mirror`（PyPI / Python）：测速排序 + 慢了换源，源列表写 `policies/deps.toml`，用户可覆盖；语音模型 `asr_dist.py`：hf-mirror → huggingface，Range 续传 + sha256 | `docs/design/deps-mirror.md`；`asr_dist.py:61` |
| 进度 | `STEP:start/done/fail:<id>` + 每 `ENGINE_PROGRESS_S`（10）秒 `PROGRESS:{step, done_gb, total_gb, mbps, eta_min, text}`，已下量按 Strata 数据目录 + HF / ModelScope 缓存增量算；各端只显示 `text` | `install_engine.sh:205-239`；`CONTRACT.md:1211-1223` |
| 失败 | `STEP:fail:<步>:<日志里最后一条含 error/fail/denied 的行>`；没有类别码；取消写 `STEP:fail:<步>:已取消安装…` | `install_engine.sh:240`；`engines.py:482-509` |
| 中断 / 续装 | 重试「接着已下好的」——靠 Strata；Core 重启后 `attach` 看到 pid 还活着就接着盯；Core 里 `progress` 读日志最后一次安装 | `engines.py:363-377,415-452` |


## 附录 E. 复验清单（只读，可直接重跑）

```bash
cd /Users/yoligehude/Documents/pam-wt-engine-doc

# 1. 线上 core-src 与基线逐字节一致（验证 §0 "线上有这条能力"）
curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=core&channel=src'   # version 0.3.9.73+458386
curl -fsS -o /tmp/core-src.zip https://familiar.yoliyoli.uk/v1/app/i/86a804b667141d0f/core-src.zip
shasum -a 256 /tmp/core-src.zip   # 86a804b6…c7d652f
unzip -p /tmp/core-src.zip core/scripts/install_engine.sh | shasum -a 256   # 5d86b5e1…
shasum -a 256 core/scripts/install_engine.sh                                # 同上
unzip -p /tmp/core-src.zip core/src/pam/model/engines.py | shasum -a 256          # cf70a53c…
shasum -a 256 core/src/pam/model/engines.py

# 2. Mac / Windows 本机核包不带脚本（源码结论）
sed -n 20,31p macos/scripts/package_core.sh        # 只拷 core/src、diary/src
sed -n 32,38p windows/scripts/package_core.mjs
sed -n 130p core/src/pam/model/engines.py                  # nt → {}

# 3. 本机只读实测（Apple M4 / 24 GB）
bash core/scripts/install_engine.sh --plan         # ok:false, 没检测到 NVIDIA, mem_gb:0
bash core/scripts/detect_engines.sh | python3 -m json.tool | head -30   # guide.case=no_engine

# 4. 离线测试
bash e2e/own_machine/test_install_engine.sh        # 全部通过（假 strata，不下载）
bash core/tests/test_detect_engines.sh             # 通过 74，失败 0

# 5. 引擎安装入口只在就绪页
rg -n 'EngineInstall' web/src --glob '*.tsx'       # NoModelEntry.tsx:82,190
rg -n 'engine_install|install_engine' android/app/src/main || echo "Android: 零命中"

# 6. 上游 Strata 支持的平台（公开、只读，可能要多试几次：本机访问 github.com 偶发 SSL 失败）
gh api repos/<owner>/Strata --jq '{private,license:.license.spdx_id,owner:.owner.login}'    # 公开 / MIT / <owner>
gh api repos/<owner>/Strata/releases --jq '.[0] | {tag:.tag_name, assets:[.assets[].name]}' # v0.2.13 的资产：macos-arm64-metal / windows-x86_64-cuda|hip / linux-x86_64-cuda|hip|sycl / linux-aarch64-cuda
curl -fsSL https://github.com/<owner>/Strata/releases/latest/download/install.sh | sed -n 53,62p   # Linux x86_64 / Linux ARM64(DGX Spark) / Darwin-arm64；Darwin-x86_64 拒绝
curl -fsSL https://github.com/<owner>/Strata/releases/latest/download/install.ps1 | sed -n 33,36p  # Windows x64；Windows on ARM 拒绝
gh api repos/<owner>/Strata/contents/docs/MAC.md --jq .content | base64 -d | sed -n 1,10p          # Apple Silicon、Metal 引擎、macOS 15+、Intel Mac 不行
gh api repos/<owner>/Strata/contents/docs/TERMINAL.md --jq .content | base64 -d | sed -n 61p      # strata serve（前台）/ strata runtime start（后台）

# 7. Familiar 里 Linux-only 的依赖点
rg -n 'nvidia-smi|systemctl|--host 127.0.0.1' core/scripts/install_engine.sh
sed -n 130p core/src/pam/model/engines.py                  # nt → {}
sed -n 360,365p core/scripts/detect_engines.sh      # 只认 nvidia-smi

# 8. 本机核没有识别模型（推断 办公网测试机 的「没有转写组件」的原因）
sed -n 104,114p core/src/pam/voice/asr_dist.py       # reachable(): 只听回环且无中继的 Core 返回 False
sed -n 225,232p core/src/pam/voice/asr_dist.py       # on_start 只在 reachable() 时放模型；on_android 才补
curl -fsS https://pypi.org/pypi/sherpa-onnx/2.0.1/json | python3 -c "import sys,json;print([u['filename'] for u in json.load(sys.stdin)['urls'] if 'win_amd64' in u['filename'] or 'macosx_11_0_arm64' in u['filename']][:4])"

# 9. TTS 默认关
sed -n 687,707p core/src/pam/modules/REGISTRY.toml
```

## 附录 F. 未覆盖 / NOT RUN / 反幻觉自检

**NOT RUN / 未核实（本版新增的标 ★）**

- 真 GPU 机器上完整装一遍 Strata（真下载、真断点续传、`systemctl --user`）：没跑（不在真实机器上装卸）。
- Mac / Windows 线上安装包的解包核对：没做（manifest 路径 404）；「不带脚本」是源码结论。
- ★ Strata 引擎包、模型、桌面 App 都没有下载，也没有在任何机器上运行；§3 的平台结论来自发布资产名、`install.sh` / `install.ps1` 的代码、README 和官方 `MAC.md` / `MODELS.md` / `TERMINAL.md`，**不是实测**。
- ★ 24 GB Mac 能不能用 Strata：没找到；官方 Mac 文档的档位从 32 GB 起，测过 M5 Max 128 GB、M4 mini 32 GB、M1 Max 34 GB。
- ★ Strata 桌面 App 和 `strata launch` 的默认端口、`strata runtime start` 在 Mac / Windows 上的行为、`/v1/status` 在 Mac / Windows 是否带 `machine.gpu.name`：没找到。
- ★ Strata 有没有 CPU 构建：资产名和 README 里没有；没读源码。
- ★ `<owner>` 是谁、与你团队的关系：没找到（只知道是 GitHub 个人账号，仓库 MIT）。
- ★ Windows 壳（Electron）里 Web Speech `processLocally` 能不能用、iPhone 的听写：没找到实现。
- ★ 办公网测试机 报告里「Windows core 没有转写组件」的具体原因（当时的 `voice.server` 状态读数）：没找到；§6.2 的解释是**推断**。
- ★ §2 和附录 C 的 Mermaid 图没有渲染验证（本机没有 `mmdc`）。
- ★ Mac / Windows 干净机上填云 API key 的实测记录：没找到。
- ★ 云主机 Core 连新用户异机 GPU 引擎的实测记录：没找到（只有 主服务器 / 备用服务器 自有链路）。
- llama.cpp / Ollama 在国内网络下的模型下载可达性：没测。
- W-G5（本机核默认没设共享中继）在当前代码里是否已修：没核实（`share_relay.py:4,20` 说明官方中继是「推荐、用户点采用才写进设置」）。
- `core/tests/test_engines.py` 等 Python 测试：没跑（需 uv 环境）。

**我亲自打开 / 运行过的**：`install_engine.sh`、`detect_engines.sh`（头部、GPU 段 360-365、guide 段 660-692）、`engines.py` 80-190 与 292-377、`deploy_config.py` 16-70 与 190-260、`model_sources.py` 40-60 与 32/395-404、`model_gate.py` 185-196、`voice/asr_dist.py` 1-60 与 98-118 与 205-232、`voice/stream_asr.py` 1-75、`voice/backends.py` 与 `voice/config.py` 头部、`ingest/media_text.py` 头部、`modules/REGISTRY.toml` 687-712、`macos/Sources/PamMac/Dictation.swift` 头部、`web/src/lib/dictation.ts` 头部、`android/…/voice/AsrRoute.kt`、`AsrModel.kt` 头部、`docs/own-machine-备用服务器-test.md` 全文、`model_peer_proxy.py`、`heyi_model_tunnel.sh` 前 40 行、`docs/archive/network-optimization.md` §4 摘要、Strata 的 `install.sh`、`install.ps1` 头 40 行、`latest.json`、`install-manifest.txt`、README、`docs/MAC.md` 前 110 行与 Limits、`docs/MODELS.md` 摘录、`docs/TERMINAL.md` 摘录、v0.2.13 发布说明；上一版读过的见附录原文。运行了：`gh api …/releases`、`gh api repos/<owner>/Strata`、`curl` 取 install 脚本、PyPI JSON；上一版的 §10 第 1、3、4 项。
**只靠 grep 命中、没通读的**：`llm.py`、`inline_calls.py`、`cutoff.py`、`phone_vision.py`、`compute_share/*`、`*` 里的 Strata 引用、`macos/Sources/PamMac/DictationRun.swift`、Android `voice/*` 的其余文件。
**推断（已在正文标注）**：Strata 跑在 8080 会被识别成 Strata、跑在 8095 不会（读代码得出，没运行）；本机核没有识别模型是 办公网测试机「没有转写组件」的原因；Mac / Windows 看不到「装了没开」的引擎（脚本不在包里）；Windows 壳听写可能不可用；系统 TTS 在各平台够用；备用服务器 与 Familiar 单元参数差异的性能影响。

## 附录 G. 对 User Journey 文档的更正（给文档维护者）

| 行 | 文档写 | 代码里现状 |
|---|---|---|
| 3.13–3.14 检测在跑 / 停着的引擎 | 🔧 | 在跑的：✅ `engines.py`；停着的：✅ 仅 `detect_engines.sh`（服务器 / Mac ssh） |
| 3.15 拉起停着的引擎 | 🔧，计划先问 | Mac ssh 流程 `auto_start` 直接起（`OwnMachineModel.swift:482`）；Core 侧 `setup.engine start` 每次问；两种并存 |
| 3.16–3.17 登记 + 三项测试 | 🔧 | ✅ `adopt` / `models.test` |
| 3.18 手填兜底 | 🔧 | ✅ 设置 › 模型 |
| 3.27 GPU 机器自动装引擎（Strata） | ⏸ 不做 | ✅ 已做（仅 Linux+NVIDIA，用户点按钮）；线上 0.3.9.73 core-src 里就有 |
| 4.1 没有可用模型时就绪页给「填 API / 输口令」 | ❌ | ✅ `NoModelEntry.tsx`（就绪页 + 聊天条） |
| 3.25 安装失败：原因 + 重试 | ❌ | 引擎安装有「原因（日志最后一条）+ 重试（接着下）」；没有类别 |

## 10. 多平台装引擎：实现状态（claude/strata-multiplatform）

基线：`发布分支`；上游 Strata `v0.2.13`（Terminal / 引擎包 `0.1.59`）。入口不变：Web 的「用我自己的机器 / 让 Familiar 帮我配」与 Mac 壳里的同一页调 `models.engine_plan / engine_install / engine_progress / engine_cancel`；Linux / Mac 跑 `core/scripts/install_engine.sh`，Windows 跑 `python -m pam.model.engine_win`，两边 plan 字段、`STEP` / `PROGRESS` / `FAILURE` 输出协议一致（`proto/CONTRACT.md「装推理引擎」`）。

### 10.1 每个平台的完成度（装 Terminal ＋ 引擎 / 权重 ＋ 启动 ＋ 登记 ＋ 卸载）

| 平台 | 装 Terminal | 引擎 + 权重 | 启动（开机 / 登录自启） | 登记进模型来源 | 卸载 | 验证程度 |
|---|---|---|---|---|---|---|
| Linux x86_64 NVIDIA（CUDA 12 / 13） | 官方 `install.sh`，只从 GitHub | `strata install … --no-start`，再 `strata update --check` 兜底补引擎；权重来源 auto（先 HF，不通走 ModelScope） | `systemd --user` 单元（兼容原单元）+ linger；没有 systemd 退 `strata runtime start` | `engines.attach` 启动即登记；装完 `kick` | 标记 + `engine_remove`（单元、Strata 目录、权重按归属） | `--plan` 在 备用服务器 真机只读验证（RTX 5090 D ×2、1133 GB、`already_running:true` 因线上 Strata 在 18099，未碰）；全流程 🟡 假 strata e2e |
| Linux x86_64 AMD（HIP） | 同上 | 同上（上游按显卡选 HIP 包：rx6000 / rx7900 / rx9070 / halo） | 同上 | 同上 | 同上 | 🟡 只有钩子 + 假 sysfs 的选型测试，**没有真机** |
| Linux x86_64 Intel Arc（SYCL） | — | **不自动装**：上游不替用户下 Arc 的权重，只认已有 GGUF 文件夹 | — | — | — | `ok:false`、`class:manual_model`，给原因和下一步（走云 API / 朋友共享） |
| Linux ARM64（DGX Spark，GB10） | 同 x86_64 | 同 NVIDIA（显存列 `[N/A]`，按统一内存选型） | 同上 | 同上 | 同上 | 🟡 钩子选型测试；**没有真机，上游是否给 aarch64 引擎包未核实** |
| macOS arm64（Metal，macOS 15+） | 官方 `install.sh` | `strata launch --family … --save-preset familiar-engine …`：上游拉 Metal 引擎和权重并后台起服务（66–84 GB；Mac 的 `strata install` 只管模型文件） | launchd 登录项 `uk.yoliyoli.pam-engine`（`strata launch --preset`，`AbandonProcessGroup`），和 `pam-solo` 分开 | 同上 | 标记 + `engine_remove`（`launchctl bootout`、plist、Strata 目录） | 本机 M4 24 GB：`--plan` / 探测真跑（24 GB 不到官方实测的 32 GB，默认 `memory_untested`，本机磁盘只剩 25 GB 也装不下）；全流程 🟡 假 strata + `plutil -lint` |
| macOS Intel | — | 上游不支持 | — | — | — | `ok:false`、`class:gpu_unsupported` |
| Windows x64 NVIDIA（CUDA 12 / 13） | 官方 `install.ps1` → `%LOCALAPPDATA%\Strata`（不要管理员；PATH 由它加） | `strata.cmd launch --family … --save-preset familiar-engine …` | HKCU Run 值 `com.yoliyoli.familiar.engine`（PowerShell 隐藏窗口跑 `launch --preset`）；不用计划任务 | 同上 | 标记 + `engine_remove`（Run 值、`launch --stop`、目录、仅当 Terminal 是 Familiar 装的才去掉用户 PATH 里那一项） | ❌ **NOT RUN**：没有 Windows 机器；`test_engine_win.py` 用假 PowerShell / strata / reg 跑完整流程 |
| Windows x64 AMD（RX 6000 / 7000 / 9000，Ryzen AI Max） | 同上 | 同上（上游按 gfx 选 rdna2 / rdna3 / rx9070 包） | 同上 | 同上 | 同上 | ❌ **NOT RUN**，同上；Strix Halo 按统一内存选型 |
| Windows Intel Arc / Windows ARM | — | 上游没有 Windows 的 Arc 引擎 / 没有 ARM 引擎 | — | — | — | `ok:false` + 原因和下一步 |

### 10.2 平台怎么选模型（Strata 官方规则，不另造）

- Linux / Windows（含 AMD）：照 Strata `recommend()` 的内存 + 显存分档（`install_engine.sh` 的 `PLAN_TABLE` / `plan_pick`；`engine_win.py` 同表，`test_engine_win.py` 在有 bash 时逐行 / 逐网格点对照）。Strix Halo 的「显存」是内存划出来的，Windows 上不重复相加。
- Mac：照 `strata_control/mac_fit.py`（Metal 能常驻的内存预算 → IQ3_S / IQ3_XXS / Q2_0，放不下的 Q2_0 从固态硬盘流式读专家）。16 GB 以下装不了；16–31 GB 官方没实测，默认不装（要用户点「仍然安装」）。
- 都放不下（含没有显卡）：不装小模型，`ok:false`，下一步是云 API 的模型来源或朋友分享的算力链接。

### 10.3 失败分类（`FAILURE:{step,class,next}`，在 `STEP:fail` 前一行）

`network / disk / permission / gpu_unsupported / os_version / memory / memory_untested / manual_model / startup / unknown`，取消是 `cancelled`。每类配一句「接下来怎么办」（Core 写好，各端原样显示）。老客户端不认 `FAILURE:` 行也没关系，`STEP:fail` 说明里已有原因。Web 对「有显卡 / 是 Mac 但装不了」的机器显示原因和下一步；一块显卡都没有的机器（普通云主机）不出现这一行，只留填 API key / 口令。

### 10.4 卸载联动

- 装 Terminal 之后先写 `<Strata 数据目录>/familiar-install.json`（`by=familiar`、`fresh_terminal`、启动项种类和名字、端口、预设、`strata_bin`、各目录；Windows 多 `path_entry`）。重跑安装沿用第一次的 `fresh_terminal`。
- 清单步骤 `engine-by-familiar`（新组 `engine`）：Python（`uninstall_exec.op_engine_remove`）和 Node（`cli/lib/uninstall.mjs`）两个执行器一致，`test_uninstall_manifest.py` 守着清单副本和步骤集合。
  - 启动项一定清（launchd 标签 / systemd 单元（描述里有「Familiar 自动安装」才删）/ Run 值 / `runtime stop`）。
  - `fresh_terminal=true`（Terminal 是 Familiar 装的）：再删 Strata 目录（含权重）、状态和配置目录、`~/.local/bin/strata` 链接（只删指向数据目录里的）、Windows 用户 PATH 里的那一项。目录名不是 `strata` 的（用户用 `STRATA_DATA_DIR` 指到别处）只清启动项，目录留给用户手动处理。
  - `fresh_terminal=false`（用户原来就有 Strata）：只删 Familiar 建的预设和标记，Strata、模型、他自己的 profile 不动。
  - 没有标记（比如 备用服务器 上手装的线上 Strata）：什么都不动。
- **`npx @yoliyoli/familiar install --fresh` 用的 `service / program / leftover` 三组不碰 `engine` 组**：重装 Familiar 不会顺带删掉几十 GB 的权重。

### 10.5 Windows 手动验证清单（NOT RUN，需要真机）

1. NVIDIA RTX 30 / 40 / 50 + Windows 10 / 11：`python -m pam.model.engine_win --plan` 输出 `ok:true`，`gpu` / `vram_gb` / `mem_gb` / `disk_free_gb` 与任务管理器一致；`--dry-run` 步骤齐全且不写任何文件。
2. 真装（建议先用 `--model qwen-q2`，磁盘留够计划里的 `disk_need_gb`）：`%LOCALAPPDATA%\Strata\terminal\current\bin\strata.cmd` 存在；新开终端 `strata --version` 可用（PATH 已加）；`install.log` 里 `strata.cmd launch … --save-preset familiar-engine` 成功；`http://127.0.0.1:18099/v1/models` 200；`/v1/status` 的 `machine.gpu.name` 是这块卡。
3. 登录项：`reg query HKCU\Software\Microsoft\Windows\CurrentVersion\Run /v com.yoliyoli.familiar.engine` 有值；注销再登录，不开任何终端，几分钟后 18099 重新有响应；Run 命令的 PowerShell 窗口是隐藏的。
4. 登记：Core 自动出现一个 Strata 来源（`models.list`），`models.test` 过。
5. `setup.engine stop / start / restart`（Windows 走 `strata launch --stop` / `--preset`）真能停和起。
6. 卸载：`npx @yoliyoli/familiar uninstall`：Run 值没了、`%LOCALAPPDATA%\Strata` 没了、`%APPDATA%\Strata` 没了、用户 PATH 里的 `…\terminal\current\bin` 没了；先自己装好 Strata 再让 Familiar 装一遍，卸载后 Strata 和模型还在。
7. AMD RX 7900 / 9070 / Ryzen AI Max：重复 1–6，确认上游选对 rdna3 / rx9070 包；Strix Halo 确认显存划分和选出的模型能加载。
8. 失败路径：断网（`class:network`）、把 `STRATA_DATA_DIR` 指到只剩几 GB 的盘（`class:disk`）、装一半取消再重试（接着已下载的继续）。

# 启动方案：账号、运行设备、模型来源

> **账号（用户名 + 密码注册、邀请码、邮箱找回）与官方云（§2、§3.2、§5 官方云一支、平台每人每天额度）是已搁置、未实现的设想，不是现状**；现行身份与登录体系以 `docs/design/identity-system.md` 为准，逐条核对见 `docs/design/identity-conflicts.md`（基线 `60ee2b673`）。「官方云不做」的决定见产品定义 `pam-muse-ref/00-产品文档/1-产品定义-2026-11-11.md:641`；其余章节（运行设备选择、自己的服务器、模型来源）仍可读，但凡提到「账号」「注册」「邀请码」「官方云」「平台额度」「`auth.py` 改为校验账号服务令牌」的句子都按作废处理。原文不删，作历史记录。

2026-10-28，调研 + 设计稿，未开发。

依据：
- 本仓库 `design.md` §9、`core/src/pam/auth.py`、`~/.pam/config.toml`。
- 逆向档案 `Qoder/.../personal-agent-research/03-档案/A1-核心/` 下的 `muse-macos-逆向-登录配对通信.md`、`grokbot-机制逆向-本地云端与agent.md`、`grokbot-0.77-机制差异与bot-relay.md`。
- 网页搜索（grok-public-web-search，原始 JSON 在 `/tmp/pam-search/q1–q9.json`）和直接打开的文档页，链接见文末。

## 0 拆开四个概念

| 概念 | 含义 | MVP 现状 | 给别人用时 |
|---|---|---|---|
| 账号 | 谁在用 | 全库一个 owner，口令登录 | 用户名 + 密码注册 |
| 运行设备 | Agent Core 跑在哪台机器 | 写死 heyi 主、daheng 备、Mac 本地 | 用户选：官方云 / 自己的服务器 / 这台 Mac |
| 执行节点 | Mac / Android / ESP32，agent 借它操作设备 | 已有 | 不变 |
| 模型来源 | Core 调哪个模型、用谁的 token | 写死 heyi Qwen + 本机 model-relay | 用户选：运行设备自带 / 平台模型 / 自己的 API key |

## 1 调研结论

### 1.1 直接对标：Muse、Grok Bot

| | 账号 | 运行设备 | 模型 |
|---|---|---|---|
| Muse | Meta 账号；OTP / 密码 / passkey；注册要姓名、生日；登录后还有年龄、邀请码、地区、ToS | 只有官方 VM。登录后 `POST /api/hatch/lease-vm {vmType}` 返回 `{gatewayUrl, vmName}`，同账号所有设备连同一台；另有 `vm/wake`、`reset-vm`、`cvm-migration` | 服务端锁死 |
| Grok Bot | Cursor 账号，浏览器 PKCE 登录后轮询换 token | 官方云电脑 `*.cursorvm.com`；桌面是"用户电脑"执行端 + 可选出网隧道；`listGrokBotUserComputers` 按 `machine_id` 列设备 | 服务端下发 `enabled_models` |

两家都不让用户选运行设备，也不让用户带 key。能抄的只有一条："登录后由服务端告诉客户端你的 Core 在哪"（lease-vm），客户端不用手填地址。

### 1.2 托管 agent 市场的三种卖法（以 OpenClaw 托管为例）

| 卖法 | 例子 | 运行设备 | 模型来源 |
|---|---|---|---|
| 托管 + 自带 key | MyClaw $19–119/月、xCloud $24/月起 | 服务商的云服务器 | 用户自己的 Claude / GPT / Gemini key，另付 |
| 托管 + 包含额度 | Ima Claw $9.99–199.99/月（含 LLM 和图像额度、云服务器规格随档位）；火山 ArkClaw（订阅方舟 Coding Plan 后一键创建专属 ECS，不用填 key） | 服务商的云服务器 | 平台额度 |
| 用户自购服务器 + 镜像 | 阿里云轻量应用服务器 OpenClaw 镜像：买机器 → 应用详情「初始化向导」选百炼 / Coding Plan、填 sk- key、选模型 | 用户自己的服务器 | 用户自己的 key |

我们的三种运行设备 × 三种模型来源，正好覆盖这三种卖法。市场上没有一家把三种放进同一个 App 的同一个向导里，这一点要自己设计。Ima Claw 的对比文章是 Ima 自己写的，价格之外的结论不可信。

### 1.3 接入"自己的服务器"：两条路线

| 路线 | 做法 | 用户要做什么 | 例子 |
|---|---|---|---|
| 客户端连进去 | Core 只听 loopback，客户端用 SSH 隧道 `ssh -N -L 18789:127.0.0.1:18789 user@host`，或 Tailscale Serve | 每台客户端都要有 SSH 或装 Tailscale | OpenClaw remote gateway |
| 服务器主动连出 | 面板生成一次性接入码，服务器上跑一条安装命令；服务器主动出站连中心，不开端口 | ssh 进服务器粘贴一次命令 | Komodo、Beszel、Netdata、Tailscale auth key、cloudflared |

Komodo 的做法最贴合：
- 安装：`curl … setup-periphery.py | python3 - --core-address=… --connect-as=$(hostname) --onboarding-key=O-…`，支持 `--user` 装成 systemd 用户服务（要 `loginctl enable-linger`）。
- 首次连接时服务器本地生成密钥对，只把公钥交给中心；之后每次连接用 Noise 握手，按存下的公钥认证；接入码用完就不再需要，私钥不离开服务器。

结论：选"服务器主动连出"。手机端没法开 SSH 隧道，要求普通用户每台设备都装 Tailscale 也不现实。

### 1.4 注册、找回密码

- Open WebUI：开放注册（`ENABLE_SIGNUP`）；新用户默认是 pending，要管理员批准才能用；管理员可在用户列表编辑用户。
- 没找到"不发邮件也能自助找回密码"的通行做法。小型自托管应用一般靠管理员重置。这一条搜索结果偏题，结论较弱。

## 2 账号

### 2.1 交互

```
注册                         登录
┌─────────────────────┐     ┌─────────────────────┐
│ 用户名               │     │ 用户名               │
│ 密码                 │     │ 密码                 │
│ 确认密码             │     │ [登录]               │
│ 邀请码               │     │ 没有账号？注册        │
│ 忘记密码请联系管理员   │
│ [注册]               │     └─────────────────────┘
└─────────────────────┘
        ↓
  直接进入启动向导（§5）
```

- 不发验证码，不要邮箱、手机号、生日、ToS 页。
- 用户名 3–32 位字母数字下划线，全局唯一；密码至少 8 位。
- 保留 MVP 已有的：refresh/access 令牌、401 静默重换、设备列表可移除设备、改密码后旧令牌全部作废。

### 2.2 账号放在哪

MVP 的账号在 Core 里，一个 Core 一个 owner。多用户之后有一个问题：用户在新手机上登录时，App 要知道这个账号的 Core 在哪台机器（官方云的哪个实例，或用户的哪台 VPS）。

做法：加一个**账号服务**（Muse 的 hatch-api 对应物），和 Core 分开部署，先跑在 heyi 上。它只管：

| 存 | 不存 |
|---|---|
| 用户、密码哈希、刷新令牌哈希、设备列表 | 聊天、记忆、Feed 等业务数据（都在 Core） |
| 运行设备登记表：每个用户的 Core 在哪、公钥、在线状态 | 用户的 API key（只存在 Core） |
| 一次性接入码 | |

登录流程变为：App → 账号服务登录 → 拿到 `{access_token, refresh_token, runtime:{kind, endpoint, core_pubkey}}` → 按 runtime 连 Core。Core 用账号服务的公钥验访问令牌，不再自己管密码。

### 2.3 已定

要邀请码；忘记密码只能找管理员重置（§7）。

## 3 运行设备

### 3.1 三种

| 选项 | 是什么 | 开发量 |
|---|---|---|
| 官方云 | heyi / daheng 上给每个用户起一个 Core 实例 | 中：实例分配、配额 |
| 自己的服务器 | 用户租的 VPS 或家里常开的 Linux 机器 | 大：安装器、反向连接、中继、升级 |
| 只在这台 Mac | Core 跑在 Mac 上（已有 `deploy_mac_local.sh`、launchd） | 小 |

Android 不能当运行设备（Muse Android 也没有本地 agent），只能连已有的。

### 3.2 官方云

> **现状（2026-11-09）**：没做。每用户实例模板 `pam-core@<uid>.service` 和实例分配都等账号服务（PR #522）；现有服务器单元（`core/scripts/deploy_core.sh`）只有 `Nice=10`，没有资源配额和文件系统隔离。Core 不休眠的决定不变。

- **每个用户一个 Core 进程，不改造成多租户 Core。** systemd user 模板 `pam-core@<uid>.service`，独立数据目录和端口。现有 Core 代码几乎不用改，用户之间的隔离靠进程和目录。
- 账号服务注册后分配实例（对应 Muse 的 `lease-vm`），返回 endpoint。
- 用户离线时 Feed 和定时任务要照跑（照 Muse），所以 Core 不能休眠。能回收的只有云浏览器：Chromium 按需启动，空闲 2 小时回收（MVP `lease.py` 已有窗口租约）。
- **缺数据**：单个 Core 空闲、对话、浏览器任务时的 CPU 和内存都没测过，heyi 能放多少用户算不出来。开发前先测。
- 对标：Manus 云电脑 $30/月（2 vCPU / 4 GB）；e2b 默认沙箱约 $0.166/小时。这两个数可作官方云定价参考。

### 3.3 自己的服务器（要额外开发）

> **现状（2026-11-09）**：install 脚本已有：`core/scripts/install_core.sh`（预检内存 ≥1 GB / 磁盘 ≥5 GB / curl git python3、普通用户 systemd user unit + `enable-linger`、探测本机推理引擎和 NVIDIA GPU（`detect_engines.sh`）、持接入码向中继 `/register` 注册、一次性 claim、等 health；六步 STEP 进度给 App 显示，失败可续装，协议见 `proto/CONTRACT.md`「一键安装」）；Mac App 和 Web 有添加服务器的向导。另有 `--no-relay --extra-host <局域网 IP>`（不接中继、局域网直连）和交互外壳 `ops/self_host.sh`；每日冷备 `ops/backup_daily.py` + `ops/install_backup_timer.sh`。**还没做**：Core 心跳和离线提示、App 触发的 Core 远程升级与版本兼容检查（现在是重跑安装命令：git pull + uv sync）、卸载命令、直连自动切换。数据导出 / 导入已有（`data.export` / `data.import`）。

**交互**

```
App：设置 → 运行位置 → 添加服务器
┌──────────────────────────────────────────────┐
│ 1. ssh 登录你的服务器，粘贴这条命令：           │
│                                              │
│   curl -fsSL https://<域名>/install | bash -s \│
│     -- --join J-8f3k…                [复制]   │
│                                              │
│   接入码 30 分钟内有效，用一次作废             │
│                                              │
│ 2. 等待服务器上线…  ●○○                       │
└──────────────────────────────────────────────┘
        ↓ 服务器连上后自动跳转
┌──────────────────────────────────────────────┐
│ ✓ my-vps 已连接                               │
│   Ubuntu 24.04 · 4 核 · 8 GB · 无 GPU         │
│   检测到模型服务：无                           │
│   [下一步：选择模型]                           │
└──────────────────────────────────────────────┘
```

**install 脚本做的事**（照 Komodo）
1. 预检：系统（Debian/Ubuntu 优先）、架构、内存 ≥2 GB、磁盘、Python；结果原样回传，App 显示哪一项不过。
2. 以普通用户安装 Core，systemd user unit + `loginctl enable-linger`；有 root 也不要求 root。
3. 探测本机模型服务：`127.0.0.1:11434`（Ollama）、`:8000`（vLLM）等 OpenAI 兼容端口，`nvidia-smi` 有无 GPU。
4. 本地生成 Core 密钥对，带接入码出站连账号服务，只交公钥；接入码作废。
5. 之后 Core 常驻一条出站 WS 到中继；手机、Mac 连中继，中继按账号转发到这台 Core。

**连接方式**

| 方式 | 用户要做 | 问题 |
|---|---|---|
| 中继（保底，自动） | 什么都不做 | 流量经过我们，**Noise 端到端加密要从"后补"提前到本期**，否则我们能看到用户数据。现有 edge1/edge2 可作中继 |
| 直连（有公网 IP 时自动切） | 什么都不做 | 断了秒退回中继；详见 §7 第 4 条 |

**要新做的**：install 脚本、预检报告、中继、Core 心跳和离线提示、Core 远程升级（App 和 Core 版本兼容检查）、卸载命令、数据导出/导入（在官方云、服务器、Mac 之间搬家）。

**不做**：替用户买服务器、对接云厂商开机 API。

**备选**：Mac App 里填 IP、用户名、私钥路径，由 Mac 本机 ssh 过去执行同一条 install 命令，凭据不上传。给不想自己开终端的人用，Android 上没有这个入口。

### 3.4 主备

heyi 主、daheng 热备、Mac 接管是你自己的部署。对外产品：一个账号同时只有一台主运行设备；"这台 Mac 作为备用"做成可选开关，复用 `core/src/pam/ha/`。换运行设备 = 搬数据目录，不是两边同时跑。

## 4 模型来源（token）

### 4.1 来源

| 来源 | 说明 | 适用 |
|---|---|---|
| 运行设备自带 | 官方云 = heyi Qwen3.8-Flash；服务器 / Mac = 安装时探测到的 Ollama、vLLM、LM Studio | 有 GPU 或已有模型服务 |
| 平台模型 | 走我们的中转（现有 model-relay / api.yoliyoli.uk），按账号发 key，每人每天 1B token 免费 | 服务器没 GPU、用户也没 key |
| 自己的 API key | 预设：OpenAI、Anthropic、百炼、DeepSeek、Kimi、OpenRouter；或自定义 base_url + key + 模型名 | 用户有现成的 key |

不支持用 ChatGPT / Claude 订阅登录当模型来源。OpenClaw 支持这种，但它绕的是这些厂商的订阅条款，账号有被封的风险。

### 4.2 运行设备 × 模型的默认值

| 运行设备 | 默认模型 | 可选 |
|---|---|---|
| 官方云 | 自带 Qwen | 自己的 key |
| 自己的服务器，探测到模型 | 自带 | 平台、自己的 key |
| 自己的服务器，无 GPU 无模型 | 平台 | 自己的 key |
| 这台 Mac | 探测到 Ollama 等就用它，否则平台 | 自己的 key |

Mac 关机后，跑在别处的 Core 用不了 Mac 上的模型；向导要说明这一点。

### 4.3 一键配置

```
选择模型
┌──────────────────────────────────────────────┐
│ ◉ 推荐：服务器自带 qwen2.5-32b (Ollama)        │
│ ○ 平台模型（本月剩余额度 …）                   │
│ ○ 我有 API key                               │
│     服务商 [百炼 ▾]  Key [sk-••••]  模型 [▾]  │
│                                              │
│ [测试并完成]                                  │
└──────────────────────────────────────────────┘
测试中：普通回复 ✓ 1.2s · 工具调用 ✓ · JSON 结构化 ✓
```

- 只问一个问题，默认值按 §4.2 预选，大多数人直接点"测试并完成"。
- 测试用真实请求，覆盖 Core 实际要用的三项：普通回复、工具调用、`json_schema`。之前 Qwen 不关 thinking 时 content 为空、JSON 被挤爆，就是这一步要提前发现的问题。失败时显示原始错误，不偷偷换别的来源（照 OpenClaw）。
- 测出来的结果（要不要关 thinking、支不支持 json_schema）自动写进该模型的 `model_options`。
- 所有角色默认用同一个模型。按角色分模型（现在 config.toml 里的 24 个角色）放进"高级"。
- fallback 默认"同模型重试"，可选加第二来源。
- key 只存在运行设备的 Core 里，账号服务不存。App 只在设置时发送一次，之后只显示末四位。

## 5 一键启动向导（全流程）

> **现状（2026-11-09）**：只有「自己的服务器」这一支（Mac App / Web 的添加服务器向导 → 粘贴命令 → 等上线 → 探测到的引擎）和「这台 Mac」（`core/scripts/deploy_mac_local.sh`、Mac App 首次打开页）；注册和官方云一支等账号服务，模型三项测试（§4.3）未做。

```
注册 → 选运行位置 ─┬─ 官方云 ──────────────(自动分配)──┐
                  ├─ 自己的服务器 → 粘贴命令 → 等上线 ──┼→ 选模型 → 测试 → 进入聊天
                  └─ 这台 Mac → 本机安装(launchd) ──────┘
```

- 最短路径（官方云 + 自带模型）：注册后点两次"下一步"。
- Android：只能选官方云或已添加的服务器。
- 之后在 设置 → 运行位置 / 模型 里修改，和向导用同一套页面。

## 6 对现有 MVP 的改动范围

| 模块 | 改动 |
|---|---|
| `design.md` §9 | "单用户、不做注册、多租户"的决定作废，按本文重写 |
| 新增账号服务 | 用户、注册登录、设备、运行设备登记、接入码、官方云实例分配 |
| `core/src/pam/auth.py` | 不再管密码，改为校验账号服务签发的访问令牌 |
| `proto/CONTRACT.md` | `auth.login` 改为 `{username, password, …}`，新增 `auth.register`；新增 `runtime.*`、`models.test/set/list` |
| Core | 模型配置可通过 RPC 写入（现在只能改 config.toml）；模型能力测试 |
| 新增 | install 脚本、中继、Noise 传输（从后补提前） |
| Web / macOS / Android | 注册页、启动向导、设置 → 运行位置 / 模型 |

## 7 已定（2026-10-28）

1. 注册要邀请码。注册页加"邀请码"一栏，邀请码由管理员生成，用一次作废。
2. 忘记密码只能找管理员重置，不做恢复码、不收邮箱。登录页写"忘记密码请联系管理员"。
3. 官方云对外开放，平台模型每个用户每天 10 亿（1B）token 免费额度，超出当天停用或改用自己的 key。
4. 服务器连接：要求是稳定、快。做法是两条路同时准备、自动选，用户不用选：
   - 中继保底：服务器主动连出到中继，NAT、无公网 IP、防火墙都能通，这条最稳。
   - 直连提速：服务器有公网 IP 时，App 自动探测直连地址，通了就切到直连，少绕一跳；直连断了 0.1–2 s 内退回中继（复用 `docs/network-optimization.md` 已做的多路径秒切）。
   - 两条路都走 Noise 加密，所以 Noise 从后补提前到本期。
   - 设置页只显示一行状态："已连接 · 直连 38 ms" 或 "已连接 · 中继 85 ms"。

## 8 网络（2026-10-30 定，已上线第一阶段）

起因：手机连了 VPN 或不在局域网，Puse 就连不上（客户端写死局域网地址、明文、没有公网入口）。对照 Muse（所有端主动连出到公网网关 `wss://hatch.metaaivm.com/v1/noise`，Noise 端到端）和 Grok Bot（桌面主动连出到 Cursor 网关，云电脑在 `*.cursorvm.com`），两家都是设备只连出、不开入站、全程 443。

**用户可选的两种联网方式**（设备页「联网方式」，Core kv `network.mode`）：
- 局域网和公网（默认）：在家直连，出门或开着 VPN 经公网连。
- 只用局域网：Core 拒绝公网入口进来的一切请求（403 `lan_only`），名册不给公网地址，数据不经过任何公网服务器。

**公网怎么连**（只用现有资源：Cloudflare 免费版 + Oracle edge1，没有香港机器）：

| 路 | 链路 | 用途 | 实测（北京） |
|---|---|---|---|
| Cloudflare | heyi cloudflared `puse-heyi` → `https://puse.yoliyoli.uk` | 主力；大文件只走这条 | 不走 VPN 10/10，首字节 0.8–2.7 s；晚高峰下载 2.7 MB/s；单请求上限 100 MB |
| edge1 | heyi 反向 SSH → Oracle San Jose Caddy `https://puse.203-0-113-7.sslip.io:8443`（示例地址：具体 IP 已从本档去掉） | 聊天兜底（Cloudflare 卡时） | 不走 VPN 10/10，首字节 0.75–2.0 s；晚高峰只有 70–130 KB/s，不传大文件 |

- 客户端：局域网 → tailnet → 两条公网入口；局域网按顺序探，公网入口并发探、谁先通用谁。手机开 VPN 时局域网探测失败，自然落到公网。
- 安全：公网入口不免登录（`auto_login` 现状只对 Core 本机、以及还没有主人时直连的首台设备生效，局域网来的新设备也要口令 / 加入链接 / 他机确认，见 `identity-system.md` §5）；没登录过的设备显示 6 位确认码，已登录设备核对后允许；安装包和 manifest 不鉴权，公网直接装。
- 大文件：超过 8 MB 走分块续传（`/v1/uploads`，每块 8 MB，断了从 Core 已收到的字节接着传），单个上限 4 GB；Android 下载用 Range 续传；连着 edge1 时附件和安装包改走 Cloudflare。

**平台（我们）承担 vs 用户自己配**

| 平台承担 | 用户自己配 |
|---|---|
| 中继（以后：CF Worker + Durable Object 配对、只转 Noise 密文；现在自用阶段由 heyi 的两条隧道代替） | 云主机本身和它的上行带宽（决定大文件速度；heyi 31 Mbps ≈ 1 GB 4–5 分钟） |
| 账号、登录、设备名册、新设备确认 | 联网方式选「只用局域网」还是「局域网和公网」 |
| 域名、证书、安装包分发 | 可选：自己的域名 / Tunnel 填进 `internet_url`，不经平台 |
| 分块续传、多路径协议 | 手机 VPN 规则（若拦了 Puse 域名，自己设直连） |
| — | 可选：服务器在家且宽带有公网 IP 时，在光猫 / 路由器上把一个高位端口映射到服务器，跑 `ops/home_direct_path.sh` 开家宽直连入口（国内不经 Cloudflare、不经海外，最快）；域名和 Cloudflare DNS token 自备（`docs/network-policy.md` §1、§7） |

容量（Workers 免费版，官方文档）：DO 每天 10 万次请求、20 条 WS 消息记 1 次、下行不计；按每人每天流式聊 1 小时约 4,500 次，免费版约 20 人；Cloudflare 不收流量费。

**2026-11-01 已做**：Noise 加密（聊天/RPC/事件）与 Worker 中继（`relay.yoliyoli.uk`），见 CONTRACT「Noise 通道与中继」。

**还没做**：HTTP 接口进 Noise（ServiceFrame）、关掉明文 `/v1/ws`、国内 UDP 打洞、国内/香港节点（要花钱，用户定）、只用局域网模式的线上切换验证、手机真机验收。

## 来源

- [OpenClaw remote gateway 文档](https://raw.githubusercontent.com/openclaw/openclaw/v2026.9.8/docs/gateway/remote.md)
- [OpenClaw onboard 向导](https://docs.openclaw.ai/start/wizard)
- [Hermes Agent configuration](https://hermes-agent.nousresearch.com/docs/user-guide/configuration)
- [Komodo：Connect Servers](https://komo.do/docs/setup/connect-servers)
- [Beszel agent 安装](https://beszel.dev/guide/agent-installation)
- [Coolify 添加服务器](https://coolify.io/docs/core/infrastructure/servers/add-server)
- [OpenClaw 托管对比（Ima Studio 自写）](https://imastudio.com/blog/openclaw-hosting-comparison)
- [阿里云轻量应用服务器快速部署 OpenClaw](https://partners-intl.aliyun.com/help/zh/simple-application-server/use-cases/quickly-deploy-and-use-openclaw)
- [火山引擎 ArkClaw](https://www.volcengine.com/product/arkclaw)
- [Open WebUI：管理员批准待审用户](https://github.com/open-webui/open-webui/discussions/16872)
- [Manus 定价](https://www.usagepricing.com/blueprint/manus)、[Daytona 定价](https://www.daytona.io/pricing)

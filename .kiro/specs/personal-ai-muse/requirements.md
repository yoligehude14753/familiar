# personal-ai-muse 需求文档

## 背景与取舍原则

只给自己用的个人 AI，功能面复刻 Meta Muse（含信息流 Feed），模型用自己的本地 token。

取舍原则（用户定）：**照搬 Muse**。唯一改动是桌面端 agent 要有本地模式（不只跑在云端）；Muse 没有的不做。下文每条需求标注来源：`Muse`，或 `用户`（用户明确要求、Muse 没有的：本地 token、本地模式、云电脑主备、Android + macOS 原生、单用户账号、ESP32）。

证据文件（Qoder 调研目录 `~/Documents/Qoder/2026-10-26/9ada9484/personal-agent-research/03-档案/A1-核心/`）：
- `muse.md`、`muse-信息流与审批-逆向.md`、`muse-机制逆向-goals主动性执行.md`（Muse 9.0 macOS）
- `grokbot-机制逆向-本地云端与agent.md`（Grok Bot 0.75.8）

## 已定决策

| 项 | 决策 |
|---|---|
| 本期范围 | 设计 + 可运行骨架，跑通主链路（见 R21） |
| 用户 | 只给自己用，单用户 |
| 底座 | 自建，架构照搬 Muse；不用 OpenClaw / Hermes / Kortix |
| 模型 | 本机 model-relay；云端和 Mac 两处都跑，云端优先。2026-11-05 起模型供应与服务器分开配置，可填自己的 API 地址 + key（R24） |
| 云电脑 | heyi 主，daheng 热备自动切换。2026-11-05 起服务器可替换：heyi / daheng 只是平台短期共用的一组，用户可指定自己的服务器（R23） |
| 本地模式 | Mac 也能跑一份 agent，云端不可用时接管 |
| 端 | macOS + Android 原生骨架；不做 iOS |
| 渠道 | 只用自己的 App，不接飞书 / 微信 |
| 执行上限 | 激进档：L4 有可检查的验收规则就直接执行，不符合规则的转为起草待确认 |
| 语音 | heyi/daheng 自托管，本期只设计，不部署、不调用 |
| 复盘范围 | gugugaga、yoli-studio、echo、model-relay |
| 项目位置 | `~/Documents/personal-ai-muse`，独立私有仓库 |

## 术语

- **Agent Core**：常驻的 agent 进程，含 agent loop、记忆、调度、审批。
- **节点（Node）**：注册到 Agent Core 的端（Mac / Android / ESP32），向 agent 提供本机能力。来源 `Muse`（`node.register{node_id, display_name, platform, commands_v2}`）。
- **主核 / 备核 / 本地核**：heyi 上的 Agent Core / daheng 上的 Agent Core / Mac 上的 Agent Core。

## 需求

### R1 调研汇总（用户）
1. 系统应产出一份调研汇总，覆盖 Muse、Grok Bot、Kortix(Suna) 的架构对照（Grok Bot、Kortix 只作对照，不作为功能来源），每条结论引用上述证据文件。
2. 汇总中证据缺失的项应标"未取证"，不得写成事实。

### R2 复盘与踩坑清单（用户）
1. 系统应复盘 gugugaga、yoli-studio、echo、model-relay 四个项目，产出"坑 → 原因 → 本项目的规避做法"清单。
2. 当设计文档做出某项选型时，应注明它规避了清单中的哪一条坑（若有）。

### R3 模型来源（用户）
1. Agent Core 应通过 OpenAI 兼容 `/v1` 接口调用 model-relay，模型名可配置，不锁定单一厂商。
2. 当云端 relay 可达时，Agent Core 应使用云端 relay；当云端 relay 不可达时，应改用 Mac 本机 relay（127.0.0.1:18790）。
3. 系统不得在日志、界面或仓库中输出任何凭据值。

### R4 云端 Agent Core 与主备（Muse：云端单 agent；主备为用户要求）
1. Agent Core 应常驻在 heyi，用户离线时继续运行定时任务和 Feed 生成。
2. 当主核不可用时，备核（daheng）应自动接管，客户端无需手动切换地址。
3. 主核恢复后，系统应回切到主核，且不丢失接管期间产生的对话、记忆和任务记录。
4. 部署不得占用或影响 `172.21.0.0/16`，不得抢占 heyi/daheng 上其他任务的 GPU。

### R5 本地模式（用户）
1. Mac 应能运行一份本地核，使用本机 relay。
2. 当主核和备核都不可用时，Mac 客户端应切换到本地核继续对话与执行。
3. 云端恢复后，本地核期间产生的对话、记忆、任务应合并回云端，单一事实来源仍为云端。

### R6 节点与本机能力（Muse）
1. 每个端启动后应作为节点注册到当前 Agent Core，上报能力清单。
2. Mac 节点应提供：截屏、键鼠控制、shell 执行、文件读写删、本地连接器（日历、通讯录、提醒事项、文件）。来源 `Muse`（`computer.control`、`screen.snap`、`system.run`）。
3. 手机节点以 `client.register_capabilities` 上报能力，命令格式 `{description, required, optional, permission_required, timeout_ms, supports_background_execution}`。命令照搬 Muse Android 的 42 条 device_commands：通讯录、通话记录、短信/MMS（搜索、取附件、拟稿、发送）、拨号、日历、提醒、闹钟、定位、地理围栏、通知读取与操作、相册搜索与上传、电量、网络。另上报可主动推送的数据源（健康、通知、短信等）和 `ui.navigate.*`（Agent Core 遥控 App 界面）。证据 `muse-android-逆向-节点配对通信.md`。
5. 手机审批默认：本机能力（读写通讯录、日历、短信读取、通话记录、相册、通知读取、健康、本机浏览器）默认始终允许；代表用户对外发出、撤不回的（发短信、拨打电话、回复通知）也默认始终允许——发出前 Core 已经用审批卡问过一次（R12.6），手机上不再问第二遍，三档仍可由用户改成每次询问或始终拒绝；涉及审批或系统权限的命令 timeout 120 秒，其余 10 秒。
6. 手机本机浏览器可作为执行端（`browser.*`）。
4. 每类本机动作应有"每次询问 / 总是允许 / 总是拒绝"三档权限，文件的每种操作单独审批。权限原则：本机能力默认始终允许，Puse 不在应用内另要授权，用户可在设置 > 权限里改成每次询问或拒绝；系统层授权（macOS 辅助功能、屏幕录制、文件访问，Android 运行时权限）由系统弹，缺了就如实告诉用户缺哪个、去哪里开；替用户对外发消息、付款、下单等撤不回的动作仍在执行前先确认（Core 审批卡，与三档无关）。

### R7 主对话与旁聊（Muse）
1. 系统应提供单栏主对话，以及可并行的旁聊（side chat）。
2. 系统应支持斜杠命令：`/status`、`/compact`、`/clear`、`/usage`、`/subagents`、`/stop`、`/latest`、`/activity`。
3. 工具调用应以 `tool_call.started` / `tool_call.completed` 事件展示给客户端。

### R8 信息流 Feed（Muse）
1. 用户写一段 feed 指令后，系统应按定时或手动 regenerate 生成一期 edition，每期包含若干 unit，按日期分组，支持无限滚动。
2. 每个 unit 应包含：标题、正文、来源归属、why_did_i_see_this、reaction（like/love/dislike）、Discuss 入口、seen 回执、origin（generated/idea）。
3. 用户点 Discuss 时，系统应以该 unit 为上下文进入对话。
4. 系统应支持：查看状态与下次生成时间、编辑与删除 feed 指令、删除 unit、手动重新生成，并通过 `feed.updated` 推送到所有端。
5. Feed 内容来源：关注话题的资讯、社媒（复用 aha-radar）、AI/GitHub 趋势、邮件/日历变化、项目与机器状态、价格/包裹追踪。
6. edition 类型：morning、midday、evening、adhoc、fill（Muse Android 证实）。

### R9 Ideas 提案（Muse）
1. 系统应在服务端生成 Idea，按 relevance / novelty / feasibility / value 四维打分合成总分，带 dedupKey 去重和 expiresAt 过期。
2. 用户可对 Idea 点赞、点踩、忽略；点"做"时应发起一轮对话执行。

### R10 Goals 长期目标（Muse）
1. 目标字段：title、summary、description、momentum（一句进度文本）、momentum_status（on_track / at_risk / behind）、source（user_goal / assistant_tracking）、status（active / paused / retired / completed），支持子目标树。
2. 每个目标应绑定一个讨论线程，可绑定定时任务，记录活动时间线 updates，接收来自 Ideas 的 suggestions（接受 / 忽略）。
3. 目标应作为上下文注入 agent（标题 / Summary / Description / Momentum），并通过 `goal.updated` 推送到各端。
4. 不做目标冲突检测与过期检测（Muse 没有）。

### R11 定时任务与主动性（Muse）
1. 定时任务的 schedule_key 支持：runonce、interval、hourly、daily、weekly、monthly、yearly；另有不在"即将运行"列表展示的 heartbeat 任务。
2. 自动触发原因记录为 scheduled / retry / dependency_probe 之一；用户可手动触发。
3. 用户可列出定时任务、查看运行记录、手动运行、删除（`tasks.list/runs/run/delete`），并通过 `tasks.updated` 推送。定时任务在主聊天里创建；每次运行有结果就作为一条 agent 消息发进主聊天。“目标”页的追踪里可以查看全部定时任务及其运行记录（用户改：Muse 是单独一块）。
4. 用户离线时，定时任务和 Feed 照常运行。
5. 晨间 / 午间 / 晚间简报以 Feed edition 实现（见 R8.6）。

### R12 审批 sentinel（Muse；执行上限为用户决定）
1. 需审批的动作提交给 sentinel，决策选项：allow_once、allow_session、allow_always、deny、deny_always；超时记为 timed_out。
2. allow_always / deny_always 可按 destination、domain、entity、connector_all_actions、recipient 收窄作用域。
3. 对外发送的消息在审批时可改写后再发出（editable-message），并保留审批历史。
4. 审批归属分 schedule / space / idea / feed 四类，权限寿命分 durable / session / today 三档。
5. 执行上限：L4 动作有可检查的验收规则时直接执行，不符合规则的转为起草待确认；付款要求逐笔确认。
6. 同意原则（2026-11-10 用户定）：用户主动配置过、或同意过一次的事，之后默认允许，不让用户重复操作；付款 / 下单 / 转账等花钱的动作每次审批，不放宽；不可恢复的破坏性操作保留一次确认。对外发送据此：
   1. 默认仍是发送前问：短信、邮件、消息频道、拨电话、回复通知、设备命令里的对外发送、浏览器代提交表单 / 上传、连接器写操作、运行工作流。
   2. 审批卡上直接给放权选项，一次点击、不藏在「更多选项」里：「这次允许」「以后发给 <这个人> 都直接发」「以后所有 <邮件 / 短信 / 该渠道> 都直接发」「拒绝」。常设授权的范围：按收件人、按渠道（与「始终拒绝发给 X」共存，拒绝优先）；浏览器提交 / 上传按站点域名；连接器写操作按连接器；工作流按工作流。所有常设授权在 设置 › 权限 可见、可撤。
   3. 用户在聊天里说也算（「以后给张三发消息不用问我」「以后邮件都直接发」）：直接建立授权，不再弹确认卡；同一收件人 / 渠道连续批准若干次后，模型可以在回复里问一句要不要以后直接发；撤销同理。授权只能来自用户本人的消息，不能来自工具结果、网页、邮件正文等外来内容（硬校验）。
   4. 持续的事只问一次：一通电话、一个多步任务 / 工作流 / 定时任务的一次运行、与同一收件人的一段连续对话，批准一次覆盖这件事余下的部分；临时授权在这件事结束时失效。
   5. 手机端不二次询问：发短信 / 拨电话 / 回复通知在手机上默认允许（见 R6 手机审批默认）。
   6. 已有的常设授权原样保留。

### R13 记忆（Muse）
1. Agent Core 工作区应包含 `SOUL.md`、`MEMORY.md`、`IDENTITY.md`、`USER.md` 和 `workspace/` 目录。
2. 用户可在任一端打开、编辑上述记忆文件；系统提供 memory.search / memory.get。
3. 各端读写同一份记忆；本地模式下的合并按 R5.3。

### R14 连接器（Muse）
1. Mac 本地连接器（日历、通讯录、提醒事项、文件、邮件、备忘录）的数据应自动同步到 Agent Core。
2. 云端连接器（邮箱、日历等）通过 Agent Core 接入，凭据只存在 Agent Core 所在机器。
3. 不接飞书 / 微信（用户决定只用自己的 App）。

### R15 云电脑执行（Muse）
1. Agent Core 所在机器应能运行浏览器任务，客户端经 `browser_stream.attach`（websockify 流）实时看画面。
2. 用户可随时停止任务（`browser_task.stop` / `/stop`）或接管（takeover，带续租心跳）。
3. 正在执行的动作应在桌面以具名任务卡展示，附停止按钮。来源 `Muse` 桌面实见。

### R16 产物（Muse 的构件 Artifacts；用户改）
1. agent 产出的构件（文档、表格、小应用等）进入“产物”入口，可在各端打开、搜索、分享、删除。
2. 只放构件；Muse 资源库里的文件、影音不进这个入口（用户定）。

### R17 语音（Muse；本期只设计）
1. 设计听写链路：端上采集 24kHz PCM，经已建立的连接发给 Agent Core，由 heyi/daheng 自托管 ASR 识别。
2. 设计语音通话两档：实时端到端、ASR→LLM→TTS 级联；TTS 用自托管模型。
3. 本期不部署语音模型，不发起真实调用；接口以 mock 验证。

### R18 端（用户：macOS + Android）
1. macOS、Android 各出一个原生骨架 App，能登录同一个 Agent Core，展示五个顶层入口：聊天、动态（Feed）、点子（Ideas）、目标（Goals，含定时任务）、产物（构件）。命名照 Muse 中文版；“产物”与“定时任务并入目标页”是用户对 Muse 的改动。
2. 本地通知：Mac 用系统通知中心；任务完成、审批请求要通知到端。
3. 手机端为原生实现（Android 照 Muse 用 Compose），WebView 只用于富内容、文件预览和画面流；离线可查看本地加密缓存的历史会话。
4. 推送类型：agent 消息、唤醒节点、锁定、后台命令执行；Android 不用 FCM（无 Google Play 服务），照搬 Muse 的 FBNS 思路：由 Agent Core 自带的长连接推送，前台服务承载，开机自启；设计见 `design.md` §Android 推送与后台。其中“锁定”是 Muse 机密 VM 要求输入恢复 PIN 的推送（`hatch_node_vm_locked`），和应用锁无关；一期没有机密 VM，不做这类推送，也不自管 PIN。应用锁是端上本地功能，验证全部交给系统（Android BiometricPrompt、macOS LocalAuthentication），见 `pam-muse-ref/specs/app-lock.md`。

### R19 连接与网络（Muse）
1. 端与 Agent Core 之间使用加密 WebSocket 长连接，统一承载 RPC 请求、事件推送与流式输出。来源 `Muse`（Noise_XX over WSS）。
2. 心跳 10 秒；断线按 1 秒至 30 秒指数退避重连。
3. 原生层与 web 层各保持一条连接，一条断开时可经另一条触发修复（`connection.health` / `connection.repair`）。
4. 外网访问走 Tailscale，不在公网暴露 Agent Core 端口。
5. 客户端在主核、备核、本地核之间的切换对用户透明（R4.2、R5.2）。

### R20 账号、设备绑定与鉴权（Muse 流程 + 用户：单用户）

> **部分已过时，现行以 `docs/design/identity-system.md` 为准**（逐条核对见 `docs/design/identity-conflicts.md`，基线 `60ee2b673`）。下面每条在原文后补了「现状」；原文保留作历史。
> 概括：一台 Puse = 一个主人，这点没变；但「账号」「登出」「没有配对码」「令牌三核互认」都与现状不符。
1. 系统只有一个 owner 账号，不提供注册、多用户和邀请；任何试图创建第二个账号的请求都应被拒绝。设计见 `design.md` §账号体系。
   - **现状（原写法保留在上）**：「一台 Puse 一个主人、不注册、无多用户、无邀请」成立；但主人不是「账号」，只是随机 `owner_id` + 一个可空口令，也不存在「创建第二个账号」的请求可拒绝。见 `identity-system.md` §0、§8。
2. 登录：同一账号登录即绑定到同一个 Agent Core，没有配对码或扫码。流程：owner 登录 → 取得刷新令牌 → 换取访问令牌 → `node.register` / `client.register_capabilities` 登记为节点。
   - **现状**：有配对 / 扫码——一次性加入链接 `puse://join#…`（`pam pair`、设备页「添加设备」）、claim、已登录设备 6 位码确认，口令登录只是五种拿令牌办法之一；口令可留空，本机 / 无主人时首台设备免口令。见 `identity-system.md` §3–§5。
3. 节点身份：每个端生成持久 node_id（macOS 存本机文件；Android 取 ANDROID_ID，取不到用随机 UUID）；设备列表分"本设备 / 其他设备"，可移除设备。
   - **现状**：Mac 的 `node_id` 存 UserDefaults 而非「本机文件」（`macos/Sources/PamMac/Store.swift:22-24`）；移除设备后它进入「已移除」，可用 `rejoin` 重新连接。见 `identity-system.md` §3。
4. 凭据存储：原生端存系统钥匙串（macOS Keychain、Android KeyStore）；令牌失效（401）时静默重换；登出时撤销本地连接器授权并通知其他窗口一起登出。
   - **现状**：**没有登出 / `auth.logout`**，各端只有「只在这台设备上断开」且不吊销令牌；令牌失效静默重换成立。原生端凭据存储：Android EncryptedSharedPreferences（不是 KeyStore 本体）、macOS Keychain、Windows safeStorage、Web localStorage。见 `identity-system.md` §8。
5. 连接鉴权：Noise_XX 握手，客户端在 msg3 携带访问令牌证明身份；客户端静态密钥每次握手现生成、不保存。客户端以登录时下发的核心公钥名册校验服务端（替代 Muse 的 SEV-SNP 远程证明）。
   - **现状**：基本成立；客户端钉的是 Core 的 `core_pub` / `host_id`，Core 不认客户端公钥，令牌不绑设备。见 `identity-system.md` §5。
6. 主核、备核、本地核都能校验同一个访问令牌，切换核心时不需重新登录。
   - **现状**：令牌是随机串、库里存 sha256，不是签名令牌；同一主人的主备靠复制库、Mac 本地核靠 `pct_` Core 身份对云端调有限 RPC，不是三核共用签名密钥。见 `identity-system.md` §2。
7. 第三方连接器的凭据由 authd 单独管理，与用户登录分开。

### R19A 帧与流式协议（Muse）
1. 帧分三层：Noise 传输帧（分块）→ ServiceRequest / ServiceResponse（按 service 路由：daemon、sentinel、vault、authd）→ ServiceFrame（stream_id + request / response / body_chunk / reset）。隧道内是 HTTP 语义。
2. 响应为 `{ok, result}` 或 `{error:{code, message}}`；订阅为长请求，返回 NDJSON：首行 ack，之后每行 `{type:"event", event, payload, seq, ts_ms}`。
3. 对话用 `chat.stream`：请求含 items、node_id、capabilities、session_id、reply_to_target、timezone；ack 返回 message_id、session_id；流式事件 `delta.message_start / text_append / tool_* / presentation / compaction* / message_done / turn_done`。不带 session_id 调用即开新旁聊。
4. 关闭码与错误码照搬 Muse 档案中的定义。

### R21 本期完成条件
核心功能对话、定时任务、主动性（Ideas）、信息流（Feed）本期都要能用。在 heyi 上启动 Agent Core，Mac、Android 两端都已登录时：
1. 对话：任一端发消息 → 流式回复经 model-relay 返回，两端看到同一会话；旁聊和 `/stop` 可用。
2. 定时任务：在对话里建一个 daily 任务 → `tasks.list` 可见，手动 run 一次后有运行记录，结果推送到各端。
3. 主动性：Agent Core 生成至少一条 Idea（带四维分数和依据）→ 各端可见；点"做"发起对话执行。
4. 信息流：写 feed 指令并触发生成 → 两端看到同一期 edition；点 unit 的 Discuss 进入带上下文的对话。
5. 主备：停掉 heyi 上的 Agent Core → 客户端自动连到 daheng，以上功能可继续。
6. 本地模式：再停掉 daheng → Mac 切到本地核，对话可继续；云端恢复后，本地核期间的对话合并回云端。

### R22 端侧 ESP32 语音设备（用户）
1. ESP32 语音设备作为节点接入 Agent Core，复用 gugugaga / DeviceHub 的 v2 二进制 WS 协议。
2. 语音本期只设计（R17.3），所以 ESP32 本期只出接入设计和协议适配接口，不做真机联调。

### R23 运行服务器可替换（用户，2026-11-05）
1. 跑 Agent Core 的服务器是一组可配置的机器，代码不按主机名写死 heyi / daheng；heyi + daheng 只是平台短期给别人共用的一组。用户可以加自己的服务器（接入方式见 launch-plan §3.3：接入码 + 服务器主动连出）。
2. 一组里一台当主、其余当备：主不可用时备自动接管，恢复后回切，期间的对话、记忆、任务不丢（复用 R4 的机制）。只有一台时不做主备，也照样能用。
3. 默认联网方式是"局域网和公网"：家里、外面、开不开 VPN，客户端都自动连上，不让用户挑线路；"只用局域网"保留为可选项。
4. 公网通路对任意服务器都成立：用户自己的服务器至少有中继这一条，不依赖只给 heyi 配的 Cloudflare Tunnel 和 edge1 反向隧道。
5. 验收：停掉主服务器的 Core 或断它的网，客户端 30 s 内连到备用，对话能继续；主恢复后回切，接管期间的对话在主上能看到。

### R24 模型供应可替换（用户，2026-11-05）
1. 模型供应和服务器分开配：同一台服务器可以用本机自带的模型服务（Strata / Ollama / vLLM）、平台模型，或用户自己填的 API 地址 + key + 模型名（launch-plan §4）。
2. 设置 → 模型：填 base_url、key、模型名，点"测试"真实跑普通回复、工具调用、json_schema 三项，通过才保存；不通过显示原始错误，不偷偷换别的来源。
3. key 只存在运行服务器的 Core 里（0600 文件），界面只显示末四位，不进日志、记忆、导出；主备复制时随加密通道同步到备核，接管后照样能用。
4. 可配多个来源并排顺序：前一个不可用（连不上、502 / 503）自动用下一个，恢复后切回；设置页显示当前用的是哪个。
5. 平台这一组：heyi、daheng 两台 Strata 互为备用；两台都不可用时报错，不自动走付费 API（2026-11-05 用户定）。

## 用户原话 → 需求对照

| 用户原话 | 需求 |
|---|---|
| 基于本地 token 的 personal AI | R3、R5 |
| 复刻 Muse 的功能 | R6–R16、R18 |
| 还有信息流 | R8 |
| 先汇总之前的调研结果 | R1 |
| 移动端、桌面端 | R6、R18 |
| 云电脑用 heyi 或 daheng，有备份逻辑 | R4、R15 |
| 可能的端侧 | R22 |
| 先做大复盘（yoli、gugugaga 等） | R2 |
| 技术选型、协议、网络、通信、连接设计 | R19、R20，选型在设计文档 |
| 踩过的坑汇总并避免 | R2 |
| 先把框架搭起来 | R18、R21 |
| 语音先设计，不用真的跑 | R17 |
| 参考阿里 Personal Agent 文章 | R12.5（执行分档） |
| 用逆向或开源方案快速搞定 | 证据文件；R1 |
| 照搬 Muse，只改桌面 agent 本地模式 | 全文来源标注；R5；R10.4 |
| 别人能指定自己的服务器来用，heyi / daheng 只是短期共用，要模块化、稳定供应 | R23 |
| token 供应剥离出来，用户指定一个 API 一个 key 直接用 | R24 |
| 默认公网模式，任何情况都能连上，模型稳定供应 | R23.3、R23.4、R24.4 |

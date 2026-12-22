# personal-ai-muse 设计文档

> 状态：全部章节已写完；§14 已确认，§13 的选择待你检查。
> 原则：照搬 Muse，唯一改动是桌面端有本地模式；Muse 没有的不做。需求编号见 `requirements.md`，复盘见 `retro.md`。Muse 证据文件都在 Qoder 调研目录的 `03-档案/A1-核心/` 下，下文用 `[机制]`、`[登录]`、`[安卓]`、`[feed]` 分别指 `muse-机制逆向-goals主动性执行.md`、`muse-macos-逆向-登录配对通信.md`、`muse-android-逆向-节点配对通信.md`、`muse-信息流与审批-逆向.md`。

## 1 总体架构

```
          ┌──────────── Tailscale tailnet ─────────────┐
  macOS App (SwiftUI + WKWebView 里跑 React)            Android App (Kotlin + Compose)
     │  节点：截屏/键鼠/shell/文件/本地连接器              │  节点：42 条设备命令 + 数据源
     │  本地核（Agent Core，平时待命）                     │  推送长连接（前台服务）
     └──────── Noise_XX over WSS ────────┬──────────────┘
                                          │
              ┌───────────────────────────┴───────────────┐
              │ Agent Core（heyi 主 / daheng 热备）        │
              │  gateway   连接、帧路由、订阅、推送          │
              │  daemon    agent loop、工具、记忆、Feed、    │
              │            Ideas、Goals、tasks、产物        │
              │  sentinel  审批与权限                       │
              │  authd     owner 账号 + 连接器凭据           │
              │  vault     密钥                             │
              │  browser   云端 Chromium + websockify 画面流 │
              └──────────────┬────────────────────────────┘
                             │ OpenAI 兼容 /v1
                      model-relay（heyi 一份 / Mac 一份）
```

和 Muse 一一对应：Agent Core = Muse 的 VM（服务名照搬 gateway、daemon、sentinel、authd、vault）；macOS、Android App 都是节点；agent loop、记忆、调度只在 Agent Core 上跑 `[机制]§6`、`[安卓]§5`。

对 Muse 的偏离只有四处，都在下文对应章节里写了原因：
1. 本地模式（用户要求）：Mac 上多跑一份 Agent Core。
2. 主备（用户要求）：heyi、daheng 两台。
3. 单用户账号，取代 Meta Account（§9）。
4. 用核心公钥名册钉扎，取代 SEV-SNP 远程证明（§9）。

## 2 技术选型

| 部分 | 选择 | 依据 |
|---|---|---|
| Agent Core | Python 3.12 + asyncio，HTTP 部分用 FastAPI | 工作规范默认的服务栈；复用 model-relay 同语言生态 |
| 存储 | SQLite（WAL）+ 工作区文件（SOUL/MEMORY/IDENTITY/USER.md、workspace/） | 单用户单机；工作规范默认 |
| 模型 | model-relay 的 OpenAI 兼容 `/v1`，模型名写在配置里 | R3 |
| agent loop | 自建：工具调用循环 + 子 agent + compaction | 用户定：不用 OpenClaw 等底座 |
| 云端浏览器 | Playwright Chromium + Xvfb + websockify | Muse 用 websockify 流（`browser_stream.attach`）`[机制]§3.3` |
| macOS App | SwiftUI 原生壳 + WKWebView 内跑 React/TypeScript/Vite 前端 | 照搬 Muse：二进制链接 SwiftUI + WebKit，内嵌 46MB 的 React bundle |
| Android App | Kotlin + Jetpack Compose，WebView 只用于富内容、文件预览和画面流 | 照搬 Muse Android `[安卓]§4` |
| 加密传输 | Noise_XX_25519_AESGCM_SHA256 over WSS，各端用平台密码库实现，统一用官方 Noise 测试向量校验 | 照搬 Muse；三端各自实现，向量保证互通 |
| 网络 | Tailscale；Agent Core 不对公网开端口 | R19.4；heyi/daheng 已在 tailnet 上 |
| 语音（只设计） | heyi/daheng 自托管 ASR（firered-asr）、TTS（qwen3-tts），经 model-gateway | R17 |

## 3 Agent Core

### 3.1 服务与 RPC 命名空间

服务按 Muse 的 `service` 字段路由 `[登录]§3`。第一版实现的命名空间照搬 Muse 的方法名 `[机制]§5`：

| 服务 | 命名空间（第一版） | 对应需求 |
|---|---|---|
| gateway | `chat`、`session`/`sessions`、`goals`、`api.ideas`/`api.idea-cards`、`tasks`、`activity`、`feed`、`memory`、`fs`、`artifacts`、`connectors`、`skills`、`subagents`、`browser_task`/`browser_stream`、`computer`、`node`/`nodes`、`client`、`identity`、`model`、`config`、`navigation` | R7–R16 |
| daemon | agent loop、工具执行、调度器、`permissions.inventory`、`grants.list` | R7、R11 |
| sentinel | `egress.approvals`、`egress.approval.decide/editable_message/edit_message/history`、`egress.permissions.*`、`permissions.settings` | R12 |
| authd | `auth.*`（§9）、`custom_connectors`、`credentials`、各类 oauth 回调 | R14、R20 |
| vault | 签名密钥、连接器凭据加密 | R20 |

Muse 有、但第一版不做的：`peers`、`shared_agents`、`sharing`（多人互通，单用户用不到）；`shopping`/`hotels`/`wallet`/`ads`（Meta 自家电商与广告）；`channels`/`whatsapp`/`messenger`（用户定：不接外部渠道）；`podcasts`；`email.mailbox.*`（agent 自有邮箱，依赖 Meta 邮件服务）；`redteam`/`dyi` 等调试类。

### 3.2 agent loop（daemon）

依据 `[agent]`=`muse-agent与模型调用-逆向.md`（B、C 节）。实现在 `core/src/pam/agent.py`、`prompts/`。

1. 入口：主聊天、旁聊、子 agent、定时任务 worker、主动投递回合都走同一个 loop，区别只在“块集”和工具受众。
2. 系统提示按会话类型拼积木 `prompts/blocks/<面>/<块>.md`（`[agent]`B1）。主聊天块序照 B2：身份与价值观 → 只为用户一人 → 常驻文件 → 工作区 → 工具 → 记忆 → 如何演进 → 目标与 todo → 主动性 → 一键选项与卡片 → 安全与审批 → 写作风格 → 格式 → 上下文管理。其余块集：旁聊（加“这个对话”块）、子 agent（B3：不能直接对用户说话、记忆只读）、定时 worker（E8：脱机、结果发进主聊天）、管线步骤（E0：只交 `finish_step`）、投递回合（E4 handoff）。提示文字自写，只照搬结构与规则。
3. 每轮注入：SOUL/IDENTITY/USER/MEMORY/HEARTBEAT/AGENTS.md 全文（B2-3；超过 `standing_context_chars` 的整篇省略并插提示）、按本轮消息自动检索的记忆、todo、相关目标；末尾追加 turn_directives（B2-17：输出语言、先搜记忆、压缩后重读 todo、子任务提醒）。
4. 工具按 `namespace.function` 组织（C1/C2：`pam.read/write/edit/exec/memory_search/memory_get/create_options/nothing_to_do`、`todo.write`、`chat.read_messages`、`browser.search/open`、`cron.*`、`user_goal.*`、`feed.*`、`idea.*`、`artifact.*`、`widget.*`、`subagent.*`、`message.send`、`device.list/invoke`）。relay 不接受带点的函数名，线上名把点写成 `__`。按会话受众（chat/side/subagent/worker/delivery）下发不同工具集。
   - `pam.exec`：Muse 在 nspawn 容器里跑；这里在本机，限定工作区目录、HOME 指向工作区，直接执行不审批（审批范围照 Muse，见 §6.5）。
   - 子 agent 与定时 worker 不能改 MEMORY/USER/SOUL/IDENTITY.md（B3 只读变体）；日记 `memory/YYYY-MM-DD.md` 只能追加。
5. 流式事件：`delta.*`（§4.3）；卡片另发 `delta.presentation`（§6.12）。
6. 主聊天单条永续 + 滚动 compaction（C4）：历史超 `compaction_chars` 时，先 memory flush（便宜模型把要点追加到当天日记），再用摘要替换一段连续历史；`compactions` 表记首末消息 id 与 `summary_text`，摘要作为一条隐藏消息留在原位置；下一轮 turn_directive 提示重读 todo；原文可用 `chat.read_messages` 回翻。
7. 子 agent 见 §6.13。
8. relay 偶尔把英文思考句混进正文：llm 层 `MetaFilter` 缓冲回复开头英文为主的句段，若含第一人称/指称用户且后面跟中文正文（或这一步是工具调用），整体丢掉；纯英文对话原样保留。
9. reasoning 模型（Qwen3.8-Flash）：按模型名把 `[model_options]` 并进请求体（`chat_template_kwargs.enable_thinking=false`），这类模型不再发 `reasoning_effort`；content 为 null/空、又没有工具调用时，用 `reasoning_content` 兜底当正文。

### 3.3 数据

SQLite 表（字段照搬 Muse 的前端模型，Muse 前端没有的字段按需最小补充）：

| 表 | 主要字段 | 来源 |
|---|---|---|
| sessions / messages | session_id、title、pinned、archived；message_id、role、items、reply_to | `[登录]§4` |
| goals / goal_updates | 见 R10.1；update_id、title、summary、effective_at | `[机制]§1` |
| ideas | content、presentation、scores(relevance/novelty/feasibility/value/composite)、dedupKey、expiresAt、generator、lane | `[机制]§2.1` |
| tasks / task_runs | job_id、schedule_key、cadence、next_run_at、prompt、enabled；run_id、trigger(scheduled/retry/dependency_probe/manual)、status、result | `[机制]§2.2`（prompt、result 前端未取证，按需补充） |
| feed_prompts / editions / units | prompt；edition_id、kind、day；unit 字段见 R8.2 | `[feed]` |
| approvals / grants | approval_id、payload、decision、scope、lifetime | `[机制]§3` |
| nodes / owner / refresh_tokens / cores | 见 §9 | — |
| events | origin_core、seq、type、payload、ts | §5，用于主备复制与本地合并 |

### 3.4 调度器

- 定时任务：`schedule_key` 7 种，加 heartbeat。到点按 `scheduled` 触发，失败按 `retry` 重试 `[机制]§2.2`。agent 任务在 `task` 会话里以定时 worker 块集运行，结果发进主聊天。
- 内置后台作业节奏（`[agent]`E0/E1）：

| 作业 | 节奏 | 依据 |
|---|---|---|
| Feed edition | 早 08:00 / 午 12:30 / 晚 19:00 | 既有 `[feed]` |
| Ideas | 每天 07:30 | E0“Ideas 每天” |
| 记忆整理 | 每小时（无新信号直接结束） | E0/E5 |
| 主动推送 | 每小时 | E4（Muse 节奏未取证，按每小时） |
| Heartbeat | 每 30 分钟 | E1（Muse 为 runtime-managed，周期未取证） |

- 写进 `config.toml [schedule]`，`ensure_builtin` 按配置同步。
- 用户离线时照常运行（R11.4）。同一时刻只有当前主核的调度器在跑（§5.2）。
- 调度器跑在 `pam serve` 进程里（§6.15）；只要 CLI 不起网关时才单独跑 `pam daemon`，两者不要同时开（`--no-scheduler` 关掉网关里那份）。

## 4 协议

### 4.1 连接

- 入口：`wss://<core>/v1/noise`，跑在 tailnet 内。照搬 Muse 的路径 `NOISE_WS_PATH='/v1/noise'`。
- 握手：Noise_XX_25519_AESGCM_SHA256，prologue 为空。
  - msg1：客户端带 32 字节 client_nonce。
  - msg2：核心回静态公钥。客户端检查它在名册里（替代 Muse msg2 里的 AttestationBundle）。
  - msg3：客户端带 `{access_token, node_id}`。Muse 带的是 `{notary_token, rv_key | client_proof}`。
  - 访问令牌改放在 msg3 里，不像 Muse 那样放进 URL，避免令牌进入代理日志。
- 双连接：桌面端原生层和 web 层各开一条连接。一条断开时，经另一条发 `connection.health` / `connection.repair{target:native}` 触发修复 `[机制]§6`。
- 保活：macOS 10 s；Android 应用层 30 s、网络层 15 s。重连退避 1 s→30 s，最多 10 次，之后每 60 s 探测一次。全部照搬两端各自的常量。

### 4.2 帧

照搬 Muse 的三层帧 `[登录]§3`：

```
NoiseTransportFrame   分块加密传输
  └ ServiceRequest / ServiceResponse   {service, method, path, headers, body}
      └ ServiceFrame   {stream_id, request | response | body_chunk | reset}
```

- 隧道里跑的是 HTTP 语义：每个 RPC 方法映射到一条 `METHOD /path`，与 Muse 的路由表一致，例如 `tasks.run` → `POST /tasks/{job_id}/run`。
- 单条连接上按 stream_id 多路复用；Muse Android 是 64 路。
- 帧序列化用 protobuf。Muse 的帧描述符内联在 bundle 里，`.proto` 按那份描述符写。

### 4.3 响应、订阅、流式

- 普通响应：成功 `{ok:true, result}`，失败 `{ok:false, error:{code, message}}`。
- 订阅（`*.subscribe`、`push.subscribe`）：一个长请求，返回 NDJSON。首行是 ack，之后每行 `{type:"event", event, payload, seq, ts_ms}`。断线重连时带上 `last_seq`，从断点续推。
- 服务端事件照搬 Muse 的名字：`feed.updated`、`goal.updated`、`activity.updated`、`tasks.updated`、`sessions.updated`、`fs.updated`、`files.updated`、`identity.updated`、`model.updated`。
- 对话流式：`chat.stream` 先回 ack `{message_id, reply_to_message_id, session_id}`，之后推 `delta.message_start` → `delta.text_append{text}` / `delta.tool_*` / `delta.presentation` / `delta.compaction*` → `delta.message_done{status, summary}` → `delta.turn_done`。请求不带 session_id 时开一个新旁聊。
- 关闭码与错误码：照搬 Muse 的 4001–4011 定义 `[登录]§3`。其中 SEV-SNP 证明失败对应的关闭码改用于“核心公钥不在名册”。

## 5 主备与本地模式

### 5.1 核心角色

| 核心 | 位置 | priority | 运行内容 |
|---|---|---|---|
| heyi | 主 | 1 | 全部 |
| daheng | 热备 | 2 | 平时只做复制和探活；接管后运行全部 |
| mac-local | 本地 | 3 | 平时待命；接管后只运行对话与本机执行，不跑定时任务、Feed、Ideas |

本地核只在云端两台都不可用时接管对话。它不跑调度，否则云端恢复后会出现重复的 Feed 和重复执行的任务。这是我加的限制，见 §13。

### 5.2 谁是主

- 主核持有一份租约，写在当前主核的数据库里，每 10 s 续一次，并经复制同步给备核。
- daheng 连续 3 次（30 s）探测不到 heyi 且租约已过期，就接管为主核，租约 epoch +1。
- heyi 恢复后先以备核身份追平事件，再在租约到期时交回主核。回切由主核主动发起，不由 heyi 抢回。
- 主备探活与切换复用 gugugaga 的 `scripts/ha/gugugaga_ha.py`：每 3 s 带 HMAC 探对端 `/__ha/status`，并要求 `/readyz` 就绪；选 `(epoch, node_id)` 最大的为主；连续 3 轮无主且本节点最优时升主；接管时把 pending/running 的外部动作标为 `failover_unknown`，不重放。脚本里写死的主机、IP、隧道 ID 改为读环境变量。
- 仲裁：gugugaga 只有两个节点，网络分区时会双活，恢复后 epoch 低的一侧写入被覆盖（`retro.md`）。这里让 Mac 当见证者：升主需要拿到另一方（对端或 Mac）的确认。Mac 离线时退化为两节点，按原逻辑运行。见 §13。

### 5.3 复制

- 每个核心把数据变更写成 events 表，按 `(origin_core, seq)` 编号，主核实时推给备核。工作区文件变更也作为事件复制。
- 备核按序回放事件。接管时，从最后一个已确认的 seq 继续。
- 客户端订阅带 `last_seq`，换到新核心后补推未收到的事件。

### 5.4 本地模式的合并

- 本地核接管期间产生的会话、消息、工具结果写入本地 events，origin_core 记为 mac-local。
- 云端恢复后，本地核把这些事件推给主核。主核按 ts 回放：会话和消息直接追加；记忆文件的修改追加进 MEMORY.md 末尾的“本地模式期间的修改”一节，由下次记忆整理并入正文。
- 合并完成后，Mac 客户端切回主核，本地核回到待命。

### 5.5 模型路由

事实（`retro.md` model-relay 节）：relay 是纯标准库 Python，可以在 heyi 上跑；但 GPT（cockpit）、Claude（kiro-rs）、sub2api、grok2api 这些上游都依赖 Mac 本机，heyi 上那份只剩直连公网 API 的源（如智谱、百炼、minimax）。relay 当前只监听 127.0.0.1，`MODEL_RELAY_EXTRA_LISTEN` 可以追加绑定地址。

所以“两处都跑，云端优先”实际是：

| 核心 | 顺序 |
|---|---|
| heyi/daheng | Mac relay（经 tailnet，GPT/Claude 等主力模型）→ heyi relay（公网直连源，作降级） |
| mac-local | Mac 本机 relay |

Mac 关机或休眠时，云端核心只能用 heyi relay 上的模型；已确认接受，见 §14。

调用约束（来自复盘）：
- 只作为 HTTP 客户端调用现网 relay，不复制 relay 代码进本仓库（yoli-studio 复制后分叉，400 修复只在副本里）。
- 健康检查用一次真实短问答，不看 `/health`（relay REL-04、echo BUG-149/161）。
- 只校验所需模型 ID 在 `/v1/models` 里，不对整份目录做严格匹配。
- 流式按增量处理，接受 usage-only 尾帧（echo BUG-073/075）；重试带退避，避免 claim storm（BUG-068）。
- 工具名不依赖大小写原样返回（relay REL-17：kiro 渠道把工具名改成驼峰）。

## 6 核心功能

### 6.1 对话（R7）

- 主对话为单栏；旁聊调用 `chat.stream` 时不带 session_id，服务端返回新的 session_id。会话管理用 `session.start/archive/pin/rename/delete`、`sessions.list/get`。
- 斜杠命令：`/status`、`/compact`、`/clear`、`/usage`、`/subagents`、`/stop`、`/latest`、`/activity`（macOS）；Android 端另有 `/side`、`/fork` `[安卓]§4`。
- 停止：`chat.cancel` 或 `/stop`。
- 历史：`chat.history`、`chat.history_window`、`chat.search`；未读数 `chat.unread_count`。

### 6.2 定时任务（R11）

- 在对话里让 agent 建任务，agent 用内部工具写入 tasks 表。用户侧接口 `tasks.list/runs/run/delete/subscribe`，照搬 Muse；Muse 没有启停开关，这里也不做。
- 每次运行就是一轮 agent loop，结果写进 task_runs，并推 `tasks.updated`。有结果时，作为一条 agent 消息发进主聊天（带任务名和“查看运行记录”入口），同时走 `bot_message` 推送。
- 目标页的追踪区列出全部定时任务：频率、下次运行、运行记录、手动运行、删除；绑定了目标的任务同时显示在该目标详情里。
- 审批作用域里有“只对这个任务”（`deny_for_this_scheduled_task` 等）。

### 6.3 主动性 Ideas（R9）

依据 `[agent]`E2。实现 `core/src/pam/ideas.py`，骨架见 §6.10。
- allocate(code)：分类词表（11 个 domain）+ 现存卡片；gate：上次以来没有新的用户消息/目标进展/记忆/反应且已有卡，直接结束。
- 研究 lane（code 汇总）：research_user_context（MEMORY/USER/近期用户话）、research_goals、research_capabilities、可选 research_web_discovery（`[ideas] web_discovery`）。
- plan（writer）：`briefs[]` 每张只站在一个用户信号上，`lane ∈ exploit/explore/stretch`，写 payoff；可退役 ≤3 张旧卡（completed/cancelled/invalidated）。同信号的 brief 由代码去掉。
- 每个 brief 一个 writer：卡片 + 四轴自评 1–5（feasibility/personalization/novelty/value）+ execution contract（承诺结果、前提、硬约束、成功标准）+ date_label + ttl。
- 独立 judge：craft 1–5、single_signal、duplicate_of；craft≤2 修一次；writer 自评 feasibility≤2 删除。
- 语义去重：judge 判重 + 标题 trigram Jaccard ≥0.45 + dedup_key；composite 由自评映射（权重 R .35/V .30/F .20/N .15，Muse 公式未取证）。
- bandit：`idea_bandit(domain, lane, alpha, beta)`，like +1、do +2、dislike 记失败 1、dismiss 记失败 0.5；lane 权重带 0.15 探索下限，作为 plan 的参考。
- “就这么办”：按卡上的 contract 执行（E2 ideas_builder 的简化版：同一个 agent 在 idea 会话里执行）。

### 6.4 信息流 Feed（R8）

依据 `[agent]`E3。实现 `core/src/pam/feed.py`，骨架见 §6.10。
- brief：用户写的 feed prompt（`feed.prompt_get/prompt_update`），可多个具名。
- taste summary：由 Love/Like/Dislike、Discuss 里用户的话、近期主聊天（不含旁聊）生成并缓存；“只读到帖子不算口味证据”。writer 只读摘要，不读聊天原文。
- 每期流程：plan（2–4 个 beat，每个一条查询）→ 采集候选 → 没有材料直接结束 → 唯一 writer 每帖新写（不是聚合）→ 独立 judge（grounded / fresh，keep/fix/drop）→ fix 的修一次 → 代码校验来源必须是候选 id、`act_by` 必须是日期 → 有 `act_by` 的按日期靠前 → 写 edition，推 `feed.updated`。
- unit 新增 `beat`、`stake_type`（none/money/time/health/work/relationship）、`act_by`；保留 `why_did_i_see_this`、`verify_hint`。
- 来源适配器：

| 来源 | 实现 |
|---|---|
| 关注话题的资讯 | agent 的 web 搜索工具 |
| 社媒讨论 | 调用 heyi 上常驻的 aha-radar（:8900）现有接口 |
| AI / GitHub 趋势 | 复用 radar 的抓取与评分 |
| 邮件 / 日历变化 | 连接器（§6.8）和 Mac 本地连接器同步的数据 |
| 项目与机器状态 | Agent Core 对 heyi/daheng、relay 的探活结果 |
| 价格 / 包裹 | agent 的 web 抓取工具，作为 feed prompt 里的追踪项 |

- unit 字段与交互照搬 R8.2：reaction、seen 回执（附停留时长）、Discuss（以 unit 为上下文发起 `chat.stream`）、删除、why_did_i_see_this。
- 正文里写明不确定的地方，照搬 Muse 桌面实见的做法：推送内容里自带核验提示。

### 6.5 审批 sentinel（R12）

审批范围收敛到 Muse 原生，2026-10-27 用户定：“除 Muse 本身就有的审批外，额外审批全部去掉”。
- 要审批的只有两类：代表用户对外说话/行动（`message.send` / `message.use`、`mail.use` 发信、`phone.sms` 发短信、`phone.notifications` 回复通知；节点命令里的 `sms.send`、`call.place`、`email.send`、`notifications.action` 回复等，见 `nodes.OUTWARD`；浏览器代提交 / 上传；连接器（MCP）写操作；运行工作流）和购买/付款（`approval="payment"`，逐笔确认，不生成 always grant）。
- 直接执行、不弹审批：`pam.exec`、工作区写入、节点命令（含 `system.run`、`fs.write`、`notify`、`sms.draft`）、建改定时任务、点子执行、子 agent。
- 匹配已有 grant（按 scope 和 lifetime）就直接放行；否则生成审批卡，推到各端（`approval.requested`），用户在 App 内或通知里决定（`approval.decide`）。
- 决策：allow_once、allow_session、allow_always、deny、deny_always，超时记为 timed_out。always 可以按 destination、domain、entity、connector_all_actions、recipient、channel、workflow 收窄。
- **同意原则**（R12.6，2026-11-10 用户定）：用户主动配置过或同意过一次的事，之后默认允许，不让用户重复操作；付款类每次审批；不可恢复的破坏性操作保留一次确认。落到对外发送上：
  - 默认发送前问。卡上直接摆放权按钮（`Approval.grant_options`，一次点击 = `approval.decide{decision:"allow_always", scope}`）：按收件人（「以后发给 X 都直接发」）、按渠道（「以后所有邮件 / 短信 / 电话 / 消息 / 通知回复都直接发」）、网页卡按站点域名、连接器卡按连接器；工作流卡沿用「始终允许这个工作流」。付款卡没有。
  - 授权怎么存：收件人 / 渠道 / 站点授权记在伪工具名 `channel:<渠道>` 下（`message.use`、`message.send`、`mail.use`、`phone.sms`、`device.invoke` 等发同一渠道的工具共用一条），连接器授权记在 `connector:<server>` 下（`scope_kind=connector_all_actions`）；匹配时查 `tool IN (工具名, '*', 'channel:<ch>', 'connector:<c>')`。老用户按工具名记的授权照旧匹配，不迁移。
  - 匹配规则：拒绝优先（allow 与 deny 同时命中按 deny）；允许按收件人要求收件人集合完全相同（#574），拒绝按收件人只要有交集就拒；渠道授权不看收件人。
  - 一次批准只属于一个请求：`allow_once` 只放行卡上那一个请求（参数在送审前已全部定好，卡和执行读同一份请求内容），不连带任何临时授权，也没有同对话免卡时间窗；参数变了就是新请求，要重新批准。想让同类动作不再问，由用户在卡上选「只对这个任务」（`allow_session`）或「始终允许」（`allow_always`），这些是独立的规则。
  - 用户在聊天里说也算：模型调 `permissions.grant` / `permissions.revoke` 直接建立 / 撤销授权，不再弹确认卡。硬校验（`misc_tools._user_words`）：这一轮必须由用户本人的消息发起（定时任务、点子、主动推送、子 agent 一律拒）；这一轮里只要读过外来内容（除 `sentinel.INTERNAL_RESULT` 列出的内部工具外，任何工具的结果——网页、邮件、短信、通知、文件、连接器、子 agent）就拒；`user_said` 必须是用户这条消息里的原话（子串）。付款、工作流不能这样授权。
  - 同一收件人 / 渠道被用户连续批准 `suggest_after`（默认 3）次时，工具结果里带一句 `permission_hint`，模型在回复里问一句要不要以后直接发；建不建仍由用户回答后走上面的硬校验。
  - 手机端不二次询问：Android NodePolicy 对发短信 / 拨电话 / 回复通知默认始终允许（三档保留，用户设过的档位不动），因为 Core 已在发送前问过。
  - 所有常设授权在 设置 › 权限 ›「记住的选择」里可见可撤（`grants.list` / `grants.revoke`）。
  - 消息频道 hub（`channels.send`）的免审规则归 hub 自己管，本轮未接入上述范围。
- 要发出去的消息可以在审批时改写（`editable_message` / `edit_message`）。
- L4 验收规则：目标或任务定义里写了可检查的规则时，对外发送符合规则就自动放行（只减少审批，不增加）；付款不看规则。
- 不做 HITL 范围开关（`only_chat` / `chat_crons_spaces`）：上面两类在所有来源（对话、定时任务、点子、主动推送）都审批，其余在所有来源都不审批。

### 6.6 记忆（R13）

依据 `[agent]`B2-7、C4、E5。实现 `core/src/pam/memory.py`。
- 工作区：SOUL/IDENTITY/USER/MEMORY/HEARTBEAT/PROACTIVE_PREFERENCES.md、`memory/YYYY-MM-DD.md` 日记（只追加）、`artifacts/`，git 记版本。
- 实时层：主 agent 学到要记的事，先用 `pam.edit` 写进 MEMORY.md 再回复，对用户只说“我记住了”。回复前用 `pam.memory_search`（2–3 个改写 query）检索 MEMORY.md、近 30 天日记、待整理条目（FTS5 trigram）。
- 压缩前 flush：便宜模型抽状态变化与事实，追加到当天日记。
- 每小时整理（替换原来的凌晨整篇重写）：window（watermark 之后的可见消息）→ 没有用户新消息直接结束 → extract（带出处的 claims：kind/text/source/quote）→ 代码核引用确实出现在原文 → verify（独立 judge 试图反驳）→ 追加日记 + `memory_claims` 表 → 编号快照 + hash → reconcile 提行级编辑（replace/insert_after/delete，每行一次，保留标题，`MEMORY_BUDGET`=12000 字节）→ 代码校验 → 四视角审查（evidence/temporal/completeness/preservation）→ 改动≥保留时再做一次保全复核 → hash 未变才落盘，被替换/删除的旧行先进日记 → 重建索引。
- 未做：384 维向量、`supersedes_claim_id`、memory/bank、遗忘流程。

### 6.7 Goals（R10）

- 字段与接口照搬：`goals.list/get/update/reorder/delete`、`goals.suggestions.decide`、`goal_prompt`。
- momentum 文本和 momentum_status 由 agent 每次推进目标时更新，同时写一条 goal_update。
- 目标可以绑定一个讨论线程和定时任务，`association_type=cron`。
- 不做冲突检测和过期检测。

### 6.8 连接器（R14）

- Mac 本地连接器：calendar、contacts、reminders、filesystem、mail、notes，经 macOS 节点读取，自动同步到 Agent Core。iMessage 和 WhatsApp Muse 也有，但用户定不接外部渠道，这里不做。
- 云端连接器：邮箱用 IMAP/SMTP；日历用 CalDAV。凭据存在 authd/vault，接口为 `connectors.*`、`credentials.*`。

### 6.9 云电脑执行与产物（R15、R16）

- 浏览器任务：Agent Core 上起 Chromium（Xvfb），websockify 出画面。客户端调 `browser_stream.attach` 查看，`browser_task.takeover` 接管（按 controlExpiresAtMs 续租心跳），`browser_task.stop` 停止。
- 桌面端执行中显示具名任务卡和红色停止按钮，照搬 Muse 桌面实见。
- 产物：只放构件，`artifacts.list/pin/share/remove/subscribe` 管理；构件文件存 `workspace/artifacts/`。记忆文件和其他工作区文件不进产物，从设置里打开。

### 6.10 后台管线骨架

依据 `[agent]`E0/G4。实现 `core/src/pam/pipeline.py`。每次运行记 `workflow_runs`，每步记 `workflow_steps`（step、kind=code/writer/judge/repair/classifier、model、status、output）。
- 统一形状：代码取窗口 → 无新信号直接结束 → 唯一 writer 步 → 独立 judge（另一次调用、另一份提示）→ 最多修一次 → 代码校验后写盘。
- 模型步骤的系统提示是 `pipeline_step` 块集；必须调用 `pam.finish_step`，参数就是该步声明的 JSON schema（`tool_choice=required`），可选 `outcome=no_change`。形状不对带错误重问一次，还不对记 failed。研究类步骤可以带只读工具（`pam.read`、`pam.memory_search`、`browser.search` 等）。
- 查看：`pam workflows`、`pam workflows --run <id>`。

### 6.11 主动推送

依据 `[agent]`E4。实现 `core/src/pam/proactive.py`，每小时一次（`[schedule] proactive`）。
1. producers(code)：at_risk/behind 的目标、近一天失败的定时任务、3 天内 `act_by` 的 feed unit、新的高分点子、近 3 天的 event/state_change 记忆、等了半小时以上的审批、heartbeat 发现。20 小时内处理过的候选不再进入；没有候选直接结束。
2. classify（judge 角色）：每条打 `regular / high / urgent`，只打分不查证，拿不准选 high；参考 PROACTIVE_PREFERENCES.md。
3. research（writer，只读工具）：回源核实，提前备好帮助，输出 `opportunities[{key,title,prepared_work,evidence[≥1],action,useful_until}]`。
4. compose：`messages[≤2]{items,handoff,priority∈regular|high,kind∈offer|heads_up|follow_up|letter,action,evidence}` + `drop[]` + `revisit[]`；每个优先级最多一条。
5. 代码管投递约束：清醒时段 `[proactive] waking_hours`（urgent 不受限）、每天上限 `max_per_day`、`useful_until` 过期。
6. 投递回合：以隐藏的 `[后台更新]` 消息进主聊天，块集 `proactive_delivery`（读 PROACTIVE_PREFERENCES.md）。主 agent 核对后用自己的口吻发（可附一键选项），或调 `pam.nothing_to_do` 写原因；不发时这轮的隐藏输入和工具往来移出上下文。结果记 `proactive_log`。
- Heartbeat（E1）：每 30 分钟读 HEARTBEAT.md 清单，worker 做轻量检查，有发现写 `proactive_items` 并立刻跑一次主动推送；清单为空直接结束。

### 6.12 presentation

依据 `[agent]`F。实现 `core/src/pam/presentations.py`。
- 卡片创建器工具（`pam.create_options`、`artifact.create`、`artifact.create_letter`、`idea.present`、`widget.create_list`、`widget.create_link`）写 `presentations` 表，返回 embed token `[[widget:<id>]]`；模型把 token 写进回复。
- 回复完成时代码按 token 把卡片挂到宿主消息，逐个发 `delta.presentation{host_message_id, presentation_id, kind, data, inline}`；option 卡漏写 token 也兜底挂上。
- 已做 kind：`idea`、`option`（inline）、`file`、`letter`（简报）、`generic_list`、`external_link`。字段按 F3 取证。CLI 渲染成文本卡片，`pam options pick <id> <n>` 选项即发消息。
- `create_options`：2–4 个选项，拒绝“不用/算了”类选项（F3）。

### 6.13 子 agent

依据 `[agent]`C3。实现 `core/src/pam/subagents.py`。
- 最多两层：root(0) → coordinator(1) → worker(2)；`subagent.spawn` 只下发给 depth≤1 的会话，代码再拦一次。
- 每个子 agent 一个 `subagent` 会话、一个后台任务，块集 `subagent`，模型角色 `subagent`（effort medium）。
- 结果以隐藏 `[后台更新]` handoff 消息回流父会话；父 agent 不轮询：它的回复结束而子 agent 还在跑时，loop 等它们结束，再把结果放进上下文续一步。父会话当时不在跑就直接写入父会话。
- `/subagents`、`pam subagents` 显示状态、深度、是否已交回。
- 未做：一层继承父 transcript、持久子会话、subagent_monitor 旁路。

### 6.14 模型分工

写在 `config.toml`，实测见 `core/SMOKE.md`。
- `[[providers]]` 列表：每个 provider 有 `name`、`base_url`、`token_file`（空 = 不带鉴权）、`models`（`"*"` = 任意）；按模型名选 provider，按列表顺序尝试。默认顺序：`heyi-qwen-tunnel`（Mac 上经 SSH 隧道 `127.0.0.1:18792/v1` 直连 heyi 的 `127.0.0.1:18099/v1`）→ `model-relay`（`127.0.0.1:18790/v1`，带 token）。
- `[models]` 按角色配：chat、subagent、tasks、goals、compaction、flush、各管线 `*_writer` / `*_judge`、heartbeat，默认全部 `qwen3.8-flash-next-gyro-gyro-s`（heyi 本地部署的 Qwen3.8-Flash，Strata，n_ctx 262144，text+image）；`fallback = ["claude-opus-5.5"]`（relay 实测带工具约 3 s）。
- `[model_options."<模型名>"]` 并进请求体；Qwen 必须 `chat_template_kwargs = {enable_thinking = false}`，否则 content 可能为 null、文本落在 reasoning_content、JSON 被挤爆。
- 故障切换：provider 连不上（ConnectError）不重试，冷却 60 s；relay 回 502 `Connection refused`（上游隧道没起）时这个模型在该 provider 上冷却 60 s，直接走 fallback。
- judge 是独立调用、独立提示，目前与 writer 同模型。

### 6.15 网关（`pam serve`）

契约：`proto/CONTRACT.md`。实现 `core/src/pam/gateway.py`（aiohttp 3.13.2，HTTP + WebSocket 一个依赖）、`rpc.py`（方法表）、`auth.py`（口令与令牌）。
- 监听：`--host` 可重复，只接受具体 IP（127.0.0.1、tailnet 地址），`0.0.0.0` / `::` 拒绝；端口 18810（18800 被本机其他服务占用）。同进程跑调度器。
- 登录：`pam owner set-passphrase` 设口令（scrypt 加盐存 kv，改口令作废全部旧令牌）；`/v1/auth/login` 发 access（12 小时）+ refresh（90 天，用一次就轮换）；令牌库里只存 sha256。
- WS：第一帧 hello（带 access_token），回 `hello_ok{core_id, seq}`；`last_seq>0` 补推之后的事件（最多 `replay_max` 条），`last_seq=0` 只推新事件。事件唯一来源是 events 表，按 seq 拉取；进程内 bus 只做唤醒，另 1 s 兜底轮询，所以 CLI 等其他进程写的事件也会推到端上。
- 请求：`req` 帧各自起任务处理，`chat.stream` / `ideas.execute` / `tasks.run` 先回 id，内容走事件；时间字段一律 epoch 毫秒。
- 节点：`node.register` 把命令登记进 `nodes` 表并把这条连接挂成该节点的通道；agent 的 `device.invoke` 发 `invoke` 帧，等 `client.invoke.result`，超时按命令的 `timeout_ms`（默认 10 s）；连接断开即离线。节点调用只在 `pam serve` 进程里能用（连接在这个进程里）。
- `bot_message`：定时任务结果和主动推送进主聊天时发，带 job_id / run_id / message_id，方便端上“查看运行记录”定位到消息。
- `hello_ok` 带 `role` 和 `epoch`。epoch 在数据库新建时生成，存在 kv `core.epoch`；数据重建后 epoch 会变，seq 也可能回退，这时 hello_ok 带 `reset:true`、不补推，客户端全量重拉。
- `chat.option.select`：选中状态存在 `presentations.state`，发 `delta.presentation{update:true}`，选项文字当一条用户消息发进会话。`chat.history` 每条回复带本轮的 `tools` 和 `presentations`（含 state），刷新后卡片和选中状态都还在。
- `GET /` 提供 web 静态目录（`--web-dir`，默认仓库 `web/dist`，SPA 回退 index.html；不存在返回占位页）；`GET /v1/browser/vnc` 先返回占位，云端浏览器由另一个任务接。

### 6.16 主动产出的交付（一次交付 / 自动转目标）

原则：Puse 主动做的事不等用户点确认。一份能交的直接交；持续或多任务的自动转成目标、拆子任务，过程写在目标的讨论线程（旁聊），进展在目标页。端上没有「继续做」「转成任务」按钮，只有纠偏反馈。实现 `core/src/pam/proactive_deliver.py`（决策与推进）+ `proactive_work.py`（执行器，make 步多交 `next_steps[{title, ask}]` / `goal_title`）+ `proactive_cards.py`（结果卡）。

判定（工作单 make 完、落盘前，按序）：
- R1 `next_steps` 为空 → 一次交付。R2 工作单是推测的（`low_commitment` / 触发材料只有 hypothesis）→ 一次交付，不替用户开目标。R3 `auto_goal=false` 或还在跑的计划 ≥ `auto_goal_max_active`（3）→ 一次交付，剩余步写进摘要。
- R4 `next_steps ≥ 1` → 转目标，总步数封顶 `goal_max_steps`（8）。R5 工作单本来就挂着用户的目标 → 子目标挂到那个目标下。R6 否则新建目标 `source=assistant_tracking`，标题用 `goal_title`。R7 计划里某一步的 make 又交 `next_steps` → 追加（这就是「持续性」）。
- 计划步骤的工作单只跑计划这一个触发源（`fp=plan:<id>:<i>`），材料 = 前面各步的产物；每步做完写一条助理消息（带 file 卡）进目标线程、子目标 completed、momentum「已完成 n/m 步」。第一步仍以主聊天结果卡交付并带 `plan` 摘要；中间步 `channel=goal` 不出主聊天卡（status `filed`）；做完最后一步线程写「到这里做完了」。某步失败 / 跳过：子目标 retired，目标写「没做：<标题>」，继续下一步。
- 反馈：卡上只有 打开 / 不相关 / 别再做这类（/ 撤销）。不相关、别再做这类同时停掉所属计划（剩余步 stopped、子目标 retired、目标线程与进展各写一条）；撤销不重启计划。用户想改方向就在目标线程里说，走普通旁聊。
- 数据：`proactive_plans(plan_id, goal_id, session_id, origin_work_id, steps JSON, status∈running|done|stopped)`；RPC `proactive.plan.get{goal_id}`，事件 `proactive.plan.updated`；契约见 `proto/CONTRACT.md`「主动产出结果卡与自动推进」。参数在 `policies/proactive_work.toml`（`auto_goal`、`auto_goal_max_active`、`goal_max_steps`、`auto_goal_source`）。
- 不做：`work.continue`（旁聊里续做的独立 RPC）、`proactive.work.act{continue}`。

## 7 端与节点

### 7.1 macOS App（R6、R18）

- 结构：SwiftUI 原生壳 + WKWebView。React 前端负责聊天、动态、点子、目标（含定时任务）、产物五个顶层入口和设置。原生层负责连接、Keychain、节点能力、通知和本地核的启停。照搬 Muse：二进制链接 SwiftUI 和 WebKit，前端是内嵌的 React bundle。
- 节点登记：`node.register{node_id, display_name, platform:"macos", commands_v2}`，再调 `client.register_capabilities` 上报 device_commands 和 supported_presentations。
- 本机命令：`computer.control`（键鼠）、`screen.snap`、`system.run`、文件读写删、本地连接器读取。每类命令三档权限：每次询问 / 总是允许 / 总是拒绝，默认总是允许（本机能力不在应用内另要授权；系统授权由 macOS 弹，缺了提示去系统设置开）；文件的每种操作单独审批 `[机制]§3.2`。对外发消息、付款类动作的执行前确认走 Core 审批卡，不受这三档影响。
- 所需系统权限：辅助功能、屏幕录制、通讯录、日历、提醒事项、自动化。entitlements 照 Muse 的列表申请。
- 本地核：App 内置 Agent Core 的启停。云端两台都连不上时自动拉起本地核并切过去（§5）。本地核作为 launchd 用户级服务运行，不设 Background（relay REL-03），App 退出后它也跟着停。
- 签名：用固定证书签名，避免自更新后系统权限反复失效（yoli-studio 台账 :84）。
- 通知：UNUserNotificationCenter。

### 7.2 Android App（R6、R18）

- 结构：Kotlin + Compose 原生实现。WebView 只用于聊天里的富组件、文件预览和画面流（noVNC）。
- 节点登记：只用 `client.register_capabilities`，照搬 Muse Android：命令格式 `{description, required, optional, permission_required, timeout_ms, supports_background_execution}`。
- 命令：照搬 42 条 device_commands `[安卓]§1`，外加 12 个数据源和 `ui.navigate.*`。读类默认放行，写类默认询问；timeout 有审批或系统权限的 120 s，其余 10 s。
- 手机浏览器执行端：`browser.*`。
- 推送与后台：见 §10。
- 离线：本地加密缓存会话，无网时可看历史。

### 7.3 ESP32 语音设备（R22，本期只设计）

- 作为 platform=esp32 的节点接入，用设备令牌（§9），只允许语音和设备命令。
- 协议：复用 gugugaga 的 v2 二进制 WS 协议（`echodesk-source/backend/app/ws/protocol.py`、固件 `echo_proto.{h,c}`）。帧为 `type(1B) | len(2B 大端) | payload`，类型 AUDIO 0x01、STATE 0x02、AUDIO_CANCEL 0x04、AUDIO_OPUS 0x05、PING 0x10、PONG 0x11。Agent Core 侧加一个适配器，把 v2 帧转成 `voice.dictation` 和 TTS 回放，不改固件协议。
- 已知问题：payload 上限常量 64 KiB 超出 uint16 的 65535，恰好 64 KiB 会编码失败。适配器按 65535 截断分帧。
- 本期只产出适配器接口和 mock 测试，不做真机联调。

## 8 语音（R17，本期只设计）

- 听写：端上采 24 kHz PCM，经 Noise 流发 `voice.dictation`（照搬 `POST /api/voice/dictation?sample_rate_hz=`），Agent Core 转给 heyi/daheng 上的 firered-asr，识别出的文本回流。Android 照搬 Muse 的多引擎设计，另保留系统端侧识别（`SpeechRecognizer`）作为一个引擎。
- 语音通话：照搬 Muse 的两档管线。
  - `cascade`：ASR → LLM → TTS。
  - 实时端到端：本期没有自托管实时模型，只留接口。
  - 媒体走 WebRTC。
- TTS：`voice.catalog` 列出音色，用 qwen3-tts 合成，流式回传。
- 本期：接口与 mock 跑通，不部署模型，不调用 GPU。

## 9 账号体系

> **已过时，现行以 `docs/design/identity-system.md` 为准**（逐条核对见 `docs/design/identity-conflicts.md`，基线 `60ee2b673`）。本节是 Muse 照搬阶段的设计稿，保留作历史；以下几处与实现不同：
>
> | 本节原写法 | 现状 |
> |---|---|
> | 口令哈希 argon2id（§9.2） | scrypt（`core/src/pam/auth.py:86-87`） |
> | 访问令牌 Ed25519 签名、1 小时、三个核心共用签名密钥（§9.3、§9.4） | 随机串 `pat_…`、库里只存 sha256、**12 小时**；没有签名密钥；主备复制库，Mac 本地核另用 `pct_` Core 身份（`auth.py:255-263`、`config.py:250-251`、`hybrid/identity.py:57-83`） |
> | `pam init` / `pam join`（§9.5） | `pam init` 存在，但只打印数据目录、配置、工作区和主会话，不创建 owner（`cli.py:126-130`）；`pam join` 没有；首个主人在 Core 第一次需要时自动生成，装机用 `pam owner set-passphrase` / `set-claim`、`pam pair`（`cli.py:621-673`） |
> | `auth.logout`、`auth.change_passphrase`、`core.roster`（§9.5、§9.6） | 没有 `auth.logout`；改口令是 `auth.passphrase.set`；名册随登录 / 加入链接下发（`passphrase.py:33-55`、`auth.py:265-293`） |
> | `devices.remove` 后访问令牌到期（≤1 小时）才断开（§9.5） | 立刻吊销全部令牌，已连接的在 60 秒复查内断开，设备进「已移除」可 `rejoin`（`auth.py:435-450`、`gateway.py:420-432`） |
> | `pam owner reset-passphrase`（§9.5「找回口令」） | 没有这个命令；服务器终端用 `pam owner set-passphrase`（不验旧口令，吊销全部令牌）（`cli.py:621-640`） |
> | 「首次登录只有口令」（§9.5） | 另有加入链接、claim、已登录设备确认、本机 / 无主人免口令，共五种拿令牌办法（`identity-system.md` §3） |
>
> 「单用户、不做注册 / 邀请 / 多租户」（§9.1）仍然成立。

### 9.1 目标与边界

- 单用户：只有一个 owner。不做注册、邀请、多租户、团队、计费。
- 流程照搬 Muse：同账号登录即绑定同一 agent，不扫码；令牌分层（账号凭据 → 刷新令牌 → 访问令牌）；401 静默重换；登出时撤销本地连接器授权；设备列表可移除设备。证据：`muse-macos-逆向-登录配对通信.md` §1–2、`muse-android-逆向-节点配对通信.md` §2。
- 对 Muse 的三处简化（因单用户、自托管）：

| Muse | 本项目 | 原因 |
|---|---|---|
| Meta Account：邮箱/手机号 + OTP/密码/passkey + 2FA，外加年龄、waitlist、地区、ToS 准入 | owner 口令登录，无准入流程（现状：口令可留空，见上方横幅） | 只有一个用户，没有外部用户要验证 |
| 账号服务（auth.meta.com）与 VM 分属两套后端 | 账号模块内置在 Agent Core | 不再单独部署账号服务，少一个故障点 |
| 客户端用 SEV-SNP 远程证明确认连上的是真 VM | 客户端用登录时下发的核心公钥名册校验服务端 | heyi/daheng 没有 SEV-SNP；名册钉扎能达到"只连自己的核心"的目的 |

### 9.2 实体

| 实体 | 字段 | 说明 |
|---|---|---|
| owner | `owner_id`、`display_name`、`passphrase_hash`（argon2id）、`created_at` | 全库只能有一行；Agent Core 初始化时创建 |
| node | `node_id`、`display_name`、`platform`（macos / android / esp32）、`registered_at`、`last_seen_at`、`revoked_at` | 一台设备一行 |
| refresh_token | `token_id`、`node_id`、`hash`、`issued_at`、`expires_at`、`rotated_from`、`revoked_at` | 只存哈希 |
| core | `core_id`（heyi / daheng / mac-local）、`endpoint`、`noise_pubkey`、`priority` | 核心名册，按 priority 选连 |

### 9.3 密钥

| 密钥 | 位置 | 用途 |
|---|---|---|
| 令牌签名密钥（Ed25519） | 三个核心各持一份同一密钥，经主备同步通道分发 | 签发与校验访问令牌；三个核心互认，切换时不重新登录 |
| 核心 Noise 静态密钥（X25519） | 每个核心各自生成，私钥不出本机 | Noise_XX 握手中证明核心身份；公钥进核心名册 |
| 客户端 Noise 密钥 | 每次握手现生成，不保存 | 照搬 Muse |

### 9.4 令牌

| 令牌 | 形态 | 有效期 | 存储 |
|---|---|---|---|
| 刷新令牌 | 不透明随机串，服务端存哈希；每次使用即轮换 | 90 天 | macOS Keychain；Android KeyStore 加密的 SharedPreferences |
| 访问令牌 | Ed25519 签名，载荷 `{owner_id, node_id, scope, exp, jti}` | 1 小时 | 只在内存 |
| 设备令牌（ESP32） | 同访问令牌，`scope=device`，只允许语音与设备命令 | 30 天，由 Mac/Android 端代签 | ESP32 flash |

### 9.5 流程

**初始化（一次）**
1. 在 heyi 上运行 `pam init`：创建 owner（输入口令）、生成令牌签名密钥和 heyi 的 Noise 密钥，写入核心名册。
2. 在 daheng、Mac 上运行 `pam join <主核地址>`：生成各自的 Noise 密钥，向主核登记进名册，并取得令牌签名密钥。之后三个核心的名册一致。
3. 再运行 `pam init` 时，若已存在 owner，直接拒绝。

**首次登录（新设备）**
1. App 输入主核地址（Tailscale 内网地址）和 owner 口令。
2. 首次连接没有名册，按 Tailscale 内网首次信任（TOFU）接受核心公钥。只有你 tailnet 里的设备能连到核心。
3. 握手后调用 `auth.login{passphrase, node_id, platform, display_name}`。这是唯一不需要访问令牌的方法。
4. 核心校验口令，登记 node，返回 `{refresh_token, access_token, roster}`。客户端保存刷新令牌，钉扎名册中全部核心的公钥。
5. 客户端用访问令牌发 `client.register_capabilities`（Android 照 Muse）或 `node.register`（macOS），进入正常使用。

**日常连接**
1. 按名册 priority 依次尝试 heyi → daheng → mac-local。
2. Noise_XX 握手：校验核心静态公钥在名册内；msg3 携带访问令牌。
3. 核心校验签名、`exp`，以及该 node 没有被吊销。

**令牌刷新**
- 访问令牌到期或收到 401：用刷新令牌调 `auth.refresh{refresh_token, node_id}`，换回新的刷新令牌和访问令牌，旧刷新令牌作废。照搬 Muse 的静默重换。
- 刷新令牌也失效：回到登录页。

**主备切换与本地模式**
- 三个核心持同一签名密钥，所以连到任何一个都认同一个访问令牌，切换时不需要重新登录。
- 刷新令牌、node、吊销记录都在核心数据库里，随主备同步通道复制（同步机制在"主备与本地模式"章节设计）。
- 本地核处于离线状态时：访问令牌照常校验；刷新请求先在本地核处理，云端恢复后合并回云端。

**设备管理**
- `devices.list`：返回 node 列表，分"本设备 / 其他设备"。
- `devices.remove{node_id}`：写入 `revoked_at`，吊销该设备的全部刷新令牌，推送 `identity.updated`。被移除的设备在访问令牌到期（≤ 1 小时）后断开。
- 登出：客户端调 `auth.logout`，吊销本设备的刷新令牌，撤销本地连接器授权，通知同设备的其他窗口一起登出（照搬 Muse）。

**ESP32 绑定**
- ESP32 没有输入界面。在 Mac 或 Android App 里点"添加设备"，App 调用 `devices.issue_device_token{display_name}`，通过 BLE 或局域网配网把设备令牌写进 ESP32。照搬 Muse Android 的 `devices.pairing`（外设配网）思路。

**找回口令**
- 在 heyi 上用 SSH 运行 `pam owner reset-passphrase`。重置后吊销全部刷新令牌，所有设备都要重新登录。

### 9.6 接口

| 方法 | 需要访问令牌 | 说明 |
|---|---|---|
| `auth.login` | 否 | 口令登录，登记 node |
| `auth.refresh` | 否（用刷新令牌） | 轮换令牌 |
| `auth.logout` | 是 | 吊销本设备 |
| `auth.change_passphrase` | 是 | 修改口令，吊销其他设备 |
| `devices.list` / `devices.remove` | 是 | 设备管理 |
| `devices.issue_device_token` | 是 | 给 ESP32 签发设备令牌 |
| `core.roster` | 是 | 取最新核心名册 |

第三方连接器的凭据由 authd 管理，与 owner 登录无关，在"连接器"章节设计。

## 10 Android 推送与后台

### 10.1 Muse 怎么做（证据 `muse-android-逆向-节点配对通信.md` §3.4–3.5）

- 推送走双通道：FCM，加上 FBNS（`com.facebook.rti.fbns`，Meta 自建的 MQTT 长连接推送，不依赖 Google 服务）。网关 WebSocket 不常驻，推送到达后才预连接（`HatchGatewayPreconnect`）。
- 推送类型 `hatch_notif_type` 有四种：`hatch_bot_message`（agent 消息）、`hatch_node_wakeup`（唤醒节点，连上网关执行命令）、`hatch_node_vm_locked`、`aura_command_execution`（后台任务）。
- 推送里带 `vm_id`、`device_id`、`target_uid`，三者不匹配就丢弃。
- 通知内动作：直接回复（拉起前台服务 → 重连 → 发送）、审批。
- 后台：`NodeCommandService` 前台服务执行服务端发起的命令，被系统拦截时降级到 WorkManager，重投的命令会去重；`HatchForegroundService` 在用户同意后让长任务在后台继续；`HatchBootReceiver` 开机自启；WorkManager 负责通知、网络状态的主动同步。

### 10.2 本项目

手机没有 Google Play 服务，所以去掉 FCM，只照搬 FBNS 这一路：

| Muse | 本项目 |
|---|---|
| FBNS（Meta 的 MQTT 推送服务） | Agent Core 自带推送通道：Android 端维持一条轻量长连接 `push.subscribe`，走同一套 Noise 加密，按 NDJSON 事件流下发 |
| 推送到达后预连接网关 | 收到 `node_wakeup` 或用户打开 App 时，才建立完整的 RPC 连接 |
| 四种 payload | 照搬：`bot_message`、`node_wakeup`、`core_locked`（暂不用）、`command_execution` |
| `vm_id`/`device_id` 校验 | 校验 `core_id`、`node_id`，不匹配就丢弃 |
| 通知内直接回复、审批 | 照搬 |
| NodeCommandService + WorkManager 降级 + 开机自启 | 照搬；推送长连接也由这个前台服务承载，常驻一条前台通知 |
| 保活：应用层 30 s、网络层 15 s，退避 1→30 s，最多 10 次 | 照搬；超过 10 次后进入 60 s 慢速探测（照搬 macOS 的 `HOST_PAUSED_PROBE_MS`） |

国产 ROM 会杀后台进程。首次启动时引导你把 App 加入电池优化白名单，并允许自启动，否则长连接会被系统断开。

## 11 复盘落地（详见 `retro.md`）

| 旧坑 | 出处 | 本项目做法 | 章节 |
|---|---|---|---|
| 网关绑 0.0.0.0 且无鉴权，设备身份可冒充 | gugugaga GOVERNANCE_REVIEW:28 | 只听 tailnet；Noise 握手 + 访问令牌 + 名册钉扎 | §4.1、§9 |
| 模型调用散在三条路径，3 套 ASR/TTS 并存 | gugugaga :31-32 | 只有 Agent Core 调模型；节点不持 key；一轮只有一份转写 | §3.2、§8 |
| asyncio send 无超时死锁；取消落在写与 commit 之间锁死 SQLite；`wait_for` 吞取消 | gugugaga BUG-033/034/043 | 所有 send 带超时；写操作走带回滚的统一写作用域；兜底等待用 `asyncio.wait` | §3 |
| 两节点 HA 无仲裁，分区时双活 | gugugaga ha.py:360-397 | Mac 当见证者 | §5.2 |
| 软件里包软件（嵌 Orca、独立 helper App） | yoli-studio 台账 :60/:94/:107 | macOS 端自写 SwiftUI App，一个进程一个 TCC 身份 | §7.1 |
| fork 补丁漂移、源码不入库 | yoli-studio `ac51419`、`989faf5` | 单仓库，全部代码入库，不 fork | A1 |
| relay 被复制后分叉 | yoli-studio RELAY_400_FIX.md | 只调现网 relay，不复制 | §5.5 |
| 自更新重签导致授权反复失效 | yoli-studio 台账 :84 | 固定证书签名 | §7.1 |
| 两端同时续接同一会话起两个执行进程 | yoli-studio 台账 :19 | 会话只由 Agent Core 持有，端只附着 | §3 |
| 代码三份副本 | echo / echodesk-coreshell / gugugaga echodesk-source | 新仓库按函数摘取旧代码，不复制目录 | A1 |
| 设备身份随重启变化 | echo BUG-014 | node_id 持久化；凭据存 Keychain / KeyStore | §9 |
| 整包缓冲导致流式超时；`/health` 被当成模型可用；LaunchAgent 设为 Background 拿不到 CPU | relay REL-06/04/03 | 增量流式；真实短问答探活；Mac 本地核的 launchd 不设 Background | §5.5、§7.1 |

## 12 部署与网络

- 进程：每台核心机器上 Agent Core 跑成一个 systemd 服务（heyi、daheng）或 launchd 用户服务（Mac）。model-relay 在 heyi 和 Mac 各跑一份。
- 网络：只监听 tailnet 地址，不开公网端口。不使用 Docker 网络。如果后续要用容器，按全局规则先做只读检查，不得触及 `172.21.0.0/16`。
- GPU：本期 Agent Core 只用 CPU；不在 heyi/daheng 上占 GPU。语音模型上线时按 GPU 调度流程申请租约。
- 部署脚本：`scripts/deploy.sh <core>`，可重复运行；`scripts/ha/` 负责主备探活。

## 13 我替你做的选择（可以推翻）

1. 登录只用口令，不用 passkey 或 OTP（§9）。
2. 令牌时效：刷新令牌 90 天、用一次就轮换。访问令牌原定 1 小时；v0 网关先用 12 小时（`[gateway] access_ttl_s`），因为客户端还没接 refresh；移除设备要等访问令牌过期（§9、§6.15）。
3. 首次连接按 Tailscale 内网首次信任，之后钉住核心名册（§9）。
4. 本地核只接管对话和本机执行，不跑定时任务、Feed、Ideas，避免云端恢复后出现重复（§5.1）。
5. 本地模式期间对记忆文件的修改，先追加到 MEMORY.md 末尾的一节，由第二天凌晨的记忆整理并入正文（§5.4）。
6. Ideas 每 30 分钟生成一次。依据是第三方实测；Muse 前端没有频率证据（§3.4）。
7. （已作废，2026-10-27 用户定“额外审批全部去掉”）原先选的“人工确认覆盖对话、定时任务和 Space”撤掉；现在只有对外发送和付款审批，所有来源一样（§6.5）。
8. 云端邮箱和日历用 IMAP/SMTP 和 CalDAV。Muse 用的是 Pipedream 代理和 OAuth，我们不依赖第三方代理（§6.8）。
9. 记忆检索用 SQLite FTS5 全文检索，不做向量检索（§6.6）。
10. 访问令牌放进 Noise msg3，不像 Muse 那样放进 URL（§4.1）。
11. 主备加 Mac 当见证者，避免两节点分区时双活（§5.2）。

## 14 已确认

2. 顶层五个入口：聊天、动态、点子、目标、产物。产物只放构件；定时任务在主聊天里创建、结果发进主聊天，在目标页的追踪里查看具体任务。2026-10-27 用户定（R16、R18）。

1. Mac 关机或休眠时，云端 Agent Core 只用 heyi relay 上的公网直连源（智谱、百炼、minimax 等）；Mac 在线时优先用 Mac relay 的主力模型。2026-10-27 用户确认接受（§5.5）。

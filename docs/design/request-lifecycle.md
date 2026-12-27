# 一次请求的全生命周期：入口、状态机、token 来源与问题清单

> **历史分析（2026-11-15，已归档语义）**：本文是对当时基线（`85e115e3b` / 0.3.9.73）的只读分析，行号与问题清单不代表现状；现行架构与决定边界见 [DECISIONS_AND_BOUNDARIES.md](DECISIONS_AND_BOUNDARIES.md) 与 [ARCHITECTURE_FEATURE_LEDGER.md](../../ARCHITECTURE_FEATURE_LEDGER.md)。

> 文中引用的行号是 2026-11-15 前后的基线（0.3.9.3-next）的；之后文件已搬动：`task_gate.py` 的内容现在是 `core/src/pam/jobs/admission.py`，`builtin_tools.py` / `setup_tools.py` / `hooks.py` 等已拆进 `core/src/pam/tools/<业务>/`。行号对不上时按函数名找。

> 性质：只读分析（不改产品代码）。基线：`发布分支`（worktree HEAD `85e115e3b`），线上 备用服务器 为 0.3.9.73（`135ad8561`）。
> 分析日：2026-11-15。线上数据只读取自 备用服务器 的 `pam.db`（`mode=ro`）与计数查询，**不含聊天内容、不含任何凭证值**，只有次数、类型和 token 量级。
> 证据约定：`文件:行号` 是本 worktree 里亲自打开核过的位置；标「静态推断」的是读代码得出、没有复现；标「线上」的是 备用服务器 只读查询结果。
> 复验命令见 §7。

## 0. 读法

- 先看 §5「问题清单」，再看 §6「没做完的」。§1–§4 是支撑它们的地图。
- 档位有两套数法：代码里 0 起（`USER=0, DELEGATED=1, SCHEDULED=2, EVENT=3, GOAL=4, IDLE=5`，`core/src/pam/jobs/origins.py:15`），设计文字里 1 起（「第 3 档」= 代码里的 `SCHEDULED=2`，别名 `PROACTIVE = SCHEDULED`，`origins.py:23`）。用户 11-13 要的「系统发起的都在第 3 档以下」落在代码里就是 `PROACTIVE=SCHEDULED=2`，所以下表系统发起的最高档写 `2`。
- 结论先行：**本轮没有发现 P0/P1**。最重的是 6 个 P2：用量漏记且三本账不对账（R-01/R-02）、定时任务审批超时无补救（R-03）、定时任务整件重跑（R-04）、主动触发等算力无 TTL（R-05），以及客户端有一类入口不带去重编号（R-06）。

## 1. 发起面（Initiation surface）

所有「让模型跑一次」的请求最终都汇到 `Agent.run_turn`（`core/src/pam/turn/agent.py:1836`）或直接调 `LLMClient.chat`（后台管线步骤）。下表按「谁发起」分。`origin` 是服务端依来源设定的，**客户端不能通过 `chat.stream` 自报 origin**（`rpc.py` 的 `_take` 固定走 `chat`；`origin` 只出现在 `meta` 里由 Core 写）。

### 1.1 用户当面发起（USER 档 0）

| # | 入口 | 代码位置 | 身份/鉴权 | origin | 档 |
|---|---|---|---|---|---|
| U1 | Web / Android / Mac / Windows / iPhone 发消息、附件、引用、斜杠命令 | `rpc.py:345 chat_stream` → `rpc.py:437 _take` → `agent.py:1600 queue_input` | WS `/v1/ws`（明文，旧手机）或 Noise `/v1/noise`；owner 访问令牌 `pat_…`，Noise 另有设备静态密钥；`Rpc.call`（`rpc.py:309`）统一过模块闸门 | `chat` | 0 |
| U2 | 停止 | `rpc.py:568 chat_cancel` → `agent.py:1311 cancel` | 同上 | – | – |
| U3 | 重试 | `rpc.py:583 chat_retry` → `agent.py:1642 retry_input` | 同上；混合执行（hybrid）模式下 `chat.retry` 不支持 | `chat` | 0 |
| U4 | 排队里的编辑 / 立即发 / 删 / 暂扣 | `rpc.py:510-560 chat_queue_*`；`agent.py:1677-1760 queue_*`、`hold_queue 1754` | 同上 | `chat` | 0 |
| U5 | 选项卡点选 | `rpc.py:601 chat_option_select` | 同上 | `chat` | 0 |
| U6 | 旁聊（`side:true`）、群聊会话 | `rpc.py:345` 内建旁聊；`groups/__init__.py`（@ 路由、扇出、hop 上限）；`comm.py:267` | 同上 | 旁聊 `chat`；群里转给别的 Bot 的是 `comm` | 旁聊 0；`comm` 2 |
| U7 | 语音 | `voice/service.py:151` | 设备令牌 | `voice` | 0 |
| U8 | Android 通知里直接回复、快速对话悬浮窗、iPhone 快捷指令「问 Familiar」「记一下」、iPhone 分享扩展 | `NotificationActions.kt:55`、`QuickChatActivity.kt:258`、`ios/FamiliarKit/.../AskFamiliar.swift:17`、`ShareItem.swift:48` | 同 U1 的 RPC | `chat` | 0 |
| U9 | 动态（feed）线程里发话；灵感里点；上传；产物 | `feed.py:841`、`inspiration.py:747` | 同上 | `feed` / `inspiration` / `upload` / `artifact` | 0 |
| U10 | CLI | `cli.py:148/284/500`；`/v1/local/cli`（`gateway.py:829`） | 本机 CLI 令牌 | `chat` | 0 |

Mac / Windows 客户端：Mac 原生壳里能确认的只有 `chat.cancel`（`macos/Sources/PamMac/OperateBanner.swift:55`）；其余发送路径复用 Web 的 RPC 封装（`web/src/lib/chat.ts:218 send`），Windows 同理，**未逐行核**（静态推断）。

### 1.2 交办（交办档）及它的后续

| # | 入口 | 代码位置 | 说明 | origin | 档 |
|---|---|---|---|---|---|
| D1 | 手机任务 / 浏览器任务 / 子任务 / 后台命令做完后的那一轮：交办的**最后一步**（「交回」），不是另一件交办 | `agent.py:1492` | 档位 = 派出时那一轮的档（`origins.handoff_tier` `origins.py:51`）：用户或交办派的 → 交办档；系统链路派的 → 到点档 | `handoff` | 交办档 或 到点档 |
| D2 | 清单续跑 | `agent.py:1582` | 他说的事还没做完 | `todo` | 交办档 |
| D3 | 工作流做完交回；点子「就这么办」 | `workflows/__init__.py:827`、`ideas.py:1000` | – | `workflow_done` / `idea` | 交办档 |
| D4 | 子 agent | `subagents.py:315/349/354` | 跟随发起它那一轮，不高于交办档（`model_gate.py:80`） | `subagent` | 交办档及更后 |
| D6 | 点「好，去办」（卡片的做，起点）；开了 `jobs.delegated.root` 才登记成交办根 job | `proactive_exits.py::_run_do` | 执行方式不变（主聊天里做）；档位 = 交办档（来源 `card_confirm`，`origins.TIER`） | `chat`（`tier=` 交办档） | 交办档 |
| D5 | 重启后自动接着做 | `agent.py:1263`（`run_restart_resume`） | 原 origin `chat`，隐藏输入 | `chat`（hidden） | 0 |

### 1.3 系统发起（SCHEDULED 2 及以下，**没人在场**）

| # | 入口 | 代码位置 | 说明 | origin | 档 |
|---|---|---|---|---|---|
| S1 | 定时任务 | `tasks.py:898/989` | 用户自己建的定时任务照常出审批卡（DEC-10，`origins.attended_job`），其余不出卡 | `schedule` | 2 |
| S2 | 目标（goal loop）一圈 | `loops.py:1044/1056` | `background=True`→`GOAL(4)`，`"low"`→`IDLE(5)`（`model_gate.py:76-79`） | 同圈 origin | 4 / 5 |
| S3 | 主动判断 + 主动投递 + 主动工作单 | `proactive.py:1599`、`proactive_work.py:733`、`proactive_exits.py:590` | `TIER` 表里仍是 `BACKGROUND(5)`，**链路调用处显式传 `tier=PROACTIVE`（2）**，所以靠调用处自觉（`origins.py:20-23`） | `proactive` / `proactive_work` | 2（显式） |
| S4 | 事件钩子 | `tools/hooks/__init__.py` | 默认关；线上无 hooks 数据 | `hook` | 2 |
| S5 | 工作流步骤 | `workflows/__init__.py`（步骤用 `role` 直调 LLM，会话 id 形如 `wf:…`） | 线上约 77% 的 `usage` 行（约 2.98 万行）的会话 id 形如 `wf:…`，来自这里 | `workflow` | 2 |
| S6 | Bot / 群 / 跨会话消息 | `bots/__init__.py`、`groups/__init__.py`、`comm.py` | 线上这几张表都是空的（未启用） | `comm` | 2 |
| S7 | IM 巡查 | `im_patrol.py` | 往 `proactive_triggers` 加 `kind=event` | – | 经 S3 |

### 1.4 数据管线（不开 `run_turn`，直接 `LLMClient.chat`）

| # | 管线 | 入口 | 备注 |
|---|---|---|---|
| P1 | 读图 | `POST /v1/ingest/image`（`gateway.py:711`，要 bearer；后台总暂停时拒收） | 设备把缩过的 JPEG 放进原始仓 |
| P2 | 录音 / 视频转文字 | `POST /v1/ingest/media`（`gateway.py:746`） | 闲时转写 |
| P3 | 本机 agent 会话结束 hook | `POST /v1/ingest/agent_hook`（`gateway.py:706` → `agent_ingest/__init__.py:222`） | 不走 bearer，但有四层防护：非公网、对端回环、拒带转发头、`X-Familiar-Hook-Token` 常量时间比较（`hmac.compare_digest`） |
| P4 | 记忆写手 / 判断员 / 画像 / 关系页 | `usage.role` = `memory_writer` / `memory_judge` / `proactive_writer`… | 线上 14 天 21,239 次 `memory_writer` 调用，是最大的单类消耗 |
| P5 | 手机上的外部来源事件（通知、微信/飞书等 App 的通知文本） | `sources.publish` → `event.in` → `proactive_triggers` | **仓库没有飞书/微信机器人入口**：决策记录写明「渠道只用自己的 App，不接飞书/微信」（[DECISIONS_AND_BOUNDARIES.md](DECISIONS_AND_BOUNDARIES.md)「继承的仍有效基线与红线」），IM 内容只以「手机通知观察」的形式进来 |

### 1.5 把算力借出去 / 借进来

| # | 入口 | 代码位置 | 鉴权 |
|---|---|---|---|
| F1 | 朋友的请求经中继到分享方 | `compute_share/forward.py:168 handle` | 中继校验会话 token（`pst_<host>_<64hex>`，只存 sha256）；分享方再按 `share_id` + `member_id` 查 `store.check` |
| F2 | 接收方对外发 | `share_receive.py`（`llm.py:1086` 带 `pam_tier`） | 接收方设备 Ed25519 签名头 `familiar-share-v1\n方法\n路径\nts\nnonce\nsha256(body)` |
| F3 | 手机任务里让模型经 Core 代调 | `llm_proxy.py:102`（`llm.proxy` RPC） | 一次性 `run_token`，TTL 35 分钟，最多 240 次调用 |

**没有**对外的 OpenAI 兼容入口：Core 里没有 `/v1/chat/completions` 的服务端路由；这串字只出现在出站调用、中继 worker 和 ops 代理脚本里（`rg -n "chat/completions" core/src relay ops`）。

### 1.6 去重键与重复请求

- 去重键是端上传的 `client_message_id`，格式 `[A-Za-z0-9_.:-]{8,128}`，Core 直接拿它当 `message_id`；查重是 `has_input()` → `messages` 表（`agent.py:1662`）。
- Web（`web/src/lib/chat.ts:29`）和 Android 主聊天（`ChatViewModel.kt:832`）发送都带；**Android 通知回复、快速对话、iPhone「问 Familiar」不带**（见 R-06）。iPhone 分享扩展带（`share_<id>`）。
- 线上（查询时点）：用户消息 1,089 条，`cm_` 前缀（端上编号）仅 9 条，最早出现在 11-12；其余里含系统隐藏输入（schedule / proactive / handoff 等），所以不能读成「多数真人消息无编号」，只能说明带编号的客户端版本上线很晚、占比很小。

## 2. 生命周期（按请求类）

### 2.1 通用主干

```mermaid
flowchart TD
  A[端上发送 chat.stream] --> B{同一 cmid 已收?}
  B -- 是 --> B1[直接回 ack,不重复入库]
  B -- 否 --> C[校验:freeze/60000字/凭证遮蔽/会话归属]
  C --> D[queue_input:写 messages + hybrid_inputs=pending]
  D --> E{本会话有回合在跑 或 被 hold_queue 暂扣?}
  E -- 是 --> E1[排队,发 queue 事件,端上显示在队列区]
  E1 --> E2[回合结束 kick → _take_input 取下一条]
  E -- 否 --> F[kick → _run_input]
  E2 --> F
  F --> G[run_turn:freeze.wait → 凭证遮蔽 → hybrid.begin_turn → venue.decide]
  G --> H[_running 登记,起 _loop 与 _watch_stop]
  H --> I[_loop: 组 prompt → 算力选择 → 模型门 → 流式 → 工具]
  I --> J{结束状态}
  J -- done --> K[落库,emit message_done / turn_done]
  J -- cancelled/error/interrupted --> L[_close_partial 半截入库 meta.partial,turn_done 带状态]
  K --> M[finally:hybrid_inputs=delivered,取队列下一条]
  L --> M
```

要点（每条都有出处）：

- `hybrid_inputs`：`pending → running → delivered`。`_run_input` 的 `finally` **无论成功、失败还是被取消**都把这条标 `delivered`（`agent.py:1825-1826`）——即「这条已处理过」，不会重复跑；代价是失败的这条不会自动再来，要用户点重试。
- 暂扣：`hold_queue(sid, True)` 是**内存集合**（`agent.py:1754`），清空对话（`chat_clear.py`）期间用它挡住取下一条；Core 重启时丢失，但重启本来就会重新判队列，无害。
- `run_turn` 前半段（`agent.py:1850-1921`）：`freeze.wait()` → 凭证遮蔽 → `hybrid.begin_turn` → `venue.decide`（现查设备 / 云浏览器事实，不判去哪做；最多等手机 App 列表 2.5 秒 + 唤醒电脑节点），这段时间 `_running[sid]` 还没登记（`agent.py:1939`）。此时按停止：`cancel()` 找不到在跑的任务，走 else 分支只写 kv `stop:<sid>`（`agent.py:1322-1323`），进入 `_loop` 后 `_watch_stop` 每 0.5 秒轮询 kv 取消（`agent.py:2184-2191`）。**所以不会丢回合状态，只是延迟最多几秒**（见 §5 末「核查后不成立」）。

### 2.2 用户消息：停止、清空、重试、重启

```mermaid
stateDiagram-v2
  [*] --> pending: queue_input
  pending --> running: _take_input(无回合/未暂扣)
  pending --> deleted: chat.queue.remove / chat.clear
  running --> delivered: _run_input finally(任何结局)
  running --> interrupted: 重启 recover_turns(turn_done interrupted + kv resume/sid)
  interrupted --> delivered: resume_after_restart(auto 计划 pending→delivered 再 run_restart_resume)
  interrupted --> [*]: late/unsure 计划 只告知用户,不自动重做(RESUME_WITHIN_S=2h)
  delivered --> [*]
```

| 转移 | 触发 | 持久化 | 重启 / 断线 / 多端 | 用户看到 |
|---|---|---|---|---|
| 入队 | `chat.stream` | `messages` + `hybrid_inputs(pending)` | 重启后仍在；`resume_after_restart`（`agent.py:1216`）里 `running` 且会话在 `_restart` 集合的置 `delivered`，否则回 `pending`；多端由 `event` 推 `queue` 帧同步 | 消息在队列区，回合结束后挪进聊天 |
| 停止 | `chat.cancel` | 在跑：`_stopping[sid]`；不在跑：kv `stop:<sid>` | 重启不丢（kv）；`run_turn` 开头清旧标记（`agent.py:1862`） | 半截回复保留，带 `partial` 与状态 |
| 清空 | `chat_clear.clear()` | 割线写进 `sessions.context.clear`（`{id,at,t,by,prev?,todos?}`）；撤销窗口 `undo_s=600` | 先停在跑的回合（最多等 10 秒）再暂扣队列 | 清空后新消息不带旧上下文；10 分钟内可撤销 |
| 重试 | `chat.retry` | 复用 `hybrid_inputs` | 混合执行下不支持 | 重新排一轮 |
| 重启 | 进程拉起 | `recover_turns`（`agent.py:1074`）发 `turn_done{interrupted}`，写 kv `resume:<sid>` | `_resume_plan` 分 auto / late / unsure | 「被打断，已接着做 / 要不要接着做」 |

### 2.3 算力选择与模型门（所有 LLM 调用共用）

```mermaid
flowchart LR
  R[调用 LLMClient.chat role/origin] --> C[candidates:cfg.chain_for role]
  C --> BG{后台调用?}
  BG -- 是 --> F[bg_filter = background.filter_chain:去掉付费 off/cap、共享余量只剩给对话的]
  BG -- 否 --> G
  F --> G[model_gate.acquire:按 tier 排队,Lane 槽位]
  G --> H{候选种类}
  H -- own 自己的机器/自己填的源 --> O[直连上游]
  H -- share 朋友分享 --> S[签名请求→中继→分享方 forward.handle]
  H -- paid 自己填的付费 key --> P[先过 _hold_paid:未经确认不顶上]
  H -- platform 平台组 --> PL[config.toml providers]
  O --> U[流式]
  S --> U
  P --> U
  PL --> U
  U --> W{上游失败?}
  W -- 可续写:已出文字 --> J[sofar + cutoff.Joiner 续写,重发 prompt]
  W -- 其他 --> X[退避/冷却/下一个候选/step_down 减槽位]
```

规则摘要（出处）：

- 候选链：`Config.chain_for(role)`（`config.py:452`）按用户来源顺序展开，`platform` 是 `config.toml` 那一组，排哪就在哪兜底；平台组被关掉时**一条平台 provider 也不给**（`config.py:484`）。
- 种类：`own / share / paid`（`compute_kind.py`）。后台链：own → share → paid；有共享就不顶到付费；闲时档（IDLE）不使用朋友算力（`IDLE_NO_SHARE`）。
- 付费闸：主力不可用时，排在后面的付费 key **不自动顶上，问用户一次**（`models.paid_fallback`，`model_sources.py` 头注释）；后台被拦且用户没选过时，在主聊天提示一次。
- 后台付费开关与上限：`background.py:343 _stop_why`：`bg_paid.held()` 返回 `off` / `cap`；共享行 `left <= runs.share_reserve_tokens（20000）` 时「余量留给对话」。上限只数 `kind=paid` 且 `|bg` 的 token，与 `loop.cloud_daily_tokens` 共用。
- 模型门：每个后端一个 `Lane`；容量来源 `capacity_source` 手设 → GPU/引擎估计 → 种类默认（own 2、paid 8、share 1）；`total_max=24`；`max_redo=3`；被撤下（preempt）只发生在**还没输出任何文字**的调用上（`preemptible=lambda: not streamed["any"]`），所以有副作用的工具不会因撤下重做被重复执行；`age_promote_s=120` 防饿死；`Lane.step_down` 出错 / 变慢时减半，平静 10 分钟后加 1。
- 友机请求：分享方 `forward.handle`（`compute_share/forward.py:168`）先查开关、模型、席位、并发（`_wait_slot` 最多排 60 秒），再按「估算输入 ×1.1 + max_tokens」预留额度，剩余不够直接 429。
- 接收方冷却（`share_receive.py cool_seconds`）：每日额度用完 → 冷却到次日 00:00（UTC+8）；总量用完 → 3600 秒；失效 → 365 天；忙 5 秒；分享方限流 30 秒；离线 / 错误 / 超时 / 中继不可用 60 秒。**朋友额度用完时不自动换成付费**（`COMPUTE_WAIT`）。

### 2.4 工具调用、审批、交回

```mermaid
sequenceDiagram
  participant M as 模型
  participant A as Agent._loop
  participant S as sentinel(审批)
  participant U as 用户端
  participant P as 手机/浏览器/子任务
  M->>A: tool_call
  A->>A: 超时=tool.timeout_s or cfg.tool_timeout_s(180),超时 cancel handler
  A->>S: gate(origin, 工具)
  alt 没人在场(S1–S4)且无长期授权
    S-->>A: 不出卡,做到差一步交回
  else 要审批
    S->>U: 卡(timeout_s=600;付款 payment_timeout_s=600)
    U-->>S: 批/拒(decide 是原子写事务,重复点击回 NotPending)
    S-->>A: ALLOW/DENY
  end
  A->>P: 派出(phone.use / browser / subagent / exec bg)
  P-->>A: 立即返回 run id(派出去就结束)
  P-->>A: 做完后 handoff 一轮(origin=handoff,档 1 或 2)
  A->>U: 推送 delta.* / presentation / 通知
```

- 审批超时：`timeout_s=600`（`prompts/policies/approvals.toml`）；启动时 `expire_stale()` 把所有 pending 标 `timed_out`；等待中被取消 → `void(…,"stopped")`。一次批准只属于那一个请求：参数变了就是新请求，要重新批准；没有同对话免卡窗口，也没有「允许一次」连带的本轮临时授权。
- 外部内容：工具结果走 `wrap_external`（随机 id 包裹）与 `external_label`；`outside_seen` 之后要出卡；`bg_guard`、`lan_guard` 限制没人在场时对局域网 / 外部的动作；`credentials.redact` 把用户贴的口令、验证码在入库与给模型前遮掉。
- 长进程：`procs.py` 起后台命令用 `start_new_session` 并 `kill_tree`，有 `BG_MAX_S`、孤儿回收、并发上限 8。
- 手机任务重启找回：`phone_runs.params` 持久化；手机首次连上用 `phone.task.status` 对账，原 `run_token` 接回，其余记 `interrupted` 并告知一次（`docs/design/phone-tasks.md` §重启找回）。

### 2.5 定时任务、目标、主动链路

```mermaid
stateDiagram-v2
  [*] --> scheduled: tasks.next_run_at 到点
  scheduled --> running: attempt=1
  running --> succeeded
  running --> timeout: run_timeout_s=1800
  running --> failed
  running --> cancelled: 用户停/总暂停/Core 关停
  timeout --> retry: tasks.max_retries=2,退避 60s×2^n(没派过手机才重试)
  failed --> retry
  retry --> running: trigger=retry,整件重跑
  cancelled --> scheduled: 关停取消 → 按原时间留着,下次启动补跑
  retry --> paused: 连续失败 ≥3 自动暂停(auto_pause_after_failures)
```

主动链路（`proactive_triggers.py`）：

```mermaid
stateDiagram-v2
  [*] --> new: 事件/材料/动态进来
  new --> new: 判断时算力暂不可用(COMPUTE_WAIT) 只写原因等算力 不加失败次数
  new --> queued: 去抖后入队
  queued --> running: 判断/工作单开跑
  running --> done
  running --> quiet: 判断不必打扰 或失败满 max_attempts=3
  running --> failed: 工作单失败(状态从 proactive_work 拷贝,不带原因)
  running --> new: _recover_stale(running 超 30 分钟,最多 work_max_attempts=3 次)
```

线上 14 天：`proactive_triggers` 共 1,536 条：quiet 1,440（94%）、done 93、failed 4、new 0。

## 3. Token（一）：模型算力

### 3.1 来源与选择

| 来源 | 谁出 token | 选择 / 开关 | 失败 / 降级 | 记账位置 |
|---|---|---|---|---|
| 平台组（`config.toml` providers） | 部署方 | `Config.sources` 里放 `platform` 的位置 | 候选链下一个；被用户移出则一条也不给 | `usage`（`record_usage`）+ kv `usage.sources` |
| 用户自己填的源（`src:<id>`，own / paid） | 用户自己 | 设置›模型；`kind_of` 判 own / paid | paid 需确认才顶上；后台另受 `models.bg_paid` 开关与每日上限 | 同上；paid 另算 `bg_tokens` |
| 本机局域网模型 | 本机 | 视为 own | – | 同上 |
| 朋友分享（`type=share`） | 分享方 | 口令在中继兑换；`share_receive.py` | 额度用完冷却；分享方不在线换下一条；被踢 / 撤销 / 过期记 `state` | 接收方：`usage.sources`（kind=share）；**分享方：`share_usage`**；中继：Durable Object 自己的用量 |
| 官方免费算力 | 官方 | `config.toml [free_compute]`，默认关 | 与口令同一条路 | 同朋友分享 |
| 手机任务经 Core 代调 | 发起会话 | `llm.proxy` + `run_token` | TTL 35 分钟 / 240 次 | 记到发起会话 `usage` |

### 3.2 分享方限额（`compute_share/store.py`、`forward.py`）

- 限额字段：`daily_tokens / total_tokens / expires_at / max_members / concurrency`；模式 quota / seat / unlimited；`v<=0` 被拒（「0 不再等于无限」）；`MAX_MEMBERS=10`；口令只存 sha256，80 位 Crockford（`codes.py`）。
- 预留与结算：请求前预留「估算输入×1.1 + max_tokens」；结束按上游回的 `usage` 结算；开始后被取消按估算收；有输出的出错也按估算收；`clean_body` 限 1 MB，图片只认 `data:` URL。
- 中继侧另有自己的 `account()`：优先 `usage.total_tokens`，没有就按字节数 ÷3 估算（`relay/share/worker.js`）。**两边估算算法不同**（见 R-02）。

### 3.3 记账：谁记、记哪里、记多少

| 账本 | 位置 | 键 | 内容 | 什么时候写 | 保留 |
|---|---|---|---|---|---|
| A. `usage` 表 | `app.py:335 record_usage` | `session_id, role, model, ts` | prompt / completion | **只在回合拿到 `res.usage` 时**（`agent.py:994`、`agent.py:2505`）；没有来源 / origin / kind 列 | 不清理（线上 38,757 行） |
| B. kv `usage.sources:<日期>` | `bg_paid.py record`（`app.py:191 llm.on_source_usage`） | `"<来源 id>\|bg\|fg"` | kind / model / prompt / completion / calls / preempted | `llm.py:776-784` 成功；`llm.py:763-765` 被取消（**按估算的输入记，输出为 0**） | 35 天 |
| C. `share_usage` | 分享方 `compute_share/store.py` | `member_id, day`（UTC+8） | prompt / completion / cached / requests | 分享方 `forward` 结算时 | 无清理逻辑 |
| D. 中继 Durable Object | `relay/share/worker.js account()` | 会话 / 成员 | 额度计数 | 每次转发 | DO 存储 |

- **被撤下（preempt）与取消**：`llm.py:763` 在 `CancelledError` 里按「发出的消息 + 工具定义」估算输入记一笔、输出 0；用户按停止也走这里（按「用户停」和「被撤下」分不出）。
- **断流 / 续写**：流中途 `LLMError` 或传输错误，已消耗的上游 token 一笔都不记；续写（`sofar`）重发整个 prompt，只有最终成功的那一次入账。
- **重做（redo）**：被撤下再重做只在首字前发生，副作用工具不重跑；但每次重做都会让上游再算一遍输入，本地只留估算的一笔。

### 3.4 线上用量（只读，计数 / 量级，14 天）

| role | 调用次数 | prompt 总量 | completion 总量 |
|---|---|---|---|
| `tasks` | 3,912 | 121.4M | 3.77M |
| `chat` | 2,266 | 93.5M | 0.49M |
| `memory_writer` | 21,239 | 93.3M | 9.3M |
| `subagent` | 2,745 | 61.4M | 0.48M |
| `proactive_writer` | 2,029 | 27.7M | – |
| `heartbeat` | 1,536 | 21.7M | – |
| `memory_judge` | 2,267 | 11.2M | 1.85M |

- 单一模型；零 token 行 0（拿不到 usage 的流不写行）。
- 按会话类型：约 77%（约 2.98 万行）的 `session_id` 形如 `wf:…`，在 `sessions` 里没有对应行（工作流）；`task` 4,044、`side` 2,089、`main` 1,611、`workflow` 782、`subagent` 443。
- 按天：11-10 1,958；11-11 4,676；11-12 15,501；11-13 11,206；11-14 3,647；11-15（当天未完）1,473。
- kv `usage.sources`（11-12 起才有，kind 全是 `own`）：后台 28,336 次 / 263M prompt / 15.5M completion / 被撤下 210；前台 2,175 次 / 33.8M / 4.5M / 被撤下 87。
- 三本账对不上的实证：11-13 `usage.sources` 共 18,124 次，`usage` 表 11,206 次；差额与 `share_usage` 当天 6,383 次请求（34.5M prompt / 3.56M completion）量级吻合——朋友代跑的调用在 B 里（算后台 own）、**不在 A 里**。
- 分享：`share_shares` 19 条（quota/direct 1、quota/public 5 活 9 撤、unlimited/public 3 活 1 撤）；`share_members` 17（3 被踢）；`share_usage` 11-10..11-15 合计 prompt 38.3M、completion 3.7M、cached 5.4M、请求 6,899 次。
- 目标一圈：`goal_loop_runs` succeeded 567（51.6M token）、partial 183（61.1M）、cancelled 36（2.4M）、failed 7（0.85M）、quiet 66（0.87M）。**partial 的 token 比 succeeded 还多**。
- 回合结局（`turn_done`，14 天，按 origin / status）：chat done 363 / cancelled 28 / error 7；schedule done 140 / cancelled 119 / interrupted 16 / error 6 / max_steps 5；proactive done 53 / nothing_to_do 42；handoff done 33 / nothing_to_do 10 / error 1；proactive_work done 9 / cancelled 9 / interrupted 1；subagent done 19 / cancelled 3。
- 其他表：`task_runs` 3,924 行（succeeded 3,731、cancelled 69、failed 48、timeout 65）；`workflow_runs` 6,948（failed 237）；`phone_runs` 81；`bg_procs` 12；`approvals` 38。

### 3.5 上限与提醒

| 上限 | 位置 | 触发后用户看到 |
|---|---|---|
| 后台付费 key 每日上限 | `bg_paid.held()` = `cap` → `bg_paid_cap` | 后台候选里去掉付费；主聊天提示一次 |
| 后台是否用付费 key | `models.bg_paid` | `bg_paid_off` |
| 朋友额度用完 | `cool_seconds` | 说明「朋友今天的额度用完」，到次日 00:00 前不换付费 |
| 共享余量留给对话 | `runs.share_reserve_tokens=20000` | 后台不用，前台照用 |
| 单次请求体 | 朋友 1 MB（`clean_body`）；本地聊天正文 60,000 字 | `share_too_large` / `text_too_long` |

## 4. Token（二）：凭证

| 凭证 | 生成 | 存放 | 传输 | 有效期 | 吊销 / 轮换 | 泄露影响 |
|---|---|---|---|---|---|---|
| owner 口令 | 用户设置，≥8 位 | `scrypt(n=2^14)` 哈希在 kv（`auth.py`） | 登录 HTTP / RPC | 长期 | 重设 | 全部权限 |
| access 令牌 `pat_…` | 登录 / 刷新发 | `auth_tokens` 只存 sha256 | WS / HTTP bearer | 12 小时（`config.py:250`） | `revoked` 标记；刷新时轮换 | 一台设备的全部权限 |
| refresh 令牌 `prt_…` | 登录发 | 同上 | 刷新接口 | 90 天（`config.py:251`） | 刷新即轮换 | 同上，可续期 |
| 加入链接 `ppt_…`（配对） | `auth.py` | kv JSON，一次性（读取与删除在同一写事务） | 链接 | 30 分钟（上限也是 30 分钟）；最多 5 个待用 | 用掉即删 | 新增一台设备 |
| 访问码（新设备请求） | `access.py` 6 位数字 | 内存 | 屏幕显示 | 5 分钟；确认要从 3 个候选里选对 | 超时 / 5 次失败锁（`FAIL_LOCKS (300,1800)`，**内存、按来源**） | 加设备 |
| 分享口令 `FAMILIAR-…` | `codes.py`，80 位 | 分享方只存 sha256 | 中继兑换 | 可设过期；可撤销 | 撤销 / 踢人 | 白用分享方额度 |
| 中继会话 token `pst_<host>_<64hex>` | 中继兑换后发 | 接收方封存；中继存 sha256 | 中继 | 随分享 | 同上 | 同上 |
| 设备签名 Ed25519 | 接收方首次生成 | `<data_dir>/keys/share_ed25519.key`（0600） | 签名头（带 ts + nonce，中继去重 SKEW=300 秒） | 长期 | 换文件 | 冒充接收方设备 |
| Noise 静态密钥 | `keys.py` | `noise.key`（0600） | – | 长期 | 换文件 | 冒充本机 |
| 用户自填的模型 key | 用户 | ChaCha20-Poly1305 封在 kv；封存密钥 `<data_dir>/secrets/models.seal`（0600）；**运行时解出的明文 `model-<id>.key`（0600）与封存密钥同目录** | 出站 | 用户定 | 删除来源 | 该 key 的额度 |
| 手机任务 `run_token` | `llm_proxy.grant`，`secrets.token_urlsafe(18)` | 内存 `GRANTS`；**同时写 `phone_runs.token`（明文）**，任务结束置空（线上 81 行里 80 行已空，仅 1 条 interrupted 留着） | 手机节点 → `llm.proxy` | 35 分钟、240 次 | `revoke` / 任务结束 | 在窗口内用别人的模型额度 |
| hybrid 令牌 | `hybrid/identity.py` | `hybrid_tokens` 只存 sha256 | – | 24 小时 | – | 混合执行（默认关） |
| agent hook 令牌 | `agent_ingest` | kv `TOKEN_KEY`（明文）；注入本机 agent 配置 | 本机回环 + 自定头 | 长期 | 重生成 | 本机进程往里灌「材料」触发判断 |
| OTA / 中继凭证 | `` 脚本 | `secrets/`、`*.token`、`*.env`（`.gitignore` 已列） | – | – | – | 本报告未展开（见 §6） |

- 日志 / 导出遮蔽：`safety.Redactor` 按 `token_file` 登记 key 的精确值，日志、记忆、导出里出现就遮；`credentials.redact` 在入库前遮用户贴的口令与验证码；错误串进 `turn_done` 前用 `mask_text`（`agent.py` 回合收尾处）。
- 线上：`auth_tokens` 1,330 行（access 有效 4、已过期未吊销 178、已吊销 483；refresh 有效 10、已吊销 655）；`devices` 30 行（26 已移除）；`grants`（长期授权）5 行。

## 5. 问题清单

严重度：P0 数据 / 钱 / 安全直接受损；P1 常见路径上的功能错；P2 条件下用户可感知、有补救；P3 隐患 / 卫生。
**本轮没有 P0 / P1。**

### R-01　P2　用量只在成功时记，流中断 / 续写 / 取消的上游消耗不入账
- 触发：流式半路上游报错、传输断开、模型门撤下、用户停止、续写重发。
- 证据：`llm.py:776-784` 只在成功路径调 `on_usage` / `_usage`；`llm.py:763-765` 只在 `CancelledError` 里记估算输入、输出 0；`agent.py:2505` `if res.usage:` 才写 `usage` 表。线上 14 天 chat 回合 cancelled 28、error 7；`usage.sources` 里被撤下 297 次（只有估算输入）。
- 影响：付费后台上限（`bg_paid.held`）依据的是这份记录，被低估时上限可被越过（量级受单次调用大小限制）；对账与「谁花了多少」都偏低。
- 最小修复：在 `llm.chat` 的 `finally` 里记账：拿不到 `usage` 就按「输入估算 + 已收字符 ÷3」记，并打 `partial=true`；取消区分 `user_stop` / `preempt`。

### R-02　P2　三本账基准不同、互相不对账，`usage` 表没有来源维度
- 证据：见 §3.3、§3.4。`usage` 表列只有 `id, session_id, role, model, prompt_tokens, completion_tokens, ts`；朋友代跑的调用（`role="share"`）进了 kv `usage.sources`（算后台 own）却没进 `usage`；中继按字节÷3 估算（`relay/share/worker.js`），分享方用 `estimate()`；约 77% 的 `usage` 行指向不存在的 `wf:` 会话；`share_usage`、`phone_runs`、`auth_tokens` 都没有清理逻辑（`retention.py` 只管 `events`、tmp、日志）。
- 影响：回答不了「某个 origin / 某个来源花了多少」；分享方、接收方、中继三方对额度的认知可能不一致（静态推断，未复现）；把朋友代跑算进「后台 own」会污染后台占比。
- 最小修复：`usage` 加 `origin`、`source`、`kind` 三列；每天一个对账任务把三本账汇总写 kv 并在差异超阈值时记一条日志；朋友代跑单独标 `kind=share_served`。
- 状态（claude/share-risk-unify）：分享方、兑换方、中继三本账已加对账：以分享方为准，中继按分享方的数校正并回 `usage.diff`；兑换方对账改比本设备那一份。见 `share-risk-unify.md`。

### R-03　P2　定时任务的审批超时后没有补救
- 触发：定时任务（含用户自建、出卡的）需要审批，用户 10 分钟内没点。
- 证据：`timeout_s=600`（`prompts/policies/approvals.toml`）；线上 `approvals` 38 条：批准 23（5 条是自动）、拒绝 6、超时 9；schedule 的 7 条里 4 条在约 600 秒后超时；chat 的 `device.invoke` 也超时 4 条（约 600 秒 / 48 秒）。启动时 `expire_stale()` 把所有待批一律标超时。
- 影响：任务这一轮因此「做不下去」，用户事后只能手动重跑；重启也会让待批的卡全部作废。
- 最小修复：对「用户自建定时任务」把超时变成「待你批准」状态保留到用户下次打开，并发一条通知；`expire_stale` 不按时间作废这些卡（没有年龄上限，只有数量上限 `approvals.toml [later] max_total`，超出的作废最早的）。

### R-04　P2　定时任务失败 / 超时后整件重跑，只有手机路径有防重
- 触发：定时任务 `failed` / `timeout`，且这次没派过手机任务。
- 证据：`tasks.py:1160-1176`（`bad = status in ("failed","timeout")`，`phoned` 才不重试；其余最多重试 `max_retries=2`，退避 60 秒×2ⁿ）；线上 `task_runs`：retry 触发 67 次——succeeded 26、timeout 18、failed 17、cancelled 6；第 2 次尝试 timeout 11/45，第 3 次 7/22。
- 影响：超时（`run_timeout_s=1800`）多半是确定性的（同一件事、同样慢），重试再烧最多 30 分钟 + 一轮 token；有长期授权（R3-21）的对外动作不会再出卡，重跑可能重复执行（静态推断，线上无直接复现）。
- 最小修复：timeout 不自动重试（或重试时把「上次已做到哪」写进 prompt）；对外动作带 `run_id` 派生的幂等键。

### R-05　P2　主动触发「等算力」没有 TTL，失败触发丢原因
- 证据：`proactive_triggers.py:40 COMPUTE_WAIT` 含 `connect / timeout / network / upstream / rate` 等通用错误，命中时只写「等算力：…」、**不加 attempts**（`proactive_triggers.py:1207`）；`new` 状态没有年龄上限。线上 failed 4 条 `reason=NULL`、attempts=0、已 54–112 小时（状态从失败的 `proactive_work` 拷贝时没带原因）。
- 影响：模型长期不可用时触发无限堆在 `new`；失败的触发在排障时看不到原因。
- 最小修复：`new` 超过 24–48 小时转 `quiet` 并写原因；拷贝状态时带上 `work.error`。

### R-06　P2　Android 通知回复 / 快速对话 / iPhone「问 Familiar」不带 `client_message_id`
- 证据：`NotificationActions.kt:48-55`（参数只有 `text`、`reply_to`）、`QuickChatActivity.kt:253-258`、`AskFamiliar.swift:17`（`sendParams` 只有 `text` 与 `client_tz`）；对比 `ChatViewModel.kt:832` 与 `web/src/lib/chat.ts:218` 都带。通知回复在 10 秒超时后会进入 `findSent`（`NotificationActions.kt:62-70`）按**文字**到 `chat.history` 最近 10 条里找，找不到（`f.isEmpty()`）就当没发出去。
- 影响：回执丢失时有两种错误——Core 已收下却重发一条（重复一轮），或找不到却误报「没发出去」。线上 `cm_` 只有 9 条（见 §1.6，占比不能直接换算成各客户端的份额）。
- 最小修复：这三处发送前生成 `cm_…`，重发沿用；`findSent` 改为按编号找。

### R-07　P3　朋友自报的 `pam_tier` 分享方不设上限
- 证据：`compute_share/forward.py:177` 直接 `tier_of(body["pam_tier"])`；中继只做白名单过滤（`relay/share/worker.js:521`：`user / delegated / scheduled / background`）；设计明说「和分享方自己的同档平等、先来先到」（`model_gate.py:13`）。
- 影响：改过的客户端可以把后台活标成 `user`，与分享方自己的当面对话平起平坐；受每席位并发（seat 模式 1 个）、`cap` 与 `host_cap` 限制，所以只是争抢，不是越权。
- 最小修复：分享方把朋友来的档位钳到不高于 `DELEGATED`（或按成员配一个上限）。
- 状态（claude/share-risk-unify）：发布线已钳到最高第 3 档（`share_max_tier`），本次补了边界测试，协议不变。

### R-08　P3　兑换与登录限流的状态在内存，且有全局熔断
- 证据：`relay/share/worker.js:20-21`（同 IP / 同设备 10 分钟 10 次失败；**全局每分钟 600 次失败所有兑换停 1 分钟**），计数在 Durable Object 内存里，实例回收即清零，设备 id 可以自己随便生（80 位口令本身暴力破解不可行）；`access.py` 的 `_fails` / `_asks` 也在内存，按 `gateway.client_source`（一般是对端 IP）计，经 Cloudflare / 中继进来时是否每个客户端分得开**未核**。
- 影响：攻击者造 600 次失败就能让所有人的口令兑换停 1 分钟（DoS，不泄密）；重启清零锁。
- 最小修复：全局熔断改为只对产生失败的来源加码；锁状态落盘。
- 状态（claude/share-risk-unify）：分享中继的全局熔断已去掉，改为按来源（IP / 设备）限流、反复被限的来源逐次加码、状态落 DO storage；`access.py` 的登录限速不在此次范围。

### R-09　P3　`phone_runs.token`（run_token）明文落库，中断的那条不清
- 证据：`db.py:372` 列 `token TEXT`；任务结束会置空（线上 81 行：finished 71 行全空，interrupted 10 行里 9 行空），**只有 1 条 interrupted 留着 24 字符的 token**。有效期本来只有 35 分钟，`GRANTS` 在内存、只对仍在跑的任务 `restore`，实际可利用窗口很小。同类卫生问题：模型 key 的封存密钥与解出的明文文件同在 `secrets/`，静态加密只是形式。
- 影响：低。拿到库文件的人多半拿到的是失效 token；风险在「明文入库」这个模式，不在当前数据。
- 最小修复：中断路径也置 `token=NULL`；`data_controls` 导出时排除 `phone_runs.token`。
- 状态（claude/backlog-M-08）：导出时已排除；中断那条的凭证在发起 3 小时（晚接回的窗口，`phone_tasks.TOKEN_KEEP_S` = `phone_use.MAX_RUN_S`）后由 `phone_tasks.prune` 置空，窗口内晚连回来的手机照常接回。

### R-10　P3　上下文超限没有压缩重试
- 证据：`context_fit.fit` 按字符数估算，工具结果 `clip_middle(content, 10000, 2000)`；`model_errors.classify` 没有「超出上下文长度」一类，400 归 `bad_request`；`llm.py:1096` 对 413 记 `request_size_line`。线上 14 天没有这类错误（说明目前没触发）。
- 影响：长会话遇到小窗口模型时直接失败。
- 最小修复：分类里加 `context_length`，命中后强制压缩再试一次。
- 状态（核对 claude/backlog-M-15）：**集成线上已经有了**，不需要再做。`2f4f6f944`（T-250「按来源裁上下文」）加了 `model_errors.classify` 的 `context` 一类（400 / 413 / 422 加各家超长说法）和 `llm.py` 的重试：命中后记下这个模型大约能读多少（这次的六成），用 `context_fit.fit_request` 删掉较早的对话在同一条路上再试一次，还放不下才报「context」那条说明；用例 `test_source_errors.py` 的 `test_context_too_long_trims_per_source`、`test_context_error_kind_and_message`、`test_context_limit_from_test_result`。上面「证据」写的是这之前的状态。

### R-11　P3　`_legacy_office` 被取消时 `soffice` 进程不清
- 证据：`builtin_tools.py:167-169` 只在 `TimeoutError` 分支 `proc.kill()`，`CancelledError`（用户停止、回合被撤）不会走到。全仓 `create_subprocess_*` 17 处 / 13 个文件，只有 `procs.py` 明确有进程树清理与孤儿回收，其余**未逐个审**。
- 最小修复：包一层 `try/finally: proc.kill()`。
- 审计结果（claude/backlog-M-06，17 处逐个看了超时 / 取消 / 退出时进程清不清；`procs.py`、`bg_guard.py` 没动，等 `claude/runtime-env-p1`）：

| 位置 | 用途 | 缺口 | 处置 |
|---|---|---|---|
| `procs.py` | 用户 / 模型的后台命令 | 有整树清理与孤儿回收 | 不动 |
| `connectors.py` `run_program` | 连接器程序 | 超时、取消都整组结束并等退出 | 已齐 |
| `tools/file/local.py` `_legacy_office` | 旧版 Office 转换 | 取消、超时都 kill（M-01 已修）；超时没等退出 | 已齐 |
| `browser/selfcheck.py` `_version`、`browser/install.py` `_run` | 版本探测、装 Chromium | 超时 / 取消都 kill 并等退出 | 已齐 |
| `workflows/__init__.py` | 工作流子进程 | finally 里结束并等退出 | 已齐 |
| `search_providers/grok.py` | 搜索脚本 | 超时、取消都 kill，读管道的任务也取消；只杀脚本本身（不是整组） | 够用，不动 |
| `browser/xclip.py` | 剪贴板助手 | `close()` kill；Core 异常退出时管道关闭助手自己退 | 够用，不动 |
| `browser/runtime.py` `Display.start` | Xvfb / x11vnc / websockify | `start()` 中途失败（端口等不到）时已起的进程留到 Core 关停 | 已修：放进 `BrowserRuntime.start` 的清理 try |
| `browser/runtime.py` `_remote` | x11vnc 改参数 | 超时只抛错，进程不杀 | 已修：走 `subproc.run` |
| `tools/setup/__init__.py` `_sh` | 查日志、探测、装引擎的短命令 | 超时只 kill 不等；被取消时子进程留着 | 已修：走 `subproc.run` |
| `engines.py` `_script` | `detect_engines.sh` | 超时（25 秒）后脚本和它的子进程继续跑；被取消同 | 已修：走 `subproc.run` |
| `engines.py` `install_plan` | `install_engine.sh --plan` | 超时只 kill 本体；被取消留着；起不来直接抛 OSError | 已修：走 `subproc.run`，起不来回 `{"ok": False}` |
| `deps_status.py` `_run` | 后台补装依赖 | 没有时限；Core 停下（任务被取消）时装包进程留着 | 已修：走 `subproc.run`（时限不加，装包本来就久） |

  统一做法在新模块 `subproc.py`：`run(argv, timeout, stderr=…)` 以独立进程组起命令，超时 / 被取消 / 其他错都整组结束并等它退出再抛出。长驻进程不在其内。

### R-12　P3　去重只靠端上编号 + `messages` 表
- 证据：`agent.py:1662 has_input` 查 `messages`；没带编号的客户端无去重；删掉的消息其编号可被再次接收（静态推断）。
- 最小修复：与 R-06 一并；把已收编号在会话里保留一小段时间。

### R-13　P3　残留键与卫生
- 线上 kv 有 5 个 `stop:` 残留（下一次回合开头会清，`agent.py:1862`）、16 个 `resume:`；`auth_tokens` 1,330 行从不清理（`rg "DELETE FROM auth_tokens"` 无结果）；长期授权 `grants` 5 行。

### R-14　P3　长期授权 + 外部内容 = 提示注入的放大器
- 现有防线：`wrap_external` 随机 id 包裹、`outside_seen` 后要出卡、没人在场且无授权时不出卡也不做（做到差一步交回）、`confirm_first`、`bg_guard`、`lan_guard`。
- 缺口（静态推断）：有长期授权（R3-21）的动作在没人在场时不再审批；通知文本 / 网页 / OCR 里的指令若诱导模型调用这类动作，防线只剩 `wrap_external` 的提示。线上长期授权仅 5 条，影响面小。
- 最小修复：长期授权的对外动作在没人在场且上下文含外部内容时仍要出卡。

### 核查后不成立 / 已有防护（避免重复怀疑）
- 「停止与 `run_turn` 前半段竞态会丢回合状态」：不成立。`cancel()` 在 `_running` 未登记时写 kv 标记（`agent.py:1322-1323`），`_watch_stop` 0.5 秒轮询接上；只是最多延迟几秒（2.5 秒 App 列表等待 + 唤醒节点）。
- 「重启时排队消息丢失 / 重复」：未发现。`hybrid_inputs` 持久化，`resume_after_restart` 有 auto / late / unsure 计划，`delivered` 在 `finally` 里置位（线上 `hybrid_inputs` 13 条全部 `delivered`）。
- 「审批双击 / 重放」：`decide` 是原子写事务，`strict=True` 对已决定的回 `NotPending`。
- 「配对链接并发兑换」：一次性令牌读取与删除在同一写事务内。
- 「本机 agent hook 被远程利用」：四层防护（§1.4 P3），不成立。
- 「直接对外暴露 OpenAI 兼容入口」：没有。
- 「预占（preempt）重复执行副作用工具」：不成立，只撤还没出字的调用。

## 6. 没做完的（设计里说了、代码里没有 / 没验证）

| 项 | 依据 | 状态 |
|---|---|---|
| 桌面混合执行（`desk_hybrid`）真机启用 | [ARCHITECTURE_FEATURE_LEDGER.md](../../ARCHITECTURE_FEATURE_LEDGER.md)「单核与多端执行」/ [DECISIONS_AND_BOUNDARIES.md](DECISIONS_AND_BOUNDARIES.md) Q4：默认关隐藏，没装 Mac 本地 Core、没做合盖交接、公钥 pin 为空 | **最大的未完成项**：会话归属 / 租约 / 双写同步（`hybrid/sessions.py`、`remote.py`）只有单测，没有设备上的验证；本报告对 hybrid 双写与 `sync` 的竞态没有结论 |
| 手机任务：收到插话时打断当前模型调用 | `phone-tasks.md`「没做的」 | 没搬，插话在下一次调模型时带上 |
| 手机截图引擎 `ask_user` / `hand_to_user` | 同上 | 直接结束任务，没接 `phone.task.ask` |
| 手机并行真机验证 | 同上 | 未实测 |
| 用户自建定时任务里改 Mac 已有内容 | `background-auth.md` §5 | 现在是停下交回，没有出卡，待定 |
| 子任务 / 工作流的卡回到发起它的那段对话 | `background-auth.md` §5 | 交给 T-024 |
| 追踪开关（feed 混进追踪项） | `goals.md:106` | 未做 |
| 工作图（work-graph）真模型验证、Android 真机 | 台账 11-13 | 只过假模型 |
| 对外产品化方案（注册、官方云、每人每天 1B token） | 台账「对外产品化方案」 | 设计中，未开发 |
| 用量对账 / 按来源出账 | 本文 R-01、R-02 | 无设计文档 |
| 渠道（飞书 / 微信 Bot） | 台账「渠道只用自己的 App」 | 明确不做（消息频道代码已删，外部消息只走 MCP）；`bots/`、`groups/` 代码在，线上无数据 |
| OTA / 中继凭证、MCP / 连接器 OAuth 令牌 | 本轮时间盒内 | **未逐项审**，只列在 §4 |

## 7. 复验命令

线上只读查询（不输出聊天内容）：

```bash
ssh ai@<LAN_IP> 'python3 -' <<'EOF'
import sqlite3
c = sqlite3.connect('file:/home/ai/.pam/pam.db?mode=ro', uri=True)
q = lambda s, a=(): c.execute(s, a).fetchall()
# R-01/R-02：usage 表列、按 role 的 14 天分布
print([r[1] for r in q("pragma table_info(usage)")])
print(q("select role,count(*),sum(prompt_tokens),sum(completion_tokens) from usage where ts>strftime('%s','now','-14 days') group by 1 order by 3 desc limit 10"))
# R-02：指向不存在会话的 usage 行
print(q("select count(*) from usage u where not exists (select 1 from sessions s where s.session_id=u.session_id)"))
# R-03：审批超时分布
print(q("select status,count(*) from approvals group by 1"))
# R-04：重试结局
print(q("select trigger,status,count(*) from task_runs group by 1,2 order by 1,3 desc"))
# R-05：主动触发状态与失败触发的原因
print(q("select status,count(*) from proactive_triggers group by 1"))
print(q("select count(*) from proactive_triggers where status='failed' and reason is null"))
# R-06：用户消息编号前缀
print(q("select substr(message_id,1,3),count(*) from messages where role='user' group by 1"))
# R-09：run_token 明文落库
print(q("select count(*), sum(token is not null and token<>'') from phone_runs"))
# R-13：令牌表规模
print(q("select kind,revoked,count(*) from auth_tokens group by 1,2"))
EOF
```

代码侧：

```bash
cd /Users/yoligehude/Documents/pam-wt-reqlife/core/src/pam
rg -n "if res.usage" agent.py                                  # R-01
rg -n "preempted=|CancelledError" llm.py | head                # R-01
rg -n "COMPUTE_WAIT" proactive_triggers.py                     # R-05
rg -n "bad = status in" -B2 -A6 tasks.py                       # R-04
rg -n "pam_tier" compute_share/forward.py ../../../relay/share/worker.js   # R-07
rg -n "FAIL_MAX|GLOBAL_MAX" ../../../relay/share/worker.js     # R-08
rg -n "DELETE FROM auth_tokens" .                              # R-13（无输出即无清理）
rg -n "chat/completions" ../../../core/src ../../../relay ../../../ops    # §1.5：无入站路由
rg -n "client_message_id" ../../../android/app/src/main ../../../ios --glob '*.kt' --glob '*.swift'   # R-06
```

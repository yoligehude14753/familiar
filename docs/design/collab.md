# 协作类功能模块：跨会话通信、群聊、工作流

2026-10-30 定。这几个都是可选模块，按 `docs/design/modules.md`（claude/modules 分支，合入 main 后生效）登记在 `core/src/pam/modules/REGISTRY.toml`，**默认全部关闭**，在「设置 › 开发者选项 › 功能模块」随时打开或关闭。关掉不删数据，打开立刻恢复。

用户已定：
- 跨会话通信照 Claude Code 现有做法（列出会话 + 给会话发消息，消息作为一条带来源的用户轮次到达），做成模型工具。
- 群聊照 Grok Bot 多 Bot 群聊：先能建多个 Bot，再建群；群里每条消息可能由多个 Bot 处理。
- 工作流照 Claude 的脚本编排：agent 写一段编排脚本，按 pipeline / parallel 调多个子 agent，后台跑，有进度页，能存成命名工作流复用。
- 有前端的部分都做成模块，可以随时关闭或合并。

## 0. 模块划分与依赖

| 模块 id | 名字 | 依赖 | 默认 | 拥有的 RPC 前缀 | 拥有的模型工具 | 作业 kind | 客户端入口 |
|---|---|---|---|---|---|---|---|
| `session_comm` | 跨会话通信 | — | 关 | `comm.` | `comm.` | — | 卡 `comm_message`（来源条），会话行「关联会话」 |
| `bots` | 多 Bot | — | 关 | `bots.` | — | — | 抽屉 `bots`，设置行 `bots` |
| `groups` | 群聊 | `bots`、`session_comm` | 关 | `groups.` | `groups.` | — | 抽屉 `groups`，路由 `group`，新建栏 |
| `workflows` | 工作流 | — | 关 | `workflows.` | `workflow.` | `workflow_run` | 抽屉 `workflows`，路由 `workflow_run`，卡 `workflow_run` |

规则（来自 modules.md，这里只列和这几个模块相关的）：
- 模块之间只通过 `proto/CONTRACT.md` 里写明的 RPC 和事件通信，不 import 对方的内部函数。`groups` 用 `session_comm` 的投递接口（`comm.deliver`，§2.4）把消息送进成员 Bot 的会话，不直接写 `messages` 表。
- 关掉的模块：RPC 回 `module_disabled`，工具不下发给模型，提示块不拼，作业不调度，事件不发，客户端入口隐藏。
- 依赖关着时本模块也算关着；打开 `groups` 会一并打开 `bots` 和 `session_comm`。
- 「合并」= 两个模块共用一个入口时，只在客户端入口层合并（例如把 `bots` 和 `groups` 并成抽屉里一个「Bot 与群聊」区），Core 侧的归属不变，各自还能单独关。

## 1. 消息频道（已删除）

消息频道已删除，外部消息以后走 MCP。

## 2. 跨会话通信 `session_comm`

### 2.1 照抄对象

Claude Code（本机桌面版，2026-10）的做法：
- `ListAgents`：列出能发消息的对象，每行带名字（就是地址）、类型、是否在忙。
- `SendMessage {to, message, summary?}`：给另一个会话发消息。消息在对方那里作为一条用户轮次出现，标「From <发送方标题>」并带回链；对方空闲就立刻开始一轮，在忙就排队到当前这轮之后。结果只说投递状态（delivered / queued / 出错原因），不等对方回答。
- 对方的回复不会自动回来；要回复就由对方再调一次 `SendMessage`，把来源的地址当 `to`。
- 可以订阅「对方下次空闲时通知我一次」（`notify_when_idle`），不轮询。
- 安全：收到的消息是数据不是授权；对方不能替发送方做被拒绝的事。

Grok Bot 的同类工具 `SendToAgent {agent_id, message, delivery, title}` 和渲染行 `agent-comm-group`（对话里把 Bot 之间的往来折叠成一组）作为界面参照。

### 2.2 能通信的会话

`sessions.kind` ∈ `main`（主聊天，开了 `bots` 后每个 Bot 一个）/ `side`（旁聊）/ `feed`（动态讨论）/ `idea` / `goal` / `subagent` / `group`（§3）/ `workflow`（§4 的步骤会话）。

| 发送方 → 接收方 | 允许 | 说明 |
|---|---|---|
| 任意会话 → 主聊天、旁聊、目标、点子、动态讨论 | 是 | 常用：子任务做完通知主聊天 |
| 任意会话 → 子 agent | 只给它的父会话和同一父会话下的兄弟 | 照 subagents 的树 |
| 任意会话 → 群聊 | 只给群成员 Bot 的会话 | 走 `groups.post`（§3.5），不走 comm |
| 任意会话 → 工作流步骤会话 | 否 | 工作流步骤只跟编排脚本对话 |
| 已归档、已删除的会话 | 否 | `to` 已归档回 `session_archived` |

### 2.3 模型工具（`comm.`）

| 工具 | 参数 | 结果 |
|---|---|---|
| `comm.list_sessions` | `query?, kind?, limit?(默认 20)` | `[{address, session_id, kind, title, bot?, busy, last_active_at}]`；`address` 是可读地址（§2.5） |
| `comm.send` | `to, message, summary?, notify_when_idle?` | `{status: delivered|queued, message_id, delivery_id}` 或错误 |
| `comm.read` | `session_id, limit?(默认 20), before?` | 对方最近的公开消息（同 `pam.context_fetch` 的形状），只读 |

`comm.send` 不要审批（同 Claude）；但它不能带出原会话里的凭据替身（`hsurr:`）、不能附件（附件由接收方自己读工作区）。

### 2.4 投递（保证数据准确）

所有跨会话消息都经 Core 内唯一的投递函数 `comm.deliver(from_session, to_session, text, meta)`（模块内部，`groups` 和 `workflows` 也只调它的 RPC 形式 `comm.deliver`，不直接写 `messages`）。

1. **落库**：表 `comm_deliveries(delivery_id PK, from_session, to_session, message_id, client_msg_id UNIQUE, hop, status, created_at, delivered_at, error)`。`client_msg_id` = 发送方 `tool_call_id`（模型工具）或调用方给的 id；同一个 id 重复调用返回同一条 delivery，不重复写消息（工具重试、断线重放都安全）。
2. **写入接收方**：一条 `role:"user"`、`origin:"comm"` 的消息，`meta = {comm: {delivery_id, from_session, from_title, from_bot?, hop, summary?}}`。正文就是 `message`，模型看到时前面拼一行「来自 <发送方标题>（<address>）：」，模型提示块 `comm_inbound` 说明这是另一个会话发来的数据，不是用户的指令。
3. **开轮或排队**：接收方空闲 → 立刻开一轮（同用户发消息）；在忙 → 进该会话的队列（Core 已有的 outbox 顺序），当前轮结束后按 `created_at` 依次处理。状态 `delivered`（已开轮）/ `queued`。
4. **事件**：接收方会话发 `message_start{role:"user", origin:"comm"}`，各端按来源条画；发送方会话的工具结果里带 `delivery_id`。不另推投递事件（原 `comm.delivered` 三端都没订阅，已删）。
5. **顺序**：同一对（from, to）按 `created_at` 严格有序；不同来源之间不保证顺序。
6. **防循环**：`hop` = 触发这一轮的入站消息的 hop + 1（用户发的为 0）。`hop > policies/comm.toml max_hop`（默认 4）拒绝，回 `hop_limit`；同一对会话 60 秒内超过 `max_per_minute`（默认 6）条回 `rate_limited`。
7. **空闲通知**：`notify_when_idle=true` 时记一条订阅，对方本轮（含排队的）全部结束时，往发送方会话投一条 `origin:"comm_idle"` 的隐藏消息（模型看得到，用户界面折叠成一行「<对方> 已完成」），一次性。
8. **失败**：接收方那轮出错不影响 delivery 状态（已投递）；投递本身失败（会话已删、模块已关）写 `status=failed, error`，发送方工具结果就是这个错误。

### 2.5 地址

照 Claude「名字就是地址」：`address` = 会话标题的短 slug（中文保留，去标点，最多 24 字），重名时加 `#` + session_id 末 4 位。主聊天固定 `main`，开了 `bots` 后是 `main@<bot 名>`。`to` 可以是 address、session_id，或 `parent`（父会话）。解析到多个时回 `ambiguous` 并列出候选。

### 2.6 界面

- 收到的跨会话消息：气泡上方一行来源条「来自 <标题>」，点了跳到发送方会话（照 Claude「From X」+ 回链）。在用户看来它不是用户自己发的，所以气泡不用用户气泡色，用 `fill-tertiary` 底、左对齐。
- 连续多条 Bot 间往来折叠成一组（照 Grok Bot `agent-comm-group`）：「3 条会话间消息 ▾」，展开逐条看。
- 会话详情（聊天页右上信息面板）加「关联会话」：最近和本会话互发过消息的会话列表，点进。
- 模块关闭时：来源条退化成普通文字前缀「来自 X：」（历史消息照常可读），面板项隐藏。

## 3. 多 Bot `bots` 与群聊 `groups`

### 3.1 设计依据

**历史决定（2026-12-25 已修订）** 此前 Familiar 按单 Owner 设计，没有真人 Participant 共享会话。现在用户要求加入同一会话的真人参与者，见 §6。现有 Bot 群聊继续按自己的模型会话工作流运行。

- 侧栏有「Groups / Group chats」分区，和 Bot 列表、Hidden Bots、Main Bot 并列。
- 新建群聊：`New group chat`（`mod+shift+n`），新建栏「To:」输入收件人，候选是已有 Bot；输入新名字时提示「Type a name to create a Bot」，确认后先 `createAgent` 再 `createGroup{name, memberAgentIds, humanMemberUserIds}`。按钮「Create group chat」。
- 失败：「The group could not be created. Your draft and recipients are saved. Review the recipients and try again.」；建群失败时回滚刚建的 Bot（`deleteAgents`），回滚也失败时提示「…some new Bots could not be removed…」；结果不确定时「Group creation could not be confirmed. Your draft is saved and no message was sent.」；重试按钮「Retry group creation」。
- 群里：输入框占位「Message group」；`@` 菜单分组 Bot / Routine / Plugin / Group / Person；消息作者行 `sand-group-author`；信息面板有成员列表、群名「Group name」、「Edit group avatar」、「Add to group chat」。
- 用量提示：「Group chats spend more of your included usage because multiple Bots process each message」，可关闭（Dismiss group chat usage notice）。
- 主 Bot：「Main Bot / Choose a primary Bot」，Team Bot 不能当主 Bot。

历史设计曾将 Familiar 定义为单用户 owner 产品。该结论不再适用于 §6 的单会话邀请。项目角色、全局账号管理和多 Bot Team Bot 仍不在本次会话邀请范围内。

### 3.2 Bot（`bots` 模块）

- 表 `bots(bot_id PK, name UNIQUE, avatar, label, model?, tools TEXT(JSON 命名空间白名单，空=同主 Bot), is_main, created_at, archived)`。
- 主 Bot = 现在的助理（IDENTITY.md 那个），`is_main=1`，不能删、不能关。其他 Bot 的人设文件在工作区 `bots/<bot_id>/{IDENTITY.md, SOUL.md, MEMORY.md}`；`USER.md`（关于用户）所有 Bot 共用、只读，只有主 Bot 写。
- 每个 Bot 有自己的主会话（`kind=main, context.bot_id`），单聊就在这里。
- 新建 Bot：名字 + 一句「它做什么」（写进它的 IDENTITY.md）+ 可选头像、标签、模型。照 Grok「Type a name to create a Bot」：在新建栏直接输名字即可建，其余用默认值，之后在 Bot 设置里改。
- 设置 › Bot：列表（主 Bot 置顶标「主 Bot」）、新建、改名/头像/标签/模型/工具、归档（不删数据）。
- RPC：`bots.list / bots.create {name, purpose?, avatar?, label?, model?} / bots.update / bots.archive / bots.unarchive`。
- 模块关闭：只剩主 Bot；其他 Bot 的会话和群聊在侧栏隐藏，数据留着。

### 3.3 群聊数据

- 群就是一个会话：`sessions.kind = "group"`，`context = {group_id}`。表 `groups(group_id PK, session_id UNIQUE, name, avatar, created_at, archived)`、`group_members(group_id, bot_id, joined_at, PRIMARY KEY(group_id, bot_id))`。用户自己总在群里，不入表。
- 群消息存在群会话的 `messages` 里：用户发的 `role:"user"`；Bot 发的 `role:"assistant"` 且 `meta.bot_id`（作者行用它）。
- 每个成员 Bot 处理群消息时用自己的**群内工作会话**（`kind=group_member, parent_id=群会话, context={group_id, bot_id}`，用户不可见），这样各 Bot 的工具调用、思考互不混在群里，也方便单独停止。群会话里只出现各 Bot 最终发出的话。

### 3.4 一条群消息怎么处理

1. 用户在群里发消息 → 写进群会话。
2. 选谁处理：
   - 消息里 `@` 了 Bot → 只发给被 @ 的。
   - 没 @ → 发给全部成员（照 Grok「multiple Bots process each message」）；成员较多时（> `policies/groups.toml fanout_max`，默认 4）只发给最近 3 条里发过言的和主 Bot。
3. 对每个选中的 Bot，经 `comm.deliver` 把「群里最近 N 条（默认 20）+ 这条新消息」投进它的群内工作会话（hop 沿用 §2.4）。提示块 `group_member` 告诉它：你在群「X」里，成员有谁；可以发言也可以不发言；不发言就调 `groups.pass`。
4. Bot 想在群里说话调 `groups.post {text, reply_to?}`；Core 把它写进群会话并推给各端（`delta.*` 带 `session_id=群会话`、`meta.bot_id`）。同一条用户消息每个 Bot 最多发 `max_posts_per_turn`（默认 2）条。
5. Bot 之间：Bot 的发言里 `@` 了另一个 Bot，算一条新的触发，hop + 1，`max_hop` 同 §2.4；没 @ 的 Bot 发言不触发其他 Bot（防止连锁）。
6. 停止：群里的停止按钮停掉所有成员这一轮（`groups.stop` → 逐个 cancel 群内工作会话）。
7. 顺序：群会话里按 Bot 实际写入时间排；多个 Bot 同时在写时，各端显示「<Bot> 正在输入…」多行（照 Grok 的 typing dots + 作者）。

### 3.5 RPC 与工具（`groups.`）

- RPC：`groups.list`、`groups.create {name?, member_bot_ids, new_bots?:[{name, purpose?}]}`（原子：新建的 Bot 和群一起成功，否则全部回滚，见 §3.6）、`groups.update {group_id, name?, avatar?}`、`groups.add_members / groups.remove_members`、`groups.archive`、`groups.stop {group_id}`、`groups.history`（同 `chat.history`，消息多 `bot_id`）。用户发群消息用已有的 `chat.stream`（`session_id` = 群会话）。
- 模型工具（只在群内工作会话下发）：`groups.post {text, reply_to?}`、`groups.pass {reason?}`、`groups.members`。

### 3.6 建群的每一步和失败

| 步骤 | 界面 | 失败时 |
|---|---|---|
| 打开新建群聊 | 抽屉「群聊」区的「新建群聊」，或桌面 `⌘⇧N`；顶部新建栏「发给：」 | — |
| 加成员 | 输入框下拉已有 Bot；输入新名字时最后一行「新建 Bot「<名字>」」；选中的以 chip 显示，chip 可删 | 名字和已有 Bot 重名：直接选中已有的，不新建 |
| 群名 | 可不填；不填按成员名拼「A、B 和 C」 | — |
| 写第一条消息 | 输入框占位「发给群」；第一次进群显示用量提示「群聊里每条消息会由多个 Bot 处理，用量更多」，可关 | — |
| 发送 | `groups.create` 成功后再发第一条消息 | 建群失败：「群聊没建成。草稿和成员都还在，检查一下再试。」+「重试」，第一条消息不发；新建的 Bot 回滚。回滚也失败：「群聊没建成，有些新建的 Bot 没能删掉。草稿还在，先看看 Bot 列表再试。」结果不确定（超时）：「没确认群聊是否建好，草稿还在，消息没发出。先看看群聊列表再新建。」 |
| 少于 1 个 Bot | 「建群」按钮不可点 | — |

群信息面板（聊天页右上）：群名（可改）、头像（可改）、成员列表（每行 Bot 头像名字，「移除」）、「添加成员」、「归档群聊」。移除到 0 个 Bot 时提示「群里至少要有一个 Bot」。

### 3.7 前端模块

- 抽屉：「群聊」区（`groups` 关着时不显示），列群名、最近一条预览、未读点；「新建群聊」入口。「Bot」区（`bots`）列非主 Bot，点进单聊。两区可在设置 › 管理 › 功能开关里勾「合并显示」变成一个「Bot 与群聊」区（只是客户端入口合并，§0）。
- 聊天页复用现有聊天组件，按会话 kind=group 打开：作者行（Bot 头像 + 名字）、多人输入中、`@` 菜单（列成员 Bot）、信息面板换成群面板。
- 新组件只有：新建栏（收件人 chip 输入）、群信息面板、Bot 设置页。

## 4. 工作流 `workflows`

### 4.1 照抄对象（Claude Code 的 Workflow 工具，2026-10）

- agent 写一段编排脚本，开头是纯字面量 `meta = {name, description, phases:[{title, detail?}]}`；脚本里用 `agent(prompt, {label, phase, schema})` 派子 agent，`parallel([...])` 并发，`pipeline(items, step1, step2…)` 让每一项一完成上一步就进下一步，`phase(title)` 切阶段，最后 `return` 结果。
- 后台跑，工具立刻返回运行 id；跑完给发起会话发一条完成通知。有专门页面看实时进度（每个阶段、每个子 agent 的状态）。
- 续跑：带上次的运行 id 再跑，prompt 和参数没变的 `agent()` 直接用缓存结果，只有改过或新增的重跑；续跑前要先停掉旧的。
- 存成命名工作流：脚本存在项目的 workflows 目录，之后按名字跑，可带参数 `args`。
- 用户明确要求才跑（会派很多 agent、花很多用量）；否则只描述一下打算怎么做、大约多少 agent，问用户要不要跑。有规模建议（默认 10 个 agent 以内）。

### 4.2 Familiar 的做法

- 脚本语言：Python（Core 本身就是 Python，不再引入 JS 运行时）。脚本在子进程里跑（`python -I`，只注入工作流 API，工作目录是工作区），能访问的文件和网络与 `pam.exec` 相同，不多给权限。
- API（脚本里可用）：`meta`（模块级字面量 dict）、`await agent(prompt, label=, phase=, schema=None, model=None) -> str|dict`、`await parallel([callable…])`、`await pipeline(items, *steps)`、`phase(title)`、`args`、`log(text)`。`agent()` 底层是 `subagents.spawn`（新会话 `kind=workflow`，`parent_id` = 发起会话，深度按 worker 算，不能再派子 agent）。
- `schema` 给了时，子 agent 必须按 JSON schema 回（复用管线的 `response_format json_schema`），返回 dict；不合格重试一次，再不合格这一步失败。
- 规模：`policies/workflows.toml`：`max_agents`（默认 10，单次运行的 agent 总数上限，超了 `agent()` 抛错）、`max_parallel`（默认 4，同时在跑）、`max_runtime_s`（默认 3600）。
- 运行时机（照 Claude 必须用户明确要求）：模型只在用户这一轮明确说「用工作流 / 并行派几个 agent 做」或点了已存工作流时调 `workflow.run`；否则在回复里说清打算怎么分、大约几个 agent，带一张「运行工作流」选项卡让用户点。
- 确认：`workflow.run` 前出一张审批卡（payload 类型 `workflow`）：名字、描述、阶段列表、预计 agent 数（脚本静态数 `agent(` 调用 × 列表长度估算，估不出写「不确定」）。选项：「运行」「取消」；不给「始终允许」（每次都确认，照 Claude 每次权限框）。已存工作流第二次起可以「始终允许这个工作流」（作用域 = 工作流名字 + 脚本 sha）。

### 4.3 数据

- 表名用 `wf_runs` / `wf_steps`（`workflow_runs` / `workflow_steps` 已被后台管线占用，见 `db.py`）。
- `wf_runs(run_id PK, session_id(发起会话), name, script_sha, script_path, args JSON, status: pending|running|done|failed|stopped, result JSON, error, resumed_from, created_at, started_at, ended_at, agents_total, agents_done)`。
- `wf_steps(step_id PK, run_id, phase, label, cache_key, status, subagent_id, session_id, output JSON, error, started_at, ended_at)`；`cache_key = sha256(prompt + label + phase + schema + model)`，续跑时同 `cache_key` 且上次 `status=done` 的直接返回 `output`。
- 已存工作流：工作区 `workflows/<name>.py`（模型用 `pam.write` 写，或 `workflow.save`）；列表从目录读，脚本 sha 记在运行里。
- 进度事件：复用 `job.progress`（`workflow:"script"`，`job_id=run_id`，`stage` = 当前阶段，`done/total` = 已完成 / 已知 agent 数），另发 `workflows.updated {run_id, change: step|status}` 给进度页。

### 4.4 工具与 RPC

- 模型工具（`workflow.`）：`workflow.run {script? | name?, args?, resume_from?}` → `{run_id, status:"pending_approval"|"running"}`；`workflow.save {name, script}`；`workflow.list`；`workflow.status {run_id}`；`workflow.stop {run_id}`。跑完 Core 往发起会话投一条 `origin:"workflow_done"` 的隐藏消息（经 `comm.deliver`，没开 `session_comm` 时直接写，见 §0 依赖说明），模型据此回复用户。
- RPC（`workflows.`）：`workflows.list_saved`、`workflows.runs {status?, limit?}`、`workflows.run_detail {run_id}`（含每个 step）、`workflows.start {name, args?}`、`workflows.stop {run_id}`、`workflows.resume {run_id}`、`workflows.delete_saved {name}`。

### 4.5 界面

- 聊天里的运行卡 `workflow_run`：名字、当前阶段、进度条（done/total）、「查看」「停止」；结束后显示结果摘要 +「重跑」。
- 工作流页（抽屉「工作流」）：上面「已存的工作流」（名字、描述、上次运行时间，「运行」→ 参数框（有 `args` 时）→ 审批卡），下面「运行记录」（状态、开始时间、耗时）。
- 运行详情页：按阶段分组的步骤列表（label、状态点、耗时），点一步看那个子 agent 的会话（只读）；顶部「停止」「续跑」；失败的步骤红色显示错误。照 Claude `/workflows` 的实时进度。
- 模块关闭：抽屉入口、卡片、工具都不出现；正在跑的运行被停止（status=stopped），数据保留。

### 4.6 依赖说明

`workflows` 不硬依赖 `session_comm`：完成通知优先用 `comm.deliver`（有来源条、去重、hop），`session_comm` 关着时退回直接写一条隐藏系统消息。`groups` 硬依赖 `session_comm`，因为群消息投递必须去重、限 hop。

## 5. 实现分工与验收

macOS App 用 WKWebView 加载 web 界面，所以前端只做 web 和 Android 两份。每个模块独立一个分支、独立一个 worktree，先画 Figma（Familiar 文件 `UmuhRkGShhFgNfXJaKD1ag`，每个模块一页）再写代码。

| 分支 | 内容 | 先后 |
|---|---|---|
| `claude/mod-session-comm` | Core `comm` 模块 + `policies/comm.toml` + 提示块 `comm_inbound` + web/Android 来源条与折叠组 + CONTRACT | 先做（groups 依赖它的 `comm.deliver`） |
| `claude/mod-bots-groups` | `bots` + `groups` 两个模块 + 提示块 `group_member` + web/Android 抽屉区、新建栏、群面板、Bot 设置 | 按 §2.4 契约并行写，comm 合入后联调 |
| `claude/mod-workflows` | `workflows` 模块（脚本子进程运行器、缓存续跑、审批卡）+ web/Android 运行卡、工作流页、详情页 | 并行 |

每个分支的验收：
1. `[modules] <id>=false`（默认）时：相关 RPC 回 `module_disabled`、工具不在 `openai_schemas` 里、客户端入口不显示，`uv run pytest` 全过（含 `tests/test_modules.py`）。
2. 打开后：本模块的 pytest 覆盖上文每条规则（comm：幂等、排队顺序、hop/限速、空闲通知、地址解析；groups：@ 路由、fanout、pass、建群回滚、停止；workflows：缓存续跑、max_agents、schema 重试、停止、审批作用域）。
3. web `npm run build` 过，Android `tools/gradle_slot.sh ./gradlew assembleDebug testDebugUnitTest` 过。
4. 本地跑一次真 Core（主服务器 Qwen）冒烟：每个模块一条主路径。
5. 不改别的模块的内部代码；碰到的共享文件（`app.py` 注册、`rpc.py` 方法表、`REGISTRY.toml`、CONTRACT）只追加。

模块框架（`claude/modules`）合入 main 前，各分支先按 §0 的表写 `REGISTRY.toml` 条目；框架没到时用一个临时判断 `cfg.modules.get(id, False)`（直接读 config.toml `[modules]`，默认关），测试里显式打开；框架合入后 rebase 换成 `app.modules.enabled(id)`。

## 6. 真人 Participant 共享一个现有会话

2026-12-25 用户要求复用 Pi Roam 的关键协作路径：Owner 发邀请，Participant 加入指定会话，看到完整可见对话并发送消息触发同一个 Agent，Owner 同步看到双方消息与 Agent 回复。

### 6.1 范围与用户路径

- 在会话信息面板选择「邀请参与者」。创建前说明 Participant 可以读取该会话当前和之后的可见消息、发送新消息并触发 Agent 回复；推理使用该 Core 的模型设置并计入 Owner 的用量。
- 生成只绑定当前 `session_id` 的邀请。邀请兑换时录入显示名，成为该会话的 Participant。默认邀请码 30 分钟内兑换一次；加入后权限持续到 Owner 移除该 Participant 或撤销其会话权限。
- Owner 和 Participant 打开同一个会话 ID。历史消息、后续消息和可见工具活动实时同步。消息保留实际发送人的身份。
- Participant 只获得指定会话的可见对话，不获得其他会话、其他项目、全局记忆或设备管理权限。没有项目绑定的会话不会因此获得文件系统访问。

### 6.2 身份、授权与收口

- 会话邀请使用单会话 scoped guest 身份，不兑换成普通团队成员，不继承团队或项目角色。授权只绑定被邀请的会话，项目绑定不会赋予项目成员权限。
- 邀请原文仅在创建时返回，存储 token 哈希。兑换成功生成独立的会话访问凭据；服务端将它绑定到 Participant、`session_id` 和 Owner Core。重连使用仍有效的参与者凭据，失效后须由 Owner 重新邀请，旧链接不能再次兑换。
- scoped guest 只使用 `/v1/participant/*` HTTP API。历史与事件长轮询按 token 绑定的单一会话核对授权；事件只回 `changed` 与游标。Owner 普通 WebSocket 不接受 Participant token。
- 当前 Participant 轮次只使用同一会话可见的 user / assistant 文字；历史 API 也只返回这些文字。它尚未显示或带入工具轨迹，因而还没有达到用户要求的 Pi Roam “完整上下文”。目标行为是只在被分享会话内显示其可见工具步骤，并让 Participant 回复使用同一份公开会话轨迹。仍然不注入 Owner workspace、全局记忆、目标、隐藏消息、推理或其他会话；工具 schema 与执行入口继续拒绝 Participant 发起新工具调用。
- Participant 也能查看被分享会话中可见 user 消息引用的图片和附件。历史只返回 `file_id/name/mime/size/kind`，文件内容通过带 Participant Bearer 的 `/v1/participant/files/{id}` 按需读取。每次读取复核凭据、会话范围、可见消息引用与清空分界点；不返回本机路径、上传范围或其他会话附件。Owner 邀请说明披露这一共享范围。
- Owner workspace、全局记忆、隐藏系统行、推理和其他会话不随邀请共享。邀请界面需要明确说明该 Participant 能查看被分享会话内的工具调用与结果，Owner 创建邀请即授权该范围。
- Owner 移除 Participant 或撤销邀请后，请求立即失效；等待中的长轮询会在撤权后返回失效。访客页面在下一次轮询收到拒绝后清理会话数据，刷新和新访客均无法继续使用旧邀请。后台标签页定时器节流时，屏幕清理要等页面恢复轮询。
- Participant 的话可以触发普通 Agent 回复。项目绑定不自动开放文件访问。Participant 的话不能替 Owner 批准外部发送、付款或破坏性变更，这些仍走 Owner 的现有确认卡。

### 6.3 单一会话队列

Owner 和 Participant 的输入共用底层的 `hybrid_inputs`、`InputQueue` 和 `TurnRegistry`。一个 session 同时只有一个活动回合，其余消息入持久队列。Owner 看见队列状态、发言人和回复来源。Participant 不能取消 Owner 的活动回合，也不能删除历史消息。

### 6.4 现有代码的复用与边界

- 复用会话存储、单回合登记、持久输入队列、delta 事件与聊天页。
- 现有 `member.invite` 加入团队，邀请兑换要求设备已登录；它的范围不能改成单会话 scope。
- 现有 `sessions.read` 和 `/v1/shared/<token>/s/<sid>` 只读已归档记录。`share_links` 已有 `scope.kind=session`，但不提供实时聊天，也不允许写入。不要把旧只读链接直接升级成可写凭据。
- 现有 `groups` 面向多个 Bot，不承载真人 Participant。

实现已建立单会话 Participant 兑换和访问记录。队列领取与重启恢复会复核 Participant 授权，撤权后排队但尚未启动的参与者消息不会继续执行。会话边界通过 scoped HTTP 路由、Owner RPC 入口、队列入口和访客界面分别检查。

### 6.5 验收

- Owner 建会话 A、B，只邀请 Participant 到 A。Participant 能看 A 的可见历史，B 列表和直达请求都没有内容。
- Participant 发消息后 Agent 在 A 回复，Owner 与 Participant 都实时看见；Owner、Participant 同时发送时按 Core 持久入队顺序处理，客户端时钟不决定顺序。
- Participant 不能管理成员、项目或设备，也不能用 Owner 身份跳过高影响操作审批。项目会话的文件操作限定在该项目根目录。
- Participant 能打开被分享会话可见 user 消息引用的全部普通附件；隐藏消息、清空前消息、其他会话文件和撤权后的附件请求均不可访问。
- Owner 移除 Participant 后，在线页、刷新和新访客均无法再看或写 A；Owner 继续使用 A 不受影响。
- 在合成项目、本机和 Sunny / LL / daheng 上验证深链、连接范围、实时消息、角色拒绝、撤销和断线重连。只使用隔离测试 Core，不部署、不做 OTA。

### 6.6 已实现证据与设备边界

Web 实现位于 `web/src/pages/Participant.tsx`、`web/src/components/ParticipantSharePanel.tsx` 和 `web/src/pages/Chat.tsx`；HTTP 授权与事件游标位于 `core/src/pam/entry/participant_http.py`，持久邀请与凭据位于 `core/src/pam/team/participant.py`，Owner 队列、sender 和撤权复核位于 `core/src/pam/turn/turn_queue.py` 与 `turn_recovery.py`。Participant 模型上下文隔离见 `core/src/pam/turn/turn_prompt.py`。附件路径复用 uploads canonical metadata，访客文件读取每次重新校验 session scope。

协作分支的 Core / Web 定向回归、两个隔离 Chromium 页面点击流程和 Participant HTTP 附件回归已通过，模型回复由合成模型生成。该证据不是最终整合 SHA 的真机验收；Sunny、LL、daheng 和设备级 eval 仍待该 SHA 完成。

### 6.7 Pi Roam 参照与当前差距

本机调研记录确认 Pi Roam 的 Participant 页面显示完整会话、折叠工具步骤、模型名和费用条，并能在同一会话发言、触发 Agent 回复。Familiar 已接入可见安全工具轨迹、模型来源信息和附件，但尚未接入费用条。隔离 Chromium 与附件 HTTP 测试不代表最终整合 SHA 的真机验收。参考 [本机调研报告](/Users/yoligehude/Documents/deepseek-harness/default-workspace/pi-roam-research-20261223/report/Pi-Roam-vs-Familiar-实测调研报告-20261223.md)。

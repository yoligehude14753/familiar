# reactions：表情回应与引用回复

规格：内部规格文档（未随仓库发布）（规则编号 `RC-*`）。负责：B:react-core。界面（长按菜单、托盘、引用条、徽标）归 B:react-ui 和 A:chat-messages，本文只写 Core 和模型侧。

## 它干什么
- 用户可以给任意一条已入库的消息点一个表情（`messages.react`），每方每条最多一个，新的替换旧的，`null` 撤销。Core 存进 `message_reactions`，发 `message.reaction`，`chat.history` 每条带 `reactions`。用户点表情不开回合、不发通知。
- 模型可以用 `chat.react` 给用户的消息点表情：像朋友那样点，难过时只用关怀类，长任务用 👀/✍️ 当“收到”，只点表情就够的回合带 `end_turn=true` 不写字。这个工具不出现在活动行和工具记录里。
- 点不点、多久点一次、用哪个表情由模型定（guide 里按档位说一句分寸），程序不设间隔、不设同表情冷却。表盘、重复兜底由代码按 policy 把关：只能用表盘里的；点了表情后下一段正文如果只是“好的”“谢谢”这类同义短句，直接不发；同一步里点表情又写了同义短句的，正文已流出也撤回（`message_done` 带空 `text` 替换，库里清空）。
- 👀/✍️ 当“收到”（点在本轮用户这条上，每轮第一次），可以先单独一步点、下一步再调工具；这一轮到结束都没调任何非 silent 工具的，回合结束时撤回这个表情（端上收到一次 `message.reaction` 撤销）。`level="ack"` 时 guide 的表盘只列 ack 表情，别的表情直接报错。语音回合不下发 `chat.react`（听不到表情，guide 也不拼）。
- 英文实例：系统提示块照项目约定写中文；进对话的 `[Reaction]` 隐藏说明（`reaction_notice_en.md`、`notice.line_*_en`）、引用行（`quote_line_en.md`）和 `chat.react` 的返回文字用英文。
- 能点、能引用的：已入库的用户/助手消息，正文非空或只发了附件（引文用文件名）。分条回复的前几段流式时已发 `message_done`、这一步写完才入库，期间来的 `messages.react` 等它入库；`chat.stream` 引用这种段回 `busy`。
- `chat.stream` 不带 `session_id`（通知里直接回复，固定进主聊天）而 `reply_to` 指向别的会话：不带引用照发；带了 `session_id` 的照旧回 `bad_request`。
- `[[reply:…]]` 只有写在段首、单独一行才算引用；写在句中的照样剥掉但不生成引用条。`[u……]` 只剥这一步真给过模型的标签，正文里其他长得像的内容（代码、日志）原样保留。
- feed 讨论会话（`notice.skip_kinds`）不插 `[表情回应]` 隐藏说明：`feed.taste()` 取 Discuss 用户原话时没滤 hidden，插了会混进口味摘要。feed 侧加过滤后可从 policy 去掉。
- 用户在助手消息上点的表情，等用户下一次开口时作为一条隐藏的 `[表情回应]` 说明插在那条消息前面（每条一行，撤回也写），之后不重复说。用户点在自己消息上的、模型自己点的不写。
- 引用回复：用户发消息时带 `reply_to`（被引的那条 id），正文只放用户自己写的话；模型看到的那条前面多一行 `[引用你之前说的：「…」]`，库里正文不变。模型要回应较早的某条时，在那一段开头写 `[[reply:u3f9a2c]]`（用户消息前的短标签），这一段就挂上引用；标签不会出现在给用户看的文字里。
- 主聊天里用户点在助手回复上的表情是口味信号：`app.reactions.taste_evidence()` 给点子研究（`research_chat_reactions`）和动态口味用，点了表情也算点子管线的新信号。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| reactions.policy | policy | prompts/policies/reactions.toml | 档位、表盘、重复兜底、说明、引用长度、口味窗口、用户托盘 |
| reactions.guide | prompt_block | prompts/blocks/shared/reactions.md | 什么时候点、点哪些、点了别重复、什么时候引用；user_chat、side_chat 里排在 `shared/formatting` 之后、`shared/soul` 之前 |
| reactions.notice | prompt_block | prompts/blocks/session/reaction_notice.md | 下一轮插入的 `[表情回应]` 隐藏说明（不进 LAYOUTS） |
| reactions.quote_line | prompt_block | prompts/blocks/session/quote_line.md | 用户引用某条时发给模型的那一行（不进 LAYOUTS） |
| reactions.notice_en / reactions.quote_line_en | prompt_block | prompts/blocks/session/reaction_notice_en.md、quote_line_en.md | 英文实例用的同两块 |
| reactions.doc | doc | docs/design/reactions.md | 本文件 |

代码规则不是 unit，写在 `core/src/pam/turn/reactions.py`（文件头标了 OpenClaw 出处）：emoji 校验与归一（`emoji_key` 去 FE0F 和肤色）、合格消息判断、短标签解析、引用摘录、回流说明与去重、口味取数、`chat.react` 的校验、流式剥离 `[[reply:…]]` / `[u……]`。`agent.py` 只加钩子：插回流说明、`decorate()` 给发给模型的历史加标签和引用行、流式过滤与重复短句扣留、`end_turn` 结束、`message_done` 带 `reply_to`。

## 来源
- 参考产品（闭源，只取结构，用自己的话写）：B2.15 reacji、task_acknowledgment、steering_handoff_reaction；`runtime.message_reactions` 一条一行可为空；`runtime.events` 的 `reply_to_message_id` / `reply_target_message_id` 两列；群聊“每人每条一个、新替旧”。
- grok bot（闭源改写）：`ReactToMessage{message_address, emoji, end_turn?}`、两档频率描述、“回了表情别再说同样的话”。
- OpenClaw（MIT，复用做法和取值）：off/ack/minimal/extensive 档位、表情不唤醒、下一轮一行说明、无变化不排队、`[Replying to: …]` 引用行。
- 自定：重复短句兜底、短标签、`[[reply:…]]` 段首标签、口味取数。未取证项见规格 §12。

## 怎么改
改 `~/.pam/design/policies/reactions.toml`（只写要改的键），下一轮生效，不用重启：

| 想要 | 改 |
|---|---|
| 模型完全不点表情（工具不下发，guide 不进提示） | `assistant.level = "off"` |
| 只在长任务开头点“收到” | `assistant.level = "ack"` |
| 点得更少 / 更多 | 改 `assistant.level_text` 里那一档的话，或 `assistant.level = "lively"` |
| 增删模型能用的表情 | `assistant.palette` |
| 换关怀类表情 | `assistant.care_emoji`（guide 里的 `{{care_emoji}}` 跟着变） |
| 改“收到”表情 | `assistant.ack_emoji` |
| 调重复短句兜底 | `assistant.dup_phrases`；`assistant.dup_max_chars` 只管含中文的：超过这么多字就照发（英文短语按整句判，不受它） |
| 不把用户的表情告诉模型 | `notice.enabled = false`；条数和措辞：`notice.max_lines`、`notice.line_*` |
| 旁聊不点表情、不回流 | `assistant.sessions = ["main"]` |
| 用户托盘 | `user.tray`（经 `core.status.reactions.tray` 下发，客户端不写死） |
| 引用摘录长度 | `quote.excerpt_chars`（界面）、`quote.model_excerpt_chars`（模型） |
| 模型回复自动继承用户的引用 | `quote.inherit_user_target = true` |
| 不给用户消息加短标签 | `label.enabled = false`（模型也就没法引用较早的消息） |
| 口味信号窗口、点子是否用 | `taste.days`、`taste.limit`、`taste.include_in_ideas` |

prompt 措辞改 `~/.pam/design/blocks/shared/reactions.md`、`blocks/session/reaction_notice.md`、`blocks/session/quote_line.md`（英文实例改对应的 `_en.md`），整份替换。

## 交给其他模块
- B:react-ui：托盘取 `core.status.reactions.tray`；`messages.react` 传表情或 null（再点同一个就撤销由客户端决定）；收到 `message.reaction` 用其中 `reactions` 整组覆盖；引用改发 `chat.stream.reply_to`，按 `chat.history.reply_to`、`delta.message_done.reply_to` 画引用条，`missing` 且 `deleted` 时显示“消息已删除”，只有 `missing` 时显示“原消息不可用”；删掉“有用/没用”和它的本机存储。
- A:chat-messages：用户气泡角上的小徽标读 `reactions` 里 `by:"assistant"` 那项。
- feed 负责方：`feed.taste()` 拼进 `app.reactions.taste_evidence(since)`；Discuss 原话查询加 `meta NOT LIKE '%"hidden": true%'`（之后可去掉 `notice.skip_kinds`）。本模块不改 feed 代码和 feed 提示词。
- B:self-improvement：alignment observe 现在自己查 `message_reactions`（含 feed/idea/goal，不滤隐藏和遗忘围栏在 observe 里统一做）；可改读 `app.reactions.taste_evidence(include_side=True)`，后者已滤隐藏消息和遗忘围栏。

## 单条消息删除（msg-delete）

说明：内部规格文档（未随仓库发布）。交互照 Telegram / 微信：长按菜单最后一项「删除」，确认后气泡直接消失，不留占位。

- RPC `messages.delete {message_id}` → `{ok:true}`，事件 `message.deleted {session_id, message_id}`，契约见 proto/CONTRACT.md。实现在 `core/src/pam/chat/sessions.py` 的 `delete_message`，做法同删会话的 `purge_session`。
- 硬删除：`messages` 行（`messages_fts` 由触发器同步删，应用内搜索查不到）、`message_reactions`、`presentations`（挂在这条上的卡片）、`memory_forget_fence` 里这条；助理消息带 `tool_calls` 的，对应的 `role=tool` 结果行一起删。
- 补推表 `events`：`delta.message_start / text_append / message_done / tool_started / tool_completed / presentation` 和 `message.reaction` 里 `message_id`（或 `host_message_id`）是这条的删掉；别的事件 `reply_to` 指向这条的改成 `{message_id, role:null, excerpt:"", missing:true}`。重连补推不会把原文送回端上。
- 不能删：这条所在回合还在跑 → `streaming`（`Agent.in_flight`：本轮用户输入、已落库的各步、正在流式的那段）；隐藏消息、工具结果、空正文的中间步骤 → `not_deletable`。
- 模型上下文：下一轮起读不到（`history` 直接查 `messages` 表）。引用它的消息不再带引用行（`quote_line` 遇 missing 返回空）。复盘、点子、记忆整理都读 `messages` 表，之后也读不到。
- **不追溯**：已生成的压缩摘要（`compactions.summary_text` 和摘要消息）里可能还有这条的意思，删除不改写摘要；已从这条抽出的记忆 claim 不自动删，遗忘走记忆页或「忘掉 X」。记忆页遗忘文案保持现有说法。
- 删除 `chat.stream` 已回 ack、回合刚开跑前的极短窗口内，库里和回合登记里都还没有这条，返回 `not_found`；端上菜单此时本就因 streaming 不显示删除。

### 删一张卡（用户 11-12「卡片类消息没有删除键」）

- 入口：聊天里的文件卡（MD、JSON 等产物卡）右边的「⋯」菜单最后一项「删除」；简报、清单、链接、图片等没有自己菜单的卡，悬停栏的「⋯」或长按菜单里有「删除」。选项卡不能单删（`policies/tools.toml` `widgets.undeletable_cards`），要删就删整条。
- 链路同单条删除：`messages.delete {message_id, presentation_id}`，确认框写「删除这张卡片？只从聊天里删掉这张卡……做好的文件还在『产物』里」。Core `sessions.delete_card`：删 presentations 行、正文里它的 `[[widget:…]]` token（下一轮模型上下文里也就没有这张卡）、补推表里它的 `delta.presentation`，发 `presentation.deleted`。
- 不删产物：产物登记和文件都留着，产物页照样能看、能删。删完这条气泡既没有正文也没有别的卡时整条走 `delete_message`（`message_deleted:true`），删除的连带（附件、由它记下的记忆，forget 包 T-093 / T-094）照普通删除，不另起一套。
- web（含 Mac、Windows 壳）`lib/reactions canDeleteCard`、Android `ChatLogic.canDeleteCard` 同一份规则：Familiar 的消息、稳定 id、不在流式、卡有 id、kind 不在不能单删的名单里。
- 进行中的卡不能删：运行中的工作流（`workflow_run`）、运行中的网页任务（`browser_task`）、还没处理完的「忘掉」预览（`forget`）回 `in_progress`（`sessions.card_in_progress`），先停下或处理完再删。

### 删审批卡（用户 11-16「已作废的付款卡删不掉」）

- 审批卡（付款、发送、危险命令、频道、工作流确认）存在 `approvals` 表，不在 `presentations` 里，`messages.delete` 够不着它；所以有独立的 `approvals.delete {approval_id}`（契约见 proto/CONTRACT.md）。
- 规则：**已结束的能删，进行中的不能**。已批准 / 已拒绝 / 已作废（`timed_out`，含停下、归档、被替换等各种作废原因）/ 已过期能删；`pending` 回 `pending`（含定时任务留成「待你批准」的 `later` 卡，先批准、拒绝或对它 `dismiss`）。已批准的付款卡 / 发送卡是「我批准过什么」的记录，能删，但端上不替用户做这个决定。
- 软删除：`approvals.deleted_at` 置值，行不动（停下回执、授权来源、通道桥、手机任务卡的结果行等内部读取还要用）；`approvals.list` 不再返回，补推表里这张卡的 `approval.requested` / `approval.decided` / `approval.later` 一并删，所以重连不会补推回来；迟到的 `set_outcome` 仍写结果但不再重发 `approval.decided`。`limit` 窗口先截再滤，删一张不会把更老的卡顶进来。
- 同步：成功后发 `approval.deleted {approval_id, session_id}`，各端按 id 整张拿掉，并记住这个 id，之后迟到的事件和重新拉列表都不再画它。重复删同一张、或别的端已经删了（`not_found`）按删掉处理。
- 入口：web（含 Mac、Windows 壳）`ApprovalDelete.tsx`、Android `ApprovalCards.kt ApprovalDeletable`——已结束的卡右上角「⋯ → 删除」+ 确认框「删除这张卡片？只从聊天里删掉这张卡。」；待批的卡不出入口。规则同一份：web `lib/approvalDelete canDeleteApproval`、Android `canDeleteApproval`。
- 手机任务卡里嵌的审批行（`DecidedApprovalRow`）不单删；删它所在的那条回复走普通删除的连带（停掉手机任务、待批卡按拒绝结案）。

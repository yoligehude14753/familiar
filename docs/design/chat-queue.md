# 聊天消息排队、去重与排队列表（T-001 / T-019 / T-020 / T-022 / T-026 / T-390）

目标：断线、重发、会话正忙、压缩出错、送进手机任务这几种情况下，用户发的每一句都不丢、不重、只回一次、按先后回。回复进行中发的消息不再被挡住或被吞掉，而是排在输入框上方，这一轮结束后按顺序一条一条发。交互照 Cursor 的排队，与 Cursor 不同的一点：按停止后，排着的下一条照样接上（R3-02）。视觉见 Figma `UmuhRkGShhFgNfXJaKD1ag` 第 729:3 页（A03–A37）。

## 用户决定（11-12 14:24、14:58，优先于设计稿）

- 回复进行中按发送，默认排队，不打断这一轮。
- 每行只有一个「立即发送」：停掉这一轮（停止来源 `follow_up`：不写停止汇报，不连带停手机 / 浏览器任务），用这一条重新开始。顺序靠拖动调。
- 11-17 起另有「插入」（设置项，M39）：回复进行中再发的话可以并进当前这一轮，不用等它结束；设置项 `reply.busy_send` = `queue`（默认）/ `steer`，`chat.stream` 的 `mode`（`queue` / `steer` / `interrupt`）按次覆盖，`interrupt` 等同立即发送。带附件的话也可以并入。机制见下面「并入当前这一轮」。
- 行上还有「编辑」「删除」，「更多」里放「移到新旁聊」。
- 按停止：这一轮停，排着的下一条接上。

## 一条入口

用户输入统一走 `user_input.take` → `queue_input` → `InputQueue.open` → `run_input` → `Agent.run_turn`。

1. `queue_input` 同时写入消息和 queued 记录，随后回 ack。
2. `open` 取下一条并同步占住会话。`Agent.run_turn` 在第一个异步步骤之前再次确认占位，同任务可重复占位，其他任务碰撞抛 `Busy`。
3. `user_input.run` 只调用 `take` 和 `result_of(message_id)`。会话忙时等属于自己的回合结束；并入当前回合的输入等该回合结果。
4. 用户可见会话的后台开轮经 `queue.submit` 入同一队列。任务、子代理、钩子的内部会话直接开轮，碰撞报错。
5. 一轮收尾释放自己的占位，再经 `open` 接下一条。清空会话期间释放队列挂起也调用 `open`。不保留 `run_queued` / `run_queued_once`。

`hybrid_inputs.status`：`queued` → `running` → `succeeded`（异常为 `failed`）。Web 在 `send` 内组装一次请求参数，忙时仅改变本地展示位置，消息编号与引用等参数不变。

## 正在跑的那一轮看不看得到

- 排着的（`pending`）不进那一轮的历史，也不进压缩；`chat.history` 的 `messages` 里也不含排着的，另给 `queue`。
- 轮到时把这条 `messages.created_at` 改成轮到的时刻，挪到历史末尾，模型看到的最后一条就是它，不是自己上一句回复。这条排过队（或中间有别的消息）就发 `delta.message_start{dequeued:true}` 和 `chat.queue.updated`，端上把它从排队列表挪到聊天末尾。
- 想马上回某条：`chat.queue.send_now`，排到最前并停掉这一轮，收尾时先接它。

## 并入当前这一轮（M39，界面上叫「插入」）

- **标记**：忙时发话选了 `steer`（`mode` 或设置 `reply.busy_send`），而且当前这一轮能接（可见回合、不在准备重启、会话归本机），这条照常入库、进排队列表，同时在排队行 `meta._run` 里记 `steer`（和那一轮的 `steer_turn`）；回执 `delivery:"steer"`、`steer:{target:{kind:"turn", id}, state:"queued"}`。接不了（正在跑的是投递 / 交回 / 续跑，准备重启，会话不归本机）就按排队，回执 `delivery:"queue"`、`steer:{state:"rejected"}`；被手机任务分拣接走的那一路不带 `steer`。
- **交付**：每个模型步开头（`_deliver_handoffs` 之后）`deliver_steers` 认领这些行：`hybrid_inputs` 由 `pending` 改 `delivered`（`rowcount == 1` 才算拿到，和「立即发送」、收尾接排队抢同一条只有一方拿到），`messages.created_at` 改成此刻（排在上一步的工具结果之后），`meta.steer = {turn_id, step, state:"delivered"}`，发 `message_start{dequeued:true, steer}` 和 `chat.steer.updated`，刷新排队列表；这一批后面补一条隐藏的运行时说明（`runtime:"steer"`，提示词块 `blocks/runtime/steer.md`，只描述事实）。
- **来不及**：这一轮收尾（接排队之前）还带标记的行去掉标记、留在排队列表，每条发一次 `chat.steer.updated{state:"queued_for_next_turn"}`，随后照常按排队接上。删掉待并入的发 `cancelled`。
- **状态词**：`queued`、`delivered`、`queued_for_next_turn`、`cancelled`、`rejected`。数据库不加状态值：`hybrid_inputs.status` 仍是 `pending / running / delivered / dropped`。
- **停止与重启**：并入后用户停止，并进来的消息和这一轮一起记 `meta.stopped`；`stale_stopped`、`tail.classify` 都不把 `meta.steer` 的消息算一轮的开头 / 没回答的输入；重启后按那一轮没做完恢复，不把并入的话当成新的被打断回合。`chat.retry` 对并入的话回 `not_supported`。
- `chat.queue.steer_now {message_id}`：把排着的一条标成待并入；会话没在回复等同马上发出。

## 排队记录带什么

开轮要用、但不该进消息 meta 的东西放在排队记录 meta 的 `_run` 里：灵感上下文 `extra_system`、是否进过排队列表 `queued`。附件、引用、灵感 id、`client_tz`、来源设备跟消息一起入库。编辑排着的那条时 `_run` 保留。

删掉还排着的消息（`messages.delete`）时，`drop_input` 一起删掉排队记录，轮到时不会按原文再写回来。会话已删时排着的不再开。

## 排队列表的行为

| 场景 | 行为 |
|---|---|
| 回复中发普通消息 | `chat.stream` 回 `queued: true`、`delivery:"queue"`，消息进排队列表，不画进聊天；`delivery:"steer"` = 标成待并入，`"interrupt"` = 等同立即发送 |
| 回复中发斜杠命令 / 群聊 / 新旁聊第一条 | 照原样发，不排队 |
| 一轮结束（含按停止） | Core 取排在最前的那条，发 `message_start{dequeued}`，端上把它从排队挪到聊天末尾 |
| 立即发送 | `chat.queue.send_now`：Core 把它排到最前并停当前这一轮，停完马上发它 |
| 编辑 | 字和附件只带回本地输入框，开始/取消不发 RPC、不暂停处理；按保存调用 `chat.queue.edit{message_id,text/items}`，成功才清草稿。原条已处理或移除则禁用保存并提示，保留文字和附件供复制，不自动重发。取消才丢弃本次草稿 |
| 删除 | `messages.delete`，不确认 |
| 拖动 | `chat.queue.reorder`；编辑中的那条不能拖 |
| 移到新旁聊 | `chat.queue.to_side`：这条（文字和附件）作为新旁聊的第一条发出，原会话里删掉 |
| 别的端改了 | `chat.queue.updated` 整份覆盖；编辑中的那条被处理 / 删掉时保留草稿、禁用保存并提示 |
| 这一轮恰好刚结束 | `chat.stream` 回 `queued: false`，端上按普通消息进聊天 |
| 没进排队（断网等） | 行上标原因，可「重试」或「删除」；正文超长的不留行，字回输入框 |

保存与领取共用已有 `DB.write()` 的锁和 `BEGIN IMMEDIATE`：`queue_edit` 在一个事务里读 queued 行及两张表的 metadata、条件更新 `hybrid_inputs`（`status='queued'`、rowcount 必须为 1）、更新 `messages`，提交后再通知和 kick。普通 `_take_input` 与并入 `claim_steers` 也在一个事务里读取正文、条件领取并交出内容快照，领取先完成就不能再保存。身份、顺序、引用、非编辑 metadata 不变，多端先后保存以最后成功者为准。旧客户端仅发 `editing` 开关回 `bad_request`，没有挂起或到期恢复机制；Core、Web、Android 同版交付，无数据库迁移。

## 去重：client_message_id

- 端上每条生成 `cm_<uuid>`，`[A-Za-z0-9_.:-]{8,128}`。Core 直接拿它当 `message_id`。
- 同一编号再发：不入库、不开回合，回同形状的 ack，另带 `duplicate:true`。旁聊不新建第二个，带原标题；还排着时带 `queued:true`。这个检查在建旁聊之前做一次，入库前再做一次。
- 编号被别的会话或别的角色占了，回 `bad_request`。
- 端上的做法：
  - 重发沿用失败那条的编号。
  - 收到 `delta.message_start` 按编号认领本地气泡，不按文字。同一句话连发两遍、别的设备发了同一句，都不会认错。
  - 重拉历史时，没发出去的本地气泡和它的附件留着可重发；历史里已经有这个编号（其实到了，只是 ack 丢了）就不再留。

## 压缩

会话空闲时也是先入库再压缩上下文。`maybe_compact` 出错只记日志，发 `delta.compaction_done{compacted:0, error:true}`，这一轮照常开，消息不丢。

## 转给在途任务（M46）

有在途的手机 / 浏览器任务时发的话和平时一样：空闲就起一轮，忙就按排队 / 插入处理，没有单独的分拣。主模型这一轮的上下文里有「在途任务清单」（`task_steer.context_text`，最近发起的排最前、没指明对象时的默认对象；每件带做到哪一步、此刻在问用户什么和问题编号）；话是不是给任务的由主模型看着它判断，转给任务用现成工具（`phone.use reply / stop`、`browser browse` 带 `task_id` / `browser stop`），不是给任务的就当普通聊天。

- 转成功时，触发这一轮的那条用户消息记 `meta.steer = {target:{kind:"phone"|"browser", id}, as:"steer"|"stop", state}`，状态变化发 `chat.steer.updated`；状态词 `queued`（排着、任务还没取）/ `delivered`（任务取走了）/ `queued_for_next_turn`（任务已收尾、话留给下一件）/ `cancelled`（任务被停，没交出去的话作废）/ `rejected`。`chat.history` 同样带 `steer`。
- `tail.classify` 不把带 `meta.steer` 的用户消息算作没回答的输入。
- 任务卡 `steps` 里的 `kind:"steer"` 步骤带 `as`、`state`，文字由端上按状态写。

## 重启

正在为它跑一轮（`running`）时 Core 停了：启动后 `resume_after_restart` 把它改回 `pending`（属于被自动续跑那一轮的记 `delivered`），有排着的会话照常 `kick`。编辑没有服务端状态。

## 界面

- 网页（Mac / Windows 同一份）：`components/QueueTray.tsx`。一条时不出标题；两条以上标题「排着 N 条」，可折叠。第一行操作常驻，其余悬停露出（触屏常驻）。手柄可拖，也可聚焦后按上下方向键挪。
- 安卓：`ui/ChatQueue.kt`。每行常驻「立即发送」，编辑 / 删除 / 移到新旁聊在「更多」和长按菜单里；左边手柄拖动，读屏有上移 / 下移。
- 只有附件的行写「N 张图片」（全是图）或「N 个文件」。编辑中的行高亮并标「编辑中」。
- 输入框按钮顺序：+、输入框、麦克风、发送、停止。回复进行中发送和停止同时在，发送 = 排队。

## 实现位置

- Core：`agent.py` 的 `queue_input` / `kick` / `_take_input` / `_run_input` / `queue_*`，`rpc.py` 的 `_take` 与 `chat_queue_*`。接口见 `proto/CONTRACT.md`「chat.stream」「chat.queue.*」。
- 网页：`lib/chat.ts` 的 `SessionState.queue` 与 `queue*` 方法，`mergeQueue` / `moveQueued` / `queueLabel` / `newCmid` / `keepFailed` 为纯函数（`test/chatQueue.test.ts`）。界面夹具 `test/queue-preview.html`。
- 安卓：`ui/QueueLogic.kt`（纯逻辑，`QueueLogicTest`）、`ChatViewModel` 的 `queue` / `editing` 与 `queue*` 方法、`ui/ChatQueue.kt`，编号与认领在 `ChatLogic.newCmid` / `claimIndex`。`SendGate` 不再有 `Busy`：以前回复中点发送什么都不做，消息被静默吞掉。

## 回复中的语音输入（T-390）

- 麦克风在回复进行中也能用，和停止键并排。
- 听写的字进输入框，不自动发；按发送就照上面排队。听的时候占位是「正在听…」。
- 安卓输入框有字时麦克风也留着（麦克风从发送 / 停止那个圆键里拆出来）。
- 输入栏从左到右：+、输入框、麦克风、发送、停止（停止只在回复中出现）。web/桌面看 `lib/voice.ts` 的 `micState`，安卓看 `ChatLogic.composerKeys`。
- 听着的时候按发送：先停止听写，框里已有的字照常发（进排队）。

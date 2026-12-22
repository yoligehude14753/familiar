# subagent：子 agent 的派遣、身份、能力边界、回报与嵌套

完整规格在 内部规格文档（未随仓库发布） §9。

## 它干什么
- 主聊天、旁聊把长的、多步的、能独立做完的活用 `subagent.spawn` 派出去；简单的自己做。task 要自足，共用背景每个 task 各写一遍。
- 子 agent 在独立会话里跑一轮，不能和用户说话；最后一条回复作为隐藏的 `[后台更新]` 交回父会话，父 agent 不轮询。
- 子 agent 拿不到发消息、设备、浏览器窗口、定时任务、目标、付款，也就碰不到任何会弹审批卡的工具。
- 最多两层：主会话 → 协调者 → 执行者。协调者的系统提示里有 `spawn_coordinator`（什么时候派、汇总由它负责），执行者有 `spawn_leaf`（不能再派）。
- 同时在跑的子 agent 有上限；单个跑超时会被取消，按失败交回；交回空结果也按失败处理。
- 子 agent 写给用户的文件放 `outputs/`，父会话这一轮回复结束时挂卡；不是这一轮写的用 `artifact.publish`，token 随报告带回。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| subagent.dispatch | prompt_block | prompts/blocks/shared/subagents.md | 派遣守则（主聊天、旁聊） |
| subagent.identity | prompt_block | prompts/blocks/subagent/who_you_are.md | 身份与拿不到的能力；`{{depth}}` `{{spawn_rule}}` |
| subagent.spawn_coordinator | prompt_block | prompts/blocks/subagent/spawn_coordinator.md | `{{spawn_rule}}`：还能往下派一层 |
| subagent.spawn_leaf | prompt_block | prompts/blocks/subagent/spawn_leaf.md | `{{spawn_rule}}`：到底了 |
| subagent.reporting_back | prompt_block | prompts/blocks/subagent/reporting_back.md | 回报方式 |
| subagent.task_directive | prompt_block | prompts/blocks/turn_directives/subagent_task.md | 每轮指令 |
| subagent.background_handoffs | prompt_block | prompts/blocks/user_chat/background_handoffs.md | 父会话怎么接 `[后台更新]` |
| subagent.handoff_in_flight | prompt_block | prompts/blocks/runtime/handoff_in_flight.md | 交回回合里同一会话还有在途的子 agent / 浏览器任务 / 后台命令：列出哪几项还没回来，不许说成没查到，回复里明说还在查 |
| subagent.policy | policy | prompts/policies/subagent.toml | 参数，见下 |

`agent.build_system` 按 `depth < max_depth` 选 coordinator 或 leaf 文本填进 `{{spawn_rule}}`。`subagent.spawn` 工具的下发层数也从这个 policy 现算（`max_depth - 1` 层及以上才有），运行时 `Subagents.spawn` 再按 policy 拦一次，三处同源。

**名额与时限（T-025，原则 15）**：一个会话名下同时在跑的满了，再派 / 续跑不报错，登记进内存队列（`Subagents.waiting`，先来先走），spawn / resume 回 `status=queued` + `position`，`subagent.list`、`/subagents`、运行中心（`runs.status` kind=subagent、state=queued）都看得到排第几；前面的结束（含还没开跑就被取消的）由任务 done 回调腾出名额。库里 status 仍是 running。时限用 `pam.run_clock.RunClock` 只计真正在跑的时间：模型门排队（`paused("queue")`，另记排队时长）、等用户批卡、协调者 `subagents.wait` / `procs.wait` 等它派出的下一层（`paused("wait")`）、等名额都停表；工作流一次运行是父钟、每步是子钟，所有在跑的步骤都停着时整次运行也停表。超时分两种交回：「做太久：真正在跑的时间超过 N 秒…（排队等名额的 M 秒不算在内）」与「排队太久：等算力名额等了 N 秒还没轮上…」。协调者等执行者时停表，所以执行者因排队晚开不会连累协调者超时。

超时：取消这一轮，并连带取消它派出的子 agent 和后台命令（同用户停止），不再往已判失败的会话交回。停下前已写出的文件照样登记成卡（卡建在可见会话），被连带取消的下一层的卡并到这一层，token 随失败交回带给父会话，不静默丢掉。交回文本只写标题和状态，不带内部 id。

`/subagents` 只列当前会话派出的子 agent（含再往下一层），不列别的会话的。

子 agent 写进 `outputs/` 的文件、用 `artifact.*`（create、create_letter、create_file、create_web_static、publish）生成的卡：卡都建在用户看得到的会话里，token 记进 `turn.published`，随交回结果写成“已挂成卡，会随你的回复显示给用户（不用再挂、不用抄写）”，父会话回复结束时挂上（模型没抄 token 也挂，抄了也只挂一张）。

## 参数（policies/subagent.toml）
| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|
| max_depth | 2 | 最多几层 | 1：子 agent 都不能再派 |
| max_children | 5 | 一个会话同时在跑的子 agent 上限，满了排队（先来先走）；0 = 不限 | 大：更多并行，更耗模型额度 |
| run_timeout_s | 900 | 单个子 agent / 工作流一步真正在跑的最长时间（排队、等批卡、等下一层不算）；0 = 不限 | 小：长任务更容易被截断 |
| queue_timeout_s | 3600 | 在模型门排队等名额累计超过这么久还没做完：停下，按「排队太久」失败交回；0 = 一直排 | 小：算力紧时更早放弃 |
| result_max_chars | 20000 | 报告存库与交回的最大字数 | 大：父会话上下文更长 |
| restart_resume_max | 1 | Core 重启打断在跑的子 agent 后，同一个最多自动续几次；0 = 不自动续 | 大：连续发版时多续几次，也多花模型额度 |
| restart_resume_max_age_s | 21600 | 派出超过这么久的不自动续，也不单独起交回回合 | 小：旧任务更早按失败收掉 |

**重启后**：`pam serve` 启动时调 `Subagents.recover()`。上次进程留下的 `running` 行，按深度从外到内：子 agent 行在原会话里接着跑一轮（隐藏输入说明被重启打断、已做的不重做、结果未知的对外动作不重做），结果照常交回；浏览器任务行、父会话已归档、父会话那一轮已经没了（定时任务 / 工作流会话，或上一层子 agent 没续上）、已续满次数、太旧的记 `failed`（error 写被重启打断）并按未交回通路交给父会话。上次已结束但没交回的近期行也补起一次交回。

## 来源
- 开源（改写复用，见 `THIRD_PARTY_NOTICES.md`）：Hermes@fcc26fb `delegate_tool.py`、`delegate_tool_progress.py`（MIT）；OpenClaw@6ee2a38 AGENTS 模板 Session Ownership、`docs/tools/subagents.md` 默认值（MIT）；grok-build@2bdd1d6a `subagent_prompt.md` 段序（Apache-2.0）。
- 自定：拿不到的能力清单按本仓库工具受众写；空结果算失败；max_children、run_timeout_s 是否需要是自定判断（取 OpenClaw 默认值）。

## 后台化、send/resume/close、预设类型（第一期 S1）

**后台化**（harness-exec-gap §2.2）：可见会话（main/side/feed/idea/goal）派出子 agent 后本轮照常结束，不等；结果以隐藏 handoff 交回——父会话忙时下一步 `_deliver_handoffs` 读到，空闲时 `handoff_ready` 另起隐藏 handoff 回合。不可见会话（子 agent 自己、task、workflow）保持等待行为（它的最后一条消息就是报告）。

**send**：给运行中的子 agent 补一条指示——排进收件箱，它下一步作为隐藏 user 消息读到；已结束的等同 resume。

**resume**：对 failed/cancelled/lost/已完成的子 agent 在原会话再跑一轮，结果照常交回。

**close**：取消子 agent（记 cancelled、不再交回）。描述里写"看起来慢不是关的理由"。

**预设类型**（H16）：`general`（不限）、`researcher`（只读搜索）、`explorer`（只读摸底）。定义在 `policies/subagent.toml [types.<name>]`（`allow`、`description`），代码里有同样内容的默认值。子 agent 的 `ctx.allow` 从类型的 `allow` 列表转成 frozenset，每次工具调用和下发时按它过滤。会话 `context.extra_allow` 可以在类型白名单之外只给这个会话另放开几个工具（`session_allow()` 合并）：现在只有主动提议前核实用它——那一步跑在后台 worker 会话里（`phone.use` 不给子 agent 受众），工具收窄到 researcher 白名单 + `phone.use`。系统提示里用 `type_note()` 告诉子 agent 自己的类型和限制。

## 怎么改
`~/.pam/design/blocks/subagent/<文件>.md`、`~/.pam/design/blocks/shared/subagents.md` 覆盖文本；`~/.pam/design/policies/subagent.toml` 改参数。

## 改完的效果
下一轮对话（或下一个派出的子 agent）起生效。

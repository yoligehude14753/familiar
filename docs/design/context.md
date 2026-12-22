# context：长期对话的滚动压缩与压缩前记忆 flush

完整规格见 内部规格文档（未随仓库发布） §3.10（M-FL-*、M-CMP-*）。

**触发阈值、切点、摘要格式、截断与全部数值参数以 [context-budget.md](context-budget.md) 为准**（按模型窗口和 token 计，2026-11-25 用户拍板）。本页只保留我们自己的机制说明，原来按字符的参数表已删除。

## 它干什么
- 主聊天是一条永续的对话。上下文超过窗口 80% 时，按 token 保留最近一段原文，前面的一段先做一次 memory flush，再用摘要替换，摘要以隐藏的“早前对话摘要”消息插回原位；`compactions` 表记首末消息。每回合结束检查、后台按闲时档压（一个会话同时只压一次，压缩中新来的消息不在区间内、不丢）；回合中途超了在发请求前同步压本轮之前的部分；`/compact` 手动。下一轮加 `after_compaction` 本轮指令：先看摘要和 todo，再读正在用的 skill 和连接器说明。
- flush：把要压缩的那段里值得长期留下的写进当天日记。与压缩是同一段对话、不同提示词与写回位置。flush 看得到当天已经记下的内容，不重复记；代码再按文字去一次重、丢掉疑似密钥和卡号；状态变化写成“更正：…（取代：…）”。flush 失败不挡压缩。
- 摘要：单号、链接、路径、ID、金额、日期逐字照抄；没做完的标“未完成”；不补原文没有的事；用对话本身的语言。结构与增量更新见 context-budget.md §7.3。
- 每轮请求怎么排（系统提示和工具定义跨轮逐字节不变，每轮现算的内容放在这一轮输入前面的「本轮上下文」里，压缩时允许前缀变一次）见 [prompt-prefix.md](prompt-prefix.md)。
- 主聊天和旁聊的“上下文管理”块：用到早前内容先找回原文；恢复或总结早前的工作之前先打开相关文件；`chat.read_messages` 往前翻到够用，缺的细节说出来。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| context.main_chat | prompt_block | prompts/blocks/user_chat/managing_context.md | 主聊天上下文管理（M-CMP-3） |
| context.side_chat | prompt_block | prompts/blocks/side_chat/managing_context.md | 旁聊版（M-CMP-3） |
| context.side_chat_scope | prompt_block | prompts/blocks/side_chat/this_chat.md | 旁聊与主对话互不可见（未改） |
| context.after_compaction | prompt_block | prompts/blocks/turn_directives/after_compaction.md | 压缩后的本轮指令（M-CMP-4） |
| context.compaction | pipeline_prompt | prompts/steps/compaction.md | 摘要任务（M-CMP-2） |
| context.policy | policy | prompts/policies/context.toml | 可调参数，见 context-budget.md §14 |
| memory.flush | pipeline_prompt | prompts/steps/memory_flush.md | flush 任务（归 memory 领域，M-FL-*） |

代码：`agent.maybe_compact`、`memory.Memory.flush`。

## 参数
见 [context-budget.md §14](context-budget.md#14-参数总表)。仍在本页语义下的开关只有 `flush.enabled`（默认 true，压缩前先 flush）与 `flush.include_today_diary`（默认 true，给 flush 看当天日记，不再截长度）。

## 来源
做法：摘要替换连续历史、压缩前 flush 只追加当天日记、专用模型；压缩后重读 skill 和 todo；借鉴 OpenClaw 的 flush 拒绝重放。阈值与摘要格式见 context-budget.md §2。

## 怎么改 / 改完的效果
`~/.pam/design/policies/context.toml` 写要改的键，下一轮生效；改 `steps/compaction.md` 只影响以后的压缩，已有摘要不变。窗口档位在 Core 数据目录 `familiar.env` 的 `PAM_CONTEXT_TIER`。

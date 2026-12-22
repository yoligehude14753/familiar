# 删除的连带与忘掉的清理

删一条消息、一段对话、一个定时任务或目标线程，或者用户让 Familiar「忘掉」什么时，跟着它产生的东西要一起处理，不能只删聊天行。实现在 `core/src/pam/datalife/cascade.py`，`sessions.purge_session` / `sessions.delete_message` / `tasks.remove` / `rpc.goals_delete` 调它。接口见 `proto/CONTRACT.md` 的 `messages.delete`、`session.delete`、`*.delete_preview`、`files.deleted`、`phone.runs.deleted`。

## 删之前：先停下和作废（T-095）

`cascade.halt(app, [会话及子会话])` 按顺序做下面几步：

1. 排着的输入（`hybrid_inputs` 里 pending 的）改成 `dropped`。`Agent._run_queued` 只认 pending，而且会话不在了直接返回，所以作废的话不会在回合结束后被接着回。
2. 名下的手机任务显式停掉：卡作废，`phone_use.stop` 由用户发起。这一步不靠「停止」回合时的顺带效果，已经在停的不重复停。
3. pending 审批按 deny 结案。
4. 正在跑的回合 `agent.cancel`。

之后每 0.1 秒看一次，直到没有回合在跑、也没有排着的输入。等的过程中又进来的输入照样作废。最多等 `HALT_WAIT_S`（20 秒），等不到回 `busy`，什么都不删，不留半删的孤儿行。手机任务只尽力停，不等它真结束（手机可能离线）。

删单条消息时不用 halt：这条所在回合还在跑时本来就回 `streaming`。挂在这条消息上的手机任务（`Run.message_id` 或 `Run.card` 的宿主是它）和待批卡（`approvals.message_id`）先停掉、作废。

删目标时要停的还包括 loop 正在跑的那一圈的内部会话（`cascade.goal_sessions`），删定时任务是它历次运行的会话（`cascade.task_sessions`）。

确认框里「还在做：…，删除会先停下和作废」那一行来自 `session.delete_preview` / `messages.delete_preview` / `tasks.delete_preview` / `goals.delete_preview`，条目由 `cascade.busy_lines` 按 Core 语言写好。

## 附件（T-093）

- 上传时端上把草稿所在旁聊的 `session_id` 带上（`/v1/uploads` begin 的 body）。没带的话，`chat.stream` 解析附件时由 `uploads.resolve(ids, session_id)` 补记归属。
- 要删的附件有两部分：被删消息的 `meta.attachments`，加上记在被删会话名下的上传（含没发出去的草稿）。
- 对每个附件，还有别的消息或 pending/running 的排队输入引用它就留着。否则删工作区文件、`uploads` 行、`cache/thumbs/<file_id>.png`，发 `files.deleted {file_ids}`。
- Android 收到 `files.deleted` 后删 `cacheDir/files/<file_id>`。Mac 壳的下载缓存按 `fileKey`（`<file_id>-<mtime>`）分目录，页面收到事件发 `file.evict {ids}`，壳删掉对应目录；存到「下载」里的副本是用户自己的，不动。浏览器不落盘，不用处理。

## 记忆（T-094，DEC-05）

删之前先给要删的消息拍快照：消息 id、正文、来源是这些消息的有效 claim（`source_message_id` / `turn_ref` / `evidence[].message_id`），以及人物页里提到正文出现过的名字的条目。

- 后台用 `memory_judge` 角色调一次模型（`prompts/steps/delete_forget.md`），返回要忘的 claim 编号和人物条目编号。不走 `pipeline.Workflow`，因为它会把步骤输出存进 workflow_steps，等于把删掉的内容又存了一份。
- 选中的 claim 走 `memory_source.retract(reason="deleted_chat")`，进记忆页「已撤回」，30 天内能恢复。
- 人物页条目没有逐条出处。被选中的条目从页里删掉，同时写一条 `status=retracted`、`prev_status=queued` 的 claim 记下原文，恢复时由整理重新并回人物页。
- 模型不可用或输出不是约定的形状（`{"forget": [...], "people": [...]}`，forget 必须是列表）时，一条记忆、一行人物条目都不动：记一行 warning 日志和 kv `forget_judge.skipped` 计数（11-20 起，原先是全部撤回）。没有事件循环的命令行路径不经模型，仍按来源撤回。
- 遗忘围栏（`memory_forget_fence`）和观察指纹围栏（`observation_fence`）已删表（08 遗忘修复）：被忘内容只靠禁用表 `forget_block` 的写入检查挡。

## 手机任务与云浏览器的过程文件（T-096）

统一一条规则，覆盖手机任务的最后一屏、轨迹、卡片快照，云浏览器的截图、窗口行和下载临时目录：

- 放在工作区外，不进版本记录。手机任务在 `<data_dir>/phone-runs/<run_id>/`，旧版工作区里的 `phone/` 启动时迁过去并从工作区删掉，工作区批量提交也排除 `/phone/`。云浏览器本来就在 `<data_dir>/browser/tasks/<task_id>/`。
- 只留最近 20 次、且不超过 30 天，两个条件都要满足。Core 上手机任务每存一次清一遍（按目录修改时间），云浏览器在建管理器和回收关闭窗口时按 `closed_at` 清，还开着的窗口不动。手机端 `PhoneTrace` 每新建一次清 `filesDir/traces`。
- 删对话时一起删：`phone_runs` 里已结束的行和对应目录，发 `phone.runs.deleted {run_ids}`，手机端收到后删 `filesDir/traces/<run_id>`。浏览器窗口还开着的先关，关完再删目录和行。
- 云浏览器下载单个最多 `MAX_DOWNLOAD_BYTES`（512 MB），超过的删掉不登记。截图和下载前看磁盘剩余，低于 `min_disk_gb` 就拒绝并告诉模型。

## 忘掉：登记表 + 各属主的钩子（T-098，M25）

聊天里「忘掉 X」（`forget.confirm`）、忘掉某人（`people.forget`）、记忆页删行（`memory.forget` → `Forget.cascade`）、整主题遗忘（`Forget.topic`）、删掉整个来源（`sources.forget`）、删会话 / 删消息（`purge_session` / `delete_message`）、删一台设备的数据（`device_purge`），都走同一个入口 `forget_run.run(app, ForgetScope(...))`。

**遗忘单元只编排，不再手写清单**：每张表怎么清写在登记表 `tables.py`（`on_hit` / `on_session` / `on_message` / `on_device`），通用的 `delete` / `blank` / `null` 由 `forget_run` 的执行器按规则生成 SQL；要特殊处理的表，规则写 `hook`，钩子放在表的属主模块里，签名统一 `forget(app, scope, cx=None) -> dict[层, 条数]`。新表登记时必须写清这几项，`test_table_owners.py` 和 `test_forget_run.py`（金丝雀）卡着：存原文的表忘掉之后全库搜不到原文，有会话列的表删会话之后全库搜不到会话号，备份包副本上跑和活库上跑同一份结果。

- 范围 `ForgetScope`：说法 / 整句文字 / 文字指纹、结论链、围栏里的来源消息、要删的会话 / 消息 / 附件、一台设备（连同 plan 点名的主键）、一个来源（数据源名 + origin）、忘掉的人。几个维度可以同时给。
- 事务：分批短事务，不做一个大事务。某个钩子失败，已提交的不回滚，失败的记进报告（表名 + 异常类型），后面的接着跑，整次遗忘可以重跑（钩子都是幂等的）。备份包副本用传进来的连接，由调用方提交一次。
- 返回：报告汇总成 `{层: 条数}`，层名不变（`changes` / `steps` / `proactive` / `events` / `phone` / `goals` / `skills` / `feed` / `diary` / `projects` / `people` …），结果卡和端上不用改。
- 删会话时 `usage` 行保留、会话号置空（用量总数对得上上游账单）；按会话存的键值前缀（`brief:`、`stop:`、`resume:`、`archive_told:` 等）由登记表的 `per_session` 一起删。
- 命中的几类，原来手写的清单现在落在各自属主：记忆条目 / 结论 / 证据 / 变化记录 / 纠正规则在 `memory_source`；工作流步骤、各类账里的原文列由登记表 `blank`；主动触发 / 工作单 / 已出的卡 / 发现条目、手机任务账（含过程文件）、动态提及和口味摘要、日记、项目现状和拉进来的目标、技能文件、人物和工作分组、聊天里留下的压缩摘要 / 待办 / 「忘掉」计划的说法，各在对应模块的 `forget` 钩子里；观察及其指纹围栏和原始文件在 `ingest.forget`。
- 「聊天里的原话」按设计不删，进围栏；会话表、消息表在登记表里是 `keep` 并写明原因。

之前的清单，现在按上面几类对应：

- 证据和变化记录：被忘条目自己的，以及别的条目变化原因里带着它原话的（「和 X 合并」）。
- 步骤记录（`workflow_steps` 输出）。
- 主动链路：没判的触发（含 `refs` 引用了被忘消息的）、排着的工作单（作废）和做过的工作单文字、已出的主动卡（标过期、清文字，含 `run_note`）和发现里的条目、主动记录的理由和 `fp_text`、事件表里的原文（`event.in`、`device.data` 等）。
- 手机任务账里的原话（换成占位）、过程文件（删目录并发 `phone.runs.deleted`）、付款订单要点。
- 目标 loop 每圈的说明。
- 技能：用户的技能（不含自带的）里写到这件事的行删掉，标题或说明就是这件事的整份删。`forget.plan` 的预览里列出命中的技能名。会话写 `skills/` 下的文件、审计写技能时都过一遍「不再记的话题」，命中就拒写 / 去掉那几行。
- 动态：「对话提及」里的原句（命中，或来源消息被围住）、口味摘要（命中就清，下次按反应重写）。
- 日记模块（`diary.db`）：写到这件事的句子换成占位。
- 「跟上你在做的事」：项目现状表里命中的项目删掉；拉进来的目标（`loop_cfg.origin = agent_history`）命中就直接删，连说明、时间线、loop 每圈的会话、目标工作区一起删。用户自己建的目标仍只报给用户，不自动改。删掉一个 AI 工具来源时，入库记录里存的会话标题、目录、文件清空（读到哪的位置留着，不会重读回来），由它理出的项目和拉进来的目标一起删。
- 补上的（M25）：审批的载荷、外发草稿、卡片内容、子 agent 任务和结果、工作流参数和结果、`hybrid_inputs` 排队的话、后台命令和输出、钩子的 prompt 和结果、浏览器窗口标题、普通「忘掉 X」命中的观察等，都按登记表清空原文列、保留行。

匹配用遗忘的说法（同 `forget.plan`，别人的名字先遮掉）；记忆页删行没有说法，按那一行和撤回条目的原文比，重合度不低于 `forget.sweep_overlap`（0.8）。

`forget.confirm` 之后同时屏蔽这个话题（R3-07），回复里加一句「以后也不再记关于这件事的了」。解除走 `memory.topics.unblock`；「不再记的话题」列表界面等原型（T-097）。

「忘掉这个人」先对每个名字过「说法太宽」（T-101）：太宽的名字不拿去扫，页照删、名字照进遗忘清单，回 `partial` / `too_broad`。

### 全文索引的旧词项和检索索引的重建窗口（数据层审查 #2）

- **删行只写墓碑，旧词项还在索引旧段里。** `memory_fts` 是普通 FTS5 表，内容表里存着整段原文，`messages_fts` 是外部内容表；删掉行以后，旧段里的词项（trigram）仍能定位原文，直到合并。原来遗忘收尾最多同步合 2 秒，大库合不完。现在不靠同步时间：遗忘收尾只在库里记一笔**索引欠账**（`storage.fts_scrub_pending`，值是每次欠账的编号），再由后台线程做增量全量合并（`merge,-N`，进度存在索引结构里，不用从头来），合完、检查点之后才按编号清标记。进程中途退出，下次打开库看到标记就接着合。`fts_hold()` 包住整次遗忘（含删会话时嵌套的多次遗忘），后台等遗忘安静 2 秒才开始，不和它抢库锁；合并后的 WAL 检查点走单独连接，不占库锁。一步合 32 页（备用服务器 线上库副本：1 页 257 s、8 页 92 s、32 页 17 s 合完；单步偶发 0.3–1 s 是收尾大段的写入，和页数无关）。
- **索引里的旧行本身就是原文。** 所以 `memory_fts` 登记了属主钩子 `pam.memory:forget`：遗忘当场（同步）按说法删掉命中的索引行、被忘人物页的行，以及对不上活数据的孤儿条目 / 结论行，再记索引欠账。
- **检索索引按新的源重建（`memory.reindex_pending`）。** 遗忘开始时和收尾时各写一次持久标记（值是编号）；`Memory._reindex_heavy`（M41，子进程里重建，同一时刻一个）在**提交前**读标记，重建成功返回后才按编号条件清（`kv_del_if`），之后若又来了新的遗忘，编号变了，标记留下。重建本身删掉的旧行也会记索引欠账。子进程抛错、进程重启：标记还在，启动时 `App.init` 的 reindex 接着做。凡把 reindex 改成异步 / 后台的人，必须保持这条：不能在没等标记清掉的情况下认为索引已干净。
- **载文本的键值也有属主。** `loop.last_told:*` / `loop.held` / `loop.handoff_projects`（`pam.loops:forget`，`last_told` 只清 `text`、保留 `at`）、`studying.topics` / `studying.leads_dismissed`（`pam.studying:forget`，话题缓存命中就整条丢弃，下次重算）；`first_screen.*` 是已下线的旧键，开库时直接删。
- **单条消息删除**清 `remote_calls` / `pending_remote_calls` 的结果文本（`on_message="blank"`，行保留：`rc_id` 是幂等键）。
- **没做**：聊天消息按设计保留（`on_hit=keep`），所以消息里的原话和 `messages_fts` 里对应的词项都在；外部内容表的 FTS 索引 `integrity-check` 通过，说明索引里只有活行的词项。

## 后台读聊天的地方排除被忘掉的（T-099）

点子、动态（取材、对话提及、口味）、主动消息（补位研究、追问、去重的已说过的话）、主动触发（点赞、「继续」）、目标记账、应用内搜索读聊天时都加 `forget.readable()`（不在 `memory_forget_fence` 里）。日记模块的 `PamSource` 直接在 SQL 里排除围栏、隐藏消息和后台会话（只取主聊天和旁聊）。应用内搜索的记忆摘录用记忆页的展示句，藏起来的边界细节和折起来的数字不露出，匹配仍查原文。

## 备份和导出包（T-100，DEC-58、DEC-140）

- 备份和导出包不再按遗忘重写，也不再记遗忘记录（kv `forget.ledger` 停写）。被忘的说法只存在禁用表 `forget_block`。
- 汇报照实说：「自动备份和导出包（N 份）里的同样内容会在后台空闲时一起删掉」。每日冷备在数据目录外删不到，只在这台机器有冷备（`BACKUP_DIR`，默认 `~/pam-backups` 里有 `pam-*.tar.gz`）时多一句「每日冷备里还留着，最晚 {日期} 后不再保留」。
- 导入导出包 / 恢复自动备份：禁用表 `forget_block`（隐私表）和忘掉的人与包里的取并集，换完后按禁用表跑一遍 `Forget.execute`（`forget_block.reapply`），把包里还带着的忘掉的内容删掉。重置同样保留这几样，不重放。

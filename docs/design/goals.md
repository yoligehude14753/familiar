# goals、tasks：手头的事、长期目标、追踪项和定时任务

## 它干什么
- 手头的事（todo）：三步以上的任务开始前列清单，同一时间只有一项在做；推进不了的标"卡住"；结果在消息里送到用户面前才算完成。不对用户提清单和工具名。
- 目标：建目标时一次只问一个问题，说清了就直接建；子目标只有一层；进展用一句"现在最有用的事实"写在副标题（momentum），有证据才改"有风险 / 落后"；用户说做完了或确认了才标完成，没有"暂停"。
- 追踪项（assistant_tracking）：替用户盯着的具体安排（订位、快递、行程、要提醒的事）。默认关闭（`tracking.enabled = false`），等目标页把追踪项和用户目标分开显示、夜间学习等管线只取用户目标之后再开。
- 定时任务（主对话）：先查有没有同样的任务；只建用户同意的范围；任务说明自成一体；时间说"大约"；改之前先读保存的说明、改完读回；"发了没有"看运行记录回答。
- 定时任务 worker：结果原样发进主对话，不加前缀、不播报；第一人称，开头先用半句交代来路（这是哪件事、怎么来的），再说结论，内部叫法（定时任务、跟进任务、本次运行、编号）不出现在话里；没有新东西就调 `pam.nothing_to_do` 不发；做不成一两句说清缺什么。来路是程序给的输入（`tasks._origin_brief`，按记录给、没有的那一行不出现）：他自己建的——什么时候、他当时那句话；Familiar 自己建的跟进——当时看到了什么、建它的那张工作单记下的来路、什么时候开始跟的；两种都带多久做一次（`tasks.cadence` 把排程写成平常话）。任务名、job_id、schedule_key 照旧不给（F02）。到点原话发出、不调模型的提醒（`reminder=plain`）不经过这一步。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| goals.goals_and_todo | prompt_block | prompts/blocks/user_chat/goals_and_todo.md | todo 规则 GT-T01–T09，主聊天、旁聊、投递回合共用；id 沿用旧名，现在只管 todo |
| goals.side_chat_todo | prompt_block | prompts/blocks/side_chat/todo.md | 旁聊差异 GT-S01：清单分开，结果送到这条旁聊 |
| goals.goal_support | prompt_block | prompts/blocks/user_chat/goals.md | 目标 GT-G01–G13，带 `{{goals}}` |
| goals.tracking | prompt_block | prompts/blocks/user_chat/tracking.md | 追踪项 GT-K01–K05，按 `tracking.enabled` 条件拼 |
| goals.todo_continue | prompt_block | prompts/blocks/runtime/todo_continue.md | 回合结束还有没做完的项时，隐藏续跑回合的输入（P2-4） |
| goals.policy | policy | prompts/policies/goals.toml | 可调参数，见下 |
| goals.design | doc | docs/design/goals.md | 本文件 |
| tasks.recurring_work | prompt_block | prompts/blocks/user_chat/recurring_work.md | 主对话里建和改定时任务 GT-R01–R11 |
| tasks.worker_identity | prompt_block | prompts/blocks/scheduler_worker/who_you_are.md | worker 身份 GT-W01 |
| tasks.detached_rules | prompt_block | prompts/blocks/scheduler_worker/detached_rules.md | 脱机规矩 GT-W02–W05 |
| tasks.run_ends | prompt_block | prompts/blocks/scheduler_worker/how_this_run_ends.md | 结果怎么写、何时静默 GT-W06–W12 |
| tasks.run_message | prompt_block | prompts/task_run.md | 每次运行发给 worker 的消息 GT-W13–W15 |
| tasks.run_until | prompt_block | prompts/task_run_until.md | 跟一件事的任务多带的一段：下次什么时候看、结束了怎么说、什么时候说 |
| tasks.run_note | prompt_block | prompts/task_run_note.md | 最近几次运行各看到了什么 |
| goals.bookkeeping_pipeline | pipeline_prompt | prompts/pipelines/goals_bookkeeping.md | 目标记账管线系统图（P2-3） |
| goals.bookkeeping_propose | pipeline_prompt | prompts/steps/goals_propose.md | 每块对话提议 update / close（追踪开着时加 create / reopen） |
| goals.bookkeeping_evaluate | pipeline_prompt | prompts/steps/goals_evaluate.md | 每个目标最多留一个操作 |
| goals.bookkeeping_pulse | pipeline_prompt | prompts/steps/goals_pulse.md | 每天最多一次按今天重写 momentum、关掉已了结的追踪项（追踪开着时）；这一轮记账已改过的目标不进 pulse |

另有一个自带 skill（REGISTRY 按 `doc` 登记为 `goals.skill`、`goals.skill_creation`、`goals.skill_guides`，路径相对仓库根；它不走 `~/.pam/design` 覆盖，由 `skills.py` 按种子哈希升级，见 B:relationships-skills。要改就改种子文件，Core 重启后工作区副本自动换新）：
- 类别：goals 表有 `category` 列（七类 id，可空），`user_goal.create` / `user_goal.update` 填，注入的目标带 `Category:` 一行，帮已有目标时读同一类 scaffold，不每次重猜。界面不显示。参考产品 客户端 `normalizeGoal` 没有 category（目标页七类只是聊天预填），这一列是自定，为的是 skill 选文件稳定。
- 工作文件（P2-2，依据 参考产品 工作区 `goals/<slug>/{GOAL.md,files/,hidden_files/}`）：goals 表加 `slug`（建时按标题定、改名不变，界面不显示；和现有目标重名、或工作区里已有同名目录（删掉的旧目标留下的）都加 -2、-3，所以同名新目标不会接着用旧目标的 GOAL.md 和学习笔记；标题全是 emoji、标点时回退为 `goal`；旧目标启动时按当前标题补，目录已在就照用，和夜间学习以前的目录一致，旧笔记不用搬）。用户目标建时按 locale `goal.file_template` 建 `goals/<slug>/GOAL.md`，同时建 `files/`（给用户的成品）和 `hidden_files/`（自己的草稿、中间数据），两个目录的用法 参考产品 原文未取证，按名字自定；三节：约束和偏好、了解到的情况、计划现状；追踪项不建。注入的目标带"工作文件"一行，`user_goal.create` / `user_goal.get` 返回路径；模型帮目标前先读、按节用 pam.edit 改。夜间学习的笔记和简报放在 `goals/<slug>/agent_notes/`、`goals/<slug>/briefs/`（B:studying 的现有结构；参考产品 是 `goals/briefs/<slug>/drafts/`，本项没改，迁移归 B:studying）。删目标不删工作区文件。`goals.goal_file = false` 时不建、不注入路径。
- 界限和偏好：写进工作文件的「约束和偏好」，description 里补一句（description 每轮注入，硬界限不靠模型去读文件），同时在时间线记一条。注入的目标另带最近 `goals.scope_updates` 条进展；更早的用 `user_goal.get` 读。
- `goals.goal_support` 建目标一段开头指向这个 skill。

拼装顺序（`prompts/__init__.py` 的 LAYOUTS；`*` = 由 `prompts.CONDITIONS` 按 policy 开关决定）：
- user_chat：… how_you_evolve → goals_and_todo → goals → tracking* → recurring_work → proactivity …
- side_chat：… relationships → goals_and_todo → side_chat/todo → goals → tracking* → recurring_work → taking_ownership …
- proactive_delivery：… relationships → goals_and_todo → presentations …（不拼 goals：主动消息那一轮程序不给建目标、建定时任务的工具，交回的那一轮照旧能建；相关目标从本轮上下文 `context/goals` 来）
- scheduler_worker：块序不变，只改块的内容。

## 参数（policies/goals.toml）
| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|
| todo.max_items | 25 | todo.write 一次最多几项，提示词 `{{todo_max_items}}` 同值 | 改小：模型要更早合并小步；改大：清单更长、占上下文 |
| todo.inject_finished | false | 已完成 / 已取消项是否注入下一轮 | 改 true：压缩后模型容易重做做过的事 |
| todo.continue_unfinished | true | 回合结束还有 pending / in_progress 项时起一轮隐藏续跑 | 改 false：模型停下来说"我先去查"之后就停在那里，等用户再开口 |
| todo.continue_max_chain | 3 | 用户没开口时最多连着续跑几轮 | 改大：本地模型更容易来回打转；改 0 等于关掉 |
| goals.max_depth | 1 | 子目标层数上限 | 改大：允许子目标再建子目标 |
| goals.relevant_limit | 3 | 每轮带全文注入的目标最多几个（钉住的、话里对得上词的在前，目标少时全给） | 改大：上下文更多、更长 |
| goals.brief_limit | 20 | 没带全文的其余进行中的目标各给一行（标题、进展、goal_id），最多列几个；这句话和哪个目标有关由模型自己看（G-08） | 改大：目标很多时上下文更长 |
| goals.momentum_logs_update | false | 改 momentum 时是否自动记一条"进度更新"时间线 | 改 true：恢复旧行为，时间线会多出重复条目 |
| goals.goal_file | true | 用户目标是否建 `goals/<slug>/GOAL.md` 工作文件、注入路径 | 改 false：了解到的情况和计划只能挤在 description 里 |
| tracking.enabled | false | 是否拼"追踪"块、是否允许建 assistant_tracking | 改 true 前先让目标页分区、管线只取 user_goal |
| tracking.inject_limit | 10 | "正在追踪"最多列几项；主动推送目标上下文同值 | 改大：提示词变长；改小：后开的追踪项模型看不到 |
| tasks.title_max_chars | 120 | 任务标题上限，提示词 `{{task_title_max}}` 同值；cron.add 超长报错 | — |
| tasks.max_retries | 2 | 失败后自动重试次数 | 改 0：失败不重试 |
| tasks.retry_base_delay_s | 60 | 第 n 次重试等 base × 2^n 秒 | — |
| tasks.last_result_chars | 1500 | 注入 worker 的"上次发给用户的结果"截多长 | 改小：判断有没有新东西的依据变少 |
| tasks.worker_can_stay_silent | true | worker 能否调 pam.nothing_to_do 不发消息 | 改 false：每次运行都发 |
| tasks.run_timeout_s | 1800 | 一次运行最长秒数，超时记 timeout 并按失败重试（A2:tasks-tracking） | 改小：长任务被截断；0：不限，卡住的运行一直占着 |
| tasks.auto_pause_after_failures | 3 | 连续几次计划运行（重试用完）失败 / 超时就自动暂停（A2:tasks-tracking）；恢复（手动或试运行成功）后重新计数；内置后台作业不自动暂停 | 改 0：坏掉的任务一直跑一直失败 |
| tasks.probe_interval_s | 21600 | 自动暂停后隔多久试运行一次（trigger=dependency_probe），成功就恢复（A2:tasks-tracking G2） | 改 0：不试运行，自动暂停后只能手动恢复 |
| tasks.probe_max | 4 | 自动暂停后最多试几次，都失败就停止试运行（暂停期间手动运行不重置次数）；0 同样不试运行 | 改大：一直坏的任务每隔几小时空跑一次 |
| bookkeeping.enabled | true | 是否建目标记账内置作业 | 改 false：目标只在聊到时更新，倒计时会变旧，追踪项不会自动关 |
| bookkeeping.schedule | hourly@50 | 读新对话的频率（pulse 每天最多一次） | 改密：更及时，模型调用更多 |
| bookkeeping.first_lookback_h | 48 | 第一次跑往回读几小时 | 改大：旧历史也补账 |
| bookkeeping.max_messages / chunk_messages / message_chars | 120 / 40 / 800 | 一次读几条、每块几条、每条截多长 | 块改大：一次提议看得更全，本地模型更容易漏 |
| bookkeeping.session_kinds | main, side, goal | 读哪些会话 | 加 task：会把定时任务运行过程也当对话读 |
| bookkeeping.max_ops / pulse_limit | 10 / 30 | 一次最多写几个操作 / pulse 看几个目标 | — |
| bookkeeping.ledger_limit / description_chars | 40 / 200 | 提议、评估看到的账本最多几条（按最近更新）/ 每条说明截多长 | 改大：判断更全，每块提示词更长 |

## 代码里让规则成真的地方
- `tools/goal/`、`tools/cron/` 等（原 `builtin_tools.py`，已按业务拆开）：todo 状态加 `blocked`；有 pending 或 in_progress 时恰好一项 in_progress，全卡住时允许没有；上限读 policy。`cron.list` 返回保存的说明；新增 `cron.runs`。`user_goal.update` 的 status 只给 active / completed（旧数据里的 paused / retired 照常显示）；`user_goal.create` 不再给 worker；`user_goal.update` 只收 title/summary/description/momentum/momentum_status/status（parent_id、source 不经模型改）；worker 的 `user_goal.update` / `add_update` 只能动所属目标，update 只能改 momentum / momentum_status，不能标完成；`cron.update` 也查标题长度；`todo.write` 的描述按 policy 现取上限。追踪关着时不能建 assistant_tracking。`pam.nothing_to_do` 受众加 worker。
- `goals.py`：建子目标、改 parent_id 都检查层数；改 momentum 是否记时间线读 policy。
- `agent.py`：todo 续跑：主聊天或旁聊的回合正常结束（不含被停、出错、步数用完、投递回合），清单里还有 pending / in_progress 项，就起一轮隐藏回合（origin=todo，块集用会话自己的，buffered：不亮工作状态，写出正文才整条出现，用户开口会抢占）。输入是 `runtime/todo_continue.md` 加上没做完的项；模型接着做并交付；在等用户、等别人的项标 blocked，之前没跟用户说过缺什么就说一次，说过了就不写正文（按不发处理，整轮移出上下文）。同一份没变的未完成项只提醒一次（kv `todo_nudged:<会话>` 记签名，真起跑时才记，会话正忙没跑就不记；清单做完或全卡住时清空），连着续跑最多 `todo.continue_max_chain` 轮。上一轮回复以问号结尾（在等用户回答）不续跑、也不记签名。回合末恰好有交回结果时先起 handoff 回合，handoff 结束（发了或 nothing_to_do）后再看清单。续跑的输入是中文模板，输出语言用 `output_language_system`（实例语言），和定时任务、主动投递一样；续跑真发出消息时形象出回复情绪（soul.toml 的 visible_origins / mood_only_origins 含 todo）。
- `goals.list(status, source=…)`：夜间学习的线索与 STUDYING 投影、点子的研究目标与归属只取 `source=user_goal`（P2-6 管线一侧）；feed 由另一会话负责，没改。
- 目标与追踪分开注入：`goals.relevant()` 默认只挑 user_goal（goal_id 钉住的那一项不看 source，任务属于追踪项时 worker 照样看到它）；追踪项由 `goals.tracking_context()` 列出，填"追踪"块末尾的"正在追踪"（`{{tracking}}`，最多 `tracking.inject_limit` 项）。主动推送的目标落后候选、目标停滞只看 user_goal；组稿和巡检的目标上下文用户目标在前，追踪项另起"正在追踪的事"一段。`user_goal.list` 工具和 RPC `goals.list` 可按 source 过滤。
- `agent.py`：`{{todo}}` 只注入没做完的项；`todo_max_items`、`task_title_max` 作为渲染变量传入；定时任务会话不把"已达到 N 步上限"拼进结果。
- `tasks.py`：task_run 只给触发方式（locale.py `task.trigger.*` 的中文值）、上次发出的结果、任务说明，任务属于目标时加一段目标标题与进展（`task_run_goal.md`）；worker 调 nothing_to_do 时不发消息，run 记 `nothing_to_do`（result 只存 reason，`tasks.runs` 给客户端时置空）；没写出结果（空正文或步数用完）记 failed 走重试；运行会话标题只是任务名，`sessions.list` 不列 task 会话；结果消息的 meta 不带任务名，`bot_message.title` 用助理名字；重试读 policy。
- 跟一件事的任务（有 `done_when`）：task_run 里拼 `task_run_until.md`，讲目的（他等的是结果）并把三件事交给模型判断——按这次看到的定下次什么时候再看、结束了一句话说清结果在哪要不要他做什么、什么时候说。代码只补它缺的输入：不改的话下次什么时候再看（只给时间，不给 schedule_key）；什么时候开始跟的、之前看过几次；最近几次运行各看到了什么（`task_run_note.md`，没发消息的取那次 nothing_to_do 的 reason）；一直没动静值不值得再跟由它判断，不值得就自己停掉并说一句，代码不按天数收；运行中 `cron.update` 不填 job_id 就是改这个任务自己（worker 的输入里没有 job_id），自己改的 interval 不密于 `tasks.background_min_interval_m`。想晚一点说 = 把下次运行改到那个时间、这次 nothing_to_do 记下，到时再说并 `cron.finish`，没有另外的延后机制。只有截止时间、没有结束条件的任务只带一行截止时间。
- `goals_bookkeeping.py`：内置作业 `heartbeat-goals-bookkeeping`（kind goals_bookkeeping，不进目标页）。window 读水位后的主聊天、旁聊、目标线程可见消息（隐藏回合、分叉复制的不算）→ 没有新对话且今天已刷新过就结束 → 按 chunk_messages 分块，每块一次 propose（引用 msg 编号）→ 代码按目标归组 → 一次 evaluate 每组留一条或都不要 → 代码校验：证据必须是这段窗口里的消息；用户目标只有引用了用户自己的话才 close，不经这里新建或重开；create / reopen 要 `tracking.enabled` 且有用户原话，同名的不再建；update 只改 summary、momentum、momentum_status 并可记一条时间线 → pulse（有写入或今天还没刷新时跑一次）：所有进行中的目标按今天重写 momentum，只关追踪项，用户目标不在这里关 → 一次写入，走完才推进水位。追踪关着时管线照样跑，只更新用户目标的进展。
- 语言：系统提示词和 worker 输入统一用中文写，英文实例靠 `output_language` 指令（locale.lang_instruction）决定输出语言，不另写英文版 task_run。

## 来源
按 brief 顺序查过，逐条出处写在规格 内部规格文档（未随仓库发布） 第 1、4 节和 REGISTRY 的 source 字段。
- 其他产品：grok bot 的 automation / multitask 提示（只在对话里建、改前读原文、不提内部 id、"只在 X 时告诉我"多数时候安静）。
- 开源（MIT）：OpenClaw 的无人值守运行约定、目标完成要对照完整目标核实、重复的事提议变成定时任务；Hermes 的 todo 只注入未完成项、cron 说明自成一体、cron 会话不再建 cron、没新东西就静默。都改写成中文规则，没有原样复制。
- 自定：momentum_status 三档判定、用户确认才算完成、手动"立即运行"一定要报、task_run 消息格式、追踪默认关闭及开启前提、全部 policy 键。

## 怎么改
- 改文本：改 `prompts/` 下对应文件；主服务器 上放 `~/.pam/design/<同名路径>` 覆盖，下一轮对话生效。
- 改参数：`~/.pam/design/policies/goals.toml` 只写要改的键。
- `pam design where goals.goal_support` 查当前生效来源。

## 改完的效果
- 主聊天和旁聊的系统提示多出"目标""定时任务"两段（追踪段要开关打开才有）；旁聊和主聊天用同一份 todo 规则。
- 时间线不再自动出现"进度更新（on_track）"；模型不能把目标标成暂停；子目标下不能再建子目标。
- 定时任务结果不再带任务名进入 worker 输入；盯梢类任务没变化时主对话里不出消息，运行记录显示"无事可做"；聊天里任务结果上方只留时钟图标，通知标题是助理名字，侧边栏不再出现任务运行会话。
- 目标副标题和时间线不再只在聊到时更新：目标记账每小时读一次新对话，每天最多刷新一次倒计时，追踪打开后会自动关掉已了结的追踪项。用户目标不在后台关：他说做完了，记账只记一条"说已经做完了，待确认"，下次聊到时问他确认再标完成（代码只能核对证据里有他的话，判断不了那句话是不是在说做完了）。后台关掉的追踪项不播庆祝（`goals.update(celebrate=False)`），对话里关的照常播。追踪开关关着时，记账和 pulse 都不碰追踪项。
- 每个用户目标有一份工作文件，助理把了解到的情况、约束和计划记在里面，帮这个目标前先读。
- 还没做的（要别的模块配合或用户拍板）：追踪开关（除 feed 外各处已分开 source；feed.py 三处 `goals.list("active")` 还会混进追踪项，开之前要 feed 会话改成 `source="user_goal"`）。见 内部规格文档（未随仓库发布）。

## 记账写回（T-028）

记账开跑时记下所有目标的 status、summary、momentum、momentum_status；模型几步做完写回时逐个字段比：开跑以来被别处改过（用户在目标页改了、主聊天里 goal.update 改了、另一轮记账写过）的字段按现在的为准、不盖掉，没被动过的字段照常写；关闭 / 重开要求状态仍是开跑时的样子。被跳过的目标记进 apply 结果的 `kept_newer`。进展（goal update 条目）是追加的，照常写；目标已删的什么都不写。


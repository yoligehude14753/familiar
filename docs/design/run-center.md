# 运行中心：并发与优先级统一在 Core 上

Core 里的「运行」——用户回合、手机任务、浏览器任务、定时任务、目标 loop、主动产出、摘要 / 读图 / 写动态——谁先跑、同时跑几个、模型调用谁先拿，统一在这里定。沿用 Mika 的做法（Apache-2.0，main@c8178d2）能抄就抄，Mika 没有的（模型调用优先级）自己补，补得尽量少。

分两块交：

| 块 | 内容 | 代码 |
|---|---|---|
| 一 | 模型门（按后端记名额、四档排队、用户当面插队、整后端退避）+ 并发上限收进一份配置 + 去掉「正在回复」+ `runs.status` | `core/src/pam/model/model_gate.py`、`policies/runs.toml`、`run_center.py`（`limit` / `status`） |
| 二 | Mika TaskCenter / ResourceScheduler / ResourceScope 的通用翻译，`phone_center.py` 改用它；资源：手机 App、第二块屏、云浏览器窗口、接管队列、模型名额 | `run_center.py` |

## 1. 三种用户

| | 只有云端 API key | 用朋友分享的算力 | 自己的服务器 / 本机推理 |
|---|---|---|---|
| 后端类别（`model_gate.kind_of`，与 no-caps 的 compute_kind 同口径） | `paid`：用户填的、不在局域网的地址 | `share`：走中继签名的来源 | `own`：平台、本机、局域网 |
| 模型门名额 | 后端写了 `concurrency` 用它，否则 `runs.toml model.paid_default`（8） | 朋友给的上限（`limits.concurrency`，席位模式 1），否则 `share_default`（1） | `concurrency`，否则 `own_default`（2） |
| 后台活的并发 | `runs.background`（3） | `runs.background_share`（1），并且留 `share_reserve_tokens` 给用户 | `runs.background` |
| 429 / 5xx | 整个后端退避，后台一起慢下来；用户当面说话照常发 | 429 同左；5xx 多半是中继或朋友那台机器的事，换下一条路，不整体退避 | 同左：推理服务重启时的 503 带 Retry-After 就照它等 |

没有任何地方写死机器名、端口、模型名：名额只来自来源配置（`[[providers]] concurrency`、设置里的来源、朋友分享的 limits）和 `runs.toml`。

## 2. 模型门（Familiar 自己补的）

Mika 是单机连云端模型，模型侧只有 429 / Retry-After（`ProviderAllowance.kt`、`ModelRouter.kt`），没有优先级。Familiar 一台 Core 同时跑对话、loop、主动、摘要，又常常共用一个推理服务，需要一层门：

- **一个门**：`LLMClient.chat` 里每次真正发请求都过 `app.llm.gate.run(provider, 发一次)`，名额按后端（provider）分别记。
- **六档**（`model_gate.USER / DELEGATED / SCHEDULED / EVENT / GOAL / IDLE`，依据 内部规格文档 `SCHED-IDLE.md`「谁在等，就按谁排」；`BACKGROUND` 是 `IDLE` 的旧名，对外的档名仍叫 `background`）：
  1. 用户当面说话：主聊天、旁聊、语音、动态线程里他发的话。各来源归哪一档只在 `core/src/pam/jobs/origins.py` 的发起方表里写一次（[background-auth.md](background-auth.md)），模型门、手机让路、审批出不出卡都读它。
  2. 交办的事（你这一次叫它去办的，唯一定义见 task-system.md）：他点了「好，去办」（`card_confirm`）；他让它去办的子 agent、手机操作器（`llm_proxy`）、浏览器任务、工作流里的 agent（系统 / 主动链路派出去的子项跟派它那一轮的档、不算交办；朋友借用本机算力不是你交办的，按朋友的请求封顶到点档，见下）；结果回来告诉他的交回回合（它是这件交办的最后一步）（`handoff`、清单续跑 `todo`、工作流交回 `workflow_done`，带着缓冲标记也算交办）；他点了「就这么办」的点子执行（`idea`）；答应过的提醒那一轮（主动投递里的承诺提醒、他建的「提醒我…」定时任务）。
  3. 到点的事：`schedule` 回合、它们派的手机 / 浏览器任务。
  4. 事件触发：别人发来的消息、订单和物流变化触发的主动工单和它的判断（调用端传 `tier=EVENT`）。
  5. 他开的目标：目标 loop 的一圈（`background=True`）。
  6. 闲时：Familiar 自己的常驻目标（`background="low"`）、记忆整理和摘要、历史回读、读相册、夜间学习、动态预写等管线，以及主动投递。最多占名额 − 1 个，留一个给前五档；排多久都不往前挪，档内先来先到。
- **来源 → 档只有一张表**：`core/src/pam/jobs/origins.py` 的 `TIER`（和 bg-auth 的发起方表是同一份）；模型门 `turn_priority`、手机让路 `phone_tasks.background`、运行中心都读它。调用方确定这一轮该排哪档时给 `run_turn(tier=…)`，优先于来源。
- **手机侧直接用模型门的档**：`phone.use` 开一件时记下这一轮的 `PRIORITY`（`Run.tier`），操作器调模型按 `Run.gate_tier`（至少交办）排，定时档及以下遇到用户的手机任务让路；重启接回的没有档，按来源查同一张表。手机排队放行时先放当面 / 交办的，再续上让过路的、再放后台的（`phone_center.next_ready`）。
- **排太久的往前挪**（R3-23）：事件和目标两档每排满 `runs.toml model.age_promote_s`（默认 120 秒）升一档，最多升到到点；当面、交办、闲时不升。有人等的调用排了 `model.log_wait_s`（2 秒）以上记一行日志：排了多久、进队时占着名额的是哪几档。不升到交办：积压时排久了的后台调用进队比手机那一步早，同档先来先到会排在它前面（11-12 手机首字 25–45 s）。
- **档位怎么来**：ContextVar `PRIORITY`。Agent 每一轮在自己的 task 里 `enter_turn(origin, …)`；手机 / 浏览器 / 工作流 / 管线用 `level` 或 `at_least` 显式设（从用户回合里派出去的子任务不再算「当面」）；都没设时按角色猜（对话类 → 交办，其余 → 后台）。
- **满了**：按档排队，同档先来先走。用户当面说话排最前：名额满了就撤掉在途的「后台」档里最晚开始、还没往外吐字的那一个（`preemptible=lambda: 还没吐字`；从哪档起能撤是 `runs.toml model.preempt_from`，默认 background——用户 11-11 定的只撤后台，交办 / 定时不撤；名额没满时一个都不撤），被撤的**排回原来的位置**（不排到本档最后），轮到了从头重做（`gate.run` 里循环），不丢、不报错；同一次调用最多被撤 `model.max_redo`（3）次，之后再轮到就不再能撤。**交办档同理（用户 2026-11-19 再拍板，改了 11-11「交办不撤后台」那一条）**：手机、浏览器、子任务这类用户交办的调用排到队头、名额被第 3–6 档（`model.delegated_preempt_from`，默认 scheduled 起往下）的在途调用占满时，自动让其中最低档、最晚开始、还没吐字的那个让路，复用同一套撤下 / 排回原位 / 重做 / `max_redo`，调用方不用改；没有能让的照常排队，朋友经中继来的请求（最高按第 3 档）不走这条。没有能撤的，自己的后端和付费 key 上当面照样放行（暂时多占一个名额）。**用户在等的统一最高两档（用户 2026-11-20「用户在等的直接 0 或 1 级，其他都得让路，没什么好商量的」）**：当面、交办（手机、浏览器、子任务）进门只数第 1、2 档的在途（`ModelGate.waiting_room`），第 3 档及更低的占满名额又撤不掉（已经在吐字，撤了白算）时交办也照样放行、暂时多占一个，和当面一致；不超总闸，用户在等的事自己之间仍按名额排；朋友分享后端不多占。代价：撤不掉时 GPU 短暂多一路并发，每路慢一点（自动降档按「实际速度 ÷ 该有速度」看活跃并发，不会因此误判）；`runs.toml model.waiting_overshoot = false` 退回占满就排。档位从来源推出：`model_gate.source_tier` / `serving(source)`（手机、浏览器、子任务至少交办档，系统发起的链路不被抬高）。变慢判定只用首字之后的解码速度，没有首字时刻的调用不当速度样本，排队时间从不进入。
- **后台让路（默认开：`runs.toml [admission] user_priority = 1` / `max_background_concurrent = 1`，口径由任务闸门经 `Admission.attach` 装进 `ModelGate.background_limits`）**：第 3 档及更低（到点、事件、目标、闲时）进门之前多问一句 `ModelGate.background_room`——用户当面的回合在跑时一件也不进（名额压到 0；这一轮说完 `wake_all` 立刻放，`Agent` 收尾叫 `Admission.user_turn_done`）；其余时候这个后端上第 3 档及更低的在途件数不超过 `max_background_concurrent`。第 1、2 档（当面、交办）不受它管；朋友经中继来的请求也不受它管（按分享名额与 `model.share_preempt_from` 管）。为什么在门上还要再拦一次：准入只管「放不放这件活开工」，已经放行的后台任务照样会调模型；单卡端点 4 路时每路只剩 27.8 tok/s，当面那句会被摊薄成三分之一。已经在吐字的旧后台调用撤不掉（撤了白算），这一件做完为止不再进新的。`ModelGate.status()` 的 `background` 一节给出上限、在途几件、此刻是否在让路。
- **总闸**（T-233）：所有后端合计在途不超 `model.total_max`（24，比连接池 `model.http_pool` 32 小），当面也受它管——到顶了当面在队头等，别的后端一放出名额先给它。朋友的分享不多占：名额满了当面在本机队头等，不把超额请求发过去被对方的并发上限拒掉（并发策略 §4）。等本机连接池空位超时（`httpx.PoolTimeout`）不算那条路故障：不冷却路线、不记后端退避，在同一条路上再排。
- **规则出处**：内部规格文档（未随仓库发布）（用户 11-11 20:2x 拍板）。
- **退避**：沿用 Mika 的做法 `core/agent/RetryPolicy.kt` 逐项翻译成 `RetryPolicy`：一时的故障 = 429、5xx、连不上（另加 408 / 409 / 425）；带 Retry-After（秒数）就照它等，上限 `retry_after_cap_s`；否则 `ceiling = min(max_backoff, base·2^n)`，等 `ceiling/2 + ceiling/2·jitter`。和 Mika 不同的两处：503 带 Retry-After 也认；连续出错次数记在**后端**上而不是每次调用自己数——几路同时撞上同一个后端时一起拉长，后端在退避期间除用户当面说话外都在门口等。这就是「所有后台调用一起慢下来」，防止几个会话同时把推理服务压垮。
- **让路只有一处**（T-232）：「开工前 / 两步之间等前台」都走 `app.background`（`wait_clear` 有上限、`step_yield` 无上限、`model_call` 开工前等或抛 `Yielded`）——loop、主动消息管线、动态的 polite 管线（累计上限 `goals.toml background.polite_max_wait_s`）、记忆每轮之间、观察摘要、主动产出研究与制作之间，判断都是同一个 `user_busy`，参数各自带。**进行中的调用他开口时撤不撤只归模型门**：以前后台闸和 polite 管线一见他开口就撤掉在途调用（不看名额、连 loop 的定时档也撤），现在只有模型门在名额满时撤后台档。
- **例外：首屏生成一开口就撤**（`model.preempt_on_user`，默认 `["feed", "first_screen"]`，按管线的 workflow 名认）：首屏写动态、首屏补写示例这类只为首屏服务、可以重做的后台生成，他一开口就撤（不看名额满没满，所有后端一起），撤下的等他这一轮说完（最多 `model.eager_wait_max_s` 600 秒）再重做，开工前也先等他说完；同样受 `max_redo` 管。原因：本机一块 GPU 能同时跑两个请求，名额没满不撤时他的第一句回复会被拖慢（首屏写第一期动态时首字实测 31.9 s，撤掉 4.8 s）。其余后台照上一条。`own_default` 不变。
- **主动产出的核实和动手也在步间让路**（T-227）：`proactive_work._worker_turn` 的回合带 `background="low"`（档位仍由 `tier` 定：他这边的事引出的单按主动链路档 `PROACTIVE` = 第 3 档，其余 `IDLE`），每一步调模型前 `step_yield`，他说完从这一步接着做、前面拿到的工具结果都在；停着的时间记在回合状态 `yielded_s`，不算进 `check_timeout_s` / `act_timeout_s`。它派的手机任务调模型跟这一档，手机上仍算后台（`Run.background`：定时档及以下），遇到他的手机任务让路。
- **主动消息链路整条第 3 档**（用户 11-13「系统的或者说 app 主动发起的任务优先级都低，都低于用户的，在 3 以下」）：`origins.PROACTIVE = SCHEDULED`。强信号（`proactive_triggers.STRONG_KINDS`：别人发来的消息、订单、日程、他的反应）的判断、它引出的工作单（管线步骤和核实 / 动手回合）、主动投递回合（`Proactive.deliver` 不给 `tier` 时）都按它排；回合里派出去的子任务（`INHERIT` 跟着这一轮）、浏览器 / 工作流 agent 步骤（`at_least(DELEGATED)` 取较低的）、手机任务（`run.tier = PRIORITY`）都留在第 3 档，不被抬到交办、也不掉回闲时。1、2 档只留给用户本人直接发起和交办的事（答应过的提醒那一轮按交办，R3-23，不变）。弱信号判断、补位研究、compose、记忆整理、常驻目标照旧闲时档。来源表 `origins.TIER` 里 `proactive` / `proactive_work` 仍是闲时档——手机让路、审批出卡按来源判，不跟着升；档位只在调用处显式传。
- **接着做的回合和重启接回的手机任务照原档**（同上 11-13）：每轮把实际档位记在输入消息 meta 的 `tier`（`Agent._loop`），重启 / 交接后替被打断的那一轮接着做（`run_restart_resume`、`hybrid._recover_interrupted` / `_resume_cloud`、子任务重启续跑）由 `Agent.resume_tier` 读回来按它排——来源仍是 chat（审批、在不在场不变），用户的仍是 1、2 档，系统发起的不再被默认来源抬成当面；手机任务把派它那一轮的档记进 `phone_runs.params._tier`，重启后 `_adopt` / `_restore_queued` 取回（不下发手机），旧账没记的照旧按来源兜底。
- **交回回合谁派的跟谁**（用户 11-13 拍板）：子任务 / 后台命令 / 手机任务 / 工作流做完交回发起的对话，那一轮按每件结果派出时的档排（`origins.handoff_tier`）——用户本人或交办派的（用户当面档、交办档）交回按交办档，系统 / 主动链路派的（到点档及以下）交回到点档；一批混着取最高优先，上限交办；没记档位的旧结果按交办。派出档：子任务看它会话里输入记的 `tier`，后台命令记在 `procs.items[*].tier`（只在内存，重启后恢复的按交办），手机任务看 `Run.tier` / `phone_runs.params._tier`，工作流记在 `wf_runs.meta.dispatch_tier`（直接写和经 `comm.deliver` 投递两条路都读）。来源仍是 handoff / workflow_done，审批照旧。

## 2.1 算力共享（同一个门）

- **分享方这台 Core**：朋友经中继来的请求（`compute_share.forward`）和自己的请求进同一个模型门，**同一档平等、先来先到**——档位来自接收方随请求带来的 `pam_tier`（接收方 `LLMClient._once` 给签名来源的请求体加上，中继 `relay/share/worker.js` 原样转），朋友当面 = 自己当面、朋友交办 = 自己交办，依此类推。老版本接收方或旧中继不带时按交办。「分 N 个并发」是朋友最多同时用 N 个（forward 开头的并发检查，share3 在改不限量方式的「1 到名额一半」，读 `model_gate.capacity_of`），不是保留给朋友的；分享方当面说话时按上面的规则撤下朋友的后台请求，朋友那边只是稍慢、不报错；撤下时 forward 往朋友那端发一块顶层带 `pam_notice`「分享方正忙，稍后继续」的空 chunk（`model_gate.ON_PREEMPT`），接收方怎么显示由 share3 接。
- **接收方这台 Core**：朋友的分享是一个模型后端，名额 = 分享给的并发（`model_sources.share_concurrency`：席位 1，否则 `limits.concurrency`）；本机几件事同时要用时在本机按四档排队，不把超额请求发过去再被拒。用算力的先后（自己 > 朋友 > 付费）归 no-caps 的 `compute_kind.background_chain`；算力类别的判断模型门和它共用 `compute_kind.provider_kind`。
- **只有朋友算力时，闲时的活不用它**（用户 11-13：新 Core 只有朋友算力，15 分钟里整理、目标、主动发了 23 个请求、171k token，他的第 2 句话拿到「朋友的共享正忙」）：
  - 闲时档（第 6 档：记忆整理和摘要、Familiar 自己的常驻目标、历史回读、读相册、动态预写、弱信号判断、补位研究）**不走朋友的路**：`llm.idle_now()`（`PRIORITY` 明确设成闲时档；没设档、按角色猜成后台的不算，免得端上点按钮直接调的那类没反应）时，`LLMClient.candidates` 去掉只有签名路的候选、`chat` 去掉候选里的签名路；一个不剩就报 `share_reserved`（主动工单的「等算力」认这个类型，不算出错）。有自己的模型就走自己的，只有付费 key 的照 `bg_paid` 开关。
  - 开工前就不开：`Background.busy_ahead()` 在只有签名路时回 `share_only`（`idle_share_only`，只看配置不联网），常驻目标、记忆整理、观察摘要都问它，不开新的、不留运行记录。
  - 第 3–5 档（到点的和主动消息链路——判断、工单、投递回合，事件触发的其余工作，他开的目标）照旧能用朋友的（用户 11-11 的「自己 > 朋友 > 付费」不变；主动投递回合 11-13 起从闲时档升到第 3 档，因此也会用朋友的），但**朋友的分享上当面优先**：用户当面说话进门时，这条分享上在途的事件档及以下（`runs.toml model.share_preempt_from`，默认 event，最低只能写到 scheduled）**不看名额满没满全撤**，撤下的排回原位重做（最多 `max_redo` 次），撤的请求由 `_share_cancel` 告诉中继停掉分享方那边的那次。原因：中继按分享方**所有朋友合计**（`max_shared_concurrency`）排队，本机名额没满也可能轮不上。到点的、主动链路（同是 scheduled）和交办的默认不撤：要让当面在朋友分享上也撤主动链路，把 `share_preempt_from` 写成 `scheduled`（会连到点的一起撤）。
  - 中继上的档名：主动链路发 `scheduled`（`model_gate.wire_name`），新老分享方都认；事件 / 目标两档仍发成 `scheduled`（老版本分享方不认这两个名字，会按交办排）。分享方认不出的档名按交办（`tier_of` 的默认，不报错）。
  - 代价：被撤的那次已经发出去的输入，分享方那边多半按输入计了，记在这个来源的用量里（`_usage(preempted=…)`）。他自己点的整理（manual）按交办，照旧能用朋友的。
- **待部署**：中继转发 `pam_tier` 要重新部署 share 中继（`relay/share/DEPLOY.md`）才生效；之前分享方把朋友的请求都按交办排。
- **朋友端提示**（share T-267）：接收方 `LLMClient` 读到流里的 `pam_notice` 就经 `WAIT_NOTE` 把原话写到这一轮的 `agent.status.note`（前台状态行、后台面板都看得到），出字后收起；分享方本机名额满时 `forward._wait_slot` 也用同一种空块写「前面还有 N 个请求」，排队等空位而不是回 429（最多 60 s）。

## 3. 并发上限收进一份配置

`core/src/pam/prompts/policies/runs.toml` 是唯一一份；用户在 `~/.pam/design/policies/runs.toml` 覆盖，改了下一次用到时生效。原先分散的六处：

| 原先 | 现在 |
|---|---|
| agent.py：不同会话各自并行、没有全局上限 | 回合本身不设上限（同一会话一个回合不变），但每次模型请求都过模型门：`model.*_default` / 来源 `concurrency` |
| tasks.py `Scheduler` 的 `Semaphore(2)` | `runs.scheduled`（用户的定时任务和提醒）/ `runs.scheduled_background`（Familiar 自己的内置作业和自建跟进，单独一组，长作业不推后提醒） |
| goals.toml `[background] max_concurrent / share_concurrency / share_reserve_tokens`（loop 分支），proactive_work.toml `max_concurrent / share_concurrency` | `runs.background` / `runs.background_share` / `runs.share_reserve_tokens`（`app.background` 一处读，proactive_work 跟着它） |
| ingest/summarize.py：pool 的 25%、`images.concurrency=2`、`[share]` | `runs.summarize` / `runs.images`，共享算力时 `runs.background_share` |
| workflows.toml `max_parallel=4` | `runs.workflow_agents` |
| phone_center.py `DEFAULT_MAX / HARD_MAX / MAX_LIVE` | `phone.default_max / max / max_live` |
| llm.py 连接池 `max_connections=32`（隐藏的总上限） | `model.http_pool`，另加模型门总闸 `model.total_max` |
| compute_share `DEFAULT_SHARED = 3`（分享方所有分享合计） | `runs.share_host`（config.toml `[compute_share] max_shared_concurrency` 仍可按机器改） |
| subagent.toml `max_children = 5`（只按会话） | `runs.subagents_per_session`，另加整个 Core 的 `runs.subagents`（12） |
| 后台命令（exec 转后台）不限个数 | `runs.bg_commands`（8）：满了只拦转后台——新命令照样在前台跑（不按 `yield_ms` 早转后台，等足 `exec_timeout_s`），还没完才停下、交回已有输出；前台不被后台卡住 |
| 搜索：后台和用户共用一份冷却、后台不限并发 | 冷却按档分开记（后台撞上的只冷却后台及更靠后的档，当面撞上的大家一起避开），后台档同时 `runs.background_search`（2）次 |

compute_share 朋友那边「每人 1 个、整个席位几个」是**出借方**的上限，留在出借方；借用方这边把它读成这个来源的 `concurrency`，模型门按它排。

## 4. 不再回「正在回复」

`chat.stream` 遇到这个会话还有一轮在跑时，原先只有 hybrid 本地模式排队，其余回 `busy`「正在回复」。现在一律沿用 Mika 的做法 `FollowUpQueue.deferOrStart`：消息照常入库（`queue_input`），正在跑的那一轮下一步就读到；没读到的，那一轮结束时（不论怎么结束）接着起一轮回它（`agent.run_turn` 收尾 → `_run_queued`，同一会话按先后）。主动消息的投递回合同样排在用户这一条前面跑完，不会再让用户看到「正在回复」。

## 5. 可观测：`runs.status`

只读 RPC，见 `proto/CONTRACT.md`。**行只有一份：`jobs_ui`，读 `pam.jobs` 登记表出行（`jobs/ui.py`）**——M44-e 起旧的 `runs` 列表和它的拼装（直接读回合表、后台位、`task_runs`、管线表、闸门票）已删，运行中心 / 「Core 闲不闲」（`run_center.live`、`deps_status.idle`）都只读登记表；各 owner 在起 / 状态变 / 收的地方原生登记（`jobs/native.py`，整理管线整次的一行在 `pipeline.Workflow` 起止处登记，阶段是流程名、人话在 locale 的 `job.pipeline.<流程名>`）。同时给出模型门每个后端的名额、各档在途 / 排队、退避剩几秒、被撤重做次数，以及 `gate`（闸门容量与在办 / 排队数）、`failed`、`envs`。Web「后台在做什么」弹层和 Android 后台页只读 `jobs_ui`（不再回退 `runs` 或 `background.status.running`），打开时每 3 秒刷新。扫描器 `ci/contract_scan.py` 的 R1 守着这一点：基线 `retired_returns` 登记 `runs.status: [runs]`，端上任何绑定到该调用结果的变量再读 `runs`（或接口里还声明它）都会报。

**统一行（原 `jobs.ui.rows`，M44 起一律在线）**：每个 job 一行，类 / 阶段 / 状态说明 / 调序小字 / 能做的操作都由 Core 按实例语言写好；排着的闸门票的「为什么在等」由闸门写（模型正忙 / 在办的已到上限）；「生成卡片」汇总成一行（在做几个 · 排队几个 · 等模型几个），点开才是逐条，逐条有 先做 / 往后放 / 取消（`runs.reorder`、`runs.stop`）；总暂停时排着的后台活写「已暂停」；交办的子项带着它的交办根（`parent`）。各端：web 和 Android 读 `jobs_ui`；macOS（WKWebView）和 Windows（Electron）加载同一份网页，随 web；iOS 没有运行中心页。

## 6. 测试

- `core/tests/test_gate_tiers.py`（四档归属、排久升档、手机侧档位）、`core/tests/test_gate_yield.py`（名额没满不撤、撤下排回原位、重做上限、loop 不撤、总闸、朋友分享不超额、连接池超时不冷却、上限都在 runs.toml、搜索冷却按档、后台搜索并发）。
- `core/tests/test_model_gate.py`：按档排队、同档先后；用户插队并撤掉最低档、被撤的重做；已吐字的不撤；外部取消不算被撤；503 + Retry-After 整个后端退避（后台等、用户不等）；连续出错拉长且只记在出错的后端；RetryPolicy 翻译；回合来源到档位；名额来自来源或类别默认。全部是假后端，不连任何推理服务。
- `core/tests/test_run_clock.py`（T-025）：排队 / 等待停表并另记排队时长；所有步骤都停着整次运行才停表；`within` 不把排队算进时限、做太久和排队太久分开报；模型门排队时调用方的钟停着；子任务名额满了排队不报错、给出排第几、运行中心列出；超时交回以「做太久」开头。
- 压测只能用假后端或 GPU1 上隔离的测试实例，严禁压线上推理服务。

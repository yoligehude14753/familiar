# loop：目标的持续推进

## 它干什么

有些事不是做一次就完的：盯一单快递直到签收、把相册一点点整理完、持续把用户画像补全。这类事要的是「一圈一圈往前推，每圈记得上次做到哪」。Familiar 把这个能力放在**目标**上，叫 loop：给一个目标开 loop 之后，Familiar 在后台一圈一圈推进它，每圈对照结束条件 → 做下一步 → 把做到哪写回 → 定下次什么时候醒，直到结束条件达成、用户叫停、或者它自己判断做不下去停下来。

**定时任务原样保留**，两样东西各管各的：

| | 定时任务（cron） | 目标的 loop |
|---|---|---|
| 是什么 | 到点做一次，做完这次就完了 | 一件要推进到做完的事 |
| 有没有做完的那一天 | 没有（「每天早上给我搜集 XX」「到点提醒我」） | 有，或者是「一直做到你叫停」 |
| 记不记上次做到哪 | 不记，每次从头做 | 记（工作状态），每圈接着上一圈 |
| 下次什么时候跑 | 建的时候定死的时间表 | 每圈自己定：马上接着做 / 过一会儿 / 等新东西来 |
| 在哪看 | 定时任务页（不变） | 目标页 |

模型怎么分：**有没有做完的那一天、要不要记住上次做到哪**。都没有 → `cron.add`；有 → `goal.loop_start`。模型自己顺手建的轻量跟进（`tasks.track`，带 `done_when` / `object_key` / `until`）照旧走 cron，不动。

## 一圈是怎么过的

1. **什么时候醒**（三种推进方式，可以并用）：
   - 到点：`loop_next_at` 到了（固定节奏 `every`，或上一圈自己定的时间）。
   - 接着做：上一圈说 `now`，或步数用完没做完，隔 `continue_gap_s` 秒马上再来一圈。
   - 来了新东西：`on_new` 里列的来源（`observations.source` 前缀）有新内容，或等的事件到了。事件来时立即叫醒，另有每 `new_data_poll_s` 秒一次的兜底查库，事件漏了也不会一直睡。没有新东西不空跑。
2. **过闸**（见下节）：总暂停、前台在用、并发满、共享算力不够时这一拍不开工，留到下一拍。
3. **做**：新开一个内部会话（`kind=task`，挂在目标下，块集 `goal_loop`），输入里带上：结束条件、上次写回的工作状态、最近几圈的记录、这次为什么醒。模型用和主聊天一样的工具做事。
4. **收尾**：模型调 `goal.loop_save` 写回工作状态（做到哪、下一步、游标、试过走不通的路），调 `goal.loop_wake` 定下一次；结束条件达成就调 `goal.loop_finish`。没存状态的补一次两步的提醒回合让它存。
5. **记一笔**：`goal_loop_runs` 一行（为什么醒、结果、做了什么的一句话、用了多少 token）。

一圈的结果：`succeeded`（做完这一圈）/ `partial`（步数或时间用完，状态已存，下一圈接着做，**不算失败**）/ `quiet`（看过了没有新东西）/ `failed` / `cancelled`（被重启打断）。

## 工作状态

存在 `goals.loop_state`（JSON）：`{progress, next, cursor, tried, notes, blocked}`，外加系统记的 `round`、`updated_at`。系统预设目标按工作段分开存：`{segments: {段名: {...}}}`。上限 `state_max_chars`。

为什么存库不存文件：每圈都要读写、界面要显示、重启要恢复、要和「下次什么时候醒」在同一个事务里改，库里一行比工作区里一个文件稳；目标工作区的 `GOAL.md` 和文件照旧是给模型和用户看的长材料，不放游标。

## 停下来的几种情况

| 情况 | 怎么判 | 之后 |
|---|---|---|
| 做完了 | 模型调 `goal.loop_finish` | `loop=finished`，结果发给用户，目标记一条「待确认」 |
| 到期 | 过了他定的 `until`。没写 `until` 的「一直做」不按开了多久停（原来开满 30 天要他续，G-04 删）：开始时间和他最近一次提到它写进每一圈的输入，开了很久、他很久没提、看不出还要不要接着做时由那一圈问他一次并停下等他（`loop_tell` + `blocked`）。暂停、卡住、出错的 loop 过了 `until` 一样停 | `finished`（deadline），说一次；之后可以「重新开始」 |
| 目标结束了 | 用户把目标标完成或不再追踪（`goals.update status=completed/retired`，或对话里 `goal.set_status`） | 和它挂在一起的一起结束：loop（`finished`，`goal_done`）、绑定的定时任务、在跑的自动推进计划、没完成的子目标（递归）；完成提示里列出结束了什么。目标重新打开不自动恢复，loop 卡给「接着推进」（op=start，沿用原来的设置和工作状态） |
| 没进展 | 这一圈「做到哪」和游标跟上一圈一样，或者它自己在 `loop_save` 里写了 `blocked`（卡在哪），记一次；真往前走了一步就清零。连着几次写进下一圈的输入（「做到哪」已经连续 N 圈没变），是在等外面的事、该换一条路、该问他还是该收尾由那一圈自己判断（`blocks/goal_loop/how_this_round_ends.md`）；程序只留防打转的保险：到 `stall_stop`（20）次停下。卡住（`blocked`）的那一圈它还调了 `loop_tell` 要告诉用户 → 当场停下，那一条就是唯一的一条（再试也是一样，等他出手；实测过不这样会连说三遍：卡住时说一次、下一圈又说、停下时代码再说）。没说卡住但状态没变的圈，同一个情况的 `loop_tell` 只送一次。只比「做到哪」和游标，不比下一步和试过的路：卡住时这几样每圈都会多写一点，算进来就永远判不出卡住 | `stalled`，在对话里说一次卡在哪，之后不再说；用户可以恢复 |
| 连续出错 | 出错后按 `fail_base_delay_s × 2^(n-1)` 退避重试，连续 `fail_stop` 圈 | `failing`，说一次 |
| 用户暂停 / 停止 | 目标页按钮，或对话里让模型调 `goal.loop_pause` / `loop_finish` | `paused` / `finished` |

恢复（resume）只对 `paused` / `stalled` / `failing` 有效；他能开几个持续推进不设上限（G-03，同时跑几圈由后台并发位和排队管）；已结束的走 start（重新开始），开始时间从那天重新算。改设置（目标页「修改持续推进」、op=start 对已开着的 loop）只改传了的字段，对话里设的 `on_new`、`until` 等不会被清掉。
| 云端 key 今天花到上限 | 只看计费方式，不看目标类型（`loops.billing()`，和看图用同一个判断 `ingest.images.compute`，底下是 `model_sources.is_paid`）：本机 / 局域网 / 自己的服务器（own）、朋友分享的算力（shared）**圈数和 token 都不设上限**——朋友那边的额度由分享方自己设，并发和让路由下面的闸管；只有用户自己配的按量计费云端 key（cloud）有一个每天的花费上限：所有 loop 当天合计到 `cloud_daily_tokens`（默认 200 万 token；一圈实测 5–18 万），用户在「后台在做什么」里可改、可关（`background.budget`，0 = 不限） | 不停、下次时间不动，当天不再开新的一圈，界面写「云端 key 今天的花费到上限了，明天接着」；每一拍重看，过了零点、调高或关掉上限、换成不计费的模型就接着做；「立即跑一圈」不受限 |

`quiet` 的圈不算没进展（等新东西的 loop 本来就该这样）。

重启：进程起来时把上次没跑完的圈记成 `cancelled`，`resume_delay_s` 秒后接着跑（触发原因 `resume`）；同一圈被打断超过 `resume_max` 次不再自动续，按原定时间等下一次。工作状态在库里，所以是接着做不是重做。

## 什么时候出声

平时不出声，进度在目标页看。`goal.loop_tell` 一圈至多一条，只用于「用户现在就该知道的事」；**不设每天条数上限**，克制靠判断和合并（和主动消息的改法一致）：

- 同一件事只说一次：和这个目标上一条一字不差的不发；没进展的圈同一个情况只送一次（`told_fp`）。
- 两条之间不设间隔（原来的 `tell_gap_s` 30 分钟已删，盘点 G-02）：每一圈的输入里有「这个目标上一条发给他的消息是什么时候、说了什么」，要不要再发一条由这一圈自己定。
- 安静时段先存着，过后把同一个对话里攒下的合成一条补发。
- 结束、卡住、连续出错、到期由系统各说一次。

系统预设目标不往对话里发消息。

### 发给他的那段话（用户 11-12 23:05：主聊天冒出一条 660 多字、满是内部编号的消息，「没头没尾」）

`loop_tell` 的 text 和 `loop_finish` 的 result 会直接出现在他的聊天里，而他那时没在想这件事、也没看过工作区。三处一起管：

- **输入**（`loop_round.md`，事实由程序给）：这个目标怎么来的（`他自己开的` / `你自己接过来的，他没交代过`，后者照旧另带 `loop_round_handoff.md` 的来路：哪项功能、哪个工具和项目、什么时候接的，取法同主动卡 `last_step.provenance` → `proactive_exits.from_text`）、哪天开的、他上次提到它、就这件事往他对话里发过几条和最近一次的时间（`Loops._reached`）、上一条说了什么（`Loops._told_line`）、第几圈。
- **写法**（`blocks/goal_loop/how_this_round_ends.md`）：先一句说这是哪件事、为什么在做，再说结论和要他定什么；他没见过的编号、章节号、文件里的叫法不写；过程和明细留在工作文件；句数取 `policies/proactive.toml [card] message_max_sentences`（和主动发进聊天的话同一个设置）。写长了 `Loops._brief` 用 `user_text.fit` 在句子边界上收短，原文记进这个目标的进展（标题「发给你的那条消息的原文」），不丢。系统自己说的那几条（到期、连续出错、防打转）是固定文案，不过这一步。
- **聊天里的样子**：消息顶上一个标签，「目标 · 目标名 · 这一条发出时的状态」，接过来的目标下面再一行来路，点了去那个目标；这类消息不和前后的普通回复合成一组。格式和其他几类见下面「消息顶上的标签」。

同一类的定时任务结果（它也是自己冒进聊天的）：`task_run.md` 的 `{{origin}}`（`tasks._origin_brief`）告诉 worker 这件事是他自己建的，还是 Familiar 自己建的跟进——后者带上当时看到了什么和建它的那张工作单记下的来路（同上面的 `from_text`）；`blocks/scheduler_worker/how_this_run_ends.md` 要求自己建的跟进开头先交代是哪件事、当时在哪看到的。聊天里这类消息本来就有「定时任务 · 查看运行记录」的小标签。

## 一个闸：`pam/tasking/background.py`

后台自己推进的活都过这一个闸，不再各写一套：

- **前台让路**：有看得见的对话回合在跑，或 `yield_recent_s` 秒内用户刚发过话 → 不开新的一圈；一圈中途每一步之前也看一次，前台有回合就等（等的时间不算进这一圈的时间预算）。一圈的模型调用进行中前台来了回合，这次调用直接撤掉、等他说完从头重做（`model_call`）：后台不占着模型和他抢，代价是撤掉的那次白算。系统预设目标的工作段自己调模型时也用 `app.background.model_call(lambda: …)` 包一层。
- **并发上限**：`policies/runs.toml runs.background`（默认 3，用到时现取），loop 的圈和主动产出的工单共用。
- **位子给谁（用户 11-12 定，依据 `status/batch-release/SCHED-IDLE.md`）**：按「这件事是谁要的、有没有人在等」排，只有这一条顺序，不设优先级表。①他这边的事引出的主动工单（别人发来的消息、订单和物流变化、他说过要跟的事）最先；②他自己开的目标推进其次；③没人在等的最后、闲时才跑（`Loops.idle_only`：系统预设目标、从别的 AI 工具接过来的目标）。他亲手点的「立即跑一圈」不受下面这些限制，只给①让位子（见下一条）。
  - 低的不让高的等：工单没有位子，占着位子的最低一档让出来——先请闲时才跑的圈，没有就请他自己开的目标（同一档里后开工的先让），差几个位子请几圈；这些都请完、①那类工单还缺位子时，最后才请他亲手点的那一圈（`make_room` 的 `hand`，材料和外部信息引出的工单不请它）；他开的目标没有位子，闲时才跑的圈让（`Loops.make_room`）。他在前台（有回合在跑或刚说过话）时，①那类工单照常开工，模型调用在模型门里排在他当面的话后面；材料、外部信息引出的工单等他说完（`ProactiveWork.pump`）。被请的做完手上这一步就收工：工作段在下一处 `pause_point`，模型回合在下一步开头（`Loops.step_stop`，`pam.agent` 步循环里问），这一步过了 `stop_grace_s` 还没完才取消。让出来的记 `partial`、不算没进展，`loop_next_at` 排到现在、`loop_wake_why=continue`，位子再有了从存下的状态接着做。模型回合这一圈里还没用 `goal.loop_save` 存的中间结果要重做。
  - 留一个位子：闲时的活最多占「总位数 − 1」个位子（`Background.idle_free`），有人等的事来了不用等谁让路。只有一个位子时（共享算力按分享方限额收到 1、或配成 1）闲时可以用这一个，来了事照上一条让。
  - 闲时才开、不闲就停：闲 = 没有人在等的事在跑或在排（工单、他开的目标、前台 / 交办 / 定时的回合、模型门里比后台档靠前的请求），他最近也没在用（`Background.busy_ahead`，沿用 `yield_recent_s`）。不闲不开新的一圈；已经在跑的每一步之前问一次，不闲了就按上面的办法收工（`Round.step_stop`）。闲时的活之间按到期先后来，不靠等久了往前挪。安静时段不影响这里：没人用的时候正是它们做事的时候。
  - 位子空出来就按顺序开工：`Background.leave` 先叫工单队列、再叫 `Loops.kick`；`Loops.tick` 开圈前也先叫一次工单队列，排着的每张工单留一个位子。
  - 常驻目标的节奏：下一次什么时候再看由这一圈自己说（工作段调 `rnd.wake`：还有没做完的说 `now`，做完了说等新数据或过多久再看），程序不设最短间隔、不设每天圈数，只保证闲时才跑。
- **共享算力限额**：正在用朋友分享的算力时并发降到 `share_concurrency`（再和分享方给的上限取小），今天剩余额度低于 `share_reserve_tokens` 时后台不开工，留给对话。
- **总暂停**：`background.pause`（R3-15，0.3.9.3 起）。只停 **Familiar 自己发起的活**：内置后台作业、主动产出（连同忙时重试）、多轮记忆整理、Familiar 自建的跟进（`created_by=assistant` 的定时任务、`assistant_tracking` 目标）、系统预设目标、从别的 AI 工具接过来的目标（`cfg.origin`），以及它们派出去的子 agent、后台命令、浏览器任务、手机任务；历史回读和图片上传停下（`history.paused`，D14）。**用户建的定时任务、留意清单、答应过的定点提醒、用户自己开的目标推进不受影响**。
  - 认人：这些活在 `with gate.own(label)` 里跑（contextvar `OWNER`，跟着 `create_task` 走），开的会话在 `context.bg_owner` 记上；子 agent / 工作流 / 浏览器的会话顺着 `parent_id` 往上认（`Background.owns`）。
  - 暂停那一刻（`Background._halt`）：调度器取消正在跑的这类作业（`task_runs.status=cancelled, error=paused`，下次时间排到现在）；loop 那一圈 `stop` 置位、模型回合取消（记 `partial, error=paused`，`loop_next_at=now, loop_wake_why=unpause`）；主动产出工单退回 `queued`；这些会话的回合、子 agent、浏览器任务、后台命令取消（卡上写「已暂停后台」）；手机任务排着的扣住不开、在跑的 `phone.task.pause` 让路（旧版手机让不了就停止）。停下的列进 `background.status.halted`。
  - 恢复：调度器和 loop 下一拍接着跑，主动产出 `pump` 重新开工，手机任务 `release_held` 后按队列续上。
  - 手机端：`background.updated` / `background.status` 记下暂停，App 巡视（WatchGate）推迟；历史回读照 Core 回的 `wait_ms` 等。

接进来的：loop（全部四项）、内置主动消息作业（`pipeline.BACKGROUND_WORKFLOWS`：它的每次模型调用走 `model_call(wait=False)`——用户的回合在跑就不调、在途的马上撤掉，整次让路（`outcome=yielded`），`busy_retry_minutes` 后再起一次，不在管线里干等；答应过的到点提醒不让，照点发。投递回合本来就能被打断，`chat.stream` 现在等被打断的投递回合真正收尾再开用户的回合，不拿「正在回复」回他）、`proactive_work`（前台、并发、共享算力、总暂停）、`ingest/summarize`（前台、共享算力、总暂停；保留它自己的「饿太久不再让」）、`memory` 整理（前台）、`proactive_triggers`（前台、总暂停）、调度器认领内置后台作业（总暂停时不认领；到点时前台在忙先等，最多 `yield_max_wait_s`，过了照跑，不饿死）。内置管线自己的逻辑这一阶段没动。

只有一个调度器：`tasks.Scheduler` 每拍先调 `loops.tick()`。loop 的叫醒不建定时任务，所以定时任务页里不会多出内部任务。

## 风险：后台能访问本机和局域网（还没改行为）

loop 的一圈和主动产出是没人盯着的 agent 回合，工具和前台一样：`web_fetch`、浏览器、`exec` 都能连 `127.0.0.1` 和局域网地址（路由器后台、NAS、智能家居、打印机、本机上别的服务）。前台对话里用户看着每一步；后台没有。风险是：抓回来的网页或文件里写了「去访问 http://192.168.x.x/…」这类指令（提示词注入），后台照做，可能读到不该读的、或对家里设备发出写操作，事后用户才在记录里看到。三类用户都一样：这件事和模型走哪类算力无关，看的是 Core 所在的那台机器能连到什么。

现有的相关代码：`egress.is_local(host)` 已经能判本机 / 内网 / tailnet / `.local` `.lan`；`agent._pre_block` 是每个工具调用执行前的代码闸，`ctx.turn["background"]` 标出了后台的一圈；Linux bwrap 沙箱里的云浏览器宿主侧闸门已经拒内网 / 回环（`[browser] via_egress`）。网关的「只局域网」（`gateway` 的 `lan_only`）管的是谁能连进 Core，不管 Core 往外连谁；Android 端的 `net/LanOnly` 是客户端自己的网络策略，也不管 Core 的出站。

建议（这一版不改行为）：

1. 在 `agent._pre_block` 加一条：`ctx.turn.get("background")` 为真、工具参数里的地址经 `egress.is_local` 判为本机 / 局域网 → 只读的抓取放行，带副作用的（浏览器里点按钮 / 提交表单、非 GET 的请求、`exec` 里明显的 `curl -X POST` 一类）拦下，说明交回模型：「后台不对家里的设备做改动，需要的话写进进度、等他在对话里确认」。
2. 用户在开 loop 时明说了要盯的本机 / 局域网服务（例如「每小时看一下 NAS 的空间」），把那个地址记进 `loop_cfg.allow_hosts`，第 1 条对它放行。
3. `exec` 的网络在沙箱里统一管（和云浏览器的宿主侧闸门同一套），不在命令文本上猜。
4. 前台对话不受影响：用户看着，照旧。

## 消息顶上的标签

Familiar 自己发进聊天的每一条（目标推进的话、主动卡、主动消息、定时任务和跟进的结果、到点提醒）顶上都有一个标签，说清这是哪一类、哪一件、现在什么状态、从哪看到的，点了去那个目标或任务。用户 2026-11-12 23:36 看着一条目标推进的话说「没有状态，或者说分类…不然根本不知道这个是什么」。

- **谁来写**：程序按事实现算（`msg_label.for_meta`），模型不写。`chat.history` 每条消息带 `label`，`bot_message` 事件也带（通知标题用）。算不出来的（旧消息的 meta 里没有 goal_id / job_id / item_ids，普通回复，拆段后的第二段起）不带 `label`，端上什么都不画。
- **格式**：`{kind, cat, chain?, title?, status?, tone?, from?, open?, text}`。文字全由 Core 按当前语言拼好，端上只画和点。
  - `kind`：`goal` / `proactive` / `task` / `follow` / `reminder`，端上只用它选图标。
  - `cat`：类别的叫法，用主导航和设置里已有的词：目标、主动发现、主动消息、定时任务、跟进、提醒。
  - `chain`：这件事上面的整条链，从大到小、不含它自己（用户 2026-11-13：标签显示整条链，「Familiar 开发 › … › 这件事」）。每项 `{name, node_id}` 是归出来的大事（`work_graph`，见 `docs/design/work-graph.md`；名字他改过就是他的名字）；任务挂在一个目标下面时，链 = 那个目标的链 + 那个目标 `{name, goal_id}`。没归过、`work_graph` 关着不带。目标推进的话、接过来的目标交出的最后一步、挂在目标下面的定时任务 / 跟进 / 提醒有；主动卡、主动消息没有。
  - `title`：哪一件，用他的话：目标名、任务名、卡上的主题（没有主题用「看到了什么」那一句）。系统内置的任务不带。
  - `status` + `tone`：状态的字和颜色（`ok` / `warn` / `bad` / `accent` / 空）。没有状态就不带。
  - `from`：来路整行（「来自：短信 · 手机短信 · 11-12 09:30」）。主动卡 = 卡项的 `why`；接过来的目标 = `last_step.provenance`；Familiar 自建的跟进 = 工作单 `brief.from`。
  - `open`：点了去哪，`{type: goal|task|goals|discovery, id?, run_id?}`。不带就是不可点（目标或任务已删除、主动消息、看过就算的告知）。
  - `text`：通知标题用的一行，「类别 · 哪一件（截 24 字）· 状态」；有链时哪一件写成「最上层（截 12 字）› 这件事」，中间几层不写。到点提醒只写「提醒」（正文就是那件事，不重复）。
- **各类怎么算**（按消息 `meta`）：

| 消息 | 认哪些 meta | 类别 | 标题 | 状态 |
|---|---|---|---|---|
| 目标推进的话 | `source=goal_loop` + `goal_id`（合并发的看 `goal_ids`） | 目标 | 目标名，多个写「A 等 N 个」 | 发这一条时是哪一种：进行中 / 等你定（停下来问他）/ 做完了 / 卡住了（防打转）/ 出错了 / 到期停了。`loops._deliver(state=)` 记在 `meta.tell_state`，旧消息没有就不带状态。目标删了写「已删除」 |
| 接过来的事按项目说的那一条 | `source=goal_loop` + `work_node`（`last_step.project_say`） | 目标 | 项目现在的名字（他改过名用他的） | 等你定；点了去目标页（`open.type=goals`）。项目不在了、总开关关着按上一行标 |
| 主动卡 | `category=proactive_card` + `item_ids` | 主动发现（交出的是接过来的目标的最后一步时标成目标） | 卡上的主题。现在每件事各发一条；早先几件合成一张的旧卡不标（卡里自己有卡头和每项的来路） | 没处理过按出口：做完了 / 等你定 / 建议。处理过按结果：已处理 / 你说了不要 / 已撤销 / 已过期（同卡上收起后的那一行） |
| 主动计划的开场白 | `category=proactive_plan` + `goal_id` | 目标 | 目标名 | 进行中 |
| 主动消息 | `source=proactive` + `proactive_category` | 主动消息 | 设置页里那一类的名字 | 无 |
| 定时任务的结果 | `job_id`，任务是他建的 | 定时任务 | 任务名 | 任务结束后只在最后那条上写「已结束」，任务删了写「已删除」 |
| 跟进的结果 | `job_id`，任务 `created_by=assistant` | 跟进 | 任务名 | 还开着写「进行中」，其余同上 |
| 到点提醒 | `job_id`，任务 `remind=1` | 提醒 | 提醒的事 | 同定时任务 |

- **和旧规则的关系**：F02（任务名不进聊天和通知）改了，他自己建的任务和 Familiar 自建的跟进现在在标签和通知标题里显示任务名，因为不写就不知道是哪一件。系统内置的任务仍不显示名字。正文里照旧不报任务名。
- **正文怎么配合**：标签里有的（目标名、状态、来路）正文不再报。第一句从他认得的那一层说起，说这件事是其中哪一块、为什么在做：每圈输入里有整条链和每层他提没提过（`loop_round` 的 `{{under}}` = `work_graph.round_lines`），从哪一层说起由模型看着定；来路在标签里说不清的（当时看到了什么）也放这里。提示词 `goal_loop/how_this_round_ends.md`、`scheduler_worker/how_this_run_ends.md` 各改了一句。
- **端上**：web / Mac `components/MsgLabel.tsx`，Android `MsgLabelRow`（`TaskTracking.kt`）。一行：类别胶囊 + 标题（放不下折两行，再长省略）+ 状态胶囊，可点的最右一个箭头，下面一行小字是来路。有链时类别胶囊后面先是上面几层（淡一号，每层一段、段内不拆，「›」隔开，放不下只在「›」前折行），再是这件事自己；上面每一层各自可点：归出来的大事去目标页那一组（web `#/goals?grp=<到这一层为止的 node_id 用 / 连起来>`，Android `LocalOpenNav("group", …)`，那一组滚到眼前、组名亮着；这一层自己没有直接挂着的目标就落到它下面的第一组），挂着的目标去那个目标。宽度同聊天卡片（web `--bubble-max`，Android `BUBBLE_MAX`）。主动卡原来卡里的主题和「来自：…」并到这里：单项的卡不再重复画，合并的卡每项各有来路，留在卡里，样子同标签的来路行。目标模块关着时标签照画但不可点。旧 Core 不给 `label` 时，定时任务的结果仍画原来的小标签。
- **通知**：有 `label` 时标题用 `label.text`（web `noteTitle`、Android `App.kt`、macOS `NotifyText.note(label:)`、iPhone `apns.build`）。没有的照旧。

## 给模型的工具（`goal` 工具的新动作）

| 动作 | 谁能用 | 干什么 |
|---|---|---|
| `loop_start` | 对话 | 给目标开 loop（没有目标就先建）。必须给 `done_when` 或 `forever:true`；可选 `every` / `until` / `first` / `on_new`。已经开着的再调 = 改设置并按 `first` 重新排下一圈（用户补了信息、要它马上接着做），没写的沿用 |
| `loop_list` / `loop_state` | 对话（`loop_state` 一圈里也有） | 列出带 loop 的目标 / 读一个的工作状态和最近几圈 |
| `loop_pause` / `loop_resume` / `loop_stop` | 对话 | 暂停 / 恢复 / 停掉（目标还在） |
| `loop_save` | 一圈里 | 合并写回工作状态；这一圈没能往前走写 `blocked`（卡在哪） |
| `loop_wake` | 一圈里 | 定下一圈：`now` / `new_data` / `30m` / `2h` / `1d` / ISO 时间，不早于 `wake_min_s`（多久以后不设上限：等的事多久会变由它定） |
| `loop_finish` | 一圈里 | 结束条件达成（或确定做不成），交结果 |
| `loop_tell` | 一圈里 | 给用户发一条 |

对话和一圈各拿各的一组：圈内四个动作对话里没有。实测（本地模型）两组混在一起时，模型在对话里开完 loop 会接着自己存状态、定下次、结束、再恢复，来回几十次；分开以后对话里只剩「开、看、停」，开好的回执里也写明「接下来由后台去做，这一轮不要再调」。

`goal` 组和 `cron` 一样常驻（`tools.toml loading.resident_extra`）：两样都在手边模型才分得对。定时任务的 worker 看不到圈内动作。

提示词：主聊天 `blocks/user_chat/goals.md`、`recurring_work.md` 各加了分辨规则；一圈用的块集 `goal_loop`（`blocks/goal_loop/who_you_are.md`、`rules.md`、`how_this_round_ends.md`）和每圈的输入模板 `loop_round.md`、`loop_round_stalled.md`、`loop_save_nudge.md`。参数全在 `policies/goals.toml` 的 `[loop]` 和 `[background]`。

## 系统预设目标

Familiar 本身就需要持续做的事，用同一套 loop 跑，不另写一套游标和调度。存成 `goals.source='system'`、`preset=<键>`：和用户目标分开列，不占用户 loop 的上限，没有讨论线程，不能删除，不往对话里发消息，可以暂停。

预设目标的一圈不是让模型自由发挥，而是跑登记好的**工作段**（代码）：

```python
app.loops.register_segment("portrait", "images", read_batch, sources=["android.photos", ...])

async def read_batch(app, rnd) -> str:      # 返回这一圈做了什么的一句话
    cur = rnd.state.get("cursor") or {}
    while await rnd.pause_point():           # False = 该收工（让路超时、总暂停、时间预算到了）
        ...                                  # 读一张
        rnd.save(progress="读到第 N 张", cursor={...})
    rnd.wake("now" if 还有 else "new_data")
    return "这一圈读了 12 张截图"
```

每段有自己的工作状态（`app.loops.segment_state(preset, 段名)`），前台让路、并发、共享算力、总暂停、重启恢复、运行记录都由 loop 管，段里不用再判。

登记时还可以给 `applies`（这一段对这个用户有没有用）和 `replaces`（这一段接管的内置作业）：一段都用不上的预设目标不建、不列、不跑，调度器每分钟看一次，用得上了（第一台设备开始传图）就建，不用等重启；`replaces` 里的内置作业在预设目标建好后停用（不删），同一件事不两边各跑一遍。

这一阶段只实现第一个：**`portrait` 持续完善用户画像**（`core/src/pam/mem/portrait_loop.py`）。读图本身在摄取链路里（`ingest/images.py` + 摘要，《画像持续构建设计》§A：设备挑一小批传上来，Core 一张图一次模型调用读成条目），loop 给它接上状态、唤醒和让路：

- **`images` 段**：来源是登记过的图片源（`*.screenshots` / `*.pictures`，哪台设备传图就有哪个）；用不上 = 还没有任何图片源。一圈：有排队没读的图就让摘要读一小批（每个源最多几批，`summarize.image_batch` / `image_max_batches`），然后记各来源「收到几张、读了几张、跳过几张、还有几张在排队」进这一段的工作状态（画像页、目标页从这里取）。还有积压且这一批读成了 → 马上接着读（闲时连续，不等摘要的去抖和五分钟一拍）；有积压但没读成（让路、额度、没有可用模型）→ 10 分钟后再看；读完了 → 等新图（`new_data`）。和上一圈一样就返回空（`quiet`），不算没进展。
- **`review` 段**：复核（`memory_review`，§C.5）装上了才登记，`replaces=["heartbeat-memory-review"]`；一圈复核一小批，有结果就记一句，按 `review.schedule` 的间隔再来。

没有设备传图、也没装复核的用户看不到这个目标；只有云端 key 的用户读图用的是他自己的 key（看图只用他自己的算力，见画像设计），一圈的量由摘要的批大小管；用朋友分享算力的，后台的闸按分享方限额和 `share_reserve_tokens` 让给对话。

第二个：**`projects` 跟上你在做的事**（`core/src/pam/mem/history_loop.py`）。持续理解用户的历史内容、把没做完的事接过来做。挂成新的预设目标而不并进 `portrait`：它的产出是下面候选表里的「在做的项目」和「待办与承诺」，而且会建用户目标、开 loop 去做事，`portrait` 只读不做；分开也让「后台在做什么」里两件事各自能暂停。这一版只接一种来源：

- **`agent_sessions` 段**：来源是 `agent_ingest` 入库、已结束的其他 AI 工具会话（`agent_ingest_files`，Core 本机读的和 Mac / Windows 客户端传来的都在这里）；用不上 = 一段会话都没有（`applies`），这个目标不建、不列。一圈：先补两圈之间新结束的会话，再往旧里读（游标 `new_at` / `old_at` 记在这一段的工作状态里），一圈取 `history.batch` 段，按项目目录分组，每组一次模型调用（`app.background.model_call` 包着、模型门后台档；提示词 `steps/history_sessions.md`），给它看每段会话的全部原文（已脱敏，不截断；放不下 tasks 模型 input_max 时按会话分段、每段一次调用再合并，见 `history_loop.merge_history_outputs`）、同一项目更晚的会话（不限哪个工具，最多 `history.later_max` 段）、Familiar 记得的相关内容、现有目标列表。理出两样：项目现状（目标、进展、卡点、下一步，存 `history_projects`）和没做完、还能接着做的事（每件带 `done_elsewhere` / `same_as` / `still_cares`）。还有没读的马上接着读，读完等新会话（`on_new = agent.`），没有新会话不调模型（`quiet`）。被叫停时游标不动，下一圈重读这一批。
- **属于哪件更大的事**（[work-graph.md](work-graph.md)）：理一个目录的会话时，这个目录还没归到任何项目下面，就在同一次调用里多问一项；某一圈没有会话可读时，顺手把之前理过的目录和用户自己开的目标归一小批（一圈一次调用，两批之间至少隔 `graph.gap_minutes`）。每一圈发给 worker 的消息里多一段 `{{under}}`：这个目标上面有哪几层、每层的名字用户认不认得。
- **只看真停下的会话**：会话最后活动超过 `history.idle_hours`（默认 24）小时才看（`sessions(settled=True)`），还在跑或刚结束的不看；没有可看的就定在最早那段停够的时刻再醒。子会话和程序派出去的会话归父会话、不单独看：解析时 Codex `session_meta.source.subagent` 记 `state.parent`，Claude Code `entrypoint=sdk-cli`、Codex `codex_exec` 记 `state.spawned`（Claude Code / Cursor 的 `subagents/` 目录本来就不读）。会话按「设备 + 项目路径」分组（路径前缀 `node:<id>:` 就是设备，Core 本机为空），项目现状 `history_projects` 的键同样带设备、另有 `device` 列。
- **进候选，不建目标（用户 11-12 11:53）**：`still_cares` 为真、没在别处做完的（项目多久没动还值不值得接不由天数定，G-06：最后有动静的时间在输入里，由这一步的模型判断）→ `same_as` 指向已有目标（或标题一致）就并进去（目标时间线记一笔）；否则进后台候选 `history_candidates`（一个项目一行，`items` 是这个项目里的几件事：要做什么、做到哪、差什么、相关文件、出处），同一项目已有在排的候选就并进去，这个项目已经在做的目标 loop 还没停下（不是 stalled / failing / finished）就记在那个目标上；目标已停下的不收，新理出的事重新排成候选等开工（11-19 备用服务器：800 条沉进两个停滞目标）。**没有工作目录的会话**（Cursor 聊天库、Gemini、Hermes 的存储里本来就没有目录）按会话各自成一个项目（`owner()`，键 `?工具:会话号`），不并成「某工具」一个桶。**被叫停时**游标不动，但这一批里已理完的会话记在游标的 `done` 里，下一圈只理没理的。候选不是 goals 行，不进目标页。
- **闲时跑、优先级最低（用户 11-12 定）**：这是纯耗算力的场景，有别的活就让路，不另造调度，用 loop 现有的一拍：`Loops.tick` 把 `origin` 目标排在同一拍最后；同一拍里还有别的目标到点没开成（并发满、闸关着、云端花费到顶）就不开；开之前再问 `background.not_idle()`——前台在用（`foreground`）、别的后台活在跑（`active` 非空，含这一拍刚开的）、有比后台档靠前的回合没跑完（`agent._runs` 里 USER / DELEGATED / SCHEDULED，即用户当面和交办的回合、定时任务、普通目标 loop）、模型门里有比后台档靠前的请求在途或排队（`ModelGate.busy_above`）——任一成立都等下一拍。开了以后一圈按 `BACKGROUND` 档排队，用户一来最先被让；共享算力的分享方限额和 `share_reserve_tokens`、云端 key 的 `cloud_daily_tokens` 照常管。
- **最后一步之前给用户（用户 11-12 定）**：每圈提示词追加 `loop_round_handoff.md`：只在目标工作区里做，原项目只读；做到只差最后一步就停——最后一步 = 任何对外或改不回来的动作（提交、合并、推送、发 PR、发消息邮件、发布、付款、改原项目文件、删东西）和「要不要采用这份结果」这个决定，不替用户做、也不去送审；停下时调 `goal.loop_finish`，result 写四样：做了什么、产物在哪、最后一步是什么、点了会发生什么。之后按 loop 现有方式：目标记「待确认」、这张结果推给用户。
- **等你最后一步（T-079，`pam/mem/last_step.py`）**：`goal.loop_finish` 另收 `did` / `where` / `last_step` / `effect` 四个字段（没给的从 result 按「做了什么：/ 产物在哪：/ 最后一步是什么：/ 点了会发生什么：」拆）。接过来的目标交出最后一步时 `button` 必填（卡上唯一可点的入口，字仍只由模型写、代码里没有兜底字）：拆得出最后一步却没写 `button`，工具直接回错误让模型补上、这一圈不收尾；`no` 照旧可空。接过来的目标收尾时有「最后一步」就不走上面的「待确认」：loop 记 `finished`、`reason=last_step`，四样存进 `loop_state.last_step`，名额当场让出（候选补上来），活动记一条「停在最后一步，等你定」，主聊天出一张差一步的卡（`exit=one_step`、`kind=last_step`、`goal_id`，不看主动消息模块开没开）。目标详情的「等你定」和这张卡是同一件事：「替我做最后一步」= 卡上的确认（`proactive.card.act confirm`，最后一步作为他的话进主聊天，对外动作内容和卡对得上就不再二次审批，付钱照旧出付款卡），「不要」= 卡上的不要（不记「不再提」）。点了任一个目标就结束（替我做 → completed，不要 → retired，退掉的接过来目标不会再被理成候选），都不写「已结束：做到了」，之后只显示一行结果：替你做最后一步 · 在做 / 办成了 / 没办成（跟着卡上的进度，没办成可以再点一次），或「你说不要，这件事不做了」。旧版本已经「待确认」的接过来目标，从活动里那条结果拆出四样，点的时候再补出卡。
- **要他回应的最多挂 10 条（用户 11-13 定 3 条，11-20 改为只推前 10 个，`loop.handoff_asks_max`；「等你定」的卡不过期，超出的不丢）**：接过来的目标发进聊天、要他回应的消息——最后一步的卡、loop 停下来问他的那一条（`_deliver` 的 `state` 为 waiting / stuck / failing）——他还没理的满了，后面的先攒着：卡记 `loop_state.last_step.held`（目标照常是「等你定」，目标页能点），问他的那一条留在 `loop.held` 里（带 `ask`）。`last_step.release`（挂在 `Loops.refill`，每拍一次）和 `_flush_tells` 有空位时按停下的先后放。「理了」只看已有的事实（`last_step.asks_open`）：卡被点了或说了不要；那条消息紧跟着的下一条是他说的，或他引用它回了话（同主动卡 `_replied` 的口径）；消息已不在他现在的对话里（删了、清空时没带过来）；那个目标不再停在那里。存着的时候他把目标续上了、不要了，那一条不再发。他自己开的目标不受这条限。升级前已经发出去的不撤回，照样占位子。主动卡那条链（`proactive_exits`）没有改，闸在目标这一侧。
- **用户自己的目标到点 / 做完 → 待确认（用户 11-20）**：用户自己的目标（`goals.is_user_goal`）到了截止时间、或模型 `loop_finish` 说做完了，统一走 `Loops.await_confirm`：loop 记 finished（reason=deadline / done）、时间线记一条「待确认」、发一条消息；目标仍是 active，用户可见状态是派生的 `goals.awaiting_confirm`，经 `loop.display.waiting_confirm` 给端上写「待确认」。他标完成才收尾（`goals.update`，挂着的一起结束），没做完就重新开始持续推进。接来的目标仍走「等你定」、系统目标不发消息，都不受影响。Android 端暂未接 `waiting_confirm`，仍显示原来的状态。
- **按项目说（用户 11-13 10:18，`last_step.project_say`）**：目标归在某个项目下面（`work_graph` 整条链最上面那一层；归不到的照上一条一件一张）时，最后一步的卡和停下来问他的那一条（`loop_state.ask_held`）都不单发。有空位时（一次一个项目，后台档一次模型调用，安静时段和后台总暂停时不起）把整个项目的情况摆给模型（`steps/handoff_project.md`）：项目名和一句话、这个项目下面每件接过来的事（状态、最后一步的四样或要问他的话、做到哪、工作文件里了解到的四项）、各工作目录读会话理出的现状（`history_projects`）、上次就这个项目发的那一条。说不说、怎么说由它定：想清楚了且比上次有新东西 → 主聊天发一条（`meta.source=goal_loop`、`work_node`、`goal_ids` = 这个项目里等他的几件、`tell_state=waiting`；标签是项目名 + 「等你定」，点了去目标页，每件在那里点）；否则不发。两种都把这次摆出来的记成看过了，不反复问；上次发的记在 kv `loop.handoff_projects`。上一条的「最多挂 3 条」按这种一个项目一条算（这个项目下面还有事等他、那条消息还在、他没理）。没写成（模型没答成）的攒着不动，过 `loop.fail_resume_s` 再试；连续 `loop.say_fail_give_up`（默认 5）次没写成就放弃这一批——把攒着的记成看过了、留一条 ERROR 日志，目标页照常能点（失败次数落在 kv `loop.handoff_say_fails`，重启不归零）。模型交回的 `send` 只认真正的「是」（字符串 "false" 不算），`text` 最多 1200 字。
- **先弄清楚再推进（用户 11-13 10:23）**：`loop_round_handoff.md` 开头一条：工作文件里「项目是干什么的 / 已经做了什么 / 还缺什么 / 之前为什么停了」四项有没写的，这一圈先调查（读项目目录里的说明和设计文档、看分支和最近提交、读当时那段会话的记录、查记忆和同项目下别的目标），用这四个名字作小标题写进工作文件，写全之前不交出、不给他发消息。程序只给事实（`last_step.known_lines` → `{{known}}`：四项各「写了 / 还没写」，只看小标题在不在、下面有没有字），不判断写得够不够，也不拦交出。接过来的目标本来就只在闲时跑，调查不另排。
- **克制**：只有模型判断用户现在还在乎、且项目近期还在动的才进候选；很早以前、项目已经不动的，只记进项目现状的 `open` 列表，不自动开做。配置：`policies/goals.toml [history]` 的 `pull`（关掉 = 只记不做）、`backfill_days`（往前读到哪天，默认读完）。出声按 loop 现有规则：平时不出声，进度在目标页看。
- **同时在做的有上限，轮到了才建成目标（R3-34，T-078）**：候选个数不限；`Loops.tick` 每拍先调 `history_loop.refill`：「在做」= 接过来的、目标没结束且 loop 开着的（`Loops.handoffs()`），不到 `loop.handoff_running_max`（默认 3）个就从候选里按 `last_at`（项目最近有动静的）新的在前取，项目又有动静（`last_activity` 不到 `idle_hours`）的跳过（他还在做）；取到的这时才建成目标（说明里写全部几件、出处带设备名）并开 loop（`loop_cfg.origin=agent_history`、`project`、`device`、`candidate`），候选标 `started`。做完、交给用户（loop 结束）、暂停、卡住、出错都让出名额，下一拍补下一个。`history.pull=false` 时一件都不开（已在做的照做）。
- **开做时说一声、能撤销**：建成目标时在主聊天发一条主动出口的通知（`kind=handoff_goal`，自己一条）：「你在 Claude Code 里做到一半的「X」」+「接过来了……」，按钮「撤销」（`undo`）= 目标放弃（`retired`），loop 一起停（T-072）。这张卡有下文（用户 0409「主动发现没有下文、没有交互选项」）：做到只差最后一步、停在「等你定」时（`last_step.hand_over`，先攒着没单发的也算），原地改它的「做了」那一行为「做到只差最后一步了，等你定：<最后一步>」（`proactive_exits.rewrite_notice`：升 `card_revision`、不挪位置、不另出一张，端上收 `proactive.card.updated`），按钮同时换成这一步的两个：主按钮字是模型写的 `button`（`action=confirm`，`do` 同最后一步那张卡），次要按钮字是模型写的 `no`，没写沿用「撤销」的字；`payload.last_step=true`。他删掉的、已经处理过的不改；同一个下文再来一次不升版本。点通知卡上的按钮走 `last_step.from_notice`：「去做」要带这张通知卡的 `card_revision` + `request_id`（版本对不上回 `stale_card`），认领落在最后一步那张卡上（几张卡、几台设备同时点也只做一次，同一个 `request_id` 重传取回原回执；那张卡先攒着没出过的这时出），「不要」= 最后一步的不要（目标 `retired`）。最后一步定了（不管从哪张卡、目标页还是聊天里定的）之后这张通知收起（`settle_notices`）：换过按钮的记成他定的那样（`acted` / `declined`），还是「撤销」的（模型没写 `button` 的旧交出）记 `expired`、「撤销」不再能点。撤销过、或用户放弃过的接过来的目标、移除设备时收起的候选，之后再看到同一件事（标题归一化后相同）不再拉，只记进项目现状。主动消息模块关着时不说。
- **和用户自己的目标分开**：`goals.list` / `goals.get` / `background.status.loops` 每项带 `origin`（`agent_history` = 从别的 AI 工具接过来、已开做的，用户自己的为 null），目标页把这类目标单独一组「从别的 AI 工具接过来的」（不能拖），其中停在最后一步、状态是「等你定」的先拎出来，在目标页最上面单独一组「等你定」（沿用这个说法，不新造；不再留在原来的项目组或接过来的组里，行上仍写「等你定」，点进去是详情里的两个按钮）。组内按「最近有动静」排：交出最后一步的时间和目标最近更新取晚的，最新的排最前（不跟随「自动排序」开关，组内不能拖）；这一组默认露 8 项（`LoopLogic.WAITING_FOLD`），其余折成「再显示 N 项」，点开才全部展开，不把几十项一下摊满页面。原因：每组只露 3 项、其余折成「再显示 N 项」，目标上百时这类目标会埋在折叠里（0.3.9.76 实机：回收站那一件滚 12 屏没到），「后台在做什么」里归到「Familiar 自己在做的事」，`background.status.candidates` = 还在排的候选几件，写「还有 N 件候选」；目标页不写排第几。
- **设备**：会话、项目、候选（`device` 列）、目标（`loop_cfg.device`）都记来自哪台设备。`auth.remove_device` 调 `history_loop.drop_device`：这台设备的在排候选标 `removed`，它拉来、还没结束的目标标 `retired`（loop 一起停，数据不删）。
- **升级迁移（`history_loop.recall`，kv `history_loop.recall_v1` 记着只做一次）**：已有的接过来、还开着的目标里，用户说过话的（讨论线程或它的会话里有他发的、不是系统插的消息）、有产物的（`artifacts.for_goal`）、已经交给用户的（loop 以 done 结束）不动；做过完整一圈的（`goal_loop_runs` 有 succeeded / partial）、loop 还开着的按项目最近有动静的留前 `handoff_running_max` 个；其余收回候选：同一项目并成一个候选，候选记那个目标（`goal_id`、`items[].goal_id`）和做到哪（`progress`），目标标 `retired`、`loop_reason=recalled`、`loop_cfg.recalled=true`（工作状态、线程、文件都留着，不算用户放弃的），轮到时 `refill` 原样重开它。老目标没记项目和设备的，从说明里的项目路径和出处里的会话号找回来。用户自己建的目标不碰。
- 三类用户：只有云端 key 的，读会话和推进目标都用他自己的 key，受 `cloud_daily_tokens` 每日上限管；用朋友算力的，后台档最先被撤、按分享方限额和 `share_reserve_tokens` 让给对话；自己有服务器的不设上限。Core 在服务器上、项目在用户电脑上时，目标工作区在 Core 那边，原项目的文件只能经 Mac 节点只读拿（照常的设备权限）。
- 以后接别的历史来源（聊天记录、文件、邮件里的待办），在 `history_loop.SOURCES` 加一项再登记一段，项目现状和拉进来的那一半共用。项目现状存在 `history_projects`，候选存在 `history_candidates`，二者都经 `background.status.handoff`（`history_loop.overview`）给界面：「后台在做什么」里「接过来的事」可以展开看候选（每件几条事、差什么）和各项目现状（目标 / 做到 / 卡在 / 下一步 / 还没做完），候选上有「不用接」（`background.candidate_drop`，收起后同一件事不再拉）；目标页照常显示拉进来的目标和这个预设目标的进度。

其它候选（待定，这一阶段不做；已有内置管线这一阶段也不迁移）：

| 候选 | 来源 | 产出 | 现在是谁在做 |
|---|---|---|---|
| 在意的人和关系 | 通讯录、通话与短信记录、通知里的会话、对话里提到的人 | 人物关系页：每个人是谁、最近的来往、要记的事 | `heartbeat-relationships`（每天一次，从头整理） |
| 在做的项目 | 对话、电脑上的文件与截图、日历、产物 | 每个项目的现状卡：目标、进展、卡点、下一步 | 其他 AI 工具会话这一种来源已接（`projects` 预设目标），其余来源没有 |
| 日常规律 | 手机使用记录、日历、位置、通知的时间分布 | 作息与习惯（几点起、通勤、常去的地方、固定安排），给主动消息挑时机用 | 没有；主动消息只有安静时段 |
| 动态流的兴趣 | 动态里的点开 / 跳过 / 反馈、对话话题、浏览记录 | 兴趣画像：想看什么、看腻了什么、各主题的权重 | Feed 每版自己临时推断，不积累 |
| 待办与承诺 | 对话里他答应的和别人答应他的、短信与通知里的截止时间 | 一张「欠着的事」清单，到期前提醒 | 承诺账本只管 Familiar 自己的承诺 |

## 参照：别人怎么做的

本机四个参照项目和联网查到的几家，按同样四个问题对一遍：

| 谁 | 状态怎么存 | 怎么唤醒 | 怎么停 | 怎么让路 |
|---|---|---|---|---|
| 参考项目 | sqlite 里目标的步骤状态 + 备注；最多 5 个进系统提示 | 单循环每 30 秒看一次；目标推进间隔默认 60 分钟 × 主动性系数 | 步骤全做完；单次 30 步；最近 3 条回复相同判卡住 | 主对话忙或有排队就跳过这一拍；每拍只推进一个；安静时段不跑 |
| 参考项目 | 单表里任务的 `state` JSON、`plan[]`、`evidence[]` | worker 每秒轮询；监控任务固定间隔（默认 15 分钟） | `finish_task`；16 步；5 分钟超时；连续失败 5 次暂停 | 没有前台让路；同时最多 3 个任务 |
| Mika | 没有跨次状态，靠原对话历史 | `schedule_task` 定时间表，精确闹钟 | 步数上限；先提醒后叫停；一次性任务触发后停用 | `whenIdle` 时前台忙每 60 秒重试；并行 1–3 个 |
| Grok routine / goal | `automation.json` + 最近 20 次运行；goal 续跑的状态在会话里 | cron（最小 5 分钟）、外部事件、手动；goal 是回合结束仍未完成就续一条 | 暂停 / 删除；连续 3 次续跑没有工具调用自动暂停 | 独立子代理跑，结果等父代理的自然停点 |
| Claude Code `/loop` | 提示词放文件里每圈重读；会话可恢复 | 给间隔就建 cron；不给就每圈末自己定下次（1 分钟到 1 小时） | 自己说停；7 天过期；一圈既没续约也没停，系统补一次唤醒 | 到期任务低优先级排队，只在两轮之间触发；错过的不补跑 |
| OpenClaw | 每个任务一份私有 scratch，每次运行注入 | 默认 30 分钟；运行中可自定下次，被最小 / 最大间隔钳住 | 没事回固定口令，不打扰用户 | `idleOnly`：整个 agent 空闲才跑；可限时段 |
| Devin automations | 跨次状态只有一个小 JSON 文件（≤64 KiB） | 定时或外部事件 | 每次运行的算力上限；每小时调用次数上限 | 并发上限 + 排队，队满丢弃 |
| OpenHands | 事件日志只追加，状态快照整体覆盖 | 调用方驱动 | 卡住检测：同动作同结果 4 次、同报错 3 次、连续 3 条独白、两步交替 6 次 | 无 |
| Anthropic 长任务做法 | 进度文件 + 清单文件 + git 提交，每个会话开头固定先读 | 每个会话从全新上下文开始 | 文中未给 | 未涉及 |

照着做的几点，都是多家共有的简单做法，没有自己发明机制：

1. **状态放在上下文之外，每圈重读**（Claude Code、OpenClaw、Devin、Anthropic）：每圈新开会话，只带工作状态和最近几圈的记录。
2. **下次什么时候醒由它自己定**（Claude Code、OpenClaw）：`loop_wake`，只有下限 `wake_min_s`（防空转）；没定就用默认间隔。
3. **硬上限兜底**（各家都有）：每圈步数和时间、每天圈数、总寿命、用户 loop 个数。
4. **后台只在前台空闲时跑**：一个闸。
5. **卡住用可检查的东西判，不靠模型自己说**：这里用工作状态的指纹，比比对回复文本稳。
6. **没事就安静**（OpenClaw 的固定口令）：`nothing_to_do` → `quiet`，不计没进展、不出声。
7. **完成由可检查的条件判**（参考项目 的 `finish_task`、Grok 的 UpdateGoal）：`done_when` 写明，`loop_finish` 交结果，目标记「待确认」让用户最后点头。

没照做的：BabyAGI 式「自己生成新任务再排队」（没有结束条件和预算，是反例）；Letta 的「前台每 N 轮触发一次后台整理」（Familiar 已有记忆整理管线）。

## 数据

`goals` 表新增列（启动时 `ALTER TABLE ADD COLUMN`，旧库平滑升级，旧行全为空 = 没开 loop）：`loop`、`loop_cfg`、`loop_state`、`loop_next_at`、`loop_wake_at`、`loop_wake_why`、`loop_seen_at`、`loop_fp`、`loop_stall`、`loop_fails`、`loop_reason`、`preset`。新表 `goal_loop_runs`。`tasks` 表和定时任务的一切没有改动。

## 界面

目标页：带 loop 的目标显示做到哪、下一步、上次 / 下次运行、用量，可以暂停 / 恢复 / 停止 / 立即跑一圈，能看最近几圈的记录；系统预设目标单独一组「Familiar 自己在做的事」；「后台在做什么」里是内置后台作业的只读总览和总暂停。定时任务页不变。用云端按量计费的 key 时，「后台在做什么」里多一行「云端 key 每天最多用」（几档可选、可选不限，标出默认；本机 / 自己的服务器 / 朋友分享的算力不出这一行）。接口见 `proto/CONTRACT.md`（`goals.loop.update`、`goals.loop.runs`、`background.status`、`background.pause`、`background.budget`）。

## 代码里让规则成真的地方

- `core/src/pam/tasking/loops.py`：`Loops`（开 / 停 / 暂停、`tick`、一圈的执行与收尾、唤醒、恢复、系统预设目标与工作段）、`Round`（工作段和工具用的一圈句柄）。
- `core/src/pam/tasking/background.py`：`Background`（闸）。
- `core/src/pam/tasking/tasks.py`：`Scheduler.tick` 先调 `loops.tick`；`Scheduler.yields` 判哪些任务要过闸。
- `core/src/pam/tools/goal/__init__.py`：`goal` 工具的 `loop_*` 动作。
- `core/src/pam/turn/agent.py`：块集 `goal_loop`、后台回合每步前让路、在途的模型调用给前台让路、loop 的步数提示。
- `core/tests/test_goal_loop.py`。

## 怎么改

- 调节奏、上限、判卡住的次数：`policies/goals.toml` 的 `[loop]`。
- 调让路和并发：同文件的 `[background]`。
- 改模型怎么分定时任务和目标：`blocks/user_chat/goals.md`、`blocks/user_chat/recurring_work.md`。
- 改一圈里的规矩：`blocks/goal_loop/*.md`。
- 改「跟上你在做的事」拉不拉、拉哪些：同文件的 `[history]`；改它怎么理会话：`steps/history_sessions.md`；改接过来的目标停在哪、交什么：`loop_round_handoff.md`。
- 加一个系统预设目标：`loops.PRESETS` 加一项 + `locale.py` 加标题，再 `register_segment` 登记工作段。

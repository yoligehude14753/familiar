# 手机任务：归属、停止、排队、并行、接着做

产品依据：内部规格文档（未随仓库发布） §1.5、§2.2、§2.3。确认与付款卡（§2.1、§2.5）见 pay-once 的设计，每步耗时与进展推送（§2.4）见 phone-speed 的设计。

代码：`core/src/pam/phone/phone_center.py`（任务中心）、`core/src/pam/phone/phone_use.py`（发起、停止、状态、reply、手机回调）、`core/src/pam/phone/phone_tasks.py`（账）、`android/…/hands/PhoneTask.kt`、`PhoneTaskCommands.kt`、`PhoneEngines.kt`（停止信号、让路、phone.task.ask）、`hands/mika/MikaLoop.kt`（在原页等用户）。

本文按块写，每块标明做到哪。**没标「已实现」的是还没做的设计，不能当成现状。**

## 1. 归属与停止（已实现）

### 现场（11-11 14:58–15:09）

- 手机一次只跑一件任务，第二件来了回 `busy：…或先用 phone.task.cancel 停下`。这句话教模型去取消，于是主聊天的付款任务和一个测试旁聊用 `phone.use stop`（只带 device_id）和 `device.invoke phone.task.cancel` 互相取消了好几轮。
- 用户按停止后，付款任务停在一张待批的卡上：`phone.task.cancel` 三次都回 `cancelled:true`，任务仍 `running`，占了手机 7 分钟，直到那张卡被拒掉。
- Core 重启后旧 run_id 查不到，工具让模型去问用户「手机上做到哪了」。

### 根因

- **取消不掉**：手机上的规划循环只在两步之间看停止标记（`StopSignal.requested`）。停在等审批时它挂在 `phone.task.approve` 这次请求里（最长 660 秒），看不到标记；Core 一侧这张卡也没人作废。`cancelled:true` 只表示「标记立上了」。
- **互相取消**：任务没有记是谁发起的。`phone.use stop` 不带 run_id 时按设备找，`device.invoke` 能直接发 `phone.task.cancel`。
- **重启后丢**：任务状态只在 Core 内存里（`RUNS`）。

### 规则

1. **每件任务记着是谁发起的。** `phone_runs` 表一行：run_id、手机、发起的对话、来源（chat / schedule / proactive…）、目标、App、状态、做到第几步。
2. **一个对话只能停自己发起的任务。** `phone.use stop` 给了别的对话的 run_id、或本对话没有在跑的任务时，回 `code=not_yours`，一条命令都不发给手机。`device.invoke` 不能发 `phone.task` 和 `phone.task.cancel`（`phone_use.guard_invoke`）。用户本人不受这条限制：在手机任务卡上、设置 › 设备的列表里点停止走 RPC（第 4 块）。
3. **停止必须真的结束**（`phone_use.stop`），顺序固定：
   1. 这件任务名下待批的卡记为过期（`_void_cards`）。手机上正等这张卡的那次 `phone.task.approve` 立刻拿到 `{allowed:false, decision:"voided", stop:true}`。
   2. 发 `phone.task.cancel {run_id}`。新版手机上等审批、等模型的那一下和停止信号赛跑（`StopSignal.race`），当下返回；`STOP_GRACE_MS`（6 秒）内还没收尾就取消跑任务的协程，后台屏在 `finally` 里收。
   3. `STOP_GRACE_S`（20 秒）后手机仍没交结果（旧版手机、已断线）：Core 取消这次 invoke，把任务记成 `stopped`，再发一次 `phone.task.cancel {run_id, force:true}`。
   喊停之后这件任务不再出新卡；喊停和批准撞在一起按停算，不点。
4. **聊天的停止键只停这一轮回复，不停手机上的任务**（R3-01 / T-029）。派出去这一轮就已经结束了（见下面「派出去就结束」），手机那件有自己的卡，卡上和设备页的停止才停它。按停止时这个对话还有手机任务在做，停止汇报里加一句「手机上的「…」没有跟着停，还在做；要停它，点那张手机任务卡上的停止」（`stop_report.going_lines`），给模型的说明也写明它还在做、结果回来照常说。端上停止时不把带手机任务卡的 `phone.use` 工具步记成「已停止，没拿到结果」（web `toolStep.stopTools`、Android `ChatLogic.stopTools`）。删掉发起它的对话（`Agent.stop_and_wait`）才调 `phone_use.user_stopped` 一并停下。
   还在等结果的那一轮被取消（子 agent 被停、外层超时）：手机那件按第 3 条收掉，记 `stopped_by="caller"`，不算「用户按了停止」（N-C8-03）。
5. **手机在忙时不教模型去停。** 第二件任务回排队中（见第 2 块），写明前面是哪个对话的哪件事、做到第几步，并写明「不要去停」。
6. **卡住的任务由 Familiar 自己清。** 手机报 `busy` 而 Core 账上这台手机没有在跑的任务，说明手机上那件没人等（Core 重启过，或结果丢了）：`reconcile` 用 `phone.task.status` 认出它，`force` 取消，等手机空出来后把新任务重发一次，模型看不到这次 busy。Core 重启后手机第一次连上来（`node.register`）也查一次。有等待者的任务、后台巡视不由这里停。
7. **重启后查得到。** 启动时把账上还在途的任务记成 `interrupted`。`phone.use status` 查到这样的 run_id 时回 `outcome=interrupted`，写明中断前做到第几步、手机上那件已由 Familiar 结束、要接着做就重新 `run`。任何情况下都不让模型去问用户「手机上做到哪了」。
8. **后台巡视让路。** 巡视（`hands/watch/AppWatch`）占着手机时来了用户交办的任务：手机端让巡视停下（最多等 15 秒）再开始，巡视没看完的下一轮再看。
9. **提示词**：`phone.use` 的说明写明（系统提示里的 `shared/phone_routing` 只讲什么事去手机，其余指向工具说明）别的对话的任务停不了、不用 `device.invoke` 发取消、不让用户去退 App 或划掉 Familiar、不问用户「手机上做到哪了」。

### 和 pay-once 的接口

- `phone_use.user_stopped(app, session_id)`：先作废卡再发取消。pay-once 约定的名字，实现在这里；现在只在删掉发起它的对话、用户停掉目标 loop 时调。
- `phone.task.approve` 回包的 `stop`（true = 这次任务到此为止）、`decision="voided"`（卡被作废）：字段由 pay-once 定，这里在「任务被停 / 已结束」时填。
- `_expire_cards` 先把卡记 `timed_out` 再取消等待（`_void_cards` 在前）。

## 2–5. 排队、并行、看得见、接着做（已实现，沿用 Mika（Apache-2.0，见 THIRD_PARTY_NOTICES.md）的做法）

调度沿用 Mika（Apache-2.0，见 THIRD_PARTY_NOTICES.md）的做法（commit `c8178d2`）的任务中心，不另设一套：`TaskRegistry` / `ResourceScheduler` / `ParallelCapability` / `RunInbox` 改写进 `core/src/pam/phone/phone_center.py`，`TaskService` / `FollowUpQueue` / `RunRecovery` 的用法在 `phone_use.py`。文件对照和与 Mika 不同之处见 `third_party/mika/phone-tasks.md`。Mika 的调度在手机里，FAMILIAR 的在 Core：手机只按 Core 的指令跑、停、让路、接回。

### 返回的六种

`phone.use` 的结果都带 `kind` / `kind_label`：做完了（done）/ 要你选（choose）/ 要你批（approve）/ 要你亲手做（hands_on）/ 排队中（queued）/ 没做成（not_done）；还在做是 working。结果到了都自动交回发起的对话（`phone_use.HANDOFF`，agent 的第三个交回来源），模型不轮询。

### 派出去就结束（R3-01 / T-029、T-034）

1. **看得见的对话**（主聊天、旁聊、目标讨论、动态、点子，`VISIBLE_KINDS`）：`phone.use run` 派出去马上回 `kind=working` 和一句 `DISPATCHED`（告诉用户已经开始、结果会在这里说、要停点卡上的停止），这一轮结束。进展在手机任务卡上（`phone_card`，工具调用返回后照样推），结果由交回回合说（`run_handoff`）。`reply` 交给任务后同样马上回；`status` 最多等 `STATUS_WAIT_S`（20 秒）。
2. **定时任务的一次运行**（`tasks._execute`）：派出去回 `DISPATCHED_WORKER`，这一轮结束；`_conclude` 看到还有没回来的手机任务（`phone_use.pending`）就回 `PhoneWait`：运行记录保持 `running`、不发中间话、并发位让出。手机结果回来 → `Agent.handoff_ready` 转给 `Tasks.phone_back` → `_resume` 重新排并发位、在同一个运行会话里接着一轮（输入 = 交回文字 + `task_run_phone_back`），写完才发结果、收尾。还要手机做就再等，一次运行最多接着 12 轮（`PHONE_ROUNDS`）。停在要人的那步（要你选 / 批 / 亲手做、做完待续）且已交回过的不再等：worker 照那次结果写清卡在哪。运行跑着时就登记（`phone_waits`），回合结束那一刻到的结果不会被当成没人收。
3. **目标 loop 的一圈**（`loops._agent_round`）：派出去这一圈就结束（`Round.phone_wait`）：不算没进展，下一圈只排兜底时间（`loop.phone_wait_s`，2 小时；有固定节奏取更早的）。结果回来 → `Loops.phone_back` 记下结果、`loop_wake_why="phone"` 提前起下一圈，输入后面接 `loop_round_phone_back`。用户停掉目标（`loops.stop(reason="user")`）时它派出去的手机任务一起停。结果只记在内存里：Core 重启后接回的照旧作为隐藏消息进那个会话。
4. **子 agent、工作流、主动核实、事件触发**：没有续跑，照旧等到有结果（`phone_use.detached` 为 False）。
5. **不整件重做**：派过手机任务的定时运行超时 / 失败不自动重试（`phone_tasks.dispatched`，手机上可能已经对外做出去了，N-C2-03），照排程等下一次。
6. **等审批让出并发位**（N-D09-02）：定时运行占的位是 `run_center.Slot`，`sentinel.gate` 等人批时 `run_center.yielded()` 先还回去，批完再排队拿回；不在定时运行里时什么都不做。

### 只能在主屏上做的独占整台手机（T-065）

1. **哪些算**（`Center.on_main`）：要用只能在主屏上做的 App（手机报的 `parallel.main_only_apps`，旧手机按 `phone_center.MAIN_APPS`，现在是微信；只看派任务参数里的 `app_hint`（没给就是不知道要用哪个 App，不占主屏；不在 goal 文字里找 App 名，支付方式 `pay_method` 也不算），`phone_use.main_only_app` → `Run.main_only`）；手机没有后台屏（`exclusive`）或第二块后台屏建不出来过（`second_display_failed`）时新排的每一件（`Limit.main_only`）；手机回过忙的那件。已经在后台屏上跑起来的不因为后来屏建不出来就改算。
2. **怎么排**（`Center._blocker` 最前面）：这件或在做的任何一件是主屏的，就等别的都结束（做完待续的收掉）才开始，它在做时别的也都排着；不暂停别的那件，后台来源的也不让路。排队卡不给「先做这件」（`_jump` 也拒绝），只有「排队等 / 不做了」。
3. **手机回忙**（`phone.task` 回 `busy`，含「第二块后台屏没建出来」）：先照旧查是不是没人等的旧任务（`reconcile`）；不是就 `_requeue`：凭证收回、回到队里原来的位置、改按主屏独占、清掉并行能力缓存当场重问（`_refresh_and_drain`），不记没做成、不交回。Core 这边没别的在做时隔 `REQUEUE_GAP_S`（10 秒）再试；同一件最多重排 `REQUEUE_MAX`（5）次，再忙照实报没做成。

### 和用户同时用手机（T-030）

依据 DEC-09 / DEC-49 / DEC-68 / DEC-66 / DEC-01、原则 13。代码：Android `hands/MainShare.kt`（在不在用、让一让）、`hands/display/AgentScreen.kt`（`openShared` / `takenAway` / `returnToRecents`）、`hands/mika/MikaScreen.kt`（port 里接上）、`hands/display/TaskEndScreen.kt`（结束时要不要挪到主屏）、`hands/PhoneTaskCommands.kt`（主屏先问）、`service/Notifier.kt`（常驻通知）、`MainActivity.kt`（批完回原界面）。

1. **用户在不在用**（`MainShare.Presence`）：在用 = 亮屏没锁、2 分钟内碰过屏幕。「碰过」从无障碍读到的主屏事件算（点、长按、改字、切换窗口、触摸开始 / 结束；在 Familiar 里打字也算），Familiar 自己在主屏上动手前后 1.5 秒内的事件不算，滚动不算（轮播图自己会滚）。安卓 12 及以下事件不带屏号，只对这几类去问窗口在哪块屏。
2. **后台屏上做的不挪用户眼前的 App**（`openShared`）：要用的 App 正开在用户屏幕前台、他在用时不挪，卡上推一句「「X」正开在你的屏幕上，等你离开它再接着做」，等他离开它或不用手机（最多 30 分钟）再挪过来，从他停下的那一页接着做；一直在用就照实交回（needs_user）。
3. **任务被挪走**（`takenAway` → `MikaScreen.reclaim`）：后台屏上那个 App 被用户从最近任务拿到主屏（Familiar 自己交给用户的不算），每次读屏前看一眼：不跟他抢，等他离开或不用手机再挪回后台屏接着做。
4. **主屏路线**（没有后台屏、微信这类只能在主屏做的）：开始前用户在用就经 `phone.task.ask`（选项卡）问「要占用你的屏幕，现在可以吗」〔现在可以 / 等我用完再做〕，点「现在可以」或在聊天里回「可以」「好」就做；说等、没回、Core 不认 `phone.task.ask` 时等他不用手机（最多 30 分钟）再做，等不到照实交回、不占屏。没在用（锁屏、灭屏或 2 分钟没碰）直接做。
5. **主屏上一碰就让**（`MainShare.beforeAct`，节点树和截图两个引擎的 port 都接）：每一步动手前，锁屏 / 灭屏、或 Familiar 上一下之后用户碰过屏幕，就推一句「你在用手机，Familiar 先让开，你停手后接着做」/「手机锁屏了，解锁后接着做」，等到亮屏解锁且他停手 6 秒；这一步不做，回给模型「页面可能变了，先看这一屏再接着做」，重新看屏再定。进展里这类状态句的 step 写 0，Core 记在上一步的号上。
6. **批完回原界面**：从别的 App 点审批通知进到 Familiar 批的，那张卡一批完 `moveTaskToBack` 回原来那个 App；本来就在 Familiar 里的不动。
7. **任务结束不挪回主屏**（`TaskEndScreen`）：后台屏上做的任务结束 / 停下时，屏上的 App 留在后台屏上随屏关闭，不挪到用户的主屏（以前的「还回最近任务」`returnToRecents` 会让主屏闪一下美团 / 12306，录屏里也拍得到，已去掉；用户前台是 Familiar 还是别的 App 都一样）。只有两种情况挪：要用户亲手做的那一页（登录、验证码、系统授权框）由 `handToUser` 挪，通知上写明要他做什么；用户在卡上明确要「去手机上看」（卡上还没有这个入口，函数已留 `userAsked`，加入口后接上）。每件任务落 `display`（`background` / `main`）和 `returned_to_main` 到 `phone-runs/<run_id>/card.json`，查录屏不用猜。
8. **常驻「Familiar 正在操作」**：手机上有交办的任务在做（后台巡视不算）就常驻一条通知，写在做什么，带「停止」——停下这台手机上 Familiar 交办的全部，Core 收到的结果是停下了。不响、不弹、不带数字。

没做：安卓上的 Mika DeviceStateWatcher 没整套搬（只做了锁屏 / 灭屏和被挪走两样）；主屏上让开后不核对是不是还在原来那个 App 的那一页（交给模型看屏判断）；都没在真机上试过。

### 一个 App 一件（T-031）

「同一个 App 同时只做一件」按包名比（`phone_use.app_key` → `Run.app_key`，`phone_center.app_key_of`）：App 使用知识认得的名字、别名、包名都换成它的主包名，美团 / 美团外卖 / `com.sankuai.meituan` 算同一个；认不得的按名字比（去空白、大小写、尾巴上的 App / 客户端）。没给 `app_hint` 时从 goal 里认（`Store.match_task`），认不出就不按 App 排队。「先做这件」挑要让路的那件也按这个键。

### 排队与选择（§2）

1. `Center.try_start` 回三种：开始 / 排队（第几个、前面是什么）/ 同一对话已有一件（排在它后面，提示「是补充就用 reply」）。从不回 busy。
2. 挡着的原因（`Center._blocker`）：同一对话的做完待续那件（收尾后开始）、同一个 App（`app_holder`）、名额满、后台来源挡着用户交办的（能暂停就让它暂停）。
3. 用户交办的被别的对话交办的挡着：聊天里出选项卡「先做这件 / 排队等 / 不做了」，不选就排队。「先做这件」让挡着的那件 `phone.task.pause`（页面和做到哪都留着），这件做完它 `phone.task.resume`；手机不能暂停、挡着的也不是做完待续时没有这个按钮。「不做了」= `cancel_if_queued`。
4. 后台来源（定时任务、巡视、主动产出）挡着用户的：后台那件让路，不出按钮。用户的挡着后台的：后台那件安静排队。
5. 一件结束（`Center.ended`）按先来先到放行；让路中的先接着做，再放排着的。

### 并行（§3）

同时几件 = `phone_center.detect(手机报的 parallel)`：SDK ≥ 34、不是低内存机、第二块后台屏没建失败过、有 shell 通道（不是 `exclusive`）时取用户上限（默认 2，最多 3），否则 1。同一个 App 同时只做一件。上限 ≥ 2 时等用户（要你选 / 要你亲手做 / 做完待续 / 让路中）不占名额；上限 1 时等着的仍占着那块屏。手机侧（`PhoneTaskRunner`）只守底线：每件各占一块后台屏，在主屏上做的同时只有一件，最多 4 件，第二块屏建不出来就记下报给 Core。

### 看得见（§4）

设置 › 设备 下「手机上的任务」：在做的在前、排着的按顺序，每行写目标、哪个对话、哪个 App、状态（在做 / 等你回答 / 等你批准 / 做完了，等你下一句 / 让路中 / 排队中 · 第 N 个 / 正在停），带停止（`phone.tasks.list` / `phone.tasks.stop`，web `pages/PhoneTasks.tsx`、Android `ui/PhoneTasksGroup.kt`，页面开着时每 3 秒拉一次）。界面上的停止是用户本人点的，哪个对话的都能停；模型经 `phone.use stop` 仍只能停本对话的。`phone.use status` 不带 run_id 时也列出这张表（每行 `mine`）。

### 接着做（§5）

1. **收件箱**（`phone_center.Inbox`，同 Mika RunInbox）：`phone.use reply` 按任务此刻在做什么交给它——在问用户就是回答，交给用户时是交还，做完待续时接着做，在做就是插话（下一次 `llm.proxy` 的 system 里加一节「用户在这件任务中途说的话」），已结束就作为下一件开始（目标带上一件是什么、从当前页面接着做）。别的对话的 reply 回 `not_yours`。
2. **手机在原来那一页等**（`phone.task.ask`）：`ask_user` 带 2–5 个选项出成按钮，点了和打字一样过统一收话口、起一轮主模型（`chat_rpc._card_send` 认 `data.phone`，来源章 ref 带 `phone{run_id, kind, ask_id}` 和这个按钮的结构化动作 `action`），主模型调 `phone.use reply` 转给任务（工具以点击记录为准，成功后才把卡标成已选；任务已结束回「这件手机任务已经结束了」）；`hand_to_user` 先把后台屏上的那一页挪到主屏（`AgentScreen.handToUser`），发带「好了」的通知，点了经 `phone.task.handback` 交还、挪回后台屏接着做；`done` 不收尾，页面留着等下一句，闲置 10 分钟（`PARK_S`）收尾，还有没交出去的插话时不收（closeUnlessSteered）。用户回了话步数重新算，run_token 的时长和调用次数也重新算（`llm_proxy.renew`）。
3. **说实话**（0.3.9.28 真机第三轮）：交给用户时手机挪完要看到主屏最上面确实是那个任务才报 `foreground`（没挪成就挪回后台屏），并报 `locked`；Core 照实说「已挪到主屏 / 没挪成、请自己打开 / 解锁后能看到」。交回和唤醒那一轮（投递回合）能用 `phone.use` status / reply / stop，唤醒轮还能 run；交回材料带 `approvals`（在哪个 App 点什么、怎么批的、手机点没点；Familiar 没记批准的是哪台设备）。排队回包叫模型告诉用户后结束这一轮；同一轮对不在做的任务 status 超过 2 次回 `poll_limit`，同一件重发 run 回原来那件。
4. **等多久**：问用户 15 分钟、交给用户 30 分钟、做完待续 10 分钟；没等到就照旧以 needs_user / done 结束，用户之后再说就作为下一件开始。
5. **旧版**：手机没有 `phone.task.ask` / `pause` / `attach` 时 Core 按旧手机走——一次一件、排队、needs_user 就结束、reply 作为下一件、重启接不回就结束并告诉一次；Core 不认 `phone.task.ask` 时新手机照旧结束任务。

### 重启找回

排着的连参数记在 `phone_runs.params`，Core 重启后照旧排（Mika FollowUpQueue：宁可重跑，不能丢）。手机第一次连上来时 `phone_use.recover` 问 `phone.task.status`：账上在跑、手机上也在跑、手机有 `phone.task.attach` 的，凭原 run_token 接回（`llm_proxy.restore`，手机不中断，结果从 attach 交）；其余记 `interrupted`、不从中间续跑，告诉发起的对话一次（`phone_runs.told`，同 Mika RunRecovery）；手机上有、账上没有或接不回的由 Core `force` 结束。启动 120 秒内手机没连上来，账上在跑的同样记中断。

### 没做的

- Mika 任务结束后按规则留 App（`AppsAfterTaskEnd` / `finishDisplay` / `resumeKept`）：要 `IPamShell` 新方法，归 perm-zero。FAMILIAR 用「做完待续留 10 分钟」代替。
- Mika 收到插话时打断正在进行的那次模型调用重来：没搬，插话在下一次调模型时带上。
- 截图引擎（S1，`VisionLoop`）的 ask_user / hand_to_user 还是直接结束任务，没接 `phone.task.ask`。
- 真机上的并行（Android 14+ 两块后台屏同时做）、交给用户后挪回后台屏，都没实测。

## 验证

- Core：`core/tests/test_phone_tasks.py`（假手机节点：等审批时取消、手机不理会取消、停止键不停手机任务而删对话停、派出去就结束并由交回回合说、定时运行让出并发位并在结果回来后接着做、派过手机的运行不重试、等审批让位、等结果的那轮被取消记 caller、跨对话取消被拒、清掉没人等的旧任务、重启后查旧 run_id、账）；`core/tests/test_goal_loop.py`（一圈派了手机任务先结束、结果回来提前起下一圈）；`core/tests/test_phone_center.py`（排队不回忙、三按钮、后台让路、同一对话排后面、并行与同 App 排队、App 按包名比、微信独占不给先做这件、主屏手机等而不暂停后台、手机回忙重新排队并重问并行能力、选项回任务、做完 reply 接着做、插话进 llm.proxy、跨会话 reply 被拒、交还、问时停、旧手机 reply 作下一件、重启接回 / 旧手机收尾 / 过期、界面列表与停止、并行条件）。
- Android：`PhoneStopTest`（等审批 / 等模型时喊停当下结束、强制结束只动自己那件、巡视让路）；`PhoneAskTest`（选项解析、问用户 / 做完 / 交给用户在原页等并接着做、旧 Core 照旧结束、没等到、等用户时喊停、让路与停、同时几件、接回）。
- Web：`web/test/phoneTasks.test.ts`。
- 真机：见 内部规格文档（未随仓库发布） 里 phone-tasks 各块的就绪行。

## 没点名 App 时默认用哪个（2026-11-20 用户定）
订机票、订酒店、买火车票（下单办理）、点外卖：用户没点名 App 时默认美团。来源只有一处：App 知识文件 `knowledge/apps/meituan/APP.md` 的 `default_for`，`Store.default_app(goal)` 读它；`phone.use run` 没给 `app_hint` 时用它补上「美团」。goal 里点名了任何 App（名字、别名、包名；场景词不算点名）就不补，用户说「用携程订」照做。只查车次余票票价走接口，不受影响。携程、12306 的知识文件保留，注明默认不走。

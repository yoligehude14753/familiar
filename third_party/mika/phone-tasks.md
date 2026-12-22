# Mika → PUSE：手机任务的排队、并行、插话 / 回答、交给用户、重启找回（0.3.9.8）

来源：https://github.com/wangzan101/mika ，commit `c8178d218dd13bbaa1a2a78a8bcf43d14a901a20`（2026-11-11），Apache-2.0（本目录 `LICENSE`、`NOTICE`）。
Mika 的调度在手机 App 里；PUSE 的手机任务由 Core 派、由 Core 收结果，所以调度语义整段搬到 Core（Python），手机只按 Core 的指令跑、停、让路、接回。

## Mika 的设计

1. **任务中心**（`app/…/task/TaskRegistry.kt`、`TaskService.kt`、`TaskCenterState.kt`、`TaskRun.kt`）：`tryStart` 回 `Started` / `Queued(position)` / `AlreadyRunningInConversation`，从不回「忙」；一件结束（`onEnded`）按先来先到放行排着的；排着的可以 `cancelIfQueued` 直接拿掉。
2. **资源**（`task/ResourceScheduler.kt`）：同一个 App 同时只在一块屏上跑（`reserveApp`），两件要同一个 App 就排队。
3. **并行能力**（`task/ParallelCapability.kt`）：Android 14（SDK 34）及以上、不是低内存机、第二块副屏没建失败过，才能同时跑多件；用户上限默认 2，最多 3。Mika 默认关着（`parallelTasks`），PUSE 按产品要求默认开。
4. **同一对话的后续**（`task/FollowUpQueue.kt`、`core/…/action/FollowUp.kt`、`ui/FollowUpBar.kt`）：同一对话在跑时再说一句，`Steer` 插进在跑的那件，`Queue` 排在它后面；排着的落盘，重启不丢。
5. **收件箱**（`core/…/core/run/RunInbox.kt`、`RunContracts.kt` 的 `RunPhase`）：`steer` / `answer` / `handBack` / `cancel`，回执 `Accepted` / `NoPendingInteraction` / `NextTask` / `Closed`；要收尾时还有没交出去的插话就不收（`closeUnlessSteered`）。`ask_user` 带 2–8 个选项，等 15 分钟；交给用户亲手做不设超时。
6. **重启**（`task/RunRecovery.kt`）：不从屏幕中间续跑，只告诉发起的对话一次「被中断了」。
7. **界面文案**（`res/values-zh/strings_task.xml`、`strings_chat.xml`）：「排队中:前面还有 %d 个任务」「排队中:等另一个任务做完再开始」「排队中 · %d 件」。

## PUSE 的实现

| PUSE 文件 | Mika 来源 | 方式 |
|---|---|---|
| `core/src/pam/phone_center.py` | `TaskRegistry.kt`、`ResourceScheduler.kt`、`ParallelCapability.kt`、`RunInbox.kt`、`RunContracts.kt` | 改写成 Python：`Center.try_start` 同三种结果，`ended` 先来先到放行，`cancel_if_queued`，`app_holder` 即 `reserveApp`，`detect` 同并行条件，`Inbox` 同四个动作和回执 |
| `core/src/pam/phone_use.py` | `TaskService.kt`、`FollowUpQueue.kt`、`RunRecovery.kt` | 改写：`run` 回「排队中」不回 busy；`reply` 按收件箱语义（在问 = 回答，交给用户时 = 交还，在做 = 插话，结束了 = 下一件）；排着的写进 `phone_runs.params`，重启照旧排 |
| `core/src/pam/phone_tasks.py`、`db.py` | `FileFollowUpStore`、`RunRecovery.kt` | 账上加 `token` / `params` / `told`；中断只告诉一次 |
| `android/…/hands/PhoneTask.kt`（`PhoneTaskRunner`） | `TaskRegistry.kt`、`ResourceScheduler.kt` | 只留手机侧底线：每件一块后台屏、主屏上同时一件、最多 4 件、第二块屏建失败记下（`second_display_failed`，报给 Core 的 `detect`）；`pause` / `resume` / `attach` 照 Core 的指令做 |
| `android/…/hands/PhoneEngines.kt`（`PauseGate`、`PhoneCoreLink.ask`）、`hands/mika/MikaLoop.kt` | `RunInbox.kt`、`RunContracts.kt` | 问用户 / 做完 / 交给用户时在原页等 `phone.task.ask` 的回包，回了话步数重新算接着做；`ask_user` 选项 2–5 个 |
| `android/…/hands/display/AgentScreen.kt`、`service/Notifier.kt`、`Receivers.kt` | `TaskService.kt` 的交给用户 | 那一页挪到主屏、发带「好了」的通知，点了交还并挪回后台屏 |
| `web/src/pages/PhoneTasks.tsx`、`android/…/ui/PhoneTasksGroup.kt` | `ui/FollowUpBar.kt`、`strings_task.xml` | 设备页列出在做和排着的，状态字照 Mika 文案（「排队中 · 第 N 个」），带停止 |
| `core/tests/test_phone_center.py` | `FollowUpQueueTest`、`FollowUpDrainTest`、`ResourceSchedulerTest`、`ParallelCapabilityTest`、`RunInboxTest`、`RunRecoveryTest` | 同场景改写成假手机节点上的测试 |

## 和 Mika 不一样的地方（及原因）

- **等用户不占名额**：手机挂在「要你选 / 要你亲手做 / 做完待续 / 让路中」时，上限 ≥ 2 不算在跑（phone-tool-gaps B3）；上限 1 时等用户仍占着（只有一块屏）。
- **用户交办的优先**：后台来源（定时任务、巡视、主动产出）在跑时，用户交办的让后台那件暂停让路，不弹按钮；Mika 没有后台来源。
- **排队三按钮**：别的对话的任务挡着时出「先做这件 / 排队等 / 不做了」，默认排队；「先做这件」让挡着的那件暂停（页面和做到哪都留着），这件做完它接着做。Mika 只有排队，没有插队。
- **做完后页面留 10 分钟**：做完了不立刻放屏，等同一件事的后续（产品设计 §5）；Mika 是 `finishDisplay` / `resumeKept` 按规则留 App 后放屏，那一段要 `IPamShell` 新方法，归 perm-zero，本次没搬。
- **插话的送法**：Mika 把插话追加成一条用户消息；PUSE 在下一次 `llm.proxy` 的 system 里加一节「用户在这件任务中途说的话」，旧版手机也能收到。Mika 遇到插话会打断正在进行的模型调用重来，这一点没搬。
- **交给用户**：Mika 等用户点「我来处理」才挪屏；PUSE 按产品要求立刻把那一页挪到前台、发通知，用户点「好了」交还。
- **重启**：新版手机上还在跑的那件凭原凭证经 `phone.task.attach` 接回（手机不中断）；旧版手机接不回的由 Core 结束并告诉发起的对话一次，同 Mika。

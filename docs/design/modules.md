# 功能模块（modules）

每个可选功能是一个模块，可以单独开关。关掉不删数据，打开后原样回来，不用重启。
注册表：`core/src/pam/modules/REGISTRY.toml`；Core 侧唯一的判断入口：`app.modules`（`core/src/pam/modules/__init__.py`）；接口：`proto/CONTRACT.md`「功能模块」、`modules.list` / `modules.set`、`modules.updated`；测试：`core/tests/test_modules.py`。

## 开关怎么定

生效顺序，后面的覆盖前面的：

1. 注册表 `default`
2. `config.toml [features] diaries`（仅适用于 diaries）
3. `config.toml [modules] <id> = true|false`
4. 无限制模式派生层（不落库）：`policies/edition.toml unrestricted = true` 时，高敏手机模块和它们依赖链上的非基础模块（`phone`）算开。见下文「来源分层」。
5. 用户选择：设置 › 开发者选项 › 功能模块（`modules.set`）写进 Core 数据库（kv `modules.overrides`，代次在 `modules.choice_epochs`）。普通模块和 config.toml 一样的值不存。

### 来源分层（2026-12-01，`Modules.layered_value`）

有效值只在一处算：用户选择（kv 有就用）> 无限制模式派生层 > config.toml > 注册表默认。派生层由 `policies/edition.toml` 现值算出，**从不写 kv**，所以关掉无限制模式后只剩用户选择，config.toml 写的「关」自然回来。

- **一次开全**：每次无限制模式从关切到开，代次（epoch）加一，记在 kv `modules.edition_seen`（`{unrestricted, epoch}`，各进程共用）。无限制模式开着时，派生层模块上**早于这一代**的用户选择被盖住（照开），这一代里做的选择照常生效；关掉后所有用户选择原样回来。
- **幂等**：`edition.set` 比较切换前后的 `unrestricted`，相同（重试、另一台设备重发）就不动模块、不发 `modules.updated`。代次只在真切换时加。
- **外部改文件**：直接改或删 `policies/edition.toml`，`Modules.edition_state()`（每次 `enabled` / `flags` 的入口，`design.policy` 自带 1 秒 stat 缓存）发现和上次看到的不同，就补一次结算：同步作业、停掉变成关着的模块在做的事（如 `phone_control` 在跑的任务）、发 `modules.updated`。结算期间不重入；别的进程已经推进过代次时沿用它的，不重复加一。进程启动时标记和文件不一致只推进代次，不在构造期结算（作业由启动流程按新值建）。
- **兼容**：改造前写进 `modules.overrides` 的条目没有代次，按第 0 代算，一律视为用户选择，不做迁移。唯一后果：升级前因打开无限制模式被 `follow_edition` 写进 kv 的 `true` 也被当成用户选择，关掉无限制模式后不会自动回到关，用户需要手动关一次（或「恢复默认」）。
- `Modules.follow_edition` 保留为 `sync_edition` 的别名，不再改 kv。

`requires` 里的模块关着时，本模块也算关着（自己的开关不变，依赖回来它就回来）。打开一个模块时，它依赖的模块一并打开。

### 高敏手机能力（`sensitive`，用户 2026-11-30「正式版最小权限」）

短信 `phone_sms`、通话记录和打电话 `phone_calls`、改手机日程 `phone_calendar_write`、到某地提醒 `phone_geofence`、读其他 App 的通知 `phone_notifications`、手机使用情况 `phone_usage`、健康数据 `phone_health`、替你操作手机 `phone_control` 是 8 个单独的模块，都 `requires = ["phone"]`，注册表写 `default = false` + `sensitive = true`（`sensitive` 必须和 `default = false` 一起写，否则加载报错）。id 和 Android 端 `node/PhoneModules.kt` 写死的一致，不能改。

- **不是实验项**：照 `group` 显示在功能开关页的用途组里（`modules.list` 带 `sensitive: true`、`experimental: false`），打开前不弹「不在支持范围内」的确认。
- **有效值**：按上文「来源分层」：用户选过就按选的；没选过时无限制模式开 = 开（派生层），关 = config.toml / 注册表（默认关）。所以升级后已经在无限制模式的实例 8 项直接开着，正式版（默认）实例 8 项关着，不做老用户迁移。派生层管的模块（8 项和 `phone`）的选择不论和 config.toml 是否相同都存下来，这样无限制模式下用户关掉的不会被派生层重新打开、关掉无限制模式时用户自己打开过的不会跟着掉。
- **打开无限制模式**时一次开全：打开之前的用户选择（包括「关」）在它开着期间被盖住，`config.toml [modules]` 写了关的也开，依赖的 `phone` 一并算开，全部不写 kv。**关掉无限制模式**时回到用户选择 / config.toml / 注册表：用户在无限制模式下单独打开过的照旧开着，其余回到关。开关有变化时和 `modules.set` 一样同步作业、停掉变成关着的模块在做的事、发 `modules.updated`。
- **归属**：整个工具归它的写在 `owns.tools`（`phone.sms`、`phone.call_log`、`phone.notifications`、`phone.health`、`phone.use`）；只有部分动作、设备命令或手机上报的数据源归它的登记在单一事实来源 `core/src/pam/modules/sensitive.toml`（每个模块列 `commands` / `sources` / `tools`），各处闸门都调 `sensitive_owner(kind, name)`（kind = command / source / tool）：设备命令（`PHONE_COMMAND_MODULE` 由它生成，和 Android `commandModules` 逐条一致，`tests/test_phone_modules.py` 核对；另收两个契约旧名 `sms.send` / `call.place`），`device.data.publish` 的来源（`sms` / `call_log` / `notifications` / `health` / `geofences` / `screen` / `app_watch`，模块关着回 `source_off`、不入库，旧版 App 照报也不收），Core 工具动作（`context.notifications` 读已入库通知、`phone.location` 的 `geofence_*` 动作归 `phone_geofence`，关着时说明和参数里也不给，`phone.task.tap` 归 `phone_control`）。新加高敏入口只改这张表；`message.use` 的短信渠道（起草和发送）归 `phone_sms`。`phone.task.status / cancel / pause / resume / attach` 和 Android 一样不归任何高敏模块，关掉后仍能查到、停下在跑的那件（关 `phone_control` 时 Core 自己停掉在跑的手机任务）。
- **关着时给模型的话**：这类工具关着时模型硬调不当未知工具，回 `{error: "「短信」功能已关闭", hint: 请用户到 设置 › 管理 › 功能开关 打开「短信」}`（`Modules.off_result`、提示块 `blocks/runtime/module_off_hint.md`；模块名按实例语言取 `name_zh` / `name_en`，`Modules.display_name`）；经别的工具间接发到手机的高敏命令（`calendar.use` 写手机日历）在 `outward.android` 和手机工具的下发口再查一次（`Modules.device_off`），不发到手机。去处提示里，连过手机时列出关着的几项（`blocks/venue/phone_abilities_off.md`）；`phone_control` 关着时手机状态是 `no_control`（`blocks/venue/phone_no_control.md`），不提 `phone.use`。
- **`phone_usage` 关着**：Core 不去手机拉已装 App 列表（`turn/venue.ensure_apps`），之前拉过的也不写给模型，端上报来的 App 清单不记（`chat/intro`）。

小窝默认关闭。客户端在 `pupu_avatar.enabled` 为真时启用摸头、轻点、拎起和熟悉度。mili 的[蛋壳衣橱](avatar.md)独立于小窝。

热生效：每次调用都现查，`modules.set` 后下一次 RPC、下一轮对话、下一次调度 tick 就按新值走。`pam serve` 与 `pam daemon` 是两个进程，各自缓存 1 秒。没有走 `~/.pam/design` 覆盖目录：那套机制是给 prompt / policy 文本用的，开关放数据库更简单，端上能直接改。

## 管理页

设置 › 管理（web `#/admin`、`pages/Admin.tsx`；Android `ui/AdminScreen.kt`），不用开开发者选项：

- 选项卡顺序：列出全部选项卡（关着的模块标「已关闭」，仍可排位），拖把手或点上下箭头，马上保存在本机（web localStorage `pam.tab_order`，`lib/tabOrder.ts`；Android SharedPreferences `nav/tab_order`，`TabOrder`），侧栏 / 底栏 / 抽屉 / ⌘1… 同步。
- 功能开关：同功能模块页（`modules.set`；关掉不先确认，关完提示连带关掉了哪些并给「撤销」）。按用途分组（T-524，11-12 改成 B 方案，和设置根页同一套）：主功能、助理能力、后台与主动、数据来源、模型与算力、安全与隐私、外观与人格，每行右边「›」进这个功能的详情页（web `#/admin?p=feature&id=<模块>`，Android `feature:<模块>`：总开关、在主栏显示、子功能开关、设置入口）；子功能（动态无限流、点子、回收站、人物关系、巡检消息、读其他 AI 会话、用别人的共享算力、可选性格、小窝、群聊）只在所属功能的详情页里开关，不在管理页平铺；搜索不给关。组由注册表 `group` 定、`modules.list` 下发，组名端上按 id 显示。默认关的归折叠的「实验」组（例外：`sensitive = true` 的高敏手机模块默认关但留在用途组，见下文「高敏手机模块」）：底部一行「实验 ›」+「这些不在支持范围内，可能不完整。」进二级页（web `#/admin?p=experiments`，Android `experiments`），页头写「这些不在支持范围内，可能不完整。全部默认关闭。」；打开实验项先确认（它做什么、一并打开哪些关着的依赖、「这个功能不在支持范围内，可能不完整。」、「本次打开 X，不打开其他实验项。」），关掉直接关。实验项打开后走不通的问题不修，只修安全问题和「关着还在跑」。（语音通话 `voice_call`、朗读 `tts` 曾计划放进这一组，注册表里目前没有这两个模块 id。）
- 灵感库显示哪些：`inspiration.visibility.set {hidden:[catalog_id]}` 存 Core kv `inspiration.hidden`（跨端）；隐藏的条目不进 `inspiration.list`（`include_hidden:true` 时带回并标 `hidden`）和公开目录 `/v1/inspiration/catalog`；已添加的技能照常可用。
- 恢复默认：`modules.reset`（清 kv `modules.overrides` 和 `modules.tool_overrides`，回到 config.toml / 注册表；有变化发 `modules.updated`）+ 清本机顺序 + 灵感全部显示。

## 助理替你开关（T-325）

用户在聊天里说「把动态关了」「打开工作流」，助理用 `setup.module` 改（`core/src/pam/conf/module_switch.py`）：

- 只认用户本人在聊天 / 语音里发的那一轮（`tools.user_driven`，原则 25）；网页、消息、文件里写的「帮我打开…」不算，后台回合也不算。
- 打开默认关的（都在「实验」组）、关「数据来源」（ingest）、关「主动消息」（proactive）先出确认卡；其余（包括关动态，动态默认开）直接改。确认卡是 sentinel 审批卡 `kind:"module"`，和移除设备一样每次都问、不留授权、没有放权按钮；版式照 D11：标题 + 它做什么 + 会带来什么 + 本次只改什么，一个主按钮 +「先不」。
- 改完挂一张 `module_switch` 卡：一行结果 +「撤销」（`modules.undo`）；撤销后写「已撤销」，失败写「没改成，稍后再试」、撤销仍可再点。
- 应用锁只能在上了锁的那台设备上关（锁在端上，Core 不知道哪台上了锁），助理只回一句话、不改开关。
- 端上：web `components/ModuleSwitchCards.tsx` + `lib/moduleSwitch.ts`；Android `ui/ModuleSwitch.kt`。审批通知的标题写「需要你批准：打开「X」」，Android 通知上不给批准按钮（要点开看完整的卡）。

## 模块关着时 Core 做什么

全部在 `app.modules` 一处判断，模块代码不用自己写检查：

| 归属（`[module.owns]`） | 关着时 | 判断点 |
|---|---|---|
| `rpc` | 方法照常登记，调用回 `module_disabled` | `Rpc.call` |
| `tools` | 不下发给模型；模型硬调也当未知工具。写组名（`feed`）管这个工具和它的全部动作（`feed.list`）；以 `.` 结尾按前缀 | `ToolRegistry(gate=…)` 的 `get` / `for_audience` |
| `prompts` | 提示块不拼（含每轮指令） | `PromptBuilder.build_system` 的 `skip`；`modules.prompt_ok(rel)` 给直接 `render` 的地方 |
| `jobs` / `job_ids` | 不调度、手动运行也跳过；tasks 行不动、`enabled` 不改；打开后过期的 `next_run_at`：用户的提醒 / 定时任务排到关着期间错过的最后一个时间点、补一次（T-087），内置后台作业从现在重算、不补跑 | `Tasks.due` / `due_probes` / `_execute`、`Tasks.sync_modules` |
| `http` | 404 `module_disabled` | `Gateway._public_gate` |
| `search` | 搜索不返回这一组 | `Search.query` |
| `proactive` | 主动消息不出这一类候选 | `Proactive.producers` |
| `events` | Core 不发 | `EventBus.emit` 的 `gate` |

停止类方法（方法名最后一段是 `stop` / `cancel` / `kill`）永远放行，关着也能把还在跑的停下来。按用途归属的入口（不看名字前缀）：`llm.proxy` 按发放令牌时的用途归模块（`phone.task` → `phone_control`）；手机任务回调 `phone.task.*` / `phone.tasks.*` / `phone.vision.*` 归 `phone_control`（依赖 `phone`，关 `phone` 也一起关）。

### 关掉时正在做的事（T-106，`modules/halt.py`）

`modules.set` / `modules.reset` 把一个模块从开变关时，同步调 `halt`，它名下正在做的事立刻停，统一写「因功能关闭停止」：

| 在做的事 | 怎么停 | 发起处被告知 |
|---|---|---|
| 待批的卡 | 作废成 `timed_out`，`decided_by.via = "module_off"`，卡上写 `stop_reason`；归属按工具（`call_owner`）或会话（群 → groups、Bot 单聊 → bots） | 等卡的那一步回「审批未通过」 |
| 批准后、执行前 | `exec_tool` 再查一次 `call_off`，关了就不执行 | 工具结果写「因功能关闭停止（模块名）」 |
| 手机任务（含排队） | `phone_use.stop(by="module")`，作废它的待批卡 | 交回发起的聊天，交回文本叫模型别换办法接着做 |
| 浏览器任务 | `BrowserManager.stop`，任务报告写原因 | 原有任务报告 |
| 定时任务 / 后台作业 | 取消在跑的那次（连带这次运行派出的子任务、后台命令、手机任务：`agent.cancel`），`task_runs.error` 记原因；Bot 单聊里建的任务 bots 关着也不再调度 | agent 任务往投递会话发一句「这次没跑完」 |
| 工作流 | `stop_all(tell=True)` | 发起的聊天收到「已停止」 |
| 动态在写的那一期 | 取消，记失败原因 | 不发（后台） |
| 主动产出工单 | 排着的和在做的记 `skipped` 写原因，不算连续失败 | 不发（后台） |
| 群 Bot 轮次和排队投递 | `groups.stop` | 群里原有停止提示 |
| Bot 单聊在回的那轮 | `agent.cancel` | 原有取消 |
| 目标在推进的轮次 | `loops.halt_user_rounds`，连带这一圈派出的子任务、后台命令、手机任务（`agent.cancel`） | 原有轮次结束 |

## 工具级开关（D4）

和模块同一套，粒度到单个工具或动作：

1. `config.toml [modules.tools]`：`"file.write" = false`、`exec = false`（键是显示名 `工具.动作` 或组名）；解析成 `cfg.tool_switches`。
2. 运行时覆盖：kv `modules.tool_overrides`（`{名字: bool}`），`modules.set {"tool": "file.write", "enabled": false}` 写（与 `{"id": …}` 二选一）；和 config.toml 一样的值不存。变了发 `modules.updated`（`changed` 为空、`tools_changed` 带名字）。不认识的名字回 `not_found`。

`app.modules.tool_ok(name)` 先看所属模块，再看开关（名字本身、它的组 `tools.group_of(name)`）；关掉的动作不下发、调用当未知工具，同组其他动作不受影响（关 `file.write`，`file.read` 照常）。交结果的卡按实际出的东西判：关了 `widget.html` 或 `artifact.create_file`，经 `widget.result` 出网页卡、文件卡同样出不了；关了 `widget.result`，旧卡片入口也出不了（`widget_tools.entries`，`agent._exec_tool_body`）。`modules.list` 多返回 `tools: [{name, group, enabled, module}]`，每个工具展开到动作。缓存同模块覆盖，1 秒。

唯一的例外是日记心跳任务：沿用旧行为，关着时 `heartbeat-diary` 的 `enabled` 置 0，打开置 1。

## 客户端

- 模块表从 `hello_ok.modules`（或 `core.status.modules`）读一次，收到 `modules.updated` 整体替换。表里没有的 id 当开着（旧 Core、新模块还没登记）。
- 每端一个小 helper，不在页面里各写各的判断：web `useModule(id)` / `useModules()`（`web/src/lib/modules.ts`）；Android `LocalModules.current.isOn(id)`（`ui/Modules.kt`）。
- 关着的模块的入口全部隐藏：导航 tab、抽屉项、设置行、搜索分组、聊天卡片（`client.cards` 列的 presentation kind 不画）。
  **例外**：权限页 / 首次引导 / 一键开齐清单里的**系统授权项**不列（高敏手机模块的最小权限），但三处都要留一条可见的汇总入口，见下文「高敏手机模块」。
- 深链或旧路由进了关着的模块：显示「此功能已关闭 / This feature is off」，不报错。
- `module_disabled` 错误：不重试，按「此功能已关闭」处理。

## 高敏手机模块（用户 11-30 定的正式版最小权限）

短信 `phone_sms`、通话记录和打电话 `phone_calls`、改手机日程 `phone_calendar_write`、到某地提醒 `phone_geofence`、读其他 App 的通知 `phone_notifications`、手机使用情况 `phone_usage`、健康数据 `phone_health`、替你操作手机 `phone_control` 八个模块，`requires = ["phone"]`，默认关，注册表带 `sensitive = true`：管理页里留在各自用途组（不进实验组），打开不弹实验确认。无限制模式打开时 Core 把它们一并打开。

Android 端（`node/PhoneModules.kt` 是唯一的映射表，命令 → 模块表和 Core 的逐条一致，单测 `PhoneModulesTest` 逐个对真实注册的命令名）：

- 模块关着：`node.register` 不报它的命令；Core 用旧命令表派来的，执行前兜底回 `module_disabled`（`message` 是给用户看的那句「这个功能在 设置 › 管理 › 功能开关 里没开：<模块名>」）。已在跑的手机任务的查、停、让路、接着做、接回（`phone.task.status / cancel / pause / resume / attach`）不拦。
- 权限页、首次引导、「一键开齐」清单都不列它的授权项（短信、发短信、通话记录、打电话、改日历、后台定位、通知使用权、使用情况访问、健康、无线调试配对、无障碍、小米通知类短信），操作组和主动上报源也不列；它的数据源停采。
  **但三处都要留出口**：顶部一条「还有 N 项能力被功能开关关着」的汇总，每个模块一行，点了进这个功能的详情页（Android `ui/ModuleOffNotice.kt`，深链 `feature:<模块>`）。最小权限约束的是「不列授权项、不替关着的模块要授权」，不是「让用户找不到它在哪开」；门控判定仍然只问 `PhoneModules`，汇总只把被挡掉的数出来、说出来。呈现规则选「汇总」不选「整行灰掉」：灰掉的授权行仍然像一条能点的授权项，而且一旦进了行列表就会被算进「还没开完」持续催促。
- 开关变了（模块表或无限制模式）当场重新 `node.register`、重挂采集器，不用重启；要报的命令没变就不重报。
- 在这台手机的 设置 › 管理 › 功能开关 里打开其中一个：当场逐项问它还缺的授权（`ui/PhoneModuleAsk.kt`）。能弹框的一次弹，要去设置开的逐项跳（通知使用权、使用情况、无障碍、Health Connect、Android 11+ 的后台定位）；操作手机在受限模式下先走无线调试配对、再开无障碍。每项这次只问一次，拒了模块照样开着，权限页显示「去开启」。web 管理页、无限制模式、助理在聊天里开的不弹。
- 模块表还不知道（没连过 Core、没缓存）按关；表已知但没有这八个 id（Core 比 App 旧）时跟无限制模式走：无限制开着照旧全开，受限按关。

## 解耦规则

1. 模块之间只通过登记在 CONTRACT.md 的 RPC 和事件说话，或者通过 `app.<服务>` 上公开的方法；不 import 别的模块的内部函数、不直接读写别的模块的表。
2. 依赖的模块关着时要能降级：查不到就当没有，不抛错。例子：`goals` 关着，主动消息照常跑，只是不出目标和任务的候选；`relationships` 关着，常驻上下文里不放人物索引。
3. 判断只问 `app.modules.enabled(id)`，不读 config、不读 kv。能写进 `owns` 的一律写进 `owns`，让 Core 统一处理；只有 `owns` 表达不了的（例如某个变量要不要算）才在代码里调 `enabled`。
4. 关掉不删数据、不改用户自己的开关（任务暂停、点子忽略这些状态原样保留）。
5. 一个方法 / 工具 / 作业 / 提示块只归一个模块（`test_ownership_does_not_overlap`）。

## 加一个新模块（清单）

1. 在 `core/src/pam/modules/REGISTRY.toml` 末尾追加 `[[module]]`：`id`、`name_zh` / `name_en`、`summary_zh` / `summary_en`、`default`、`requires`；只在某些端有用时加 `platforms`（android / macos / web，管理页按端过滤）。名字和说明给普通用户看，不写 agent、hook、API 这类内部词（tests/test_modules.py 会查）。
2. `[module.owns]`：
   - `rpc`：方法前缀（以 `.` 结尾）或完整方法名。新方法按老规矩登记成一条 `Route`（或你的 `routes(app)`），不要自己判断开关。
   - `tools`：工具前缀或完整名。
   - `jobs`：新的 tasks kind 先加进 `tasks.KINDS`；内置作业在 `Tasks.ensure_builtin` 里建。
   - `http`：路由前缀，照常在 `Gateway.make_app` 注册。
   - `prompts`：prompt 块先按 `docs/design/README.md` 登记进 `prompts/REGISTRY.toml`，这里写单元 id。
   - `search` / `proactive` / `events`：有就写。
3. `[module.client]`：`nav`、`cards`、`routes`，写页面 key / presentation kind。设置行归哪个模块由 `settings_rows.toml` 的 `module` 字段定，不在这里登记（原来的 `settings` 键没有任何读者，已删）。
4. 客户端：入口外面包一层 `useModule('<id>')`（web）/ `modules.isOn("<id>")`（Android）；深链落到关着的模块用现成的「此功能已关闭」页（web `ModuleOff`，Android `ModuleOffScreen`）。开发者选项 › 功能模块页自动列出新模块，不用改。
5. 文案：`name_zh` / `name_en`、`summary_*` 写在注册表里，Core 按实例语言下发，客户端不另写。
6. 测试：`uv run pytest tests/test_modules.py`。参数化用例会自动覆盖新模块：关掉后它的 RPC 回 `module_disabled`、工具不下发、作业不调度、提示块不拼、事件不发，打开后全部回来。再写一条本模块自己的「关了再开数据还在」。
7. CONTRACT.md：新方法照常写进方法表，注明属于哪个模块。

## 模块表

基础功能（`core = true`，不能关）：chat（聊天、旁聊、审批、附件）、memory（常驻文件、记忆库、遗忘）、auth（登录、设备、联网方式）、settings（通知、外观、权限）、artifacts（产物存储与预览）。

默认值以 `REGISTRY.toml` 为准（11-09 MVP V0.1 统一调整：开 = model_sources、goals、cron、browser、proactive、soul、data_controls、compute_share、share_receive、permissions、phone、connectors、feed；其余可选模块关。11-10 用户定：该次调整涉及的模块全部默认开，companion、relationships、skills、search、voice_input、computer_use 改回开）；11-12 T-109：companion 改为默认关，不做老用户迁移；feed 按用户 11-12 12:09 保持默认开，主入口是主要聊天、动态、目标、产物）。

| id | 默认 | RPC | 工具 | 作业 kind | HTTP | 提示单元 | 客户端入口 |
|---|---|---|---|---|---|---|---|
| diaries | 关 | `diaries.*` | | diary | `/v1/diaries` | | nav、route `diaries` |
| feed | 开 | `feed.*` | `feed` | feed | | feed.discuss | nav、route `feed`；搜索组 feed；主动消息类 feed（关着时主动消息设置不列）；通知设置「动态更新」行；事件 `feed.updated`。11-05 曾下线（默认关），11-09 MVP V0.1 定为默认开，11-12 用户定为主入口之一、保持默认开 |
| feed_stream | 关 | `feedstream.*` | | | | （管线 prompt：harvest_tag / harvest_curate / harvest_lede） | 动态页期刊下面的无限流；依赖 feed（默认关） |
| ideas | 关 | `ideas.*` | `idea` | ideas | | ideas.execute、ideas.execute_retry | nav、route `ideas`、卡片 `idea`；搜索组 idea；主动消息类 idea；事件 `ideas.updated` |
| goals | 开 | `goals.*`、`goal_prompt` | `goal`、`tracking` | goals_bookkeeping | | goals.goal_support、goals.tracking、studying.leads_pointer、tasks.run_goal | nav、route `goals`；搜索组 goal；主动消息类 goal；事件 `goal.updated` |
| cron | 开 | `tasks.*` | `cron` | agent（用户定时任务） | | tasks.recurring_work | 目标页「追踪」里的定时任务；主动消息类 task；事件 `tasks.updated`。从 goals 拆出：关 cron 目标照常，关 goals 定时任务照常 |
| web_search | 开 | `web_search`、`web_fetch`（DEC-73：从 browser 拆出，关掉浏览器仍能搜索和读网页） | | | | | |
| browser | 开 | `browser.*`、`browser_task.*`、`browser_stream.*`、`computer.*` | `browser.*` | | `/v1/browser` | tools.browser_routing、tools.browser_routing_detached | route `browser`、卡片 `browser_task` |
| soul | 开 | `soul.*` | `avatar` | | | soul.expression、soul.tag_reminder | 顶部形象；开发者选项「形象状态记录」；事件 `soul.state` |
| pupu_persona | 关 | | | | | pupu.persona | 依赖 soul。打开后在 SOUL.md 和 IDENTITY.md 之后叠加可选性格，不改工作区文件。 |
| pupu_avatar | 关 | | | | | | 依赖 soul。打开后可在助手面板里与 mili 互动并查看熟悉度，见[小窝](pet/README.md)。 |
| companion | 关 | `persona.changes.*` | | （夜间复盘里的成长步骤） | | persona.dials、persona.acquaintance、persona.change_mention、persona.grow | 记忆页「最近的变化」；事件 `persona.changes.updated`。关掉：主聊天不拼旋钮/认识的情况/成长提一句（SOUL、IDENTITY 正文照常注入，回到普通助理语气），旋钮按默认，夜间复盘照常但不跑成长；IDENTITY/SOUL/变化记录都保留 |
| proactive | 开 | `proactive.*` | `proactivity` | proactive、heartbeat | | proactive.main_chat | 设置 › 通知 › 主动消息 |
| relationships | 开 | `people.*` | | relationships | | relationships.main_chat、relationships.person_records | 人物页；常驻上下文的人物 / 圈子索引；搜索 memory 组里的人物命中 |
| skills | 开 | `skills.*` | `skill_search` | skill_audit | | | 设置 › 技能；常驻上下文的技能列表 |
| inspiration | 开 | `inspiration.*` | `skill_install` | | `/v1/inspiration`、`/inspiration` | | 灵感库（nav、route `inspiration`）；依赖 skills。开着时 `skill_search` 另带灵感库里没装的候选，模型用 `skill_install` 自己装（记 `added_by:"agent"`）；11-10 起默认开 |
| inspiration_demo_run | 关 | | | | | | 灵感「运行演示」入口的开关（名字「运行演示 / Run demo」，没有说明文字）：灵感库下面的子功能，只在 设置 › 管理 › 灵感库 里开关；依赖 inspiration。开着且这个灵感包带示例材料时 `inspiration.list / get` 的 `actions.run_demo` 为 true，三端详情里出现「运行演示」；`inspiration.demo.*` 四个接口不看它（制作灵感包的工具一直在用）；改它发 `modules.updated` 和 `inspiration.updated{change:"demo_run"}` |
| connectors | 开 | `connectors.*` | `connector_search` | | | | 设置 › 服务（界面名原叫「连接器」，0.4.0.1 改名；key、RPC、模块 id 不变）；常驻上下文的连接器列表 |
| search | 开 | `search` | | | | | 搜索入口（侧栏、⌘K、Android 顶栏） |
| data_controls | 开 | `data.*`、`reports.*` | | | `/v1/exports` | | 设置 › 数据控制、报告问题 |
| app_lock | 关 | | | | | | 设置 › 应用锁（只在端上，见下） |
| default_assistant | 关 | | | | | | Android 设置 › 默认助理 |
| voice_input | 开 | | | | | | 输入栏麦克风：本机识别成文字填进输入框（Mac `Dictation.swift` 桥、浏览器只认 `processLocally`、Android 系统本机识别）；音频不出设备、不经 Core。关掉：不放麦克风，空输入是灰掉的发送键。见 `docs/design/voice-input.md` |
| hooks | 关 | `hooks.list` | `hooks` | | | | 不发事件（一轮的结果只落 `hook_runs`，`hooks.view` / `hooks.logs` 读；原先的 `hooks.fired` 端上不推、Core 里没人接，0.6.1 契约清扫删掉）。某个事件（`device.data`、`goal.updated`、`tasks.updated`、`feed.updated`…）的 payload 符合 filter（等值，点号路径，列表 = 任一）时后台跑一轮 worker（会话 kind=task、origin=hook），有结果发进建它的会话或主聊天；冷却 `cooldown_s`（默认 300）；表 `hooks` / `hook_runs` 由 `pam/hooks.py` 自建。关着时 hook 照存不触发 |
| permissions | 开 | | `permissions` | | | | 查询授权、待批与历史；用户在聊天里说「以后给某人 / 某渠道直接发」时建立或撤销常设授权（只认用户本人的消息，不支持付款） |
| trash | 开 | `artifacts.trash`、`trash.*` | `trash` | trash_purge | | | 产物回收站的列出、移入和恢复。开着时产物页的「删除」直接移进回收站并给「撤销」，不先确认；关掉后「删除」先确认再永久删除，已在回收站的数据不删 |
| workflows | 关 | `workflows.*` | `workflow` | | | workflows.guide | 抽屉「工作流」、route `workflows` / `workflow_run`、卡片 `workflow_run`；工作流审批卡 `card.kind=workflow`（聊天卡由 client.cards 关）；`workflows.updated` 由模块自己按开关不发（collab.md §4） |
| agent_ingest | 开 | `agents.ingest.*` | | | `/v1/ingest/agent_hook` | | 事件 `agents.session_ended`。本机核（Mac / Windows 上的 Core）持续读 Claude Code、Codex、Cursor 等 18 家 agent 的会话与工具配置进 observations（kind `agent.*`），并给 Claude Code / Codex / Cursor 装会话结束 hook（备份原文件、幂等、可撤销）。关掉：停读、移除 hook，已写的 observation 保留；不在本机的 Core 由 Mac App / Windows 壳按 `agents.ingest.plan / diff / push` 读那台机器的会话、Core 解析（docs/design/agent-ingest-client.md），旧的 `agents.ingest.publish` 仍收（C0-4，`core/src/pam/agent_ingest/`） |
| ingest | 开 | `sources.*` | | ingest（`heartbeat-ingest-summarize` 摘要钩子、`heartbeat-ingest-ttl` 观察 TTL 清理） | | | 设置 › 数据源（`data_sources`）；事件 `ingest.updated`、`ingest.sync_requested`。C0 数据摄取层：表 `observations` / `ingest_sources`、原始仓 `<data_dir>/raw/<source>/`；关掉采集写入不落库、数据保留。接口约定见 内部规格文档 `status/mvp/contracts/ingest-schema.md` |

## 当前实现入口

一个模块只认一份实现。要改某个模块，先看这张表里的「当前实现入口」再动手；入口以外同功能的旧文件一律不当依据。

| id | 当前实现入口 |
|---|---|
| chat / sidechat | core `agent.py`、`sessions.py`、`sidechat.py`；web `pages/Chat.tsx`；Android `ui/ChatScreen.kt` |
| memory | core `memory.py`、`memory_files.py`；web `pages/Memory.tsx`；Android `ui/MemoryScreen.kt` |
| auth / settings | core `auth.py`、`gateway.py`；web `pages/Settings.tsx`、`Devices.tsx`；Android `ui/SettingsScreen.kt`、`DevicesScreen.kt` |
| artifacts | core `artifacts.py`、`builders.py`；web `pages/Artifacts.tsx`、`ArtifactView.tsx` |
| desk_hybrid | core `hybrid/`（`hybrid/__init__.py` 的 `rpc`）；macOS 桌面运行时 |
| diaries | `diary/`（agent_diary 包）、core `diary.py`；web `pages/Diaries.tsx`；Android `ui/DiariesScreen.kt`（日记 tab + 详情覆盖页 + 写今天） |
| feed | core `feed.py`；web `pages/Feed.tsx`；Android `ui/FeedScreen.kt` |
| feed_stream | core `feed_stream.py`、`feed_gen.py`（生成卡属于 feed_stream，不属于 feed） |
| ideas | core `ideas.py`；web `pages/Ideas.tsx`、`IdeaDetail.tsx`；Android `ui/IdeasScreen.kt`、`IdeaDetailScreen.kt` |
| goals / cron | core `goals.py`、`goals_bookkeeping.py`、`tasks.py`、`tools/cron/`；web `pages/Goals.tsx`、`TaskTracking.tsx` |
| browser | core `browser/`（`manager.py`、`agent.py`、`phone.py`；工具 `tools/web/`）；web `pages/Browser.tsx` |
| soul / companion | core `soul.py`、`persona_changes.py`；web `components/soul/` |
| pupu_persona / pupu_avatar | Core 提示词 `blocks/shared/pupu_persona.md` 和[小窝手势](pet/README.md) |
| proactive | core `proactive_triggers.py`、`proactive_settings.py`；web `pages/ProactiveSettings.tsx` |
| relationships | core `relationships.py`；web `pages/People.tsx`；Android `ui/PeopleScreen.kt` |
| inspiration | core `inspiration.py`、`inspiration_catalog.py`、`inspiration_rpc.py`、`inspiration_http.py`、包目录 `core/catalog/inspiration/`；web `pages/Inspiration.tsx`（主聊天上的弹层）、`components/inspiration/`；Android `ui/InspirationSheet.kt` |
| skills | core `skills.py`、`skill_audit.py`、`seeds/skills/`；web `pages/Skills.tsx` |
| connectors | core `connectors.py`、`seeds/connectors/`；web `pages/Connectors.tsx`；Android `ui/ConnectorsScreen.kt` |
| search | core `search.py`、`search_providers/`；web `pages/Search.tsx` |
| data_controls | core `data_controls.py`、`ingest/imports.py`（别家 AI 记忆搬家）；web `pages/DataControls.tsx`；Android `ui/DataControlsScreen.kt` |
| app_lock / default_assistant | web `pages/AppLock.tsx`；Android `AppLock.kt`、`assist/` |
| voice_input | macOS `Dictation.swift`；web `lib/dictation.ts`、`pages/Chat.tsx` Composer 麦克风键；Android 见 voice-input.md Android 节 |
| session_comm / workflows / bots / groups | core `comm.py`、`workflows/`、`bots/`、`groups/` |
| hooks / permissions / trash | core `tools/hooks/`、S1 action 工具 |
| accounts | core `tools/mail/`、`tools/calendar/`、`tools/contacts/`（`tools/message/` 未登记，见下） |
| mail_send | `tools/mail`、`tools/message` 的邮件部分、`Tool.view`（关着时裁掉说明和参数）、`modules.call_owner` |
| phone | core `tools/phone/`、`device_data.py`；Android 节点命令 |
| phone_sms / phone_calls / phone_calendar_write / phone_geofence / phone_notifications / phone_usage / phone_health / phone_control | core `modules/__init__.py`（`PHONE_COMMAND_MODULE`、`call_owner`、`off_result`、`device_off`、`follow_edition`）、`tools/phone/`（`location_view`）、`turn/venue.py`；Android `node/PhoneModules.kt` |
| computer_use | core `tools/computer/`（`tool.py`、`clipboard.py`）；macOS `ComputerCommands.swift` |

状态页（连接中 / 连不上 / 离线 / 加载失败）不是可关模块，单独维护：web `components/ui.tsx` 的 `PageState`、Android `ui/ConnectCover.kt`、macOS `PageState.swift`。

还没登记、留给项目管理定的：
- `message.use` / `message.send`（`tools/message/`）：默认下发，不归任何模块。归 accounts 会让它默认关（accounts 默认关），改变现有行为，需要先定。

## 还没解耦的

| 功能 | 为什么没做成模块 | 耦合点 |
|---|---|---|
| 相处总结（`ALIGNMENT_SYNTHESIS.md` 注入、修复线索） | 属于夜间复盘（记忆的一部分），关 `companion` 只停成长；克制规则（`restraint.*`、承诺账本）对所有回复生效，不归陪伴层 | `alignment` 管线、`inject.alignment_layouts` |
| 自我改进管线（夜间复盘、夜间学习、安静时刻、记忆画像） | 属于记忆（基础功能）；关掉会让记忆停止整理 | tasks kind alignment / studying / quiet_moment / memory_portrait、`muse_rpc.PIPELINES` |
| 后台交回（子 agent、浏览器任务做完交回主聊天） | 用的是 `proactive_delivery` 会话类型，但不是主动消息；关 `proactive` 不影响交回 | `agent.py` handoff（`layout="proactive_delivery"`）、`blocks/proactive_delivery/*` |
| 应用锁 | 只在端上。关模块只是不能再打开：已经上了锁的设备照常锁着、通知照常按锁着藏内容，设置行也照常显示，要在那台设备上解锁后自己关（不能从别的设备远程解除别人的锁）；关掉之后模块不打开就开不回来。Android、Mac 记下模块表里 app_lock 关没关，只用来拦「打开」；模块表还没收到时照常能开。Web、Android、Mac 一致 | web `rowOn`（`appLockConfigured`）、Android `AppLock.kt`（`canTurnOn` / `rowShown`）、Mac `AppLockModule.swift`（`canTurnOn`） |
| 默认助理 | Android 的 `VoiceInteractionService` 在 manifest 里声明，运行时不能卸掉；关模块只隐藏设置行，已设成默认助理时唤起后显示「此功能已关闭」 | `assist/*`、`AndroidManifest.xml` |
| 搜索索引 | 关 `search` 只停接口和入口；写入时的索引维护照常做，打开后不用重建 | `Search.backfill`、各处 FTS 触发器 |
| `hello_ok.soul` | 关 `soul` 后仍带快照（数据很小，旧客户端依赖这个字段）；`soul.state` 事件不再发，客户端按模块表隐藏形象 | `gateway.h_ws`、`soul.hello` |
| `workflows.updated` 事件 | 没写进 workflows 的 `owns.events`，由 `Workflows._changed` 自己按开关不发。原因在框架测试：`test_module_off_removes_and_on_restores` 的最后会把默认关（`default = false`）的模块复位成关，然后断言 `owns.events` 里的事件能发出（`seq` 不为空）；默认关的模块只要登记了事件就必然失败。修法：测试改成在复位之前断言事件，或者复位后只对默认开的模块断言；修好后把 `workflows.updated` 挪进 `owns.events`，删掉 `_changed` 里的开关判断 | `core/src/pam/workflows/__init__.py` `_changed`、`tests/test_modules.py` 第 133–138 行 |
| 语音、主备 | 不在这次转换范围；本来就按硬件 / 配置文件决定有没有 | `voice/`、`ha/` |

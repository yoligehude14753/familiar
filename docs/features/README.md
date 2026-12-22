# 功能索引（新接手的人 / AI 先看这页）

> 一句话：想知道“Familiar 有个 X 功能是什么、在哪、为什么这样、有什么限制”，先在这页找那一行，再顺着链接走。
> 本页只做**索引**：每行回答“是什么 / 在哪 / 从哪个入口读 / 设计在哪 / 规矩在哪 / 已知限制”。细节不在这里复制，以链接的设计文档和代码为准。
> 基线：gitee `claude/next-merge-1113` @ `707cbfbb0`（2026-11-19）。**本页每个文件路径都在该提交上用 `ls` 核对过存在**；设计文档里没写、代码里也找不到的东西写“无”或“待并入”，不凭印象补。

## 怎么用这页

- 找某个**用户看得见的能力** → 看下面分组表。
- 找某个**模块开关 / 谁拥有它** → [docs/design/modules.md](../design/modules.md) 的“模块表”和“归属与当前实现”，注册表是 `core/src/pam/modules/REGISTRY.toml`。
- 找某个 **Core 的 .py 属于哪个单元** → `core/UNITS.toml`（每个 `core/src/pam` 下的 .py 必须登记在一个单元里），分层规则 [units-layers.md](../design/units-layers.md)。
- 找**项目现状 / 阻塞 / 证据边界** → [ARCHITECTURE_FEATURE_LEDGER.md](../../ARCHITECTURE_FEATURE_LEDGER.md)；结构图 [overview.html](overview.html)。
- 找“用户拍板的规矩” → 看“规矩”列。规矩一页纸在分支 `claude/decision-logs`（gitee）上的 `docs/design/decisions/*.md`，**该分支尚未并入本线，写“待并入”**；已在本线的旧决定流水是 [decisions-log.md](../design/decisions-log.md)。

## 术语速查

| 词 | 含义 |
|---|---|
| Core | 24 小时在线的 Python 服务（`core/`），模型、记忆、任务、审批都在这里 |
| 端 | Android（`android/`）、macOS（`macos/`）、Windows（`windows/`）、iOS（`ios/`）、Web（`web/`，被 Mac/Windows 壳套用） |
| 治理版 / gov | 变体：独立包名、独立数据目录、不连官方站点和中继，见下“变体与治理版隔离” |
| shell 助手 | 手机上以 shell 身份（uid 2000）运行的单独后台进程，见 [phone-helper.md](phone-helper.md) |
| 无障碍服务 | Familiar 进程内的 `PamAccessibilityService`，负责读屏与在主屏点按 |
| 副屏 | 助手建的虚拟屏 `pam-agent`，手机任务在上面做，不占用户的屏 |

## 一、手机上办事

| 能力 | 是什么（一句人话） | 模块 / 目录 | 关键入口文件 | 设计文档 | 规矩 | 已知限制 |
|---|---|---|---|---|---|---|
| 手机操作（phone.use） | 模型说“帮我在手机上做 X”，手机自己打开 App、看屏、点按、输入，做完交回结果 | Core `core/src/pam/phone/`；Android `android/app/src/main/java/dev/yoli/pam/hands/`；模块 `phone` | `core/src/pam/phone/phone_use.py`、`core/src/pam/phone/phone_center.py`、`android/app/src/main/java/dev/yoli/pam/hands/PhoneTaskCommands.kt`、`android/app/src/main/java/dev/yoli/pam/hands/PhoneEngines.kt` | [phone-tasks.md](../design/phone-tasks.md)、[phone-speed.md](../design/phone-speed.md) | —| 节点树引擎 mika 失败后会换截图引擎 S1，**S1 不核对前台是否目标 App**（`PhoneEngines.run` 中 `switch` 分支；修复在分支 `claude/fix-phone-foreground-guard`，待并入）；真机验证有限 |
| 手机任务卡 | 一件手机任务在聊天里只有一张原地更新的卡：当前步骤、停止、交给用户 | Core `core/src/pam/phone/phone_card.py`；Android `ui/PhoneCard.kt` | `core/src/pam/phone/phone_card.py`、`android/app/src/main/java/dev/yoli/pam/ui/PhoneCard.kt`、`android/app/src/main/java/dev/yoli/pam/ui/PhoneCardLogic.kt` | [phone-card.md](../design/phone-card.md) | — | 卡面沿用 Mika 的做法，出处 `third_party/mika/phone-card.md` |
| App 使用知识 | 每个 App 一份“路径怎么走”的知识文件，只在手机操作器调模型那几步按前台包名带上 | Core `core/src/pam/phone/phone_knowledge.py`、`core/src/pam/knowledge/apps/` | `core/src/pam/phone/phone_knowledge.py`、`core/src/pam/phone/app_knowledge.py` | [phone-tasks.md](../design/phone-tasks.md)、`third_party/mika/app-knowledge.md` | — | 每条路径标“已在真机核对 / 仅搜索核对 / 未核实”，多数未上真机 |
| 手机副屏（后台屏） | 手机任务优先在用户看不到的虚拟屏上做，不抢主屏 | Android `hands/display/`、`hands/shell/ShellService.kt` | `android/app/src/main/java/dev/yoli/pam/hands/display/AgentDisplay.kt`、`android/app/src/main/java/dev/yoli/pam/hands/display/AgentScreen.kt`、`android/app/src/main/java/dev/yoli/pam/hands/shell/ShellService.kt` | [phone-on-its-own.md](../design/phone-on-its-own.md)、[phone-helper.md](phone-helper.md) | — | 依赖 shell 助手；**没有助手时任务落在用户主屏前台**（`PhoneTaskCommands.kt` 里 `channel = "foreground"` 分支）。选屏策略（单一纯函数 `ScreenPolicy`，没有同意就不上主屏）在分支 `claude/fix-phone-screen-policy`，**待并入**，本线没有这个文件 |
| shell 助手 | 手机上的特权小进程：建副屏、往副屏注入点按、替 Familiar 开系统授权 | Android `hands/shell/` + `shell/HelperMain.kt` | `android/app/src/main/java/dev/yoli/pam/hands/shell/ShellService.kt`、`android/app/src/main/java/dev/yoli/pam/shell/HelperMain.kt`、`android/app/src/main/java/dev/yoli/pam/hands/shell/ShellChannel.kt` | [phone-helper.md](phone-helper.md)、[phone-on-its-own.md](../design/phone-on-its-own.md) | 待并入：`decisions/手机授权.md` | 助手是 adbd 的子进程，adbd 一重启就没；“USB 起的”助手没有配对钥匙，自己拉不回来 |
| 手机授权引导与自动补齐 | 一次“开启无线调试并配对”，之后 Familiar 用 shell 一次开齐 20 多项授权；升级后被系统收回的自动补回。打开无限制模式时立即一次开全（确认框列出要开的项，结果按系统回读分已开 / 没开 / 没法确认 / 系统不让替开）；关掉时只收回 Familiar 自己开的 | Android `node/`、`hands/shell/ShellGrants.kt`、`hands/shell/UnrestrictedGrant.kt` | `android/app/src/main/java/dev/yoli/pam/hands/shell/ShellGrants.kt`、`android/app/src/main/java/dev/yoli/pam/hands/shell/UnrestrictedGrant.kt`、`android/app/src/main/java/dev/yoli/pam/ui/UnrestrictedNotice.kt`、`android/app/src/main/java/dev/yoli/pam/node/PermGuide.kt`、`android/app/src/main/java/dev/yoli/pam/node/PermChecklist.kt`、`android/app/src/main/java/dev/yoli/pam/node/MiuiPerms.kt` | [phone-on-its-own.md](../design/phone-on-its-own.md)、[phone-permission-onboarding.md](../design/phone-permission-onboarding.md)、[permission-onboarding.md](../design/permission-onboarding.md) | 待并入：`decisions/手机授权.md`（升级必须保留授权、用户关掉的不替他开） | 没配对的手机补不回 shell 才能开的项；MIUI 覆盖安装会丢 READ_CONTACTS 等（自动补回的修复在分支 `claude/fix-keep-grants`，待并入） |
| 读屏观察 | 用户在用手机、屏幕变了就读，读到的如实交给 Core（聊天 App 里别人发的话进主动链路） | Android `hands/observe/` | `android/app/src/main/java/dev/yoli/pam/hands/observe/ScreenObserver.kt`、`android/app/src/main/java/dev/yoli/pam/hands/observe/ObserveRules.kt` | [screen-msg.md](../design/screen-msg.md) | — | 需要无障碍；安全窗口 / 银行 / 密码类界面不读 |
| 手机数据源与节点命令 | 通讯录、日历、短信、通知、照片、位置、健康等读取与拨号、发短信等写操作，由 Core 调用 | Android `node/`；Core `core/src/pam/tools/phone/` | `android/app/src/main/java/dev/yoli/pam/node/NodeExecutor.kt`、`android/app/src/main/java/dev/yoli/pam/node/NodePolicy.kt`、`core/src/pam/tools/phone/` | [tools.md](../design/tools.md) | — | 写操作先过 Core 审批卡，端上三档默认始终允许（见 ledger“主机操作工具”行） |
| Mac 操作（computer / clipboard） | 模型读 Mac 屏幕、操作鼠标键盘、读写剪贴板 | Core `core/src/pam/tools/computer/`；macOS `ComputerCommands.swift` | `core/src/pam/tools/computer/`、`macos/Sources/PamMac/ComputerCommands.swift` | [mac-operate.md](../design/mac-operate.md)、[computer-commands.md](../../docs/computer-commands.md) | — | 仅 macOS、只操作本机；模块 `computer_use` 的登记在另一分支（`claude/gov-computer-use-module`，见 modules.md） |

## 二、审批与付款

| 能力 | 是什么 | 模块 / 目录 | 关键入口文件 | 设计文档 | 规矩 | 已知限制 |
|---|---|---|---|---|---|---|
| 审批卡 | 对外发送、付款、移除设备等动作先出卡，用户批了才执行 | Core `core/src/pam/jobs/`、`core/src/pam/entry/approvals_rpc.py` | `core/src/pam/jobs/approval_card.py`、`core/src/pam/entry/approvals_rpc.py`；端：`android/app/src/main/java/dev/yoli/pam/ui/ApprovalCards.kt` | [approval-targets.md](../design/approval-targets.md)、[permissions.md](../design/permissions.md) | 待并入：`decisions/审批卡.md`（通知上不放批准按钮，点开卡再批；按钮字只来自模型） | Android `ApprovalCards.kt` 里有端上写死的按钮字（`apr_allow_all`），按 BRIEF 留待清理 |
| 付款确认 | 手机替用户付款，每笔一张卡，一单只问一次；点按钮和聊天里说一句走同一条路 | Core `core/src/pam/phone/` | `core/src/pam/phone/phone_pay.py`、`core/src/pam/phone/pay_card.py`、`core/src/pam/phone/pay_facts.py`、`android/app/src/main/java/dev/yoli/pam/ui/PayCardView.kt` | [phone-pay.md](../design/phone-pay.md) | 待并入：`decisions/付款确认.md`（iOS 付款推送不带按钮、金额正则只校验不判定） | 浏览器结账（`core/src/pam/browser/agent.py`）走哨兵出卡，尚未并入“商家+金额同单比对”（BRIEF 10:30 列为待办） |
| 权限与常设授权 | 谁能批准什么、记在哪、哪些能“以后都允许”；权限登记表是唯一清单 | Core `core/src/pam/data/permission_registry.toml`、`core/src/pam/entry/approvals_rpc.py` | `core/src/pam/data/permission_registry.toml`、`core/tests/test_permission_registry.py` | [permissions.md](../design/permissions.md) | 同上 | 登记表基线里仍有未收拢的旁路（只许减不许加，见 permissions.md） |
| 任务准入闸门 | 同时能跑几个任务、哪些要排队，统一在 Core 上定 | Core `core/src/pam/jobs/` | `core/src/pam/jobs/admission.py`、`core/src/pam/jobs/manager.py` | [task-system.md](../design/task-system.md)、[run-center.md](../design/run-center.md) | — | 以设计文档所述为准 |

## 三、主动提醒

| 能力 | 是什么 | 模块 / 目录 | 关键入口文件 | 设计文档 | 规矩 | 已知限制 |
|---|---|---|---|---|---|---|
| 主动消息 | Familiar 在合适的时候先开口：事件触发 → 模型判断 → 出卡或消息 → 投递；否则安静 | Core `core/src/pam/initiative/`；模块 `proactive` | `core/src/pam/initiative/proactive_triggers.py`、`core/src/pam/initiative/proactive_work.py`、`core/src/pam/initiative/proactive_exits.py`、`core/src/pam/initiative/proactive_deliver.py` | [proactive.md](../design/proactive.md)、[restraint.md](../design/restraint.md) | 待并入：`decisions/主动提醒.md`（删没有生产者的类别开关；“先不用/删过”的提议作为模型判断输入） | proactive.md 前半仍是已删旧管线（标了“历史：M34 前”）；设置页类别开关只有少数被代码读到（BRIEF 10:30） |
| 主动设置页 | 夜间学习、每日两问、来源开关、👎 冷却 | Web `web/src/pages/ProactiveSettings.tsx`；Android `ui/ProactiveScreen.kt`；Core `core/src/pam/initiative/proactive_settings.py` | `web/src/pages/ProactiveSettings.tsx`、`android/app/src/main/java/dev/yoli/pam/ui/ProactiveScreen.kt`、`core/src/pam/initiative/proactive_settings.py` | [proactive.md](../design/proactive.md) | 同上 | macOS 跟随 Web 页面 |
| 定时任务 / 目标 | 用户的提醒、定时任务与长期目标，到点由 Core 推进 | Core `core/src/pam/tools/cron/`、`core/src/pam/jobs/`；模块 `cron`、`goals` | `core/src/pam/tools/cron/`、`core/src/pam/entry/goals_rpc.py`、`core/src/pam/entry/tasks_rpc.py` | [goals.md](../design/goals.md)、[task-system.md](../design/task-system.md)、[missed-runs.md](../design/missed-runs.md) | — | 以 ledger 对应行为准 |
| 推送 | 把消息送到手机/Mac 的系统通知，iOS 走 APNs | Core `core/src/pam/initiative/push.py`、`core/src/pam/initiative/apns.py` | `core/src/pam/initiative/push.py`、`core/src/pam/initiative/apns.py` | [push.md](../design/push.md)、[ios-node.md](../design/ios-node.md) | 待并入：`decisions/付款确认.md`（iOS 付款推送无按钮） | iOS 暂不在本页范围（见 `ios/`） |

## 四、记忆与个性

| 能力 | 是什么 | 模块 / 目录 | 关键入口文件 | 设计文档 | 规矩 | 已知限制 |
|---|---|---|---|---|---|---|
| 记忆 | 聊天记笔记、预取、每小时整理（唯一写手）、可以遗忘；基础功能不能关 | Core `core/src/pam/mem/` | `core/src/pam/mem/memory.py`、`core/src/pam/mem/memory_files.py`、`core/src/pam/mem/forget.py`、`web/src/pages/Memory.tsx` | [memory.md](../design/memory.md)、[forget-cascade.md](../design/forget-cascade.md) | — | 遗忘后全文索引有后台收尾窗口（见 ledger“遗忘的全文索引残留”行） |
| 人物与圈子 / 工作图 | 记谁是谁、哪些事属于哪个项目 | Core `core/src/pam/mem/relationships.py`、`core/src/pam/mem/work_graph.py` | `core/src/pam/mem/relationships.py`、`core/src/pam/mem/people_graph.py`、`core/src/pam/mem/work_graph.py`、`web/src/pages/People.tsx` | [relationships.md](../design/relationships.md)、[work-graph.md](../design/work-graph.md) | — | 真模型与线上数据上的归类准确度未验证 |
| 人设 / 陪伴 / 形象 | 助理名字、性格旋钮、关系阶段、顶部形象 | Core `core/src/pam/chat/soul.py`、`persona.py`、`persona_changes.py`、`avatar.py`；模块 `soul`、`companion` | `core/src/pam/chat/soul.py`、`core/src/pam/chat/persona.py`、`core/src/pam/chat/avatar.py` | [soul.md](../design/soul.md)、[persona.md](../design/persona.md)、[avatar.md](../design/avatar.md) | — | `companion` 11-12 起默认关 |
| 日记 | 每晚写当天、补最近 7 天 | `diary/`（独立包）、Core `core/src/pam/mem/diary.py` | `core/src/pam/mem/diary.py`、`web/src/pages/Diaries.tsx` | [diary.md](../design/diary.md) | — | 模块默认关 |
| 数据控制 | 导出、导入、重置、报告问题；导出不含登录与密钥 | Core `core/src/pam/datalife/data_controls.py` | `core/src/pam/datalife/data_controls.py`、`web/src/pages/DataControls.tsx` | [storage.md](../design/storage.md)、[account-data.md](../design/account-data.md) | — | 备份只能在主机上取回，没有界面列表 |

## 五、模型来源与算力

| 能力 | 是什么 | 模块 / 目录 | 关键入口文件 | 设计文档 | 规矩 | 已知限制 |
|---|---|---|---|---|---|---|
| 模型来源（自己的 API + key） | 设置 › 模型：来源按顺序、可停用；预设含 DeepSeek / OpenAI / Anthropic / 百炼 / Kimi / OpenRouter；先测后存；前一个 502/503/连不上就用下一个 | Core `core/src/pam/model/model_sources.py`；模块 `model_sources` | `core/src/pam/model/model_sources.py`、`core/src/pam/model/llm.py`、`web/src/pages/Models.tsx`、`android/app/src/main/java/dev/yoli/pam/ui/ModelsScreen.kt` | [llm-kinds.md](../design/llm-kinds.md)、[usage-accounting.md](../design/usage-accounting.md)；契约 `proto/CONTRACT.md` 的 `models.*` | — | **治理版 gov-live 当前经此路径用 DeepSeek v4.1 flash**（BRIEF 10:45 起；真实数据会外发第三方，需在文档标注）；DeepSeek 下手机任务曾出现 parse_error，根因待模型线查（BRIEF 10:50） |
| LLM 任务配置层 | 每种调用（主动 / 手机 / 通用）一个 kind，各配模型与参数（59 个 kind） | Core `core/src/pam/model/llm_kinds.py`、`kind_call.py` | `core/src/pam/model/llm_kinds.py`、`core/src/pam/model/kind_call.py` | [llm-kinds.md](../design/llm-kinds.md) | — | 以设计文档为准 |
| 读图 / 视觉看守 | 图片规整尺寸；视觉服务出错时降级；本机模型服务看守 | Core `core/src/pam/model/vision_route.py`、`engine_probe.py` | `core/src/pam/model/vision_route.py`、`core/src/pam/model/engine_probe.py` | [vision-guard.md](../design/vision-guard.md) | — | — |
| 共享算力（给 / 收朋友的额度） | 用一串口令把自己的算力分给朋友、或接收朋友的；收到算力≠登录对方的 Core | Core `core/src/pam/compute_share/`、`core/src/pam/model/share_receive.py`；Web `ShareCompute.tsx`；中继 `relay/share/` | `core/src/pam/compute_share/codes.py`、`core/src/pam/model/share_receive.py`、`web/src/pages/ShareCompute.tsx`、`relay/share/worker.js` | [onboarding.md](../design/onboarding.md)、[compute-share-capacity.md](../../docs/compute-share-capacity.md) | 待并入：`decisions/共享额度兑换.md`（官方免费算力本期保持关闭） | `relay/share/worker.js` 需重新部署才会透传原因码（BRIEF 11:00，全局基础设施，未部署，当前接收端显示通用文案） |
| 统一记账 | 模型用量一本账 | Core `core/src/pam/model/` | [usage-accounting.md](../design/usage-accounting.md) 中点名的文件 | [usage-accounting.md](../design/usage-accounting.md) | — | 以设计文档为准 |

## 六、配对、登录与授权（设备与连接）

| 能力 | 是什么 | 模块 / 目录 | 关键入口文件 | 设计文档 | 规矩 | 已知限制 |
|---|---|---|---|---|---|---|
| 身份与登录 | owner 口令 / 令牌、新设备确认码、一次性加入链接；现行事实以 identity-system 为准 | Core `core/src/pam/identity/` | `core/src/pam/identity/auth.py`、`core/src/pam/identity/trust.py`、`core/src/pam/identity/access.py` | [identity-system.md](../design/identity-system.md)、[identity-conflicts.md](../design/identity-conflicts.md) | — | 冲突清单在 identity-conflicts.md |
| 加密传输与中继 | 聊天、RPC、事件、HTTP 全走 `/v1/noise`（Noise_XX）；客户端钉 Core 公钥；中继只转密文 | Core `core/src/pam/identity/noise.py`、`core/src/pam/mesh/relay_link.py`；中继 `relay/` | `core/src/pam/identity/noise.py`、`core/src/pam/mesh/relay_link.py`、`relay/worker.js`、`macos/Sources/PamMac/Noise.swift` | [network-policy.md](../../docs/network-policy.md)、[relay-stability.md](../../docs/relay-stability.md) | — | 治理版不带官方中继地址（见下） |
| 添加设备 / 首次打开 | “已有 Familiar，添加这台设备”（Android / web 实时扫码，Mac 粘贴加入链接，各端都能粘贴）、“在这台电脑上运行”、接收朋友算力 | Web/各端首次页 | `android/app/src/main/java/dev/yoli/pam/ui/AddDevice.kt`、`android/app/src/main/java/dev/yoli/pam/ui/FirstOpenScreen.kt`、`macos/Sources/PamMac/FirstOpenView.swift`、`web/src/pages/Devices.tsx` | [onboarding.md](../design/onboarding.md)、[first-run-guide.md](../design/first-run-guide.md)、[first-run.md](../design/first-run.md)、[user-device-management.md](../design/user-device-management.md) | — | 纯中继地址不支持 HTTP 口令登录，需从已登录设备取完整加入链接 |
| 进主界面后的功能导览 | 3 步 Spotlight 页面跳转 + 页内临时预制效果（设置 › 数据源 → 目标 → 主要聊天）；页内示例数据只在前端内存、退出即干净空态；仅「开始使用」走完才弹扫码装手机轻卡 | Web `web/src/components/FirstRunGuide.tsx`、`web/src/lib/onboarding.ts`、`web/src/lib/tourPreview.ts`（本轮新增）；Android `ui/FirstRunGuide.kt`、`net/OnboardingApi.kt`；Core `core/src/pam/onboarding/` | `web/src/components/FirstRunGuide.tsx`、`web/src/lib/onboarding.ts`、`core/src/pam/onboarding/state.py`、`core/src/pam/onboarding/rpc.py` | [first-run-guide.md](../design/first-run-guide.md)、[onboarding.md](../design/onboarding.md) | — | 本轮 `feat/onboarding-1plusn` 重写；旧 5 屏设计已废止（见 onboarding.md §9） |
| 自己的机器（装 Core） | 在自己的 Mac / 服务器上装并启动 Core，失败可续装 | Core `core/src/pam/datalife/`；macOS `OwnMachineInstaller.swift` | `macos/Sources/PamMac/OwnMachineInstaller.swift`、`web/src/pages/OwnMachine.tsx`、`android/app/src/main/java/dev/yoli/pam/ui/OwnMachineScreen.kt` | [one-core.md](../design/one-core.md)、[install-uninstall.md](../design/install-uninstall.md) | — | 治理版收起“用我自己的机器”入口 |
| 一个数据目录一个 Core | 同一数据目录只允许一个 Core 进程 | Core `core/src/pam/runtime/core_lock.py` | `core/src/pam/runtime/core_lock.py` | [one-core.md](../design/one-core.md)、[one-core-per-user.md](../design/one-core-per-user.md) | — | 治理版换 Core 的做法：让旧 Core 不可达 → 走“换个地址”入口，防串机制不动（BRIEF 11:30） |

## 七、变体与治理版隔离（gov）

| 能力 | 是什么 | 模块 / 目录 | 关键入口文件 | 设计文档 | 规矩 | 已知限制 |
|---|---|---|---|---|---|---|
| 变体表 | 每个端有 zh / en / gov 三种变体：不同包名、数据目录、端口、scheme；治理版 `dev.yoli.pam.gov` / `.mac.gov` / `FamiliarGov`，数据目录 `.pam-gov` | 根 `ops/variants.json` | `ops/variants.json`、`ops/gov_build.sh` | [release-switch.md](../design/release-switch.md)、`docs/design/gov-isolation.md`（待并入，分支 `claude/fix-gov-isolation`） | BRIEF 10:00：治理版官方站隔离以变体开关为唯一来源 | `familiar-gov://` 与日常包 `familiar://` 链接冲突，只核实记录，未改（BRIEF 10:30） |
| 治理版不连官方站点 / 中继 | `official_endpoints=false` 一个开关：治理版包里没有官方域名和登记口令，向官方要口令 / 下载 / 买云主机的入口收起 | `core/src/pam/data/config_table.json`、`core/src/pam/conf/config_table.py` | `core/src/pam/conf/config_table.py`、`ops/gov_build.sh`、`core/tests/test_gov_isolation.py`（仅在分支 `claude/fix-gov-isolation` 上，本线没有） | 待并入：`docs/design/gov-isolation.md` | 同上 | 本线 `ops/variants.json` 里 `official_endpoints` 字段**尚未出现**，`conf/variant.py` 也不存在，并入后才有；未覆盖残留见仓库外 `tasks/治理版隔离-结果.md` |
| 治理版数据迁移与 gov-live | 把线上数据冷快照 → 副本迁移 → 校验后，让治理版成为唯一在用的版本 | 仓库外：`~/Documents/familiar-demo-videos/raw/audit/plan/tasks/治理版数据迁移-结果.md` | `ops/gov_build.sh` | 仓库外 plan：`tasks/治理版验证环境.md`、`tasks/治理版迭代台账.md` | BRIEF 10:45 用户裁定：只暂停不删除线上 3985，保留回滚 | 现状与回滚命令只在 BRIEF / 迁移结果里，**本仓库内没有对应文档**（见 ledger“治理版”节） |

## 八、升级、发版与多端同步

| 能力 | 是什么 | 模块 / 目录 | 关键入口文件 | 设计文档 | 规矩 | 已知限制 |
|---|---|---|---|---|---|---|
| 升级 / OTA | Core 发新版后各端后台下载并校验，好了提示点一下装；Android 覆盖安装保留授权靠同包名同签名 | `ops/`、Core `core/src/pam/entry/release_http.py`；Android `ota/` | `ops/release_ota.sh`、`ops/ota_manifest.py`、`core/src/pam/entry/release_http.py`、`android/app/src/main/java/dev/yoli/pam/ota/Updater.kt`、`macos/Sources/PamMac/Updater.swift` | [ota-sync.md](../design/ota-sync.md)、[update-authenticity.md](../design/update-authenticity.md)、[self-update.md](../design/self-update.md) | — | 自装服务器的用户自更新见 self-update.md；macOS ad-hoc 包升级需重授权 |
| 发版链 | 合并机上跑发版闸门、发版工具正本在仓库外 | `ops/release/` | `ops/release/README.md`、`ops/release/sync.sh` | `ops/release/README.md` | 以 AGENTS.md“测试与发版”为准 | 发版工具正本不在本仓库，仓库内是快照 |
| 多端同步 | 所有端连同一个 Core，靠 hello/last_seq 续推 + 事件帧同步；桌面混合执行时本地 Core 与云端交接会话 | Core `core/src/pam/entry/gateway.py`、`core/src/pam/store/events.py`、`core/src/pam/hybrid/` | `core/src/pam/entry/gateway.py`、`core/src/pam/store/events.py`、`core/src/pam/hybrid/sessions.py`、`core/src/pam/mesh/nodes.py` | [ws-starvation.md](../design/ws-starvation.md)、`proto/CONTRACT.md` | — | 混合执行模块 `desk_hybrid` 默认关、未在设备上启用 |
| 聊天与会话 | 主聊天、旁聊、停止 / 插话、队列、消息单条删除 | Core `core/src/pam/chat/`、`core/src/pam/turn/` | `core/src/pam/turn/agent.py`、`core/src/pam/chat/sessions.py`、`web/src/pages/Chat.tsx`、`android/app/src/main/java/dev/yoli/pam/ui/ChatScreen.kt` | [chat-queue.md](../design/chat-queue.md)、[task-system.md](../design/task-system.md)、[request-lifecycle.md](../design/request-lifecycle.md) | — | — |

## 九、其他（按需）

| 能力 | 入口 | 设计 |
|---|---|---|
| 云端浏览器 | `core/src/pam/browser/`、`web/src/pages/Browser.tsx` | [cloud-computer-workflow.md](../cloud-computer-workflow.md) |
| 灵感库 | `core/src/pam/knowledge/`、`web/src/pages/Inspiration.tsx`、`core/catalog/` | [inspiration-upgrade.md](../design/inspiration-upgrade.md) |
| 技能 / 连接器 | `web/src/pages/Skills.tsx`、`web/src/pages/Connectors.tsx` | [skills.md](../design/skills.md) |
| 产物与回收站 | `web/src/pages/Artifacts.tsx`、`web/src/pages/Trash.tsx` | `proto/CONTRACT.md` 的回收站节 |
| 协作（跨会话通信、多 Bot、群聊、工作流） | `core/src/pam/comm.py`、`core/src/pam/bots/`、`core/src/pam/groups/`、`core/src/pam/workflows/` | [collab.md](../design/collab.md) |
| 语音输入 | `macos/Sources/PamMac/Dictation.swift`、`web/src/lib/dictation.ts` | [voice-input.md](../design/voice-input.md) |
| 功能模块开关 | `core/src/pam/modules/REGISTRY.toml`、`web/src/pages/Modules.tsx` | [modules.md](../design/modules.md) |

## 十、文档与代码已知不一致（只记录，未改产品代码）

| # | 文档说 | 代码实际 | 位置 |
|---|---|---|---|
| 1 | `phone-on-its-own.md` 与交接材料：`paired=true` 只在无线调试配对成功后写入 | 还有第二处：没记“配对过”但手里有钥匙、无线调试开着时，一次真连接成功会补记 `paired=true`（“paired flag restored”） | `android/app/src/main/java/dev/yoli/pam/hands/shell/ShellChannel.kt` 的 `ensure`（约 258 行）对 `paired` 的写入，以及配对成功处（约 443 行） |
| 2 | 手机助手就绪-结果.md 引用“`ShellChannel.kt:446`”写 paired | 本线该行号是 443，且行号随版本漂移 | 同上 |
| 3 | `docs/design/modules.md` 与 ledger 把 `computer_use` 登记在另一分支 | 本线 `core/src/pam/tools/computer/` 存在，但 REGISTRY 中的归属以另一分支为准 | `docs/design/modules.md` 末尾 |
| 4 | BRIEF 说“选屏策略已改成单一纯函数 ScreenPolicy、前台核对已完成” | 本线（`707cbfbb0`）既没有 `ScreenPolicy`，也没有前台核对；都在未并入的分支上 | `rg ScreenPolicy` 在本线无结果 |
| 5 | `gov-isolation.md` 说 `ops/variants.json` 顶层有 `official_endpoints` | 本线 `ops/variants.json` 没有该字段（文档在 `claude/fix-gov-isolation` 上，代码也在那条分支） | `ops/variants.json` |
| 6 | 旧 ledger“部署与主备”行写主备“代码就绪” | 同一份 ledger 的“主备层删除”行写主备层已删（`core/src/pam/ha/` 不存在）；两行互相矛盾，刷新后的 ledger 已合并成一行 | `ARCHITECTURE_FEATURE_LEDGER.md` |
| 7 | `modules.md` 写 `diaries` 的“归属会话”入口为 `core diary.py` | 文件已移到 `core/src/pam/mem/diary.py`；多处旧文档仍写旧的扁平路径（如 `core/src/pam/memory.py`、`core/src/pam/agent.py`、`core/src/pam/proactive_triggers.py`），**Core 已按单元分子包** | 见 `core/UNITS.toml` |

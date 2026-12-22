# 站外通知：克制推送、不显示未读数

0.3.9.3 起。站内（Familiar 里的聊天、卡片、列表）照常显示一切；**站外**（手机通知栏、Mac / Windows 系统通知、浏览器通知，以及任何往 Familiar 外面推的东西）只推三类事。推不推由 Core 统一判定，端上只照做。

## 1. 三类

| 类 | 是什么 | 例子 |
| --- | --- | --- |
| `blocked` 卡在你身上 | 你发起的事停下来等你 | 审批卡、要你选、要你亲手做的一步（登录 / 验证码 / 付款密码 / 接管浏览器）、新设备登录 |
| `asked` 你要的提醒 | 你明确要过 | 闹钟、「提醒我…」建的提醒任务、你说过「做完告诉我」的那件事做完了 |
| `urgent` 要紧的主动消息 | 「什么算值得说」判为**要紧** | 过了就晚了、和钱有关、对方在等你回 |

其余一律只在站内：做完的结果、定时任务结果、动态、灵感、画像更新、后台进展、主动消息里判为「值得」「有意思」的、承诺账本的追问（「买水那件事还等你一句话」）。

规则：

- 同一件事只推一次（同一个审批、同一次「做完告诉我」、同一条提醒，`dedupe_hours` 内）。
- 安静时段（和主动消息共用一份，含学到的作息）只推 `blocked`；你要的提醒（`asked`）同样守安静时段（N-05，用户裁决；要恢复旧行为在 `quiet_classes` 里加回 `asked`）。安静时段只管往外的通知：要紧的主动消息这段时间照常进对话、不推；记在 kv `push.quiet_missed`（最多 20 条），时段过了由 `push.catch_up`（整点主动推送开跑时调）最多补一条通知——只有一条就是它自己，几条合成一句「你休息的时候有 N 件要紧的事，我放在对话里了。」，点开落到最新那条；这期间他在 App 里说过话就不补。
- 两条会响的系统通知之间**不设最小间隔**（用户 11-12 删掉；原来的 `min_gap_minutes` / `gap_exempt` 不再读，旧覆盖文件里留着不报错）：该推的每条都照常响，`push.alert` 字段留着、恒为 `true`（旧端照读）。同一件事仍只响一次。
- 响到什么程度按类，三端一致：`blocked` 审批级（横幅 + 声音；Android 进「审批」渠道，网页通知留在屏幕上直到点掉），`asked` 提醒级（Android 进「到点提醒」渠道），`urgent` 按来源的普通档。来源只决定标题（定时任务、提醒、会话名）。通知总开关关着时一律只在站内。
- 离线超过 10 分钟再连上：只补还在等你点头的（审批由连上时的 `approvals.list` 补，`blocked` 的消息照弹）；到点的提醒、任务结果、主动消息不补、不汇总，打开 App 自己看。
- Familiar 在前台不推（站内看得到）；`asked` 例外，只有你正看着那个会话才不推。这一条只有端上知道，所以由端上判。Core 不因为「他几分钟内在某台设备上说过话」（主动消息的 `route=in_app`）就压掉要紧的消息。

这些是默认值，都在 `core/src/pam/prompts/policies/push.toml`，可在设计目录 `policies/push.toml` 覆盖。设置 › 通知里「推到系统通知的事」三档（默认 / 只推等你处理的事 / 都不推）写的就是那份覆盖文件的 `classes`，所有设备共用。

## 2. 实现

- Core：`EventBus.emit` 发 `bot_message`、`approval.requested`、`login.requested` 前调 `push.stamp`，给 payload 盖 `push = {cls, alert, key}` 或 `push = null`（`core/src/pam/initiative/push.py`）。盖戳时不记账：端上真弹出来了调 `push.shown {key, cls, alert}`，Core 这时才记进 `push_log`（去重、间隔、重放都读它），没弹出来的（离线、前台压掉、总开关关着）不占后面的间隔和去重；同一个 key 几台设备都弹了只记第一次。发的地方已知道类别时在 payload 里带 `push_cls` / `push_key`（接管浏览器、手机要你亲手做 / 要你选、重复的定时提醒），盖戳时去掉。
- 「做完告诉我」：你说这句的那一轮，派出去的手机任务 / 子 agent / 浏览器任务 / 持续推进各在 `tell_requests` 记一行（ref = `phone:<run_id>` / `sub:<agent_id>` / `loop:<goal_id>`），此刻已经在途的也一并记上；那件事交回（handoff 回合的回复、本轮里读到的交回、loop 做完 / 出错停下 / 卡住）时推一次 `asked`、记 `told_at`，没做成的通知正文以「没做成：」开头；不是你也不是发起的对话喊停的手机任务（付款收尾等）补一句「没做成：…」。那一轮没派东西、当场答完的推那一轮的回复，当场出错的补一句「没做成：…」。你自己按停止的不推。不再看会话里最新一句。
- 提醒：定时任务的 `remind` 字段（`plain` 原话照发、不调模型 / `check` 先查再说）由模型建任务时标（cron 工具 `reminder` 参数），推不推看这个字段，不猜措辞。到点的结果、没办成的说明都按 `asked` 推，`push_key` = `run:<run_id>` / `fail:<run_id>`。
- 模型调设备 `notify` 命令：`push.device_notify`，只有你这轮亲口要的、或你自建的定时任务里的才发，其余回 `{skipped:true, reason}`，让模型在回复里说。
- 端上：`push: null` 不弹；有值时照弹，只再按前台规则压；没有 `push` 键是旧 Core，按旧规则。端上自己发起的系统通知按 `push.settings.classes` 开关（连上时读一次，`push.settings.updated` 时更新）。契约见 `proto/CONTRACT.md`「站外通知」。

## 3. 所有站外通知的出处和归类

| 出处 | 端 | 归类 |
| --- | --- | --- |
| 审批 `approval.requested` | 四端 | blocked（自动放行、已决定的不推） |
| 新设备登录 `login.requested` | Android、Mac | blocked |
| 接管浏览器（要你登录 / 输验证码） | Core → 四端 | blocked |
| 手机任务要你选 / 要你亲手做的卡 | Core → 四端；Android 另有带「好了」按钮的本机通知 | blocked |
| 设备操作要你确认（每次询问档）、后台打不开界面、闹钟 intent、短信草稿、缺系统授权 | Android、Mac 本机 | blocked |
| 一次性提醒（`notify_kind=reminder`）、重复的提醒任务 | Core → 四端 | asked |
| Android 本机到点提醒、地点提醒 | Android 本机 | asked |
| 说过「做完告诉我」的回复 | Core → 四端 | asked |
| 模型调设备 `notify` | Core 判后下发 | asked（只限你亲口要的 / 你建的定时任务） |
| 主动消息：要紧（priority / weight = urgent、有时效的出口卡） | Core → 四端 | urgent |
| 主动消息：值得 / 有意思、承诺账本追问、route=in_app | — | 只在站内 |
| 聊天回复（没说「做完告诉我」）、定时任务结果、浏览器交回的文件、其他后台回合 | — | 只在站内 |
| 动态新一期 `feed.updated` | — | 只在站内（四端都删了这条通知） |
| Android 升级下载进度 / 中断 | — | 只在站内（关于页、侧栏小点、UpdatePrompt） |
| Android 新版本下好、等你点安装 | Android 本机 | blocked 开关（要你亲手点一下）；渠道「新版本」`app_update_v3`、普通档；每个版本一条，Familiar 在前台时改由弹窗提醒。**例外的理由**：安装必须你在系统确认页点一下，不装手机就一直和电脑、Core 不一致（11-12 晚手机停在旧版、电脑已自动装好），只在站内提示时 App 不打开就永远看不到。见 `docs/design/ota-sync.md` |
| Mac / Windows 新版本下好、等你点安装 | Mac 本机（`Updater.settle`）/ Windows 壳（`remindUpdate`） | 同上一行：blocked 开关和通知总开关，每个版本一条。Mac 只在装不了或 1 小时内一直没机会自动装时发，Windows 窗口不在前面时发（在前面改弹窗）。点了打开 Familiar 并安装。理由同上，见 `docs/design/ota-sync.md` §8 |
| Android 后台连接常驻通知 | Android | 系统要求的前台服务通知，最低打扰、不响不显示图标，不算推送 |
| Mac 自有机器装好了 | Mac 本机 | 连上 Core 之前、你在等的安装，保留 |

没有往你自己的邮箱、短信、IM 推送的通道（给自己发短信 `tools/outward/__init__.py` 本来就拒）。

## 4. 不显示未读数

- Android：所有渠道 `setShowBadge(false)`，不 `setNumber`，小米桌面另把 `extraNotification.messageCount` 置 0。安卓渠道的角标开关、打扰程度只认第一次建时的值，之后改代码不生效，所以每个渠道都换了新 id（`*_v3` / `*_v2`）并删掉旧的；用户把旧渠道关掉过的，新渠道也关着（`Notifier.LEGACY`、`migratedImportance`）。`feed`、`app_update`、`app_update_v2` 渠道只删不建；「新版本下好」用新 id `app_update_v3`。
- Mac：不申请角标权限、不设 `dockTile.badgeLabel`，删掉了 `chat.unread_count` 轮询。
- Windows：没有任务栏覆盖图标或计数。
- Web：标签页标题没有 `(N)`、没有 favicon 红点、不调 `setAppBadge`。
- 应用里：聊天「跳到最新」按钮上的条数改成不带数字的小点（Web / Mac / Windows 共用网页，Android 同样），网页动态页每天标题旁的「N 条未读」改成「有新内容」（Android 本来没有）；旁聊列表本来就只有未读小点。

## 5. 重放（2026-11-11，线上库只读）

今天 00:00–21:17 的 177 条 `bot_message`、23 条 `approval.requested`、4 条 `login.requested`、12 条 `feed.updated`：

- 旧规则（假设你不在前台，是上限）：203 条——聊天回复 148、审批 23、承诺账本追问 16、新设备登录 4、提醒 3、定时任务结果 3、要紧主动 2、动态 2、其他主动 2。
- 新规则：32 条，其中 9 条响、23 条在间隔内静默合并——审批 23（同一笔美团单反复重试占了大半，只有隔开 2 小时的几条响）、新设备登录 4、一次性提醒 3、要紧主动 2（素材找不到、周五发车票还没付）。聊天回复今天没有一条说过「做完告诉我」，全部只在站内。

注意：重放用的是旧事件，当时还没有 `push_cls`（接管浏览器、手机卡、重复的提醒任务），这几类在新版里会多推几条 blocked / asked；旧规则的数也没扣掉「正看着那个会话」的情况。

## 6. iPhone（APNs）

iPhone 不让 App 常驻后台，系统通知只能经 APNs 从 Core 发（`core/src/pam/initiative/apns.py`），推不推仍只看上面那个 `push` 戳，和 Android 同一套分档、去重、间隔：

- `push: null` 不发；有戳的发给每台登记过 token 的 iPhone。App 在前台时端上自己压掉横幅。
- 合并：同一会话一个 `apns-collapse-id`（`s:<session_id>`），新的顶掉旧的；`alert=false` 不响、`interruption-level: passive`、优先级 5。不带角标。
- 审批卡通知一律不带按钮、不带通知类别（付款、危险命令、普通审批都一样）：点开 App 里的卡再批；按钮字只来自模型，端上不写死「允许 / 拒绝」。Android 同。
- 实时活动：App 登记时带了 `live_token`（push-to-start）的，普通审批（不含付款、危险操作）待批时另推一条 `apns-push-type: liveactivity`、topic `<bundle id>.push-type.liveactivity` 开始锁屏 / 灵动岛上的审批卡，30 分钟后过期；live token 失效只删它，不动通知 token。
- 撤掉：发过通知的审批 / 登录已经决定、会话在别处看过时，发一条静默推送带 `familiar.dismiss`，端上撤掉那条。
- 密钥：developer.apple.com → Certificates, Identifiers & Profiles → Keys 新建、勾 Apple Push Notifications service、环境选 Sandbox & Production 的 .p8（只开 Sandbox 的发 TestFlight / App Store 包会回 403 BadEnvironmentKeyInToken；App Store Connect API Key 不能用，APNs 会回 403 InvalidProviderToken）。换 Key 改 `key_file` / `key_id` 后重启 Core 才生效（配置只在启动时读）。放在 Core 的数据目录，路径写进 `config.toml [apns] key_file`，另填 `key_id`、`team_id`、`topic`（bundle id）。没配时 `push.apns.status` 说原因，其余照常。
- token 失效（410 / BadDeviceToken / Unregistered）Core 自己删掉，App 下次启动重登记；移除设备时一起删。
- 依赖 `h2`（APNs 只收 HTTP/2）；部署没同步到依赖时只记一行原因，不影响别的推送。

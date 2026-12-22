# iPhone 节点（原生能力与 Core 侧）

iPhone 版是连 Core 的瘦客户端，和 Android 一样登记成一个设备节点：把手机上的数据交给 Core，接 Core 下发的写入命令，收 Core 发的推送。
不同的是 iOS 不让 App 常驻后台：没有通知读取、短信、通话记录、无障碍，后台只有「后台刷新」和「显著位置变化」两种醒来机会，系统通知只能走 APNs。

App 壳（工程、登录、聊天界面、连接）归 `ios/Familiar/` 的其余部分；本文件说的原生能力在 `ios/Familiar/Node/`，平台无关的逻辑在 `ios/FamiliarKit/Sources/FamiliarKit/Node/`（纯 Swift，Mac 上 `bash ios/scripts/test_familiarkit.sh`，测试在 `ios/FamiliarKit/Tests/node_tests.swift`）。

- 总装：`FamiliarApp` 挂 `NodeAppDelegate`，启动时 `NodeSetup.install()` 登记模块（`NodeHost.shared.add`）、通知代理、后台刷新任务。
- App 不在前台也要连 Core（点通知按钮、快捷指令、后台刷新、位置变化）时用 `NodeWake.shared.with { link in … }`：借 `AppModel.foreground()` 连上，用完 App 仍在后台就 `background()` 断开。
- 授权：第一次连上 Core 时在前台一项一项问一遍（通知 → 日历 → 提醒事项 → 通讯录 → 相册 → 位置，每项只问一次）；之后 Core 调到没授权的命令时，App 在前台就再问，否则回 `permission_denied`「在 iPhone 的「设置 › Familiar」里打开…」。
- 点通知落到哪：`NodeRoute`，网页加载好后由 `WebContainer` 接上，改 hash 路由（`#/chat?s=<会话>&a=<审批>`，同 Mac）。

## 1. 身份

- `platform = "ios"`：`auth.login`、`node.register`、`client.register_capabilities` 都认，设备页算手机（`device_family = phone`）。
- 设备 id 存钥匙串（ThisDeviceOnly），和登录令牌同处。

## 2. 数据源

| 源 | 怎么来 | 什么时候传 |
|---|---|---|
| `ios.calendar` | EventKit 日程，`device.data.publish source=calendar`，字段同 Android（event_id、title、start、end、all_day、location、calendar、description、recurring、change） | 授权后先回填前 30 天、后 90 天；之后前台和后台刷新时按 `EKEventStoreChanged` 增量 |
| `ios.reminders` | EventKit 提醒事项，`source=reminders`，`{reminder_id, title, due?, completed?, completed_at?, list?, notes?, priority?, change?, last_updated?}` | 同上（未完成的全部 + 最近 30 天完成的） |
| `ios.contacts` | Contacts，`source=contacts`，字段同 Android（contact_id、name、phones、emails、organization、job_title、note、last_updated、change） | 授权后全量一次，之后按 `CNContactStoreDidChange` 比对指纹，只传变了的 |
| `ios.location` | 显著位置变化（`startMonitoringSignificantLocationChanges`），`source=location`，`{latitude, longitude, accuracy_m, timestamp_local}` | 系统叫醒时（约 500 米以上的移动），App 被杀也会被叫醒 |
| `ios.geofences` | 围栏进出事件（`geofence.set` 设的），`source=geofences`，字段同 Android | 系统区域监测叫醒时（App 被杀也会被叫醒），不回填 |
| `ios.health` | HealthKit 今天步数和最近心率，`source=health`，`{metric, value, unit, period_start, period_end}`（同 Android HealthWatcher） | HealthKit 后台推送叫醒时（`enableBackgroundDelivery .hourly`），有变化才报；启动后第一轮只记水位，不回填 |
| `ios.photos` | 图片内容源（同 `android.pictures`）：照片缩到长边 1568、JPEG ≤ 3 MB，`POST /v1/ingest/image?source=ios.photos` 放进原始仓，再 `sources.publish` 一张一条 `kind=image` 观察，正文是设备上用 Vision 取出的文字 | 授权后从新到旧分批（每批 ≤ 20 张），只在前台和后台刷新时传；水位存最后一张的创建时间和 localIdentifier |

- 第一次按回填批分批发（`mode=backfill`，最后一批 `done`）：批大小和两批间隔照 Core 回应里的 `history{batch, wait_ms}`（用户在用、后台忙时 Core 让等更久），每批送达就记下这批的指纹，这一轮时间不够（前台约 2 分钟、后台刷新约 20 秒）就停、下次从没发的接着发，全部发完才算回填完；之后 `EKEventStoreChanged` / `CNContactStoreDidChange` 或每次连上时重读一遍，按指纹只把变了的、删了的（`change=delete`）排进持久队列。日历按时间窗读，滑出窗口的不算删。
- 增量批都带 `queue` / `seqs`（同 Android 的持久队列）：没送达的留在本机，下次连上补传，Core 按序号去重。换了 Core（公钥 / owner 变了）本机队列、指纹、回填标记、相册已读记录全部作废。
- 重复日程每次发生单独一条，`event_id = <标识>@<开始毫秒>`；改 / 删作用于整个系列（同 Android 的说法）。通讯录的备注要额外申请权限，不读不写。
- 授权状态只报在 `client.register_capabilities` 的 `data_sources` 里（不带 `device_commands`，Core 不会因此清掉 `node.register` 登记的命令）。
- 相册：只读 iPhone 本机有的照片（只在 iCloud 里的不拉）；低电量模式不读；两轮至少隔 10 分钟；传图走 HTTP，中继入口换同一台 Core 的公网直连入口，没有就只报文字。
- 授权状态随 `client.register_capabilities.capabilities.data_sources` 上报（`is_permission_granted`），数据源页显示「还没有授权，在 iPhone 的「设置 › Familiar」里允许」。
- Core 把 iPhone 的 `device.data` 按节点平台落成 `ios.<源>`（`ingest/android.py`），别的源名丢弃。数据源页按 `platform=ios` 单独一组「iPhone」；删除来源、读取开关、首屏的来源行和其他源同一条路。
- 来源健康默认不监控 `ios.*`（iPhone 不常驻，几小时不报是常态）；用户在 `sources.health.set` 里打开后，断了只请它下次醒来补传。
- 相册不进主动「动手做」（`proactive_work.act_origins` 仍只有 `android.photos`）：那条路要把成片存回手机相册，iPhone 还没有这条命令。

## 3. 写入命令

iPhone 报这些 `device_commands`（名字、参数同 Android，模型和 `calendar.use` / `contacts.use` 不用区分是哪种手机）：

- `calendar.search`、`calendar.events.create`、`calendar.events.update`、`calendar.events.delete`
- `reminder.set`、`reminder.list`、`reminder.update`、`reminder.dismiss`、`reminder.snooze`、`reminder.dismiss_all`：写进系统「提醒事项」（Android 是 Familiar 自己的到点通知），返回 reminder_id；`dismiss_all` 只删 Familiar 自己建的。
- `contacts.search`、`contacts.create`、`contacts.update`、`contacts.delete`
- `location.get`（15 秒内拿不到新定位就给缓存位置并标 `stale`）、`geofence.set`、`geofence.remove`、`geofence.list`：系统区域监测，每个 App 最多 20 个（Android 100）；进出时发本地通知「你已到达 / 离开「X」附近」，并把 `{id, label, event, timestamp_local, latitude, longitude}` 报进 `geofences` 源（落成 `ios.geofences`）。没给「始终」定位时 `geofence.set` 的 `warning` 说清 Familiar 不在前台可能不触发。
- `battery.get`、`network.state`、`notify`；`clipboard.get` / `clipboard.set` 只在 Familiar 在前台时能做（系统限制），否则回 `foreground_required`，读时用户没允许粘贴回 `permission_denied`。
- `health.read`：指标、参数、返回同 Android（steps、distance、calories、heart_rate、resting_heart_rate、sleep、exercise、weight、oxygen_saturation…）。第一次在前台调用时才请 HealthKit 授权；HealthKit 不告诉 App 读权限给没给，读不到时返回空并带 `permission_note`（让模型说「可能没允许，去「健康」App 里打开」），不当成错误。
- `alarm.set`、`alarm.update`、`alarm.dismiss`、`alarm.list`、`alarm.dismiss_all`：AlarmKit（iOS 26 起，静音 / 专注模式下也会响），返回形状同 Android，`via = "alarmkit"`。只能管 Familiar 定的闹钟，「时钟」里用户自己设的看不到，`next_system_alarm` 恒为 null 并带说明；iOS 26 以下不报这几条命令（Core 照常回「这台手机不支持」）。第一次定闹钟时才请授权，拒绝回 `permission_denied`。

对外发送和手机工具选「手机」时（都调 `nodes.pick`，`need_cmds={"ios": (命令,)}`）把报了这条命令的 iPhone 也算进去；iPhone 没有 `message.send`，发短信仍只选 Android。剪贴板工具按 Mac → Android → iPhone 的顺序选。写入在 App 被叫醒的连接上执行；App 不在前台时节点离线，Core 照常回「手机不在线」。

## 4. 推送（APNs）

见 docs/design/push.md「iPhone（APNs）」。端上：

- 启动时请通知权限（文案见下），拿到 device token 后 `push.apns.register {token, env}`；开发包 `sandbox`，TestFlight / App Store `production`。
- 通知不带任何按钮（规矩《审批卡》《付款确认》，只提醒、点开卡再批）：不注册通知类别（启动时清掉旧版注册过的），Core 也不下发 `category`；点通知按 `familiar` 载荷落到会话或审批卡。
- 点通知本身：`familiar.kind = message` 跳到 `session_id` 那个会话，`approval` 跳到审批卡所在会话并滚到卡，`login` 打开新设备登录确认。
- App 在前台时 `willPresent` 不出横幅（站内看得到）。
- 静默推送里的 `familiar.dismiss` 列表：按 collapse-id（即通知的 identifier）撤掉通知栏里那几条。
- 审批实时活动（iOS 17.2 起）：App 把 ActivityKit 的 push-to-start token 随 `push.apns.register` 带上（`live_token`），Core 存进 `apns_live_tokens`。普通审批（不含付款和危险操作，那两类必须解锁进 App）待批时，Core 除了通知另推一条 `apns-push-type: liveactivity`（`event: start`、`attributes-type: ApprovalAttributes`、`attributes.approvalId`、30 分钟后过期），锁屏和灵动岛上只提醒、不带按钮（点开 Familiar 在卡上批）；`familiar.dismiss` 里的 `apr:<id>` 会收起对应活动。410 只删这条 live token。

## 4.0 告知与同意（App Store 指南 5.1.1 / 5.1.2 / 5.1.3）

- 连接前：第一次打开（和升级上来还没同意过的）先出一页说明，再出首次打开页。说的事实照隐私政策核过的写：聊天和这台 iPhone 上允许读的内容发到用户连接的服务器、存在那里；服务器把聊天和用得上的资料发给他在「设置 › 模型」里配置的模型服务；用朋友分享的算力时经官方中转到朋友的服务器（中转不保存、朋友的服务器能看到）；照片给不给模型看、健康数据读不读另外问；开发者不存这些内容。两个按钮「同意并继续」「不同意」，带隐私政策链接。
- 不同意：不连服务器（`AppModel.foreground` 不起）、不起会读数据的模块（`NodeSetup.start`：推送令牌、位置变化、健康后台推送、实时活动令牌）、`DataSync.enqueue` 丢掉、后台刷新直接结束；页面换成「好的，我不连接」+「再看一遍」。
- 健康：第一次 `health.read` 时（App 在前台）先出健康那一页，写明会发给配置的模型服务；同意了才请 HealthKit 授权、才开步数 / 心率后台推送、`health` 源才算授权；不同意回 `permission_denied`（告诉模型别再催、去哪里改），`permissions.health = denied`。撤回时停掉后台推送。
- 记录存本机（`UserDefaults` 的 `consent.data` / `consent.health`：同意与否、文案版本、时间）；文案实质改动时版本加一，旧记录作废重新问。
- 设置 › 关于 ›「内容会发到哪里」（壳声明 `privacy_notice`，页面发 `privacy.show`）：原生表单再看这段说明和同意时间、改健康那一项、撤回同意（撤回 = 断开、不再读，系统授权仍要到「设置 › Familiar」关）。
- 隐私政策网址：Info.plist 的 `FamiliarPrivacyURL`；没有这个键用站点的 `/privacy`，填空字符串不显示链接，只认 https。
- 文案在 FamiliarKit `Node/Consent.swift`，按系统首选语言中文 / 英文。

## 4.1 小组件、控制中心、分享扩展

- `FamiliarWidgets`（小组件扩展）：锁屏小组件「问 Familiar」（圆形 / 方形 / 一行字 + 主屏小号），点开 App；iOS 18 起的控制中心按钮，也能放到操作按钮上，同样打开 App；审批实时活动的界面。
- `FamiliarShare`（分享扩展）：在别的 App 里分享文字、链接、文件（最多 10 个、每个 ≤ 100 MB）给 Familiar。扩展只把内容存进 App Group 的 `share-inbox/<id>/`，不连 Core；超过 100 MB 或超过 10 个的附件不收，关掉分享框前说一句哪些没收、为什么；App 下次连上或后台刷新时把附件经续传会话（`POST /v1/uploads` → `PUT ?offset=`）传上去，再 `chat.stream` 发进主聊天（`client_message_id = share_<id>`，重发不重复），发成才删，7 天没发出去的丢掉。

## 5. 快捷指令（App Intents）

- 「问 Familiar」：带一句话，发进主聊天，等这一轮回答（最多 25 秒）念出来 / 显示；超时就说「Familiar 还在想，打开 App 看回答」。
- 「记一下」：带一句话，发进主聊天，前面加「记一下：」，不等回答。
- 两个都不打开 App（`openAppWhenRun = false`），要先登录过。

## 6. 权限说明文案（Info.plist）

| 键 | 文案 |
|---|---|
| NSCalendarsFullAccessUsageDescription | 读你的日程，帮你提前准备；你让它建日程时写进日历。 |
| NSRemindersFullAccessUsageDescription | 读你的提醒事项，帮你排先后；你让它记的事写进提醒事项。 |
| NSContactsUsageDescription | 认出消息和日程里的人；你让它存联系人时写进通讯录。 |
| NSLocationWhenInUseUsageDescription | 知道你大概在哪，给出附近相关的建议。 |
| NSLocationAlwaysAndWhenInUseUsageDescription | 你换了地方（约 500 米以上）时告诉 Familiar，用来记下行程、按地点提醒。 |
| NSPhotoLibraryUsageDescription | 从相册选图片发给 Familiar；读新拍的照片和截图里的文字，记住对你有用的事，验证码、付款码这类不读。 |
| NSHealthShareUsageDescription | 读你在「健康」里的步数、心率、睡眠和锻炼，在你问起或帮你安排作息时参考；不写入、不改你的健康数据。 |
| NSAlarmKitUsageDescription | 你让我定闹钟时，用 iPhone 的闹钟准时叫你，静音和专注模式下也会响。 |
| NSSupportsLiveActivities | （不是文案）开着才能在锁屏显示待批的审批 |

付款通知的按钮用系统的「先解锁」（`authenticationRequired`），不另要面容 ID 文案。

后台模式：`remote-notification`（静默推送撤通知）、`fetch` + `BGTaskSchedulerPermittedIdentifiers: dev.yoli.pam.ios.refresh`（后台刷新时传照片和日历增量）、`location`（显著位置变化不需要它，不开）。

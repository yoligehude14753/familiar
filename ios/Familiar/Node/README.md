# iPhone 原生能力模块（给 ios-node）

App 本体（ios-app）只提供接口；推送（APNs）、照片 / 日历 / 提醒事项 / 联系人 / 定位上传、快捷指令（App Intents）由 ios-node 在这里填。

## 代码放哪

- iOS 专用代码（用 UIKit、Photos、EventKit、CoreLocation、UserNotifications…）：`ios/Familiar/Node/*.swift`。
- 平台无关的纯 Swift 逻辑（解析、增量游标、打包上传的数据）：`ios/FamiliarKit/Sources/FamiliarKit/Node/*.swift`。
- FamiliarKit **不是**单独的模块：`ios/project.yml` 把 `FamiliarKit/Sources/FamiliarKit` 和 `Familiar` 一起编进 App target，所以不用 `import FamiliarKit`，类型也不用写 `public`。
- FamiliarKit 单测：`bash ios/scripts/test_familiarkit.sh`（swiftc 把 `FamiliarKit/Sources` 全部源码和 `FamiliarKit/Tests/main.swift` 编成一个 Mac 可执行文件跑；没有 XCTest / SwiftPM）。你的测试可以另写一个 `FamiliarKit/Tests/node_main.swift` 加一个脚本，或直接往 `main.swift` 里加一段。
- 整个 App 能在没有 Xcode 的 Mac 上做类型检查（Mac Catalyst 的 UIKit）：

  ```bash
  cd ios && SDK=$(xcrun --show-sdk-path) && swiftc -typecheck -swift-version 5 -sdk $SDK -target arm64-apple-ios17.0-macabi \
    -Fsystem $SDK/System/iOSSupport/System/Library/Frameworks $(find FamiliarKit/Sources -name '*.swift') Familiar/*.swift Familiar/Node/*.swift
  ```

  本机 CLT 的 modulemap 重复报错时，照 `ios/scripts/test_familiarkit.sh` 加 `-vfsoverlay`。真编译在 GitHub 云端：推 `ios-*` tag 跑 `.github/workflows/ios.yml`（归 ios-ci）。

## 接口：`NodeCapability` + `NodeHost`

定义在 `ios/FamiliarKit/Sources/FamiliarKit/Node/NodeHost.swift`。

```swift
@MainActor
final class PhotosModule: NodeCapability {
    var commands: [[String: Any]] {   // 进 node.register 的 commands
        [["name": "photos.recent", "description": "最近的照片", "params_schema": [...], "timeout_ms": 15000]]
    }
    var permissions: [String: String] { ["photos": "granted"] }   // node.register 的 permissions；变了调 NodeHost.shared.changed()
    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] { ... }   // 失败抛 NodeError(code:message:)
    func attached(_ link: CoreLink) { ... }   // 连上 Core（每次 hello_ok 后、node.register 成功后）：可以开始上传
    func detached() { ... }                   // 断开（进后台、网络断）：停
}
```

- 登记：App 启动时 `NodeHost.shared.add(PhotosModule())`。加在 `FamiliarApp.init()` 里（这一行由你加；ios-app 不预先登记任何模块）。
- Core 发来的 `invoke` 由 `CoreLink` 交给 `NodeHost.shared.invoke(command, params:)`，按 `commands` 里的 `name` 找模块；结果自动回 `client.invoke.result {invoke_id, ok, result | error}`。没人认的命令回 `not_supported`。
- 模块要主动发 RPC（如上传数据）：在 `attached(_ link:)` 里拿到 `CoreLink`，用 `try await link.request("<method>", params)`。连接断了会抛错，等下一次 `attached` 再续。
- `node.register` 由 `CoreLink` 发：`{node_id, display_name, platform: "ios", commands: NodeHost.shared.commands, permissions: NodeHost.shared.permissions}`。授权变了调 `NodeHost.shared.changed()`，当前连接会重新 register。
- 设备身份：`Store.device`（`DeviceIdentity`：`nodeID` 形如 `ios-xxxxxxxx`、`displayName`、`platform = "ios"`、`family = "phone"`）。还不认 `ios` 的旧 Core 登录回 400 时 App 改报 `web`（设备照样算手机）。

## 生命周期

iPhone 不常驻后台：App 进后台时 `AppModel.background()` 断开长连接（模块收到 `detached()`），回前台重新连上（`attached(_:)`）。要在后台做事（静默推送、后台刷新、定位变化）的，用系统给的后台机制自己连：`CoreHTTP` 刷新令牌、`CoreLink` 连一次再断。

## Info.plist 和权限

Info.plist 由 XcodeGen 按 `ios/project.yml` 的 `targets.Familiar.info.properties` 生成（`ios/Familiar/Info.plist` 不入仓）。你要加的用途说明（`NSPhotoLibraryUsageDescription` 已有，用于网页里选图；日历 `NSCalendarsFullAccessUsageDescription`、提醒 `NSRemindersFullAccessUsageDescription`、联系人、定位 `NSLocationWhenInUseUsageDescription`…）和后台模式（`UIBackgroundModes: [remote-notification]`）直接加在那里。推送的 `aps-environment` 已在 `ios/Familiar/Familiar.entitlements`（ios-ci 建的）。签名相关（`DEVELOPMENT_TEAM`、`CODE_SIGN_*`）别写进 project.yml，由 fastlane 传。

新的 target（通知服务扩展、小组件、App Intents 扩展）要先在进度文件里告诉 ios-ci，它来注册 bundle id 和描述文件。

## 网页那边

页面通过 `window.__PAM_NATIVE__.capabilities` 知道壳能做什么（`Shell.capabilities`，现在是 app_lock / files / custom_entry / tab_order / appearance / share_code / first_run）。原生能力的开关、授权状态如果要在网页设置里显示，要在 web `lib/bridge.ts` 的 `ShellCap` / `NATIVE_MESSAGES` 加一项、`ios/Familiar/WebContainer.swift` 的桥里接住这条消息，再在 `Shell.capabilities` 里声明。

## 已有的模块（ios-node）

| 文件 | 做什么 |
|---|---|
| `NodeSetup.swift` | `NodeAppDelegate`（FamiliarApp 用 `@UIApplicationDelegateAdaptor` 挂上）：启动时登记全部模块、通知代理、后台刷新 `dev.yoli.pam.ios.refresh` |
| `PushNode.swift` | APNs 登记（`push.apns.register`）、审批 / 付款通知按钮、点通知跳转（`NodeRoute`）、静默推送撤通知、前台不出横幅 |
| `DataSync.swift` | 授权上报（`client.register_capabilities.data_sources`）、回填与增量队列（`device.data.publish`）、首次连上时依次请授权；回填按 Core 回的 `history{batch, wait_ms}` 分批（FamiliarKit `BackfillPlan`），一轮发不完下次接着发 |
| `CalendarNode.swift` | 日历 / 提醒事项读取与 `calendar.*`、`reminder.set|list|update|dismiss|snooze|dismiss_all`（写的是系统「提醒事项」；`dismiss_all` 只删 Familiar 建的，FamiliarKit `ReminderLedger`） |
| `ContactsNode.swift` | 通讯录读取与 `contacts.*` |
| `LocationNode.swift` | 显著位置变化 → `location`；`location.get`；`geofence.set|remove|list`（系统区域监测，最多 20 个，进出事件 → `geofences` 源 + 本地通知；FamiliarKit `Geofence.swift`） |
| `DeviceNode.swift` | `battery.get`、`network.state`、`clipboard.get|set`（只在前台，否则 `foreground_required`）、`notify` |
| `PhotosNode.swift` | 相册 → `ios.photos`（取文字、缩图、传图） |
| `HealthNode.swift` | `health.read`（HealthKit，指标同 Android；第一次在前台调用时才请授权）；步数 / 心率后台推送（`.hourly`）→ `health` 源。Info 里没有 `NSHealthShareUsageDescription` 就不报命令、不碰 HealthKit（FamiliarKit `HealthArgs.swift`） |
| `AlarmNode.swift` | `alarm.set|update|dismiss|list|dismiss_all`（AlarmKit，iOS 26 起；更低版本或没有 `NSAlarmKitUsageDescription` 时不报命令）。只能管 Familiar 定的闹钟，`next_system_alarm` 恒为 null（FamiliarKit `AlarmArgs.swift`） |
| `LiveActivityNode.swift` | 审批实时活动：push-to-start token 随 `push.apns.register` 上报为 `live_token`，Core 推 `liveactivity` 开始；锁屏 / 灵动岛上只提醒、不带按钮，点开 Familiar 在卡上批（数据结构在 `ios/FamiliarWidgets/Shared/`） |
| `ConsentCenter.swift` | 告知与同意：连接前那一页（没同意不连、不起读数据的模块、不排数据）、第一次读健康数据前那一页、设置里再看说明（`privacy.show`）；文案和记录在 FamiliarKit `Consent.swift` |
| `ShareInbox.swift` | 分享扩展（`ios/FamiliarShare/`）存进 App Group `share-inbox/` 的文字、链接、文件，App 连上或后台刷新时 续传会话 `POST/PUT /v1/uploads` + `chat.stream` 发进主聊天，发成才删（FamiliarKit `ShareItem.swift`） |
| `FamiliarIntents.swift` | 快捷指令「问 Familiar」「记一下」 |
| `ios/FamiliarWidgets/` | 小组件扩展：锁屏小组件「问 Familiar」、控制中心 / 操作按钮（iOS 18 `ControlWidget`）、审批实时活动界面 |

后台要连 Core 用 `NodeWake.shared.with { link in … }`（FamiliarKit `Node/NodeWake.swift`）。

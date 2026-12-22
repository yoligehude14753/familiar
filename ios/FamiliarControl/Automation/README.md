# 进程内自动化（ios-ctl-core）

操控版在自己的进程里操控 iPhone：加载 `/System/Developer` 下的私有库、开 XCTest 会话、开「自动化模式」，点、滑、打字、读屏、截图、开关 App。照搬 Poki（AGPL-3.0，出处见仓库根 `THIRD_PARTY_NOTICES.md`）的 `InProcess.m`、`RecoveredNative.m`、`InProcessWDA.swift` 和 PokiCore 的 `Humanize`、`PictureSketch`、元素编号。

**只编进操控版 target**。标准版 target 不能编进这里的任何文件（私有类名、`/System/Developer` 路径会让 TestFlight 拒包）。`ios/FamiliarKit/Sources/FamiliarKit/Control/` 是这一层不碰私有库的纯逻辑（编号、前后屏比较、轨迹、签名判定、空闲关会话、开会话闸门），也只编进操控版；单测 `bash ios/scripts/test_familiarkit.sh`。

接通手机开发者服务、挂开发者磁盘镜像（DDI）、本机回环 VPN 归 ios-ctl-link；这里只判断镜像挂没挂。节点命令、审批、任务卡归 ios-ctl-node，它拿下面这个接口接成 `phone.use` 那套命令。

## 接口（定了尽量不改；要改先在 progress 写【ios-ctl-core→ios-ctl-node】）

入口：

```swift
let automation: PhoneAutomation = ControlAutomation.shared   // = PhoneAutomationFactory.make()，按系统版本选实现；进程里只建一个
```

- iOS 18–26：`XCTestAutomation`（这条路实现了）。
- iOS 27 起：`NativeServicesAutomation`（远程无障碍 + HID 通道，**还没做**）：所有调用回 `unavailable(.notImplemented)`，接口一样。UserDefaults `control.automation.preferXCTest = true` 时 27 也走 XCTest（试验用）。
- iOS 17 及以下：同上回 `unavailable(.unsupportedOS)`。

所有方法都是 `async`，可以从任何线程调；实现内部一个串行队列做动作和读树，截图走另一条队列（同 Poki：截图不排在读树后面）。不会在主线程上阻塞。

```swift
protocol PhoneAutomation: AnyObject, Sendable {
    var backend: AutomationBackend { get }

    // 会话
    func status() async -> AutomationStatus                 // 只看，不开会话、不弹密码框
    func prepare() async -> AutomationStatus                // 开会话 + 自动化模式；已开就复用（几毫秒）
    func close() async                                      // 关会话，「自动化运行中」横幅跟着没
    func setAutomationMode(_ on: Bool) async -> AutomationStatus   // 只开关自动化模式（横幅），会话留着
    func appInFront(_ inFront: Bool)                         // App 进前台 / 后台时告诉我（开机后第一次开会话必须在前台）
    func allowPasscodePromptAgain()                          // 用户取消过密码框后，又在 Familiar 里点了「重新打开」
    var events: AsyncStream<AutomationStatus> { get }        // 状态一变推一次（开好了、在等密码、60 秒空闲关了…）

    // 输入（发之前自动 prepare；锁屏时除了 press 一律 notSent/screen_locked）
    func tap(_ point: CGPoint, within frame: CGRect?) async -> ActionOutcome
    func longPress(_ point: CGPoint, seconds: Double, within frame: CGRect?) async -> ActionOutcome
    func swipe(from: CGPoint, to: CGPoint, seconds: Double, hold: Double, rest: Double) async -> ActionOutcome
    func pinch(center: CGPoint, from: Double, to: Double, seconds: Double) async -> ActionOutcome
    func touch(_ fingers: [[TouchSample]]) async -> ActionOutcome   // 多指，原样发，不加人手处理
    func type(_ text: String) async -> ActionOutcome                // 打进当前有焦点的输入框，不点、不清空
    func press(_ button: HardwareButton) async -> ActionOutcome
    func app(_ bundleID: String, _ operation: AppOperation) async -> ActionOutcome

    // 读屏
    func readScreen(_ options: ReadOptions) async -> ScreenReading
    func screenshot() async -> Screenshot?
    func frontApp() async -> FrontApp?
    func resetNumbering()                                    // 新任务开始时调：下一次读屏从 1 编号
}
```

坐标一律是**屏幕点（pt）**，原点左上；`ScreenReading.screenSize` 给屏幕点大小，截图是像素（`Screenshot.scale` 倍）。前台 App 只占屏幕一部分时（分屏、iPad 窗口）坐标相对那个 App 的区域，同 Poki 的 viewport。

### 人手处理（照搬 Poki Humanize，默认开）

| 调用 | 实际发出去的 |
|---|---|
| `tap` | 接触点偏 0.8 pt 左右（最多 2 pt，给了 `within` 就留在元素中间一半里）；按住对数正态 50–140 ms（中位 75）；抬起前漂不到 1 pt |
| `longPress` | 同 tap 的偏移和漂移，按住时长照给的 |
| `swipe`，`rest == 0` | 甩：最小加加速度曲线截前 62%，抬起时还在加速，列表会滑行；0.4–1.5% 的侧弧（≤6 pt）；约 16 ms 一个采样、间隔不均；动之前 15–40 ms 接触 |
| `swipe`，`rest > 0` | 拖：完整最小加加速度曲线，停稳后再按住 `rest` 秒，列表停在手指停的地方；`hold` 是开始前按住（拖动图标那种） |
| `pinch` | 两指各一条拖，轴线随机转 ±0.25 rad |
| `type` | 按词分段，每段一次输入、各自的速度：40 字以内 12–40 字/秒（中位 22），段间 40–220 ms；更长 40–80 字/秒、段间 20–60 ms；没空格的（中文）2–4 字一段 |
| `touch` | 不处理，原样发 |

`XCTestAutomation(humanize: false)` 关掉（测试对照用）。

### 60 秒空闲

60 秒没有任何调用（状态查询 `status()` 不算）就关会话，横幅跟着没；下一次调用自动重开（同一次开机里不再要密码）。`XCTestAutomation(idleSeconds:idleAction:)` 可改：`idleSeconds = 0` 不关；`idleAction = .pauseAutomation` 只关自动化模式、留会话（Poki 发布版的默认做法，见下面「等真机验」）。

## 数据结构

```swift
enum AutomationBackend: String, Sendable { case xctest, nativeServices }

struct AutomationStatus: Equatable, Sendable {
    var backend: AutomationBackend
    var state: AutomationState
    var screenLocked: Bool?            // nil：读不到（当没锁）
    var automationMode: Bool           // 自动化模式开着（屏幕顶上有「自动化运行中」横幅）
    var developerImageMounted: Bool    // /System/Developer 下的库在不在
    var osVersion: String              // "26.1"
}

enum AutomationState: Equatable, Sendable {
    case closed                        // 没开会话（还没用过 / 空闲关了）；下次调用自动开
    case opening
    case waitingForPasscode            // 开了 5 秒还没好：iOS 在等用户输锁屏密码（开机后第一次）
    case ready(generation: UInt64)     // generation 换了 = 会话换过
    case unavailable(AutomationUnavailable)
}

enum AutomationUnavailable: Equatable, Sendable {
    case unsupportedOS(String)                       // iOS 17 及以下
    case notImplemented(String)                      // iOS 27 原生服务这条路还没做
    case developerImageMissing                       // 镜像没挂：开机后要重新挂（归 ios-ctl-link）
    case automationRefused(code: String, detail: String)  // 开自动化模式被拒：多半是「设置 › 开发者 › 启用 UI 自动化」没开
    case passcodeDeclined                            // 用户取消了 iOS 的密码框；等 allowPasscodePromptAgain()
    case openFamiliarFirst                               // 开机后第一次开会话要 Familiar 在前台
    case apiMismatch([String])                       // 私有接口和这个 iOS 版本对不上：每项「类 方法 实际签名」
    case failed(code: String, detail: String)
}

enum Delivery: String, Sendable { case sent, notSent = "not_sent", unknown }   // unknown：发出去了没等到回音，可能做了，别重发

struct ActionOutcome: Equatable, Sendable {
    var delivery: Delivery
    var code: String?      // 机器可读，见下表
    var detail: String?
    var ms: Int
}

struct TouchSample: Equatable, Sendable { var x: Double; var y: Double; var t: Double }   // t：按下后第几秒
enum HardwareButton: String, Sendable { case home, volumeUp, volumeDown, lock }
enum AppOperation: String, Sendable { case launch, activate, terminate }
// launch：结束再冷启动；activate：切到前台（没在跑就开）；terminate：结束。launch / activate 等它真到前台才回

struct ReadOptions: Equatable, Sendable {
    var picture = true          // 要不要截图
    var maxDepth = 0            // 0：不限（读不完会自己 64→56→40→24→12 往浅了试）
    var maxChildren = 0         // 0：不限
    var textFromPicture = true  // 读不到无障碍树时用 Vision 从截图识字补上
    var collapsedText = false   // 树里有、但里面的字没列出来的大元素，也用 Vision 补
    var full = false            // 每个有字的元素都列（不去和外层重复的字、不去滚动条），收起的元素也补字
}

struct FrontApp: Equatable, Sendable { var bundleID: String; var name: String; var pid: Int32 }
// bundleID == "com.apple.springboard"：桌面 / 多任务 / 系统弹窗

struct ScreenReading: Sendable {
    var front: FrontApp?
    var screenSize: CGSize                // 点
    var controls: [ScreenControl]         // 带编号的控件列表，按树的顺序
    var source: ControlSource             // .tree / .picture（树没读到，识字补的）/ .none
    var renumbered: Bool                  // 这一屏从 1 重新编号（换了 App，或旧编号留下不到 30%）
    var change: ScreenChange?             // 和上一次读屏比；第一次读为 nil
    var screenshot: Screenshot?
    var focusedField: FocusedField?       // 有键盘焦点的输入框
    var locked: Bool
    var notes: [String]                   // 缺了什么、为什么（app_unresponsive…），原样给模型看
    var ms: Int
}

enum ControlSource: String, Sendable { case tree, picture, none }

struct ScreenControl: Equatable, Sendable {
    var ref: Int                // 编号：同一个控件下一次读屏还在就保持不变
    var type: String            // Button、Cell、StaticText、TextField、Switch、Image、Other…（XCUIElementType 去掉前缀）；识字来的是 Text
    var label: String?
    var value: String?
    var identifier: String?
    var frame: CGRect           // 点
    var enabled: Bool
    var selected: Bool
    var focused: Bool
    var clickable: Bool         // 按类型 + enabled 判断能不能点；识字来的算能点（点它的中心）
    var fromPicture: Bool
    var collapsed: Bool         // 字很多、里面却什么都没列出来（App 把一整条帖子收成一个元素）；要里面的字用 collapsedText / full
    var mark: ControlMark       // 和上一次比：.same / .new / .moved
    var text: String { get }    // label 和 value 合起来（"label = value"）
}

enum ControlMark: String, Sendable { case same, new, moved }

struct ScreenChange: Equatable, Sendable {
    var elementsChanged: Bool
    var pictureChanged: Bool?   // nil：没有两张图可比
    var pictureShare: Double?   // 图里变了的比例（0–1），32×64 灰度格子里变动超过 12/255 的格子占比，>1% 算变了
    var pictureBox: CGRect?     // 变动的范围（点）
    var changed: Bool { get }   // elementsChanged || pictureChanged == true
}

struct Screenshot: Sendable {
    var data: Data              // JPEG 或 PNG，见 mime
    var mime: String
    var pixelWidth: Int
    var pixelHeight: Int
    var scale: Double           // 像素 / 点
    func jpeg(maxWidth: Int, quality: Double) -> Data?   // 给看图模型的小图
}

struct FocusedField: Equatable, Sendable { var value: String; var placeholder: String?; var frame: CGRect }
```

### `ActionOutcome.code`

| code | 含义 | delivery |
|---|---|---|
| `screen_locked` | 锁屏了，没发 | not_sent |
| `unsupported_os` / `not_implemented` | iOS 17 及以下 / iOS 27 那条路还没做 | not_sent |
| `developer_framework_unavailable` | 镜像没挂 | not_sent |
| `api_mismatch` | 开会话前的签名预检对不上，detail 列出每项 | not_sent |
| `session_api_unavailable` / `automation_api_unavailable` / `promise_api_unavailable` / `session_reopen_api_unavailable` | 这个 iOS 没有要用的会话接口 | not_sent |
| `touch_event_abi_mismatch` / `text_event_abi_mismatch` / `event_dispatch_abi_mismatch` / `event_api_unavailable` | 发事件的方法签名对不上，没调 | not_sent |
| `native_session_invalidated` / `native_action_superseded` | 会话在发之前没了 | not_sent |
| `session_timeout` | 开会话 6 秒没回 | not_sent |
| `passcode_declined` / `open_familiar_first` / `open_under_way` | 开会话的闸门挡住了（见 `AutomationUnavailable`） | not_sent |
| `reply_timeout` | 发出去了，testmanagerd 没在时限内回 | unknown |
| `reply_error` | testmanagerd 回了错（detail 是原文；没装的 App launch 也是这个，原文由 iOS 给，真机上再看能不能单独认出来） | unknown |
| `not_in_front` | launch / activate 发了，App 没到前台 | unknown |
| `invalid_text` / `invalid_touch` / `unknown_button` / `invalid_argument` | 参数不对 | not_sent |
| `exception` | 私有库抛了异常，没发 | not_sent |

`type` 分最多 4 段发：前面的段打进去了、后面的段失败时回 `unknown`，detail 写打了几个字，别整段重发。

`ScreenReading.notes` 里的 `app_unresponsive: …`：前台 App 主线程卡住，无障碍请求超时；截图照样有、按坐标点照样能用，树等它缓过来再读。卡住的 App 之后不再问，直到它回了那个请求（每个 App 最多挂一个线程），不拖别的 App。

## 文件

| 文件 | 来源 |
|---|---|
| `ControlAutomation.swift` | 新写：`ControlAutomation.shared` |
| `PhoneAutomation.swift` | 新写：上面的协议、`PhoneAutomationFactory`（数据结构在 FamiliarKit `Control/ControlTypes.swift`） |
| `AutomationPreflight.swift` | 新写：开会话前查的 11 个私有方法和签名 |
| `XCTestAutomation.swift` | 改写自 Poki `InProcessWDA.swift`（请求表换成上面的方法）+ AppModel 的空闲关会话 / 开会话闸门 |
| `NativeServicesAutomation.swift` | 新写：iOS 27 那条路的占位 |
| `TextFromPicture.swift` | 改写自 PokiCore `TextRecognition.swift`（Vision） |
| `Native/InProcess.h`、`Native/InProcess.m` | 搬自 Poki，改动见文件头 |
| `Native/RecoveredNative.h`、`Native/RecoveredNative.m` | 搬自 Poki，改动见文件头 |
| `Native/FamiliarAutomation-Bridging-Header.h` | 新写 |
| `../../FamiliarKit/Sources/FamiliarKit/Control/*.swift` | 纯逻辑；`Humanize.swift`、`PictureSketch.swift`、`ScreenNumbering.swift`、`PictureText.swift` 改写自 PokiCore，`AutomationPolicy.swift`（签名判定、空闲、闸门、失败归类、选路）、`ControlTypes.swift`、`Screenshot.swift` 新写 |
| `LICENSE-poki.txt` | Poki 的 AGPL-3.0 全文 |

## 两处运行时替换、签名检查、超时

- `-[XCAXClient_iOS handleAccessibilityNotification:fromElement:payload:]` 换成空实现：开了无障碍以后每条通知都会去要 `XCUIApplication`，在 UI 测试包外面会抛异常把 App 带崩。我们只按需读，用不上通知。
- `+[XCTRunnerDaemonSession sharedSession]` 换成先回自己开的会话：关过一次再开时，XCTest 的无障碍客户端和截图还拿着旧会话，读屏会一直挂。配合「换代时清掉卡住标记、新建 `XCAXClient_iOS`」。
- 签名：每个私有方法调之前都比对 `NSMethodSignature` 的返回值和参数编码（`InProcess.m` 的 `PKMatches`），对不上回 `*_abi_mismatch`，不调。开会话时另外整体预检一遍（`AutomationPreflight`，判定逻辑在 FamiliarKit `ABISignature`，有单测），对不上的列进 `apiMismatch`。
- 超时：每个无障碍请求（读树、前台 App 列表、点测、开无障碍）各自一个线程，到时放弃：读树 6 秒、单元素 3 秒、无障碍服务本身 4 秒。

## 等真机验

见 `~/Documents/pam-muse-ref/status/batch-release/IPHONE-PLAN.md` 第六节「ios-ctl-core」各条。CI 只能证明编得过、纯逻辑对；私有库在模拟器上能不能加载见那一节写的。

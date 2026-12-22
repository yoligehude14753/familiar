# Link：iPhone 操控版的「接通」层

只在操控版（target `FamiliarControl`，编译条件 `FAMILIAR_CONTROL`）里；标准版 `Familiar` 不编进这里任何代码。
做法照 Poki（AGPL-3.0-only），协议部分直接用 Poki 的 Rust launcher（基于 MIT 的 idevice），不用 Swift 重写。

```
配对文件（电脑上生成，ops/iphone/prepare.sh 放进「文稿」，或隔空投送「用 Familiar 操控打开」）
  → LinkVault 存钥匙串（正本）+ App Group 文件（launcher 读）
本机连接（FamiliarTunnel 包隧道，只接管 10.7.0.1/32，源/目的对调后送回）
  → launcher 经 10.7.0.1 连手机自己的 RemotePairing :49152 / lockdown :62078
开发者磁盘镜像（LinkDiskImage：运行时下载、逐文件 SHA-384、续传换源）
  → launcher 经 cryptexd 安装，联网找 Apple TSS 个性化（每次开机一次）
挂好以后：ios-ctl-core 的自动化层接手（启用 UI 自动化、锁屏密码）
```

## 给 ios-ctl-node 的接口

都在主线程（`@MainActor`）上：

```swift
@MainActor final class LinkHub: ObservableObject {
    static let shared: LinkHub
    @Published private(set) var readiness: LinkReadiness

    /// 现在能不能操控、不能的话差哪一步（不动手，只看）
    func current() -> LinkReadiness
    /// 把我自己能做的做掉（收配对文件、开本机连接、下载并挂镜像），最多等 timeout 秒，回做完以后的情况。
    /// 同时只跑一个，重复调用等同一个。用户在设置里关掉的本机连接不会自己打开。
    func prepare(timeout: TimeInterval = 150) async -> LinkReadiness
    /// 情况一变就给一份（先给一份现在的），拿它触发重新 node.register；不再迭代时自动退订
    func changes() -> AsyncStream<LinkReadiness>
    /// 手机任务进行中留在后台：phone.task 开始时 hold()、结束时 release()，按次数配对。
    /// 静音音频（和别的声音混放）；被别的 App 的声音打断时，用户给过定位授权就用最粗的定位顶上（不弹授权框、不读位置）
    func hold()
    func release()
    /// 自动化层报来的情况（只记在这次开机上）
    func report(automation: AutomationFact)
    /// 自动化层发现镜像没了：下次 prepare 重新挂
    func imageLost()
}

struct LinkReadiness: Codable, Equatable {
    var ready: Bool                    // 能操控
    var step: LinkStep                 // 第一条没过的步骤；ready 时为 .ready
    var reason: String?                // 同一步里的细分（见下表）
    var say: String                    // 给用户看的一句话（第一人称，按系统语言中/英）
    var whereToGo: String?             // 去哪点
    var settingsURL: String?           // 能跳设置时的链接（App-prefs:…，跳不了就退回本 App 的设置页）
    var selfHealing: Bool              // 我自己在处理（等着就行），用户不用动
    var passcodeNeededOnFirstUse: Bool // 就绪了，但这次开机第一次操作时会要输锁屏密码
    var nodeState: String              // 报给 Core 的名字（见下表最后一列）
}
```

`LinkStep` 的顺序就是检查顺序：`unsupported`、`developerMode`、`trustDeveloper`、`pairing`、`loopback`、`diskImage`、`uiAutomation`、`passcode`、`ready`。
`trustDeveloper` 在 App 里查不出来（没信任就打不开 App），只在引导页清单和 Mac 脚本里出现，`current()` 不会返回它。

| step | reason | 什么情况 | selfHealing | nodeState |
| --- | --- | --- | --- | --- |
| unsupported | ios_too_old | 低于 iOS 17.4 | 否 | unsupported |
| developerMode | nil / unknown | 开发者模式没开；unknown＝手机上没有 cryptexd | 否 | developer_off |
| pairing | missing / rejected | 没有配对文件；手机不认（换过电脑、抹过、过期） | 否 | unpaired |
| loopback | off / connecting | 本机连接没开 / 正在连 | 是 | not_running |
| loopback | denied / unavailable | 用户在设置里关了或拒绝添加 VPN；扩展起不来 | 否 | not_running |
| loopback | loopback / handshake / unreachable | 连上了但到不了手机自己的服务 | 否 | not_running |
| diskImage | download / downloading / mount / mounting / bad | 正在下载或挂镜像；bad＝文件坏了已删，会重下 | 是 | no_image |
| diskImage | download_failed / network / refused | 下载失败；挂的时候没网（TSS）；手机拒绝 | 否 | no_image |
| uiAutomation | nil | 设置 › 开发者 › 启用 UI 自动化 没开 | 否 | automation_off |
| passcode | waiting / declined | 正在等用户输锁屏密码；用户取消了 | 否 | passcode |
| ready | nil | 能操控 | — | ready |

### 和 ios-ctl-core 的对应

自动化层拿到结果后调 `LinkHub.shared.report(automation:)`：

| ios-ctl-core | 调用 |
| --- | --- |
| `.waitingForPasscode` | `report(automation: .waitingForPasscode)` |
| `.unavailable(.automationRefused)` | `report(automation: .uiAutomationOff)` |
| `.unavailable(.passcodeDeclined)` | `report(automation: .passcodeDeclined)` |
| `.ready` | `report(automation: .ready)` |
| `.unavailable(.developerImageMissing)` | `imageLost()`，再 `await prepare()` |

建议用法：node 收到操控请求时先 `current()`；不 ready 且 `selfHealing` 就 `await prepare()`；还不行就把 `say` / `whereToGo` 回给用户，`settingsURL` 有就附一个按钮。

## 给 ios-release：App 里的接入点（`#if FAMILIAR_CONTROL`）

- App 启动、回前台（`scenePhase == .active`）：`LinkHub.shared.foreground()`
- `.onOpenURL { url in LinkHub.shared.handleOpen(url) }`（「用 Familiar 操控打开」配对文件）
- 引导页：`LinkSetupView()`（SwiftUI，自己观察 `LinkHub.shared`）
- 工程：Info.plist 开 `UIFileSharingEnabled`（Mac 脚本经 house_arrest VendDocuments 放文件要用）；
  链接 `libpoki_launcher.a`（`rust/build_ios.sh` 产出到 `rust/build/ios/`）、`-lc++`、Security、SystemConfiguration；
  `SWIFT_INCLUDE_PATHS` 指 `rust/include`（`import PokiLauncherFFI`，不占 bridging header）；
  sources 排除 `Link/rust/**`、`Link/Tests/**`。

## 文件

| 文件 | 干什么 | 出处 |
| --- | --- | --- |
| LinkState.swift | 状态机（纯逻辑） | 新写 |
| LinkCopy.swift | 中英文案、设置链接 | 新写 |
| LinkPairingFile.swift | 认配对文件（lockdown / RPPairing） | 新写，必填项对齐 idevice |
| LinkDiskImage.swift | 镜像清单（写死 SHA-384）、续传换源下载 | 新写，思路同 Poki DDI.swift |
| ControlLinkConfig.json | 下载源列表 | 新写 |
| LinkVault.swift | 钥匙串 + App Group 保存、从文稿收文件 | 新写 |
| LinkHTTPSession.swift | URLSession 续传下载 | 新写 |
| LinkHub.swift | 汇总、对外接口、准备流程 | 新写 |
| LinkSetupView.swift | 引导页 | 新写 |
| LinkHold.swift | 任务进行中留在后台 | 改编自 Poki KeepAlive.swift + BackgroundKeeper.swift |
| LinkTunnel.swift | 管本机连接（NETunnelProviderManager） | 改编自 Poki LoopbackTunnel.swift |
| LinkLauncher.swift | Swift 包 Rust launcher | 改编自 Poki RustLauncher.swift |
| rust/ | launcher（staticlib） | Poki native/launcher（见 rust 下文件头） |
| ../../FamiliarTunnel/*.swift | 包隧道扩展 | Poki LoopbackTunnel 扩展 |

## 测试

- `bash Tests/run.sh`：Mac 上 swiftc 编纯逻辑文件跑（状态机、文案、配对文件、回环包对调、下载续传换源校验）。
- `bash rust/build_ios.sh --test`：取 idevice（固定提交 + Poki 补丁）、跑 launcher 自己的单测、编 iOS 静态库。
- 只有真机能验的列在 IPHONE-PLAN.md 第六节。

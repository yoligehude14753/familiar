# iPhone 的构建、发版与分发

两个 App 同一个工程（`ios/project.yml`，XcodeGen），编译和签名都在 GitHub 的 `macos-26` runner 上做，本机不需要 Xcode。

| | 标准版 | 操控版 |
|---|---|---|
| target / scheme | `Familiar`（内嵌小组件扩展 `FamiliarWidgets`、分享扩展 `FamiliarShare`） | `FamiliarControl`（内嵌包隧道扩展 `FamiliarTunnel`） |
| bundle id | `dev.yoli.pam.ios`、`dev.yoli.pam.ios.widgets`、`dev.yoli.pam.ios.share` | `dev.yoli.pam.ios.control`、`dev.yoli.pam.ios.control.tunnel` |
| App Group | `group.dev.yoli.pam.ios`（Info.plist 键 `FamiliarShareGroup`） | `group.dev.yoli.pam.ios.control`（键 `FamiliarAppGroup`） |
| 分发 | TestFlight（内部测试组；外部测试过审后有公开链接） | 侧载：Apple Distribution 证书 + Ad Hoc 描述文件，只有登记过的 iPhone 能装 |
| workflow | `.github/workflows/ios.yml` | `.github/workflows/ios-control.yml` |
| 下载页 / manifest | `/v1/app/manifest?platform=ios&channel=testflight` | `/v1/app/manifest?platform=ios&channel=control` |

私有接口只在操控版：标准版不编 `ios/FamiliarControl/`、`ios/FamiliarTunnel/`，`ios.yml` 编完标准版跑 `ios/scripts/check_std_clean.sh` 查 App 和内嵌扩展的二进制，并确认两个扩展只嵌在标准版里。

两个扩展的源码归 ios-std；`project.yml` 里它们的源码目录标了 `optional`，源码没合进来时是空扩展，工程照样编得过。`fastlane beta` 给 App 和两个扩展各取一份 App Store 描述文件，按 target 设签名。

## 版本号

- 和其它端同一套：显示版本号（如 `0.3.9.58`）和 build 号（HEAD 提交时间推导，`(ct - 1767225600) / 60`；发版工具遇到不大于线上时用线上 +1，以发版工具给的为准）。
- App Store 的 `CFBundleShortVersionString` 最多三段：取前三段（`0.3.9`）；完整版本号放 Info.plist 的 `FamiliarDisplayVersion`，App 里显示它。`CFBundleVersion` = build 号，单调递增，TestFlight 按它区分。
- 发版 tag：`ios-<显示版本号>`，附注 `build=<build 号>`。`ios.yml` / `ios-control.yml` 从 tag 名取版本、从附注取 build；没有附注（手打的 tag、PR）按提交时间推导。

## 标准版随发版上 TestFlight

发版工具（`~/.cache/rel-one.sh`，补丁见 `status/batch-release/ios-release-tools.patch`）在其它端上线后：

1. 给同一个提交打附注 tag `ios-<版本>` 推到 GitHub（推 tag 不走 `.githooks`；本机只做 git，不占发版要的算力）。
2. GitHub `ios.yml` 归档、签名、传 TestFlight 内部测试组（`fastlane beta`）。
3. 后台等 GitHub 的结果，成功或失败各写一行进度。tag 推不上、TestFlight 失败都不让这次发版失败。

## 操控版

**出包**：`ios-control.yml` → `fastlane control` → artifact `familiar-ios-control`（`ios-control.ipa` + `ios-control.json`）。手动运行随时出；仓库变量 `IOS_CONTROL_ENABLED=1` 后每个 `ios-*` tag 也出（开发者后台建好之前别开）。

**放到下载站**：本机 `ops/ios_control_publish.sh --apply`（默认取最近一次成功的运行，先下载校验，再放进服务器 `~/.pam/dist/`）。Core 读 `dist/ios-control.json`，包的 sha256 对得上才在 manifest 里给出包地址和 `/v1/app/ios-control.plist`（`itms-services` 安装清单，按来访主机拼 https 地址）；下载页的「安装」就是 `itms-services://?action=download-manifest&url=…`，只在 iPhone 的 Safari 里有用。

**登记一台 iPhone**（Ad Hoc 只认描述文件里的设备）：

1. 用户拿 UDID：iPhone 用线接到 Mac，访达里点这台 iPhone，点设备名下面那行灰字直到出现 UDID，右键「拷贝 UDID」（Windows 用「Apple 设备」App）。下载页写了同样的步骤。
2. 管理员在 GitHub：Actions › ios-control › Run workflow，填 UDID 和名字。它先把设备登记进开发者账号，再重新生成两个 Ad Hoc 描述文件（App 和扩展），出新包。
3. 本机 `ops/ios_control_publish.sh --apply`，告诉用户去下载页装。
4. 用户装好后：设置 › 隐私与安全性 › 开发者模式 打开并重启；其余（配对、启用 UI 自动化）由 App 里的引导页带着做。

一个开发者账号每年最多登记 100 台 iPhone。

## 开发者后台要先建的（建一次）

标准版（小组件、分享扩展、健康上 TestFlight 之前；没建好时 `fastlane beta` 取描述文件会失败，TestFlight 这一步失败不影响其它端发版）：

- App ID `dev.yoli.pam.ios` 加能力：App Groups（`group.dev.yoli.pam.ios`）、HealthKit（含 Background Delivery）。改了能力后，它的 App Store 描述文件要重新生成。
- App ID `dev.yoli.pam.ios.widgets`：App Groups（同一个）。
- App ID `dev.yoli.pam.ios.share`：App Groups（同一个）。
- App Group `group.dev.yoli.pam.ios`。
- 两个扩展的 App Store 描述文件（`fastlane beta` 用 API 会自动建，也可以在后台手建）。
- 闹钟（AlarmKit）、实时活动、控制中心按钮不用开能力，只要 Info.plist 的说明和开关（已加）。

HealthKit 的代价：App Store Connect 的 App 隐私问卷要勾「健康与健身」数据；审核会问读健康数据做什么，备注里要写清用途（问起时参考、帮你安排作息，只读不写）、在 App 里的入口，以及这些数据会发给用户配置的模型服务——按指南 5.1.2 / 5.1.3，交给第三方前要在 App 里明确告知并征得同意，不能用于广告；隐私政策要单列健康数据。被拒的常见原因是用途说不清，或者 App 里看不到用健康数据的功能。如果要先把审核风险压低，可以先不在标准版开健康（从 `Familiar.entitlements` 去掉 HealthKit、删掉 `NSHealthShareUsageDescription`，HealthNode 会回 unavailable），其余扩展照常。

操控版：

- App ID `dev.yoli.pam.ios.control`：Push Notifications、App Groups（`group.dev.yoli.pam.ios.control`）、Network Extensions。
- App ID `dev.yoli.pam.ios.control.tunnel`：App Groups（同一个）、Network Extensions。
- App Group `group.dev.yoli.pam.ios.control`。
- 至少登记一台 iPhone，然后两个 Ad Hoc 描述文件（`ios-control.yml` 勾「重新生成」会用 API 自动建，也可以在后台手建）。
- 证书沿用现有 Apple Distribution（GitHub Secrets `IOS_DIST_P12_BASE64` / `IOS_DIST_P12_PASSWORD`），API key 沿用 `ASC_*`。

## TestFlight 外部测试（过审的基础版）

外部测试组的每个新版本号要过一次 Beta App Review。要准备的：

- **测试信息**：测试版说明（这个 App 能做什么）、反馈邮箱、隐私政策网址（必填；下载站还没有隐私政策页）、每个 build 的「测试内容」。
- **审核联系人和登录信息**：联系人姓名、电话、邮箱；App 首次打开必须连上一台 Familiar 服务器，审核员没有，所以要给一个专门的演示服务器入口（加入链接或二维码 + 说明），里面只放编好的示例数据，审核期间一直在线，不连任何人的真实数据和模型额度。
- **审核备注**：Familiar 是连接用户自己服务器的客户端；每个权限在什么界面、为什么要（尤其「始终」定位、通讯录、相册读文字）；聊天内容会发给用户自己配置的模型服务（指南 5.1.2 要求明确告知并征得同意，App 里要有对应的告知）；演示入口怎么用。
- **其它**：加密出口合规已在 Info.plist 声明（`ITSAppUsesNonExemptEncryption = NO`）；隐私清单 `PrivacyInfo.xcprivacy` 已有；`NSAllowsArbitraryLoads` 要在备注里说明（用户自建服务器常是局域网 http）。如果 App 里能新建账号，还要有删除账号的入口（指南 5.1.1(v)）。

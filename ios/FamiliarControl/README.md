# 操控版（FamiliarControl）

iPhone 操控版 = 标准版全部源码 + 本目录 + 回环 VPN 扩展 `ios/FamiliarTunnel/`。侧载安装，不上 TestFlight / App Store。

| | 标准版 | 操控版 |
|---|---|---|
| target / scheme | `Familiar` | `FamiliarControl`（内嵌 `FamiliarTunnel`） |
| bundle id | `dev.yoli.pam.ios` | `dev.yoli.pam.ios.control`；扩展 `dev.yoli.pam.ios.control.tunnel` |
| App Group | 无 | `group.dev.yoli.pam.ios.control`（App 和扩展共用，Info.plist 键 `FamiliarAppGroup`） |
| 后台模式 | remote-notification、fetch | 再加 location、audio |
| 权限 | aps-environment | 再加 App Group、`networkextension: packet-tunnel-provider` |
| 编译条件 | — | `FAMILIAR_CONTROL`（共用代码里 `#if FAMILIAR_CONTROL`） |
| 显示名 | Familiar | Familiar 操控 |

规矩：

- 私有接口的代码、类名字符串、`/System/Developer` 路径只许出现在本目录和 `ios/FamiliarTunnel/`。标准版 target 不编这两个目录；CI 编完标准版跑 `ios/scripts/check_std_clean.sh` 查二进制。
- 同一个 target 里 Swift 文件名不能重名，本目录的文件别和 `ios/Familiar/` 下的撞名（加 `Control` 前缀）。
- `ios/project.yml` 只有 ios-release 改：要加 target、权限说明、扩展、后台模式，在进度文件写【→ios-release】。

| 目录 | 归谁 |
|---|---|
| `Automation/` | ios-ctl-core |
| `Link/`、`ios/FamiliarTunnel/`、`ops/iphone/` | ios-ctl-link |
| `Node/` | ios-ctl-node |

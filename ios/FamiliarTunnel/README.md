# FamiliarTunnel（归 ios-ctl-link）

操控版内嵌的包隧道扩展（NetworkExtension packet tunnel），bundle id `dev.yoli.pam.ios.control.tunnel`，target `FamiliarTunnel`，只嵌在 `FamiliarControl` 里。只接管 `10.7.0.1/32`，把包的源和目的对调送回本机，让 App 能访问这台 iPhone 自己的开发者服务。

- 和 App 共用 App Group `group.dev.yoli.pam.ios.control`（Info.plist 键 `FamiliarAppGroup`）。
- 主类名固定 `PacketTunnelProvider`（Info.plist 的 `NSExtensionPrincipalClass`）。
- 扩展里只能用 App Extension 允许的 API（`APPLICATION_EXTENSION_API_ONLY`）。
- 要加依赖（Swift 包等）在进度文件写【→ios-release】。

`PacketTunnelProvider.swift` 是占位，随便改。

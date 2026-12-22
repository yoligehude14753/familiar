import Foundation

/// 接通这台 iPhone 自己（ios-ctl-link）：配对文件、回环 VPN、RemotePairing / lockdown、开发者磁盘镜像、状态机和引导页。
/// 对外入口是 LinkHub.shared（README.md）。
enum ControlLink {
    /// 和 FamiliarTunnel 共用的 App Group（project.yml 的 FAMILIAR_CONTROL_APP_GROUP，Info.plist 的 FamiliarAppGroup）。
    static var appGroup: String {
        Bundle.main.object(forInfoDictionaryKey: "FamiliarAppGroup") as? String ?? "group.dev.yoli.pam.ios.control"
    }
}

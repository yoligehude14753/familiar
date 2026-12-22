// 「移除这台 Mac 上的 Familiar」（docs/design/install-uninstall.md §3.4，backlog U-11）：菜单栏 / 主菜单里的入口，确认后让这台 Mac 上的 Familiar 自己卸载。
// 走和 `npx @yoliyoli/familiar uninstall` 同一份清单（core/src/pam/data/uninstall_manifest.json）：这里不自己拼删除步骤，只发 machine.uninstall——
// Familiar 先撤销自己建的分享口令、解除通道上的登记，再由脱离的清理进程按清单停 LaunchAgent（uk.yoliyoli.pam-solo）、结束残留进程、删数据目录；只动 Familiar 自己装的。
// 本文件只有判断和一次请求，不依赖 AppKit / AppState，macos/scripts/test_solo_removal.sh 单独编译它跑断言。
import Foundation

enum SoloRemoval {
    enum Outcome: Equatable {
        /// 已移除。channelKept：通道上的登记没能解除（连不上通道、通道不支持）；解除了或本来没登记为 false
        case removed(channelKept: Bool)
        /// 现在没连上任何 Familiar
        case notConnected
        /// 现在连的不是这台 Mac 上的 Familiar：machine.uninstall 删的是它连着的那一台，不能发
        case notThisMac
        case failed
    }

    static var port: Int { AppVariant.current.soloPort }

    /// 入口要不要出现：这台 Mac 上装过本机服务（LaunchAgent 的 plist 在），并且已记成这台 Mac 自己的 Familiar
    static func available(plistExists: Bool, adoptedHostID: String?, soloHostID: String) -> Bool {
        plistExists && adoptedHostID == soloHostID
    }

    /// 当前连的地址就是这台 Mac 上的本机服务（回环地址 + 18820）；别的（云端、服务器、另一台电脑）一律不是
    static func isThisMac(_ url: String?) -> Bool {
        guard let url, let u = URL(string: url), let host = u.host?.lowercased() else { return false }
        return ["127.0.0.1", "localhost", "::1"].contains(host) && u.port == port
    }

    /// 取名称（machine.uninstall 要「名称 + confirm」两样）→ 发 machine.uninstall。用户的确认在界面上做过了，这里不再让人输入名称。
    static func run(request: (String, [String: Any]) async throws -> [String: Any]) async -> Outcome {
        let info: [String: Any]
        do { info = try await request("machine.uninstall_info", [:]) } catch { return .failed }
        guard let name = info["name"] as? String, !name.isEmpty else { return .failed }
        let reply: [String: Any]
        do { reply = try await request("machine.uninstall", ["confirm": "uninstall", "confirm_name": name]) } catch { return .failed }
        guard (reply["ok"] as? Bool) == true else { return .failed }
        let relay = reply["relay"] as? String ?? "none"
        return .removed(channelKept: !(relay == "released" || relay == "none"))
    }
}

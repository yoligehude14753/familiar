// 「同意过一次就不再问」里只依赖 UserDefaults 的两段逻辑，单独成文件，脚本测试（scripts/test_consent_once.sh）能用临时 suite 直接跑：
// 1. 本机能力档位的第三次迁移：旧迁移（Store.migratePerms 的 v2）会把整项能力推成「每次询问」，已分不清哪些是用户自己选的，统一清回默认。
// 2. 缺系统授权的引导每种授权只做一次，记在 perm.guided.<授权>。
import Foundation

enum ConsentOnce {
    static let migratedKey = "perm.migrated.v3"

    /// 一次性：值为 ask 的能力档位清掉（回到「没设过」的默认档，默认值由 Store.policy 决定），deny / allow 原样保留。
    /// 标记写入后不再执行，所以用户之后在权限页手动选的「每次询问」不会被再清掉。
    static func clearAskPolicies(_ d: UserDefaults, capabilities: [String]) {
        guard !d.bool(forKey: migratedKey) else { return }
        for cap in capabilities where d.string(forKey: "perm." + cap) == "ask" { d.removeObject(forKey: "perm." + cap) }
        d.set(true, forKey: migratedKey)
    }

    /// 这种系统授权的引导是否已经做过（弹过框、发过通知或带去过系统设置）
    static func guided(_ d: UserDefaults, _ kind: String) -> Bool { d.bool(forKey: "perm.guided." + kind) }

    static func markGuided(_ d: UserDefaults, _ kind: String) { d.set(true, forKey: "perm.guided." + kind) }
}

// FirstRun.swift
// 首次打开判断辅助：纯静态、无副作用。真正的状态由 AppState.firstRun（@Published Bool）持有。
// 首次逻辑由 OwnMachineEntry.isFirstRun 决策，这里只提供凭据文件 / UserDefaults 的低层检查。
import Foundation

enum FirstRun {

    // MARK: 测试注入

    /// 替换 Bundle.main.bundleIdentifier（隔离旧凭据条目名，避免迁移时读到正式令牌）
    nonisolated(unsafe) static var _testBundleID: String? = nil

    // MARK: 旧凭据条目名（只给「迁移一次」用；SecretsFile.swift 的 SecretSession / SecretVault 从这里取）

    /// 旧钥匙串条目按 bundle id 分开：中文正式包 dev.yoli.pam.mac 用 base（老用户就是这么存的，迁移要认），
    /// 英文包 dev.yoli.pam.mac.global 和测试构建各用 base.<bundleID>。两个正式包的条目不同，互相读不到对方的令牌。
    /// 新的落盘位置（secrets/session.json、secrets/vault.json）是每份安装自己的数据目录，不再按 bundle id 分（HOME 就分开了）。
    nonisolated static func keychainService(_ base: String = "dev.yoli.pam.refresh_token", bundleID: String) -> String {
        bundleID.isEmpty || bundleID == "dev.yoli.pam.mac" ? base : base + "." + bundleID
    }

    // MARK: 检查有没有存过刷新令牌（同步）

    /// 读 `secrets/session.json`（零 SecItem）；文件不存在时在这里做**唯一一次**旧凭据迁移
    /// （旧库用不了就静默跳过，返回 false = 未登录，不报错、不重试、不弹窗）。
    nonisolated static func hasSavedToken(bundleID: String) -> Bool {
        SecretSession.hasToken(bundleID: bundleID)
    }

    /// 用 Bundle.main.bundleIdentifier 的简写（测试可注入）
    nonisolated static func hasSavedToken() -> Bool {
        hasSavedToken(bundleID: _testBundleID ?? Bundle.main.bundleIdentifier ?? "")
    }

    // MARK: 组合检查（roster + 凭据文件）

    /// 名册和存下的令牌都没有 → true（首次）；有任一 → false
    nonisolated static func detect(defaults: UserDefaults, bundleID: String) -> Bool {
        if defaults.data(forKey: "roster") != nil { return false }
        return !hasSavedToken(bundleID: bundleID)
    }
}

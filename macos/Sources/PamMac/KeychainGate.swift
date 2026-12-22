// KeychainGate.swift
// 「这一次能不能去读旧凭据库（登录钥匙串）」的进程级判定——**它现在只有一个用处**：
// 守住「凭据文件不存在时的第一次启动，要不要尝试从旧钥匙串迁移一次」。
//
// ── 为什么 App 不再用钥匙串（用户要求：这台机器上就不应该再出现任何钥匙串请求）──────────────
//   * 开源用户在本机 ad-hoc 编译（无 Provisioning Profile / 无团队标识）时，secd 对 delete / update 回 -34018，
//     保存和清理令牌都失败；HOME 与登录钥匙串不一致时回 -25294，每次启动都白打一趟 secd；
//   * 正式包每次 OTA 覆盖更新 CDHash 都变，老条目会再弹一次「始终允许」——这条路修不掉，只能不走。
//   所以凭据持久化整体搬到应用专属 0600 文件（SecretsFile.swift）：主路径零 SecItem，
//   旧钥匙串只在「凭据文件还不存在」时被读一次做迁移，读完写 migrated_from_keychain=1，此后永不读。
//
// ── 这个闸门的语义（收窄之后）────────────────────────────────────────────────
//   * 能力类状态码 → 直接判「不可用」，迁移当场跳过，**进程内不再重试**（迁移本身也只会被尝试一次）：
//       -34018 errSecMissingEntitlement   没有团队签名 / 没有 keychain-access-groups（ad-hoc 编译、包被改过）
//       -25391                            无 entitlement 侧的另一种表现（SecBase 没有对应符号，按字面量收）
//       -25308 errSecInteractionNotAllowed 非交互环境 / 钥匙串锁着（弹不出授权框，来一次白来一次）
//       -128   errSecUserCanceled         用户点了「拒绝」：尊重这个答复，本次启动别再问
//       -25291 errSecNotAvailable         这台机器上没有可用的钥匙串服务
//       -25294 errSecNoSuchKeychain       找不到登录钥匙串（HOME 被隔离 / 还没登录 / 目录被删）
//   * -25300 errSecItemNotFound 是**正常语义**（旧库没有这条 = 没登录过），原样放过，不改判定、不打日志。
//   * 判定之后进程内一直有效：迁移读一次失败就停手，不留任何周期性重试。
//   * 日志只写状态码和原因，不写任何凭据内容；也不把 OSStatus 摔到用户脸上（迁移失败对用户就是「未登录」）。
import Foundation
import Security

enum KeychainGate {

    enum Verdict: Equatable {
        case unknown             // 还没试过
        case usable              // 登录钥匙串文件在、至少能试一次
        case unusable(OSStatus)  // 这一轮不值得再试
    }

    /// 判「不可用」的状态码（见文件头）。命中就意味着：迁移跳过、不重试、不弹窗。
    static let giveUpErrors: Set<OSStatus> = [
        errSecMissingEntitlement,     // -34018
        errSecInteractionNotAllowed,  // -25308
        errSecUserCanceled,           // -128
        errSecNotAvailable,           // -25291
        errSecNoSuchKeychain,         // -25294
        -25391,                       // 无 entitlement 侧的另一种表现，SecBase 里没有符号
    ]

    /// 登录钥匙串文件在不在：**免 secd** 的预检，HOME 被隔离到 /tmp 的副本这一步就判不可用，一次 SecItem 都不打。
    /// 测试替换它，不碰真钥匙串。
    nonisolated(unsafe) static var loginKeychainProbe: () -> Bool = defaultLoginKeychainProbe

    /// 日志出口：默认 NSLog（进统一日志），测试替换成收集器
    nonisolated(unsafe) static var logSink: (String) -> Void = { NSLog("%@", $0) }

    private static let lock = NSLock()
    nonisolated(unsafe) private static var verdict: Verdict = .unknown
    nonisolated(unsafe) private static var logged: Set<String> = []
    nonisolated(unsafe) private static var probeCount = 0

    // MARK: 读

    static var current: Verdict {
        lock.lock(); defer { lock.unlock() }
        return verdict
    }

    /// 能不能去读一次旧凭据库：已知不可用 → false（不打 secd）；还不知道 → 先做一次免 secd 的预检。
    static var isUsable: Bool {
        switch current {
        case .usable: return true
        case .unusable: return false
        case .unknown: return preflight()
        }
    }

    static var unavailableStatus: OSStatus? {
        if case .unusable(let s) = current { return s }
        return nil
    }

    /// 预检做过几次（测试用：证明「判定之后不再重复预检」）
    static var preflightCount: Int {
        lock.lock(); defer { lock.unlock() }
        return probeCount
    }

    // MARK: 判定

    /// 免 secd 的预检：登录钥匙串文件不在就当「找不到钥匙串」。只判一次。
    @discardableResult
    static func preflight() -> Bool {
        if case .unusable = current { return false }
        guard loginKeychainProbe() else {
            markUnusable(errSecNoSuchKeychain,
                         reason: "本机没有登录钥匙串文件（HOME=\(keychainHome)）")
            return false
        }
        lock.lock(); probeCount += 1; lock.unlock()
        return true
    }

    /// 每次 SecItem 之后把状态码喂进来：成功 / 「没有这条」不动判定；能力类错误 → 进程内彻底停用。
    static func note(_ status: OSStatus, op: String) {
        if status == errSecSuccess || status == errSecItemNotFound || status == errSecDuplicateItem {
            lock.lock()
            if case .unknown = verdict { verdict = .usable }
            lock.unlock()
            return
        }
        if giveUpErrors.contains(status) {
            markUnusable(status, reason: "\(op) 被系统拒绝")
            return
        }
        // 其余：这一次没成而已，同一个 (op, 状态码) 只记一次，避免刷日志
        logOnce("\(op) 这次没成：\(status)（不当作旧凭据库不可用）", key: "fail#\(op)#\(status)")
    }

    /// 明确判成不可用：记一次日志，之后迁移直接跳过
    static func markUnusable(_ status: OSStatus, reason: String) {
        lock.lock()
        let already = verdict == .unusable(status)
        if !already { verdict = .unusable(status) }
        let first = logged.insert("unusable#\(status)").inserted
        lock.unlock()
        if first {
            logSink("[Familiar] 凭据：旧凭据库不可用（\(status)：\(reason)），本次启动跳过迁移、不重试；"
                    + "凭据只走文件，登录状态照旧跨启动保留。bundle=\(Bundle.main.bundleIdentifier ?? "（无）")")
        } else if !already {
            logSink("[Familiar] 凭据：旧凭据库仍不可用（\(status)：\(reason)），继续跳过")
        }
    }

    // MARK: 测试

    /// 回到初始状态（测试用）：判定、日志去重、预检次数全清
    static func reset() {
        lock.lock()
        verdict = .unknown
        logged.removeAll()
        probeCount = 0
        lock.unlock()
        loginKeychainProbe = defaultLoginKeychainProbe
        logSink = { NSLog("%@", $0) }
    }

    static func logOnce(_ message: String, key: String) {
        lock.lock()
        let first = logged.insert(key).inserted
        lock.unlock()
        if first { logSink("[Familiar] 凭据：" + message) }
    }

    // MARK: 默认预检

    /// Security 按**进程的 $HOME** 找登录钥匙串。Foundation 的 homeDirectoryForCurrentUser / NSHomeDirectory()
    /// 不认 $HOME（走 getpwuid，实测仍回真实家目录），所以这里读环境变量，与 SecretFile.home 同一套规则。
    static var keychainHome: String {
        if let h = SecretFile.homeOverride, !h.isEmpty { return h }
        return ProcessInfo.processInfo.environment["HOME"].flatMap { $0.isEmpty ? nil : $0 } ?? NSHomeDirectory()
    }

    static func defaultLoginKeychainProbe() -> Bool {
        let dir = URL(fileURLWithPath: keychainHome, isDirectory: true)
            .appendingPathComponent("Library/Keychains", isDirectory: true)
        return ["login.keychain-db", "login.keychain"]
            .contains { FileManager.default.fileExists(atPath: dir.appendingPathComponent($0).path) }
    }
}

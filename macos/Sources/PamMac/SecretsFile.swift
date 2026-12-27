// SecretsFile.swift
// 应用专属凭据文件：刷新令牌、设备凭据、服务器密码一律落在
//   ~/Library/Application Support/Familiar/secrets/        （目录 0700）
//     ├── session.json                                      （0600）refresh_token / device_secret
//     └── vault.json                                        （0600）服务器密码
//
// ── 为什么凭据不再进钥匙串（用户要求：这台机器上就不应该再出现任何钥匙串请求）──────────────
//   1. 开源用户在本机 ad-hoc 编译（没有 Provisioning Profile、没有团队标识）时，secd 对 delete / update
//      回 -34018（Client has neither com.apple.application-identifier nor keychain-access-groups entitlements）：
//      保存令牌、清理令牌都失败，错误又被吞成 nil，于是每次启动、每次存取都重新去问一遍 secd。
//   2. HOME 与登录钥匙串不一致（隔离副本、还没登录、钥匙串目录被删）时 secd 回 -25294，
//      每次启动都要打一趟 secd 才知道「找不到钥匙串」，用户看到的就是一屏「钥匙串」。
//   3. 正式包（Developer ID）每次 OTA 覆盖更新 CDHash 都变，老的 File Keychain 条目会再弹一次「始终允许」：
//      这条路无论怎么修，用户每次升级都要被问一次。
//   平移到应用专属文件后，上面三条一次都不发生：主路径不 import 任何 SecItem 调用，
//   旧钥匙串只在「凭据文件还不存在」的第一次启动被读一次（LegacyKeychain，由 KeychainGate 守门），读完写
//   migrated_from_keychain=1，此后永不读。登录状态照旧跨启动保留——这是本方案必须守住的底线，
//   任何「干脆不记住登录」的降级都是不可接受的（开源用户每次重启都会被踢出登录）。
//
// ── 安全边界（与 Core 的 relay.token / core.json 同级，不再引入新的信任主体）────────────────
//   * 目录 0700、文件 0600：写的时候先建 0600 临时文件再 rename 原子替换（避免半截文件 + umask 放宽权限），
//     读的时候顺手把被外部工具放宽过的权限收回 0600；
//   * 只在用户自己的 HOME 里（$HOME 为准，HOME 被隔离时整份数据目录跟着隔离，测试就是这么做的），
//     不进 iCloud、不上传 Core、不走中继、不写 shared/private 目录；
//   * 日志只写路径、布尔和摘要（前 4 位 + 长度），**任何日志都不出现令牌或密码明文**；
//   * 明文落盘的代价是「能读这个用户家目录的进程就能读它」，这与 Core 已经明文放着 relay.token / core.json
//     完全一致，是本机单用户模型的既定边界（不是新增的攻击面）；钥匙串那点额外保护换来的是一屏弹窗和
//     每次重启掉登录，权衡下来按用户要求走文件。
//
// ── P5（钥匙串迁移写空 session.json 永久丢令牌）的根本修法 ────────────────────────────────
//   旧标记只有一个值 1，而且是「成功失败都写」：钥匙串不可用（-34018 / -25294 / 用户拒绝）时，
//   一个**空**文件被打上 1，之后每次启动都读到「已迁过」→ 再也不去读旧凭据库 → 老令牌还在，
//   但用户永久掉登录（0.6.1 实机就是这个现象）。
//   现在的标记有两个值，语义分开：
//     markerLegacyOnce = 1  旧版写的「试过一次」，可能是在钥匙串不可用时写死的；
//     markerDecided    = 2  新规则唯一会写的值：**KeychainGate.isUsable == true 且拿到了明确答复**
//                           （每条读都是 .found 或 .notFound）。钥匙串不可用 / 报错 / 被拒时一个字节都不落盘，
//                           下次启动照旧再试一次，绝不会把空文件钉成「已迁移」。
//   自愈：磁盘上是旧版的 1 且 refresh_token 与 device_secret 皆空 → 钥匙串可用时补迁一次找回老令牌
//   （SecretSession.healLocked / SecretVault.healLocked），拿到明确答复才把标记升到 2。
import Darwin
import Foundation
import Security
import LocalAuthentication

// MARK: - 落盘层

/// `~/Library/Application Support/<PamSupportDir>/secrets/` 下的 JSON 文件：0700 / 0600、原子替换、读时收回权限。
/// 只负责字节，不认识任何业务字段（业务在 SecretSession / SecretVault）。
enum SecretFile {

    /// 测试注入：替换 HOME（真实运行取 $HOME，见 `home`）
    nonisolated(unsafe) static var homeOverride: String?
    /// 测试注入：替换数据目录名（真实运行取 Info.plist 的 PamSupportDir，默认 Familiar）
    nonisolated(unsafe) static var supportDirOverride: String?
    /// 日志出口：默认 NSLog（进统一日志），测试替换成收集器
    nonisolated(unsafe) static var logSink: (String) -> Void = { NSLog("%@", $0) }

    /// 进程的 HOME。Security 和文件路径都按**进程的 $HOME** 走；Foundation 的 homeDirectoryForCurrentUser
    /// 认的是 getpwuid（实测仍回真实家目录），拿它拼路径会让「隔离 HOME 的副本」写进真实家目录，所以这里读环境变量。
    static var home: String {
        if let h = homeOverride, !h.isEmpty { return h }
        return ProcessInfo.processInfo.environment["HOME"].flatMap { $0.isEmpty ? nil : $0 } ?? NSHomeDirectory()
    }

    static var supportDir: String {
        if let s = supportDirOverride, !s.isEmpty { return s }
        return AppVariant.current.supportDir
    }

    static var directory: URL {
        URL(fileURLWithPath: home, isDirectory: true)
            .appendingPathComponent("Library/Application Support", isDirectory: true)
            .appendingPathComponent(supportDir, isDirectory: true)
            .appendingPathComponent("secrets", isDirectory: true)
    }

    static func url(_ name: String) -> URL { directory.appendingPathComponent(name + ".json") }

    static func note(_ message: String) { logSink("[Familiar] 凭据：" + message) }

    /// 日志用的摘要：够对照「是不是同一条」，不够还原（绝不打印明文）
    static func digest(_ s: String) -> String {
        guard s.count >= 8 else { return "len=\(s.count)" }
        return "\(s.prefix(4))… len=\(s.count)"
    }

    /// 目录存在且是目录，并（重）设 0700
    @discardableResult
    static func ensureDirectory() -> Bool {
        let d = directory
        var isDir: ObjCBool = false
        if FileManager.default.fileExists(atPath: d.path, isDirectory: &isDir) {
            guard isDir.boolValue else {
                note("\(d.path) 占了 secrets 目录的位置但不是目录，凭据存不下")
                return false
            }
        } else {
            do {
                try FileManager.default.createDirectory(at: d, withIntermediateDirectories: true,
                                                        attributes: [.posixPermissions: 0o700])
            } catch {
                note("建不了凭据目录 \(d.path)：\(error.localizedDescription)")
                return false
            }
        }
        try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: d.path)
        return true
    }

    /// 读一份 JSON；文件不存在 → nil（调用方据此决定要不要迁移）。读到就顺手把权限收回 0600。
    static func read(_ name: String) -> [String: Any]? {
        let f = url(name)
        guard let data = try? Data(contentsOf: f) else { return nil }
        tighten(f)
        guard let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            note("\(f.path) 内容不是合法 JSON（长度 \(data.count)），按没有凭据处理")
            return nil
        }
        return obj
    }

    /// 原子写：先建 0600 的临时文件写满，再 rename 覆盖。返回是否写成功。
    @discardableResult
    static func write(_ name: String, _ obj: [String: Any]) -> Bool {
        guard ensureDirectory() else { return false }
        guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) else { return false }
        let f = url(name)
        let tmp = directory.appendingPathComponent(".\(name).\(getpid()).tmp")
        guard FileManager.default.createFile(atPath: tmp.path, contents: nil,
                                             attributes: [.posixPermissions: 0o600]) else {
            note("建不了临时文件 \(tmp.path)")
            return false
        }
        defer { try? FileManager.default.removeItem(at: tmp) }
        do {
            let h = try FileHandle(forWritingTo: tmp)
            try h.write(contentsOf: data)
            try? h.synchronize()
            try h.close()
        } catch {
            note("写临时文件 \(tmp.path) 失败：\(error.localizedDescription)")
            return false
        }
        tighten(tmp)
        guard rename(tmp.path, f.path) == 0 else {
            note("rename 到 \(f.path) 失败（errno \(errno)）")
            return false
        }
        tighten(f)
        return true
    }

    /// 删一份文件（登出清空 / 迁移后回滚）。文件本来不在也算成功。
    @discardableResult
    static func remove(_ name: String) -> Bool {
        let f = url(name)
        guard FileManager.default.fileExists(atPath: f.path) else { return true }
        do { try FileManager.default.removeItem(at: f) } catch {
            note("删不掉 \(f.path)：\(error.localizedDescription)")
            return false
        }
        return true
    }

    /// 权限收回 0600（0600 之外的一切都算被放宽过：别的工具、从备份恢复、手工 chmod）
    private static func tighten(_ f: URL) {
        let want = 0o600
        let attrs = try? FileManager.default.attributesOfItem(atPath: f.path)
        let now = (attrs?[.posixPermissions] as? NSNumber)?.intValue
        guard now != want else { return }
        try? FileManager.default.setAttributes([.posixPermissions: want], ofItemAtPath: f.path)
    }
}

// MARK: - 旧凭据库（登录钥匙串）的一次性读取

/// **整个 App 只剩这一处 SecItem\* 调用**，而且只在「凭据文件还不存在」的第一次启动被调一次
/// （KeychainGate 守门 + migrated 标记落盘），之后永不调用；失败也不重试、不弹错误给用户。
/// 默认实现在下面；单测把 `readOne` / `readAll` 换成计数器，一次 SecItem 都不打，就能断言主路径零调用。
enum LegacyKeychain {

    enum Read: Equatable {
        case found(String)
        case missing          // -25300 errSecItemNotFound：没有这条，正常语义
        case failed(OSStatus) // 其它：能力类错误已被 KeychainGate 记成「不可用」，后续调用直接返回 .missing
    }

    /// 读一个 service 下的全部条目，**并且说清这一次到底有没有结论**。
    ///
    /// 为什么要 decisive（P5）：`[:]` 既可能是「旧库里确实没有服务器密码」（明确答复，可以写
    /// migrated_from_keychain:2），也可能是「这次读失败了」（-25293 鉴权失败 / 用户拒绝 / secd 不可用）。
    /// 两者混为一谈，就会在失败时写出一个带标记的空 vault.json —— 和 session.json 那个 P5 是同一个病。
    /// 读一条（service 下的第一条明文）。测试可替换。
    nonisolated(unsafe) static var readOne: (String) -> Read = defaultReadOne
    /// 读一个 service 下全部条目（account → 明文）+ 是否拿到明确答复，服务器密码迁移用。测试可替换。
    nonisolated(unsafe) static var readAll: (String) -> (items: [String: String], decisive: Bool) = defaultReadAll

    static func reset() {
        readOne = defaultReadOne
        readAll = defaultReadAll
    }

    static func defaultReadOne(_ service: String) -> Read {
        let context = LAContext()
        context.interactionNotAllowed = true  // 冷启动迁移不等待用户授权框
        let q: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
            kSecUseAuthenticationContext as String: context,
        ]
        var out: AnyObject?
        let s = SecItemCopyMatching(q as CFDictionary, &out)
        KeychainGate.note(s, op: "迁移读旧凭据")
        if s == errSecItemNotFound { return .missing }
        guard s == errSecSuccess else { return .failed(s) }
        guard let d = out as? Data, let v = String(data: d, encoding: .utf8), !v.isEmpty else { return .missing }
        return .found(v)
    }

    static func defaultReadAll(_ service: String) -> (items: [String: String], decisive: Bool) {
        let q: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecReturnAttributes as String: true,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitAll,
        ]
        var out: AnyObject?
        let s = SecItemCopyMatching(q as CFDictionary, &out)
        KeychainGate.note(s, op: "迁移读服务器密码")
        if s == errSecItemNotFound { return ([:], true) }   // 明确答复：旧库里没有服务器密码
        guard s == errSecSuccess, let rows = out as? [[String: Any]] else {
            // 能力类错误：KeychainGate 已经判成不可用了；其余（-25293 鉴权失败 / 用户拒绝等）这一轮也没结论
            // —— 都不许当成「旧库里没有」，否则就会写出一个带标记的空 vault.json
            return ([:], false)
        }
        var m: [String: String] = [:]
        for r in rows {
            guard let acct = r[kSecAttrAccount as String] as? String,
                  let d = r[kSecValueData as String] as? Data,
                  let v = String(data: d, encoding: .utf8), !v.isEmpty else { continue }
            m[acct] = v
        }
        return (m, true)
    }
}

// MARK: - 会话凭据（refresh_token / device_secret）

/// `secrets/session.json`：刷新令牌与设备凭据。主路径只读文件；
/// 文件不存在时**最多迁移一次**旧凭据库，并把 `migrated_from_keychain=1` 写进文件（成功失败都写，之后永不读）。
enum SecretSession {

    static let fileName = "session"
    static let markerKey = "migrated_from_keychain"
    /// 旧版（0.6.1 及更早）写的「试过一次」：**钥匙串不可用时也照写**，正是 P5 的根因
    static let markerLegacyOnce = 1
    /// 新规则唯一会写的值：钥匙串可用 + 拿到明确答复（.found / .notFound）才算迁过
    static let markerDecided = 2

    struct Snapshot: Equatable {
        var refresh: String?
        var secret: String?
        /// 磁盘上 migrated_from_keychain 的值（0 = 文件里没有这个键）
        var marker: Int
        var isEmpty: Bool { refresh == nil && secret == nil }
        /// 迁过了：别再回头读旧凭据库
        var migrated: Bool { marker >= markerDecided }
        /// 旧版写下的空文件（marker 1 + 两令牌皆空）：钥匙串可用时要补迁一次，把老令牌找回来
        var needsHeal: Bool { marker == markerLegacyOnce && isEmpty }
    }

    private static let lock = NSLock()
    /// 进程内只迁移一次（跨进程由文件里的 marker 保证）：迁移可能撞上系统授权框，绝不能变成每次读都问一遍
    nonisolated(unsafe) private static var migrated: Snapshot?
    /// 自愈补迁在本进程试过没有（同上：一次，不重复问钥匙串）
    nonisolated(unsafe) private static var healed = false

    // MARK: 读

    /// 有文件 → 直接读文件，零 SecItem；文件不存在 → 迁移一次（KeychainGate 判不可用就静默跳过）。
    /// 备注：这个函数可能在主线程被首启判断调用（FirstRun.hasSavedToken），所以不弹任何用户可见错误。
    static func load(bundleID: String) -> Snapshot {
        lock.lock(); defer { lock.unlock() }
        if let obj = SecretFile.read(fileName) {
            let disk = snapshot(obj)
            // P5 自愈：旧版把空文件标成「已迁移」了，老令牌还在旧凭据库里 —— 补迁一次
            guard disk.needsHeal else { return disk }
            return healLocked(disk, bundleID: bundleID)
        }
        return migrateLocked(bundleID: bundleID)
    }

    /// 运行中的壳只使用当前文件。文件被移除时，旧系统凭据不能复活上一次登录。
    static func current() -> Snapshot {
        lock.lock(); defer { lock.unlock() }
        return currentLocked(bundleID: "")
    }

    /// 只问「存过刷新令牌没有」（首启判断 / 刷新令牌路径用）。没有文件时走那一次迁移。
    static func hasToken(bundleID: String) -> Bool { load(bundleID: bundleID).refresh != nil }

    /// 有刷新令牌或设备凭据任一 = 有可恢复凭据（启动判定用）：缺刷新令牌时设备凭据还能走契约 2 换新令牌，
    /// 绝不能把这类状态当无凭据残骸清掉或踢回首次态。
    static func hasCredential(bundleID: String) -> Bool {
        let s = load(bundleID: bundleID)
        return s.refresh != nil || s.secret != nil
    }

    // MARK: 写

    /// 壳绑定与令牌共享同一把锁、同一次 rename。换主机 / 重置时旧设备凭据不得沿用。
    static func commitBinding(_ data: Data, refresh: String?, secret: String?, replace: Bool) -> Bool {
        guard let binding = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return false }
        lock.lock(); defer { lock.unlock() }
        var s = replace ? Snapshot(refresh: nil, secret: nil, marker: markerDecided) : currentLocked(bundleID: "")
        if let refresh { s.refresh = refresh.isEmpty ? nil : refresh }
        if let secret { s.secret = secret.isEmpty ? nil : secret }
        return saveLocked(s, binding: binding)
    }

    /// 写刷新令牌（nil = 清掉）。**写路径不迁移**：迁移只发生在「文件还不存在」的读上。
    @discardableResult
    static func setToken(_ token: String?, bundleID: String) -> Bool {
        lock.lock(); defer { lock.unlock() }
        var s = currentLocked(bundleID: bundleID)
        s.refresh = token.flatMap { $0.isEmpty ? nil : $0 }
        return saveLocked(s)
    }

    @discardableResult
    static func setSecret(_ secret: String?, bundleID: String) -> Bool {
        lock.lock(); defer { lock.unlock() }
        var s = currentLocked(bundleID: bundleID)
        s.secret = secret.flatMap { $0.isEmpty ? nil : $0 }
        return saveLocked(s)
    }

    /// 登出 / 换核：文件里的会话凭据一起清（刷新令牌 + 设备凭据），migrated 标记留着——
    /// 清空之后绝不能因为「文件里没有凭据了」又回头去读一次旧凭据库。
    @discardableResult
    static func clearSession(bundleID: String) -> Bool {
        lock.lock(); defer { lock.unlock() }
        // 目标文件本来不存在时不要凭空写一个 40 字节的空 session.json（会盖掉/伪造「已迁移」状态）
        guard let obj = SecretFile.read(fileName) else { return true }
        var s = snapshot(obj)
        s.refresh = nil
        s.secret = nil
        return saveLocked(s)
    }

    /// 只清刷新令牌（令牌被 Core 判作废：设备凭据还留着，契约 2 的 hello 回退还要用它）
    @discardableResult
    static func clearToken(bundleID: String) -> Bool {
        lock.lock(); defer { lock.unlock() }
        var s = currentLocked(bundleID: bundleID)
        s.refresh = nil
        return saveLocked(s)
    }

    /// 启动期清理已有凭据文件里的无凭据残骸：
    /// **不新建文件、不改 migrated_from_keychain 标记**——旧钥匙串这次读不出明确答复（P5）时不能被封成「已迁移」，
    /// 下次启动还要能按原规则补迁找回老用户令牌。没有文件时什么都不做。
    /// 有效的 device_secret（非空）是可恢复凭据（契约 2 的 4401 回退），不是残骸，绝不清掉。
    @discardableResult
    static func clearDangling(bundleID: String) -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard var obj = SecretFile.read(fileName) else { return true }
        var changed = false
        if obj["refresh_token"] != nil {
            obj.removeValue(forKey: "refresh_token")
            changed = true
        }
        if let secret = obj["device_secret"] as? String {
            if secret.isEmpty {
                obj.removeValue(forKey: "device_secret")
                changed = true
            }
        } else if obj["device_secret"] != nil {
            obj.removeValue(forKey: "device_secret")
            changed = true
        }
        guard changed else { return true }
        // 标记保持磁盘原值：0/1 仍留给 P5 自愈，2 已决定就是 2
        guard SecretFile.write(fileName, obj) else { return false }
        migrated = snapshot(obj)
        return true
    }

    // MARK: 内部

    /// 当前内容；文件不存在时**不**迁移（写路径只维护已有状态）
    private static func currentLocked(bundleID: String) -> Snapshot {
        if let obj = SecretFile.read(fileName) { return snapshot(obj) }
        return Snapshot(refresh: nil, secret: nil, marker: markerDecided)
    }

    /// 迁移一次。锁内调用。**只有拿到明确答复才落盘标记**（P5）。
    private static func migrateLocked(bundleID: String) -> Snapshot {
        if let m = migrated { return m }
        let legacy = readLegacyLocked(bundleID: bundleID)
        let s = Snapshot(refresh: legacy.refresh, secret: legacy.secret, marker: legacy.decisive ? markerDecided : 0)
        migrated = s  // 本进程只试这一次（钥匙串读取可能弹授权框）；跨进程由文件里的标记保证
        guard legacy.decisive else {
            // P5：钥匙串不可用 / 报错 / 被拒 → **一个字节都不落盘**。以前这里写的是 migrated_from_keychain:1
            // 的空文件，于是下次启动读到「已迁过」、再不去读旧凭据库，老令牌永久留在钥匙串里、用户永久掉登录。
            // 现在保持「没有文件」= 下次启动照旧会再试一次；本次按未登录处理（登录后会写真正的令牌 + 标记 2）。
            SecretFile.note("旧凭据库这次没有给出明确答复（\(KeychainGate.unavailableStatus.map(String.init) ?? "读失败")）："
                + "不写已迁移标记（下次启动照旧再试），本次按未登录处理；登录后写 \(SecretFile.url(fileName).path)")
            return s
        }
        _ = saveLocked(s)
        SecretFile.note(s.isEmpty
            ? "旧凭据库没有可迁移的条目（明确答复：查过了），标记 \(markerDecided) 已落盘，之后不再读旧凭据库"
            : "旧凭据库已迁移到 \(SecretFile.url(fileName).path)（refresh \(s.refresh == nil ? "无" : "有")，"
              + "device_secret \(s.secret == nil ? "无" : "有")）")
        return s
    }

    /// P5 自愈：磁盘上是旧版的 `migrated_from_keychain: 1` 且 refresh_token / device_secret 都是空的。
    /// 那是 0.6.1 在钥匙串不可用时写死的空标记（老令牌还在旧凭据库里）。钥匙串可用就补迁一次：
    /// 拿到明确答复 → 找回令牌并把标记升到 2（旧库里确实没有也升到 2：查过了，此后不必再问）。
    private static func healLocked(_ disk: Snapshot, bundleID: String) -> Snapshot {
        if healed { return disk }
        healed = true
        let legacy = readLegacyLocked(bundleID: bundleID)
        guard legacy.decisive else {
            // 钥匙串还是不可用：文件原样不动（绝不写死空标记），下次启动再补迁
            SecretFile.note("凭据文件是旧版写空的（\(markerKey): \(markerLegacyOnce)），旧凭据库这次仍没有明确答复"
                + "（\(KeychainGate.unavailableStatus.map(String.init) ?? "读失败")）：文件不动，下次启动再补迁")
            return disk
        }
        let fixed = Snapshot(refresh: legacy.refresh, secret: legacy.secret, marker: markerDecided)
        if saveLocked(fixed) {
            SecretFile.note(fixed.isEmpty
                ? "旧版把空文件标成了已迁移：这次查过旧凭据库确实没有可迁的条目，标记升到 \(markerDecided)（之后不再读）"
                : "旧版写空的凭据文件已补迁回来（refresh \(fixed.refresh == nil ? "无" : "有")，"
                  + "device_secret \(fixed.secret == nil ? "无" : "有")）")
        } else {
            SecretFile.note("补迁读到了结果但写不进 \(SecretFile.url(fileName).path)：下次启动再试")
        }
        return fixed
    }

    /// 读一次旧凭据库（刷新令牌 + 设备凭据两条）。decisive = 两条都拿到了明确答复（.found / .notFound）。
    /// 守门：能力类错误（-34018 无团队签名 / -25308 非交互 / -128 用户取消 / -25291 / -25294）判不可用，
    /// 一次都不试；登录钥匙串文件不在时连这一趟 secd 都不打（KeychainGate 的免 secd 预检）。
    private static func readLegacyLocked(bundleID: String) -> (refresh: String?, secret: String?, decisive: Bool) {
        guard KeychainGate.isUsable else { return (nil, nil, false) }
        let service = FirstRun.keychainService(bundleID: bundleID)
        var refresh: String?
        var secret: String?
        switch LegacyKeychain.readOne(service) {
        case .found(let t): refresh = t
        case .missing: break                       // 明确答复：「没登录过」
        case .failed: return (nil, nil, false)     // 报错 / 被拒：这一轮没有结论
        }
        // 第一条读把闸门判成不可用了（能力类错误）：设备凭据那条不问，也不算明确答复
        guard KeychainGate.isUsable else { return (refresh, nil, false) }
        switch LegacyKeychain.readOne(service + ".device_secret") {
        case .found(let t): secret = t
        case .missing: break
        case .failed: return (refresh, secret, false)
        }
        return (refresh, secret, true)
    }

    private static func snapshot(_ obj: [String: Any]) -> Snapshot {
        Snapshot(refresh: (obj["refresh_token"] as? String).flatMap { $0.isEmpty ? nil : $0 },
                 secret: (obj["device_secret"] as? String).flatMap { $0.isEmpty ? nil : $0 },
                 marker: (obj[markerKey] as? NSNumber)?.intValue ?? 0)
    }

    @discardableResult
    private static func saveLocked(_ s: Snapshot, binding: [String: Any]? = nil) -> Bool {
        // 走到写盘这一步的凭据都是「有结论」的（用户登录写令牌 / 迁移拿到明确答复 / 登出清空），
        // 所以标记只写新值 2；旧值 1 只可能来自 0.6.1 留下的文件（由 healLocked 升级）。
        var obj: [String: Any] = ["version": 1, markerKey: markerDecided]
        if let profile = binding ?? (SecretFile.read(fileName)?["binding"] as? [String: Any]) {
            obj["version"] = 2
            obj["binding"] = profile
        }
        if let r = s.refresh { obj["refresh_token"] = r }
        if let d = s.secret { obj["device_secret"] = d }
        guard SecretFile.write(fileName, obj) else { return false }
        migrated = Snapshot(refresh: s.refresh, secret: s.secret, marker: markerDecided)
        return true
    }

    // MARK: 测试

    /// 清掉进程内的迁移记忆 + 迁移读取器（不影响磁盘上的文件）
    static func resetForTests() {
        lock.lock(); migrated = nil; healed = false; lock.unlock()
        LegacyKeychain.reset()
        KeychainGate.reset()
    }
}

// MARK: - 服务器密码（凭据库）

/// `secrets/vault.json`：`{"items": {"<host:port:user>": "<password>"}}`。
/// 和会话凭据同一套落盘规则（0700 / 0600 / 原子写），同样只在文件不存在时迁移一次旧凭据库。
/// 私钥仍然只存路径，不读内容。
enum SecretVault {

    static let fileName = "vault"
    static let markerKey = "migrated_from_keychain"

    private static let lock = NSLock()
    nonisolated(unsafe) private static var migrated: [String: String]?
    nonisolated(unsafe) private static var healed = false

    /// account 前缀：旧凭据库里每条服务器密码的 account 是 `vault.<id>`
    static let accountPrefix = "vault."

    /// 全部密码（id → 明文）。文件不存在 → 迁移一次。
    static func items(service: String) -> [String: String] {
        lock.lock(); defer { lock.unlock() }
        if let obj = SecretFile.read(fileName) {
            let m = parseItems(obj)
            // 和 session.json 同一个 P5 自愈：旧版在钥匙串不可用时写下的空 vault.json（标记 1 + 没有条目）
            if m.isEmpty, (obj[markerKey] as? NSNumber)?.intValue == SecretSession.markerLegacyOnce {
                return healLocked(service: service)
            }
            return m
        }
        return migrateLocked(service: service)
    }

    /// 写一条（secret 为 nil = 删这条）
    @discardableResult
    static func set(service: String, id: String, secret: String?) -> Bool {
        lock.lock(); defer { lock.unlock() }
        var m = itemsLocked(service: service)
        if let secret, !secret.isEmpty { m[id] = secret } else { m.removeValue(forKey: id) }
        return saveLocked(m)
    }

    @discardableResult
    static func remove(service: String, id: String) -> Bool { set(service: service, id: id, secret: nil) }

    private static func itemsLocked(service: String) -> [String: String] {
        if let obj = SecretFile.read(fileName) {
            return parseItems(obj)
        }
        return migrateLocked(service: service)
    }

    private static func parseItems(_ obj: [String: Any]) -> [String: String] {
        if let m = obj["items"] as? [String: String] { return m }
        if let m = obj["items"] as? [String: Any] { return m.compactMapValues { $0 as? String } }
        return [:]
    }

    /// 旧版写空的 vault.json 补迁一次（同 SecretSession.healLocked 的规则：没有明确答复就不动文件）
    private static func healLocked(service: String) -> [String: String] {
        if healed { return [:] }
        healed = true
        let read = KeychainGate.isUsable ? LegacyKeychain.readAll(service) : (items: [:], decisive: false)
        var m: [String: String] = [:]
        for (account, value) in read.items where account.hasPrefix(accountPrefix) {
            m[String(account.dropFirst(accountPrefix.count))] = value
        }
        guard read.decisive else {
            SecretFile.note("服务器密码文件是旧版写空的（\(markerKey): \(SecretSession.markerLegacyOnce)），旧凭据库这次没有明确答复：文件不动，下次启动再补迁")
            return [:]
        }
        _ = saveLocked(m)
        if !m.isEmpty { SecretFile.note("旧版写空的 \(SecretFile.url(fileName).path) 已补迁回 \(m.count) 条服务器密码") }
        return m
    }

    /// 迁移一次旧凭据库。**只有拿到明确答复才落盘标记**（与 session.json 同一个 P5 修法）。
    private static func migrateLocked(service: String) -> [String: String] {
        if let m = migrated { return m }
        let read = KeychainGate.isUsable ? LegacyKeychain.readAll(service) : (items: [:], decisive: false)
        var m: [String: String] = [:]
        for (account, value) in read.items where account.hasPrefix(accountPrefix) {
            m[String(account.dropFirst(accountPrefix.count))] = value
        }
        migrated = m
        guard read.decisive else {
            // 没有明确答复：不写文件（写了就是「带标记的空 vault」，服务器密码同样永久丢）
            SecretFile.note("旧凭据库这次没有给出明确答复（\(KeychainGate.unavailableStatus.map(String.init) ?? "读失败")）："
                + "不写服务器密码文件、不写已迁移标记，下次启动再试")
            return m
        }
        _ = saveLocked(m)
        if !m.isEmpty { SecretFile.note("旧凭据库里的 \(m.count) 条服务器密码已迁移到 \(SecretFile.url(fileName).path)") }
        return m
    }

    @discardableResult
    private static func saveLocked(_ m: [String: String]) -> Bool {
        let obj: [String: Any] = ["version": 1, markerKey: SecretSession.markerDecided, "items": m]
        guard SecretFile.write(fileName, obj) else { return false }
        migrated = m
        return true
    }

    static func resetForTests() {
        lock.lock(); migrated = nil; healed = false; lock.unlock()
    }
}

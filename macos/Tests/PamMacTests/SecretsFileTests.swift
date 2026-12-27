import Foundation
import Security
import XCTest
@testable import PamMac

/// 凭据持久化主路径（SecretsFile.swift：SecretFile / SecretSession / SecretVault + 「最多迁移一次」）的用例。
///
/// 全部在临时 HOME 里跑：不碰真实 `~/Library/Application Support/Familiar`，更不碰真实钥匙串；
/// 迁移的读取点（LegacyKeychain.readOne / readAll）全部换成计数器，真的 SecItem 一次都不打，
/// 于是「零调用」是被 assert 出来的，不是「看着像没调」。
final class SecretsFileTests: XCTestCase {

    var home = ""
    var logs: [String] = []
    var legacyReads = 0        // 迁移读了几条（= 打了几个 SecItem）
    let testBundle = "dev.yoli.pam.secrets.unittest"

    override func setUp() {
        home = NSTemporaryDirectory() + "pam-secrets-test-" + UUID().uuidString
        SecretFile.homeOverride = home
        SecretFile.supportDirOverride = "FamiliarTest"
        logs = []
        SecretFile.logSink = { [weak self] in self?.logs.append($0) }
        SecretSession.resetForTests()
        SecretVault.resetForTests()
        KeychainGate.logSink = { [weak self] in self?.logs.append($0) }
        KeychainGate.loginKeychainProbe = { true }   // 旧凭据库「文件在」：迁移会被尝试，是否真读由桩决定
        legacyReads = 0
        LegacyKeychain.readOne = { [weak self] _ in self?.legacyReads += 1; return .missing }
        LegacyKeychain.readAll = { [weak self] _ in self?.legacyReads += 1; return ([:], true) }
    }

    override func tearDown() {
        try? FileManager.default.removeItem(atPath: home)
        SecretFile.homeOverride = nil
        SecretFile.supportDirOverride = nil
        SecretFile.logSink = { NSLog("%@", $0) }
        SecretSession.resetForTests()
        SecretVault.resetForTests()
        KeychainGate.logSink = { NSLog("%@", $0) }
    }

    // MARK: 1. 有文件 → 直接读文件，零 SecItem

    func testFileIsMainPathWithZeroSecItem() {
        XCTAssertTrue(SecretSession.setToken("rt-file", bundleID: testBundle), "写令牌不该失败")
        XCTAssertEqual(legacyReads, 0, "写路径不迁移")
        let s = SecretSession.load(bundleID: testBundle)
        XCTAssertEqual(s.refresh, "rt-file")
        XCTAssertEqual(legacyReads, 0, "有文件时必须零 SecItem")
        _ = SecretSession.load(bundleID: testBundle)
        _ = SecretSession.load(bundleID: testBundle)
        XCTAssertTrue(SecretSession.hasToken(bundleID: testBundle))
        XCTAssertEqual(legacyReads, 0, "反复读还是零 SecItem")
        XCTAssertTrue(logs.isEmpty, "正常读文件不该打任何日志：\(logs)")
    }

    // MARK: 2. 无文件 + 旧库可用 → 迁移一次 → 之后零 SecItem（跨重启也是）

    func testMigrationRunsOnceThenNeverAgain() {
        LegacyKeychain.readOne = { [weak self] service in
            self?.legacyReads += 1
            return service.hasSuffix(".device_secret") ? .found("pds-migrated") : .found("rt-migrated")
        }
        let first = SecretSession.load(bundleID: testBundle)
        XCTAssertEqual(first.refresh, "rt-migrated")
        XCTAssertEqual(first.secret, "pds-migrated")
        XCTAssertEqual(legacyReads, 2, "刷新令牌 + 设备凭据各读一次，正好 2 次")
        XCTAssertTrue(first.migrated)

        // 同进程再读：直接读文件
        XCTAssertEqual(SecretSession.load(bundleID: testBundle).refresh, "rt-migrated")
        XCTAssertEqual(legacyReads, 2, "迁移过一次之后同进程零 SecItem")

        // 标记落盘了：P5 之后只写 2（= 钥匙串可用且拿到了明确答复）
        XCTAssertEqual((SecretFile.read("session")?["migrated_from_keychain"] as? NSNumber)?.intValue,
                       SecretSession.markerDecided)

        // 模拟下一次启动：进程内记忆清空，只剩磁盘
        SecretSession.resetForTests()
        KeychainGate.loginKeychainProbe = { true }
        LegacyKeychain.readOne = { [weak self] _ in self?.legacyReads += 1; return .found("rt-should-never-be-read") }
        XCTAssertEqual(SecretSession.load(bundleID: testBundle).refresh, "rt-migrated", "重启后读文件，登录不丢")
        XCTAssertEqual(legacyReads, 2, "重启后仍然零 SecItem（migrated 标记在文件里）")
    }

    // MARK: 3. 无文件 + 旧库不可用（-34018）→ 静默跳过、不报错、不重试

    func testUnusableLegacyStoreSkipsSilently() {
        KeychainGate.note(errSecMissingEntitlement, op: "能力判定")  // 判定发生在读之前
        legacyReads = 0
        let s = SecretSession.load(bundleID: testBundle)
        XCTAssertNil(s.refresh, "读不到就是「未登录」，不是错误")
        XCTAssertNil(s.secret)
        XCTAssertEqual(legacyReads, 0, "-34018 时一次都不读旧库")
        XCTAssertEqual(KeychainGate.unavailableStatus, errSecMissingEntitlement)

        _ = SecretSession.load(bundleID: testBundle)
        _ = SecretSession.hasToken(bundleID: testBundle)
        XCTAssertEqual(legacyReads, 0, "不重试")
        XCTAssertEqual(logs.filter { $0.contains("不写已迁移标记") }.count, 1, "只解释一条：\(logs)")
        // P5 的核心断言：钥匙串不可用时**一个字节都不落盘**（以前这里写的是 marker=1 的空文件，
        // 于是下次启动读到「已迁过」、再也不去读旧凭据库 = 老令牌永久丢、用户永久登出）
        XCTAssertNil(SecretFile.read("session"), "钥匙串不可用时不写文件，不写死空标记")
        XCTAssertFalse(FileManager.default.fileExists(atPath: SecretFile.url("session").path), "磁盘上不能有这个文件")
        // 没有任何凭据明文进日志
        XCTAssertFalse(logs.contains { $0.contains("rt-") || $0.contains("pds-") }, "日志里不许有凭据：\(logs)")
    }

    /// 迁移途中撞上 -34018（旧条目存在但本进程没团队签名）：停手，不接着读第二条
    func testCapabilityErrorDuringMigrationStopsImmediately() {
        LegacyKeychain.readOne = { [weak self] _ in
            self?.legacyReads += 1
            KeychainGate.note(errSecMissingEntitlement, op: "迁移读旧凭据")  // 真实 defaultReadOne 就是这么接线的
            return .failed(errSecMissingEntitlement)
        }
        let s = SecretSession.load(bundleID: testBundle)
        XCTAssertNil(s.refresh)
        XCTAssertEqual(legacyReads, 1, "撞上 -34018 之后不再试第二条（设备凭据不读了）")
        XCTAssertEqual(KeychainGate.unavailableStatus, errSecMissingEntitlement)
        XCTAssertNil(SecretFile.read("session"), "报错时不落盘标记")
    }

    /// -25300（旧库里没有这条）是正常语义：不判不可用、不打日志
    func testItemNotFoundIsNormalAndStillMigratesOthers() {
        LegacyKeychain.readOne = { [weak self] service in
            self?.legacyReads += 1
            return service.hasSuffix(".device_secret") ? .missing : .found("rt-x")
        }
        let s = SecretSession.load(bundleID: testBundle)
        XCTAssertEqual(s.refresh, "rt-x")
        XCTAssertNil(s.secret)
        XCTAssertTrue(KeychainGate.isUsable, "没有条目不等于旧库不可用")
        XCTAssertEqual(legacyReads, 2, "两条都问过（一条有、一条没有）")
    }

    // MARK: 4. 登出清空文件项

    func testClearSessionEmptiesFileItems() {
        XCTAssertTrue(SecretSession.setToken("rt-1", bundleID: testBundle))
        XCTAssertTrue(SecretSession.setSecret("pds-1", bundleID: testBundle))
        XCTAssertEqual(legacyReads, 0)
        XCTAssertTrue(SecretSession.clearSession(bundleID: testBundle))
        let s = SecretSession.load(bundleID: testBundle)
        XCTAssertNil(s.refresh, "登出后文件里没有刷新令牌")
        XCTAssertNil(s.secret, "登出后文件里没有设备凭据")
        XCTAssertTrue(s.migrated, "清空后仍带 migrated 标记")
        let raw = (try? String(contentsOf: SecretFile.url("session"), encoding: .utf8)) ?? ""
        XCTAssertFalse(raw.contains("rt-1"), "文件里不该再有旧令牌")
        XCTAssertFalse(raw.contains("pds-1"), "文件里不该再有设备凭据")
        XCTAssertEqual(legacyReads, 0, "清空之后再读也不碰旧库")
    }

    /// 令牌作废只清令牌，设备凭据留着（契约 2 的 hello 回退还要用）
    func testClearTokenKeepsDeviceSecret() {
        XCTAssertTrue(SecretSession.setToken("rt-2", bundleID: testBundle))
        XCTAssertTrue(SecretSession.setSecret("pds-2", bundleID: testBundle))
        XCTAssertTrue(SecretSession.clearToken(bundleID: testBundle))
        let s = SecretSession.load(bundleID: testBundle)
        XCTAssertNil(s.refresh)
        XCTAssertEqual(s.secret, "pds-2")
    }

    // MARK: 安全边界：0700 / 0600，被放宽的权限读到就收回

    func testDirectoryAndFilePermissions() {
        XCTAssertTrue(SecretSession.setToken("rt-perm", bundleID: testBundle))
        XCTAssertEqual(mode(SecretFile.directory.path), 0o700, "secrets 目录必须 0700")
        XCTAssertEqual(mode(SecretFile.url("session").path), 0o600, "session.json 必须 0600")
    }

    func testLoosePermissionIsTightenedOnRead() {
        XCTAssertTrue(SecretSession.setToken("rt-perm", bundleID: testBundle))
        let f = SecretFile.url("session")
        try? FileManager.default.setAttributes([.posixPermissions: 0o644], ofItemAtPath: f.path)
        XCTAssertEqual(mode(f.path), 0o644, "先弄成 0644")
        _ = SecretSession.load(bundleID: testBundle)
        XCTAssertEqual(mode(f.path), 0o600, "读到就收回 0600")
    }

    // MARK: 服务器密码（SecretVault）同一套规则

    func testVaultMigratesOnceAndStaysOnFile() {
        LegacyKeychain.readAll = { [weak self] _ in
            self?.legacyReads += 1
            return (["vault.h:22:u": "pw-from-keychain", "unrelated": "nope"], true)
        }
        let items = SecretVault.items(service: "dev.yoli.pam.vault")
        XCTAssertEqual(items, ["h:22:u": "pw-from-keychain"], "只迁 vault.<id> 条目，account 前缀去掉")
        XCTAssertEqual(legacyReads, 1)
        XCTAssertEqual(mode(SecretFile.url("vault").path), 0o600)
        XCTAssertEqual(SecretVault.items(service: "dev.yoli.pam.vault"), ["h:22:u": "pw-from-keychain"])
        XCTAssertEqual(legacyReads, 1, "迁移过一次之后零 SecItem")
        SecretVault.resetForTests()  // 模拟重启
        XCTAssertEqual(SecretVault.items(service: "dev.yoli.pam.vault"), ["h:22:u": "pw-from-keychain"])
        XCTAssertEqual(legacyReads, 1, "重启后还是零 SecItem")
    }

    func testVaultDeleteRemovesItem() {
        XCTAssertTrue(SecretVault.set(service: "dev.yoli.pam.vault", id: "a:22:b", secret: "pw"))
        XCTAssertEqual(SecretVault.items(service: "dev.yoli.pam.vault")["a:22:b"], "pw")
        XCTAssertTrue(SecretVault.remove(service: "dev.yoli.pam.vault", id: "a:22:b"))
        XCTAssertNil(SecretVault.items(service: "dev.yoli.pam.vault")["a:22:b"])
    }

    // MARK: 5. P5：钥匙串不可用时写死的空标记 = 永久登出（这一组就是那个 bug 的回归用例）

    /// 钥匙串不可用时不落盘 → **下一次启动照旧会再迁一次**，老令牌能找回来
    func testUnusableStoreLeavesNothingBehindSoNextLaunchRetries() {
        KeychainGate.note(errSecNoSuchKeychain, op: "预检")
        _ = SecretSession.load(bundleID: testBundle)
        XCTAssertEqual(legacyReads, 0)
        XCTAssertFalse(FileManager.default.fileExists(atPath: SecretFile.url("session").path), "第一次启动不写文件")

        // 模拟「钥匙串又能用了」的下一次启动：进程内记忆清空，旧库里确实有老令牌
        SecretSession.resetForTests()
        KeychainGate.loginKeychainProbe = { true }
        LegacyKeychain.readOne = { [weak self] service in
            self?.legacyReads += 1
            return service.hasSuffix(".device_secret") ? .found("pds-old") : .found("rt-old")
        }
        let s = SecretSession.load(bundleID: testBundle)
        XCTAssertEqual(s.refresh, "rt-old", "老令牌找回来了：登录不再丢")
        XCTAssertEqual(s.secret, "pds-old")
        XCTAssertEqual(legacyReads, 2, "第二次启动补迁了两条")
        XCTAssertEqual((SecretFile.read("session")?["migrated_from_keychain"] as? NSNumber)?.intValue,
                       SecretSession.markerDecided)
    }

    /// 旧版（0.6.1）在钥匙串不可用时写下的空文件：钥匙串可用时补迁一次，把老令牌找回来
    func testEmptyLegacyV1FileIsHealedWhenKeychainUsable() {
        XCTAssertTrue(SecretFile.write("session", ["version": 1, SecretSession.markerKey: SecretSession.markerLegacyOnce]),
                      "造一个旧版写死的空文件")
        LegacyKeychain.readOne = { [weak self] service in
            self?.legacyReads += 1
            return service.hasSuffix(".device_secret") ? .found("pds-healed") : .found("rt-healed")
        }
        let s = SecretSession.load(bundleID: testBundle)
        XCTAssertEqual(s.refresh, "rt-healed", "P5 自愈：补迁把老令牌读回来了")
        XCTAssertEqual(s.secret, "pds-healed")
        XCTAssertTrue(s.migrated)
        XCTAssertEqual((SecretFile.read("session")?["migrated_from_keychain"] as? NSNumber)?.intValue,
                       SecretSession.markerDecided, "标记升到 2：以后不再读旧库")
        XCTAssertEqual(legacyReads, 2)
        // 同进程再读：不重复问钥匙串
        _ = SecretSession.load(bundleID: testBundle)
        XCTAssertEqual(legacyReads, 2, "补迁一次就够")
    }

    /// 旧库这次仍然不可用：空文件原样不动（还是 1），不写死标记，下次启动继续补
    func testEmptyLegacyV1FileStaysUntouchedWhenKeychainUnusable() {
        XCTAssertTrue(SecretFile.write("session", ["version": 1, SecretSession.markerKey: SecretSession.markerLegacyOnce]))
        KeychainGate.note(errSecMissingEntitlement, op: "预检")
        let s = SecretSession.load(bundleID: testBundle)
        XCTAssertNil(s.refresh)
        XCTAssertEqual(legacyReads, 0, "钥匙串不可用：一次都不读")
        XCTAssertEqual((SecretFile.read("session")?["migrated_from_keychain"] as? NSNumber)?.intValue,
                       SecretSession.markerLegacyOnce, "文件原样（还是旧标记 1），没有被改成 2")
    }

    /// 补迁查过、确实没有（明确答复 .notFound）：升到 2，之后不再问——否则每次启动都白打一趟 secd
    func testHealToDecidedEvenWhenLegacyHasNothing() {
        XCTAssertTrue(SecretFile.write("session", ["version": 1, SecretSession.markerKey: SecretSession.markerLegacyOnce]))
        LegacyKeychain.readOne = { [weak self] _ in self?.legacyReads += 1; return .missing }
        let s = SecretSession.load(bundleID: testBundle)
        XCTAssertTrue(s.isEmpty)
        XCTAssertEqual(legacyReads, 2, "两条都问过（.notFound 是明确答复）")
        XCTAssertEqual((SecretFile.read("session")?["migrated_from_keychain"] as? NSNumber)?.intValue,
                       SecretSession.markerDecided)
        SecretSession.resetForTests()   // 下一次启动
        LegacyKeychain.readOne = { [weak self] _ in self?.legacyReads += 1; return .missing }
        _ = SecretSession.load(bundleID: testBundle)
        XCTAssertEqual(legacyReads, 2, "已是 2：不再读旧库")
    }

    /// 迁移失败后用户手动登录：标记写成 2，之后补迁绝不拿旧令牌覆盖新登录
    func testFreshLoginAfterFailedMigrationSealsMarker() {
        KeychainGate.note(errSecNoSuchKeychain, op: "预检")
        _ = SecretSession.load(bundleID: testBundle)
        XCTAssertTrue(SecretSession.setToken("rt-new", bundleID: testBundle), "用户登录写新令牌")
        XCTAssertEqual((SecretFile.read("session")?["migrated_from_keychain"] as? NSNumber)?.intValue,
                       SecretSession.markerDecided)
        SecretSession.resetForTests()
        KeychainGate.loginKeychainProbe = { true }
        LegacyKeychain.readOne = { [weak self] _ in self?.legacyReads += 1; return .found("rt-old-stale") }
        XCTAssertEqual(SecretSession.load(bundleID: testBundle).refresh, "rt-new", "新登录不被旧令牌覆盖")
        XCTAssertEqual(legacyReads, 0, "标记 2 之后一条旧库都不读")
    }

    /// 服务器密码同一个 P5 修法：没有明确答复就**不写**带标记的空 vault.json
    func testVaultFailureWritesNoMarker() {
        KeychainGate.note(errSecMissingEntitlement, op: "预检")
        LegacyKeychain.readAll = { [weak self] _ in self?.legacyReads += 1; return ([:], false) }
        XCTAssertTrue(SecretVault.items(service: "dev.yoli.pam.vault").isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: SecretFile.url("vault").path), "不写死空 vault")

        // 下次启动、旧库可用：正常迁回来
        SecretVault.resetForTests()
        KeychainGate.reset()
        KeychainGate.loginKeychainProbe = { true }
        LegacyKeychain.readAll = { [weak self] _ in
            self?.legacyReads += 1
            return (["vault.h:22:u": "pw"], true)
        }
        XCTAssertEqual(SecretVault.items(service: "dev.yoli.pam.vault"), ["h:22:u": "pw"])
        XCTAssertEqual((SecretFile.read("vault")?["migrated_from_keychain"] as? NSNumber)?.intValue,
                       SecretSession.markerDecided)
    }

    // MARK: 工具

    private func mode(_ path: String) -> Int {
        let attrs = try? FileManager.default.attributesOfItem(atPath: path)
        return (attrs?[.posixPermissions] as? NSNumber)?.intValue ?? -1
    }
}

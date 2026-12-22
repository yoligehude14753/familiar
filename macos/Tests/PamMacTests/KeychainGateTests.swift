import Foundation
import Security
import XCTest
@testable import PamMac

/// 旧凭据库闸门（KeychainGate）的用例：它现在只有一个用处——决定「凭据文件不存在时，要不要尝试那一次迁移」。
/// 全部用注入的预检和日志出口，一次 SecItem 都不打、不碰任何真钥匙串。
final class KeychainGateTests: XCTestCase {

    var logs: [String] = []

    /// 只数「判成不可用」的那几条
    var unusableLogs: [String] { logs.filter { $0.contains("旧凭据库不可用") } }

    override func setUp() {
        KeychainGate.reset()
        logs = []
        KeychainGate.logSink = { [weak self] in self?.logs.append($0) }
        KeychainGate.loginKeychainProbe = { true }
    }

    override func tearDown() {
        KeychainGate.reset()
    }

    // MARK: 预检：登录钥匙串文件不在（HOME 被隔离到临时目录）

    func testMissingLoginKeychainSkipsMigrationWithoutSecd() {
        KeychainGate.loginKeychainProbe = { false }
        XCTAssertFalse(KeychainGate.isUsable, "找不到登录钥匙串必须判成不可用")
        XCTAssertEqual(KeychainGate.current, .unusable(errSecNoSuchKeychain), "状态码记 -25294")
        XCTAssertEqual(KeychainGate.unavailableStatus, errSecNoSuchKeychain)
        XCTAssertEqual(logs.count, 1, "只记一条日志")
        XCTAssertTrue(logs[0].contains("-25294"), "日志里带状态码：\(logs[0])")
        XCTAssertEqual(KeychainGate.preflightCount, 0, "判定不可用后不再重复预检")
        XCTAssertFalse(KeychainGate.isUsable)
        XCTAssertEqual(logs.count, 1, "反复问也还是那一条日志")
    }

    // MARK: 能力类状态码：直接判不可用，不重试

    func testCapabilityErrorsDisableOnce() {
        XCTAssertTrue(KeychainGate.isUsable, "预检过了还算可用（真要读才判）")
        for (status, code) in [(errSecMissingEntitlement, "-34018"),
                               (errSecInteractionNotAllowed, "-25308"),
                               (errSecUserCanceled, "-128"),
                               (errSecNotAvailable, "-25291")] {
            KeychainGate.reset()
            logs = []
            KeychainGate.logSink = { [weak self] in self?.logs.append($0) }
            KeychainGate.loginKeychainProbe = { true }
            KeychainGate.note(status, op: "迁移读旧凭据")
            XCTAssertEqual(KeychainGate.current, .unusable(status), "\(code) 必须判不可用")
            XCTAssertFalse(KeychainGate.isUsable)
            for _ in 0..<5 { KeychainGate.note(status, op: "迁移读旧凭据") }
            XCTAssertEqual(unusableLogs.count, 1, "\(code) 同一个原因只记一次：\(logs)")
        }
    }

    // MARK: 「旧库里没有这条」是正常语义，不是错误

    func testItemNotFoundIsNotAnError() {
        KeychainGate.note(errSecItemNotFound, op: "迁移读旧凭据")
        XCTAssertEqual(KeychainGate.current, .usable, "没有条目 = 没登录过，判成可用")
        XCTAssertTrue(KeychainGate.isUsable)
        XCTAssertTrue(logs.isEmpty, "不该打任何日志")
    }

    func testSuccessMarksUsable() {
        XCTAssertEqual(KeychainGate.current, .unknown)
        KeychainGate.note(errSecSuccess, op: "迁移读旧凭据")
        XCTAssertEqual(KeychainGate.current, .usable)
    }

    // MARK: 其它错误不停用，但每个 (op, 状态码) 只记一次

    func testTransientErrorDoesNotDisable() {
        KeychainGate.note(errSecSuccess, op: "迁移读旧凭据")
        KeychainGate.note(errSecAuthFailed, op: "迁移读旧凭据")
        KeychainGate.note(errSecAuthFailed, op: "迁移读旧凭据")
        XCTAssertTrue(KeychainGate.isUsable, "其它失败不该判成「不能再试」")
        XCTAssertEqual(logs.count, 1, "同一个失败只记一次")
    }

    // MARK: 状态码分类

    func testGiveUpErrors() {
        for s: OSStatus in [errSecMissingEntitlement, errSecInteractionNotAllowed, errSecUserCanceled,
                            errSecNotAvailable, errSecNoSuchKeychain, -25391] {
            XCTAssertTrue(KeychainGate.giveUpErrors.contains(s), "\(s) 应判不可用")
        }
        XCTAssertFalse(KeychainGate.giveUpErrors.contains(errSecItemNotFound), "没有条目不是能力问题")
        XCTAssertFalse(KeychainGate.giveUpErrors.contains(errSecSuccess))
    }

    // MARK: reset 回到初始状态

    func testReset() {
        KeychainGate.loginKeychainProbe = { false }
        _ = KeychainGate.isUsable
        XCTAssertEqual(KeychainGate.current, .unusable(errSecNoSuchKeychain))
        KeychainGate.reset()
        XCTAssertEqual(KeychainGate.current, .unknown)
        XCTAssertEqual(KeychainGate.preflightCount, 0)
        KeychainGate.loginKeychainProbe = { true }
        XCTAssertTrue(KeychainGate.isUsable)
    }
}

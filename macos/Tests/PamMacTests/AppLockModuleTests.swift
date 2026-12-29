import XCTest
@testable import PamMac

/// 「应用锁」模块关掉只是不能再打开：已开着的锁照常生效、能在本机关掉（别的设备解除不了）；没收到模块表或旧 Core 没有这一项时照常能开
final class AppLockModuleTests: XCTestCase {
    func testModuleOffOnlyBlocksTurningOn() {
        XCTAssertFalse(AppLockModule.canTurnOn(want: true, moduleOff: true))
        XCTAssertTrue(AppLockModule.canTurnOn(want: true, moduleOff: false))
        XCTAssertTrue(AppLockModule.canTurnOn(want: false, moduleOff: true))  // 已开着的照样能在本机关
    }

    func testReadsModuleTable() {
        XCTAssertEqual(AppLockModule.off(["app_lock": ["enabled": false]]), true)
        XCTAssertEqual(AppLockModule.off(["app_lock": ["enabled": true]]), false)
        XCTAssertEqual(AppLockModule.off(["voice_input": ["enabled": false]]), false)
        XCTAssertNil(AppLockModule.off(nil))
    }

    /// T-367：何时锁
    func testLockTiming() {
        XCTAssertTrue(AppLockModule.lockOnLeave(afterS: 0))
        XCTAssertFalse(AppLockModule.lockOnLeave(afterS: 60))
        XCTAssertFalse(AppLockModule.lockOnReturn(away: .seconds(59), afterS: 60))
        XCTAssertTrue(AppLockModule.lockOnReturn(away: .seconds(60), afterS: 60))
        XCTAssertTrue(AppLockModule.lockOnReturn(away: .milliseconds(1), afterS: 0))
    }

    /// T-329：本机核端口上答话的不是 mac-solo 就不接
    func testSoloIdentity() {
        XCTAssertNil(SoloIdentity.occupied("mac-solo", port: 18820))
        XCTAssertEqual(SoloIdentity.occupied("daheng", port: 18820), "请先退出这台 Mac 上另一个正在运行的 Familiar，再重试。")
        XCTAssertTrue(SoloIdentity.occupied("", port: 18820) != nil)
    }

    /// T-324：「在这台 Mac 上运行」分步进度的标记
    func testSoloSteps() {
        XCTAssertEqual(SoloSteps.all.count, 2)
        XCTAssertEqual(SoloSteps.marks(step: nil, failed: false), [.todo, .todo])
        XCTAssertEqual(SoloSteps.marks(step: 0, failed: false), [.run, .todo])
        XCTAssertEqual(SoloSteps.marks(step: 1, failed: true), [.done, .bad])
    }
}

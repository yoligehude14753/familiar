// ComputerCommands 纯函数单元测试
// 测试范围：坐标归一化、按键名映射、修饰键映射
// 不测试需要真实 GUI 授权的部分（CGEvent、AX API）

import XCTest
@testable import PamMac

final class ComputerCommandsTests: XCTestCase {
    // MARK: - 坐标系统测试

    func testClampCoordinate() {
        // 假设主屏幕为 1920x1080，测试坐标归一化
        // 注意：此测试依赖真实屏幕，在 CI 环境可能失败
        let testPoint = CGPoint(x: 100, y: 100)
        let clamped = ComputerCommands.clampCoordinate(testPoint)

        // 坐标应该在屏幕范围内
        XCTAssertGreaterThanOrEqual(clamped.x, 0)
        XCTAssertGreaterThanOrEqual(clamped.y, 0)
    }

    func testClampCoordinateOutOfBounds() {
        // 测试超出屏幕的坐标被正确限制
        let farPoint = CGPoint(x: 999999, y: 999999)
        let clamped = ComputerCommands.clampCoordinate(farPoint)

        // 坐标应该被限制在屏幕范围内（具体值取决于真实屏幕大小）
        XCTAssertLessThan(clamped.x, 100000) // 合理的上限
        XCTAssertLessThan(clamped.y, 100000)
    }

    // MARK: - 修饰键映射测试（纯函数）

    func testModifierFlagMapping() {
        XCTAssertEqual(ComputerCommands.modifierFlag(for: "cmd"), .maskCommand)
        XCTAssertEqual(ComputerCommands.modifierFlag(for: "command"), .maskCommand)
        XCTAssertEqual(ComputerCommands.modifierFlag(for: "shift"), .maskShift)
        XCTAssertEqual(ComputerCommands.modifierFlag(for: "option"), .maskAlternate)
        XCTAssertEqual(ComputerCommands.modifierFlag(for: "alt"), .maskAlternate)
        XCTAssertEqual(ComputerCommands.modifierFlag(for: "control"), .maskControl)
        XCTAssertEqual(ComputerCommands.modifierFlag(for: "ctrl"), .maskControl)
        XCTAssertEqual(ComputerCommands.modifierFlag(for: "fn"), .maskSecondaryFn)
        XCTAssertEqual(ComputerCommands.modifierFlag(for: "function"), .maskSecondaryFn)

        // 不存在的修饰键应返回 nil
        XCTAssertNil(ComputerCommands.modifierFlag(for: "invalid"))
        XCTAssertNil(ComputerCommands.modifierFlag(for: "super"))
    }

    // MARK: - 按键名映射测试（纯函数）

    func testKeyCodeMapping() {
        // 测试字母键
        XCTAssertEqual(ComputerCommands.keyCode(for: "a"), 0x00)
        XCTAssertEqual(ComputerCommands.keyCode(for: "z"), 0x06)

        // 测试数字键
        XCTAssertEqual(ComputerCommands.keyCode(for: "0"), 0x1D)
        XCTAssertEqual(ComputerCommands.keyCode(for: "9"), 0x19)

        // 测试特殊键
        XCTAssertEqual(ComputerCommands.keyCode(for: "return"), 0x24)
        XCTAssertEqual(ComputerCommands.keyCode(for: "enter"), 0x4C)
        XCTAssertEqual(ComputerCommands.keyCode(for: "tab"), 0x30)
        XCTAssertEqual(ComputerCommands.keyCode(for: "space"), 0x31)
        XCTAssertEqual(ComputerCommands.keyCode(for: "delete"), 0x33)
        XCTAssertEqual(ComputerCommands.keyCode(for: "escape"), 0x35)

        // 测试方向键
        XCTAssertEqual(ComputerCommands.keyCode(for: "up"), 0x7E)
        XCTAssertEqual(ComputerCommands.keyCode(for: "down"), 0x7D)
        XCTAssertEqual(ComputerCommands.keyCode(for: "left"), 0x7B)
        XCTAssertEqual(ComputerCommands.keyCode(for: "right"), 0x7C)

        // 测试功能键
        XCTAssertEqual(ComputerCommands.keyCode(for: "f1"), 0x7A)
        XCTAssertEqual(ComputerCommands.keyCode(for: "f12"), 0x6F)

        // 测试 Home/End/PageUp/PageDown
        XCTAssertEqual(ComputerCommands.keyCode(for: "home"), 0x73)
        XCTAssertEqual(ComputerCommands.keyCode(for: "end"), 0x77)
        XCTAssertEqual(ComputerCommands.keyCode(for: "pageup"), 0x74)
        XCTAssertEqual(ComputerCommands.keyCode(for: "pagedown"), 0x79)

        // 不存在的按键应返回 nil
        XCTAssertNil(ComputerCommands.keyCode(for: "invalid_key"))
        XCTAssertNil(ComputerCommands.keyCode(for: "super"))
    }

    // MARK: - 参数解析测试

    func testKeyStringParsing() {
        // 测试组合键字符串解析（虽然这是在命令实现里做的，这里只验证概念）
        let keys = "cmd+shift+a"
        let parts = keys.lowercased().split(separator: "+").map(String.init)

        XCTAssertEqual(parts.count, 3)
        XCTAssertEqual(parts[0], "cmd")
        XCTAssertEqual(parts[1], "shift")
        XCTAssertEqual(parts[2], "a")

        // 验证每个部分都能映射
        XCTAssertNotNil(ComputerCommands.modifierFlag(for: parts[0]))
        XCTAssertNotNil(ComputerCommands.modifierFlag(for: parts[1]))
        XCTAssertNotNil(ComputerCommands.keyCode(for: parts[2]))
    }

    func testSingleKeyParsing() {
        let keys = "escape"
        let parts = keys.lowercased().split(separator: "+").map(String.init)

        XCTAssertEqual(parts.count, 1)
        XCTAssertNotNil(ComputerCommands.keyCode(for: parts[0]))
    }
}

// 第一期新增 Mac 节点命令的单测：命令登记和三档归属、fs.mkdir / move / trash 在临时目录里的真实行为、读屏纯逻辑。
// 不测需要真实授权的部分（AX、屏幕录制、定位、osascript 自动化）。
import XCTest
@testable import PamMac

final class MacCommandsTests: XCTestCase {
    func testNewCommandsRegisteredWithCapability() {
        let names = Set(NodeCommands.all.map(\.name))
        let want: [String: String] = [
            "fs.mkdir": "files_write", "fs.move": "files_write", "fs.trash": "files_write",
            "fs.upload": "files_read", "fs.ocr": "files_read", "system.applescript": "system_run",
            "clipboard.set": "clipboard_write", "location.get": "location", "computer.find_element": "computer_control",
            "computer.read_screen": "computer_control",
        ]
        for (cmd, cap) in want {
            XCTAssertTrue(names.contains(cmd), cmd)
            XCTAssertEqual(NodeCommands.capability(cmd), cap, cmd)
        }
        // 每个能力都在权限页列表里，每条命令最多归一个能力
        XCTAssertEqual(Set(NodeCommands.capabilityCommands.keys), Set(NodeCommands.capabilities))
        let all = NodeCommands.capabilityCommands.values.flatMap { $0 }
        XCTAssertEqual(all.count, Set(all).count)
        XCTAssertNil(NodeCommands.capability("notify"))
    }

    // 巡检 444934 E13：FileManager 对文件 contentsOfDirectory 抛 Cocoa 256，ENOTDIR 在 NSUnderlyingError 里；文案要按底层码给「不是文件夹」
    func testFailTextReadsUnderlyingPosixCode() {
        let posix = NSError(domain: NSPOSIXErrorDomain, code: Int(ENOTDIR))
        let cocoa = NSError(domain: NSCocoaErrorDomain, code: NSFileReadUnknownError, userInfo: [NSUnderlyingErrorKey: posix])
        XCTAssertEqual(NodeCommands.failText(cocoa, "/tmp/a.txt"), "/tmp/a.txt 不是文件夹。")
        XCTAssertEqual(NodeCommands.failText(posix, "/tmp/a.txt"), "/tmp/a.txt 不是文件夹。")
        let isdir = NSError(domain: NSCocoaErrorDomain, code: NSFileReadUnknownError, userInfo: [NSUnderlyingErrorKey: NSError(domain: NSPOSIXErrorDomain, code: Int(EISDIR))])
        XCTAssertEqual(NodeCommands.failText(isdir, "/tmp"), "/tmp 是文件夹，不是文件。")
        XCTAssertEqual(NodeCommands.failText(NSError(domain: NSCocoaErrorDomain, code: NSFileReadUnknownError), "/x"), "这次没做成，可以再试一次。")
    }

    func testNumberParsing() {
        XCTAssertEqual(NodeCommands.num(NSNumber(value: 3)), 3)
        XCTAssertEqual(NodeCommands.num(NSNumber(value: 2.5)), 2.5)
        XCTAssertEqual(NodeCommands.int(NSNumber(value: 2.6)), 3)
        XCTAssertNil(NodeCommands.num(nil))
        XCTAssertEqual(NodeCommands.point(["x": 1, "y": 2]), CGPoint(x: 1, y: 2))
        XCTAssertNil(NodeCommands.point(["x": 1]))
    }

    func testMkdirMoveTrash() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("pam-mac-test-\(UUID().uuidString)")
        defer { try? fm.removeItem(at: root) }
        let dir = root.appendingPathComponent("a/b")
        var r = try MacCommands.mkdir(["path": dir.path])
        XCTAssertTrue(r.ok); XCTAssertEqual(r.result["created"] as? Bool, true)
        r = try MacCommands.mkdir(["path": dir.path])
        XCTAssertTrue(r.ok); XCTAssertEqual(r.result["created"] as? Bool, false)

        let f = root.appendingPathComponent("x.txt")
        try Data("hi".utf8).write(to: f)
        XCTAssertFalse(try MacCommands.mkdir(["path": f.path]).ok)  // 同名文件不算成功

        // to 是已有文件夹：放进去
        r = try MacCommands.move(["path": f.path, "to": dir.path])
        XCTAssertTrue(r.ok)
        let moved = dir.appendingPathComponent("x.txt")
        XCTAssertTrue(fm.fileExists(atPath: moved.path))
        // 改名，连上级一起建
        let renamed = root.appendingPathComponent("c/y.txt")
        XCTAssertTrue(try MacCommands.move(["path": moved.path, "to": renamed.path]).ok)
        // 目标已存在：不覆盖
        let other = root.appendingPathComponent("z.txt")
        try Data("z".utf8).write(to: other)
        let clash = try MacCommands.move(["path": other.path, "to": renamed.path])
        XCTAssertFalse(clash.ok); XCTAssertEqual(clash.code, "exists")
        XCTAssertEqual(try String(contentsOf: renamed, encoding: .utf8), "hi")
        // 不存在
        XCTAssertEqual(try MacCommands.move(["path": root.appendingPathComponent("nope").path, "to": other.path]).code, "not_found")
        XCTAssertThrowsError(try MacCommands.move(["path": other.path]))  // 缺 to

        // 废纸篓
        r = try MacCommands.trash(["path": other.path])
        XCTAssertTrue(r.ok)
        XCTAssertFalse(fm.fileExists(atPath: other.path))
        if let t = r.result["trashed_to"] as? String, !t.isEmpty { try? fm.removeItem(atPath: t) }  // 别在用户废纸篓里留测试文件
        XCTAssertEqual(try MacCommands.trash(["path": other.path]).code, "not_found")
    }

    func testBlockedFolderCoversNewFileCommands() throws {
        let fm = FileManager.default
        let root = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent(".pam-blocked-new-\(UUID().uuidString)")
        let secret = root.appendingPathComponent("Secret")
        try fm.createDirectory(at: secret, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: root) }
        let saved = Store.blockedFolders
        Store.blockedFolders = [BlockedPaths.canonical(secret.path)]
        defer { Store.blockedFolders = saved }
        let inside = secret.appendingPathComponent("a.png").path
        for cmd in ["fs.mkdir", "fs.trash", "fs.upload", "fs.ocr"] {
            XCTAssertNotNil(NodeCommands.blockedFolder(cmd, ["path": inside]), cmd)
        }
        XCTAssertNotNil(NodeCommands.blockedFolder("fs.move", ["path": root.appendingPathComponent("o.txt").path, "to": inside]))  // 搬进去
        XCTAssertNotNil(NodeCommands.blockedFolder("fs.move", ["path": inside, "to": root.path]))  // 搬出来
        XCTAssertNil(NodeCommands.blockedFolder("fs.move", ["path": root.appendingPathComponent("o.txt").path, "to": root.appendingPathComponent("p.txt").path]))
        XCTAssertNotNil(NodeCommands.blockedFolder("system.applescript", ["script": "do shell script \"cat \(inside)\""]))
    }

    func testFindAndOutline() {
        var b = UIElement(role: "AXButton"); b.title = "Send"; b.frame = CGRect(x: 0, y: 0, width: 10, height: 10)
        var t = UIElement(role: "AXStaticText"); t.title = "Send later"; t.frame = CGRect(x: 0, y: 20, width: 10, height: 10)
        let hits = ScreenModel.find([t, b], text: "send")
        XCTAssertEqual(hits.first?.0.role, "AXButton")
        XCTAssertEqual(ScreenReader.roleName("text_field"), "AXTextField")
        XCTAssertEqual(ScreenReader.roleName("AXButton"), "AXButton")
        XCTAssertEqual(ScreenModel.outline([b]).lines, ["[0] Button \"Send\" @(5,5)"])
    }

    func testMoveTarget() {
        let tmp = FileManager.default.temporaryDirectory
        let f = URL(fileURLWithPath: "/nonexistent/a.txt")
        XCTAssertEqual(MacCommands.moveTarget(from: f, to: tmp).lastPathComponent, "a.txt")
        XCTAssertEqual(MacCommands.moveTarget(from: f, to: URL(fileURLWithPath: "/nonexistent/b.txt")).path, "/nonexistent/b.txt")
    }
}

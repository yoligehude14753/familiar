// 文件类确认框「最多问一次」（PermissionScope.swift）：同一文件夹连写 4 次只问 1 次、换文件夹再问、拒绝也记住、并发只弹一个框、重启（新 AskGate）重新问。
// 跑法：bash macos/scripts/test_permission_scope.sh（和 BlockedPaths.swift、PermissionScope.swift 一起 swiftc 编译）。只在临时目录里建文件，跑完删掉。
import Foundation

@main
struct Main {
    @MainActor static var fails = 0
    @MainActor static func check(_ name: String, _ ok: Bool, _ note: String = "") {
        if !ok { fails += 1 }
        print(ok ? "ok  " : "FAIL", name, note)
    }

    /// 模拟一次 fs.* 调用：按 Permission.check 的「每次询问」档走 gate，确认框用计数器代替
    @MainActor static func call(_ gate: AskGate, _ cmd: String, _ p: [String: Any], answer: AskGate.Answer, asks: inout Int, delayMs: UInt64 = 0) async -> Bool {
        let cap = ["fs.write", "fs.mkdir", "fs.move", "fs.trash"].contains(cmd) ? "files_write" : "files_read"
        guard let folders = PermissionScope.folders(cmd, cap, p) else { return false }
        var n = 0
        let r = await gate.check(cap, folders) {
            n += 1
            if delayMs > 0 { try? await Task.sleep(nanoseconds: delayMs * 1_000_000) }
            return answer
        }
        asks += n
        return r == .allow
    }

    @MainActor static func main() async {
        let fm = FileManager.default
        let root = NSHomeDirectory() + "/.pam-perm-scope-test-\(getpid())"
        try! fm.createDirectory(atPath: root + "/A/sub", withIntermediateDirectories: true)
        try! fm.createDirectory(atPath: root + "/B", withIntermediateDirectories: true)
        try! fm.createSymbolicLink(atPath: root + "/linkA", withDestinationPath: root + "/A")
        defer { try? fm.removeItem(atPath: root) }

        // 1. 同一文件夹连写 4 次只弹 1 次
        var gate = AskGate()
        var asks = 0
        var allOK = true
        for _ in 0..<4 { allOK = await call(gate, "fs.write", ["path": root + "/A/mac-write.txt"], answer: .allow, asks: &asks) && allOK }
        check("同一文件连写 4 次只问 1 次", asks == 1 && allOK, "asks=\(asks)")

        // 同文件夹别的文件、~ / 符号链接 / 大小写写法：同一个文件夹，不再问
        asks = 0
        _ = await call(gate, "fs.write", ["path": root + "/A/other.txt"], answer: .deny, asks: &asks)
        _ = await call(gate, "fs.write", ["path": root + "/linkA/x.txt"], answer: .deny, asks: &asks)
        _ = await call(gate, "fs.write", ["path": "~/" + String(root.dropFirst(NSHomeDirectory().count + 1)) + "/a/y.txt"], answer: .deny, asks: &asks)
        check("同一文件夹的其他写法不再问", asks == 0)

        // 2. 换一个文件夹会再问；子文件夹也算别的文件夹（范围不往下扩）
        asks = 0
        _ = await call(gate, "fs.write", ["path": root + "/B/x.txt"], answer: .allow, asks: &asks)
        check("换文件夹再问", asks == 1, "asks=\(asks)")
        asks = 0
        _ = await call(gate, "fs.write", ["path": root + "/A/sub/x.txt"], answer: .allow, asks: &asks)
        check("子文件夹另问", asks == 1, "asks=\(asks)")

        // 能力不扩：A 允许了写，读 A 仍要问
        asks = 0
        _ = await call(gate, "fs.read", ["path": root + "/A/mac-write.txt"], answer: .allow, asks: &asks)
        check("写的授权不扩到读", asks == 1, "asks=\(asks)")

        // 3. 拒绝后同一文件夹不再问、继续拒绝
        gate = AskGate()
        asks = 0
        var results: [Bool] = []
        for _ in 0..<3 { results.append(await call(gate, "fs.write", ["path": root + "/B/x.txt"], answer: .deny, asks: &asks)) }
        check("拒绝后同一文件夹不再问", asks == 1 && results == [false, false, false], "asks=\(asks) \(results)")

        // 超时不记住：下次照常问
        gate = AskGate()
        asks = 0
        _ = await call(gate, "fs.write", ["path": root + "/A/x.txt"], answer: .expired, asks: &asks)
        _ = await call(gate, "fs.write", ["path": root + "/A/x.txt"], answer: .allow, asks: &asks)
        check("超时不记住", asks == 2, "asks=\(asks)")
        gate = AskGate()
        let expired = await gate.check("files_write", [root + "/A"]) { .expired }
        check("超时回 expired，不当成拒绝", expired == .expired, "\(expired)")

        // 4. 并发：同一范围已有框在等时，后来的排队等这一个结果
        gate = AskGate()
        var counter = 0
        var rs: [Bool] = []
        let g = gate
        let tasks = (1...3).map { i in
            Task { @MainActor () -> (Bool, Int) in
                var c = 0
                let r = await call(g, "fs.write", ["path": root + "/A/\(i).txt"], answer: .allow, asks: &c, delayMs: 200)
                return (r, c)
            }
        }
        for t in tasks { let (r, c) = await t.value; rs.append(r); counter += c }
        check("并发 3 次只弹 1 个框", counter == 1 && rs == [true, true, true], "asks=\(counter) \(rs)")

        // fs.move：源和目标两个文件夹都授权过才不问
        gate = AskGate()
        asks = 0
        _ = await call(gate, "fs.write", ["path": root + "/A/m.txt"], answer: .allow, asks: &asks)
        _ = await call(gate, "fs.move", ["path": root + "/A/m.txt", "to": root + "/B"], answer: .allow, asks: &asks)
        check("move 到没授权过的文件夹要问", asks == 2, "asks=\(asks)")
        asks = 0
        _ = await call(gate, "fs.move", ["path": root + "/B/m.txt", "to": root + "/A/m2.txt"], answer: .deny, asks: &asks)
        check("move 两端都授权过不再问", asks == 0, "asks=\(asks)")

        // 权限页改档：作废这一能力记住的决定，别的能力不动
        gate = AskGate()
        asks = 0
        _ = await call(gate, "fs.write", ["path": root + "/A/x.txt"], answer: .allow, asks: &asks)
        _ = await call(gate, "fs.read", ["path": root + "/A/x.txt"], answer: .allow, asks: &asks)
        gate.reset("files_write")
        asks = 0
        _ = await call(gate, "fs.write", ["path": root + "/A/x.txt"], answer: .allow, asks: &asks)
        _ = await call(gate, "fs.read", ["path": root + "/A/x.txt"], answer: .allow, asks: &asks)
        check("改档只作废这一能力", asks == 1, "asks=\(asks)")

        // 5. App 重启：决定只在内存里，新进程（新 AskGate）重新问
        let fresh = AskGate()
        asks = 0
        _ = await call(fresh, "fs.write", ["path": root + "/A/mac-write.txt"], answer: .allow, asks: &asks)
        check("重启后重新询问", asks == 1, "asks=\(asks)")

        // 不在范围：命令、脚本、剪贴板等不按文件夹记
        let none = PermissionScope.folders("system.run", "system_run", ["cmd": "ls", "cwd": root]) == nil
            && PermissionScope.folders("system.applescript", "system_run", ["script": "x"]) == nil
            && PermissionScope.folders("clipboard.set", "clipboard_write", ["text": "x"]) == nil
            && PermissionScope.folders("fs.ocr", "files_read", [:]) == nil
        check("命令 / 脚本 / 剪贴板 / 识屏不记", none)

        print(fails == 0 ? "全部通过" : "\(fails) 项失败")
        exit(fails == 0 ? 0 : 1)
    }
}

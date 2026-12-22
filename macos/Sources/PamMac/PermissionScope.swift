// 文件类确认框「最多问一次」：点了允许或拒绝后，同一能力 + 同一文件夹在本次 App 运行内不再弹框；同一范围已有框在等时，后来的调用等这一个结果。
// 只依赖 Foundation（和 BlockedPaths.swift），可单独编译测试：bash macos/scripts/test_permission_scope.sh。
// 只管 files_read / files_write；运行命令、脚本、操作电脑、剪贴板、位置不进这里，照旧每次询问（NodeCommands.Permission.check）。
import Foundation

enum PermissionScope {
    /// 这次调用落在哪些文件夹上（已按 BlockedPaths.canonical 解析符号链接、真实大小写）；nil = 不按文件夹记，照旧每次询问。
    /// 文件看所在文件夹；fs.list 看列的那个文件夹；fs.move 要源文件所在文件夹和目标文件夹都授权过。
    static func folders(_ cmd: String, _ cap: String, _ p: [String: Any]) -> [String]? {
        guard cap == "files_read" || cap == "files_write" else { return nil }
        guard let raw = p["path"] as? String, !raw.isEmpty else { return nil }
        let path = BlockedPaths.resolve(raw)
        switch cmd {
        case "fs.list": return [BlockedPaths.canonical(path)]
        case "fs.read", "fs.upload", "fs.ocr", "fs.write", "fs.mkdir", "fs.trash": return [parent(path)]
        case "fs.move":
            guard let to = p["to"] as? String, !to.isEmpty else { return nil }
            let dest = BlockedPaths.resolve(to)
            var isDir: ObjCBool = false
            let destFolder = FileManager.default.fileExists(atPath: dest, isDirectory: &isDir) && isDir.boolValue
                ? BlockedPaths.canonical(dest) : parent(dest)  // to 是已有文件夹时放进去（同 MacCommands.move）
            return Array(Set([parent(path), destFolder])).sorted()
        default: return nil
        }
    }

    static func parent(_ resolved: String) -> String { BlockedPaths.canonical((resolved as NSString).deletingLastPathComponent) }
}

/// 本次运行内记住的决定。只放内存、不落盘：App 重启后重新询问。
/// 不按时间失效：用户点的是「本次运行」，到点悄悄再弹一次反而违背「最多问一次」；要撤回就在权限页改一下这一档（reset）或重启 App。
@MainActor
final class AskGate {
    enum Answer { case allow, deny, expired }  // expired：超时、没有窗口——不记，下次照常问

    private var decided: [String: Bool] = [:]          // "能力\n文件夹" → 允许/拒绝
    private var inflight: [String: Task<Answer, Never>] = [:]

    private static func key(_ cap: String, _ folder: String) -> String { cap + "\n" + folder }

    /// 已有决定：任一文件夹拒绝过 → 拒绝；全部允许过 → 允许；否则 nil
    func decision(_ cap: String, _ folders: [String]) -> Bool? {
        let ds = folders.map { decided[Self.key(cap, $0)] }
        if ds.contains(false) { return false }
        if !ds.isEmpty, ds.allSatisfy({ $0 == true }) { return true }
        return nil
    }

    func check(_ cap: String, _ folders: [String], ask: @escaping @MainActor () async -> Answer) async -> Answer {
        if let d = decision(cap, folders) { return d ? .allow : .deny }
        let k = cap + "\n" + folders.joined(separator: "\n")
        if let t = inflight[k] { return await t.value }  // 同一范围已有框在等：不叠第二个
        let t = Task { @MainActor [weak self] () -> Answer in
            let a = await ask()
            guard a != .expired else { return a }
            for f in folders { self?.decided[Self.key(cap, f)] = (a == .allow) }
            return a
        }
        inflight[k] = t
        let r = await t.value
        inflight[k] = nil
        return r
    }

    /// 权限页改了这一档：之前记住的本次运行决定作废，按新档走
    func reset(_ cap: String) { decided = decided.filter { !$0.key.hasPrefix(cap + "\n") } }
}

// 被屏蔽的文件夹（settings-permissions SP-24）的路径判断：只依赖 Foundation，可单独编译测试（macos/scripts/test_blocked_paths.sh）。
// 判断按磁盘上的「同一个文件夹」（设备号 + inode），不按字符串：大小写不同（APFS 默认不区分）、firmlink（/System/Volumes/Data/Users）、
// NFC/NFD、符号链接（含末级悬空的符号链接）、../ 写法都落到同一个文件夹上。被屏蔽的文件夹已不存在时退回按字符串比（不分大小写、统一 NFD）。
import Darwin
import Foundation

enum BlockedPaths {
    struct FileID: Hashable { let dev: UInt64; let ino: UInt64 }

    static func fileID(_ path: String) -> FileID? {
        var st = stat()
        guard stat(path, &st) == 0 else { return nil }
        return FileID(dev: UInt64(st.st_dev), ino: UInt64(st.st_ino))
    }

    /// 逐级解析：存在的部分跟随符号链接（悬空的也跟到它指向的位置），`..` 按真实上级算；不存在的部分原样接上（fs.write 的目标可能还没建）。
    static func resolve(_ raw: String, base: String? = nil) -> String {
        var s = (raw as NSString).expandingTildeInPath
        if !s.hasPrefix("/") { s = ((base.map { ($0 as NSString).expandingTildeInPath } ?? FileManager.default.currentDirectoryPath) as NSString).appendingPathComponent(s) }
        var pending = s.split(separator: "/", omittingEmptySubsequences: true).map(String.init)
        var cur = "/"
        var hops = 0
        while !pending.isEmpty {
            let c = pending.removeFirst()
            if c == "." { continue }
            if c == ".." { cur = (cur as NSString).deletingLastPathComponent; continue }
            let next = (cur as NSString).appendingPathComponent(c)
            if hops < 40, let dest = try? FileManager.default.destinationOfSymbolicLink(atPath: next) {
                hops += 1
                if dest.hasPrefix("/") { cur = "/" }
                pending = dest.split(separator: "/", omittingEmptySubsequences: true).map(String.init) + pending
                continue
            }
            cur = next
        }
        return cur
    }

    /// 存盘用的写法：解析后取 realpath（磁盘上的真实大小写；/private/var 等也展开）
    static func canonical(_ raw: String) -> String {
        let r = resolve(raw)
        guard let p = realpath(r, nil) else { return r }
        defer { free(p) }
        return String(cString: p)
    }

    private static func fold(_ s: String) -> String { s.decomposedStringWithCanonicalMapping.lowercased() }

    private static func textInside(_ path: String, _ folder: String) -> Bool {
        let p = fold(path), f = fold(folder)
        return p == f || p.hasPrefix(f.hasSuffix("/") ? f : f + "/")
    }

    /// path 落在哪个被屏蔽的文件夹里（自己或任一上级是它）
    static func match(_ raw: String, in folders: [String], base: String? = nil) -> String? {
        guard !folders.isEmpty else { return nil }
        let path = resolve(raw, base: base)
        var ids: [FileID: String] = [:]
        var gone: [String] = []
        for f in folders { if let id = fileID(f) { ids[id] = f } else { gone.append(f) } }
        var p = path
        while true {
            if let id = fileID(p), let f = ids[id] { return f }
            if p == "/" { break }
            p = (p as NSString).deletingLastPathComponent
        }
        if let f = gone.first(where: { textInside(path, $0) }) { return f }
        // 被屏蔽的文件夹还在，但目标路径的上级里有不存在的段（只差大小写）时，stat 走不到它，按字符串再比一次
        let real = folders.filter { fileID($0) != nil }
        return real.first { textInside(path, canonical($0)) || textInside(path, $0) }
    }

    /// 运行命令：shell 实际会访问哪些路径无法事先算全，这里拦命令原文里能认出的路径：
    /// 绝对路径、~ / $HOME / ${HOME} 写法、相对路径（按 cwd、家目录和命令里 cd 到的目录各算一次）、../ 写法、通配符（按磁盘展开）。
    /// 拦不住：其他变量、命令替换、编码后的路径、对上级文件夹做递归操作（如在家目录里递归搜索）。界面文案写明了这一点。
    static func matchCommand(_ cmd: String, cwd: String?, in folders: [String]) -> String? {
        guard !folders.isEmpty else { return nil }
        let home = NSHomeDirectory()
        var text = cmd
        for v in ["${HOME}", "$HOME"] { text = text.replacingOccurrences(of: v, with: home) }
        let tokens = tokenize(text)
        var bases = [cwd.flatMap { $0.isEmpty ? nil : resolve($0) } ?? home, home]
        for (i, t) in tokens.enumerated() where (t == "cd" || t == "pushd") && i + 1 < tokens.count {
            let d = tokens[i + 1]
            for b in bases where !d.isEmpty { bases.append(resolve(d, base: b)) }
        }
        for raw in tokens {
            // --path=/x、PATH=a:b 这类写法：= 和 : 后面的部分也当路径看
            var parts = [raw]
            if let eq = raw.firstIndex(of: "=") { parts.append(String(raw[raw.index(after: eq)...])) }
            parts += parts.flatMap { $0.split(separator: ":").map(String.init) }
            for t in Set(parts) where !t.isEmpty && !t.hasPrefix("-") {
                let absolute = t.hasPrefix("/") || t.hasPrefix("~")
                for b in (absolute ? [home] : bases) {
                    for cand in expandGlob(t, base: b) {
                        if let f = match(cand, in: folders, base: b) { return f }
                    }
                }
            }
        }
        return nil
    }

    /// 按 shell 规则粗切：空白和 ; | & ( ) < > ` 分词，单双引号内不切，反斜杠转义下一个字符
    static func tokenize(_ s: String) -> [String] {
        var out: [String] = [], cur = "", quote: Character? = nil, esc = false
        func flush() { if !cur.isEmpty { out.append(cur); cur = "" } }
        for ch in s {
            if esc { cur.append(ch); esc = false; continue }
            if ch == "\\" && quote != "'" { esc = true; continue }
            if let q = quote { if ch == q { quote = nil } else { cur.append(ch) }; continue }
            if ch == "'" || ch == "\"" { quote = ch; continue }
            if ch.isWhitespace || ";|&()<>`".contains(ch) { flush(); continue }
            cur.append(ch)
        }
        flush()
        return out
    }

    /// 带 * ? [ { 的写法按磁盘展开（zsh 也是这样展开的），没匹配到就原样返回
    static func expandGlob(_ t: String, base: String) -> [String] {
        guard t.contains(where: { "*?[{".contains($0) }) else { return [t] }
        var s = (t as NSString).expandingTildeInPath
        if !s.hasPrefix("/") { s = (base as NSString).appendingPathComponent(s) }
        var g = glob_t()
        defer { globfree(&g) }
        guard glob(s, GLOB_BRACE | GLOB_TILDE | GLOB_NOCHECK, nil, &g) == 0 else { return [t] }
        var res: [String] = []
        for i in 0..<Int(g.gl_pathc) { if let c = g.gl_pathv[i] { res.append(String(cString: c)) } }
        return res.isEmpty ? [t] : Array(res.prefix(500))
    }
}

// 节点读文件、跑命令碰凭证的拒绝（原则 27、DEC-148）：名单用摄取那份（IngestDeny），Core 的 credpaths.py 同一份。
// 文件命令按路径判；跑命令先按命令原文认（BlockedPaths 的切词和通配展开），再整条进 sandbox-exec：凭证路径和被屏蔽的文件夹读写都拒，其余照常（Mac 上跑命令「直接跑」）。
// 只依赖 Foundation（+ IngestDeny.swift、BlockedPaths.swift），可单独编译测试（macos/scripts/test_credential_guard.sh）。
import Foundation

enum CredentialGuard {
    /// 读钥匙串、导出密码的系统命令
    static let keychainCommand = try! NSRegularExpression(
        pattern: #"(^|[\s;&|(`])(security\s+(find-(generic|internet)-password|dump-keychain|export|unlock-keychain)\b|secret-tool\s+lookup\b|pass\s+show\b)"#,
        options: [.caseInsensitive])

    /// 这个路径是凭证：凭证目录、密码管理器数据、浏览器凭据库、像密钥的文件
    /// .key 也是 Keynote 的扩展名：只有小于 IngestFileRules.minKeynoteBytes 的普通文件才当私钥（同摄取的 tinyKey）
    static func denied(_ raw: String, home: String = NSHomeDirectory()) -> Bool {
        let p = BlockedPaths.resolve(raw)
        if IngestDeny.denied(p, home: home) { return true }
        let name = (p as NSString).lastPathComponent
        guard IngestDeny.secretLike(name) else { return false }
        guard IngestFileRules.ext(name) == "key" else { return true }
        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: p, isDirectory: &isDir) else { return true }
        let size = ((try? FileManager.default.attributesOfItem(atPath: p))?[.size] as? NSNumber)?.int64Value ?? 0
        return IngestFileRules.tinyKey(name, size: size, isDir: isDir.boolValue)
    }

    /// 命令原文里能认出的凭证路径（或读钥匙串的命令）；认不出返回 nil。变量、命令替换认不出来，由沙箱兜底
    static func matchCommand(_ cmd: String, cwd: String?, home: String = NSHomeDirectory()) -> String? {
        let ns = cmd as NSString
        if let m = keychainCommand.firstMatch(in: cmd, range: NSRange(location: 0, length: ns.length)) {
            return ns.substring(with: m.range).trimmingCharacters(in: .whitespaces)
        }
        var text = cmd
        for v in ["${HOME}", "$HOME"] { text = text.replacingOccurrences(of: v, with: home) }
        let base = cwd.flatMap { $0.isEmpty ? nil : BlockedPaths.resolve($0) } ?? home
        for raw in BlockedPaths.tokenize(text) {
            var parts = [raw]
            if let eq = raw.firstIndex(of: "=") { parts.append(String(raw[raw.index(after: eq)...])) }
            parts += parts.flatMap { $0.split(separator: ":").map(String.init) }
            for t in Set(parts) where !t.isEmpty && !t.hasPrefix("-") {
                for cand in BlockedPaths.expandGlob(t, base: base) {
                    let abs = cand.hasPrefix("/") || cand.hasPrefix("~") ? cand : (base as NSString).appendingPathComponent(cand)
                    if denied(abs, home: home) { return t }
                }
            }
        }
        return nil
    }

    /// sandbox-exec 的正则不认 (?i:)、也不认反斜杠转义空格：字母写成 [aA]，点转义
    static func ci(_ s: String) -> String {
        s.map { c -> String in c.isLetter ? "[\(c.lowercased())\(c.uppercased())]" : c == "." ? "\\." : String(c) }.joined()
    }

    static func lit(_ s: String) -> String { "\"" + s.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"") + "\"" }

    /// Mac 节点跑命令的沙箱：其余照常，凭证路径和被屏蔽的文件夹读写都拒（后写的规则优先）。Core 的 procs.darwin_profile(ws=None) 同式
    static func profile(home: String = NSHomeDirectory(), blocked: [String] = []) -> String {
        var paths: [String] = []
        for d in IngestDeny.credentialDirs.map({ (home as NSString).appendingPathComponent($0) }) + blocked {
            paths.append(d)
            if let r = realpath(d, nil) { let s = String(cString: r); free(r); if s != d { paths.append(s) } }
        }
        let names = (IngestDeny.credentialFiles.union([".netrc", ".npmrc", ".pypirc", ".git-credentials", ".pgpass", ".my.cnf", "credentials",
                                                       "credentials.json", "service-account.json", ".htpasswd"])).sorted().map(ci)
        let exts = ["asc", "gpg", "jks", "kdbx", "keystore", "ovpn", "p12", "pem", "pfx", "secret", "token"].map(ci)  // 不含 key：Keynote 文稿也是 .key
        let marks: [String] = IngestDeny.passwordManagerMarks.map(ci)
        var rx: [String] = names.map { "/\($0)$" }  // 一个名字一条：sandbox-exec 的字符串过长（约 1000 字）整份配置就读不进来
        rx.append(#"/\.env(\.[^/]*)?$"#)
        rx.append(#"/[^/]*\.env$"#)
        rx.append("/(id_rsa|id_ed25519|id_ecdsa|id_dsa)[^/]*$")
        rx.append(#"/[^/]+\.("# + exts.joined(separator: "|") + ")$")
        rx.append("(\(marks.joined(separator: "|")))[^/]*(/.*)?$")
        let rules: [String] = paths.map { "(subpath \(lit($0)))" } + rx.map { "(regex #\"\($0)\")" }
        return "(version 1) (allow default) (deny file-read* file-write* \(rules.joined(separator: " ")))"
    }

    /// system.run 实际执行的参数：sandbox-exec 包 zsh，先用 ulimit 限 CPU 时间和单个文件大小（内存、进程数在 macOS 上限不了）
    static func sandboxed(_ cmd: String, blocked: [String]) -> (String, [String]) {
        let limited = "ulimit -t 3600; ulimit -f 16777216; " + cmd
        guard FileManager.default.isExecutableFile(atPath: "/usr/bin/sandbox-exec") else { return ("/bin/zsh", ["-lc", limited]) }
        return ("/usr/bin/sandbox-exec", ["-p", profile(blocked: blocked), "/bin/zsh", "-lc", limited])
    }

    /// 剪贴板类型里有密码管理器的隐藏 / 临时标记（1Password、Bitwarden、钥匙串等按 nspasteboard.org 约定写）就不读
    static let concealedTypes: Set<String> = ["org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType", "com.agilebits.onepassword"]
    static func concealedClipboard(_ types: [String]) -> Bool { types.contains { concealedTypes.contains($0) } }

    /// 系统认证窗（输登录密码、触控 ID 的那种）：往里打字一律交给用户
    static let authBundles: Set<String> = ["com.apple.SecurityAgent", "com.apple.LocalAuthentication.UIAgent", "com.apple.loginwindow",
                                           "com.apple.coreautha"]
    static func authWindow(bundleID: String?) -> Bool { authBundles.contains(bundleID ?? "") }

    /// 每次都先问的 App（DEC-125）：系统设置、钥匙串访问、「密码」App、系统认证窗、密码管理器（IngestDeny 同一份名单）
    static let sensitiveBundles: Set<String> = authBundles.union(["com.apple.systempreferences", "com.apple.Settings", "com.apple.keychainaccess",
                                                                  "com.apple.Passwords"])
    static let sensitiveNames = ["system settings", "system preferences", "系统设置", "系统偏好设置", "keychain access", "钥匙串访问", "passwords", "密码"]
    static func sensitiveApp(bundleID: String?, name: String?) -> Bool {
        if let b = bundleID, sensitiveBundles.contains(b) || IngestDeny.passwordManager(bundleID: b) { return true }
        let n = (name ?? "").lowercased().replacingOccurrences(of: " ", with: "")
        guard !n.isEmpty else { return false }
        if sensitiveNames.contains(where: { $0.replacingOccurrences(of: " ", with: "") == n }) { return true }
        return IngestDeny.passwordManagerMarks.contains { n.contains($0.replacingOccurrences(of: " ", with: "")) }
    }
}

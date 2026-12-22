// 壳的纯逻辑（无 UIKit）：给页面的会话（web/src/lib/bridge.ts StoredSession）、__PAM_NATIVE__、重连退避、文件地址白名单、应用锁何时锁。
import Foundation

enum Shell {
    /// iPhone 壳声明的能力（web bridge.ts ShellCap）。first_run：页面「扫码或粘贴加入链接 / 换一个入口」发 firstopen 回原生首次打开页；privacy_notice：设置 › 关于「内容会发到哪里」发 privacy.show 弹原生说明页
    static let capabilities = ["app_lock", "files", "custom_entry", "tab_order", "appearance", "share_code", "first_run", "privacy_notice"]

    /// 页面用的会话：名册去掉本机回环地址（iPhone 上的 127.0.0.1 不是用户的电脑）
    static func webSession(auth: AuthResult, roster: [RosterEntry], base: String, nodeID: String, now: Date = Date()) -> [String: Any] {
        ["access_token": auth.access, "refresh_token": auth.refresh, "expires_in": auth.expiresIn, "owner_id": auth.ownerID,
         "roster": roster.filter { !RosterEntry.isLoopback($0.url) }.map { e -> [String: Any] in
             var o: [String: Any] = ["core_id": e.core_id, "url": e.url, "priority": e.priority]
             if let k = e.kind { o["kind"] = k }
             return o
         },
         "base": base, "node_id": nodeID, "saved_at": Int(now.timeIntervalSince1970 * 1000)]
    }

    struct Native {
        var nodeID: String
        var displayName: String
        var session: [String: Any]?
        var app: [String: String]
        var theme: String
        var customEntry: [String: Any]?
        var tabOrder: [String]?
        var pendingShareCode: String?
    }

    /// window.__PAM_NATIVE__ 的 JSON
    static func nativeJSON(_ n: Native) -> String {
        var o: [String: Any] = [
            "platform": "ios", "node_id": n.nodeID, "display_name": n.displayName, "app": n.app, "theme": n.theme,
            "capabilities": capabilities,
        ]
        o["session"] = n.session ?? NSNull()
        o["custom_entry"] = n.customEntry ?? NSNull()
        o["tab_order"] = n.tabOrder ?? NSNull()
        o["pending_share_code"] = n.pendingShareCode ?? NSNull()
        return json(o)
    }

    /// 任意 JSON 值转成可直接嵌进 JS 的文本（U+2028 / U+2029 转义，避免老引擎当换行）
    static func json(_ v: Any) -> String {
        guard JSONSerialization.isValidJSONObject([v]),
              let d = try? JSONSerialization.data(withJSONObject: [v], options: [.sortedKeys]),
              var s = String(data: d, encoding: .utf8) else { return "null" }
        s.removeFirst(); s.removeLast()
        return s.replacingOccurrences(of: "\u{2028}", with: "\\u2028").replacingOccurrences(of: "\u{2029}", with: "\\u2029")
    }

    /// 重连等多久（同 macOS AppState.runLoop）：连上过再断的前一次立刻重连；连不上按 0.5 × 2^(n-1) 增长，封顶 15 s，10 次后 60 s
    static func backoff(failures: Int, drops: Int) -> TimeInterval {
        if failures == 0 { return drops <= 1 ? 0 : 0.5 }
        if failures <= 10 { return min(15, 0.5 * pow(2, Double(failures - 1))) }
        return 60
    }

    private static let allowedFile = try! NSRegularExpression(pattern: "^/v1/(artifacts/[^/]+/(file|member)|files/[^/]+(/member)?|exports/[^/]+)$")

    /// file.open 只认 http(s) 的 /v1/artifacts/{id}/file|member、/v1/files/{id}[/member]、/v1/exports/{id}
    static func allowedFileURL(_ s: String?) -> URL? {
        guard let s, let url = URL(string: s), let scheme = url.scheme?.lowercased(), ["http", "https"].contains(scheme) else { return nil }
        let p = url.path
        return allowedFile.firstMatch(in: p, range: NSRange(p.startIndex..., in: p)) != nil ? url : nil
    }

    /// 文件名 / 缓存目录名：去掉路径分隔，空的和 . / .. 换成 file，最长 120 字
    static func safeName(_ s: String) -> String {
        let t = s.replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: ":", with: "_").trimmingCharacters(in: .whitespaces)
        return String((t.isEmpty || t == "." || t == "..") ? "file" : t.prefix(120))
    }

    /// 下载失败的原因（web fileFetch.ts Reason）
    static func fileFailReason(status: Int) -> String {
        status == 401 || status == 403 ? "auth" : status == 404 ? "gone" : status >= 500 ? "network" : "other"
    }

    /// 页面里点的链接：Core 自己的页面留在壳里，其余（外部网站、mailto、tel）交系统打开
    static func isExternal(_ url: URL, pageBase: String?) -> Bool {
        guard let scheme = url.scheme?.lowercased() else { return false }
        if ["about", "data", "blob", "javascript"].contains(scheme) { return false }
        guard scheme == "http" || scheme == "https" else { return true }
        guard let b = pageBase.flatMap(URL.init(string:)) else { return true }
        return !(url.host?.lowercased() == b.host?.lowercased() && url.port == b.port && url.scheme?.lowercased() == b.scheme?.lowercased())
    }
}

/// 应用锁（同 macOS AppLock：0 / 60 / 300 / 900 秒，默认 900；冷启动必锁）
enum AppLockPolicy {
    static let afterOptions = [0, 60, 300, 900]
    static let afterDefault = 900
    static func normalized(_ v: Int?) -> Int { v.map { afterOptions.contains($0) ? $0 : afterDefault } ?? afterDefault }
    /// 回到前台时要不要锁：离开时刻为 nil（冷启动）也锁
    static func shouldLock(enabled: Bool, afterS: Int, leftAt: Date?, now: Date) -> Bool {
        guard enabled else { return false }
        guard let l = leftAt else { return true }
        return now.timeIntervalSince(l) >= TimeInterval(afterS)
    }
}

import Foundation

/// 顶层文档和原生桥只属于包内入口。Core 只提供连接，不参与页面来源判定。
enum ShellTrust {
    static func isBundledPage(_ url: URL?) -> Bool {
        guard let url else { return false }
        return url.scheme?.lowercased() == "app" && url.host?.lowercased() == "familiar"
            && url.user == nil && url.password == nil && url.port == nil
    }

    static func isEntry(_ url: URL?) -> Bool {
        isBundledPage(url) && url?.path == "/index.html"
    }

    /// loadHTMLString(baseURL: nil) 的错误面板只能复制日志或重试，不能接收会话。
    static func isOwnPage(_ url: URL?) -> Bool {
        guard let url else { return false }
        return url.absoluteString.isEmpty || url.absoluteString == "about:blank"
    }

    static func allowsMessage(_ type: String?, from url: URL?, showingError: Bool) -> Bool {
        if showingError { return isOwnPage(url) && (type == "reload" || type == "copy_log") }
        return isEntry(url)
    }

    /// CSP 只取明确的 Core 来源，去掉路径、参数和 fragment，不接受通配符。
    static func mediaOrigin(_ value: String) -> String? {
        guard var parts = URLComponents(string: value), let scheme = parts.scheme?.lowercased(),
              ["http", "https"].contains(scheme), let host = parts.host, !host.isEmpty,
              host.range(of: #"^[a-zA-Z0-9.\[\]:_-]+$"#, options: .regularExpression) != nil,
              parts.user == nil, parts.password == nil, !parts.path.hasPrefix("/h/") else { return nil }
        parts.path = ""
        parts.query = nil
        parts.fragment = nil
        return parts.string
    }

    static func nativeAssignment(json: String) -> String {
        "if (location.protocol === \"app:\" && location.host === \"familiar\" && location.pathname === \"/index.html\" && !location.username && !location.password) { window.__PAM_NATIVE__ = \(json); }"
    }
}

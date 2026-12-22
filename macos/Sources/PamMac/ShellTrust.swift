import Foundation

/// 壳里「这个页面可不可信」只有这一处判定：导航、页面桥、注入 __PAM_NATIVE__、往页面推消息都只调它。
/// 可信来源只有三种：当前入口（scheme + host + port 与 loadedBase 一致，按解析后的 URL 比，
/// `https://entry@evil.example/` 这种把入口写进用户名的地址不算）、壳自己的包内页（`app://familiar/*`，P14/P7 统一首屏），
/// 以及留作兜底的 about:blank（旧版 loadHTMLString 页面；兜底页已退役，判定留着不影响新页面）。
/// 以前导航一律放行、桥只看是不是主页面、注入和推送不看来源：主页面被带到别的网站后，那个网站能读到访问令牌和刷新令牌、能发桥消息。
/// 子页面（iframe：网页产物、网页卡、嵌入视频）不在这里判，桥另外要求主页面，iframe 本来碰不到注入和推送。
enum ShellTrust {
    static func trusted(_ url: URL?, base: String?) -> Bool {
        if isOwnPage(url) || isBundledPage(url) { return true }
        guard let url, let base, let baseURL = URL(string: base),
              let pageOrigin = origin(of: url), let entryOrigin = origin(of: baseURL) else { return false }
        return pageOrigin == entryOrigin
    }

    /// 壳自己的兜底页：loadHTMLString(baseURL: nil) 加载后地址是 about:blank（有的 WebKit 版本给空地址）
    static func isOwnPage(_ url: URL?) -> Bool {
        guard let url else { return false }
        let text = url.absoluteString
        return text.isEmpty || text == "about:blank"
    }

    /// 壳自己的包内页（P14/P7）：`app://familiar/*`，由 AppSchemeHandler 从 Bundle 里的 Core/web 供源。
    /// 只认这一个 scheme + host（与 Electron 的 `app://familiar/index.html` 同一口径），别的 app:// host 不信。
    static func isBundledPage(_ url: URL?) -> Bool {
        guard let url, url.scheme?.lowercased() == "app", url.host?.lowercased() == "familiar" else { return false }
        return true
    }

    /// 与页面里 location.origin 同一写法（默认端口省略、IPv6 带方括号），注入脚本用它比对；非 http(s) 为 nil
    static func origin(of url: URL) -> String? {
        guard let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let rawHost = url.host?.lowercased(), !rawHost.isEmpty else { return nil }
        let host = rawHost.contains(":") ? "[\(rawHost)]" : rawHost
        let defaultPort = scheme == "https" ? 443 : 80
        guard let port = url.port, port != defaultPort else { return "\(scheme)://\(host)" }
        return "\(scheme)://\(host):\(port)"
    }

    /// 注入脚本里的 __PAM_NATIVE__ 赋值：只有页面来源等于当前入口时才赋值。导航已经挡住外站，这一句是兜底；
    /// 入口还没定（base 为 nil）时不注入令牌。包内首屏（`app://familiar`）那份壳身份不走这里：
    /// WebView 另用一条只认 app:// 来源的注入脚本（bundledNativeScript），免得 http(s) 页面趁机拿到身份。
    static func nativeAssignment(json: String, base: String?) -> String {
        guard let base, let baseURL = URL(string: base), let entryOrigin = origin(of: baseURL),
              let quoted = try? JSONSerialization.data(withJSONObject: entryOrigin, options: [.fragmentsAllowed, .withoutEscapingSlashes]) else { return "" }
        return "if (location.origin === \(String(decoding: quoted, as: UTF8.self))) { window.__PAM_NATIVE__ = \(json); }"
    }
}

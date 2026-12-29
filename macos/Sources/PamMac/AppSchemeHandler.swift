// 包内前端（`app://familiar/*`）的唯一供源（P14 / P7）：与 Electron 的 `protocol.handle('app')`（windows/src/main.ts）同构。
//
// 为什么要它：Mac 以前的首屏是 SwiftUI 原生画的（FirstOpenView），与 Windows / Linux 的 web/src/components/FirstOpen.tsx
// 长得不一样，于是同一件「设置你的 Agent Computer」在三端是三套东西、修一处漏两处。现在包内网页只从
// `Bundle.main/Resources/Core/web/`（build_app.sh → package_core.sh 装的同一份 web/dist）供，Mac 加载
// `app://familiar/index.html` 就与 Win/Linux 复用同一份首屏、同一套文案、同一套 3 步进度。
//
// 安全口径（这是把本机文件交给网页的唯一入口，四条都必须成立）：
//   1. 只认 `app` + `familiar`（别的 host / 别的 scheme 一律 404，不做「任意 scheme 映射到磁盘」）；
//   2. 路径先整体百分号解码再判：`..` / `.` 段、绝对路径、盘符、反斜杠、NUL 一律拒绝（编码过的 `%2e%2e` 也落在这条）；
//   3. 解析符号链接之后仍必须落在 web 根目录里（包内被塞进指向 `~/.ssh` 的软链也逃不出去）；
//   4. 只供普通文件（目录、设备、FIFO 都不供），并且总是给出明确 MIME + 一份合理的 CSP。
// 不供 ANY / 不做目录列表：请求的路径不存在就是 404，无扩展名的路径回落到 index.html（hash 路由的 SPA 入口）。
import Foundation
import UniformTypeIdentifiers
import WebKit

/// `app://familiar/<相对路径>` → `Bundle.main/Resources/Core/web/<相对路径>`（只读、同步读小文件）。
final class AppSchemeHandler: NSObject, WKURLSchemeHandler {
    /// 与 Electron 完全一致的 scheme / host（契约 §3：统一入口 URL `app://familiar/index.html`）
    static let scheme = "app"
    static let host = "familiar"
    static let entry = "index.html"

    /// 包内前端根目录（build_app.sh → package_core.sh 把 web/dist(-en)(-nogroup) 装成 Resources/Core/web）
    static var root: URL? {
        guard let res = Bundle.main.resourceURL else { return nil }
        return res.appendingPathComponent("Core/web", isDirectory: true)
    }

    /// 包内前端在不在（index.html 必须存在）：不在时 WebView 只显示诚实的错误面板，不假装首屏
    static var isReady: Bool {
        guard let r = root else { return false }
        var isDir: ObjCBool = false
        return FileManager.default.fileExists(atPath: r.appendingPathComponent(entry).path, isDirectory: &isDir) && !isDir.boolValue
    }

    static var entryURL: URL { URL(string: "\(scheme)://\(host)/\(entry)")! }

    /// 一条请求的结果（纯数据，测试直接比）
    struct Reply {
        let status: Int
        let headers: [String: String]
        let body: Data
    }

    var coreURLs: [String] = []
    /// 连接 / 切换 Core 后实时提供允许的来源；设置后优先于 coreURLs（不冻结首启时的快照）
    var coreURLsProvider: (() -> [String])?
    var missingScript = false
    private let mutex = NSLock()
    private var stopped: Set<ObjectIdentifier> = []

    // MARK: WKURLSchemeHandler

    func webView(_ webView: WKWebView, start urlSchemeTask: WKURLSchemeTask) {
        let url = urlSchemeTask.request.url
        let reply = Self.reply(for: url, coreURLs: coreURLsProvider?() ?? coreURLs)
        if reply.status == 404, let url, url.path.hasPrefix("/assets/"), ["js", "mjs"].contains(url.pathExtension) {
            missingScript = true
        }
        // WebKit 可能在 stop 之后还走到这里：已经停掉的 task 再回调会抛异常
        mutex.lock()
        let dead = stopped.contains(ObjectIdentifier(urlSchemeTask))
        mutex.unlock()
        guard !dead else { return }
        let response = HTTPURLResponse(url: urlSchemeTask.request.url ?? Self.entryURL, statusCode: reply.status,
                                       httpVersion: "HTTP/1.1", headerFields: reply.headers)!
        urlSchemeTask.didReceive(response)
        if !reply.body.isEmpty { urlSchemeTask.didReceive(reply.body) }
        urlSchemeTask.didFinish()
    }

    func webView(_ webView: WKWebView, stop urlSchemeTask: WKURLSchemeTask) {
        mutex.lock()
        stopped.insert(ObjectIdentifier(urlSchemeTask))
        mutex.unlock()
    }

    // MARK: 供源（纯函数，单测直接调）

    /// 请求 → 回包：只认 app://familiar，路径过三道闸（解码后的段、真实路径前缀、普通文件），再补 MIME / CSP / 缓存头
    static func reply(for url: URL?, root: URL? = AppSchemeHandler.root, coreURLs: [String] = []) -> Reply {
        guard let url, ShellTrust.isBundledPage(url) else {
            return plain(404, "not found")
        }
        guard let root, isDirectory(root) else { return plain(404, "web assets missing") }
        // 路径不存在时只有「无扩展名」的才回落到入口页（hash 路由页面自己处理路径）；缺的静态资源是真 404，
        // 不能拿 index.html 顶上去 —— 那会让 <script> 拿到 text/html，报的错比 404 还难查
        let file = resolve(path: url.path, root: root)
            ?? ((url.path as NSString).pathExtension.isEmpty ? resolve(path: "/" + entry, root: root) : nil)
        guard let file else { return plain(404, "not found") }
        guard let data = try? Data(contentsOf: file, options: .mappedIfSafe) else { return plain(404, "not found") }
        let ext = file.pathExtension.lowercased()
        var headers: [String: String] = [
            "Content-Type": mimeType(forExtension: ext),
            "Content-Length": String(data.count),
            "Cache-Control": cacheControl(for: file, root: root),
            // 包内页只由本机壳供：不嗅探、不外带 Referer；脚本可走包内、内联卡片与 blob AudioWorklet，媒体 / 帧还可来自当前 Core 名册
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        ]
        if ext == "html" || ext == "htm" { headers["Content-Security-Policy"] = contentSecurityPolicy(coreURLs: coreURLs) }
        return Reply(status: 200, headers: headers, body: data)
    }

    /// 请求路径 → 磁盘上的普通文件（nil = 拒了 / 不存在）
    static func resolve(path rawPath: String, root: URL) -> URL? {
        // 先整体解码：`%2e%2e%2f` 这种编码过的穿越必须和明文 `../` 一样被拦住
        let decoded = rawPath.removingPercentEncoding ?? rawPath
        guard !decoded.contains("\0") else { return nil }
        var rel = decoded
        while rel.hasPrefix("/") { rel.removeFirst() }
        if rel.isEmpty { rel = entry }
        // 绝对路径 / 盘符 / 反斜杠 / 空段以外的异常写法一律不是「包内相对路径」
        if rel.contains("\\") || rel.contains(":") { return nil }
        let parts = rel.split(separator: "/", omittingEmptySubsequences: true).map(String.init)
        guard !parts.isEmpty, !parts.contains(".."), !parts.contains(".") else { return nil }
        let base = realPath(root)
        guard isDirectory(root) else { return nil }
        let candidate = parts.reduce(root) { $0.appendingPathComponent($1) }
        let real = realPath(candidate)
        // 解析符号链接之后仍须在根目录里：包内塞一条指向别处的软链也逃不出去
        guard real.path == base.path || real.path.hasPrefix(base.path.hasSuffix("/") ? base.path : base.path + "/") else { return nil }
        guard isRegularFile(candidate) else { return nil }
        return candidate
    }

    /// 包内文件的 MIME：先按扩展名给最常用的那几个（带 charset，免得 WebKit 猜成 GBK），其余交系统 UTType
    static func mimeType(forExtension ext: String) -> String {
        switch ext.lowercased() {
        case "html", "htm": return "text/html; charset=utf-8"
        case "js", "mjs": return "text/javascript; charset=utf-8"
        case "css": return "text/css; charset=utf-8"
        case "json", "map": return "application/json; charset=utf-8"
        case "webmanifest": return "application/manifest+json; charset=utf-8"
        case "txt", "log": return "text/plain; charset=utf-8"
        case "svg": return "image/svg+xml"
        case "png": return "image/png"
        case "jpg", "jpeg": return "image/jpeg"
        case "gif": return "image/gif"
        case "webp": return "image/webp"
        case "avif": return "image/avif"
        case "ico": return "image/x-icon"
        case "woff": return "font/woff"
        case "woff2": return "font/woff2"
        case "ttf": return "font/ttf"
        case "otf": return "font/otf"
        case "wasm": return "application/wasm"
        case "mp4": return "video/mp4"
        case "webm": return "video/webm"
        case "mp3": return "audio/mpeg"
        case "wav": return "audio/wav"
        case "pdf": return "application/pdf"
        default: break
        }
        return UTType(filenameExtension: ext.lowercased())?.preferredMIMEType ?? "application/octet-stream"
    }

    /// 仅 Vite 的带哈希 assets 可长期缓存。入口和 mili 图集使用固定路径，升级后需要重新读取。
    static func cacheControl(for file: URL, root: URL) -> String {
        let assetRoot = root.appendingPathComponent("assets", isDirectory: true)
        return file.path.hasPrefix(assetRoot.path + "/") ? "public, max-age=31536000, immutable" : "no-cache"
    }

    /// LAN 上的带票图片、音视频和预览帧可读取 Core。Relay 走 Web 隧道后使用 blob:。
    /// html_widget / wrapped.html 卡片需要内联脚本与 blob: AudioWorklet；Feed 的 B 站播放器走 https://player.bilibili.com。
    static func contentSecurityPolicy(coreURLs: [String]) -> String {
        let origins = Set(coreURLs.compactMap(ShellTrust.mediaOrigin)).sorted()
        let media = (["'self'", "data:", "blob:"] + origins).joined(separator: " ")
        return [
            "default-src 'self'",
            "script-src 'self' 'unsafe-inline' blob:",
            "style-src 'self' 'unsafe-inline'",
            "img-src \(media)",
            "media-src \(media)",
            "font-src 'self' data:",
            "connect-src 'self' http: https: ws: wss:",
            "frame-src \(media) https://player.bilibili.com",
            "worker-src 'self' blob:",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
        ].joined(separator: "; ")
    }

    // MARK: 小工具

    private static func plain(_ status: Int, _ text: String) -> Reply {
        let body = Data(text.utf8)
        return Reply(status: status, headers: ["Content-Type": "text/plain; charset=utf-8", "Content-Length": String(body.count),
                                              "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"], body: body)
    }

    private static func realPath(_ url: URL) -> URL {
        url.resolvingSymlinksInPath().standardizedFileURL
    }

    private static func isDirectory(_ url: URL) -> Bool {
        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir) else { return false }
        return isDir.boolValue
    }

    private static func isRegularFile(_ url: URL) -> Bool {
        guard let v = try? url.resourceValues(forKeys: [.isRegularFileKey, .isDirectoryKey, .isSymbolicLinkKey]) else { return false }
        guard v.isSymbolicLink != true, v.isDirectory != true else { return false }
        return v.isRegularFile == true
    }
}

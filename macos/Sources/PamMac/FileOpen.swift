// 文件卡 / 附件 / 压缩包成员 / 预览页 ⋯ 的“打开 / 快速查看 / 存到下载 / 在 Finder 中显示 / 分享”（media-file-render MFR-04、media-file-packages MF-11 / MF-13，Muse 未取证，自定最简做法）。
// 页面发 file.open {mode: open|quicklook|share|save|reveal, url, name, key, anchor?}：下载到 ~/Library/Caches/<bundle>/files/<key>/<name>（同 key 已下载就复用），
// 带隔离属性（Gatekeeper 照常把关），按 50 ms 节流回推 pamNative.fileEvent({key, percent})；再交 NSWorkspace.open / QLPreviewPanel / NSSharingServicePicker，
// save 复制到 ~/Downloads（重名加 (n)，不自动跳 Finder），reveal = save 后在 Finder 里选中。回 {ok, path?} 或 {ok:false, reason: auth|gone|size|network|noapp|other}。
// file.reveal {path}：只认本次运行里 save 过的路径。file.drag {url, name, key}：从文件卡拖到 Finder / 桌面（NSFilePromiseProvider，松手后才下载写入，实机未验证）。
// 只认主框架发的消息、只认 http(s) 的 /v1/artifacts/{id}/file|member、/v1/files/{id}[/member]、/v1/exports/{id}
// （含 Relay 的 /h/<host_id>/v1/... 前缀）；产物 HTML 的 iframe 调不动，也不能借它下载任意地址。
// 鉴权（W5-T3 统一传输桥）：不再读页面 headers / Authorization，也不自己起 URLSession+Tunnel 逻辑；
// 所有路径统一走 ShellTransportBridge.httpFetch → CoreClient.http，用原生会话当前的 Bearer 令牌（本机核另带 X-Pam-Local），
// /v1/... 与 /h/<id>/v1/... 走同一条 Noise / 中继 / 直连路径（P0-3 / 零分叉）。
import AppKit
import QuickLookUI
import UniformTypeIdentifiers
import WebKit

@MainActor
final class FileOpen: NSObject, QLPreviewPanelDataSource {
    static let shared = FileOpen()
    private var previewURL: URL?
    private var running: [String: Task<URL, Error>] = [:]
    private var saved: [String: URL] = [:]  // 缓存路径 → 存到“下载”后的路径（reveal 复用，不重复复制）
    private var savedPaths = Set<String>()
    private var progressAt: [String: Date] = [:]
    weak var web: WKWebView?
    /// 统一传输桥（CoreWebView.Coordinator / ShellTransportBridge 注入）；FileOpen 不再有独立的鉴权 / 隧道实现。
    weak var transport: ShellTransportBridge?

    enum Fail: Error { case auth, gone, size, network, other
        var reason: String { switch self { case .auth: "auth"; case .gone: "gone"; case .size: "size"; case .network: "network"; case .other: "other" } }
        var asCoreError: CoreHTTPError {
            switch self {
            case .auth: return .status(401)
            case .gone: return .status(404)
            case .size: return .size
            case .network: return .network
            case .other: return .other("file_open_failed")
            }
        }
    }

    private static let allowed = try! NSRegularExpression(pattern: "^(?:/h/[A-Za-z0-9_-]{8,})?/v1/(artifacts/[^/]+/(?:file|member)|files/[^/]+(?:/member)?|exports/[^/]+)$")

    /// 文件 URL 校验：http(s)、无 userinfo、无令牌 / 加入口令查询或片段、路径无点段 / 编码分隔符 / 反斜杠，
    /// 且命中文件路径白名单；保留 ticket 查询但绝不把 bearer 拼进 URL。
    private static func validFileURL(_ s: String) -> URL? {
        guard let url = URL(string: s), let scheme = url.scheme?.lowercased(), ["http", "https"].contains(scheme),
              url.user == nil, url.password == nil,
              let comps = URLComponents(url: url, resolvingAgainstBaseURL: false),
              !CoreClient.componentsHaveForbiddenAuth(comps),
              CoreClient.safeHTTPPath(comps.percentEncodedPath), CoreClient.safeHTTPPath(comps.path) else { return nil }
        let path = comps.path
        guard Self.allowed.firstMatch(in: path, range: NSRange(path.startIndex..., in: path)) != nil else { return nil }
        return url
    }

    /// 桥入口：body = 页面消息（只接受路径白名单；不转发 / 不信任页面给的 Authorization）
    func handle(_ body: [String: Any], frame: WKFrameInfo, web: WKWebView?) async -> [String: Any] {
        guard frame.isMainFrame, let s = body["url"] as? String, let url = Self.validFileURL(s) else {
            return ["ok": false, "reason": "other"]
        }
        self.web = web
        let name = Self.safe(body["name"] as? String ?? url.lastPathComponent)
        let key = Self.safe(body["key"] as? String ?? url.path)
        let file: URL
        do {
            file = try await fetch(path: url.absoluteString, name: name, key: key) { [weak self] pct in self?.progress(key, pct) }
        } catch {
            return ["ok": false, "reason": Self.reason(for: error)]
        }
        switch body["mode"] as? String {
        case "quicklook":
            previewURL = file
            guard let p = QLPreviewPanel.shared() else { return ["ok": false, "reason": "other"] }
            p.dataSource = self
            p.reloadData()
            p.makeKeyAndOrderFront(nil)
        case "share":
            guard let web else { return ["ok": false, "reason": "other"] }
            let a = body["anchor"] as? [String: Double] ?? [:]
            // web 坐标是视口左上原点；WKWebView 在 macOS 上 isFlipped = true，直接用
            let r = NSRect(x: a["x"] ?? web.bounds.midX, y: a["y"] ?? 0, width: a["w"] ?? 1, height: a["h"] ?? 1)
            NSSharingServicePicker(items: [file]).show(relativeTo: r, of: web, preferredEdge: .minY)
        case "save", "reveal":
            guard let out = save(file) else { return ["ok": false, "reason": "other"] }
            if body["mode"] as? String == "reveal" { NSWorkspace.shared.activateFileViewerSelecting([out]) }
            return ["ok": true, "path": out.path]
        default:
            // 没有能打开这种文件的应用：交给页面提示“这台 Mac 上没有能打开 {类型} 的应用”，给“在 Finder 中显示”
            guard NSWorkspace.shared.urlForApplication(toOpen: file) != nil else { return ["ok": false, "reason": "noapp"] }
            return NSWorkspace.shared.open(file) ? ["ok": true] : ["ok": false, "reason": "other"]
        }
        return ["ok": true]
    }

    private var drag: FileDrag?  // NSFilePromiseProvider 的 delegate 是弱引用：留到下一次拖动

    /// file.drag：页面在 dragstart 里 preventDefault 后发来；用当前的鼠标拖动事件起一个原生拖动会话，拖出去的是文件承诺
    func beginDrag(_ body: [String: Any], frame: WKFrameInfo, web: WKWebView?) -> Bool {
        guard frame.isMainFrame, let web, let ev = NSApp.currentEvent, [.leftMouseDragged, .leftMouseDown].contains(ev.type),
              let s = body["url"] as? String, let url = Self.validFileURL(s) else { return false }
        let name = Self.safe(body["name"] as? String ?? url.lastPathComponent)
        let key = Self.safe(body["key"] as? String ?? url.path)
        let type = UTType(filenameExtension: (name as NSString).pathExtension) ?? .data
        let d = FileDrag(url: url, name: name, key: key)
        drag = d
        let item = NSDraggingItem(pasteboardWriter: NSFilePromiseProvider(fileType: type.identifier, delegate: d))
        let icon = NSWorkspace.shared.icon(for: type)
        icon.size = NSSize(width: 48, height: 48)
        let pt = web.convert(ev.locationInWindow, from: nil)
        item.setDraggingFrame(NSRect(x: pt.x - 24, y: pt.y - 24, width: 48, height: 48), contents: icon)
        web.beginDraggingSession(with: [item], event: ev, source: d)
        return true
    }

    /// 拖动松手后写文件：先下到缓存（同 fetch），再复制到目标位置
    func write(_ url: URL, name: String, key: String, to dest: URL) async throws {
        let f = try await fetch(path: url.absoluteString, name: name, key: key) { _ in }
        try FileManager.default.copyItem(at: f, to: dest)
    }

    /// file.reveal {path}：在 Finder 里选中之前存到“下载”的文件
    func reveal(_ body: [String: Any], frame: WKFrameInfo) -> Bool {
        guard frame.isMainFrame, let p = body["path"] as? String, savedPaths.contains(p), FileManager.default.fileExists(atPath: p) else { return false }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: p)])
        return true
    }

    /// file.evict {ids}：Core 删了这些附件（files.deleted），缓存里 files/<file_id>-<mtime>/ 一起删；存到“下载”的不动
    func evict(_ body: [String: Any], frame: WKFrameInfo) -> Bool {
        guard frame.isMainFrame, let ids = body["ids"] as? [String] else { return false }
        let fm = FileManager.default
        let root = fm.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appendingPathComponent(Bundle.main.bundleIdentifier ?? "PamMac").appendingPathComponent("files")
        let names = (try? fm.contentsOfDirectory(atPath: root.path)) ?? []
        for id in ids where !id.isEmpty && id.range(of: "^[A-Za-z0-9_-]{1,64}$", options: .regularExpression) != nil {
            for n in names where n == id || n.hasPrefix(id + "-") { try? fm.removeItem(at: root.appendingPathComponent(n)) }
        }
        return true
    }

    /// 复制到 ~/Downloads（重名加 (1)…，规则同 WebView.swift 的 WKDownload）；同一个缓存文件只复制一次
    private func save(_ file: URL) -> URL? {
        let fm = FileManager.default
        if let s = saved[file.path], fm.fileExists(atPath: s.path) { return s }
        guard let dir = fm.urls(for: .downloadsDirectory, in: .userDomainMask).first else { return nil }
        let name = file.lastPathComponent
        let base = (name as NSString).deletingPathExtension, ext = (name as NSString).pathExtension
        var out = dir.appendingPathComponent(name)
        var n = 1
        while fm.fileExists(atPath: out.path) {
            out = dir.appendingPathComponent(ext.isEmpty ? "\(base) (\(n))" : "\(base) (\(n)).\(ext)")
            n += 1
        }
        guard (try? fm.copyItem(at: file, to: out)) != nil else { return nil }
        saved[file.path] = out
        savedPaths.insert(out.path)
        return out
    }

    private static func safe(_ s: String) -> String {
        let t = s.replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: ":", with: "_").trimmingCharacters(in: .whitespaces)
        return String((t.isEmpty || t == "." || t == "..") ? "file" : t.prefix(120))
    }

    private static func reason(for error: Error) -> String {
        if let e = error as? CoreHTTPError {
            switch e {
            case .status(let s):
                return s == 401 || s == 403 ? "auth" : s == 404 ? "gone" : s >= 500 ? "network" : "other"
            case .size: return "size"
            case .network, .offline, .cancelled: return "network"
            case .other: return "other"
            }
        }
        if let e = error as? Fail { return e.reason }
        if error is URLError { return "network" }
        return "other"
    }

    private func progress(_ key: String, _ pct: Double) {
        let now = Date()
        if pct < 1, let last = progressAt[key], now.timeIntervalSince(last) < 0.05 { return }
        progressAt[key] = now
        let k = String(data: (try? JSONSerialization.data(withJSONObject: [key])) ?? Data(), encoding: .utf8) ?? "[\"\"]"
        web?.evaluateJavaScript("window.pamNative && window.pamNative.fileEvent && window.pamNative.fileEvent({key: \(k)[0], percent: \(Int(pct * 100))});")
    }

    /// 经统一传输桥下载到缓存；同 key 同名已存在就直接用（key 带 mtime，产物改写后换新）；同一文件同时只下一次。
    /// 鉴权来自原生当前会话（ShellTransportBridge.httpFetch → CoreClient.http），不接受页面给的 Authorization。
    func fetch(path: String, name: String, key: String, progress: @escaping (Double) -> Void) async throws -> URL {
        let fm = FileManager.default
        let dir = fm.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appendingPathComponent(Bundle.main.bundleIdentifier ?? "PamMac").appendingPathComponent("files").appendingPathComponent(key)
        let out = dir.appendingPathComponent(name)
        if let n = try? out.resourceValues(forKeys: [.fileSizeKey]).fileSize, n > 0 { return out }
        if let t = running[out.path] { return try await t.value }
        let t = Task<URL, Error> { @MainActor in
            guard let bridge = self.transport else { throw CoreHTTPError.offline }
            let tmp = try await bridge.httpFetch(path: path, key: key, headers: nil, progress: progress)
            defer { try? FileManager.default.removeItem(at: tmp) }
            try fm.createDirectory(at: dir, withIntermediateDirectories: true)
            let part = dir.appendingPathComponent(".\(name).\(UUID().uuidString).part")
            try? fm.removeItem(at: part)
            try fm.moveItem(at: tmp, to: part)
            try? fm.removeItem(at: out)
            try fm.moveItem(at: part, to: out)
            var v = URLResourceValues()
            v.quarantineProperties = [kLSQuarantineTypeKey as String: kLSQuarantineTypeWebDownload, kLSQuarantineAgentNameKey as String: appTitle]
            var o = out
            try? o.setResourceValues(v)
            return out
        }
        running[out.path] = t
        defer { running[out.path] = nil }
        return try await t.value
    }

    nonisolated func numberOfPreviewItems(in panel: QLPreviewPanel!) -> Int { MainActor.assumeIsolated { previewURL == nil ? 0 : 1 } }
    nonisolated func previewPanel(_ panel: QLPreviewPanel!, previewItemAt index: Int) -> QLPreviewItem! {
        MainActor.assumeIsolated { previewURL as NSURL? }
    }
}

/// 拖出文件（MF-13）：文件承诺 + 拖动源；只给“拷贝”
final class FileDrag: NSObject, NSFilePromiseProviderDelegate, NSDraggingSource {
    let url: URL, name: String, key: String
    init(url: URL, name: String, key: String) { self.url = url; self.name = name; self.key = key }
    func filePromiseProvider(_ p: NSFilePromiseProvider, fileNameForType fileType: String) -> String { name }
    func filePromiseProvider(_ p: NSFilePromiseProvider, writePromiseTo dest: URL, completionHandler: @escaping (Error?) -> Void) {
        let (u, n, k) = (url, name, key)
        Task { @MainActor in
            do { try await FileOpen.shared.write(u, name: n, key: k, to: dest); completionHandler(nil) } catch { completionHandler(error) }
        }
    }
    func draggingSession(_ s: NSDraggingSession, sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation { .copy }
}

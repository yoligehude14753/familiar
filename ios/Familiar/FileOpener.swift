// 文件卡 / 附件 / 产物的「打开 / 快速查看 / 存储 / 分享」（同 macOS FileOpen.swift 的 file.open）：
// 下载到 Caches/files/<key>/<name>（同 key 已下载就复用），按 50 ms 节流回推 pamNative.fileEvent({key, percent})；
// open / quicklook / reveal 用 QuickLook 预览，save / share 弹系统分享面板（里面有「存储到文件」）。
// 只认主框架、只认 Shell.allowedFileURL 那几类 Core 地址。回 {ok} 或 {ok:false, reason: auth|gone|size|network|other}。
import QuickLook
import UIKit
import WebKit

@MainActor
final class FileOpener: NSObject, QLPreviewControllerDataSource {
    static let shared = FileOpener()
    private var previewURL: URL?
    private var running: [String: Task<URL, Error>] = [:]
    private weak var web: WKWebView?

    enum Fail: Error { case auth, gone, size, network, other }

    func handle(_ body: [String: Any], web: WKWebView) async -> [String: Any] {
        guard let url = Shell.allowedFileURL(body["url"] as? String) else { return ["ok": false, "reason": "other"] }
        self.web = web
        let name = Shell.safeName(body["name"] as? String ?? url.lastPathComponent)
        let key = Shell.safeName(body["key"] as? String ?? url.path)
        let file: URL
        do { file = try await fetch(url, name: name, key: key) } catch {
            let reason: String
            switch error as? Fail {
            case .auth: reason = "auth"
            case .gone: reason = "gone"
            case .size: reason = "size"
            case .other: reason = "other"
            default: reason = "network"
            }
            return ["ok": false, "reason": reason]
        }
        switch body["mode"] as? String {
        case "save", "share":
            _ = await Share.present([file], from: web)
        default:
            guard let top = TopVC.get() else { return ["ok": false, "reason": "other"] }
            previewURL = file
            let ql = QLPreviewController()
            ql.dataSource = self
            top.present(ql, animated: true)
        }
        return ["ok": true]
    }

    nonisolated func numberOfPreviewItems(in controller: QLPreviewController) -> Int { 1 }
    nonisolated func previewController(_ controller: QLPreviewController, previewItemAt index: Int) -> QLPreviewItem {
        MainActor.assumeIsolated { (previewURL ?? URL(fileURLWithPath: "/dev/null")) as NSURL }
    }

    private func progress(_ key: String, _ pct: Double) {
        web?.evaluateJavaScript("window.pamNative && window.pamNative.fileEvent && window.pamNative.fileEvent({key: \(Shell.json(key)), percent: \(Int(pct * 100))});")
    }

    private func fetch(_ url: URL, name: String, key: String) async throws -> URL {
        let fm = FileManager.default
        let dir = fm.urls(for: .cachesDirectory, in: .userDomainMask)[0].appendingPathComponent("files").appendingPathComponent(key)
        let out = dir.appendingPathComponent(name)
        if let n = try? out.resourceValues(forKeys: [.fileSizeKey]).fileSize, n > 0 { return out }
        if let t = running[out.path] { return try await t.value }
        let t = Task<URL, Error> { @MainActor in
            let (tmp, resp): (URL, URLResponse) = try await withCheckedThrowingContinuation { cont in
                var obs: NSKeyValueObservation?
                let task = URLSession.shared.downloadTask(with: url) { tmp, resp, err in
                    obs?.invalidate(); obs = nil
                    if let err { cont.resume(throwing: err is URLError ? Fail.network : Fail.other); return }
                    guard let tmp, let resp else { cont.resume(throwing: Fail.other); return }
                    let keep = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".part")
                    do { try FileManager.default.moveItem(at: tmp, to: keep); cont.resume(returning: (keep, resp)) } catch { cont.resume(throwing: Fail.other) }
                }
                var last = Date.distantPast
                obs = task.progress.observe(\.fractionCompleted) { p, _ in
                    let now = Date()
                    guard now.timeIntervalSince(last) >= 0.05 else { return }
                    last = now
                    let f = p.fractionCompleted
                    Task { @MainActor in self.progress(key, f) }
                }
                task.resume()
            }
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else {
                try? fm.removeItem(at: tmp)
                switch Shell.fileFailReason(status: code) {
                case "auth": throw Fail.auth
                case "gone": throw Fail.gone
                case "network": throw Fail.network
                default: throw Fail.other
                }
            }
            let got = (try? tmp.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
            if resp.expectedContentLength > 0, Int64(got) != resp.expectedContentLength { try? fm.removeItem(at: tmp); throw Fail.size }
            try fm.createDirectory(at: dir, withIntermediateDirectories: true)
            try? fm.removeItem(at: out)
            try fm.moveItem(at: tmp, to: out)
            return out
        }
        running[out.path] = t
        defer { running[out.path] = nil }
        return try await t.value
    }
}

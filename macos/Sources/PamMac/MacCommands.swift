// 第一期新增的 macOS 节点命令（dev-contract-v1 §4）：fs.mkdir / move / trash / upload / ocr、system.applescript、clipboard.set、location.get。
// 照 Today 桌面端：删除只进废纸篓（没有永久删除命令）；OCR 用 Vision 本机识别，图片不出这台 Mac；脚本用系统 osascript。
// 三档权限、被屏蔽的文件夹 / App 判断在 NodeCommands.run 里统一做，这里只管执行。
import AppKit
import CoreLocation
import Foundation
import Vision

enum MacCommands {
    typealias BadParams = NodeCommands.BadParams

    static func url(_ p: [String: Any], _ key: String = "path") throws -> URL {
        guard let s = p[key] as? String, !s.isEmpty else { throw BadParams(message: L("缺少 %@", key)) }
        return URL(fileURLWithPath: (s as NSString).expandingTildeInPath).standardizedFileURL
    }

    // MARK: 文件

    /// fs.mkdir：建文件夹（默认连上级一起建）；已存在且是文件夹算成功
    static func mkdir(_ p: [String: Any]) throws -> InvokeResult {
        let u = try url(p)
        var isDir: ObjCBool = false
        if FileManager.default.fileExists(atPath: u.path, isDirectory: &isDir) {
            guard isDir.boolValue else { return .fail("failed", L("%@ 已经有同名文件。", NodeCommands.display(u.path))) }
            return InvokeResult(ok: true, result: ["path": u.path, "created": false])
        }
        try FileManager.default.createDirectory(at: u, withIntermediateDirectories: (p["parents"] as? Bool) ?? true)
        return InvokeResult(ok: true, result: ["path": u.path, "created": true])
    }

    /// fs.move 的目标：to 是已存在的文件夹时放进去（同 mv）；否则 to 就是新路径
    static func moveTarget(from: URL, to: URL) -> URL {
        var isDir: ObjCBool = false
        if FileManager.default.fileExists(atPath: to.path, isDirectory: &isDir), isDir.boolValue, from.path != to.path {
            return to.appendingPathComponent(from.lastPathComponent)
        }
        return to
    }

    /// fs.move：移动或改名；目标已存在时不覆盖（要覆盖先 fs.trash 掉旧的）
    static func move(_ p: [String: Any]) throws -> InvokeResult {
        let from = try url(p, "path"), to = moveTarget(from: try url(p, "path"), to: try url(p, "to"))
        guard FileManager.default.fileExists(atPath: from.path) else { return .fail("not_found", L("找不到 %@。", NodeCommands.display(from.path))) }
        if FileManager.default.fileExists(atPath: to.path) {
            return .fail("exists", L("%@ 已经存在，没有覆盖。", NodeCommands.display(to.path)))
        }
        if (p["parents"] as? Bool) ?? true {
            try FileManager.default.createDirectory(at: to.deletingLastPathComponent(), withIntermediateDirectories: true)
        }
        try FileManager.default.moveItem(at: from, to: to)
        return InvokeResult(ok: true, result: ["from": from.path, "to": to.path])
    }

    /// fs.trash：移到废纸篓（唯一的删除方式，用户能在废纸篓里放回去）
    static func trash(_ p: [String: Any]) throws -> InvokeResult {
        let u = try url(p)
        guard FileManager.default.fileExists(atPath: u.path) else { return .fail("not_found", L("找不到 %@。", NodeCommands.display(u.path))) }
        var out: NSURL?
        try FileManager.default.trashItem(at: u, resultingItemURL: &out)
        return InvokeResult(ok: true, result: ["path": u.path, "trashed_to": out?.path ?? ""])
    }

    /// fs.upload：把这台 Mac 上的文件传到 Core（续传会话 POST/PUT /v1/uploads，和聊天附件同一个口子；整传 POST /v1/files 已删），回 file_id，Core 那边按附件用。
    /// 大文件有 https 入口 / 在局域网时直连、不占 Noise 连接，失败换回隧道偏移不归零（BulkRoute.swift）
    static let maxUpload: Int64 = 4 * 1024 * 1024 * 1024

    static func upload(_ p: [String: Any]) async throws -> InvokeResult {
        let u = try url(p)
        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: u.path, isDirectory: &isDir) else { return .fail("not_found", L("找不到 %@。", NodeCommands.display(u.path))) }
        guard !isDir.boolValue else { return .fail("bad_params", L("%@ 是文件夹，不是文件。", NodeCommands.display(u.path))) }
        let size = Int64((try? u.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0)
        guard size <= maxUpload else { return .fail("too_large", L("文件太大，单个不能超过 4 GB。")) }
        let (base, token) = await MainActor.run { (AppState.shared.activeURL, AppState.shared.accessToken) }
        guard let base, let token else {
            return .fail("unavailable", L("这台 Mac 现在没连上 %@，传不了文件。", productName))
        }
        let name = (p["name"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? u.lastPathComponent
        do {
            let f = try await BulkRoute.upload(file: u, name: name, mime: mime(u), sessionID: p["session_id"] as? String, size: size, active: base, roster: Store.roster, token: token)
            return InvokeResult(ok: true, result: ["path": u.path, "file": f])
        } catch BulkRoute.UploadError.tooLarge {
            return .fail("too_large", L("文件太大，单个不能超过 4 GB。"))
        } catch {
            NSLog("fs.upload 失败：\(error)")
            return .fail("failed", L("这次没传上去，可以再试一次。"))
        }
    }

    static func mime(_ u: URL) -> String {
        switch u.pathExtension.lowercased() {
        case "png": return "image/png"
        case "jpg", "jpeg": return "image/jpeg"
        case "gif": return "image/gif"
        case "webp": return "image/webp"
        case "heic": return "image/heic"
        case "pdf": return "application/pdf"
        case "txt", "md", "csv", "log": return "text/plain"
        case "json": return "application/json"
        case "html", "htm": return "text/html"
        case "zip": return "application/zip"
        case "docx": return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        case "xlsx": return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        case "pptx": return "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        default: return "application/octet-stream"
        }
    }

    /// fs.ocr：图片文字识别（Vision，本机）。path 是图片；不给 path 时识别当前主屏（要屏幕录制授权）。
    /// languages 默认简体中文 + 英文。每行带框（图片像素坐标，左上角原点）
    static func ocr(_ p: [String: Any]) async throws -> InvokeResult {
        let cg: CGImage
        var source: [String: Any] = [:]
        if let s = p["path"] as? String, !s.isEmpty {
            let u = try url(p)
            guard let img = NSImage(contentsOf: u), let c = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
                if !FileManager.default.fileExists(atPath: u.path) { return .fail("not_found", L("找不到 %@。", NodeCommands.display(u.path))) }
                return .fail("bad_params", L("%@ 不是能识别的图片。", NodeCommands.display(u.path)))
            }
            cg = c
            source["path"] = u.path
        } else {
            guard CGPreflightScreenCaptureAccess() else {
                await MainActor.run { SystemAccess.guide(.screen) }
                return .fail("permission_missing", SystemAccess.missingText("screen_recording_computer"))
            }
            guard let c = CGDisplayCreateImage(CGMainDisplayID()) else { return .fail("failed", L("这次没截到屏幕，可以再试一次。")) }
            cg = c
            source["screen"] = true
        }
        let langs = (p["languages"] as? [String]).flatMap { $0.isEmpty ? nil : $0 } ?? ImageReader.languages
        let fast = (p["fast"] as? Bool) ?? false
        let lines: [[String: Any]] = try await Task.detached(priority: .userInitiated) {
            let found = try ImageReader.recognize(VNImageRequestHandler(cgImage: cg, options: [:]), languages: langs, fast: fast)
            let w = Double(cg.width), h = Double(cg.height)
            return found.compactMap { obs -> [String: Any]? in
                guard let top = obs.topCandidates(1).first else { return nil }
                let b = obs.boundingBox  // 归一化，左下角原点
                return ["text": top.string, "confidence": (Double(top.confidence) * 100).rounded() / 100,
                        "box": ["x": Int(b.minX * w), "y": Int((1 - b.maxY) * h), "width": Int(b.width * w), "height": Int(b.height * h)]]
            }
        }.value
        return InvokeResult(ok: true, result: source.merging([
            "text": lines.compactMap { $0["text"] as? String }.joined(separator: "\n"), "lines": lines,
            "width": cg.width, "height": cg.height,
        ]) { a, _ in a })
    }

    // MARK: 脚本

    /// system.applescript：跑 AppleScript（lang=applescript，默认）或 JXA（lang=javascript / jxa）。
    /// 脚本写临时文件交给 osascript；缺「自动化」授权（-1743）时回 permission_missing 并引导；系统授权框在等人点时立刻回话（AutomationGate）
    static func applescript(_ p: [String: Any]) async throws -> InvokeResult {
        guard let script = p["script"] as? String, !script.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return .fail("bad_params", L("缺少 script"))
        }
        let lang = (p["lang"] as? String ?? "applescript").lowercased()
        let js = lang == "javascript" || lang == "jxa" || lang == "js"
        guard js || lang == "applescript" else { return .fail("bad_params", L("lang 只能是 applescript 或 javascript")) }
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("pam-script-\(UUID().uuidString).\(js ? "js" : "applescript")")
        try Data(script.utf8).write(to: tmp)
        defer { try? FileManager.default.removeItem(at: tmp) }
        let apps = AutomationGate.targets(script: script)  // 要操作的 App 在等系统授权框：立刻回话，不干等到超时
        if let m = AutomationGate.preflight(apps) { return .fail("permission_missing", m) }
        let watch = AutomationGate.Watch(apps)
        let (code, out, err) = try await NodeCommands.exec("/usr/bin/osascript", (js ? ["-l", "JavaScript"] : []) + [tmp.path]) { watch.start($0) }
        watch.stop()
        if let app = watch.hit { return .fail("permission_missing", AutomationGate.waitingText(app, started: true)) }
        let errText = String(decoding: err.suffix(4000), as: UTF8.self)
        if code != 0, let k = SystemAccess.kind(forError: errText) {
            await MainActor.run { SystemAccess.guide(k) }
            switch k {
            case .automation: return .fail("permission_missing", SystemAccess.missingText("automation"))
            case .accessibility: return .fail("permission_missing", SystemAccess.missingText("accessibility"))
            default: break
            }
        }
        let cap = 200_000
        return InvokeResult(ok: true, result: [
            "exit_code": Int(code),
            "output": String(decoding: out.prefix(cap), as: UTF8.self).trimmingCharacters(in: .newlines),
            "stderr": String(decoding: err.prefix(cap), as: UTF8.self),
            "truncated": out.count > cap || err.count > cap,
        ])
    }

    // MARK: 剪贴板

    /// clipboard.get：读剪贴板文本。密码管理器标成隐藏 / 临时（nspasteboard.org 约定）的内容不读，回 concealed
    static func clipboardGet() async -> InvokeResult {
        await MainActor.run {
            let pb = NSPasteboard.general
            if CredentialGuard.concealedClipboard(pb.types?.map(\.rawValue) ?? []) {
                return InvokeResult(ok: true, result: ["text": "", "concealed": true,
                                                       "note": L("剪贴板里是密码管理器标成隐藏的内容（多半是密码），不读。")])
            }
            return InvokeResult(ok: true, result: ["text": pb.string(forType: .string) ?? ""])
        }
    }

    /// clipboard.set：写剪贴板文本（覆盖原内容）
    static func clipboardSet(_ p: [String: Any]) async -> InvokeResult {
        guard let text = p["text"] as? String else { return .fail("bad_params", L("缺少 text")) }
        return await MainActor.run {
            let pb = NSPasteboard.general
            pb.clearContents()
            let ok = pb.setString(text, forType: .string)
            return ok ? InvokeResult(ok: true, result: ["length": text.count]) : .fail("failed", L("这次没写进剪贴板，可以再试一次。"))
        }
    }

    // MARK: 定位

    /// location.get：一次性定位（Wi-Fi 定位，精度按系统给）；系统定位服务关着或没授权时回 permission_missing
    static func location(_ p: [String: Any]) async -> InvokeResult {
        guard CLLocationManager.locationServicesEnabled() else {
            return .fail("permission_missing", SystemAccess.missingText("location_services"))
        }
        let r = await OneShotLocation.get(timeout: min(max(Double(NodeCommands.int(p["timeout_s"]) ?? 20), 5), 60))
        switch r {
        case .success(let loc):
            var d: [String: Any] = [
                "latitude": loc.coordinate.latitude, "longitude": loc.coordinate.longitude,
                "accuracy_m": Int(loc.horizontalAccuracy.rounded()), "ts": Int(loc.timestamp.timeIntervalSince1970),
            ]
            if loc.verticalAccuracy >= 0 { d["altitude_m"] = Int(loc.altitude.rounded()) }
            return InvokeResult(ok: true, result: d)
        case .failure(let e):
            if e == .denied {
                // 带去系统设置也只做一次（同 SystemAccess.guide）；之后只在结果里说明
                if !ConsentOnce.guided(.standard, "location") {
                    ConsentOnce.markGuided(.standard, "location")
                    await MainActor.run { SystemAccess.openSettings("Privacy_LocationServices") }
                }
                return .fail("permission_missing", SystemAccess.missingText("location"))
            }
            return .fail("failed", L("这次没定位到，可以稍后再试。"))
        }
    }
}

/// CLLocationManager 要在有 run loop 的线程上建、回调也回那里：放主线程。一次请求一个实例，拿到第一个结果就结束
@MainActor
final class OneShotLocation: NSObject, CLLocationManagerDelegate {
    enum Failure: Error { case denied, timeout, failed }

    private let mgr = CLLocationManager()
    private var cont: CheckedContinuation<Result<CLLocation, Failure>, Never>?
    private static var live: Set<OneShotLocation> = []  // 回调前别被释放

    static func get(timeout: Double) async -> Result<CLLocation, Failure> {
        let o = OneShotLocation()
        live.insert(o)
        defer { live.remove(o) }
        return await withCheckedContinuation { c in
            o.cont = c
            o.start(timeout: timeout)
        }
    }

    private func start(timeout: Double) {
        mgr.delegate = self
        mgr.desiredAccuracy = kCLLocationAccuracyHundredMeters
        switch mgr.authorizationStatus {
        case .denied, .restricted: finish(.failure(.denied)); return
        case .notDetermined: mgr.requestWhenInUseAuthorization()  // 系统弹授权框；授权后在 didChangeAuthorization 里开始
        default: mgr.requestLocation()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + timeout) { [weak self] in self?.finish(.failure(.timeout)) }
    }

    private func finish(_ r: Result<CLLocation, Failure>) {
        guard let c = cont else { return }
        cont = nil
        mgr.delegate = nil
        c.resume(returning: r)
    }

    nonisolated func locationManagerDidChangeAuthorization(_ m: CLLocationManager) {
        let s = m.authorizationStatus
        MainActor.assumeIsolated {
            switch s {
            case .denied, .restricted: finish(.failure(.denied))
            case .notDetermined: break
            default: mgr.requestLocation()
            }
        }
    }

    nonisolated func locationManager(_ m: CLLocationManager, didUpdateLocations locs: [CLLocation]) {
        guard let l = locs.last else { return }
        MainActor.assumeIsolated { finish(.success(l)) }
    }

    nonisolated func locationManager(_ m: CLLocationManager, didFailWithError error: Error) {
        let denied = (error as? CLError)?.code == .denied
        MainActor.assumeIsolated {
            if denied { finish(.failure(.denied)) }
            else if (error as? CLError)?.code != .locationUnknown { finish(.failure(.failed)) }  // locationUnknown 是暂时的，继续等
        }
    }
}

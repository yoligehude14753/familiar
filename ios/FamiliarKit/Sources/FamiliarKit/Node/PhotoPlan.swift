// iPhone 相册 → 图片内容源 ios.photos（proto/CONTRACT.md「读图：截图和照片」，同 android.pictures）：
// 授权后从新到旧分批（每批 ≤ batch 张），只在前台和后台刷新时读；本机取文字（Vision）→ 敏感的不出设备 → 缩到长边 1568 的 JPEG
// POST /v1/ingest/image → sources.publish 一张一条 kind=image 观察。读过哪些存本机（PhotoSeen），Core 收下这批才记。
// 这里是纯逻辑：挑图、名字、条目、水位；读相册、取文字、缩图、传图在 ios/Familiar/Node/PhotosNode.swift。
import CryptoKit
import Foundation

struct PhotoAsset: Equatable {
    /// PHAsset.localIdentifier
    var id: String
    var created: Date
    var width: Int
    var height: Int
    var screenshot: Bool
}

enum PhotoPlan {
    static let source = "ios.photos"
    static let batch = 20
    static let maxEdge = 1568
    static let minEdge = 320
    static let maxBytes = 3 * 1024 * 1024
    static let maxText = 6000
    /// 长边超过短边 4 倍的长图不传图，只报文字（同 Core images.too_long）
    static let maxAspect = 4.0
    /// 两轮至少隔多久（秒）
    static let gap: TimeInterval = 600

    /// 传图的 name（[A-Za-z0-9_.-]{1,80}，不以点开头）：localIdentifier 带斜杠，取指纹
    static func name(_ id: String) -> String { "p" + SHA256.hash(data: Data(id.utf8)).prefix(12).map { String(format: "%02x", $0) }.joined() }

    /// 这一轮读哪些：没读过的、不太小的，先近后远，最多 limit 张
    static func pick(_ all: [PhotoAsset], seen: Set<String>, limit: Int = batch) -> [PhotoAsset] {
        Array(all.filter { !seen.contains(name($0.id)) && max($0.width, $0.height) >= minEdge }
            .sorted { $0.created != $1.created ? $0.created > $1.created : $0.id < $1.id }
            .prefix(max(0, limit)))
    }

    /// 缩到长边不超过 maxEdge
    static func fit(_ w: Int, _ h: Int, edge: Int = maxEdge) -> (Int, Int) {
        let m = max(w, h)
        guard m > edge, m > 0 else { return (w, h) }
        let k = Double(edge) / Double(m)
        return (max(1, Int((Double(w) * k).rounded())), max(1, Int((Double(h) * k).rounded())))
    }

    static func tooLong(_ w: Int, _ h: Int) -> Bool { min(w, h) > 0 && Double(max(w, h)) / Double(min(w, h)) > maxAspect }

    /// 观察正文：取出的文字 + 末行 [meta]
    static func text(_ ocr: String, _ a: PhotoAsset, album: String = "") -> String {
        let t = String(ocr.trimmingCharacters(in: .whitespacesAndNewlines).prefix(maxText))
        var meta = ["album=\(clean(album.isEmpty ? (a.screenshot ? "截屏" : "相机胶卷") : album))", "size=\(a.width)x\(a.height)",
                    "type=\(a.screenshot ? "screenshot" : "photo")"]
        if t.isEmpty { meta.append("ocr=none") }
        return (t.isEmpty ? "" : t + "\n") + "[meta] " + meta.joined(separator: "; ")
    }

    static func clean(_ s: String) -> String {
        s.replacingOccurrences(of: ";", with: ",").replacingOccurrences(of: "\n", with: " ").replacingOccurrences(of: "\r", with: " ")
    }

    /// sources.publish 的一条；rawRef 为空 = 没传上图，Core 只凭文字读
    static func item(_ a: PhotoAsset, ocr: String, rawRef: String?, album: String = "") -> [String: Any] {
        var o: [String: Any] = ["kind": "image", "observed_at": NodeTime.ms(a.created), "dedup_key": "image:" + name(a.id), "text": text(ocr, a, album: album)]
        if let r = rawRef, !r.isEmpty { o["raw_ref"] = r }
        return o
    }

    /// 水位（值都是字符串）：done / total / skipped / oldest / newest / state / wait / at
    static func cursor(total: Int, done: Int, skipped: Int, oldest: Date?, newest: Date?, state: String, wait: String? = nil, at: Date) -> [String: String] {
        var c = ["total": String(total), "done": String(done), "skipped": String(skipped), "state": state, "at": String(NodeTime.ms(at))]
        if let o = oldest { c["oldest"] = String(NodeTime.ms(o)) }
        if let n = newest { c["newest"] = String(NodeTime.ms(n)) }
        if let w = wait { c["wait"] = w }
        return c
    }
}

/// 本机读过哪些（name → 状态 r 已上报 / s 敏感跳过 / x 读不了），存 JSON（权限 0600）；owner 变了（换了 Core）清空
final class PhotoSeen {
    let url: URL
    private(set) var owner = ""
    private var states: [String: String] = [:]
    private let lock = NSLock()

    init(url: URL) {
        self.url = url
        guard let d = try? Data(contentsOf: url), let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { return }
        owner = o["owner"] as? String ?? ""
        states = o["states"] as? [String: String] ?? [:]
    }

    var names: Set<String> { lock.lock(); defer { lock.unlock() }; return Set(states.keys) }
    var skipped: Int { lock.lock(); defer { lock.unlock() }; return states.values.filter { $0 == "s" }.count }
    var count: Int { lock.lock(); defer { lock.unlock() }; return states.count }

    func bind(owner o: String) {
        lock.lock()
        let changed = o != owner
        if changed { owner = o; states = [:] }
        lock.unlock()
        if changed { save() }
    }

    func mark(_ rows: [(String, String)]) {
        guard !rows.isEmpty else { return }
        lock.lock(); for (n, s) in rows { states[n] = s }; lock.unlock()
        save()
    }

    func clear() { lock.lock(); states = [:]; lock.unlock(); save() }

    private func save() {
        lock.lock()
        let o: [String: Any] = ["owner": owner, "states": states]
        lock.unlock()
        guard let d = try? JSONSerialization.data(withJSONObject: o) else { return }
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? d.write(to: url, options: .atomic)
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
}

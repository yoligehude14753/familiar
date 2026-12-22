// 屏幕被动观察（FAMILIAR C0/C1' 设计 §2.1 G 行、§10 #1、§11）：前台 App 切换后停留 ≥30 s，读一次它焦点窗口的无障碍树，压成降噪文本；
// 不截图、不存图。渲染借 Orca TreeRenderer 的规则：只给可操作的元素编号（稀疏编号）、省略没字的空容器、密码 / 安全输入框的值写 [redacted]、
// 连续重复行合并、整体限行数和字数。密码管理器（IngestDeny.passwordManager）和用户屏蔽的 App 不读。
// 这里是纯逻辑（AXDigest + 队列型的 ScreenSource），读树和前台切换在 IngestRuntime（复用 ScreenReader）。只依赖 Foundation + ScreenModel。
import Foundation

enum AXDigest {
    static let maxLines = 200
    static let maxChars = 6000

    /// 安全输入：子角色 AXSecureTextField，或角色 / 子角色 / 说明里带 secure、password、密码
    static func secure(_ e: UIElement) -> Bool {
        if e.subrole == "AXSecureTextField" { return true }
        let hay = (e.role + " " + e.subrole + " " + e.desc + " " + e.placeholder + " " + e.identifier).lowercased()
        return ["secure", "password", "passcode", "密码", "口令"].contains { hay.contains($0) }
    }

    /// 一行：[n] 角色 "名字" = 值（只有可操作的有编号；静态文字没有编号和角色前缀）
    static func render(_ elements: [UIElement]) -> (text: String, count: Int, truncated: Bool) {
        var lines: [String] = []
        var n = 0
        var chars = 0
        var truncated = false
        var lastLine = ""
        for e in elements where ScreenModel.meaningful(e) {
            let isSecure = secure(e)
            let indent = String(repeating: " ", count: min(e.depth, 8))
            var label = e.label.replacingOccurrences(of: "\n", with: " ").trimmingCharacters(in: .whitespaces)
            if isSecure, label == e.value { label = "" }
            if label.count > 200 { label = String(label.prefix(200)) + "…" }
            var line: String
            if e.interactive {
                let role = e.role.hasPrefix("AX") ? String(e.role.dropFirst(2)) : e.role
                line = "\(indent)[\(n)] \(role)"
                n += 1
                if !label.isEmpty { line += " \"\(label)\"" }
                if isSecure {
                    line += " = [redacted]"
                } else if !e.value.isEmpty, e.value != e.label {
                    let v = e.value.replacingOccurrences(of: "\n", with: " ")
                    line += " = " + (v.count > 120 ? String(v.prefix(120)) + "…" : v)
                }
                if !e.enabled { line += " (disabled)" }
                if e.focused { line += " (focused)" }
            } else {
                guard !label.isEmpty else { continue }
                line = indent + (isSecure ? "[redacted]" : label)
            }
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed == lastLine { continue }
            lastLine = trimmed
            if lines.count >= maxLines || chars + line.count > maxChars { truncated = true; break }
            lines.append(line)
            chars += line.count + 1
        }
        return (lines.joined(separator: "\n"), n, truncated)
    }
}

/// 前台摘要的队列源：观察由运行时塞进来，forward 推走；没有回填
final class ScreenSource: SyncSource {
    let name = "screen"
    let forwardInterval: TimeInterval = 60
    let reconcileInterval: TimeInterval = .infinity
    private var queue: [(Int, Observation)] = []
    private var seq = 0
    private var recent: [String: Date] = [:]
    private let lock = NSLock()
    static let maxQueue = 200
    /// 同一窗口内容 10 分钟内不重复发
    static let repeatWindow: TimeInterval = 600

    func available() -> Bool { true }

    /// 加一条；同内容 10 分钟内来过就丢；回 true = 收下了
    @discardableResult
    func add(app: String, bundleID: String, window: String, digest: String, elements: Int, dwell: TimeInterval, at: Date) -> Bool {
        let head = window.isEmpty ? app : "\(app) — \(window)"
        let text = head + (digest.isEmpty ? "" : "\n" + digest)
        let h = Ingest.sha256(bundleID + "\n" + text)
        lock.lock(); defer { lock.unlock() }
        recent = recent.filter { at.timeIntervalSince($0.value) < Self.repeatWindow }
        guard recent[h] == nil else { return false }
        recent[h] = at
        seq += 1
        let o = Observation(kind: "screen.app", observedAt: at, text: text, rawRef: "screen:\(bundleID):\(Int(at.timeIntervalSince1970))",
                            entities: [app].filter { !$0.isEmpty },
                            meta: ["app": app, "bundle_id": bundleID, "window": window, "dwell_s": Int(dwell), "elements": elements],
                            hashKey: h)
        queue.append((seq, o))
        if queue.count > Self.maxQueue { queue.removeFirst(queue.count - Self.maxQueue) }
        return true
    }

    var queued: Int { lock.lock(); defer { lock.unlock() }; return queue.count }

    func next(_ mode: SyncMode, cursor: [String: String], limit: Int, now: Date) throws -> IngestBatch {
        var c = cursor
        guard mode == .forward else { return IngestBatch(items: [], cursor: c, more: false) }
        lock.lock()
        let take = queue.prefix(limit)
        let more = queue.count > limit
        lock.unlock()
        // 队列只在内存里：序号带上本进程的标记，重启后旧游标不会误删新进来的观察
        if let last = take.last?.0 { c["seq"] = "\(token):\(last)" }
        return IngestBatch(items: take.map(\.1), cursor: c, more: more)
    }

    private let token = UUID().uuidString.prefix(8)

    func committed(_ cursor: [String: String]) {
        let parts = (cursor["seq"] ?? "").split(separator: ":")
        guard parts.count == 2, parts[0] == token, let s = Int(parts[1]) else { return }
        lock.lock(); queue.removeAll { $0.0 <= s }; lock.unlock()
    }
}

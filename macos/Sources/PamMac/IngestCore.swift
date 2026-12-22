// C0 数据摄取（FAMILIAR C0/C1' 设计 §2、§3）：每个数据源一个 SyncSource（backfill / forward / reconcile），产出 Observation，
// 由 IngestRunner 分批推给 Core（ingest-schema §5 sources.publish，带本批之后的游标），Core 写进 observations 后才推进并落盘本机游标；
// 推失败或 Core 回「读取已关」游标不动，下次重推（Core 按 dedup_key 去重）。
// 结构借 Muse 的 <X>SyncSource（游标型 / 基线差分型 / 全量快照型三种增量模型）；回填只在没有进行中的回合时跑，有回合就停在批边界。
// 只依赖 Foundation + CryptoKit，可单独编译测试（macos/scripts/test_ingest.sh）。
import CryptoKit
import Foundation

/// 一条观察记录：解析前的原始事实（浏览一页、一封邮件、一条消息、一个文件的元数据……），字段对齐设计 §3 的 Observation
struct Observation {
    var kind: String
    var observedAt: Date
    var text: String
    var rawRef: String
    var entities: [String] = []
    var meta: [String: Any] = [:]
    /// 去重键：默认 rawRef + 正文；内容变了（邮件正文补全、日程改时间）就是新的一条
    var hashKey: String? = nil
    /// 文件的原始信息（Core 的 file_origin，ingest-schema 条目里可选的 `file` 对象）：created_at / modified_at 秒、size_bytes、mime…；
    /// 没有就是空，条目不带这个键（旧 Core 本来就不认，忽略）
    var file: [String: Any] = [:]

    static let maxText = 256 * 1024

    var contentHash: String { Ingest.sha256(hashKey ?? (rawRef + "\n" + text)) }

    /// sources.publish 的一条（ingest-schema §4 Observation）：observed_at 毫秒；dedup_key = contentHash；
    /// schema 没有 meta 字段，meta 折成正文末尾一行 `[meta] k=v; …`（摘要时也看得到）；text 不能为空，删除类给一句定位
    func dict() -> [String: Any] {
        var m = meta
        var t = text
        if t.count > Self.maxText { t = String(t.prefix(Self.maxText)); m["truncated"] = true }
        if t.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { t = "\(kind) \(rawRef)" }
        if !m.isEmpty { t += "\n[meta] " + m.keys.sorted().map { "\($0)=\(m[$0]!)" }.joined(separator: "; ") }
        var d: [String: Any] = [
            "kind": kind, "observed_at": Int((observedAt.timeIntervalSince1970 * 1000).rounded()),
            "text": t, "raw_ref": rawRef, "dedup_key": contentHash,
        ]
        if !entities.isEmpty { d["entities"] = entities.map(Ingest.entity) }
        if !file.isEmpty { d["file"] = file }
        return d
    }
}

/// history：回填读完之后，把回填窗口之前（更早）的从新到旧读完；只在增量、对账都不到期时跑，有进行中的回合就停在批边界。
/// 游标用自己的键（h_ 开头），读完记 h_state=done，和增量的游标互不干扰
enum SyncMode: String { case backfill, forward, reconcile, history }

/// 一批：这批观察 + 推成功后要落盘的新游标；more = 这个模式下还有下一批
struct IngestBatch {
    var items: [Observation]
    var cursor: [String: String]
    var more: Bool
    /// 没有观察也把游标报给 Core（图片源的进度写在水位里：跳过了敏感图、读到底、在等条件，都没有条目可带）
    var publishEmpty = false
}

enum IngestError: Error, Equatable {
    case permission(String)   // 缺系统授权（完全磁盘访问 / 日历 / 通讯录…），值是权限项名
    case unavailable(String)  // 本机没有这个源（没装这个浏览器等）
    case failed(String)
    case busy                 // 对方 App 正拿着库的锁：这一轮不读、游标不动，下一轮再试（不算出错）
}

protocol SyncSource: AnyObject {
    /// 本机游标的键：safari / chrome / edge / arc / brave / bookmarks / mail / imessage / calendar / reminders / contacts / files / screen /
    /// screenshots / pictures；
    /// Core 侧数据源 id 和 origin_kind 见 Ingest.contract
    var name: String { get }
    var forwardInterval: TimeInterval { get }
    var reconcileInterval: TimeInterval { get }
    func available() -> Bool
    func next(_ mode: SyncMode, cursor: [String: String], limit: Int, now: Date) throws -> IngestBatch
    /// 游标已落盘（Core 已收下）：队列型的源据此丢掉已推的事件
    func committed(_ cursor: [String: String])
    /// 有没有「回填窗口之前」的历史可以往更早读（邮件、信息、浏览记录、日历）；整份快照型（通讯录、提醒、书签）和本来就全量的源没有
    var hasHistory: Bool { get }
}

extension SyncSource {
    func committed(_ cursor: [String: String]) {}
    var hasHistory: Bool { false }
}

enum Ingest {
    static func sha256(_ s: String) -> String {
        SHA256.hash(data: Data(s.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    /// 本机源名 → Core 数据源 id（ingest-schema §1：`mac.<名字>`）与 origin_kind
    static let contracts: [String: (id: String, origin: String)] = [
        "safari": ("mac.safari_history", "browser"), "chrome": ("mac.chrome_history", "browser"),
        "edge": ("mac.edge_history", "browser"), "arc": ("mac.arc_history", "browser"), "brave": ("mac.brave_history", "browser"),
        "bookmarks": ("mac.bookmarks", "browser"), "mail": ("mac.mail", "mail"), "imessage": ("mac.imessage", "message"),
        "calendar": ("mac.eventkit_calendar", "device"), "reminders": ("mac.eventkit_reminders", "device"),
        "contacts": ("mac.contacts", "device"), "files": ("mac.fs", "file"), "screen": ("mac.screen", "screen"),
        "screenshots": ("mac.screenshots", "image"), "pictures": ("mac.pictures", "image"),
    ]

    static func contract(_ name: String) -> (id: String, origin: String) { contracts[name] ?? ("mac." + name, "device") }

    /// 采集时只记了字符串的实体，上报时按长相补 type（ingest-schema §2.1）
    static func entity(_ v: String) -> [String: String] {
        let type: String
        if v.range(of: #"^[^@\s]+@[^@\s]+\.[^@\s]+$"#, options: .regularExpression) != nil { type = "email" }
        else if v.range(of: #"^\+?[\d\s\-()]{6,}$"#, options: .regularExpression) != nil { type = "phone" }
        else if v.range(of: #"^[a-z0-9\-]+(\.[a-z0-9\-]+)+$"#, options: [.regularExpression, .caseInsensitive]) != nil { type = "url" }
        else { type = "mention" }
        return ["type": type, "value": v]
    }

    static let day: TimeInterval = 86_400
    /// 回填窗口（设计 §2.1：浏览器 / 邮件 / iMessage 先读近 90 天）；窗口之前的由 SyncMode.history 从新到旧接着读完
    static let backfillWindow: TimeInterval = 90 * day
    /// 往更早读到这一天为止（再早的系统里基本没有）
    static let historyFloor: TimeInterval = 631_152_000  // 1990-01-01

    static func epoch(_ s: String?) -> Double? { s.flatMap(Double.init) }
    static func fmt(_ d: Double) -> String { d == d.rounded() && abs(d) < 1e15 ? String(Int64(d)) : String(d) }

    // MARK: 脱敏（设计 §2.2：验证码、重置链接在解析时抹掉）

    private static let codeRE = try! NSRegularExpression(
        pattern: #"(?i)(验证码|校验码|动态码|动态密码|确认码|安全码|verification code|security code|one[- ]time (?:pass)?code|login code|passcode|otp|code)([^0-9a-z]{0,12})(\d{4,8})\b"#)
    private static let codeAfterRE = try! NSRegularExpression(
        pattern: #"\b(\d{4,8})([^0-9]{0,6})(是你的|为您的|为你的|is your)([^。\n]{0,12})(验证码|校验码|动态码|verification code|code)"#, options: [.caseInsensitive])
    private static let secretQueryKeys: Set<String> = [
        "token", "access_token", "refresh_token", "id_token", "code", "auth", "authorization", "key", "api_key", "apikey",
        "password", "passwd", "pwd", "secret", "sig", "signature", "session", "sessionid", "sid", "otp", "ticket", "reset",
        "reset_token", "verify", "verification", "jwt", "x-amz-signature", "x-amz-credential", "client_secret",
    ]

    /// 验证码数字换成 [code]；正文里带 token 的链接把参数值抹掉
    static func redact(_ text: String) -> String {
        var s = text
        var ns = s as NSString
        s = codeRE.stringByReplacingMatches(in: s, range: NSRange(location: 0, length: ns.length), withTemplate: "$1$2[code]")
        ns = s as NSString
        s = codeAfterRE.stringByReplacingMatches(in: s, range: NSRange(location: 0, length: ns.length), withTemplate: "[code]$2$3$4$5")
        return redactLinks(s)
    }

    private static let urlRE = try! NSRegularExpression(pattern: #"https?://[^\s<>"')\]]+"#)

    static func redactLinks(_ text: String) -> String {
        let ns = text as NSString
        let ms = urlRE.matches(in: text, range: NSRange(location: 0, length: ns.length))
        guard !ms.isEmpty else { return text }
        var out = "", last = 0
        for m in ms {
            out += ns.substring(with: NSRange(location: last, length: m.range.location - last))
            out += redactURL(ns.substring(with: m.range))
            last = m.range.location + m.range.length
        }
        return out + ns.substring(from: last)
    }

    /// URL 查询参数和 fragment 里像凭证的值换成 [redacted]；路径上的长令牌段（重置链接常见）也抹掉
    static func redactURL(_ raw: String) -> String {
        guard var c = URLComponents(string: raw) else { return raw }
        var changed = false
        if let items = c.queryItems, !items.isEmpty {
            c.queryItems = items.map { q in
                let k = q.name.lowercased()
                if secretQueryKeys.contains(k) || k.hasSuffix("token") || k.hasSuffix("secret") || k.hasSuffix("password"), q.value?.isEmpty == false {
                    changed = true
                    return URLQueryItem(name: q.name, value: "[redacted]")
                }
                return q
            }
        }
        if let f = c.fragment, f.range(of: #"(?i)(access_token|id_token|token|code)="#, options: .regularExpression) != nil {
            c.fragment = "[redacted]"; changed = true
        }
        let lowerPath = c.path.lowercased()
        if ["reset", "verify", "confirm", "magic", "activate", "password"].contains(where: lowerPath.contains) {
            let segs = c.path.split(separator: "/", omittingEmptySubsequences: false).map { seg -> String in
                seg.count >= 20 && seg.range(of: #"^[A-Za-z0-9_\-\.=]+$"#, options: .regularExpression) != nil ? "[redacted]" : String(seg)
            }
            let p = segs.joined(separator: "/")
            if p != c.path { c.percentEncodedPath = p.replacingOccurrences(of: "[redacted]", with: "%5Bredacted%5D"); changed = true }
        }
        guard changed, let s = c.string else { return raw }
        return s.replacingOccurrences(of: "%5Bredacted%5D", with: "[redacted]")
    }
}

// MARK: 游标

/// 游标落盘：一个 JSON 文件 {源: {键: 值}}，权限 0600。只有 IngestRunner 在 Core 确认后写
final class IngestCursorStore {
    let url: URL
    private(set) var all: [String: [String: String]] = [:]
    private let lock = NSLock()

    init(url: URL) {
        self.url = url
        if let d = try? Data(contentsOf: url), let o = try? JSONSerialization.jsonObject(with: d) as? [String: [String: String]] { all = o }
    }

    func get(_ name: String) -> [String: String] { lock.lock(); defer { lock.unlock() }; return all[name] ?? [:] }

    func set(_ name: String, _ c: [String: String]) {
        lock.lock()
        all[name] = c
        let snap = all
        lock.unlock()
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true,
                                                 attributes: [.posixPermissions: 0o700])
        if let d = try? JSONSerialization.data(withJSONObject: snap, options: [.sortedKeys]) {
            try? d.write(to: url, options: .atomic)
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
        }
    }

    func reset(_ name: String) { set(name, [:]) }
}

// MARK: 调度

/// 一个源的运行状态（ingest.status 回给 Core / 页面；只有计数和时间，没有内容）
struct IngestSourceStatus {
    var name: String
    var enabled: Bool
    var available: Bool
    var backfillDone: Bool
    var published: Int
    var lastSyncAt: Double?
    var lastError: String?
    var paused: Bool

    func dict() -> [String: Any] {
        var d: [String: Any] = ["source": name, "enabled": enabled, "available": available, "backfill_done": backfillDone,
                                "published": published, "paused": paused]
        if let t = lastSyncAt { d["last_sync_at"] = Int(t * 1000) }
        if let e = lastError { d["last_error"] = e }
        return d
    }
}

/// 一轮调度：每个源按「回填 → 对账（到期） → 增量（到期或被触发）」选一个模式，分批读、推、确认后落游标。
/// 回填期间每批之前看一次 busy（用户有进行中的回合），忙就停在批边界，下一轮接着来
final class IngestRunner {
    /// 推一块：source 是 Core 数据源 id；cursor 只随一批的最后一块给。回 false = Core 没收（读取已关），游标不动
    typealias Publish = (_ source: String, _ items: [[String: Any]], _ cursor: [String: String]?) async throws -> Bool

    let sources: [SyncSource]
    let store: IngestCursorStore
    let publish: Publish
    var isBusy: () -> Bool = { false }
    var isEnabled: (String) -> Bool = { _ in true }
    /// 持续同步开关（Core sources.set sync_enabled）：关着时 runOnce 不跑，只响应显式 sync
    var autoSync: (String) -> Bool = { _ in true }
    var onError: (String, IngestError) -> Void = { _, _ in }

    /// 单批上限：条数同 Core sources.publish 的 200；字节数留在 Noise 帧上限之下
    var batchLimit = 200
    var maxBatchBytes = 512 * 1024
    /// 一轮里一个源最多推几批（回填大时分多轮，给别的源和用户回合让路）
    var maxBatchesPerPass = 25
    /// 回填 / 对账的批间停顿（秒）：一批读完推完歇一下再读下一批，长回填不连续占 CPU
    var batchPause: TimeInterval = 2
    /// 往更早读：一轮里一个源最多读几批（别挡住别的源的增量）；批间停顿照 Core 回的 history.wait_ms（用户在前台时更久），没给用 batchPause
    var historyBatchesPerPass = 5
    var historyPause: () -> TimeInterval? = { nil }

    private var triggered: Set<String> = []
    private var errors: [String: String] = [:]
    private var paused: Set<String> = []
    private let lock = NSLock()

    init(sources: [SyncSource], store: IngestCursorStore, publish: @escaping Publish) {
        self.sources = sources
        self.store = store
        self.publish = publish
    }

    /// 事件驱动的增量（FSEvents、EventKit 变更、前台切换）：下一轮该源立即跑 forward
    func trigger(_ name: String) { lock.lock(); triggered.insert(name); lock.unlock() }

    private func takeTrigger(_ name: String) -> Bool { lock.lock(); defer { lock.unlock() }; return triggered.remove(name) != nil }

    func source(_ name: String) -> SyncSource? { sources.first { $0.name == name } }

    /// 这一轮该跑哪个模式；nil = 不用跑
    func due(_ s: SyncSource, cursor c: [String: String], now: Date, triggered: Bool) -> SyncMode? {
        if c["backfill_done"] != "1" { return .backfill }
        let t = now.timeIntervalSince1970
        if t - (Ingest.epoch(c["reconciled_at"]) ?? 0) >= s.reconcileInterval { return .reconcile }
        if triggered || t - (Ingest.epoch(c["forward_at"]) ?? 0) >= s.forwardInterval { return .forward }
        if s.hasHistory, c["h_state"] != "done" { return .history }
        return nil
    }

    /// 跑一轮；回每个源这轮推了多少条
    @discardableResult
    func runOnce(now: Date = Date()) async -> [String: Int] {
        var out: [String: Int] = [:]
        for s in sources {
            let trig = takeTrigger(s.name)
            guard isEnabled(s.name), autoSync(s.name), s.available() else { continue }
            let c = store.get(s.name)
            guard let mode = due(s, cursor: c, now: now, triggered: trig) else { continue }
            out[s.name] = await run(s, mode, now: now)
        }
        return out
    }

    /// 显式同步一个源（ingest.sync 命令）；mode 不给就按 due 选
    func sync(_ name: String, mode: SyncMode?, now: Date = Date()) async -> Int? {
        guard let s = source(name), isEnabled(name), s.available() else { return nil }
        let c = store.get(name)
        let m = mode ?? due(s, cursor: c, now: now, triggered: true) ?? .forward
        if m == .backfill, c["backfill_done"] == "1" { var r = c; r["backfill_done"] = nil; r["backfill_from"] = nil; store.set(name, keepTotals(r, c)) }
        return await run(s, m, now: now)
    }

    private func keepTotals(_ r: [String: String], _ c: [String: String]) -> [String: String] {
        var r = r
        if let p = c["published"] { r["published"] = p }
        return r
    }

    private func run(_ s: SyncSource, _ mode: SyncMode, now: Date) async -> Int {
        var total = 0
        var cursor = store.get(s.name)
        setPaused(s.name, false)
        for _ in 0..<(mode == .history ? historyBatchesPerPass : maxBatchesPerPass) {
            if mode == .backfill || mode == .history, isBusy() { setPaused(s.name, true); break }
            let batch: IngestBatch
            do { batch = try s.next(mode, cursor: cursor, limit: batchLimit, now: now) } catch {
                let e = (error as? IngestError) ?? .failed(String(describing: error))
                setError(s.name, e)
                onError(s.name, e)
                return total
            }
            var next = batch.cursor
            next["published"] = String((Int(cursor["published"] ?? "0") ?? 0) + batch.items.count)
            let t = Ingest.fmt(now.timeIntervalSince1970.rounded())
            next["synced_at"] = t
            if !batch.more {
                switch mode {
                case .backfill: next["backfill_done"] = "1"; next["forward_at"] = t; next["reconciled_at"] = next["reconciled_at"] ?? t
                case .forward: next["forward_at"] = t
                case .reconcile: next["reconciled_at"] = t; next["forward_at"] = t
                case .history: next["h_state"] = "done"
                }
            }
            // 空批也要让 Core 记下回填完成（Core 水位为空 = 从没同步过或被整源删除，见 IngestHub.applySources）
            if !batch.items.isEmpty || batch.publishEmpty || (mode == .backfill && !batch.more) {
                do {
                    let ok = try await send(Ingest.contract(s.name).id, batch.items, cursor: next)
                    guard ok else { setError(s.name, .failed("core_rejected")); return total }  // Core 没收（读取已关）：游标不动
                } catch {
                    setError(s.name, .failed("publish_failed"))
                    return total
                }
            }
            total += batch.items.count
            store.set(s.name, next)
            s.committed(next)
            cursor = next
            setError(s.name, nil)
            if !batch.more { break }
            let pause = mode == .history ? (historyPause() ?? batchPause) : batchPause
            if mode != .forward, pause > 0 { try? await Task.sleep(nanoseconds: UInt64(pause * 1_000_000_000)) }
        }
        return total
    }

    /// 按条数和字节数切块逐块推，游标只随最后一块（Core 的水位不会跑到数据前面）。中途失败游标不动，下次整批重推（Core 按 dedup_key 去重）
    private func send(_ source: String, _ items: [Observation], cursor: [String: String]) async throws -> Bool {
        var chunks: [[[String: Any]]] = [], chunk: [[String: Any]] = [], bytes = 0
        for o in items {
            let d = o.dict()
            let n = (try? JSONSerialization.data(withJSONObject: d).count) ?? 0
            if !chunk.isEmpty, chunk.count >= batchLimit || bytes + n > maxBatchBytes { chunks.append(chunk); chunk = []; bytes = 0 }
            chunk.append(d); bytes += n
        }
        if !chunk.isEmpty || chunks.isEmpty { chunks.append(chunk) }
        for (i, c) in chunks.enumerated() {
            guard try await publish(source, c, i == chunks.count - 1 ? cursor : nil) else { return false }
        }
        return true
    }

    private func setError(_ name: String, _ e: IngestError?) {
        lock.lock(); defer { lock.unlock() }
        switch e {
        case nil: errors[name] = nil
        case .permission(let p): errors[name] = "permission_missing:\(p)"
        case .unavailable(let w): errors[name] = "unavailable:\(w)"
        case .failed(let w): errors[name] = w
        case .busy: errors[name] = nil
        }
    }

    private func setPaused(_ name: String, _ v: Bool) { lock.lock(); if v { paused.insert(name) } else { paused.remove(name) }; lock.unlock() }

    func status() -> [IngestSourceStatus] {
        sources.map { s in
            let c = store.get(s.name)
            lock.lock(); defer { lock.unlock() }
            return IngestSourceStatus(name: s.name, enabled: isEnabled(s.name), available: s.available(),
                                      backfillDone: c["backfill_done"] == "1", published: Int(c["published"] ?? "0") ?? 0,
                                      lastSyncAt: Ingest.epoch(c["synced_at"]), lastError: errors[s.name], paused: paused.contains(s.name))
        }
    }
}

// MARK: 基线差分（Muse 的 Calendar / Reminders / Contacts：快照 + Delta）

/// 快照里的一项：稳定 id + 内容指纹 + 对应的观察
struct SnapshotItem {
    var id: String
    var hash: String
    var observation: Observation
}

enum BaselineDiff {
    /// 基线存在游标的 baseline 键里：{id: hash} 的 JSON
    static func load(_ c: [String: String]) -> [String: String] {
        guard let s = c["baseline"], let d = s.data(using: .utf8),
              let o = try? JSONSerialization.jsonObject(with: d) as? [String: String] else { return [:] }
        return o
    }

    static func dump(_ b: [String: String]) -> String {
        (try? JSONSerialization.data(withJSONObject: b, options: [.sortedKeys])).flatMap { String(data: $0, encoding: .utf8) } ?? "{}"
    }

    /// 新快照对基线：新增 / 变化的发观察，消失的发 <removedKind>（raw_ref = id，所以 id 用观察的 raw_ref）；
    /// 一批最多 limit 条，只把这批涉及的 id 写进新基线（下一批接着差分）
    static func step(_ snapshot: [SnapshotItem], cursor: [String: String], removedKind: String,
                     limit: Int, now: Date) -> IngestBatch {
        var base = load(cursor)
        var items: [Observation] = []
        var more = false
        let current = Dictionary(snapshot.map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
        for it in current.values.sorted(by: { $0.id < $1.id }) where base[it.id] != it.hash {
            if items.count >= limit { more = true; break }
            items.append(it.observation)
            base[it.id] = it.hash
        }
        if !more {
            for id in base.keys.sorted() where current[id] == nil {
                if items.count >= limit { more = true; break }
                items.append(Observation(kind: removedKind, observedAt: now, text: "", rawRef: id,
                                         hashKey: "removed:\(id):\(base[id] ?? "")"))
                base[id] = nil
            }
        }
        var c = cursor
        c["baseline"] = dump(base)
        return IngestBatch(items: items, cursor: c, more: more)
    }
}

/// 跨线程读的开关：忙（有进行中的回合）、每源读取 / 持续同步（以 Core sources.list 为准，默认都开）、Core 拒收后的退避
final class IngestFlags: @unchecked Sendable {
    private let lock = NSLock()
    private var working: Set<String> = []
    private var readOff: Set<String> = []
    private var syncOff: Set<String> = []
    private var pausedUntil: [String: Date] = [:]

    static let backoff: TimeInterval = 600

    var busy: Bool { lock.lock(); defer { lock.unlock() }; return !working.isEmpty }

    /// Core 上次回的往更早读的批间停顿（秒，sources.publish 回应的 history.wait_ms）；没收到过是 nil
    private var hPause: TimeInterval?
    var historyPause: TimeInterval? { lock.lock(); defer { lock.unlock() }; return hPause }
    func setHistoryPause(_ v: TimeInterval) { lock.lock(); hPause = v; lock.unlock() }

    /// agent.status：activity 是 working 等才算有进行中的回合；idle、等审批（可能挂很久、不占资源）不算
    func status(session: String, activity: String) {
        lock.lock(); defer { lock.unlock() }
        if ["idle", "needs_approval"].contains(activity) { working.remove(session) } else { working.insert(session) }
    }

    func resetBusy() { lock.lock(); working = []; lock.unlock() }

    /// 读取开（本机源名）
    func enabled(_ name: String) -> Bool { lock.lock(); defer { lock.unlock() }; return !readOff.contains(name) }
    /// 持续同步开
    func syncing(_ name: String) -> Bool { lock.lock(); defer { lock.unlock() }; return !syncOff.contains(name) }

    /// sources.list 的一行对这台电脑的读取开关：整源开着、且数据源页里这台那一行（devices）没关。
    /// 只看整源的话，单关这台时 Core 不收、这里却照读照传，每轮白读一遍库、白做一遍取字
    static func readOn(_ row: [String: Any], device: String) -> Bool {
        guard row["read_enabled"] as? Bool ?? true else { return false }
        let mine = (row["devices"] as? [[String: Any]])?.first { $0["device_id"] as? String == device }
        return mine?["read_enabled"] as? Bool ?? true
    }

    func set(_ name: String, read: Bool, sync: Bool) {
        lock.lock(); defer { lock.unlock() }
        if read { readOff.remove(name) } else { readOff.insert(name) }
        if sync { syncOff.remove(name) } else { syncOff.insert(name) }
    }

    /// Core 拒收（ingest 模块关着、老 Core 没有 sources.*、条目不合法）时按 Core 数据源 id 暂停一阵，免得每轮都重新拷库再被拒；"*" = 全部
    func pause(_ source: String, now: Date = Date()) { lock.lock(); pausedUntil[source] = now.addingTimeInterval(Self.backoff); lock.unlock() }

    func paused(_ source: String, now: Date = Date()) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return [source, "*"].contains { (pausedUntil[$0] ?? .distantPast) > now }
    }

    func resetPause() { lock.lock(); pausedUntil = [:]; lock.unlock() }

    /// 哪些 Core 错误码值得退避：整体不收 → "*"，这个来源不收 → 数据源 id；not_found（没登记）由 IngestHub 重新登记，断线、超时照常下轮重试
    static func backoffKey(_ code: String, source: String) -> String? {
        switch code {
        case "module_disabled", "method_not_found", "unknown_method": return "*"
        case "bad_request": return source
        default: return nil
        }
    }
}

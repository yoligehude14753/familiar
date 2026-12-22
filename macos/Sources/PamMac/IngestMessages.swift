// iMessage / 短信（Mac 信息 App）数据源（FAMILIAR C0/C1' 设计 §2.1 E 行、§10 #2：正文全量）：~/Library/Messages/chat.db 复制后只读，
// ROWID 游标（借 Muse EndoIMessageSyncSource：基线从 90 天前第一条开始；更早的由 history 模式按 ROWID 从新到旧读完，游标 h_id），回表情回应（associated_message_type ≠ 0）和群事件（item_type ≠ 0）不收。
// 新系统 text 常为空、正文在 attributedBody（NSArchiver typedstream）里，这里按 NSString 段取出。验证码抹掉（Ingest.redact）。
// 对账（每天）：最近 7 天被编辑 / 撤回的消息重发一次（编辑后的正文，或 imessage.retracted）。需要完全磁盘访问。只依赖 Foundation。
import Foundation

final class MessagesSource: SyncSource {
    let name = "imessage"
    let forwardInterval: TimeInterval = 5 * 60
    let reconcileInterval: TimeInterval = Ingest.day
    let db: URL
    var hasHistory: Bool { true }

    init(home: String = NSHomeDirectory()) { db = URL(fileURLWithPath: home + "/Library/Messages/chat.db") }
    init(db: URL) { self.db = db }

    func available() -> Bool { FileManager.default.fileExists(atPath: db.deletingLastPathComponent().path) }

    /// message.date：2001-01-01 起；macOS 10.13 起是纳秒，之前是秒
    static let appleEpoch = 978_307_200.0
    static func unix(_ v: Int64) -> Double { v > 100_000_000_000 ? Double(v) / 1e9 + appleEpoch : Double(v) + appleEpoch }
    static func apple(_ unix: Double, nanos: Bool) -> Int64 { nanos ? Int64((unix - appleEpoch) * 1e9) : Int64(unix - appleEpoch) }

    func next(_ mode: SyncMode, cursor: [String: String], limit: Int, now: Date) throws -> IngestBatch {
        let rd = try SQLiteReader(opening: db)
        let cols = rd.columns("message")
        guard cols.contains("ROWID"), cols.contains("date") else { throw IngestError.failed("messages_schema") }
        let nanos = (try rd.query("SELECT MAX(date) AS d FROM message").first?.i64("d") ?? 0) > 100_000_000_000
        var c = cursor
        let unix = now.timeIntervalSince1970
        if c["rowid"] == nil {
            // 基线：90 天前之后的第一条（之前的不回填）
            let since = Self.apple(unix - Ingest.backfillWindow, nanos: nanos)
            let first = try rd.query("SELECT MIN(ROWID) AS r FROM message WHERE date >= ?", [since]).first?.i64("r")
            let maxID = try rd.query("SELECT MAX(ROWID) AS r FROM message").first?.i64("r") ?? 0
            c["rowid"] = String(first.map { $0 - 1 } ?? maxID)
        }
        let opt = { (col: String, expr: String) in cols.contains(col) ? expr : "NULL AS \(col)" }
        let select = """
            SELECT m.ROWID AS rowid, m.guid AS guid, m.text AS text, \(opt("attributedBody", "m.attributedBody AS attributedBody")),
                   m.date AS date, m.is_from_me AS from_me, m.service AS service, h.id AS handle,
                   c.chat_identifier AS chat, c.display_name AS chat_name, c.ROWID AS chat_id,
                   \(opt("associated_message_type", "m.associated_message_type AS associated_message_type")),
                   \(opt("item_type", "m.item_type AS item_type")), \(opt("cache_has_attachments", "m.cache_has_attachments AS cache_has_attachments")),
                   \(opt("date_edited", "m.date_edited AS date_edited")), \(opt("date_retracted", "m.date_retracted AS date_retracted"))
            FROM message m
            LEFT JOIN handle h ON h.ROWID = m.handle_id
            LEFT JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
            LEFT JOIN chat c ON c.ROWID = cmj.chat_id
            """
        let rows: [[String: Any]]
        let reconcile = mode == .reconcile
        if mode == .history {
            if c["h_id"] == nil {  // 起点：回填窗口里的第一条（90 天前那一条）
                let since = Self.apple(unix - Ingest.backfillWindow, nanos: nanos)
                let first = try rd.query("SELECT MIN(ROWID) AS r FROM message WHERE date >= ?", [since]).first?.i64("r")
                let maxID = try rd.query("SELECT MAX(ROWID) AS r FROM message").first?.i64("r") ?? 0
                c["h_id"] = String(first ?? (maxID + 1))
            }
            rows = try rd.query(select + " WHERE m.ROWID < ? ORDER BY m.ROWID DESC LIMIT ?", [Int64(c["h_id"] ?? "0") ?? 0, limit])
        } else if reconcile {
            guard cols.contains("date_edited") || cols.contains("date_retracted") else { return IngestBatch(items: [], cursor: c, more: false) }
            let since = Self.apple(unix - 7 * Ingest.day, nanos: nanos)
            let after = Int64(c["r_rowid"] ?? "0") ?? 0
            let cond = [cols.contains("date_edited") ? "m.date_edited > 0" : nil, cols.contains("date_retracted") ? "m.date_retracted > 0" : nil]
                .compactMap { $0 }.joined(separator: " OR ")
            rows = try rd.query(select + " WHERE m.ROWID > ? AND m.date >= ? AND (\(cond)) ORDER BY m.ROWID LIMIT ?", [after, since, limit])
        } else {
            rows = try rd.query(select + " WHERE m.ROWID > ? ORDER BY m.ROWID LIMIT ?", [Int64(c["rowid"] ?? "0") ?? 0, limit])
        }
        var items: [Observation] = []
        var last = Int64(c[reconcile ? "r_rowid" : "rowid"] ?? "0") ?? 0
        var seen = Set<Int64>()
        for r in rows {
            let rowid = r.i64("rowid") ?? 0
            last = max(last, rowid)
            guard seen.insert(rowid).inserted else { continue }  // 同一条消息挂在多个会话（极少）只收一次
            guard (r.i64("associated_message_type") ?? 0) == 0, (r.i64("item_type") ?? 0) == 0 else { continue }
            let guid = r.s("guid")
            let at = Date(timeIntervalSince1970: Self.unix(r.i64("date") ?? 0))
            let chat = r.s("chat_name").isEmpty ? r.s("chat") : r.s("chat_name")
            let handle = r.s("handle")
            let fromMe = (r.i64("from_me") ?? 0) != 0
            var meta: [String: Any] = ["chat": chat, "chat_id": r.i64("chat_id") ?? 0, "from_me": fromMe,
                                       "service": r.s("service"), "handle": handle]
            if (r.i64("date_retracted") ?? 0) > 0 {
                items.append(Observation(kind: "imessage.retracted", observedAt: at, text: "", rawRef: "imessage:\(guid)",
                                         entities: [handle].filter { !$0.isEmpty }, meta: meta, hashKey: "retracted:\(guid)"))
                continue
            }
            var body = r.s("text")
            if body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, let ab = r["attributedBody"] as? Data { body = Self.attributedText(ab) ?? "" }
            body = body.replacingOccurrences(of: "\u{FFFC}", with: "").trimmingCharacters(in: .whitespacesAndNewlines)
            let hasAtt = (r.i64("cache_has_attachments") ?? 0) != 0
            if hasAtt { meta["has_attachments"] = true }
            guard !body.isEmpty || hasAtt else { continue }
            if (r.i64("date_edited") ?? 0) > 0 { meta["edited"] = true }
            let who = fromMe ? "me" : (handle.isEmpty ? "?" : handle)
            let text = "\(who): " + (body.isEmpty ? "[attachment]" : Ingest.redact(body))
            items.append(Observation(kind: "imessage.message", observedAt: at, text: text, rawRef: "imessage:\(guid)",
                                     entities: Array(Set([handle, chat].filter { !$0.isEmpty })).sorted(), meta: meta))
        }
        let more = rows.count >= limit
        if mode == .history {
            if let l = rows.last, let id = l.i64("rowid") {
                c["h_id"] = String(id)
                c["h_oldest"] = Ingest.fmt(Self.unix(l.i64("date") ?? 0).rounded())
            }
            c["h_state"] = more ? "reading" : "done"
            c["h_left"] = String((try? rd.query("SELECT COUNT(*) AS n FROM message WHERE ROWID < ?", [Int64(c["h_id"] ?? "0") ?? 0]).first?.i64("n")) ?? 0)
            return IngestBatch(items: items, cursor: c, more: more)
        }
        if reconcile { c["r_rowid"] = more ? String(last) : nil } else { c["rowid"] = String(last) }
        return IngestBatch(items: items, cursor: c, more: more)
    }

    /// attributedBody（typedstream）里第一个 NSString 的内容：类名后跟 0x2B（'+'）和长度（< 0x80 一字节；0x81 两字节、0x82 四字节小端）
    static func attributedText(_ d: Data) -> String? {
        let b = [UInt8](d)
        let marker = [UInt8]("NSString".utf8)
        guard let at = find(b, marker, from: 0) else { return nil }
        var i = at + marker.count
        while i < b.count, b[i] != 0x2B { i += 1 }
        i += 1
        guard i < b.count else { return nil }
        var len = 0
        switch b[i] {
        case 0x81:
            guard i + 2 < b.count else { return nil }
            len = Int(b[i + 1]) | Int(b[i + 2]) << 8; i += 3
        case 0x82:
            guard i + 4 < b.count else { return nil }
            len = Int(b[i + 1]) | Int(b[i + 2]) << 8 | Int(b[i + 3]) << 16 | Int(b[i + 4]) << 24; i += 5
        default:
            len = Int(b[i]); i += 1
        }
        guard len > 0, i + len <= b.count else { return nil }
        return String(bytes: b[i..<i + len], encoding: .utf8)
    }

    static func find(_ hay: [UInt8], _ needle: [UInt8], from: Int) -> Int? {
        guard needle.count <= hay.count else { return nil }
        var i = from
        while i + needle.count <= hay.count {
            if hay[i] == needle[0], Array(hay[i..<i + needle.count]) == needle { return i }
            i += 1
        }
        return nil
    }
}

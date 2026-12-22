// Apple Mail 数据源（FAMILIAR C0/C1' 设计 §2.1 E 行、§10 #2：头部和正文都同步）：读 ~/Library/Mail/V*/MailData/Envelope Index 的副本，
// ROWID 游标（借 Muse EndoEmailSyncSource），首次回填近 90 天，之后 history 模式按收信时间从新到旧把 since 之前的读完（游标 h_t / h_id）；正文从对应的 .emlx 读（IngestMIME），验证码和重置链接抹掉（Ingest.redact）。
// 废纸篓 / 垃圾邮件 / 已删的不收。正文还没下载（只有头）的先发头，对账时（每天，最近 7 天）补上正文再发一次（content_hash 不同）。
// 需要完全磁盘访问。只依赖 Foundation，可单独编译测试。
import Foundation

final class MailSource: SyncSource {
    let name = "mail"
    let forwardInterval: TimeInterval = 15 * 60
    let reconcileInterval: TimeInterval = Ingest.day
    let mailRoot: URL
    var hasHistory: Bool { true }

    init(home: String = NSHomeDirectory()) { mailRoot = URL(fileURLWithPath: home + "/Library/Mail") }
    init(mailRoot: URL) { self.mailRoot = mailRoot }

    /// V 目录：PersistenceInfo.plist 的 LastUsedVersionDirectoryName，否则编号最大的 V*
    func versionDir() -> URL? {
        let fm = FileManager.default
        guard let kids = try? fm.contentsOfDirectory(atPath: mailRoot.path) else { return nil }
        let vs = kids.filter { $0.hasPrefix("V") && Int($0.dropFirst()) != nil }.sorted { Int($0.dropFirst())! < Int($1.dropFirst())! }
        for v in vs.reversed() {
            let info = mailRoot.appendingPathComponent(v).appendingPathComponent("MailData/PersistenceInfo.plist")
            if let d = try? Data(contentsOf: info), let o = try? PropertyListSerialization.propertyList(from: d, format: nil) as? [String: Any],
               let last = o["LastUsedVersionDirectoryName"] as? String, kids.contains(last) {
                return mailRoot.appendingPathComponent(last)
            }
        }
        return vs.last.map { mailRoot.appendingPathComponent($0) }
    }

    var index: URL? { versionDir()?.appendingPathComponent("MailData/Envelope Index") }

    func available() -> Bool {
        let fm = FileManager.default
        if let i = index { return fm.fileExists(atPath: i.path) }
        return fm.fileExists(atPath: mailRoot.path)
    }

    static func skippedMailbox(_ url: String) -> Bool {
        let l = (url.removingPercentEncoding ?? url).lowercased()
        return ["trash", "deleted messages", "deleted items", "junk", "spam", "垃圾", "已删除", "废纸篓"].contains { l.contains($0) }
    }

    func next(_ mode: SyncMode, cursor: [String: String], limit: Int, now: Date) throws -> IngestBatch {
        guard let idx = index else { throw IngestError.permission("full_disk_access") }
        emlxIndex = nil
        let rd = try SQLiteReader(opening: idx)
        let cols = rd.columns("messages")
        guard cols.contains("date_received") else { throw IngestError.failed("mail_schema") }
        let unix = now.timeIntervalSince1970
        var c = cursor
        if c["since"] == nil { c["since"] = Ingest.fmt((unix - Ingest.backfillWindow).rounded()) }
        let since = Ingest.epoch(c["since"]) ?? 0
        let reconcile = mode == .reconcile, history = mode == .history
        let after = reconcile ? (Int64(c["r_rowid"] ?? "0") ?? 0) : (Int64(c["rowid"] ?? "0") ?? 0)
        // 往更早读：(收信时间, ROWID) 从 since 往下，严格递减
        let hT = Ingest.epoch(c["h_t"]) ?? since, hID = Int64(c["h_id"] ?? "") ?? Int64.max
        let from = reconcile ? max(since, unix - 7 * Ingest.day) : since
        let del = cols.contains("deleted") ? "AND (m.deleted IS NULL OR m.deleted = 0)" : ""
        let mid = cols.contains("message_id") ? "m.message_id AS mid," : ""
        // 对账只看最近 7 天里上次没拿到正文的（body_missing 记在游标的 missing 列表里）
        let missing = Set((c["missing"] ?? "").split(separator: ",").compactMap { Int64($0) })
        let rows = try rd.query("""
            SELECT m.ROWID AS rowid, \(mid) m.date_received AS t, m.date_sent AS sent, s.subject AS subject, m.subject_prefix AS prefix,
                   a.address AS from_addr, a.comment AS from_name, mb.url AS mailbox, m.read AS read, m.flagged AS flagged
            FROM messages m
            LEFT JOIN subjects s ON s.ROWID = m.subject
            LEFT JOIN addresses a ON a.ROWID = m.sender
            LEFT JOIN mailboxes mb ON mb.ROWID = m.mailbox
            WHERE \(history ? "(m.date_received < ? OR (m.date_received = ? AND m.ROWID < ?))" : "m.ROWID > ? AND m.date_received >= ?") \(del)
            ORDER BY \(history ? "m.date_received DESC, m.ROWID DESC" : "m.ROWID") LIMIT ?
            """, history ? [hT, hT, hID, limit] : [after, from, limit])
        let ids = rows.compactMap { $0.i64("rowid") }
        var recips: [Int64: [(Int64, String)]] = [:]
        if !ids.isEmpty, rd.tables().contains("recipients") {
            let rr = try rd.query("""
                SELECT r.message AS msg, r.type AS type, a.address AS addr, a.comment AS name FROM recipients r
                JOIN addresses a ON a.ROWID = r.address WHERE r.message IN (\(ids.map(String.init).joined(separator: ","))) ORDER BY r.position
                """)
            for r in rr {
                let n = r.s("name"), a = r.s("addr")
                recips[r.i64("msg") ?? 0, default: []].append((r.i64("type") ?? 0, n.isEmpty ? a : "\(n) <\(a)>"))
            }
        }
        var items: [Observation] = []
        var newMissing = missing
        var last = after
        for r in rows {
            let rowid = r.i64("rowid") ?? 0
            last = rowid
            let mbox = r.s("mailbox")
            guard !Self.skippedMailbox(mbox) else { continue }
            if reconcile && !missing.contains(rowid) { continue }
            let body = loadBody(rowid: rowid, mailbox: mbox)
            if body == nil { newMissing.insert(rowid) } else { newMissing.remove(rowid) }
            let subject = r.s("prefix") + r.s("subject")
            let fromName = r.s("from_name"), fromAddr = r.s("from_addr")
            let from = fromName.isEmpty ? fromAddr : "\(fromName) <\(fromAddr)>"
            let to = (recips[rowid] ?? []).filter { $0.0 == 0 }.map(\.1)
            let cc = (recips[rowid] ?? []).filter { $0.0 == 1 }.map(\.1)
            var text = "From: \(from)\nTo: \(to.joined(separator: ", "))\n"
            if !cc.isEmpty { text += "Cc: \(cc.joined(separator: ", "))\n" }
            text += "Subject: \(subject)\n\n" + Ingest.redact(body?.text ?? "")
            var meta: [String: Any] = ["mailbox": Self.mailboxName(mbox), "from": from, "to": to, "subject": subject,
                                       "read": (r.i64("read") ?? 0) != 0, "flagged": (r.i64("flagged") ?? 0) != 0,
                                       "body_status": body == nil ? "missing" : "ok"]
            if !cc.isEmpty { meta["cc"] = cc }
            if let b = body, !b.attachments.isEmpty { meta["attachments"] = b.attachments }
            if let m = r["mid"] as? String { meta["message_id"] = m }
            let ents = [fromAddr] + (recips[rowid] ?? []).map(\.1)
            items.append(Observation(kind: "mail.message", observedAt: Date(timeIntervalSince1970: r.dbl("t") ?? unix), text: text,
                                     rawRef: "mail:\(rowid)", entities: Array(Set(ents.filter { !$0.isEmpty })).sorted(), meta: meta))
        }
        let more = rows.count >= limit
        if history {
            if let l = rows.last { c["h_t"] = Ingest.fmt(l.dbl("t") ?? hT); c["h_id"] = String(l.i64("rowid") ?? 0); c["h_oldest"] = c["h_t"] }
            c["h_state"] = more ? "reading" : "done"
            c["h_left"] = more ? String((try? rd.query("SELECT COUNT(*) AS n FROM messages m WHERE m.date_received < ? \(del)", [Ingest.epoch(c["h_t"]) ?? hT]).first?.i64("n")) ?? 0) : "0"
            return IngestBatch(items: items, cursor: c, more: more)
        }
        if reconcile {
            c["r_rowid"] = more ? String(last) : nil
        } else {
            c["rowid"] = String(last)
        }
        // missing 只留最近的 500 个，别让游标无限长
        c["missing"] = newMissing.sorted().suffix(500).map(String.init).joined(separator: ",")
        if c["missing"]?.isEmpty == true { c["missing"] = nil }
        return IngestBatch(items: items, cursor: c, more: more)
    }

    /// imap://<账户 id>/INBOX → INBOX
    static func mailboxName(_ url: String) -> String {
        let u = url.removingPercentEncoding ?? url
        guard let r = u.range(of: "://") else { return u }
        let rest = u[r.upperBound...]
        guard let slash = rest.firstIndex(of: "/") else { return String(rest) }
        return String(rest[rest.index(after: slash)...])
    }

    /// mailboxes.url → 本地 .mbox 目录：<V>/<账户 id>/<路径段>.mbox/...（每段都带 .mbox）
    func mailboxDir(_ url: String) -> URL? {
        guard let v = versionDir() else { return nil }
        let u = url.removingPercentEncoding ?? url
        guard let r = u.range(of: "://") else { return nil }
        let rest = u[r.upperBound...].split(separator: "/").map(String.init)
        guard let account = rest.first else { return nil }
        var d = v.appendingPathComponent(account)
        for seg in rest.dropFirst() { d = d.appendingPathComponent(seg + ".mbox") }
        return d
    }

    /// 消息文件在 <mbox>/<uuid>/Data/<ROWID/1000 各位倒序>/Messages/<ROWID>.emlx（或 .partial.emlx）
    static func shardPath(_ rowid: Int64) -> String {
        let k = rowid / 1000
        guard k > 0 else { return "Messages" }
        return String(String(k).reversed()).map(String.init).joined(separator: "/") + "/Messages"
    }

    private var emlxIndex: [Int64: URL]?

    func findEmlx(rowid: Int64, mailbox: String) -> URL? {
        let fm = FileManager.default
        if let mb = mailboxDir(mailbox), let kids = try? fm.contentsOfDirectory(atPath: mb.path) {
            for k in kids {
                let base = mb.appendingPathComponent(k).appendingPathComponent("Data").appendingPathComponent(Self.shardPath(rowid))
                for ext in ["emlx", "partial.emlx"] {
                    let f = base.appendingPathComponent("\(rowid).\(ext)")
                    if fm.fileExists(atPath: f.path) { return f }
                }
            }
        }
        // 目录约定对不上时（本地邮箱、Exchange 路径不同）退回全量索引，同一批内复用
        if emlxIndex == nil {
            var idx: [Int64: URL] = [:]
            if let v = versionDir(), let e = fm.enumerator(at: v, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]) {
                for case let u as URL in e where u.pathExtension == "emlx" {
                    let stem = u.lastPathComponent.components(separatedBy: ".").first ?? ""
                    if let n = Int64(stem) { idx[n] = u }
                }
            }
            emlxIndex = idx
        }
        return emlxIndex?[rowid]
    }

    func loadBody(rowid: Int64, mailbox: String) -> MIME.Message? {
        guard let f = findEmlx(rowid: rowid, mailbox: mailbox), let d = try? Data(contentsOf: f) else { return nil }
        return MIME.parse(MIME.emlxPayload(d))
    }
}

// 日历 / 提醒事项 / 通讯录（FAMILIAR C0/C1' 设计 §2.1 D 行）：基线差分型（借 Muse Calendar / Reminders / Contacts SyncSource）。
// 日历窗口 [-7 天, +30 天]（窗口之前的由 history 模式按一年一段从新到旧读完，不进基线）、提醒全量、通讯录整本；每次读当前快照对基线差分，新增 / 变化发观察，消失的发 *.removed。
// 触发：EventKit / Contacts 的变更通知（IngestPIMStore 接）+ 每 15 分钟兜底 + 每天对账（同一次全量差分）。
// 这里只有纯逻辑，系统框架的读取由 provider 闭包给（真实实现在 IngestPIMStore.swift），可单独编译测试。
import Foundation

struct PIMEvent {
    var id: String
    var title: String
    var start: Date
    var end: Date
    var allDay = false
    var location = ""
    var notes = ""
    var calendar = ""
    var attendees: [String] = []
    var organizer = ""
    var url = ""
}

struct PIMReminder {
    var id: String
    var title: String
    var list = ""
    var due: Date?
    var completed = false
    var completedAt: Date?
    var notes = ""
    var priority = 0
    var modifiedAt: Date?
}

struct PIMContact {
    var id: String
    var name: String
    var organization = ""
    var jobTitle = ""
    var emails: [String] = []
    var phones: [String] = []
    var birthday = ""
    var addresses: [String] = []
}

final class PIMSnapshotSource: SyncSource {
    let name: String
    let forwardInterval: TimeInterval = 15 * 60
    let reconcileInterval: TimeInterval = Ingest.day
    let removedKind: String
    let isAvailable: () -> Bool
    /// 读当前快照；缺权限抛 IngestError.permission
    let snapshot: (Date) throws -> [SnapshotItem]
    /// 窗口之前 [from, to) 的项（日历）；nil = 没有更早的可读
    let older: ((Date, Date) throws -> [SnapshotItem])?

    init(name: String, removedKind: String, available: @escaping () -> Bool, snapshot: @escaping (Date) throws -> [SnapshotItem],
         older: ((Date, Date) throws -> [SnapshotItem])? = nil) {
        self.name = name
        self.removedKind = removedKind
        self.isAvailable = available
        self.snapshot = snapshot
        self.older = older
    }

    func available() -> Bool { isAvailable() }
    var hasHistory: Bool { older != nil }

    func next(_ mode: SyncMode, cursor: [String: String], limit: Int, now: Date) throws -> IngestBatch {
        if mode == .history, let older { return try Self.history(older, cursor: cursor, now: now) }
        return BaselineDiff.step(try snapshot(now), cursor: cursor, removedKind: removedKind, limit: limit, now: now)
    }

    /// 往更早读：游标 h_t = 已读到的那一段的起点（第一次是窗口起点），一批读再往前一年，从新到旧，读到 Ingest.historyFloor 为止
    static func history(_ older: (Date, Date) throws -> [SnapshotItem], cursor: [String: String], now: Date) throws -> IngestBatch {
        var c = cursor
        let to = Ingest.epoch(c["h_t"]) ?? (now.timeIntervalSince1970 - calendarWindow.before)
        let from = max(Ingest.historyFloor, to - 365 * Ingest.day)
        let items = try older(Date(timeIntervalSince1970: from), Date(timeIntervalSince1970: to))
            .map(\.observation).sorted { $0.observedAt > $1.observedAt }
        let more = from > Ingest.historyFloor
        c["h_t"] = Ingest.fmt(from); c["h_oldest"] = Ingest.fmt(from)
        c["h_state"] = more ? "reading" : "done"
        return IngestBatch(items: items, cursor: c, more: more)
    }

    // MARK: 快照项

    static let calendarWindow: (before: TimeInterval, after: TimeInterval) = (7 * Ingest.day, 30 * Ingest.day)

    static func iso(_ d: Date, allDay: Bool = false) -> String {
        let f = ISO8601DateFormatter()
        f.formatOptions = allDay ? [.withFullDate] : [.withInternetDateTime]
        if !allDay { f.timeZone = .current }
        return f.string(from: d)
    }

    static func item(_ e: PIMEvent) -> SnapshotItem {
        var lines = [e.title.isEmpty ? "(untitled)" : e.title]
        lines.append(e.allDay ? iso(e.start, allDay: true) : "\(iso(e.start)) – \(iso(e.end))")
        if !e.location.isEmpty { lines.append(e.location) }
        if !e.attendees.isEmpty { lines.append(e.attendees.joined(separator: ", ")) }
        let notes = e.notes.trimmingCharacters(in: .whitespacesAndNewlines)
        if !notes.isEmpty { lines.append(Ingest.redact(String(notes.prefix(4000)))) }
        let text = lines.joined(separator: "\n")
        var meta: [String: Any] = ["calendar": e.calendar, "start": iso(e.start), "end": iso(e.end), "all_day": e.allDay, "title": e.title]
        if !e.location.isEmpty { meta["location"] = e.location }
        if !e.attendees.isEmpty { meta["attendees"] = e.attendees }
        if !e.organizer.isEmpty { meta["organizer"] = e.organizer }
        if !e.url.isEmpty { meta["url"] = Ingest.redactURL(e.url) }
        let raw = "calendar:" + e.id
        let o = Observation(kind: "calendar.event", observedAt: e.start, text: text, rawRef: raw,
                            entities: ([e.location, e.organizer] + e.attendees).filter { !$0.isEmpty }, meta: meta)
        return SnapshotItem(id: raw, hash: Ingest.sha256(text + "|" + e.calendar), observation: o)
    }

    static func item(_ r: PIMReminder, now: Date) -> SnapshotItem {
        var lines = [(r.completed ? "[x] " : "[ ] ") + r.title]
        if let d = r.due { lines.append("due \(iso(d))") }
        let notes = r.notes.trimmingCharacters(in: .whitespacesAndNewlines)
        if !notes.isEmpty { lines.append(Ingest.redact(String(notes.prefix(4000)))) }
        let text = lines.joined(separator: "\n")
        var meta: [String: Any] = ["list": r.list, "completed": r.completed, "title": r.title, "priority": r.priority]
        if let d = r.due { meta["due"] = iso(d) }
        if let d = r.completedAt { meta["completed_at"] = iso(d) }
        let raw = "reminder:" + r.id
        let o = Observation(kind: "reminder", observedAt: r.completedAt ?? r.modifiedAt ?? r.due ?? now, text: text, rawRef: raw, meta: meta)
        return SnapshotItem(id: raw, hash: Ingest.sha256(text + "|" + r.list), observation: o)
    }

    static func item(_ c: PIMContact, now: Date) -> SnapshotItem {
        var head = c.name
        let work = [c.jobTitle, c.organization].filter { !$0.isEmpty }.joined(separator: " @ ")
        if !work.isEmpty { head += head.isEmpty ? work : " · " + work }
        var lines = [head.isEmpty ? "(no name)" : head]
        lines += c.emails + c.phones + c.addresses
        if !c.birthday.isEmpty { lines.append("birthday \(c.birthday)") }
        let text = lines.joined(separator: "\n")
        var meta: [String: Any] = ["name": c.name]
        if !c.organization.isEmpty { meta["organization"] = c.organization }
        if !c.jobTitle.isEmpty { meta["job_title"] = c.jobTitle }
        if !c.emails.isEmpty { meta["emails"] = c.emails }
        if !c.phones.isEmpty { meta["phones"] = c.phones }
        if !c.birthday.isEmpty { meta["birthday"] = c.birthday }
        let raw = "contact:" + c.id
        let o = Observation(kind: "contact", observedAt: now, text: text, rawRef: raw,
                            entities: ([c.name, c.organization] + c.emails).filter { !$0.isEmpty }, meta: meta,
                            hashKey: raw + "\n" + text)
        return SnapshotItem(id: raw, hash: Ingest.sha256(text), observation: o)
    }
}

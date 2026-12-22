// 日历 / 提醒事项 / 通讯录 / 位置的数据行 → device.data 条目和命令返回（字段同 Android，Core 渲染见 core/src/pam/ingest/android.py）。
// 系统框架（EventKit、Contacts、CoreLocation）在 ios/Familiar/Node 里读出这些值类型，这里只管拼字段、比指纹，Mac 上能测。
import CryptoKit
import Foundation

struct EventRow: Equatable {
    var id: String
    var title: String
    var start: Date
    var end: Date
    var allDay: Bool
    var location: String = ""
    var calendar: String = ""
    var calendarID: String = ""
    var notes: String = ""
    var recurring: Bool = false
    var timeZone: String = ""
    var writable: Bool = true
    var alarms: [Int] = []

    static let descMax = 2000

    /// 全天事件的 end 写含当天的最后一天（EventKit 的 endDate 是最后一天 23:59:59）
    func json(_ tz: TimeZone = .current) -> [String: Any] {
        let desc = notes.count > Self.descMax ? String(notes.prefix(Self.descMax)) + "…" : notes
        return [
            "event_id": id, "title": title,
            "start": allDay ? NodeTime.day(start, tz) : NodeTime.iso(start, tz),
            "end": allDay ? NodeTime.day(max(start, end.addingTimeInterval(-1)), tz) : NodeTime.iso(end, tz),
            "all_day": allDay, "location": location, "calendar": calendar, "calendar_id": calendarID,
            "description": desc, "recurring": recurring, "timezone": timeZone, "writable": writable,
            "has_reminders": !alarms.isEmpty, "reminders": alarms.map { ["minutes": $0, "method": "alert"] },
        ]
    }

    func matches(_ q: String) -> Bool {
        let k = q.lowercased()
        return [title, location, notes].contains { $0.lowercased().contains(k) }
    }
}

struct ReminderRow: Equatable {
    var id: String
    var title: String
    var due: Date?
    var dueHasTime = true
    var completed = false
    var completedAt: Date?
    var list = ""
    var notes = ""
    /// EventKit：0 没设，1–4 高，5 中，6–9 低
    var priority = 0
    var lastUpdated: Date?
    var repeatRule = "none"

    /// device.data reminders 条目（core ingest/android.py 的 _ios_reminder）
    func item(_ tz: TimeZone = .current) -> [String: Any] {
        var o: [String: Any] = ["reminder_id": id, "title": title, "completed": completed]
        if let d = due { o["due"] = dueHasTime ? NodeTime.iso(d, tz) : NodeTime.day(d, tz) }
        if let c = completedAt { o["completed_at"] = NodeTime.iso(c, tz) }
        if !list.isEmpty { o["list"] = list }
        if !notes.isEmpty { o["notes"] = String(notes.prefix(1000)) }
        if priority > 0 { o["priority"] = priority }
        if let u = lastUpdated { o["last_updated"] = NodeTime.iso(u, tz) }
        return o
    }

    /// reminder.set / reminder.list 的返回（同 Android ReminderStore.json：reminder_id、title、body、time_local、repeat、status）
    func command(_ tz: TimeZone = .current) -> [String: Any] {
        ["reminder_id": id, "title": title, "body": notes, "time_local": due.map { NodeTime.iso($0, tz) } ?? "", "repeat": repeatRule,
         "status": completed ? "done" : "scheduled", "list": list]
    }
}

struct ContactRow: Equatable {
    struct Typed: Equatable { var value: String; var type: String }
    var id: String
    var name: String
    var phones: [Typed] = []
    var emails: [Typed] = []
    var organization = ""
    var jobTitle = ""
    var note = ""

    func json() -> [String: Any] {
        ["contact_id": id, "name": name,
         "phones": phones.map { ["number": $0.value, "type": $0.type] },
         "emails": emails.map { ["address": $0.value, "type": $0.type] },
         "organization": organization, "job_title": jobTitle, "note": note]
    }

    /// 内容指纹：通讯录没有可靠的修改时间，比这个找出变了的
    var fingerprint: String {
        let s = [name, phones.map { $0.type + ":" + $0.value }.joined(separator: ","), emails.map { $0.type + ":" + $0.value }.joined(separator: ","),
                 organization, jobTitle, note].joined(separator: "\u{1f}")
        return SHA256.hash(data: Data(s.utf8)).prefix(12).map { String(format: "%02x", $0) }.joined()
    }

    func matches(_ q: String) -> Bool {
        let k = q.lowercased()
        let digits = k.filter(\.isNumber)
        return name.lowercased().contains(k) || emails.contains { $0.value.lowercased().contains(k) }
            || (digits.count >= 3 && phones.contains { $0.value.filter(\.isNumber).contains(digits) })
    }
}

enum ContactsDiff {
    /// 上次传过的指纹（id → 指纹）对现在的通讯录：变了 / 新的要传，不在了的发删除
    static func diff(old: [String: String], now: [ContactRow]) -> (changed: [ContactRow], deleted: [String]) {
        let ids = Set(now.map(\.id))
        return (now.filter { old[$0.id] != $0.fingerprint }, old.keys.filter { !ids.contains($0) }.sorted())
    }

    static func items(changed: [ContactRow], deleted: [String], at: Date, _ tz: TimeZone = .current) -> [[String: Any]] {
        let t = NodeTime.iso(at, tz)
        return changed.map { var o = $0.json(); o["last_updated"] = t; return o }
            + deleted.map { ["contact_id": $0, "change": "delete", "deleted_at": t] }
    }
}

/// 联系人写入的参数（同 Android ContactsCommands：phones / emails 每项 {number|address, type} 或直接写字符串）
enum ContactInput {
    static let phoneTypes = ["mobile", "home", "work", "main", "work_mobile", "fax_work", "fax_home", "pager", "other", "iphone"]
    static let emailTypes = ["home", "work", "mobile", "other"]

    static func typed(_ v: Any?, key: String, types: [String], fallback: String) throws -> [ContactRow.Typed]? {
        guard let v, !(v is NSNull) else { return nil }
        let arr: [Any]
        if let s = v as? String { arr = s.trimmingCharacters(in: .whitespaces).isEmpty ? [] : [s] } else if let a = v as? [Any] { arr = a } else {
            throw ItemError("\(key) 要是数组")
        }
        return try arr.compactMap { e -> ContactRow.Typed? in
            if let s = e as? String { let t = s.trimmingCharacters(in: .whitespaces); return t.isEmpty ? nil : .init(value: t, type: fallback) }
            guard let o = e as? [String: Any] else { throw ItemError("\(key) 的每一项要是对象或字符串") }
            guard let val = PimArgs.trimmed(o, key == "phones" ? "number" : "address") else { return nil }
            let t = PimArgs.trimmed(o, "type")?.lowercased() ?? fallback
            return .init(value: val, type: types.contains(t) ? t : "other")
        }
    }

    static func phones(_ o: [String: Any]) throws -> [ContactRow.Typed]? { try typed(o["phones"], key: "phones", types: phoneTypes, fallback: "mobile") }
    static func emails(_ o: [String: Any]) throws -> [ContactRow.Typed]? { try typed(o["emails"], key: "emails", types: emailTypes, fallback: "home") }

    static func id(_ o: [String: Any]) throws -> String {
        guard let id = PimArgs.trimmed(o, "contact_id") else { throw ItemError("缺少 contact_id（用 contacts.search 返回的 contact_id）") }
        return id
    }
}

/// 日历 / 提醒事项的增量：EventKit 只通知「有变化」不说哪条，按上报条目的指纹比出变了的和不在了的
enum Fingerprint {
    static func of(_ o: [String: Any]) -> String {
        let d = (try? JSONSerialization.data(withJSONObject: o, options: [.sortedKeys])) ?? Data()
        return SHA256.hash(data: d).prefix(12).map { String(format: "%02x", $0) }.joined()
    }

    /// now：id → 条目。回要传的条目（新的、变了的）和不在了的 id
    static func diff(old: [String: String], now: [String: [String: Any]]) -> (changed: [[String: Any]], deleted: [String], prints: [String: String]) {
        let prints = now.mapValues(of)
        let changed = now.keys.sorted().filter { old[$0] != prints[$0] }.compactMap { now[$0] }
        return (changed, old.keys.filter { now[$0] == nil }.sorted(), prints)
    }

    /// 不在了的条目（Core 渲染成「日程已删除」/「提醒事项已删除」）
    static func deletions(_ ids: [String], key: String, at: Date, _ tz: TimeZone = .current) -> [[String: Any]] {
        let t = NodeTime.iso(at, tz)
        return ids.map { [key: $0, "change": "delete", "deleted_at": t] }
    }
}

struct LocationFix: Equatable {
    var latitude: Double
    var longitude: Double
    var accuracy: Double
    var at: Date

    func item(_ tz: TimeZone = .current) -> [String: Any] {
        ["latitude": (latitude * 1e5).rounded() / 1e5, "longitude": (longitude * 1e5).rounded() / 1e5,
         "accuracy_m": accuracy.rounded(), "timestamp_local": NodeTime.iso(at, tz)]
    }

    /// 两点间距离（米，球面近似）
    func meters(to o: LocationFix) -> Double {
        let r = 6_371_000.0, rad = Double.pi / 180
        let dLat = (o.latitude - latitude) * rad, dLon = (o.longitude - longitude) * rad
        let a = sin(dLat / 2) * sin(dLat / 2) + cos(latitude * rad) * cos(o.latitude * rad) * sin(dLon / 2) * sin(dLon / 2)
        return 2 * r * atan2(sqrt(a), sqrt(1 - a))
    }

    /// 值得报：精度不差于 1 公里，且和上次报的隔了 200 米以上或 30 分钟以上
    static func worth(_ new: LocationFix, last: LocationFix?) -> Bool {
        guard new.accuracy >= 0, new.accuracy <= 1000 else { return false }
        guard let l = last else { return true }
        return new.meters(to: l) >= 200 || new.at.timeIntervalSince(l.at) >= 1800
    }
}

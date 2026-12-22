// reminder.* 的参数（同 Android ReminderCommands）：repeat 取 none / daily / weekly（once、day、week 也认），snooze 的 minutes 1–1440、默认 10；
// 一次性的时间已过去报错，重复的顺延到下一次（按本地日历加天 / 周，跨夏令时保持钟点）。
// Familiar 建过哪些提醒记在本机（ReminderLedger）：reminder.dismiss_all 只删这些，不碰用户自己记的。
import Foundation

enum ReminderArgs {
    static let none = "none", daily = "daily", weekly = "weekly"

    /// nil = 认不出
    static func repeatOf(_ s: String?) -> String? {
        switch s?.trimmingCharacters(in: .whitespaces).lowercased() {
        case nil, "", "none", "once": return none
        case "daily", "day": return daily
        case "weekly", "week": return weekly
        default: return nil
        }
    }

    static func snoozeMinutes(_ o: [String: Any]) -> Int { min(1440, max(1, PimArgs.int(o, "minutes") ?? 10)) }

    /// 重复提醒在 now 之后的下一次
    static func nextOccurrence(_ t: Date, repeat rep: String, now: Date, calendar: Calendar = .current) -> Date {
        guard rep != none, t <= now else { return t }
        let step = rep == weekly ? 7 : 1
        var c = calendar
        c.timeZone = calendar.timeZone
        let behind = Int(now.timeIntervalSince(t) / 86400)
        var n = behind > step ? c.date(byAdding: .day, value: (behind / step - 1) * step, to: t) ?? t : t
        while n <= now { n = c.date(byAdding: .day, value: step, to: n) ?? n.addingTimeInterval(Double(step) * 86400) }
        return n
    }

    /// 已过去：一次性的报错（全天的不算过去），重复的顺延
    static func futureOrFail(_ t: (date: Date, allDay: Bool), repeat rep: String, now: Date = Date(), calendar: Calendar = .current) throws -> Date {
        if t.allDay || t.date > now { return t.date }
        if rep == none { throw ItemError("time \(NodeTime.iso(t.date)) 已经过去了，一次性提醒请给将来的时间") }
        return nextOccurrence(t.date, repeat: rep, now: now, calendar: calendar)
    }

    static func id(_ o: [String: Any]) throws -> String {
        guard let id = PimArgs.trimmed(o, "reminder_id") else { throw ItemError("缺少 reminder_id") }
        return id
    }
}

/// Familiar 建过的提醒 id（UserDefaults 里一个数组）
struct ReminderLedger {
    let defaults: UserDefaults
    let key = "node.reminders.mine"

    var ids: [String] { defaults.stringArray(forKey: key) ?? [] }
    func add(_ id: String) { var a = ids; if !a.contains(id) { a.append(id) }; defaults.set(a, forKey: key) }
    func remove(_ id: String) { defaults.set(ids.filter { $0 != id }, forKey: key) }
    func clear() { defaults.removeObject(forKey: key) }
}

// 闹钟（同 Android AlarmCommands 的参数和返回）：alarm.set / update / dismiss / list / dismiss_all 的参数校验、下次响铃时间、Familiar 设过的闹钟表。
// iPhone 上用 AlarmKit（iOS 26 起），闹钟由 Familiar 自己设、系统按闹钟响（静音和专注模式下也响），所以不用像 Android 那样交给时钟 App、后台也能设；
// 但只能管 Familiar 自己设的，用户在「时钟」App 里的闹钟看不到也关不掉。系统闹钟的实现在 ios/Familiar/Node/AlarmNode.swift。
import Foundation

struct AlarmItem: Codable, Equatable {
    var id: String
    var hour: Int
    var minute: Int
    var label: String
    /// 周几重复，1=周一…7=周日；空 = 只响一次
    var days: [Int]
    var vibrate: Bool
    var enabled: Bool

    func json(next: Date?, _ tz: TimeZone = .current) -> [String: Any] {
        ["alarm_id": id, "hour": hour, "minute": minute, "label": label, "days": days, "vibrate": vibrate, "enabled": enabled,
         "next_trigger_local": next.map { NodeTime.iso($0, tz) as Any } ?? NSNull()]
    }

    var desc: String { String(format: "%02d:%02d", hour, minute) + (label.isEmpty ? "" : " \(label)") }
}

enum AlarmArgs {
    static let maxBatch = 10

    static func hour(_ o: [String: Any]) throws -> Int {
        guard let h = PimArgs.int(o, "hour"), (0...23).contains(h) else { throw ItemError("hour 必须是 0–23") }
        return h
    }

    static func minute(_ o: [String: Any]) throws -> Int {
        guard let m = PimArgs.int(o, "minute"), (0...59).contains(m) else { throw ItemError("minute 必须是 0–59") }
        return m
    }

    static func label(_ o: [String: Any]) -> String { String((PimArgs.str(o, "label") ?? "").prefix(200)) }

    /// days：数组（数字或数字字符串），只留 1…7，去重排序
    static func days(_ o: [String: Any]) -> [Int] {
        let raw = (o["days"] as? [Any]) ?? []
        let v = raw.compactMap { x -> Int? in
            if x is Bool { return nil }
            if let n = x as? NSNumber { return n.intValue }
            return (x as? String).flatMap { Int($0.trimmingCharacters(in: .whitespaces)) }
        }
        return Array(Set(v.filter { (1...7).contains($0) })).sorted()
    }

    static func new(_ o: [String: Any], id: String) throws -> AlarmItem {
        AlarmItem(id: id, hour: try hour(o), minute: try minute(o), label: label(o), days: days(o), vibrate: PimArgs.bool(o, "vibrate") ?? true, enabled: true)
    }

    /// 给哪个字段改哪个，没给的不动；enabled 不给默认 true（同 Android）
    static func updated(_ old: AlarmItem, _ o: [String: Any]) throws -> AlarmItem {
        var a = old
        if o["hour"] != nil { a.hour = try hour(o) }
        if o["minute"] != nil { a.minute = try minute(o) }
        if o["label"] != nil { a.label = label(o) }
        if o["days"] != nil { a.days = days(o) }
        if let v = PimArgs.bool(o, "vibrate") { a.vibrate = v }
        a.enabled = PimArgs.bool(o, "enabled") ?? true
        return a
    }

    /// 1=周一…7=周日 → Calendar 的 weekday（1=周日…7=周六）
    static func weekday(_ d: Int) -> Int { d == 7 ? 1 : d + 1 }

    /// 下次响铃：今天这个钟点没过就是今天，过了是明天；有重复日就找最近的那一天
    static func next(hour: Int, minute: Int, days: [Int], now: Date, calendar: Calendar) -> Date {
        let today = calendar.date(bySettingHour: hour, minute: minute, second: 0, of: now)!
        for add in 0...7 {
            let t = calendar.date(byAdding: .day, value: add, to: today)!
            if t <= now { continue }
            if days.isEmpty || days.map(weekday).contains(calendar.component(.weekday, from: t)) { return t }
        }
        return calendar.date(byAdding: .day, value: 1, to: today)!
    }

    enum Target: Equatable {
        case id(String)
        case time(Int, Int)
        case label(String)
        var desc: String {
            switch self {
            case .id(let v): return "alarm_id=\(v)"
            case .time(let h, let m): return String(format: "%02d:%02d", h, m)
            case .label(let v): return "label=\(v)"
            }
        }
    }

    static func target(_ o: [String: Any]) throws -> Target {
        if let id = PimArgs.trimmed(o, "alarm_id") { return .id(id) }
        if let h = PimArgs.int(o, "hour"), let m = PimArgs.int(o, "minute") { return .time(h, m) }
        if let l = PimArgs.trimmed(o, "label") { return .label(l) }
        throw ItemError("需要 alarm_id、{hour, minute} 或 {label} 之一")
    }

    static func matches(_ a: AlarmItem, _ t: Target) -> Bool {
        switch t {
        case .id(let v): return a.id == v
        case .time(let h, let m): return a.hour == h && a.minute == m
        case .label(let v): return a.label == v
        }
    }

    static let listNote = "iPhone 不让 App 看「时钟」App 里的闹钟：这里只有 Familiar 设的，用户自己设的闹钟看不到，也关不掉。"
}

/// Familiar 设过的闹钟（UserDefaults 里一份 JSON）；id 同 AlarmKit 的闹钟 id（UUID 字符串）
struct AlarmLedger {
    let defaults: UserDefaults
    private let key = "node.alarms.mine"

    var all: [AlarmItem] {
        get { defaults.data(forKey: key).flatMap { try? JSONDecoder().decode([AlarmItem].self, from: $0) } ?? [] }
        nonmutating set { defaults.set(try? JSONEncoder().encode(newValue), forKey: key) }
    }

    func get(_ id: String) -> AlarmItem? { all.first { $0.id == id } }

    func put(_ a: AlarmItem) {
        var l = all
        if let i = l.firstIndex(where: { $0.id == a.id }) { l[i] = a } else { l.append(a) }
        all = l
    }

    func remove(_ ids: Set<String>) { all = all.filter { !ids.contains($0.id) } }
}

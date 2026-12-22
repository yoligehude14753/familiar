// 日历和提醒事项（EventKit，docs/design/ios-node.md §2–3）：上报 ios.calendar（前 30 天、后 90 天的日程）和 ios.reminders（未完成的全部 +
// 最近 30 天完成的）；命令同 Android：calendar.search / calendar.events.create|update|delete、reminder.set / reminder.list（写进系统「提醒事项」）。
// 重复日程每次发生单独一条（event_id = <标识>@<开始毫秒>），改 / 删按 Android 的说法作用于整个系列。
import EventKit
import Foundation

@MainActor
final class CalendarNode: NodeCapability {
    static let shared = CalendarNode()

    let store = EKEventStore()
    lazy var events = EventsSource(self)
    lazy var reminders = RemindersSource(self)
    private var observer: NSObjectProtocol?

    private init() {
        observer = NotificationCenter.default.addObserver(forName: .EKEventStoreChanged, object: store, queue: .main) { _ in
            MainActor.assumeIsolated { DataSync.shared.sourceChanged() }
        }
    }

    static func state(_ s: EKAuthorizationStatus) -> Bool? {
        switch s {
        case .fullAccess: return true
        case .notDetermined: return nil
        default: return false
        }
    }

    var permissions: [String: String] {
        func p(_ g: Bool?) -> String { g == nil ? "not_determined" : g! ? "granted" : "denied" }
        return ["calendar": p(events.granted), "reminders": p(reminders.granted)]
    }

    var commands: [[String: Any]] {
        [
            NodeCmd.make("calendar.search", "查这台 iPhone 系统日历里的日程（只读）。返回 events，每项 event_id（改 / 删用）、title、start、end、all_day、location、calendar、description、recurring。",
                         required: [("start_date", "string", "开始，ISO 日期或时间")],
                         optional: [("end_date", "string", "结束，ISO 日期或时间，默认开始后 7 天"), ("query", "string", "标题 / 地点 / 描述关键词"),
                                    ("limit", "integer", "每页最多条数，默认 50，上限 200"), ("offset", "integer", "从第几条开始，默认 0")]),
            NodeCmd.make("calendar.events.create", "在 iPhone 系统日历里新建日程，每项 {title, start, end?, all_day?, location?, description?, calendar_id?, timezone?}；不给 calendar_id 写进默认日历。返回 results，顺序同输入。",
                         required: [("events_json", "array", "要新建的事件数组")]),
            NodeCmd.make("calendar.events.update", "改 iPhone 系统日历里的日程，每项 {event_id, 要改的字段…}（title、start、end、all_day、location、description）。重复事件改的是整个系列，改之前要跟用户说明。",
                         required: [("updates_json", "array", "修改列表，每项 {event_id, 要改的字段…}")]),
            NodeCmd.make("calendar.events.delete", "删 iPhone 系统日历里的日程。删除前要先跟用户确认是哪一个事件；重复事件删的是整个系列。",
                         required: [("targets_json", "array", "要删除的事件，每项 {event_id}")]),
            NodeCmd.make("reminder.set", "在 iPhone 的「提醒事项」里建提醒，到时间系统会提醒。每项 {title, time, body?, repeat?（none / daily / weekly）}。返回 results，每项带 reminder（reminder_id、title、body、time_local、repeat、status）。",
                         required: [("reminders_json", "array", "提醒数组，每项 {title, time, body?, repeat?}")]),
            NodeCmd.make("reminder.update", "改 iPhone「提醒事项」里的提醒。每项 reminder_id（来自 reminder.set / reminder.list）加要改的字段：title、body、time、repeat，格式同 reminder.set；没给的不动，body 传空字符串表示清空。新 time 已过去且 repeat=none 时这一项报错，重复的顺延到下一次。返回 results，每项 ok=true 时带改后的 reminder。",
                         required: [("updates_json", "array", "修改数组，每项 {reminder_id, 要改的字段…}")]),
            NodeCmd.make("reminder.dismiss", "删除 iPhone「提醒事项」里的提醒（不可撤销），删之前要和用户确认是哪一条。每项 {reminder_id}。返回 results，每项 index、reminder_id、ok（false 表示没找到，带 error）。",
                         required: [("targets_json", "array", "要删除的提醒，每项 {reminder_id}")]),
            NodeCmd.make("reminder.snooze", "把提醒推迟：从现在起过 minutes 分钟再提醒。每项 reminder_id、minutes（1–1440，默认 10）。重复提醒推迟后从推迟后的时刻按原节奏继续。返回 results，每项 ok=true 时带推迟后的 reminder（time_local 是新的提醒时刻）。",
                         required: [("targets_json", "array", "要推迟的提醒，每项 {reminder_id, minutes?}")]),
            NodeCmd.make("reminder.list", "列出 iPhone「提醒事项」里还没完成的提醒（reminder_id、title、body、time_local、repeat、status、list）。"),
            NodeCmd.make("reminder.dismiss_all", "删除 Familiar 在这台 iPhone 上建过的全部提醒（用户自己在「提醒事项」里记的不动，不可撤销）。只在用户明确说「全部删掉」时用。返回 dismissed（删了几个）。"),
        ]
    }

    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] {
        switch command {
        case "calendar.search": return try await search(params)
        case "calendar.events.create": return try await write(params, "events_json", create)
        case "calendar.events.update": return try await write(params, "updates_json", update)
        case "calendar.events.delete": return try await write(params, "targets_json", delete)
        case "reminder.set":
            try await reminders.need()
            return try await PimArgs.each(try PimArgs.items(params, "reminders_json")) { _, o in try self.reminders.add(o) }
        case "reminder.update":
            try await reminders.need()
            return try await PimArgs.each(try PimArgs.items(params, "updates_json")) { _, o in try self.reminders.update(o) }
        case "reminder.dismiss":
            try await reminders.need()
            return try await PimArgs.each(try PimArgs.items(params, "targets_json")) { _, o in try self.reminders.dismiss(o) }
        case "reminder.snooze":
            try await reminders.need()
            return try await PimArgs.each(try PimArgs.items(params, "targets_json")) { _, o in try self.reminders.snooze(o) }
        case "reminder.list":
            try await reminders.need()
            let rows = await reminders.fetch(completedSince: nil)
            return ["count": rows.count, "reminders": rows.map { $0.command() }]
        case "reminder.dismiss_all":
            try await reminders.need()
            return ["dismissed": try reminders.dismissAll()]
        default: throw NodeError.unsupported(command)
        }
    }

    // MARK: 日程

    func rows(from: Date, to: Date) -> [EventRow] {
        store.events(matching: store.predicateForEvents(withStart: from, end: to, calendars: nil)).map(row)
    }

    func row(_ e: EKEvent) -> EventRow {
        let base = e.eventIdentifier ?? e.calendarItemIdentifier
        return EventRow(id: e.hasRecurrenceRules ? "\(base)@\(NodeTime.ms(e.startDate))" : base, title: e.title ?? "", start: e.startDate, end: e.endDate,
                        allDay: e.isAllDay, location: e.location ?? "", calendar: e.calendar?.title ?? "", calendarID: e.calendar?.calendarIdentifier ?? "",
                        notes: e.notes ?? "", recurring: e.hasRecurrenceRules, timeZone: e.timeZone?.identifier ?? "",
                        writable: e.calendar?.allowsContentModifications ?? false,
                        alarms: (e.alarms ?? []).map { Int(-$0.relativeOffset / 60) })
    }

    func event(_ id: String) -> EKEvent? {
        let base = id.split(separator: "@", maxSplits: 1).first.map(String.init) ?? id
        return store.event(withIdentifier: base) ?? (store.calendarItem(withIdentifier: base) as? EKEvent)
    }

    private func search(_ p: [String: Any]) async throws -> [String: Any] {
        try await events.need()
        guard let s = PimArgs.str(p, "start_date").flatMap({ NodeTime.parse($0) }) else {
            throw PimArgs.bad("缺少或无法识别 start_date（用 ISO 日期如 2026-11-05 或时间如 2026-11-05T09:00）")
        }
        var end = s.date.addingTimeInterval(7 * 86400)
        if let e = PimArgs.trimmed(p, "end_date") {
            guard let x = NodeTime.parse(e) else { throw PimArgs.bad("无法识别 end_date：\(e)") }
            end = x.allDay ? x.date.addingTimeInterval(86400) : x.date
        }
        var list = rows(from: s.date, to: end).sorted { $0.start != $1.start ? $0.start < $1.start : $0.id < $1.id }
        if let q = PimArgs.trimmed(p, "query") { list = list.filter { $0.matches(q) } }
        let limit = min(200, max(1, PimArgs.int(p, "limit") ?? 50)), offset = max(0, PimArgs.int(p, "offset") ?? 0)
        let pg = PimArgs.page(list, limit: limit, offset: offset)
        return ["start": NodeTime.iso(s.date), "end": NodeTime.iso(end), "query": PimArgs.trimmed(p, "query") ?? NSNull(), "count": pg.rows.count,
                "events": pg.rows.map { $0.json() }, "truncated": pg.more, "next_offset": pg.more ? offset + limit : NSNull()]
    }

    private func write(_ p: [String: Any], _ key: String, _ one: @escaping ([String: Any]) throws -> [String: Any]) async throws -> [String: Any] {
        try await events.need()
        return try await PimArgs.each(try PimArgs.items(p, key)) { _, o in try one(o) }
    }

    private func zone(_ o: [String: Any]) throws -> TimeZone {
        guard let z = PimArgs.trimmed(o, "timezone") else { return .current }
        guard let tz = TimeZone(identifier: z) else { throw ItemError("无法识别 timezone：\(z)（用 IANA 名，如 Asia/Shanghai）") }
        return tz
    }

    private func create(_ o: [String: Any]) throws -> [String: Any] {
        guard let title = PimArgs.trimmed(o, "title") else { throw ItemError("缺少 title") }
        guard let start = PimArgs.trimmed(o, "start") else { throw ItemError("缺少 start") }
        let tz = try zone(o)
        let allDay = PimArgs.bool(o, "all_day") ?? (NodeTime.parse(start, tz)?.allDay ?? false)
        let (s, e) = try PimArgs.span(start: start, end: PimArgs.str(o, "end"), allDay: allDay, tz: tz)
        let ev = EKEvent(eventStore: store)
        if let cid = PimArgs.trimmed(o, "calendar_id") {
            guard let c = store.calendar(withIdentifier: cid), c.allowsContentModifications else {
                let w = store.calendars(for: .event).filter(\.allowsContentModifications).map { "\($0.calendarIdentifier) \($0.title)" }
                throw ItemError("calendar_id=\(cid) 不存在或不可写；可写的日历：" + w.joined(separator: "；"))
            }
            ev.calendar = c
        } else {
            guard let c = store.defaultCalendarForNewEvents else { throw NodeError(code: "unavailable", message: "这台 iPhone 没有可写的日历") }
            ev.calendar = c
        }
        ev.title = title
        ev.isAllDay = allDay
        ev.startDate = s
        ev.endDate = allDay ? e.addingTimeInterval(-1) : e
        if PimArgs.trimmed(o, "timezone") != nil, !allDay { ev.timeZone = tz }
        if let l = PimArgs.str(o, "location") { ev.location = l }
        if let d = PimArgs.str(o, "description") { ev.notes = d }
        try store.save(ev, span: .thisEvent, commit: true)
        return ["event": row(ev).json()]
    }

    private func update(_ o: [String: Any]) throws -> [String: Any] {
        guard let id = PimArgs.trimmed(o, "event_id") else { throw ItemError("缺少 event_id（用 calendar.search 返回的 event_id）") }
        guard let ev = event(id) else { throw ItemError("找不到 event_id=\(id) 的事件，可能已被删除") }
        guard ev.calendar?.allowsContentModifications == true else { throw ItemError("这个事件所在的日历（\(ev.calendar?.title ?? "")）是只读的，改不了") }
        if o["title"] != nil {
            guard let t = PimArgs.trimmed(o, "title") else { throw ItemError("title 不能清空") }
            ev.title = t
        }
        if o["location"] != nil { ev.location = PimArgs.str(o, "location") ?? "" }
        if o["description"] != nil { ev.notes = PimArgs.str(o, "description") ?? "" }
        let startS = PimArgs.trimmed(o, "start"), endS = PimArgs.trimmed(o, "end")
        if startS != nil || endS != nil || o["all_day"] != nil {
            let tz = try zone(o)
            let allDay = PimArgs.bool(o, "all_day") ?? ev.isAllDay
            let cur = allDay ? NodeTime.day(ev.startDate, tz) : NodeTime.iso(ev.startDate, tz)
            let curEnd = allDay ? NodeTime.day(ev.endDate.addingTimeInterval(-1), tz) : NodeTime.iso(ev.endDate, tz)
            let keep = ev.endDate.timeIntervalSince(ev.startDate)
            var endArg = endS
            if endArg == nil, let ns = startS, !allDay, let n = NodeTime.parse(ns, tz) { endArg = NodeTime.iso(n.date.addingTimeInterval(keep), tz) }
            let (s, e) = try PimArgs.span(start: startS ?? cur, end: endArg ?? (startS == nil ? curEnd : nil), allDay: allDay, tz: tz)
            ev.isAllDay = allDay
            ev.startDate = s
            ev.endDate = allDay ? e.addingTimeInterval(-1) : e
        }
        try store.save(ev, span: ev.hasRecurrenceRules ? .futureEvents : .thisEvent, commit: true)
        return ["event": row(ev).json()]
    }

    private func delete(_ o: [String: Any]) throws -> [String: Any] {
        guard let id = PimArgs.trimmed(o, "event_id") else { throw ItemError("缺少 event_id") }
        guard let ev = event(id) else { throw ItemError("找不到 event_id=\(id) 的事件，可能已被删除") }
        let title = ev.title ?? ""
        try store.remove(ev, span: ev.hasRecurrenceRules ? .futureEvents : .thisEvent, commit: true)
        return ["event_id": id, "title": title]
    }
}

/// ios.calendar：前 30 天、后 90 天
@MainActor
final class EventsSource: NodeSource {
    unowned let node: CalendarNode
    init(_ n: CalendarNode) { node = n }
    let key = "calendar"
    let idKey = "event_id"
    var granted: Bool? { CalendarNode.state(EKEventStore.authorizationStatus(for: .event)) }

    func snapshot() async -> [String: [String: Any]]? {
        guard granted == true else { return nil }
        let now = Date()
        var out: [String: [String: Any]] = [:]
        for r in node.rows(from: now.addingTimeInterval(-30 * 86400), to: now.addingTimeInterval(90 * 86400)) { out[r.id] = r.json() }
        return out
    }

    func reallyGone(_ ids: [String]) -> [String] {
        ids.filter { id in
            guard let e = node.event(id) else { return true }
            if e.hasRecurrenceRules, let ms = id.split(separator: "@").last.flatMap({ Int64($0) }) {
                let t = Date(timeIntervalSince1970: Double(ms) / 1000)
                let now = Date()
                guard t > now.addingTimeInterval(-30 * 86400), t < now.addingTimeInterval(90 * 86400) else { return false }
                return node.store.events(matching: node.store.predicateForEvents(withStart: t.addingTimeInterval(-1), end: t.addingTimeInterval(1), calendars: nil))
                    .allSatisfy { ($0.eventIdentifier ?? "") != e.eventIdentifier }
            }
            return false
        }
    }

    func need() async throws {
        if granted == nil, NodeCmd.appActive { await requestAccess() }
        guard granted == true else { throw NodeCmd.denied("日历") }
    }

    func requestAccess() async {
        _ = try? await node.store.requestFullAccessToEvents()
        DataSync.shared.permissionsChanged()
    }
}

/// ios.reminders：未完成的全部 + 最近 30 天完成的
@MainActor
final class RemindersSource: NodeSource {
    unowned let node: CalendarNode
    init(_ n: CalendarNode) { node = n }
    let key = "reminders"
    let idKey = "reminder_id"
    var granted: Bool? { CalendarNode.state(EKEventStore.authorizationStatus(for: .reminder)) }

    private struct Box: @unchecked Sendable { let value: [EKReminder] }

    func fetch(completedSince: Date?) async -> [ReminderRow] {
        let s = node.store
        func get(_ p: NSPredicate) async -> [EKReminder] {
            let b: Box = await withCheckedContinuation { c in s.fetchReminders(matching: p) { c.resume(returning: Box(value: $0 ?? [])) } }
            return b.value
        }
        var list = await get(s.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: nil))
        if let since = completedSince { list += await get(s.predicateForCompletedReminders(withCompletionDateStarting: since, ending: Date(), calendars: nil)) }
        return list.map(Self.row)
    }

    static func row(_ r: EKReminder) -> ReminderRow {
        let comps = r.dueDateComponents
        let due = comps.flatMap { c -> Date? in var cc = c; cc.calendar = cc.calendar ?? Calendar.current; return cc.date }
        let rule = r.recurrenceRules?.first.map { $0.frequency == .daily ? "daily" : $0.frequency == .weekly ? "weekly" : "other" } ?? "none"
        return ReminderRow(id: r.calendarItemIdentifier, title: r.title ?? "", due: due, dueHasTime: comps?.hour != nil, completed: r.isCompleted,
                           completedAt: r.completionDate, list: r.calendar?.title ?? "", notes: r.notes ?? "", priority: r.priority,
                           lastUpdated: r.lastModifiedDate, repeatRule: rule)
    }

    func snapshot() async -> [String: [String: Any]]? {
        guard granted == true else { return nil }
        var out: [String: [String: Any]] = [:]
        for r in await fetch(completedSince: Date().addingTimeInterval(-30 * 86400)) { out[r.id] = r.item() }
        return out
    }

    func reallyGone(_ ids: [String]) -> [String] { ids.filter { node.store.calendarItem(withIdentifier: $0) == nil } }

    func need() async throws {
        if granted == nil, NodeCmd.appActive { await requestAccess() }
        guard granted == true else { throw NodeCmd.denied("提醒事项") }
    }

    func requestAccess() async {
        _ = try? await node.store.requestFullAccessToReminders()
        DataSync.shared.permissionsChanged()
    }

    private var ledger: ReminderLedger { ReminderLedger(defaults: .standard) }

    private func time(_ o: [String: Any]) throws -> (date: Date, allDay: Bool) {
        guard let ts = PimArgs.trimmed(o, "time"), let t = NodeTime.parse(ts) else { throw ItemError("缺少或无法解析 time（要 ISO 时间，如 2026-11-05T09:00:00+08:00）") }
        return t
    }

    private func repeatArg(_ o: [String: Any]) throws -> String {
        guard let r = ReminderArgs.repeatOf(PimArgs.str(o, "repeat")) else { throw ItemError("repeat 只能是 none / daily / weekly") }
        return r
    }

    private func find(_ id: String) throws -> EKReminder {
        guard let r = node.store.calendarItem(withIdentifier: id) as? EKReminder else { throw ItemError("找不到 reminder_id=\(id)（用 reminder.list 查看）") }
        return r
    }

    /// 到期时间、提醒时刻、重复规则一起换
    private func schedule(_ r: EKReminder, at date: Date, allDay: Bool, repeat rep: String) {
        var comps = Calendar.current.dateComponents(allDay ? [.year, .month, .day] : [.year, .month, .day, .hour, .minute, .second], from: date)
        comps.timeZone = allDay ? nil : TimeZone.current
        r.dueDateComponents = comps
        for a in r.alarms ?? [] { r.removeAlarm(a) }
        if !allDay { r.addAlarm(EKAlarm(absoluteDate: date)) }
        for rule in r.recurrenceRules ?? [] { r.removeRecurrenceRule(rule) }
        if rep != ReminderArgs.none { r.addRecurrenceRule(EKRecurrenceRule(recurrenceWith: rep == ReminderArgs.daily ? .daily : .weekly, interval: 1, end: nil)) }
    }

    private func currentRepeat(_ r: EKReminder) -> String {
        guard let f = r.recurrenceRules?.first?.frequency else { return ReminderArgs.none }
        return f == .weekly ? ReminderArgs.weekly : ReminderArgs.daily
    }

    /// reminder.set 的一项：写进默认清单，到点提醒
    func add(_ o: [String: Any]) throws -> [String: Any] {
        guard let title = PimArgs.trimmed(o, "title").map({ String($0.prefix(200)) }) else { throw ItemError("缺少 title") }
        let t = try time(o)
        let rep = try repeatArg(o)
        let at = try ReminderArgs.futureOrFail(t, repeat: rep)
        guard let cal = node.store.defaultCalendarForNewReminders() else { throw NodeError(code: "unavailable", message: "这台 iPhone 没有可写的提醒事项清单") }
        let r = EKReminder(eventStore: node.store)
        r.calendar = cal
        r.title = title
        if let b = PimArgs.str(o, "body") { r.notes = String(b.prefix(1000)) }
        schedule(r, at: at, allDay: t.allDay, repeat: rep)
        try node.store.save(r, commit: true)
        ledger.add(r.calendarItemIdentifier)
        return ["reminder": Self.row(r).command()]
    }

    func update(_ o: [String: Any]) throws -> [String: Any] {
        let r = try find(try ReminderArgs.id(o))
        if o["title"] != nil {
            guard let t = PimArgs.trimmed(o, "title") else { throw ItemError("title 不能为空") }
            r.title = String(t.prefix(200))
        }
        if o["body"] != nil { r.notes = String((PimArgs.str(o, "body") ?? "").prefix(1000)) }
        let rep = o["repeat"] != nil ? try repeatArg(o) : currentRepeat(r)
        if o["time"] != nil {
            let t = try time(o)
            schedule(r, at: try ReminderArgs.futureOrFail(t, repeat: rep), allDay: t.allDay, repeat: rep)
            r.isCompleted = false
        } else if o["repeat"] != nil, let due = Self.row(r).due {
            schedule(r, at: due, allDay: r.dueDateComponents?.hour == nil, repeat: rep)
        }
        try node.store.save(r, commit: true)
        return ["reminder": Self.row(r).command()]
    }

    func dismiss(_ o: [String: Any]) throws -> [String: Any] {
        let id = try ReminderArgs.id(o)
        try node.store.remove(try find(id), commit: true)
        ledger.remove(id)
        return ["reminder_id": id]
    }

    func snooze(_ o: [String: Any]) throws -> [String: Any] {
        let r = try find(try ReminderArgs.id(o))
        let minutes = ReminderArgs.snoozeMinutes(o)
        schedule(r, at: Date().addingTimeInterval(Double(minutes) * 60), allDay: false, repeat: currentRepeat(r))
        r.isCompleted = false
        try node.store.save(r, commit: true)
        return ["minutes": minutes, "reminder": Self.row(r).command()]
    }

    /// 只删 Familiar 建过的；已经不在的顺手从账上划掉
    func dismissAll() throws -> Int {
        var n = 0
        for id in ledger.ids {
            if let r = node.store.calendarItem(withIdentifier: id) as? EKReminder {
                try node.store.remove(r, commit: false)
                n += 1
            }
        }
        try node.store.commit()
        ledger.clear()
        return n
    }
}

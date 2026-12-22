// 闹钟（同 Android AlarmCommands 的命令名、参数和返回）：alarm.set / update / dismiss / list / dismiss_all，用 AlarmKit（iOS 26 起）由 Familiar 自己设系统闹钟，
// 到点像「时钟」App 的闹钟一样全屏响（静音、专注模式下也响），后台也能设，结果里 via=alarmkit、set=true。
// 只能管 Familiar 自己设的（AlarmKit 不给读别人的闹钟），所以 dismiss / dismiss_all 只关 Familiar 的，alarm.list 的 next_system_alarm 恒为 null 并带 note。
// iOS 26 以下、或工程里没有用途说明 NSAlarmKitUsageDescription 时不报这几条命令（Core 照「手机没有这条命令」回模型）。
// 第一次设闹钟时要在前台弹授权；用户拒了回 permission_denied。参数和下次响铃时间在 FamiliarKit AlarmArgs。
import SwiftUI
#if canImport(AlarmKit)
import AlarmKit
#endif

@MainActor
final class AlarmNode: NodeCapability {
    static let shared = AlarmNode()
    private let ledger = AlarmLedger(defaults: .standard)

    var available: Bool {
        guard Bundle.main.object(forInfoDictionaryKey: "NSAlarmKitUsageDescription") != nil else { return false }
        #if canImport(AlarmKit)
        if #available(iOS 26.0, *) { return true }
        #endif
        return false
    }

    var commands: [[String: Any]] {
        guard available else { return [] }
        return [
            NodeCmd.make("alarm.set", "在 iPhone 上设闹钟（系统闹钟，到点全屏响，静音和专注模式下也会响；Familiar 在后台也能设）。alarms_json 是数组（JSON 字符串或直接传数组都行），每项："
                + "hour（必填，0–23）、minute（必填，0–59）、label（可选，闹钟标题，响铃时显示）、days（可选，周几重复，数组，1=周一…7=周日，不给或空数组表示只响一次）、vibrate（可选，iPhone 上不起作用，跟随系统设置）。"
                + "一次最多 \(AlarmArgs.maxBatch) 个。返回 results 数组（顺序同输入），每项：index、ok、set（设上了为 true）、alarm_id（update / dismiss 用）、hour、minute、label、days、next_trigger_local（下次响铃的本地时间）、via=alarmkit；"
                + "ok=false 时带 error。第一次设时 Familiar 要在前台，iPhone 会弹授权；用户没允许回 permission_denied。",
                         required: [("alarms_json", "array", "闹钟数组，每项 {hour, minute, label?, days?}")], timeout: 30_000),
            NodeCmd.make("alarm.update", "修改 Familiar 设过的闹钟（只能改 Familiar 自己设的，改不了用户在「时钟」App 里加的）。updates_json 是数组，每项：alarm_id（必填）、hour / minute / label / days（可选，给哪个改哪个）、"
                + "enabled（可选，false 关掉这个闹钟、true 重新打开；不给默认 true）。返回 results，每项：index、ok、alarm_id、hour、minute、label、days、enabled、next_trigger_local、via；ok=false 时带 error。",
                         required: [("updates_json", "array", "修改数组，每项 {alarm_id, 要改的字段…}")], timeout: 30_000),
            NodeCmd.make("alarm.dismiss", "关掉 Familiar 设的闹钟（删掉，重复闹钟以后也不再响）。targets_json 是数组，每项三选一：{alarm_id}、{hour, minute}（这个时间点的 Familiar 闹钟）、{label}（这个标题的 Familiar 闹钟）。"
                + "用户在「时钟」App 里自己设的闹钟 iPhone 不让 Familiar 关，找不到时 ok=false。返回 results，每项：index、ok、target、dismissed 关掉几个、via；ok=false 时带 error。",
                         required: [("targets_json", "array", "目标数组，每项 {alarm_id} 或 {hour, minute} 或 {label}")], timeout: 15_000),
            NodeCmd.make("alarm.list", "列出 Familiar 在这台 iPhone 上设的闹钟：alarms 数组（每项 alarm_id / hour / minute / label / days / enabled / next_trigger_local）、count。"
                + "iPhone 不让 App 看「时钟」App 里的闹钟，所以 next_system_alarm 恒为 null，note 里有说明，不要说用户没有别的闹钟。", timeout: 10_000),
            NodeCmd.make("alarm.dismiss_all", "关掉 Familiar 在这台 iPhone 上设的所有闹钟（用户在「时钟」App 里自己设的不受影响，iPhone 不让关）。返回 dismissed、count 关掉几个、note。", timeout: 15_000),
        ]
    }

    var permissions: [String: String] {
        #if canImport(AlarmKit)
        if available, #available(iOS 26.0, *) { return ["alarm": AlarmBridge.state] }
        #endif
        return [:]
    }

    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] {
        #if canImport(AlarmKit)
        if available, #available(iOS 26.0, *) {
            switch command {
            case "alarm.set": return try await set(params)
            case "alarm.update": return try await update(params)
            case "alarm.dismiss": return try await dismiss(params)
            case "alarm.list": return list()
            case "alarm.dismiss_all": return dismissAll()
            default: break
            }
        }
        #endif
        throw NodeError.unsupported(command)
    }

    #if canImport(AlarmKit)
    @available(iOS 26.0, *)
    private func set(_ p: [String: Any]) async throws -> [String: Any] {
        let items = try PimArgs.items(p, "alarms_json")
        if items.count > AlarmArgs.maxBatch { throw PimArgs.bad("alarms_json 一次最多 \(AlarmArgs.maxBatch) 个闹钟，当前 \(items.count) 个，请分批") }
        try await AlarmBridge.authorize()
        var results: [[String: Any]] = []
        for (i, o) in items.enumerated() {
            do {
                let a = try AlarmArgs.new(o, id: UUID().uuidString)
                try await AlarmBridge.schedule(a)
                ledger.put(a)
                var r = a.json(next: next(a))
                r["index"] = i; r["ok"] = true; r["set"] = true; r["via"] = "alarmkit"
                results.append(r)
            } catch let e as ItemError {
                results.append(["index": i, "ok": false, "error": e.message])
            } catch {
                results.append(["index": i, "ok": false, "error": "设置失败：\(error.localizedDescription)"])
            }
        }
        let ok = results.filter { $0["ok"] as? Bool == true }.count
        NodeHost.shared.changed()
        return ["count": results.count, "succeeded": ok, "set": ok, "waiting_user": 0, "failed": results.count - ok, "results": results, "note": NSNull()]
    }

    @available(iOS 26.0, *)
    private func update(_ p: [String: Any]) async throws -> [String: Any] {
        let items = try PimArgs.items(p, "updates_json")
        try await AlarmBridge.authorize()
        var results: [[String: Any]] = []
        for (i, o) in items.enumerated() {
            do {
                guard let id = PimArgs.trimmed(o, "alarm_id") else { throw ItemError("缺少 alarm_id") }
                guard let old = ledger.get(id) else { throw ItemError("找不到 alarm_id=\(id)（用 alarm.list 查看）") }
                let a = try AlarmArgs.updated(old, o)
                AlarmBridge.cancel(id)
                if a.enabled { try await AlarmBridge.schedule(a) }
                ledger.put(a)
                var r = a.json(next: a.enabled ? next(a) : nil)
                r["index"] = i; r["ok"] = true; r["via"] = "alarmkit"
                results.append(r)
            } catch let e as ItemError {
                results.append(["index": i, "ok": false, "error": e.message])
            } catch {
                results.append(["index": i, "ok": false, "error": "修改失败：\(error.localizedDescription)"])
            }
        }
        let ok = results.filter { $0["ok"] as? Bool == true }.count
        return ["count": results.count, "succeeded": ok, "failed": results.count - ok, "results": results]
    }

    @available(iOS 26.0, *)
    private func dismiss(_ p: [String: Any]) async throws -> [String: Any] {
        let items = try PimArgs.items(p, "targets_json")
        var results: [[String: Any]] = []
        for (i, o) in items.enumerated() {
            do {
                let t = try AlarmArgs.target(o)
                let hit = ledger.all.filter { AlarmArgs.matches($0, t) }
                guard !hit.isEmpty else { throw ItemError("Familiar 没有设过这个闹钟（\(t.desc)）；用户在「时钟」App 里自己设的闹钟 iPhone 不让 Familiar 关") }
                for a in hit { AlarmBridge.cancel(a.id) }
                ledger.remove(Set(hit.map(\.id)))
                results.append(["index": i, "ok": true, "target": t.desc, "dismissed": hit.count, "via": "alarmkit"])
            } catch let e as ItemError {
                results.append(["index": i, "ok": false, "error": e.message])
            }
        }
        let ok = results.filter { $0["ok"] as? Bool == true }.count
        return ["count": results.count, "succeeded": ok, "failed": results.count - ok, "results": results]
    }

    /// 只响一次的闹钟响过以后 AlarmKit 里就没了：列之前把这种从账本里去掉
    @available(iOS 26.0, *)
    private func list() -> [String: Any] {
        let live = AlarmBridge.live()
        let gone = ledger.all.filter { $0.enabled && !live.contains($0.id) }.map(\.id)
        if !gone.isEmpty { ledger.remove(Set(gone)) }
        let rows = ledger.all.map { $0.json(next: $0.enabled ? next($0) : nil) }
        return ["count": rows.count, "alarms": rows, "next_system_alarm": NSNull(), "note": AlarmArgs.listNote]
    }

    @available(iOS 26.0, *)
    private func dismissAll() -> [String: Any] {
        let mine = ledger.all
        for a in mine { AlarmBridge.cancel(a.id) }
        ledger.all = []
        return ["dismissed": true, "count": mine.count, "via": "alarmkit",
                "note": "已关掉 Familiar 设的 \(mine.count) 个闹钟；用户在「时钟」App 里自己设的闹钟不受影响（iPhone 不让 App 关）。"]
    }
    #endif

    private func next(_ a: AlarmItem) -> Date { AlarmArgs.next(hour: a.hour, minute: a.minute, days: a.days, now: Date(), calendar: .current) }
}

#if canImport(AlarmKit)
@available(iOS 26.0, *)
struct FamiliarAlarmMeta: AlarmMetadata {}

@available(iOS 26.0, *)
@MainActor
enum AlarmBridge {
    private static var m: AlarmManager { .shared }

    static var state: String {
        switch m.authorizationState {
        case .authorized: return "granted"
        case .denied: return "denied"
        default: return "not_determined"
        }
    }

    static func authorize() async throws {
        switch m.authorizationState {
        case .authorized: return
        case .denied: throw NodeCmd.denied("闹钟")
        default:
            guard NodeCmd.appActive else {
                throw NodeError(code: "permission_denied", message: "还没允许 Familiar 设闹钟：请用户打开 Familiar 再说一次，iPhone 会弹授权。")
            }
            let s = try await m.requestAuthorization()
            NodeHost.shared.changed()
            if s != .authorized { throw NodeCmd.denied("闹钟") }
        }
    }

    private static let weekdays: [Locale.Weekday] = [.monday, .tuesday, .wednesday, .thursday, .friday, .saturday, .sunday]

    static func schedule(_ a: AlarmItem) async throws {
        guard let id = UUID(uuidString: a.id) else { throw ItemError("alarm_id 不对：\(a.id)") }
        let alert = AlarmPresentation.Alert(title: LocalizedStringResource(stringLiteral: a.label.isEmpty ? "闹钟" : a.label),
                                            stopButton: AlarmButton(text: "关闭", textColor: .white, systemImageName: "stop.circle"))
        let attrs = AlarmAttributes<FamiliarAlarmMeta>(presentation: AlarmPresentation(alert: alert), tintColor: .orange)
        let repeats: Alarm.Schedule.Relative.Recurrence = a.days.isEmpty ? .never : .weekly(a.days.map { weekdays[$0 - 1] })
        let schedule = Alarm.Schedule.relative(.init(time: .init(hour: a.hour, minute: a.minute), repeats: repeats))
        let config = AlarmManager.AlarmConfiguration<FamiliarAlarmMeta>(countdownDuration: nil, schedule: schedule, attributes: attrs,
                                                                    stopIntent: nil, secondaryIntent: nil, sound: .default)
        _ = try await m.schedule(id: id, configuration: config)
    }

    static func cancel(_ id: String) {
        if let u = UUID(uuidString: id) { try? m.cancel(id: u) }
    }

    static func live() -> Set<String> { Set(((try? m.alarms) ?? []).map(\.id.uuidString)) }
}
#endif

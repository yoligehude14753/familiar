// 健康（同 Android HealthCommands / HealthWatcher）：health.read 的参数、指标名和单位、睡眠分段、主动上报的水位。
// iPhone 的数据在「健康」App（HealthKit）里；读的部分在 ios/Familiar/Node/HealthNode.swift。
// 和 Android 不同的一处：HealthKit 不告诉 App 读权限给没给（没给时查出来就是空的），所以结果里没有 missing_permissions，
// 而是带 permission_note 让模型如实说「没有记录，或你没允许 Familiar 读」。
import Foundation

enum HealthArgs {
    static let maxDays = 92
    static let defaultLimit = 200
    static let maxLimit = 1000
    static let maxSessions = 50
    static let all = ["steps", "distance", "active_calories", "total_calories", "heart_rate", "resting_heart_rate", "sleep", "exercise", "weight", "oxygen_saturation"]
    private static let aliases = ["step": "steps", "hr": "heart_rate", "heartrate": "heart_rate", "resting_hr": "resting_heart_rate",
                                  "spo2": "oxygen_saturation", "oxygen": "oxygen_saturation", "calories": "active_calories",
                                  "workout": "exercise", "workouts": "exercise"]

    static func canonical(_ m: String) -> String {
        let k = m.trimmingCharacters(in: .whitespaces).lowercased().replacingOccurrences(of: "-", with: "_")
        return aliases[k] ?? k
    }

    /// metrics：数组、逗号分隔字符串、或数组的 JSON 字符串；"all" 表示全部
    static func metrics(_ p: [String: Any]) throws -> [String] {
        guard let v = p["metrics"], !(v is NSNull) else { throw PimArgs.bad("缺少 metrics") }
        var raw: [String]
        if let a = v as? [Any] {
            raw = a.compactMap { $0 as? String }
        } else if let s = v as? String {
            if s.trimmingCharacters(in: .whitespaces).hasPrefix("[") {
                guard let a = (try? JSONSerialization.jsonObject(with: Data(s.utf8))) as? [Any] else { throw PimArgs.bad("metrics 不是合法 JSON 数组") }
                raw = a.compactMap { $0 as? String }
            } else {
                raw = s.split(whereSeparator: { $0 == "," || $0 == "，" || $0 == " " }).map(String.init)
            }
        } else {
            throw PimArgs.bad("metrics 应是数组或逗号分隔字符串")
        }
        let names = raw.map(canonical).filter { !$0.isEmpty }
        if names.contains("all") { return all }
        let bad = names.filter { !all.contains($0) }
        if !bad.isEmpty { throw PimArgs.bad("不支持的 metrics：\(bad.joined(separator: ", "))；可选：\(all.joined(separator: ", "))") }
        if names.isEmpty { throw PimArgs.bad("metrics 为空") }
        var seen = Set<String>()
        return names.filter { seen.insert($0).inserted }
    }

    struct Query: Equatable {
        var from: Date
        var to: Date
        var aggregate: Bool
        var limit: Int
    }

    /// start_date 默认今天 0 点；end_date 默认现在，只给日期时包含当天整天，晚于现在按现在
    static func query(_ p: [String: Any], now: Date, calendar: Calendar) throws -> Query {
        let tz = calendar.timeZone
        var from = calendar.startOfDay(for: now)
        if let s = PimArgs.trimmed(p, "start_date") {
            guard let t = NodeTime.parse(s, tz) else { throw PimArgs.bad("start_date 无法解析：\(s)") }
            from = t.date
        }
        var to = now
        if let s = PimArgs.trimmed(p, "end_date") {
            guard let t = NodeTime.parse(s, tz) else { throw PimArgs.bad("end_date 无法解析：\(s)") }
            to = t.allDay ? calendar.date(byAdding: .day, value: 1, to: t.date)! : t.date
        }
        to = min(to, now)
        if to <= from { throw PimArgs.bad("end_date 要晚于 start_date（且开始时间不能在未来）") }
        let aggregate = PimArgs.bool(p, "aggregate") ?? true
        let limit = min(maxLimit, max(1, PimArgs.int(p, "limit") ?? defaultLimit))
        if aggregate && to.timeIntervalSince(from) > Double(maxDays) * 86_400 { throw PimArgs.bad("汇总最长 \(maxDays) 天，请缩小 start_date / end_date") }
        return Query(from: from, to: to, aggregate: aggregate, limit: limit)
    }

    static func unit(_ m: String) -> String {
        switch m {
        case "steps": return "count"
        case "distance": return "m"
        case "active_calories", "total_calories": return "kcal"
        case "heart_rate", "resting_heart_rate": return "bpm"
        case "weight": return "kg"
        case "oxygen_saturation": return "%"
        default: return "minutes"
        }
    }

    static func r1(_ v: Double) -> Double { (v * 10).rounded() / 10 }

    /// 累计量（步数等）按天汇总的结果：{metric, unit, total, days:[{date, value}], count}，没有数据的天不列
    static func daily(_ metric: String, _ days: [(day: String, value: Double)]) -> [String: Any] {
        let steps = metric == "steps"
        let rows = days.filter { $0.value > 0 }
        func v(_ x: Double) -> Any { steps ? Int(x.rounded()) : r1(x) }
        return ["metric": metric, "unit": unit(metric), "total": v(rows.reduce(0) { $0 + $1.value }),
                "days": rows.map { ["date": $0.day, "value": v($0.value)] }, "count": rows.count]
    }

    static let permissionNote = "iPhone 不告诉 App 健康数据的读权限给没给：某项为空可能是这段时间没有记录，也可能是用户没允许 Familiar 读这一项。"
        + "直说没有查到，不要编造或估算；用户想补授权可以到 iPhone「健康」App › 右上角头像 › 隐私 › App › Familiar 里打开。"
}

/// 睡眠分段：HealthKit 只有一条条睡眠阶段样本，没有「一觉」的概念；间隔不到 1 小时的连在一起算一段（同 Android 的 sessions 形状）
enum SleepSessions {
    struct Sample: Equatable {
        var start: Date
        var end: Date
        var stage: String
        var source: String
    }

    static let gap: TimeInterval = 3600

    /// HKCategoryValueSleepAnalysis 原始值 → 阶段名（和 Android 的名字对齐：core → light）
    static func stage(_ raw: Int) -> String {
        switch raw {
        case 0: return "in_bed"
        case 1: return "sleeping"
        case 2: return "awake"
        case 3: return "light"
        case 4: return "deep"
        case 5: return "rem"
        default: return "unknown"
        }
    }

    /// 保留结束在 from 之后的段（跨午夜的那段算今天），最多 maxSessions 段（取最近的）
    static func sessions(_ samples: [Sample], from: Date, _ tz: TimeZone = .current) -> (sessions: [[String: Any]], totalMinutes: Int, truncated: Bool) {
        var groups: [[Sample]] = []
        for s in samples.sorted(by: { $0.start < $1.start }) {
            if let last = groups.last, let end = last.map(\.end).max(), s.start.timeIntervalSince(end) < gap {
                groups[groups.count - 1].append(s)
            } else {
                groups.append([s])
            }
        }
        let kept = groups.filter { ($0.map(\.end).max() ?? .distantPast) > from }
        let shown = kept.suffix(HealthArgs.maxSessions)
        var total = 0
        let out: [[String: Any]] = shown.map { g in
            let start = g.map(\.start).min()!, end = g.map(\.end).max()!
            let minutes = Int(end.timeIntervalSince(start) / 60)
            total += minutes
            var by: [String: Int] = [:]
            for s in g { by[s.stage, default: 0] += Int(s.end.timeIntervalSince(s.start) / 60) }
            return ["start": NodeTime.iso(start, tz), "end": NodeTime.iso(end, tz), "duration_minutes": minutes, "title": NSNull(),
                    "stage_minutes": by,
                    "stages": g.map { ["stage": $0.stage, "start": NodeTime.iso($0.start, tz), "end": NodeTime.iso($0.end, tz),
                                       "minutes": Int($0.end.timeIntervalSince($0.start) / 60)] as [String: Any] },
                    "source": g.first?.source ?? ""]
        }
        return (out, total, kept.count > shown.count)
    }
}

/// 健康数据主动上报（同 Android HealthWatcher）：今天的步数和最近一次心率，有变化才报 {metric, value, unit, period_start, period_end}。
/// 每次开始后第一轮只记水位不报（不回填历史）；新的一天还没走路（0 步）不报，只换水位。
struct HealthMark: Codable, Equatable {
    var day = ""
    var steps = -1.0
    var hrTime = 0.0

    mutating func report(day today: String, midnight: Date, now: Date, steps: Double?, heartRate: (at: Date, bpm: Double)?,
                         baseline: Bool, _ tz: TimeZone = .current) -> [[String: Any]] {
        var out: [[String: Any]] = []
        if let v = steps {
            if !baseline && (day != today || self.steps != v) && v > 0 {
                out.append(["metric": "steps", "value": Int(v.rounded()), "unit": "count",
                            "period_start": NodeTime.iso(midnight, tz), "period_end": NodeTime.iso(now, tz)])
            }
            day = today
            self.steps = v
        }
        if let hr = heartRate {
            let t = hr.at.timeIntervalSince1970
            if !baseline && t > hrTime {
                out.append(["metric": "heart_rate", "value": Int(hr.bpm.rounded()), "unit": "bpm",
                            "period_start": NodeTime.iso(hr.at, tz), "period_end": NodeTime.iso(hr.at, tz)])
            }
            hrTime = max(hrTime, t)
        }
        return out
    }
}

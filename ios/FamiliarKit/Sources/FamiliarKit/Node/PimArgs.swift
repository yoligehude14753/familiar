// 设备命令的参数与时间（同 Android PimArgs / NodeExecutor.parseTime / iso）：*_json 参数给数组或 JSON 字符串都收；
// 批量命令逐项执行，单项错（ItemError）记在 results 里，整条做不了（NodeError，如没授权）直接抛。
// 时间：上报和返回都写本地 ISO 带偏移（2026-11-12T14:00:00+08:00），全天写日期（2026-11-12）。
import Foundation

struct ItemError: Error, Equatable { var message: String; init(_ m: String) { message = m } }

enum NodeTime {
    private static func f(_ fmt: String, _ tz: TimeZone) -> DateFormatter {
        let d = DateFormatter()
        d.locale = Locale(identifier: "en_US_POSIX")
        d.calendar = Calendar(identifier: .gregorian)
        d.timeZone = tz
        d.dateFormat = fmt
        return d
    }

    static func iso(_ t: Date, _ tz: TimeZone = .current) -> String { f("yyyy-MM-dd'T'HH:mm:ssxxxxx", tz).string(from: t) }
    static func day(_ t: Date, _ tz: TimeZone = .current) -> String { f("yyyy-MM-dd", tz).string(from: t) }
    static func ms(_ t: Date) -> Int64 { Int64((t.timeIntervalSince1970 * 1000).rounded()) }

    /// ISO 日期（allDay = true，取那天 0 点）或时间（带不带偏移、秒都行；不带偏移按 tz）。认不出回 nil
    static func parse(_ s: String, _ tz: TimeZone = .current) -> (date: Date, allDay: Bool)? {
        let v = s.trimmingCharacters(in: .whitespaces)
        if v.count == 10, let d = f("yyyy-MM-dd", tz).date(from: v) { return (d, true) }
        let iso = ISO8601DateFormatter()
        for o: ISO8601DateFormatter.Options in [[.withInternetDateTime], [.withInternetDateTime, .withFractionalSeconds]] {
            iso.formatOptions = o
            if let d = iso.date(from: v.replacingOccurrences(of: " ", with: "T")) { return (d, false) }
        }
        for fmt in ["yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm", "yyyy-MM-dd HH:mm:ss", "yyyy-MM-dd HH:mm"] {
            if let d = f(fmt, tz).date(from: v) { return (d, false) }
        }
        return nil
    }
}

enum PimArgs {
    static func bad(_ m: String) -> NodeError { NodeError(code: "bad_request", message: m) }

    static func str(_ o: [String: Any], _ k: String) -> String? {
        if let s = o[k] as? String { return s }
        if let n = o[k] as? NSNumber, !(o[k] is Bool) { return n.stringValue }
        return nil
    }
    static func trimmed(_ o: [String: Any], _ k: String) -> String? { str(o, k).map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.flatMap { $0.isEmpty ? nil : $0 } }
    static func int(_ o: [String: Any], _ k: String) -> Int? {
        if o[k] is Bool { return nil }
        if let n = o[k] as? NSNumber { return n.intValue }
        return (o[k] as? String).flatMap { Int($0.trimmingCharacters(in: .whitespaces)) }
    }
    static func bool(_ o: [String: Any], _ k: String) -> Bool? { o[k] as? Bool }

    /// *_json：数组，或数组的 JSON 字符串；元素都要是对象
    static func items(_ p: [String: Any], _ key: String, required: Bool = true) throws -> [[String: Any]] {
        var v = p[key]
        if v == nil || v is NSNull { if required { throw bad("缺少 \(key)") }; return [] }
        if let s = v as? String {
            if s.trimmingCharacters(in: .whitespaces).isEmpty { if required { throw bad("\(key) 为空") }; return [] }
            guard let o = try? JSONSerialization.jsonObject(with: Data(s.utf8)) else { throw bad("\(key) 不是合法的 JSON") }
            v = o
        }
        guard let arr = v as? [Any] else { throw bad("\(key) 要是数组") }
        let objs = arr.compactMap { $0 as? [String: Any] }
        guard objs.count == arr.count else { throw bad("\(key) 的每一项要是对象") }
        if required && objs.isEmpty { throw bad("\(key) 是空数组") }
        return objs
    }

    /// 批量命令：逐项执行，{count, succeeded, failed, results:[{index, ok, …} | {index, ok:false, error}]}
    @MainActor
    static func each(_ list: [[String: Any]], _ one: (Int, [String: Any]) async throws -> [String: Any]) async throws -> [String: Any] {
        var results: [[String: Any]] = []
        var ok = 0
        for (i, o) in list.enumerated() {
            do {
                var r = try await one(i, o)
                r["index"] = i
                r["ok"] = true
                results.append(r)
                ok += 1
            } catch let e as ItemError {
                results.append(["index": i, "ok": false, "error": e.message])
            } catch let e as NodeError {
                throw e
            } catch {
                results.append(["index": i, "ok": false, "error": "系统拒绝了这次写入：\(error.localizedDescription)"])
            }
        }
        return ["count": results.count, "succeeded": ok, "failed": results.count - ok, "results": results]
    }

    /// 日程的起止（同 Android CalendarCommands.span）：全天给日期，end 是含当天的最后一天（存成次日 0 点）；
    /// 定时的 end 不给默认一小时，end 要晚于 start
    static func span(start: String, end: String?, allDay: Bool, tz: TimeZone = .current) throws -> (Date, Date) {
        guard let s = NodeTime.parse(start, tz) else { throw ItemError("无法识别 start：\(start)（用 ISO 时间如 2026-11-05T15:00）") }
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = tz
        let e = try end.flatMap { $0.trimmingCharacters(in: .whitespaces).isEmpty ? nil : $0 }.map { v -> (date: Date, allDay: Bool) in
            guard let x = NodeTime.parse(v, tz) else { throw ItemError("无法识别 end：\(v)（用 ISO 时间如 2026-11-05T16:00）") }
            return x
        }
        if allDay {
            let sd = cal.startOfDay(for: s.date)
            let ed = cal.startOfDay(for: e?.date ?? sd)
            if ed < sd { throw ItemError("end 不能早于 start") }
            return (sd, cal.date(byAdding: .day, value: 1, to: ed)!)
        }
        let ee = e?.date ?? s.date.addingTimeInterval(3600)
        if ee <= s.date { throw ItemError("end 要晚于 start") }
        return (s.date, ee)
    }

    /// 翻页：{truncated, next_offset}
    static func page<T>(_ all: [T], limit: Int, offset: Int) -> (rows: [T], more: Bool) {
        let o = max(0, offset)
        guard o < all.count else { return ([], false) }
        let end = min(all.count, o + max(1, limit))
        return (Array(all[o..<end]), end < all.count)
    }
}

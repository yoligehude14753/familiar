// 首次同步（device.data.publish mode=backfill）的分批计划：一批多少条、两批之间歇多久都照 Core 回应里的 history{batch, wait_ms, yield}
// （core/src/pam/ingest/history.py advice：用户在用 Familiar、后台忙或盘快满时让等更久），同 Android DataBackfill。
// 一轮的时间有限（前台一会儿、后台刷新约 20 秒）：歇完来不及再发一批就停，已发的指纹先存下，下次连上从没发的接着发，不重头来。
import Foundation

enum BackfillPlan {
    static let defaultBatch = 100
    static let maxBatch = 200
    static let defaultWait: TimeInterval = 5
    static let maxWait: TimeInterval = 600

    /// 还没发过（或发过之后变了）的条目 id，按 id 排
    static func pending(now: [String: [String: Any]], sent: [String: String]) -> [String] {
        now.keys.sorted().filter { id in now[id].map { sent[id] != Fingerprint.of($0) } ?? false }
    }

    static func batch(_ advice: [String: Any]?) -> Int {
        guard let n = (advice?["batch"] as? NSNumber)?.intValue, !(advice?["batch"] is Bool) else { return defaultBatch }
        return min(maxBatch, max(1, n))
    }

    static func wait(_ advice: [String: Any]?) -> TimeInterval {
        guard let ms = (advice?["wait_ms"] as? NSNumber)?.doubleValue else { return defaultWait }
        return min(maxWait, max(0, ms / 1000))
    }

    /// 歇完再发一批还来得及（留 5 秒给发和回）
    static func goOn(wait: TimeInterval, now: Date, deadline: Date) -> Bool { now.addingTimeInterval(wait + 5) < deadline }
}

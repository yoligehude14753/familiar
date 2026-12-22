// 增量上报的持久队列（同 Android DataOutbox，core/src/pam/ingest/device_data.py）：每个源一串递增序号，device.data.publish 带 queue / seqs，
// Core 回 acked_seq，删掉序号不大于它的；没送达的留在本机，下次连上补传，Core 按序号去重。
// 存一个 JSON 文件（权限 0600）：{queue, next:{源: 下一个序号}, items:{源: [{seq, item}]}}。每个源最多留 cap 条，超了丢最旧的。
import Foundation

final class NodeOutbox {
    let url: URL
    let cap: Int
    private(set) var queueID: String
    private var next: [String: Int] = [:]
    private var items: [String: [[String: Any]]] = [:]
    private let lock = NSLock()

    init(url: URL, cap: Int = 2000) {
        self.url = url
        self.cap = cap
        queueID = "ios-" + UUID().uuidString.lowercased().replacingOccurrences(of: "-", with: "").prefix(16)
        guard let d = try? Data(contentsOf: url), let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              let q = o["queue"] as? String, !q.isEmpty else { return }
        queueID = q
        next = o["next"] as? [String: Int] ?? [:]
        items = o["items"] as? [String: [[String: Any]]] ?? [:]
    }

    /// 排进队列（items 要能 JSON 序列化）
    func add(_ source: String, _ rows: [[String: Any]]) {
        let ok = rows.filter { JSONSerialization.isValidJSONObject($0) }
        guard !ok.isEmpty else { return }
        lock.lock()
        var n = next[source] ?? 1
        var list = items[source] ?? []
        for r in ok { list.append(["seq": n, "item": r]); n += 1 }
        if list.count > cap { list.removeFirst(list.count - cap) }
        items[source] = list
        next[source] = n
        lock.unlock()
        save()
    }

    func count(_ source: String) -> Int { lock.lock(); defer { lock.unlock() }; return items[source]?.count ?? 0 }

    var sources: [String] { lock.lock(); defer { lock.unlock() }; return items.filter { !$0.value.isEmpty }.keys.sorted() }

    /// 最早的一批（≤ max 条，Core 单次上限 200）
    func batch(_ source: String, max: Int = 200) -> (items: [[String: Any]], seqs: [Int]) {
        lock.lock(); defer { lock.unlock() }
        let b = (items[source] ?? []).prefix(max)
        return (b.compactMap { $0["item"] as? [String: Any] }, b.compactMap { $0["seq"] as? Int })
    }

    /// Core 回的 acked_seq：删掉不大于它的
    func ack(_ source: String, upTo seq: Int) {
        lock.lock()
        let before = items[source]?.count ?? 0
        items[source] = (items[source] ?? []).filter { ($0["seq"] as? Int ?? 0) > seq }
        let changed = before != (items[source]?.count ?? 0)
        lock.unlock()
        if changed { save() }
    }

    /// 换了 Core（或重新登录）：本机队列作废，换新 queue id
    func reset() {
        lock.lock()
        queueID = "ios-" + UUID().uuidString.lowercased().replacingOccurrences(of: "-", with: "").prefix(16)
        next = [:]
        items = [:]
        lock.unlock()
        save()
    }

    func publishParams(device: String, source: String, max: Int = 200) -> [String: Any]? {
        let b = batch(source, max: max)
        guard !b.items.isEmpty else { return nil }
        return ["device_id": device, "source": source, "items": b.items, "queue": queueID, "seqs": b.seqs]
    }

    private func save() {
        lock.lock()
        let o: [String: Any] = ["queue": queueID, "next": next, "items": items]
        lock.unlock()
        guard let d = try? JSONSerialization.data(withJSONObject: o) else { return }
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? d.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
}

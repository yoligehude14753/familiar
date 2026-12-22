// 数据源上报（docs/design/ios-node.md §2）：连上 Core 时报一次授权状态（client.register_capabilities 的 data_sources，
// Core 据此登记 ios.calendar / reminders / contacts / location / photos），然后各源读一轮：
// 第一次按回填批分批发（device.data.publish mode=backfill，最后一批 done；批大小和间隔照 Core 回的 history，一轮发不完下次接着发），
// 之后只把变了的排进持久队列（NodeOutbox）增量发。
// 换了 Core（core 公钥 / owner 变了）本机队列、指纹、回填标记、相册已读记录全部作废。
import Foundation
import UIKit

/// 一个走 device.data 的源（日历、提醒事项、通讯录）
@MainActor
protocol NodeSource: AnyObject {
    /// device.data 的 source
    var key: String { get }
    /// nil = 还没问过
    var granted: Bool? { get }
    /// 现在的全部条目（id → 条目）；没授权回 nil
    func snapshot() async -> [String: [String: Any]]?
    /// 不在了的 id 里，哪些是真删了（日历按时间窗读，滑出窗口的不算删）
    func reallyGone(_ ids: [String]) -> [String]
    /// 条目里 id 的键名（删除条目用）
    var idKey: String { get }
    func requestAccess() async
}

extension NodeSource {
    func reallyGone(_ ids: [String]) -> [String] { ids }
}

@MainActor
final class DataSync: NodeCapability {
    static let shared = DataSync()

    let dir: URL
    let outbox: NodeOutbox
    private var running = false
    private var reported: String?
    private let d = UserDefaults.standard

    private init() {
        dir = (FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first ?? FileManager.default.temporaryDirectory)
            .appendingPathComponent("node", isDirectory: true)
        outbox = NodeOutbox(url: dir.appendingPathComponent("outbox.json"))
    }

    var commands: [[String: Any]] { [] }
    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] { throw NodeError.unsupported(command) }

    var sources: [NodeSource] { [CalendarNode.shared.events, CalendarNode.shared.reminders, ContactsNode.shared] }

    func attached(_ link: CoreLink) {
        reported = nil
        Task { await self.round(link, photos: NodeCmd.appActive) }
    }

    func detached() {}

    // MARK: 一轮

    /// 报授权 → 各源读一轮 → 发队列 → （前台 / 后台刷新时）读一批照片
    func round(_ link: CoreLink, photos: Bool) async {
        guard !running else { return }
        running = true
        defer { running = false }
        let deadline = Date().addingTimeInterval(NodeCmd.appActive ? 120 : 20)
        bindOwner()
        await Permissions.askOnce()
        await report(link)
        for s in sources { await collect(s, link, until: deadline) }
        await flush(link)
        if photos { await PhotosNode.shared.round(link) }
    }

    /// 授权变了：重新 node.register（permissions 跟着变），连接随后回调 attached，重报授权、补读一轮
    func permissionsChanged() {
        reported = nil
        NodeHost.shared.changed()
    }

    /// 某个源有变化（EKEventStoreChanged、CNContactStoreDidChange）：连着就读一轮
    func sourceChanged() {
        guard let l = NodeWake.shared.current else { return }
        Task { await self.round(l, photos: false) }
    }

    private var owner: String { Store.corePub ?? Store.ownerID }

    private func bindOwner() {
        let o = owner
        guard d.string(forKey: "node.owner") != o else { return }
        d.set(o, forKey: "node.owner")
        outbox.reset()
        for s in ["calendar", "reminders", "contacts"] {
            d.removeObject(forKey: "node.backfilled.\(s)")
            try? FileManager.default.removeItem(at: printsURL(s))
        }
        d.removeObject(forKey: "node.location.last")
    }

    func dataSources() -> [String: Any] {
        func entry(_ g: Bool?, backfill: Bool = true) -> [String: Any] { ["is_permission_granted": g == true, "emits_proactively": true, "supports_backfill": backfill] }
        var out = ["calendar": entry(CalendarNode.shared.events.granted), "reminders": entry(CalendarNode.shared.reminders.granted),
                   "contacts": entry(ContactsNode.shared.granted), "location": entry(LocationNode.shared.granted), "photos": entry(PhotosNode.shared.granted),
                   "geofences": entry(LocationNode.shared.granted, backfill: false)]
        // HealthKit 不说读权限给没给：问过就当给了（没给时只是读不到、不上报）
        if HealthNode.shared.usable { out["health"] = entry(HealthNode.shared.asked && ConsentCenter.shared.healthAgreed, backfill: false) }
        return out
    }

    private func report(_ link: CoreLink) async {
        let ds = dataSources()
        let sig = Fingerprint.of(ds)
        guard reported != sig else { return }
        let dev = Store.device
        do {
            _ = try await link.request("client.register_capabilities", ["client_id": dev.nodeID, "platform": "ios", "display_name": dev.displayName,
                                                                         "capabilities": ["data_sources": ds]])
            reported = sig
        } catch {
            NSLog("数据源上报失败：\(error.localizedDescription)")
        }
    }

    // MARK: 读与发

    private func printsURL(_ key: String) -> URL { dir.appendingPathComponent("prints-\(key).json") }

    private func loadPrints(_ key: String) -> [String: String] {
        guard let data = try? Data(contentsOf: printsURL(key)), let o = try? JSONSerialization.jsonObject(with: data) as? [String: String] else { return [:] }
        return o
    }

    private func savePrints(_ key: String, _ p: [String: String]) {
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        if let data = try? JSONSerialization.data(withJSONObject: p) { try? data.write(to: printsURL(key), options: .atomic) }
    }

    private func collect(_ s: NodeSource, _ link: CoreLink, until deadline: Date) async {
        guard s.granted == true, let now = await s.snapshot() else { return }
        let key = s.key
        let old = loadPrints(key)
        let diff = Fingerprint.diff(old: old, now: now)
        if !d.bool(forKey: "node.backfilled.\(key)") {
            await backfill(key, now, sent: old, link, until: deadline)
            return
        }
        let gone = s.reallyGone(diff.deleted)
        var prints = diff.prints
        for id in diff.deleted where !gone.contains(id) { prints[id] = old[id] }  // 滑出时间窗的：留着指纹，不算删
        let rows = diff.changed + Fingerprint.deletions(gone, key: s.idKey, at: Date())
        if !rows.isEmpty { outbox.add(key, rows) }
        savePrints(key, prints)
    }

    /// 第一次：按回填批分批发（BackfillPlan），每批送达就记下它的指纹；这一轮时间不够就停，下次从没发的接着发，全部发完才算回填完
    private func backfill(_ key: String, _ now: [String: [String: Any]], sent old: [String: String], _ link: CoreLink, until deadline: Date) async {
        var sent = old.filter { now[$0.key] != nil }
        var left = BackfillPlan.pending(now: now, sent: sent)
        var advice: [String: Any]?
        repeat {
            let ids = Array(left.prefix(BackfillPlan.batch(advice)))
            let last = ids.count == left.count
            do {
                let r = try await link.request("device.data.publish", ["device_id": Store.device.nodeID, "source": key, "items": ids.compactMap { now[$0] },
                                                                        "mode": "backfill", "done": last])
                advice = r["history"] as? [String: Any]
            } catch {
                NSLog("\(key) 回填没发完：\(error.localizedDescription)")
                return
            }
            for id in ids { if let o = now[id] { sent[id] = Fingerprint.of(o) } }
            savePrints(key, sent)
            left.removeFirst(ids.count)
            if left.isEmpty { break }
            let wait = BackfillPlan.wait(advice)
            guard BackfillPlan.goOn(wait: wait, now: Date(), deadline: deadline) else { return }
            try? await Task.sleep(nanoseconds: UInt64(wait * 1_000_000_000))
        } while true
        d.set(true, forKey: "node.backfilled.\(key)")
    }

    /// 排进队列并尽快发（位置变化等）
    func enqueue(_ source: String, _ rows: [[String: Any]]) {
        guard ConsentCenter.shared.dataAgreed else { return }  // 没同意告知页：不往外排任何数据
        outbox.add(source, rows)
    }

    /// 发队列：每个源按批发，Core 回 acked_seq 删掉；出错停，下次连上续
    func flush(_ link: CoreLink) async {
        let dev = Store.device.nodeID
        for src in outbox.sources {
            while let p = outbox.publishParams(device: dev, source: src) {
                do {
                    let r = try await link.request("device.data.publish", p)
                    guard let acked = r["acked_seq"] as? Int else { break }
                    let before = outbox.count(src)
                    outbox.ack(src, upTo: acked)
                    if outbox.count(src) == before { break }
                } catch {
                    NSLog("\(src) 上报失败：\(error.localizedDescription)")
                    return
                }
            }
        }
    }
}

/// 第一次连上 Core 时把要用的系统授权问一遍（一项一项来，每项只问一次；只在前台问）
@MainActor
enum Permissions {
    private static let key = "node.permissions.asked.v1"
    private static var asking = false

    static func askOnce() async {
        guard NodeCmd.appActive, !asking, !UserDefaults.standard.bool(forKey: key) else { return }
        asking = true
        defer { asking = false }
        await PushNode.shared.requestAccess()
        for s in DataSync.shared.sources where s.granted == nil { await s.requestAccess() }
        if PhotosNode.shared.granted == nil { await PhotosNode.shared.requestAccess() }
        if LocationNode.shared.granted == nil { LocationNode.shared.requestAccess() }
        UserDefaults.standard.set(true, forKey: key)
        NodeHost.shared.changed()
    }
}

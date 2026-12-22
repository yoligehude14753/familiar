// 分享给 Familiar 的 App 这一半：连上 Core（打开、后台刷新）时把分享扩展存进 App Group share-inbox 的内容发进主聊天（格式见 FamiliarKit ShareItem）。
// 附件经续传会话 POST/PUT /v1/uploads 传（HTTP；中继入口不转 HTTP 时换同一台 Core 的直连入口，都没有就先留着，等能直连时再发），再 chat.stream 发一条用户消息；
// 发成了（或 Core 说是重复的）才删目录，没发成留着下次再试。超过 7 天还没发出去的丢掉，免得占地方。
import Foundation
import CryptoKit

@MainActor
final class ShareInbox: NodeCapability {
    static let shared = ShareInbox()
    private var running = false
    static let keepDays = 7.0

    var commands: [[String: Any]] { [] }
    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] { throw NodeError.unsupported(command) }

    func attached(_ link: CoreLink) {
        Task { await flush(link) }
    }

    private var root: URL? {
        guard let g = Bundle.main.object(forInfoDictionaryKey: ShareItem.groupKey) as? String, !g.isEmpty,
              let c = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: g) else { return nil }
        return c.appendingPathComponent(ShareItem.inbox)
    }

    func flush(_ link: CoreLink) async {
        guard !running, let root else { return }
        running = true
        defer { running = false }
        let fm = FileManager.default
        let dirs = ((try? fm.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)) ?? []).sorted { $0.lastPathComponent < $1.lastPathComponent }
        var items: [(URL, ShareItem)] = []
        for d in dirs {
            guard let data = try? Data(contentsOf: d.appendingPathComponent(ShareItem.itemFile)),
                  let it = try? ShareItem.decoder().decode(ShareItem.self, from: data) else {
                // 扩展还在写，或写坏了：一天前的就清掉
                let made = (try? d.resourceValues(forKeys: [.creationDateKey]).creationDate) ?? Date()
                if Date().timeIntervalSince(made) > 86_400 { try? fm.removeItem(at: d) }
                continue
            }
            if Date().timeIntervalSince(it.createdAt) > Self.keepDays * 86_400 { try? fm.removeItem(at: d); continue }
            items.append((d, it))
        }
        for (d, it) in items.sorted(by: { $0.1.createdAt < $1.1.createdAt }) {
            guard await send(it, dir: d, link) else { return }
            try? fm.removeItem(at: d)
        }
    }

    private func send(_ it: ShareItem, dir: URL, _ link: CoreLink) async -> Bool {
        var ids: [String] = []
        if !it.files.isEmpty {
            guard let base = uploadBase(link), let up = await upload(it.files, dir: dir, base: base) else { return false }
            ids = up
        }
        if it.text.isEmpty && ids.isEmpty { return true }
        do {
            _ = try await link.request("chat.stream", it.streamParams(fileIDs: ids))
            return true
        } catch {
            NSLog("分享的内容没发出去：\(error.localizedDescription)")
            return false
        }
    }

    private func uploadBase(_ link: CoreLink) -> String? {
        let u = link.entry.url
        let b = RosterEntry.httpBases(u, known: Store.roster.map(\.url)).first ?? u
        return RosterEntry.isRelay(b) ? nil : (b.hasSuffix("/") ? String(b.dropLast()) : b)
    }

    /// 每个附件走一个续传会话（POST /v1/uploads → PUT ?offset= 每块 8 MB 带 X-Chunk-Sha256），回 file_id（顺序同 files）；整传 POST /v1/files 已删。
    /// 已经是直连入口（uploadBase 不用中继），不占聊天那条 Noise 连接；一块失败原地重试，从 Core 已收到的偏移接着传
    private func upload(_ files: [ShareItem.File], dir: URL, base: String) async -> [String]? {
        guard let token = AppModel.shared.auth?.access else { return nil }
        var ids: [String] = []
        for f in files {
            let src = dir.appendingPathComponent(f.name)
            guard FileManager.default.fileExists(atPath: src.path) else { continue }
            guard let id = await uploadOne(src, name: f.name, base: base, token: token) else { return nil }
            ids.append(id)
        }
        return ids
    }

    private func uploadOne(_ src: URL, name: String, base: String, token: String) async -> String? {
        let size = (try? src.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
        func call(_ path: String, _ method: String, _ body: Data?, _ headers: [String: String]) async -> (Data, Int)? {
            guard let url = URL(string: base + path) else { return nil }
            var r = URLRequest(url: url, timeoutInterval: 120)
            r.httpMethod = method
            r.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")  // 令牌在头里，不进地址
            for (k, v) in headers { r.setValue(v, forHTTPHeaderField: k) }
            let res = body == nil ? try? await URLSession.shared.data(for: r) : try? await URLSession.shared.upload(for: r, from: body!)
            guard let res else { return nil }
            return (res.0, (res.1 as? HTTPURLResponse)?.statusCode ?? 0)
        }
        func obj(_ d: Data) -> [String: Any] { (try? JSONSerialization.jsonObject(with: d) as? [String: Any]) ?? [:] }
        guard let begin = try? JSONSerialization.data(withJSONObject: ["name": name, "size": size]),
              let (bd, bc) = await call("/v1/uploads", "POST", begin, ["Content-Type": "application/json"]), bc == 200 || bc == 201,
              let uid = obj(bd)["upload_id"] as? String, let fh = try? FileHandle(forReadingFrom: src) else { return nil }
        defer { try? fh.close() }
        let chunk = obj(bd)["chunk_size"] as? Int ?? 8 * 1024 * 1024
        var off = 0, tries = 0, empty = size == 0
        while off < size || empty {
            try? fh.seek(toOffset: UInt64(off))
            let data = (try? fh.read(upToCount: chunk)) ?? Data()
            let sum = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
            if let (d, code) = await call("/v1/uploads/\(uid)?offset=\(off)", "PUT", data, ["Content-Type": "application/octet-stream", "X-Chunk-Sha256": sum]) {
                if code == 200 {
                    tries = 0; empty = false
                    let o = obj(d)
                    if let f = o["file"] as? [String: Any], let id = f["file_id"] as? String { return id }
                    off = (o["offset"] as? Int) ?? off + data.count
                    continue
                }
                if code == 409 || code == 422 { off = (obj(d)["offset"] as? Int) ?? off; tries += 1; if tries > 5 { return nil }; continue }
            }
            tries += 1
            if tries > 5 { return nil }
            try? await Task.sleep(nanoseconds: UInt64(1_000_000_000) * UInt64(min(8, 1 << (tries - 1))))
            if let (d, code) = await call("/v1/uploads/\(uid)", "GET", nil, [:]), code == 200 { // 断在半块：问清收到多少再接着传
                let o = obj(d)
                if let f = o["file"] as? [String: Any], let id = f["file_id"] as? String { return id }
                off = (o["offset"] as? Int) ?? off
            }
        }
        return nil
    }
}

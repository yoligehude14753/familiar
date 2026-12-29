// 大文件走哪条路（M54，同 web lib/bulkRoute.ts、Android net/BulkRoute.kt）：
// 文件达到 client.toml [media] bulk_min_mb（默认 8）且名册里有 https 公网入口（kind=public）或当前就在局域网时，直连这个入口发普通 HTTP（带 X-Pam-Bulk: 1，
// TunnelURLProtocol 不拦），不占聊天那条 Noise 连接；没有直连入口（只连着中继 / 国内明文入口）而 Noise 连着时，请求带 X-Pam-Bulk: conn，
// 由 TunnelURLProtocol 转给第二条加密连接（BulkConn.swift，X41）。直连 / 第二条连接连续失败两次（TLS / 超时立刻）换回聊天隧道，同一个上传会话、偏移不归零。
// 上传一律是续传会话（POST /v1/uploads → PUT ?offset= 每块 ≤16 MB 带 X-Chunk-Sha256），整传 POST /v1/files 已删。
import Foundation
import CryptoKit

enum BulkRoute {
    static let header = "X-Pam-Bulk"
    static let headerDirect = "1"
    static let headerConn = "conn"
    /// 第二条连接的请求地址只是占位（TunnelURLProtocol 按头选路，不解析主机）；路径照常是 /v1/...
    static let connBase = "http://bulk.pam.invalid"
    static let defaultMinMB = 8.0
    static let directFails = 2
    static let defaultsKey = "pam.client_config.media"
    private static let lock = NSLock()
    nonisolated(unsafe) private static var minMB: Double?

    /// client_config = {values, rev}（hello_ok.client_config / config.updated）；media.bulk_min_mb 只认正数，没下发回到默认
    static func apply(_ clientConfig: [String: Any]?, defaults d: UserDefaults = .standard) {
        let media = (clientConfig?["values"] as? [String: Any])?["media"] as? [String: Any] ?? [:]
        let v = positive(media["bulk_min_mb"])
        lock.lock(); minMB = v; lock.unlock()
        if let v { d.set(v, forKey: defaultsKey) } else { d.removeObject(forKey: defaultsKey) }
    }

    static func minBytes(defaults d: UserDefaults = .standard) -> Int64 {
        lock.lock(); let c = minMB; lock.unlock()
        let mb = c ?? positive(d.object(forKey: defaultsKey)) ?? defaultMinMB
        return Int64(mb * 1024 * 1024)
    }

    private static func positive(_ x: Any?) -> Double? {
        guard let n = x as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return nil }
        let d = n.doubleValue
        return d.isFinite && d > 0 ? d : nil
    }

    struct Base: Equatable {
        let url: String
        let direct: Bool
        var conn: Bool = false
        /// 请求上要带的 X-Pam-Bulk 值；nil = 不带
        var headerValue: String? { direct ? BulkRoute.headerDirect : conn ? BulkRoute.headerConn : nil }
    }

    /// 这次传输的入口顺序：直连入口在前（文件够大时），隧道入口（当前连着的）兜底。kind 取名册给的，没给按 CoreClient.urlKind
    static func bases(active: String, roster: [RosterEntry], size: Int64, minBytes: Int64, tunnelUp: Bool = false) -> [Base] {
        let a = active.replacingOccurrences(of: #"/+$"#, with: "", options: .regularExpression)
        func kind(_ u: String, _ k: String?) -> String? { k ?? CoreClient.urlKind(u) }
        var out: [Base] = []
        if size >= minBytes {
            let activeKind = kind(a, roster.first { $0.url == a }?.kind)
            // 就在局域网 / 本机（回环地址也算直连，S07-F2）：本来就是直连
            if activeKind == "lan" || activeKind == "tailscale" || activeKind == "local" { out.append(Base(url: a, direct: true)) }
            for e in roster {
                let u = e.url.replacingOccurrences(of: #"/+$"#, with: "", options: .regularExpression)
                if kind(u, e.kind) == "public", u.hasPrefix("https://"), !out.contains(where: { $0.url == u }) { out.append(Base(url: u, direct: true)) }
            }
        }
        // 没有直连入口：Noise 连着就另开第二条加密连接传（BulkConn.swift），聊天那条隧道留给聊天；开不了时 TunnelURLProtocol 退回聊天隧道
        if size >= minBytes, tunnelUp, !out.contains(where: { $0.direct }) { out.append(Base(url: connBase, direct: false, conn: true)) }
        // 隧道兜底：当前入口。中继地址 <relay>/h/<id> 的 HTTP 在隧道里打到 Core 的 /v1/...，不剥 /h/<id> 会 404
        let fallback = a.replacingOccurrences(of: #"/h/[a-z2-7]{16}$"#, with: "", options: .regularExpression)
        out.append(Base(url: fallback, direct: false))
        return out
    }

    /// 直连入口（或第二条连接）连续失败两次（SSL / 超时立刻）换下一个，聊天隧道入口原地不换。换了就留在新入口，偏移由调用方保留。
    /// 契约「大文件选路与换路」，用例 proto/vectors/bulk_route.json；PUT 回 429 不是失败，不要调 failed
    struct Failover {
        let bases: [Base]
        private(set) var index = 0
        private var streak = 0
        init(_ b: [Base]) { bases = b }
        var current: Base { bases[min(index, bases.count - 1)] }
        mutating func ok() { streak = 0 }
        /// 返回 true = 换了入口
        @discardableResult mutating func failed(_ e: Error?) -> Bool {
            streak += 1
            let code = (e as? URLError)?.code
            let hard = code == .timedOut || code == .secureConnectionFailed || code == .serverCertificateUntrusted || code == .cannotConnectToHost
            guard current.direct || current.conn, hard || streak >= BulkRoute.directFails, index < bases.count - 1 else { return false }
            index += 1; streak = 0; return true
        }
    }

    /// PUT 回 429 too_many_uploads 时等多久再原地重试（Retry-After 秒，没给或不合理按 2 秒，最多 30 秒；web / Android busyWaitMs 同式）
    static func busyWaitNanos(_ retryAfter: String?) -> UInt64 {
        let s = retryAfter.flatMap { Int($0.trimmingCharacters(in: .whitespaces)) }.map { min(30, max(1, $0)) } ?? 2
        return UInt64(s) * 1_000_000_000
    }

    enum UploadError: Error { case tooLarge, failed }

    /// 续传会话上传一个本地文件，返回 Core 的附件项（file_id/url/…）
    static func upload(file: URL, name: String, mime: String, sessionID: String?, size: Int64, active: String, roster: [RosterEntry], token: String) async throws -> [String: Any] {
        var fo = Failover(bases(active: active, roster: roster, size: size, minBytes: minBytes(), tunnelUp: Tunnel.current != nil))
        var retryAfter: String?  // 最近一次响应的 Retry-After（429 时按它等）
        func send(_ path: String, method: String, body: Data?, headers: [String: String] = [:]) async throws -> (Data, Int) {
            let b = fo.current
            guard let url = URL(string: b.url + path) else { throw UploadError.failed }
            var r = URLRequest(url: url, timeoutInterval: 60)
            r.httpMethod = method
            r.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")  // 令牌在头里，不进地址
            if let v = b.headerValue { r.setValue(v, forHTTPHeaderField: header) }
            for (k, v) in headers { r.setValue(v, forHTTPHeaderField: k) }
            let (d, resp) = body == nil ? try await URLSession.shared.data(for: r) : try await URLSession.shared.upload(for: r, from: body!)
            let http = resp as? HTTPURLResponse
            retryAfter = http?.value(forHTTPHeaderField: "Retry-After")
            return (d, http?.statusCode ?? 0)
        }
        func json(_ d: Data) -> [String: Any] { (try? JSONSerialization.jsonObject(with: d) as? [String: Any]) ?? [:] }

        var beginBody: [String: Any] = ["name": name, "size": size, "mime": mime]
        if let s = sessionID, !s.isEmpty { beginBody["session_id"] = s }
        var uploadID = "", chunk = 8 * 1024 * 1024
        for attempt in 0..<6 {
            do {
                let (d, code) = try await send("/v1/uploads", method: "POST", body: try JSONSerialization.data(withJSONObject: beginBody), headers: ["Content-Type": "application/json"])
                if code == 413 { throw UploadError.tooLarge }
                guard code == 200 || code == 201, let id = json(d)["upload_id"] as? String else { throw UploadError.failed }
                uploadID = id; chunk = json(d)["chunk_size"] as? Int ?? chunk; fo.ok(); break
            } catch UploadError.tooLarge { throw UploadError.tooLarge } catch {
                fo.failed(error)
                if attempt == 5 { throw UploadError.failed }
                try await Task.sleep(nanoseconds: UInt64(1_000_000_000) * UInt64(min(8, 1 << attempt)))
            }
        }
        let fh = try FileHandle(forReadingFrom: file)
        defer { try? fh.close() }
        var off: Int64 = 0, tries = 0, empty = size == 0
        while off < size || empty {
            try fh.seek(toOffset: UInt64(off))
            let data = try fh.read(upToCount: chunk) ?? Data()
            let sum = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
            do {
                let (d, code) = try await send("/v1/uploads/\(uploadID)?offset=\(off)", method: "PUT", body: data, headers: ["Content-Type": "application/octet-stream", "X-Chunk-Sha256": sum])
                if code == 429 { // 同时写块的太多（不是网络坏）：等 Retry-After 原地重试同一块，不换路、不算失败（S07-F1）
                    try await Task.sleep(nanoseconds: busyWaitNanos(retryAfter))
                    continue
                }
                if code == 409 || code == 422 { // 收到的和我们以为的不一样 / 内容没对上：按 Core 给的 offset 来
                    off = (json(d)["offset"] as? NSNumber)?.int64Value ?? off
                    if code == 422 { tries += 1; if tries > 5 { throw UploadError.failed } }
                    continue
                }
                guard code == 200 else { throw UploadError.failed }
                tries = 0; empty = false; fo.ok()
                let o = json(d)
                off = (o["offset"] as? NSNumber)?.int64Value ?? off + Int64(data.count)
                if let f = o["file"] as? [String: Any] { return f }
            } catch {
                fo.failed(error)
                tries += 1
                if tries > 5 { throw UploadError.failed }
                try await Task.sleep(nanoseconds: UInt64(1_000_000_000) * UInt64(min(8, 1 << (tries - 1))))
                // 断在半块：问清楚 Core 收到多少再接着传（偏移保留，换了入口也一样）
                if let (d, code) = try? await send("/v1/uploads/\(uploadID)", method: "GET", body: nil), code == 200 {
                    let o = json(d)
                    if let f = o["file"] as? [String: Any] { return f }
                    off = (o["offset"] as? NSNumber)?.int64Value ?? off
                }
            }
        }
        throw UploadError.failed
    }
}

// 第二条加密连接（X41，同 Android net/BulkConn.kt、web lib/bulkConn.ts）：没有 https / 局域网直连入口（只连着中继或国内明文入口）时，大文件（≥ bulk_min_mb）
// 不占聊天那条 Noise 连接。流程：聊天连接上 bulk.ticket 取一张票（60 秒、只能用一次、绑身份和设备）→ 再开一条 Noise WebSocket（中继地址带 ?kind=bulk，
// 中继按「传输连接」单独计数）→ hello {mode:"bulk", ticket, node_id} → Core 回 hello_ok{mode:"bulk"} 后只走隧道流，不推事件、不收请求。
// 按需开：TunnelURLProtocol 收到 X-Pam-Bulk: conn 的请求时才开；没有在途流且空闲 60 s（Core 的 bulk.idle_s 同为 60 s）就关；
// 断了在途的流失败，上传按偏移续传（BulkRoute.upload），下一次请求取新票重连。取不到票（旧 Core）、连不上：tunnel() 返回 nil，调用方退回聊天隧道。
import CryptoKit
import Foundation

final class BulkConn: @unchecked Sendable {
    static let shared = BulkConn()
    static let idleSeconds: TimeInterval = 60
    private static let helloTimeout: TimeInterval = 15

    /// 聊天连接的信息：怎么开第二条（入口地址、Core 公钥、设备 id）和怎么取票（在聊天连接上调 bulk.ticket；失败抛错）
    struct Target {
        let url: String
        let pin: Data
        let nodeID: String
        let ticket: () async throws -> String
    }

    private final class Link: @unchecked Sendable {
        let task: URLSessionWebSocketTask
        let tunnel: Tunnel
        var lastUse = Date()
        var dead = false
        init(task: URLSessionWebSocketTask, tunnel: Tunnel) { self.task = task; self.tunnel = tunnel }
    }

    private let lock = NSLock()
    private var target: Target?
    private var link: Link?
    private var unsupported = false
    private var opening: Task<Tunnel?, Never>?
    private var sweeper: Task<Void, Never>?
    /// 测试用：空闲多久关
    var idleSeconds = BulkConn.idleSeconds

    /// 中继地址（<relay>/h/<host_id>/v1/noise）加 ?kind=bulk：中继把它按「传输连接」计数，不占聊天那 64 个名额；其他入口不用
    static func wsURL(_ entryURL: String) -> String {
        var s = entryURL.replacingOccurrences(of: #"/+$"#, with: "", options: .regularExpression)
        if s.hasPrefix("https://") { s = "wss://" + s.dropFirst(8) } else if s.hasPrefix("http://") { s = "ws://" + s.dropFirst(7) }
        s += "/v1/noise"
        if s.range(of: #"/h/[a-z2-7]{16}/v1/noise$"#, options: .regularExpression) != nil { s += "?kind=bulk" }
        return s
    }

    /// 聊天连接建好 / 断开时调：换了连接就关掉旧的第二条（票据和令牌是旧连接的），旧 Core 的「不支持」记号也清掉
    func bind(_ t: Target?) {
        lock.lock(); target = t; unsupported = false; let old = link; link = nil; lock.unlock()
        close(old)
    }

    var isOpen: Bool { lock.lock(); defer { lock.unlock() }; return link.map { !$0.dead } ?? false }

    /// 要用第二条连接：开着就复用；没开就取票、连接、握手；开不了返回 nil。并发调用共用同一次握手
    func tunnel() async -> Tunnel? {
        lock.lock()
        if let l = link, !l.dead { lock.unlock(); return l.tunnel }
        if let o = opening { lock.unlock(); return await o.value }
        guard let t = target, !unsupported else { lock.unlock(); return nil }
        let task = Task<Tunnel?, Never> { [self] in await open(t) }
        opening = task
        lock.unlock()
        let r = await task.value
        lock.lock(); opening = nil; lock.unlock()
        return r
    }

    /// 这次请求用过 / 用完了：重新计空闲时间
    func touchNow(_ t: Tunnel) { lock.lock(); if let l = link, l.tunnel === t { l.lastUse = Date() }; lock.unlock() }

    private func open(_ t: Target) async -> Tunnel? {
        let ticket: String
        do { ticket = try await t.ticket() } catch {
            if case CoreError.remote(let code, _) = error, code == "unknown_method" { lock.lock(); unsupported = true; lock.unlock() }  // 旧 Core：这条聊天连接上不再试
            return nil
        }
        guard let url = URL(string: Self.wsURL(t.url)) else { return nil }
        let task = SslipHost.webSocketTask(url)
        task.resume()
        let hs = NoiseXX.Handshake(initiator: true, s: Curve25519.KeyAgreement.PrivateKey())
        let timer = Task {
            do { try await Task.sleep(nanoseconds: UInt64(Self.helloTimeout * 1_000_000_000)); task.cancel(with: .goingAway, reason: nil) } catch {}  // 被取消（握手成功）不动连接
        }
        defer { timer.cancel() }
        do {
            try await task.send(.data(try hs.write()))
            guard case .data(let m2) = try await task.receive() else { throw NoiseError.state }
            _ = try hs.read(m2)
            guard hs.rs == t.pin else { task.cancel(with: .normalClosure, reason: nil); return nil }  // 公钥不对：不发 msg3
            let hello = try JSONSerialization.data(withJSONObject: ["type": "hello", "mode": "bulk", "ticket": ticket, "node_id": t.nodeID])
            try await task.send(.data(try hs.write(hello)))
            let (tx, rx) = hs.split()
            guard case .data(let ct) = try await task.receive() else { throw NoiseError.state }
            let pt = try rx.decrypt(Data(), ct)
            guard let flag = pt.first, flag & 4 == 0,
                  let o = (try? JSONSerialization.jsonObject(with: pt.dropFirst())) as? [String: Any], o["type"] as? String == "hello_ok" else { task.cancel(with: .goingAway, reason: nil); return nil }
            // 加密 + 发送放在同一个串行队列里：Noise 的 nonce 必须和发送顺序一致（Tunnel 的请求线程和 ACK 都会发帧）
            let sendQ = DispatchQueue(label: "pam.bulkconn.send")
            let tunnel = Tunnel(host: "bulk") { f in
                sendQ.async { if let ct = try? tx.encrypt(Data(), Data([5]) + f) { task.send(.data(ct)) { _ in } } }
            }
            let l = Link(task: task, tunnel: tunnel)
            lock.lock(); link = l; lock.unlock()
            startSweeper()
            Task.detached { [self] in
                for await frame in FramePump.frames(task) {
                    guard case .success(.data(let d)) = frame else { if case .failure = frame { break } else { continue } }
                    guard let pt = try? rx.decrypt(Data(), d), let flag = pt.first else { break }
                    if flag & 4 != 0 { tunnel.onFrame(Data(pt.dropFirst())) }  // 传输连接只收 HTTP 流帧，别的忽略
                }
                gone(l)
            }
            return tunnel
        } catch { task.cancel(with: .goingAway, reason: nil); return nil }
    }

    private func gone(_ l: Link) {
        lock.lock(); l.dead = true; if link === l { link = nil }; lock.unlock()
        l.tunnel.fail()  // 在途的流失败：上传按偏移续、下一次请求取新票重连
        l.task.cancel(with: .goingAway, reason: nil)
    }

    private func close(_ l: Link?) {
        guard let l else { return }
        lock.lock(); l.dead = true; lock.unlock()
        l.tunnel.fail()
        l.task.cancel(with: .normalClosure, reason: nil)
    }

    /// 空闲检查：没有在途流、超过 idleSeconds 没用过就关（导出给测试）
    func sweep(now: Date = Date()) {
        lock.lock(); let l = link; lock.unlock()
        guard let l else { return }
        if l.tunnel.active > 0 { lock.lock(); l.lastUse = now; lock.unlock(); return }
        lock.lock(); let idle = now.timeIntervalSince(l.lastUse) >= idleSeconds; if idle, link === l { link = nil }; lock.unlock()
        if idle { close(l) }
    }

    private func startSweeper() {
        lock.lock(); defer { lock.unlock() }
        guard sweeper == nil else { return }
        sweeper = Task.detached { [self] in
            while !Task.isCancelled { try? await Task.sleep(nanoseconds: 5_000_000_000); sweep() }
        }
    }
}

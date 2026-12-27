// Noise 通道里的 HTTP（core/src/pam/mesh/tunnel.py，proto/CONTRACT.md「Noise 里的 HTTP」）：macOS 原生端。
// TunnelURLProtocol 注册在原生 URLSession 上：发往当前 Core 的 /v1/ 数据请求（产物下载、安装包、OTA manifest），在 Noise 连上时改走加密通道。
// 壳里的 web 页面另有 Service Worker（web/public/sw.js）走页面自己的 Noise 连接，不经这里。
// 流帧：4 字节 stream_id（大端，本端奇数）+ 1 字节类型 + 负载；1 REQ 2 BODY 3 END 4 RES（{status, headers, length}）5 DATA 6 FIN 7 RESET
// 带 X-Pam-Bulk: 1 的请求是大文件直连（BulkRoute.swift），TunnelURLProtocol 不拦，走普通 HTTP；X-Pam-Bulk: conn 的走第二条加密连接（BulkConn.swift），取不到时退回这条隧道
import Foundation

final class Tunnel: @unchecked Sendable {
    static let REQ: UInt8 = 1, BODY: UInt8 = 2, END: UInt8 = 3, RES: UInt8 = 4, DATA: UInt8 = 5, FIN: UInt8 = 6, RESET: UInt8 = 7, ACK: UInt8 = 8
    private static let ackEvery = 256 * 1024  // 每收 256 KB 回一次 ACK（Core 每条流最多领先 1 MB）
    private static let lock = NSLock()
    nonisolated(unsafe) private static var _current: Tunnel?
    static var current: Tunnel? { lock.lock(); defer { lock.unlock() }; return _current }
    static func set(_ t: Tunnel?) { lock.lock(); let old = _current; _current = t; lock.unlock(); old?.fail() }

    struct Sink { let head: (Int, [String: String]) -> Void; let data: (Data) -> Void; let end: () -> Void; let error: (String) -> Void }

    let host: String  // 这条 Noise 连的 Core（host[:port]）
    private let send: (Data) -> Void
    private var next: UInt32 = 1
    private var sinks: [UInt32: Sink] = [:]
    private var unacked: [UInt32: Int] = [:]
    private let q = DispatchQueue(label: "pam.tunnel")

    /// 哪些路径不走隧道：Core 下发的 tunnel.deny（hello_ok.client_config.values.tunnel.deny；Core 的 tunnel.DENY 是唯一来源，端上不留名单）。
    /// 隧道建在 hello_ok 之后，建的时候就带着；没下发（空）就一律不走隧道
    let deny: [String]

    init(host: String, deny: [String] = [], send: @escaping (Data) -> Void) { self.host = host; self.deny = deny; self.send = send }

    /// client_config = {values, rev}（nil = 旧 Core）里取 tunnel.deny：只认字符串项
    static func denyList(_ clientConfig: [String: Any]?) -> [String] {
        let t = (clientConfig?["values"] as? [String: Any])?["tunnel"] as? [String: Any]
        return (t?["deny"] as? [Any])?.compactMap { $0 as? String }.filter { !$0.isEmpty } ?? []
    }

    static func frame(_ sid: UInt32, _ kind: UInt8, _ p: Data = Data()) -> Data {
        var be = sid.bigEndian; var d = Data(bytes: &be, count: 4); d.append(kind); d.append(p); return d
    }

    /// 这台 Core 的地址都算：当前连的，以及名册和出厂入口里的其他地址（公网入口、中继）
    func covers(_ u: URL) -> Bool {
        guard let h = u.host, u.path.hasPrefix("/v1/"), !deny.isEmpty, !deny.contains(where: { u.path.hasPrefix($0) }) else { return false }
        let hp = h + (u.port.map { ":\($0)" } ?? "")
        return hp == host || (Store.roster.map(\.url) + Store.bootstrap).contains { Self.hostPort($0) == hp }
    }
    static func hostPort(_ s: String) -> String? { URLComponents(string: s).flatMap { c in c.host.map { $0 + (c.port.map { ":\($0)" } ?? "") } } }

    func onFrame(_ f: Data) {
        guard f.count >= 5 else { return }
        let b = [UInt8](f)
        let sid = UInt32(b[0]) << 24 | UInt32(b[1]) << 16 | UInt32(b[2]) << 8 | UInt32(b[3]), kind = b[4], p = f.subdata(in: 5..<f.count)
        q.async { [self] in
            guard let s = sinks[sid] else { return }
            switch kind {
            case Self.RES:
                let o = (try? JSONSerialization.jsonObject(with: p)) as? [String: Any] ?? [:]
                var h: [String: String] = [:]
                for kv in o["headers"] as? [[String]] ?? [] where kv.count == 2 { h[kv[0]] = kv[1] }
                if let n = o["length"] as? Int { h["Content-Length"] = String(n) }  // RES 带 length：下载进度有总数
                s.head(o["status"] as? Int ?? 502, h)
            case Self.DATA:
                s.data(p)
                let n = (unacked[sid] ?? 0) + p.count
                if n >= Self.ackEvery { var be = UInt32(n).bigEndian; send(Self.frame(sid, Self.ACK, Data(bytes: &be, count: 4))); unacked[sid] = 0 } else { unacked[sid] = n }
            case Self.FIN: sinks[sid] = nil; unacked[sid] = nil; s.end()
            case Self.RESET: sinks[sid] = nil; s.error(((try? JSONSerialization.jsonObject(with: p)) as? [String: Any])?["code"] as? String ?? "reset")
            default: break
            }
        }
    }

    /// 在途的流条数（第二条连接据此判空闲）
    var active: Int { q.sync { sinks.count } }

    func fail() { q.async { [self] in let all = sinks; sinks = [:]; all.values.forEach { $0.error("disconnected") } } }

    /// 开一条流；返回取消函数
    func open(_ req: URLRequest, body: Data?, sink: Sink) -> () -> Void {
        let handle = openHandle(req, body: body, ws: false, protocols: [], sink: sink)
        return { handle.cancel() }
    }

    /// 一条已经打开的流（WS 隧道需要持续发 BODY / END）：取消 / 发消息 / 关闭
    final class Handle: @unchecked Sendable {
        private let sid: UInt32
        private let send: (Data) -> Void
        private let remove: (UInt32, Bool) -> Void
        private let lock = NSLock()
        private var closed = false
        init(sid: UInt32, send: @escaping (Data) -> Void, remove: @escaping (UInt32, Bool) -> Void) {
            self.sid = sid; self.send = send; self.remove = remove
        }
        func sendBody(_ data: Data) {
            lock.lock(); let c = closed; lock.unlock()
            guard !c else { return }
            send(Tunnel.frame(sid, Tunnel.BODY, data))
        }
        /// 客户端主动关闭：发 END（WS 流关闭对端）
        func close() {
            lock.lock(); if closed { lock.unlock(); return }; closed = true; lock.unlock()
            send(Tunnel.frame(sid, Tunnel.END))
            remove(sid, false)
        }
        /// 取消 / 丢弃：发 RESET 并移除 sink
        func cancel() {
            lock.lock(); if closed { lock.unlock(); return }; closed = true; lock.unlock()
            remove(sid, true)
        }
    }

    /// 开一条流（HTTP 或 WS）。ws=true 时 head 带 ws/protocols，不发送请求体 / END（由调用方持续发 BODY）。
    func openHandle(_ req: URLRequest, body: Data?, ws: Bool = false, protocols: [String] = [], sink: Sink) -> Handle {
        var sid: UInt32 = 0
        q.sync { sid = next; next += 2; sinks[sid] = sink }
        let u = req.url!
        let path = u.path + (u.query.map { "?\($0)" } ?? "")
        var hdrs = (req.allHTTPHeaderFields ?? [:]).filter { $0.key.caseInsensitiveCompare(BulkRoute.header) != .orderedSame }.map { [$0.key, $0.value] }  // X-Pam-Bulk 是端内选路的标记，不发给 Core
        if body != nil, req.value(forHTTPHeaderField: "Content-Type") == nil { hdrs.append(["Content-Type", "application/octet-stream"]) }
        var headObj: [String: Any] = ["method": req.httpMethod ?? "GET", "path": path, "headers": hdrs, "body": body != nil, "flow": true]
        if ws {
            headObj["ws"] = true
            if !protocols.isEmpty { headObj["protocols"] = Array(protocols.prefix(4)) }
        }
        let head = try! JSONSerialization.data(withJSONObject: headObj)
        send(Self.frame(sid, Self.REQ, head))
        if let body, !ws {
            var i = 0
            while i < body.count { let e = min(i + NoiseXX.chunk - 5, body.count); send(Self.frame(sid, Self.BODY, body.subdata(in: i..<e))); i = e }
            send(Self.frame(sid, Self.END))
        }
        return Handle(sid: sid, send: { [weak self] frame in self?.send(frame) }, remove: { [weak self] id, reset in
            guard let self else { return }
            self.q.async {
                if self.sinks.removeValue(forKey: id) != nil, reset { self.send(Tunnel.frame(id, Tunnel.RESET)) }
                self.unacked[id] = nil
            }
        })
    }
}

/// URLSession 上的拦截：有隧道且地址是这台 Core 就走 Noise，否则照常
final class TunnelURLProtocol: URLProtocol, @unchecked Sendable {
    private var cancel: (() -> Void)?

    override class func canInit(with request: URLRequest) -> Bool {
        guard let u = request.url, let t = Tunnel.current else { return false }
        if let mode = request.value(forHTTPHeaderField: BulkRoute.header) {
            if mode == BulkRoute.headerConn { return u.path.hasPrefix("/v1/") }  // 第二条加密连接（BulkConn）：不看主机，取不到时 startLoading 里退回聊天隧道
            return false  // X-Pam-Bulk: 1：直连，放行
        }
        return t.covers(u) && URLProtocol.property(forKey: "pam.tunnel", in: request) == nil
    }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let chat = Tunnel.current else { client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost)); return }
        var read = request.httpBody
        if read == nil, let s = request.httpBodyStream {  // URLSession 会把 httpBody 变成流
            s.open(); var d = Data(); var buf = [UInt8](repeating: 0, count: 65536)
            while s.hasBytesAvailable { let n = s.read(&buf, maxLength: buf.count); if n <= 0 { break }; d.append(buf, count: n) }
            s.close(); read = d
        }
        let body = read
        let url = request.url!
        let wantsConn = request.value(forHTTPHeaderField: BulkRoute.header) == BulkRoute.headerConn
        let go: (Tunnel, Bool) -> Void = { [weak self] t, bulk in
            guard let self else { return }
            self.cancel = t.open(self.request, body: body, sink: .init(
                head: { [weak self] status, h in
                    guard let self, let r = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: h) else { return }
                    self.client?.urlProtocol(self, didReceive: r, cacheStoragePolicy: .notAllowed)
                },
                data: { [weak self] d in guard let self else { return }; self.client?.urlProtocol(self, didLoad: d) },
                end: { [weak self] in guard let self else { return }; if bulk { BulkConn.shared.touchNow(t) }; self.client?.urlProtocolDidFinishLoading(self) },
                error: { [weak self] _ in guard let self else { return }; if bulk { BulkConn.shared.touchNow(t) }; self.client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost)) }))
        }
        if wantsConn {
            Task { [weak self] in
                guard self != nil else { return }
                if let b = await BulkConn.shared.tunnel() { BulkConn.shared.touchNow(b); go(b, true) } else { go(chat, false) }  // 开不了（旧 Core、断网）：退回聊天隧道
            }
        } else { go(chat, false) }
    }

    override func stopLoading() { cancel?(); cancel = nil }
}

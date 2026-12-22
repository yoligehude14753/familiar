// sslip.io 地址（如 familiar.203-0-113-7.sslip.io）本地直接解析出 IP，不查 sslip.io 的海外 DNS；对应 Android 的 net/SslipDns.kt。
// 本机代理（Clash 等）的 fake-IP 模式会把 *.sslip.io 解析到 198.18.x 假地址，反向隧道入口（docs/network-policy.md §1「反向隧道入口」）就连不上。
// URLSession 没有自定义 DNS 的钩子，而中转机 Caddy 又要求 ClientHello 带 SNI（11-06 实测不带 SNI 直接 alert internal error），所以不能简单把 URL 换成 IP。
// 做法：App 内起一个只听 127.0.0.1 的 HTTP CONNECT 代理（SslipProxy），发往 sslip 主机的请求走一条配了这个代理的 URLSession：
//   URLSession 发 `CONNECT familiar.1-2-3-4.sslip.io:8443`，代理从主机名里抠出 IP 建 TCP，之后 TLS 仍由 URLSession 按原主机名做（SNI、证书校验、Host 头全是原主机名）。
//   出站 TCP 先钉物理网卡绕开 utun（Clash TUN 会把直连 IP 的 TLS 掐断，11-06 实测），都不通再按系统默认路由试一次。
// 接入：HTTP 用 SslipURLProtocol（PamMacApp 注册到 URLSession.shared，和 TunnelURLProtocol 并列，Noise 隧道优先）；WebSocket 用 SslipHost.webSocketTask。
// 单测：macos/scripts/test_sslip_host.sh（主机名→IP 的规则 + CONNECT 请求行解析），Tests/PamMacTests/SslipHostTests.swift。
import Foundation
import Network

enum SslipHost {
    /// `<a>-<b>-<c>-<d>.sslip.io`（前面可带任意子域）→ "a.b.c.d"；不是这种形状、或某段 > 255 返回 nil，交给系统 DNS
    static func ip(_ host: String) -> String? {
        let h = host.lowercased()
        guard h.hasSuffix(".sslip.io") else { return nil }
        let label = h.dropLast(".sslip.io".count).split(separator: ".", omittingEmptySubsequences: false).last ?? ""
        let parts = label.split(separator: "-", omittingEmptySubsequences: false)
        guard parts.count == 4 else { return nil }
        var out: [String] = []
        for p in parts {
            guard !p.isEmpty, p.count <= 3, p.allSatisfy(\.isNumber), let n = Int(p), n <= 255 else { return nil }
            out.append(String(n))
        }
        return out.joined(separator: ".")
    }

    static func isSslip(_ url: URL) -> Bool { url.host.flatMap(ip) != nil }

    static let session = makeSession(proxyPort: SslipProxy.shared.port)

    static func makeSession(proxyPort: UInt16?) -> URLSession {
        let c = URLSessionConfiguration.default
        if let port = proxyPort {
            c.connectionProxyDictionary = [
                kCFNetworkProxiesHTTPSEnable as String: 1, kCFNetworkProxiesHTTPSProxy as String: "127.0.0.1", kCFNetworkProxiesHTTPSPort as String: Int(port),
                kCFNetworkProxiesHTTPEnable as String: 1, kCFNetworkProxiesHTTPProxy as String: "127.0.0.1", kCFNetworkProxiesHTTPPort as String: Int(port),
            ]
        }
        return URLSession(configuration: c, delegate: SslipURLProtocol.relay, delegateQueue: nil)
    }

    /// WebSocket：sslip 主机走代理 session，其他照常 URLSession.shared
    static func webSocketTask(_ url: URL) -> URLSessionWebSocketTask {
        (isSslip(url) ? session : .shared).webSocketTask(with: url)
    }

    /// 带自定义头的握手（本机核的 `X-Pam-Local`，见 LocalAuth.swift）：URLSession 只认 URLRequest 形态的
    /// webSocketTask(with:)，所以本机核那条连接走这个重载；*.sslip.io 照旧走本地解析会话。
    static func webSocketTask(_ req: URLRequest, base: String) -> URLSessionWebSocketTask {
        let url = req.url ?? URL(string: base)
        let viaProxy = url.map(isSslip) ?? false
        return (viaProxy ? session : .shared).webSocketTask(with: req)
    }

    /// 解析 CONNECT 请求行：`CONNECT host:port HTTP/1.1` → (host, port)；不是 CONNECT 返回 nil
    static func parseConnect(_ line: String) -> (host: String, port: UInt16)? {
        let f = line.split(separator: " ")
        guard f.count >= 2, f[0] == "CONNECT" else { return nil }
        let target = f[1]
        guard let i = target.lastIndex(of: ":"), let port = UInt16(target[target.index(after: i)...]) else { return (String(target), 443) }
        let host = String(target[..<i])
        return host.isEmpty ? nil : (host, port)
    }
}

/// 只听 127.0.0.1 的 HTTP CONNECT 代理：只接 sslip 主机，用主机名里的 IP 建 TCP；只转发字节，不看内容
final class SslipProxy: @unchecked Sendable {
    static let shared = SslipProxy()
    private(set) var port: UInt16?
    private var listener: NWListener?
    private let q = DispatchQueue(label: "pam.sslip-proxy")
    private let monitor = NWPathMonitor()
    private var interfaces: [NWInterface] = []  // 当前默认路径上的网卡（含 utun），dial 时挑物理网卡

    private init() {
        let p = NWParameters.tcp
        p.requiredLocalEndpoint = NWEndpoint.hostPort(host: "127.0.0.1", port: .any)
        guard let l = try? NWListener(using: p) else { return }
        let ready = DispatchSemaphore(value: 0)
        l.stateUpdateHandler = { [weak self] s in
            switch s {
            case .ready: self?.port = l.port?.rawValue; ready.signal()
            case .failed(let e): NSLog("sslip 代理监听失败：\(e)"); ready.signal()
            case .cancelled: ready.signal()
            default: break
            }
        }
        l.newConnectionHandler = { [weak self] c in self?.accept(c) }
        monitor.pathUpdateHandler = { [weak self] path in self?.interfaces = path.availableInterfaces }
        monitor.start(queue: q)
        l.start(queue: q)
        listener = l
        _ = ready.wait(timeout: .now() + 2)
    }

    private func accept(_ c: NWConnection) {
        c.start(queue: q)
        readHead(c, Data())
    }

    private func readHead(_ c: NWConnection, _ buf: Data) {
        c.receive(minimumIncompleteLength: 1, maximumLength: 8192) { [weak self] d, _, eof, err in
            guard let self else { return }
            var buf = buf
            if let d { buf.append(d) }
            if let r = buf.range(of: Data("\r\n\r\n".utf8)) {
                let head = String(decoding: buf[..<r.lowerBound], as: UTF8.self)
                let rest = buf[r.upperBound...]
                // 只代理 sslip 主机（其他主机 403）：别让本机其他进程把它当通用代理用
                guard let t = SslipHost.parseConnect(String(head.split(separator: "\r\n").first ?? "")), let ip = SslipHost.ip(t.host) else {
                    c.send(content: Data("HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n".utf8), completion: .contentProcessed { _ in c.cancel() })
                    return
                }
                self.dial(c, host: ip, port: t.port, firstBytes: Data(rest), routes: self.routes())
            } else if eof || err != nil || buf.count >= 8192 {
                c.cancel()
            } else {
                self.readHead(c, buf)
            }
        }
    }

    /// 出站顺序：先逐个钉物理网卡（Wi-Fi / 有线 / 蜂窝；Clash TUN 之类的 utun 是 .other，被钉住的连接不经它），最后 nil = 系统默认路由。
    /// 11-06 实测：prohibitedInterfaceTypes=[.other] 在 Clash TUN 下直接「Network is down」，requiredInterface=en0 才能绕开；没开 TUN 时钉物理网卡等于直连
    func routes() -> [NWInterface?] {
        var seen = Set<String>(), out: [NWInterface?] = []
        for i in interfaces where [.wifi, .wiredEthernet, .cellular].contains(i.type) && seen.insert(i.name).inserted { out.append(i) }
        out.append(nil)
        return out
    }

    private func dial(_ c: NWConnection, host: String, port: UInt16, firstBytes: Data, routes: [NWInterface?]) {
        guard let p = NWEndpoint.Port(rawValue: port), let route = routes.first else { c.cancel(); return }
        let params = NWParameters.tcp
        params.requiredInterface = route
        let out = NWConnection(host: NWEndpoint.Host(host), port: p, using: params)
        var settled = false
        let timeout = DispatchWorkItem { [weak self] in
            guard let self, !settled else { return }
            settled = true
            out.cancel()
            self.dial(c, host: host, port: port, firstBytes: firstBytes, routes: Array(routes.dropFirst()))
        }
        c.stateUpdateHandler = { s in
            switch s {
            case .failed, .cancelled:
                settled = true
                timeout.cancel()
                out.cancel()
            default: break
            }
        }
        out.stateUpdateHandler = { [weak self] s in
            guard let self, !settled else { return }
            switch s {
            case .ready:
                settled = true
                timeout.cancel()
                c.stateUpdateHandler = { s in
                    switch s { case .failed, .cancelled: out.cancel(); default: break }
                }
                out.stateUpdateHandler = { if case .failed = $0 { c.cancel() } }
                c.send(content: Data("HTTP/1.1 200 Connection Established\r\n\r\n".utf8), completion: .contentProcessed { e in
                    if e != nil { out.cancel(); return }
                    if !firstBytes.isEmpty { out.send(content: firstBytes, completion: .contentProcessed { _ in }) }
                    Self.pump(c, out); Self.pump(out, c)
                })
            case .failed, .waiting:
                settled = true
                timeout.cancel()
                out.cancel()
                let rest = Array(routes.dropFirst())
                if rest.isEmpty { c.send(content: Data("HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n".utf8), completion: .contentProcessed { _ in c.cancel() }) }
                else { self.dial(c, host: host, port: port, firstBytes: firstBytes, routes: rest) }
            default: break
            }
        }
        out.start(queue: q)
        q.asyncAfter(deadline: .now() + 3, execute: timeout)
    }

    private static func pump(_ from: NWConnection, _ to: NWConnection) {
        from.receive(minimumIncompleteLength: 1, maximumLength: 65536) { d, _, eof, err in
            let end = eof || err != nil
            if let d, !d.isEmpty {
                to.send(content: d, completion: .contentProcessed { e in
                    if e != nil || end { from.cancel(); to.cancel() } else { pump(from, to) }
                })
            } else if end {
                from.cancel(); to.cancel()
            } else {
                pump(from, to)
            }
        }
    }
}

/// URLSession.shared 上的拦截：发往 sslip 主机的 HTTPS 请求改经 SslipHost.session 发出，响应原样流回
final class SslipURLProtocol: URLProtocol, @unchecked Sendable {
    private static let mark = "pam.sslip"
    static let relay = Relay()
    private var inner: URLSessionDataTask?

    override class func canInit(with request: URLRequest) -> Bool {
        guard let u = request.url, u.scheme == "https", SslipHost.isSslip(u) else { return false }
        return URLProtocol.property(forKey: mark, in: request) == nil
    }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let m = (request as NSURLRequest).mutableCopy() as! NSMutableURLRequest
        URLProtocol.setProperty(true, forKey: Self.mark, in: m)
        if m.httpBody == nil, let s = m.httpBodyStream {  // URLSession 会把 httpBody 变成流（同 TunnelURLProtocol）
            s.open(); var d = Data(); var buf = [UInt8](repeating: 0, count: 65536)
            while s.hasBytesAvailable { let n = s.read(&buf, maxLength: buf.count); if n <= 0 { break }; d.append(buf, count: n) }
            s.close(); m.httpBody = d; m.httpBodyStream = nil
        }
        let t = SslipHost.session.dataTask(with: m as URLRequest)
        Self.relay.attach(t, self)
        inner = t
        t.resume()
    }

    override func stopLoading() { inner?.cancel(); inner = nil }

    fileprivate func head(_ r: URLResponse) { client?.urlProtocol(self, didReceive: r, cacheStoragePolicy: .notAllowed) }
    fileprivate func body(_ d: Data) { client?.urlProtocol(self, didLoad: d) }
    fileprivate func done(_ e: Error?) {
        if let e { client?.urlProtocol(self, didFailWithError: e) } else { client?.urlProtocolDidFinishLoading(self) }
    }

    /// 代理 session 的 delegate：把 data task 的响应转给对应的 URLProtocol 实例（WebSocket task 不经这里）
    final class Relay: NSObject, URLSessionDataDelegate, @unchecked Sendable {
        private let lock = NSLock()
        private var handlers: [Int: SslipURLProtocol] = [:]
        fileprivate func attach(_ t: URLSessionTask, _ p: SslipURLProtocol) { lock.lock(); handlers[t.taskIdentifier] = p; lock.unlock() }
        private func handler(_ t: URLSessionTask, remove: Bool = false) -> SslipURLProtocol? {
            lock.lock(); defer { lock.unlock() }
            return remove ? handlers.removeValue(forKey: t.taskIdentifier) : handlers[t.taskIdentifier]
        }
        func urlSession(_ s: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse, completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
            handler(dataTask)?.head(response); completionHandler(.allow)
        }
        func urlSession(_ s: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) { handler(dataTask)?.body(data) }
        func urlSession(_ s: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) { handler(task, remove: true)?.done(error) }
    }
}

// Tailnet（100.64.0.0/10）明文 HTTP 的专用 URLProtocol，主要给原生 /v1/health 选路探测用：
// macOS ATS 的 NSAllowsLocalNetworking 不放行 CGNAT 100.64/10（实测 http://100.x:18820/v1/health 被 -1022 立刻打回，
// 192.168.x 才放行）；系统代理（Clash 等）的例外列表通常也没有 100.64/10，URLSession 会把 tailnet 请求送进本地代理。
// 结果是原生每 5 分钟一次的 recheck 把 tailnet 入口记成 health 失败（RouteStats 失败率累积），连着 tailnet 时
// shouldSwitch 判定它比 Cloudflare 差而断开（close_code=1001）切回 Cloudflare；下一次重连赛跑时 tailnet 的
// Noise WS 又因直达快而先 hello_ok，于是来回切。这里对 tailnet 字面 IP 的明文 HTTP 直接用 Network.framework
// 发 HTTP/1.1（不进 ATS、不走系统代理），返回正常 HTTPURLResponse；其余入口和 Noise 隧道逻辑不变。
// 单测：macos/scripts/test_tailnet_probe.sh
import Foundation
import Network

enum TailnetProbe {
    struct Response: Equatable {
        let status: Int
        let headers: [String: String]
        let body: Data
    }

    static let mark = "pam.tailnet-http"

    /// tailscale IPv4 字面量：100.64.0.0/10（CGNAT）
    static func isTailnetHost(_ host: String) -> Bool {
        let h = host.trimmingCharacters(in: CharacterSet(charactersIn: "[]")).lowercased()
        let parts = h.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 4,
              parts.allSatisfy({ !$0.isEmpty && $0.count <= 3 && $0.allSatisfy(\.isNumber) && Int($0).map { $0 <= 255 } == true }),
              let a = Int(parts[0]), let b = Int(parts[1]) else { return false }
        return a == 100 && (64..<128).contains(b)
    }

    /// 只拦发往 tailnet 字面 IP 的明文 http（WebSocket 是 ws scheme，不会进来）
    static func canIntercept(_ request: URLRequest) -> Bool {
        guard let u = request.url, u.scheme?.lowercased() == "http",
              let host = u.host, isTailnetHost(host),
              URLProtocol.property(forKey: mark, in: request) == nil else { return false }
        return true
    }

    static func bodyData(_ request: URLRequest) -> Data? {
        if let b = request.httpBody { return b }
        guard let s = request.httpBodyStream else { return nil }
        s.open(); defer { s.close() }
        var d = Data(), buf = [UInt8](repeating: 0, count: 65536)
        while s.hasBytesAvailable {
            let n = s.read(&buf, maxLength: buf.count)
            if n <= 0 { break }
            d.append(buf, count: n)
        }
        return d
    }

    static func requestBytes(_ request: URLRequest, body: Data? = nil) -> Data {
        let u = request.url!
        let host = u.host!
        let port = u.port ?? 80
        let method = request.httpMethod?.uppercased() ?? "GET"
        let path = (u.path.isEmpty ? "/" : u.path) + (u.query.map { "?" + $0 } ?? "")
        var hostHeader = host
        if port != 80 { hostHeader += ":\(port)" }
        var lines = ["\(method) \(path) HTTP/1.1", "Host: \(hostHeader)", "Connection: close", "Accept-Encoding: identity"]
        for (k, v) in (request.allHTTPHeaderFields ?? [:]).sorted(by: { $0.key.lowercased() < $1.key.lowercased() }) {
            let lk = k.lowercased()
            if ["host", "connection", "content-length", "accept-encoding"].contains(lk) { continue }
            lines.append("\(k): \(v)")
        }
        if let body { lines.append("Content-Length: \(body.count)") }
        var out = Data((lines.joined(separator: "\r\n") + "\r\n\r\n").utf8)
        if let body, method != "HEAD" { out.append(body) }
        return out
    }

    /// 解析 HTTP/1.1 响应；头没收全 / 长度没到齐 / chunked 未结束返回 nil。
    /// complete = 对端已关连接（没有 Content-Length、也不是 chunked 时以连接关闭作为结束）
    static func parseResponse(_ data: Data, complete: Bool = false) -> Response? {
        let sep = Data("\r\n\r\n".utf8)
        guard let r = data.range(of: sep) else { return nil }
        let head = String(decoding: data[..<r.lowerBound], as: UTF8.self)
        let lines = head.components(separatedBy: "\r\n")
        guard let first = lines.first else { return nil }
        let sp = first.split(separator: " ", maxSplits: 2, omittingEmptySubsequences: true)
        guard sp.count >= 2, let status = Int(sp[1]) else { return nil }
        var headers: [String: String] = [:]
        for l in lines.dropFirst() {
            guard let i = l.firstIndex(of: ":") else { continue }
            let k = l[..<i].trimmingCharacters(in: .whitespaces).lowercased()
            let v = l[l.index(after: i)...].trimmingCharacters(in: .whitespaces)
            if !k.isEmpty { headers[k] = v }
        }
        let body = data[r.upperBound...]
        if headers["transfer-encoding"]?.lowercased().contains("chunked") == true {
            guard let (decoded, done) = dechunk(body), done || complete else { return nil }
            return Response(status: status, headers: headers, body: decoded)
        }
        if let n = headers["content-length"].flatMap({ Int($0.trimmingCharacters(in: .whitespaces)) }) {
            guard n >= 0, body.count >= n else { return nil }
            return Response(status: status, headers: headers, body: Data(body.prefix(n)))
        }
        guard complete else { return nil }
        return Response(status: status, headers: headers, body: Data(body))
    }

    /// chunked 解码；返回（已解出的数据, 是否遇到 0 块结束）。不完整返回 nil（保持缓冲等下一块）。
    static func dechunk(_ data: Data) -> (Data, Bool)? {
        var out = Data(), i = data.startIndex
        while true {
            guard let crlf = data.range(of: Data("\r\n".utf8), in: i..<data.endIndex) else { return nil }
            let line = String(decoding: data[i..<crlf.lowerBound], as: UTF8.self)
            let sizeText = line.split(separator: ";", maxSplits: 1).first.map(String.init)?.trimmingCharacters(in: .whitespaces) ?? ""
            guard let size = Int(sizeText, radix: 16), size >= 0 else { return nil }
            i = crlf.upperBound
            if size == 0 { return (out, true) }  // 0 块后的 trailer 不影响 body
            guard data.distance(from: i, to: data.endIndex) >= size else { return nil }
            let end = data.index(i, offsetBy: size)
            out.append(data[i..<end])
            guard data.distance(from: end, to: data.endIndex) >= 2, data[end] == 0x0D, data[data.index(after: end)] == 0x0A else { return nil }
            i = data.index(end, offsetBy: 2)
        }
    }
}

final class TailnetHTTPProtocol: URLProtocol, @unchecked Sendable {
    private let q = DispatchQueue(label: "pam.tailnet-http")
    private var conn: NWConnection?
    private var timeoutItem: DispatchWorkItem?
    private var stopped = false

    override class func canInit(with request: URLRequest) -> Bool { TailnetProbe.canIntercept(request) }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let host = url.host else { fail(URLError(.badURL)); return }
        let portNumber = url.port ?? 80
        guard (1...65535).contains(portNumber), let port = NWEndpoint.Port(rawValue: UInt16(portNumber)) else { fail(URLError(.badURL)); return }
        let timeout = request.timeoutInterval > 0 ? request.timeoutInterval : 3
        let raw = TailnetProbe.requestBytes(request, body: TailnetProbe.bodyData(request))
        let c = NWConnection(host: NWEndpoint.Host(host), port: port, using: .tcp)
        q.async { [self] in
            conn = c
            let item = DispatchWorkItem { [weak self] in self?.fail(URLError(.timedOut)) }
            timeoutItem = item
            q.asyncAfter(deadline: .now() + timeout, execute: item)
            c.stateUpdateHandler = { [weak self] state in
                guard let self else { return }
                switch state {
                case .ready:
                    c.send(content: raw, completion: .contentProcessed { [weak self] err in
                        if let err { self?.fail(URLError(.cannotConnectToHost, userInfo: [NSUnderlyingErrorKey: err])) }
                        else { self?.receive(c, Data()) }
                    })
                case .failed(let err):
                    self.fail(URLError(.cannotConnectToHost, userInfo: [NSUnderlyingErrorKey: err]))
                case .waiting(let err):
                    // 没有路由 / tailnet 断开：NWConnection 会停在 waiting 等网络恢复；健康探测不能挂着，按连不上失败
                    self.fail(URLError(.notConnectedToInternet, userInfo: [NSUnderlyingErrorKey: err]))
                default: break
                }
            }
            c.start(queue: q)
        }
    }

    private func receive(_ c: NWConnection, _ buf: Data) {
        c.receive(minimumIncompleteLength: 1, maximumLength: 64 * 1024) { [weak self] data, _, complete, err in
            guard let self else { return }
            var next = buf
            if let data, !data.isEmpty { next.append(data) }
            if let r = TailnetProbe.parseResponse(next, complete: complete) {
                self.deliver(r)
            } else if let err {
                self.fail(URLError(.networkConnectionLost, userInfo: [NSUnderlyingErrorKey: err]))
            } else if complete {
                self.fail(URLError(.cannotParseResponse))
            } else {
                self.receive(c, next)
            }
        }
    }

    private func deliver(_ r: TailnetProbe.Response) {
        q.async { [self] in
            guard !stopped, let url = request.url,
                  let resp = HTTPURLResponse(url: url, statusCode: r.status, httpVersion: "HTTP/1.1", headerFields: r.headers) else { return }
            stopped = true
            timeoutItem?.cancel(); timeoutItem = nil
            conn?.cancel(); conn = nil
            client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
            if !r.body.isEmpty { client?.urlProtocol(self, didLoad: r.body) }
            client?.urlProtocolDidFinishLoading(self)
        }
    }

    private func fail(_ error: Error) {
        q.async { [self] in
            guard !stopped else { return }
            stopped = true
            timeoutItem?.cancel(); timeoutItem = nil
            conn?.cancel(); conn = nil
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {
        q.async { [self] in
            stopped = true
            timeoutItem?.cancel(); timeoutItem = nil
            conn?.cancel(); conn = nil
        }
    }
}

// 一次性 claim 首次登录（proto/CONTRACT.md「登录」→「一次性 owner claim」）：只走中继的新机器手里还没有令牌，
// 经 <relayURL>/h/<hostId>/v1/noise 做 Noise 握手、钉 relay /wait 给的 core_pub，msg3 的 hello 不带 access_token、改带 claim。
// 成功：hello_ok 多一个 auth（同 login 响应），解析成 AuthResult；失败：Core 的 error{code} / 闭码各自翻成精确分支（见 ClaimLoginError），
// 终态码（白名单见 ClaimLoginError.terminalCodes：unauthorized / node_taken / device_removed / client_too_old / wrong_core）不折叠成 badResponse，
// 调用方据此立即中止而不是换地址重试；白名单之外的码（too_many / bad_request / 未来新码）只算「这条入口这次不可用」。
// 「继续试下一条」由调用方决定，规则在 FirstOpen.retryableHandshake：refused（非终态）与 network 顺延下一条再试一次
// （Core 只在成功时消费 pairing_token，这两种失败令牌肯定还在）；timeout（可能已经消费）与 badResponse（帧不对）不重试，终态码也不重试。总超时 20 秒。
// 加入链接（「扫码加入」）走同一段握手：直连 <地址>/v1/noise，hello 改带 pairing_token（join）。
import CryptoKit
import Foundation

enum ClaimLoginError: Error {
    case unauthorized          // claim / 配对令牌错、过期、已用过（Core 回 unauthorized / 4401 关闭）
    case nodeTaken             // hello 回 node_taken（409 同一码）：这个 node_id 在目标 Core 上还有有效令牌，码没被消费
    case deviceRemoved         // hello 回 device_removed：这台设备已在设备页被移除
    case clientTooOld          // hello 回 client_too_old（闭码 4426）：App 版本太旧，连不上这台 Core
    case wrongCore             // hello 回 wrong_core（闭码 4412）：这台设备加入的不是这台 Familiar
    case refused(String)       // hello 回了白名单之外的码（too_many / bad_request / 未来新码 / 代理层塞的码）：原码照抄，不折叠成 badResponse
    case badResponse           // 帧不对、缺 auth、core_pub 无效
    case network(Error)        // 连不上、中途断开；公钥对不上是 network(NoiseError.pinMismatch)
    case timeout               // 20 秒内没拿到 hello_ok
}

extension ClaimLoginError {
    /// 唯一的终态白名单（proto/CONTRACT.md「登录」「扫码加入」那 5 个，全端同一份）：Core 已经给这次加入定了性，
    /// 换下一条地址重试只会得到同样的答复，一律立刻中止当前加入（P0-2、F4）。
    /// 白名单之外（refused 的 too_many / bad_request / 新码）只说明「这条入口这次不可用」：不是终态，名册里还有别的地址可以顺延。
    /// 以前 .refused 也算终态，Core 在 hello 阶段回 too_many 时整份名册直接被判死；现在由 FirstOpenView.join 按 FirstOpen.retryableHandshake
    /// 顺延下一条再试一次（network、非终态 refused），timeout / badResponse 不重试。
    static let terminalCodes: [String] = ["unauthorized", "node_taken", "device_removed", "client_too_old", "wrong_core"]
    var isTerminal: Bool { ClaimLoginError.terminalCodes.contains(code) }

    /// 给文案层 / 日志的稳定码（Core 原样下发的 code，或本端按闭码还原出来的），UI 按它给可操作提示
    var code: String {
        switch self {
        case .unauthorized: return "unauthorized"
        case .nodeTaken: return "node_taken"
        case .deviceRemoved: return "device_removed"
        case .clientTooOld: return "client_too_old"
        case .wrongCore: return "wrong_core"
        case .refused(let c): return c.isEmpty ? "refused" : c
        case .badResponse: return "bad_response"
        case .network: return "network"
        case .timeout: return "timeout"
        }
    }

    /// hello 阶段的 error 帧 → 精确错误：已知终态码各自一个分支，未知码用 refused 原样带着，绝不折叠成 badResponse
    static func hello(code: String) -> ClaimLoginError {
        switch code {
        case "unauthorized": return .unauthorized
        case "node_taken": return .nodeTaken
        case "device_removed": return .deviceRemoved
        case "client_too_old": return .clientTooOld
        case "wrong_core": return .wrongCore
        default: return .refused(code)
        }
    }

    /// 闭码 → 精确错误：Core 发完 error 帧就关连接，帧没送到时至少按闭码还原终态码（4426 → client_too_old、4412 → wrong_core、4401 → unauthorized）
    static func closeCode(_ raw: Int) -> ClaimLoginError? {
        switch raw {
        case 4401: return .unauthorized
        case 4412: return .wrongCore
        case 4426: return .clientTooOld
        default: return nil
        }
    }
}

/// 一条 WebSocket 的最小收发面：真连接用 URLSessionWebSocketTask，测试换成假 Core
protocol ClaimTransport: AnyObject {
    func send(_ d: Data) async throws
    func receive() async throws -> Data
    func close()
}

/// 真连接：只收二进制消息；error 帧先到（精确码由 run() 抛出），帧没送到就看闭码
final class WebSocketClaimTransport: ClaimTransport {
    private let task: URLSessionWebSocketTask
    convenience init(url: URL) { self.init(task: SslipHost.webSocketTask(url)) }
    init(task: URLSessionWebSocketTask) { self.task = task; task.resume() }
    func send(_ d: Data) async throws { try await task.send(.data(d)) }
    func receive() async throws -> Data {
        do {
            guard case .data(let d) = try await task.receive() else { throw ClaimLoginError.badResponse }
            return d
        } catch let e as ClaimLoginError { throw e } catch {
            // 先处理数据帧再处理关闭：真的 error 帧已在 run() 里抛出终态码，走到这一步说明帧没送到，只能按闭码还原
            if let code = ClaimLoginError.closeCode(task.closeCode.rawValue) { throw code }
            throw ClaimLoginError.network(error)
        }
    }
    func close() { task.cancel(with: .normalClosure, reason: nil) }
}

enum ClaimLogin {
    static let totalTimeout: TimeInterval = 20
    /// 加入链接单条地址：经中继实测握手 7 秒、hello_ok 再 11 秒（网络到 Cloudflare 慢时），20 秒不够
    static let joinTimeout: TimeInterval = 30

    static func login(hostId: String, corePub: String, relayURL: String, claim: String, nodeId: String, displayName: String) async throws -> AuthResult {
        guard let url = noiseURL(relayURL: relayURL, hostId: hostId) else { throw ClaimLoginError.badResponse }
        return try await login(corePub: corePub, claim: claim, nodeId: nodeId, displayName: displayName,
                               transport: WebSocketClaimTransport(url: url), timeout: totalTimeout)
    }

    /// <relayURL>/h/<hostId>/v1/noise，http(s) 换成 ws(s)
    static func noiseURL(relayURL: String, hostId: String) -> URL? {
        var s = relayURL.trimmingCharacters(in: .whitespaces)
        while s.hasSuffix("/") { s.removeLast() }
        if s.hasPrefix("https://") { s = "wss://" + s.dropFirst(8) } else if s.hasPrefix("http://") { s = "ws://" + s.dropFirst(7) }
        guard s.hasPrefix("ws://") || s.hasPrefix("wss://"), !hostId.isEmpty else { return nil }
        return URL(string: s + "/h/" + hostId + "/v1/noise")
    }

    /// msg3 的 hello：带 claim，不带 access_token，last_seq 固定 0
    static func hello(claim: String, nodeId: String, displayName: String) -> [String: Any] {
        ["type": "hello", "claim": claim, "node_id": nodeId, "platform": "macos",
         "display_name": displayName, "device_family": "computer", "last_seq": 0, "connection_role": "control"]
    }

    /// 加入链接（familiar://join，FirstOpen.parseJoin）：直连 <base>/v1/noise，hello 带 pairing_token。返回 hello_ok.auth 原文（FirstOpen.joinSession 拼名册）。
    /// 令牌错 / 过期 / 用过 → .unauthorized；单条地址最多等 joinTimeout
    static func join(base: String, corePub: String, token: String, nodeId: String, displayName: String) async throws -> [String: Any] {
        guard let url = noiseURL(base: base) else { throw ClaimLoginError.badResponse }
        return try await login(corePub: corePub, hello: joinHello(token: token, nodeId: nodeId, displayName: displayName),
                               transport: WebSocketClaimTransport(url: url), timeout: joinTimeout).raw
    }

    /// <base>/v1/noise，http(s) 换成 ws(s)
    static func noiseURL(base: String) -> URL? {
        var s = base.trimmingCharacters(in: .whitespaces)
        while s.hasSuffix("/") { s.removeLast() }
        if s.hasPrefix("https://") { s = "wss://" + s.dropFirst(8) } else if s.hasPrefix("http://") { s = "ws://" + s.dropFirst(7) }
        guard s.hasPrefix("ws://") || s.hasPrefix("wss://") else { return nil }
        return URL(string: s + "/v1/noise")
    }

    static func joinHello(token: String, nodeId: String, displayName: String) -> [String: Any] {
        ["type": "hello", "pairing_token": token, "node_id": nodeId, "platform": "macos",
         "display_name": displayName, "device_family": "computer", "last_seq": 0, "connection_role": "control"]
    }

    /// 可注入连接和超时（测试用）；超时到了关掉连接，让卡住的 receive 退出
    static func login(corePub: String, claim: String, nodeId: String, displayName: String,
                      transport: ClaimTransport, timeout: TimeInterval) async throws -> AuthResult {
        try await login(corePub: corePub, hello: hello(claim: claim, nodeId: nodeId, displayName: displayName), transport: transport, timeout: timeout).auth
    }

    static func login(corePub: String, hello: [String: Any], transport: ClaimTransport, timeout: TimeInterval) async throws -> (auth: AuthResult, raw: [String: Any]) {
        let frame = try await handshake(corePub: corePub, hello: hello, transport: transport, timeout: timeout)
        guard let auth = frame["auth"] as? [String: Any], let r = try? CoreHTTP.parseAuth(auth) else { throw ClaimLoginError.badResponse }
        return (r, auth)
    }

    /// 本机试连用已有访问令牌，hello_ok 不带 auth。只验证应答，不接管主连接或写入事件游标。
    static func handshake(corePub: String, hello: [String: Any], transport: ClaimTransport, timeout: TimeInterval) async throws -> [String: Any] {
        guard let pin = NoiseXX.pin(fromB64url: corePub) else { transport.close(); throw ClaimLoginError.badResponse }
        defer { transport.close() }
        return try await withThrowingTaskGroup(of: [String: Any].self) { g in
            g.addTask { try await run(pin: pin, hello: hello, transport) }
            g.addTask {
                try await Task.sleep(nanoseconds: UInt64(timeout * 1_000_000_000))
                throw ClaimLoginError.timeout
            }
            do {
                let r = try await g.next()!
                g.cancelAll()
                return r
            } catch {
                g.cancelAll(); transport.close()
                throw error
            }
        }
    }

    /// msg1 → 读 msg2、钉公钥（对不上不发 msg3，claim 不出去）→ msg3 带 hello → 解密等 hello_ok / error
    private static func run(pin: Data, hello: [String: Any], _ t: ClaimTransport) async throws -> [String: Any] {
        let hs = NoiseXX.Handshake(initiator: true, s: Curve25519.KeyAgreement.PrivateKey())
        let rx: NoiseXX.CipherState
        do {
            try await t.send(try hs.write())
            _ = try hs.read(try await t.receive())
            guard hs.rs == pin else { throw ClaimLoginError.network(NoiseError.pinMismatch) }
            try await t.send(try hs.write(try JSONSerialization.data(withJSONObject: hello)))
            rx = hs.split().1
        } catch let e as ClaimLoginError { throw e } catch let e as NoiseError { throw ClaimLoginError.network(e) } catch {
            throw ClaimLoginError.network(error)
        }
        var buf = Data()
        while true {
            let ct = try await t.receive()
            guard let pt = try? rx.decrypt(Data(), ct), let flag = pt.first else { throw ClaimLoginError.badResponse }
            if flag & 4 != 0 { continue }  // HTTP 流帧，登录阶段不该有，丢掉
            buf.append(pt.dropFirst())
            if buf.count > NoiseXX.maxFrame { throw ClaimLoginError.badResponse }
            guard flag & 1 == 1 else { continue }
            defer { buf = Data() }
            guard flag & 2 == 0, let f = try? JSONSerialization.jsonObject(with: buf) as? [String: Any] else { continue }
            switch f["type"] as? String {
            case "hello_ok":
                return f
            case "error":
                // 终态错误保真（P0-2）：把 Core 下发的码原样翻成精确分支，交给文案层给可操作提示；
                // 之前除 unauthorized 之外一律 badResponse，调用方分不清「令牌过期」和「这台设备标识已被占用」，只能盲目重试
                let e = f["error"] as? [String: Any] ?? f
                throw ClaimLoginError.hello(code: e["code"] as? String ?? "")
            default:
                continue  // hello_ok 之前的其他帧不管
            }
        }
    }
}

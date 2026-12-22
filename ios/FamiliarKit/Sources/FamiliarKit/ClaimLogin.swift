// 加入链接（familiar://join，proto/CONTRACT.md「扫码加入」）的登录：直连 <地址>/v1/noise 做 Noise 握手、钉链接里的 core_pub，
// msg3 的 hello 不带 access_token、改带 pairing_token；成功时 hello_ok.auth 就是同 login 的一对令牌。
// 从 macos/Sources/PamMac/ClaimLogin.swift 搬来，设备身份改成参数（iPhone 报 ios / phone）。
import CryptoKit
import Foundation

enum ClaimLoginError: Error, Equatable {
    case unauthorized          // 令牌错、过期、已用过（Core 回 unauthorized / 4401 关闭）
    case badResponse
    case network(String)       // 连不上、中途断开；公钥对不上是 network("pin")
    case timeout
}

/// 一条 WebSocket 的最小收发面：真连接用 URLSessionWebSocketTask，测试换成假 Core
protocol ClaimTransport: AnyObject {
    func send(_ d: Data) async throws
    func receive() async throws -> Data
    func close()
}

final class WebSocketClaimTransport: ClaimTransport {
    private let task: URLSessionWebSocketTask
    init(url: URL) { task = URLSession.shared.webSocketTask(with: url); task.resume() }
    func send(_ d: Data) async throws { try await task.send(.data(d)) }
    func receive() async throws -> Data {
        do {
            guard case .data(let d) = try await task.receive() else { throw ClaimLoginError.badResponse }
            return d
        } catch let e as ClaimLoginError { throw e } catch {
            if task.closeCode.rawValue == 4401 { throw ClaimLoginError.unauthorized }
            throw ClaimLoginError.network(error.localizedDescription)
        }
    }
    func close() { task.cancel(with: .normalClosure, reason: nil) }
}

enum ClaimLogin {
    /// 单条地址最多等多久：经中继握手 7 秒、hello_ok 再 11 秒的实测（网络到 Cloudflare 慢时）
    static let joinTimeout: TimeInterval = 30

    /// <base>/v1/noise，http(s) 换成 ws(s)
    static func noiseURL(base: String) -> URL? {
        var s = base.trimmingCharacters(in: .whitespaces)
        while s.hasSuffix("/") { s.removeLast() }
        if s.hasPrefix("https://") { s = "wss://" + s.dropFirst(8) } else if s.hasPrefix("http://") { s = "ws://" + s.dropFirst(7) }
        guard s.hasPrefix("ws://") || s.hasPrefix("wss://") else { return nil }
        return URL(string: s + "/v1/noise")
    }

    static func joinHello(token: String, device: DeviceIdentity) -> [String: Any] {
        ["type": "hello", "pairing_token": token, "node_id": device.nodeID, "platform": device.platform,
         "display_name": device.displayName, "device_family": device.family, "last_seq": 0, "connection_role": "control"]
    }

    /// 返回 hello_ok.auth 原文（FirstOpen.joinSession 拼名册）
    static func join(base: String, corePub: String, token: String, device: DeviceIdentity) async throws -> [String: Any] {
        guard let url = noiseURL(base: base) else { throw ClaimLoginError.badResponse }
        return try await login(corePub: corePub, hello: joinHello(token: token, device: device),
                               transport: WebSocketClaimTransport(url: url), timeout: joinTimeout).raw
    }

    /// 超时到了关掉连接，让卡住的 receive 退出
    static func login(corePub: String, hello: [String: Any], transport: ClaimTransport, timeout: TimeInterval) async throws -> (auth: AuthResult, raw: [String: Any]) {
        guard let pin = NoiseXX.pin(fromB64url: corePub) else { transport.close(); throw ClaimLoginError.badResponse }
        defer { transport.close() }
        let box = HelloBox(hello)
        return try await withThrowingTaskGroup(of: AuthBox.self) { g in
            g.addTask { try await run(pin: pin, hello: box.value, transport) }
            g.addTask {
                try await Task.sleep(nanoseconds: UInt64(timeout * 1_000_000_000))
                throw ClaimLoginError.timeout
            }
            do {
                let r = try await g.next()!
                g.cancelAll()
                return (r.auth, r.raw)
            } catch {
                g.cancelAll(); transport.close()
                throw error
            }
        }
    }

    private final class HelloBox: @unchecked Sendable { let value: [String: Any]; init(_ v: [String: Any]) { value = v } }
    private struct AuthBox: @unchecked Sendable { let auth: AuthResult; let raw: [String: Any] }

    /// msg1 → 读 msg2、钉公钥（对不上不发 msg3，令牌不出去）→ msg3 带 hello → 解密等 hello_ok / error
    private static func run(pin: Data, hello: [String: Any], _ t: ClaimTransport) async throws -> AuthBox {
        let hs = NoiseXX.Handshake(initiator: true, s: Curve25519.KeyAgreement.PrivateKey())
        let rx: NoiseXX.CipherState
        do {
            try await t.send(try hs.write())
            _ = try hs.read(try await t.receive())
            guard hs.rs == pin else { throw ClaimLoginError.network("pin") }
            try await t.send(try hs.write(try JSONSerialization.data(withJSONObject: hello)))
            rx = hs.split().1
        } catch let e as ClaimLoginError { throw e } catch {
            throw ClaimLoginError.network(String(describing: error))
        }
        var buf = Data()
        while true {
            let ct = try await t.receive()
            guard let pt = try? rx.decrypt(Data(), ct), let flag = pt.first else { throw ClaimLoginError.badResponse }
            if flag & 4 != 0 { continue }
            buf.append(pt.dropFirst())
            if buf.count > NoiseXX.maxFrame { throw ClaimLoginError.badResponse }
            guard flag & 1 == 1 else { continue }
            defer { buf = Data() }
            guard flag & 2 == 0, let f = try? JSONSerialization.jsonObject(with: buf) as? [String: Any] else { continue }
            switch f["type"] as? String {
            case "hello_ok":
                guard let auth = f["auth"] as? [String: Any], let r = try? CoreHTTP.parseAuth(auth) else { throw ClaimLoginError.badResponse }
                return AuthBox(auth: r, raw: auth)
            case "error":
                let e = f["error"] as? [String: Any] ?? f
                if e["code"] as? String == "unauthorized" { throw ClaimLoginError.unauthorized }
                throw ClaimLoginError.badResponse
            default:
                continue
            }
        }
    }
}

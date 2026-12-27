// ClaimLogin 自检：假 Core 当 Noise 应答方（同 NoiseXX.Handshake），覆盖拿到令牌、unauthorized（error 帧 / 4401）、超时、
// hello 带 claim 不带 access_token、公钥对不上不发 msg3。跑法：bash macos/scripts/test_claim_login.sh
import CryptoKit
import Foundation

// —— 最小替身：CoreClient.swift 里的 AuthResult / CoreHTTP.parseAuth（同字段同逻辑），不拉整个 App ——
struct RosterEntry { var core_id: String; var url: String; var priority: Int; var kind: String? }
struct AuthResult { var access: String; var refresh: String; var expiresIn: Int; var roster: [RosterEntry]; var ownerID: String; var corePub: String = "" }
enum CoreHTTP {
    struct Bad: Error {}
    static func parseAuth(_ o: [String: Any]) throws -> AuthResult {
        guard let a = o["access_token"] as? String, let r = o["refresh_token"] as? String else { throw Bad() }
        let roster = (o["roster"] as? [[String: Any]] ?? []).compactMap { e -> RosterEntry? in
            guard let id = e["core_id"] as? String, let u = e["url"] as? String else { return nil }
            return RosterEntry(core_id: id, url: u, priority: e["priority"] as? Int ?? 9, kind: e["kind"] as? String)
        }
        return AuthResult(access: a, refresh: r, expiresIn: o["expires_in"] as? Int ?? 3600, roster: roster,
                          ownerID: o["owner_id"] as? String ?? "", corePub: o["core_pub"] as? String ?? "")
    }
}

enum Mode { case ok, local, unauthorizedFrame, close4401, silent, unknownCode }

/// 假 Core：收到 msg1 回 msg2，收到 msg3 记下 hello 再按 mode 回帧
final class FakeCore: ClaimTransport {
    let s = Curve25519.KeyAgreement.PrivateKey()
    let mode: Mode
    private let hs: NoiseXX.Handshake
    private var tx: NoiseXX.CipherState?
    private let lock = NSLock()
    private var inbox: [Result<Data, Error>] = []
    private var waiter: CheckedContinuation<Data, Error>?
    private var closed = false
    var hello: [String: Any]?
    var sends = 0
    init(_ m: Mode) { mode = m; hs = NoiseXX.Handshake(initiator: false, s: s) }
    var pubB64url: String { s.publicKey.rawRepresentation.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "") }

    private func push(_ r: Result<Data, Error>) {
        lock.lock()
        if let w = waiter { waiter = nil; lock.unlock(); w.resume(with: r); return }
        inbox.append(r); lock.unlock()
    }
    private func frame(_ o: [String: Any]) throws -> Data { try tx!.encrypt(Data(), Data([1]) + JSONSerialization.data(withJSONObject: o)) }

    func send(_ d: Data) async throws {
        sends += 1
        if sends == 1 { _ = try hs.read(d); push(.success(try hs.write())); return }
        if sends == 2 {
            hello = try JSONSerialization.jsonObject(with: try hs.read(d)) as? [String: Any]
            tx = hs.split().0
            switch mode {
            case .local: push(.success(try frame(["type": "hello_ok", "core_id": "mac-solo", "host_id": "local-fixture", "role": "primary"])))
            case .ok: push(.success(try frame(["type": "hello_ok", "core_id": "c1", "auth": [
                "access_token": "AT", "refresh_token": "RT", "expires_in": 900, "owner_id": "o1",
                "roster": [["core_id": "c1", "url": "https://relay.example/h/abc", "priority": 0]], "core_pub": pubB64url, "host_id": "abc"]])))
            case .unauthorizedFrame: push(.success(try frame(["type": "error", "error": ["code": "unauthorized", "message": "bad claim"]])))
            case .close4401: push(.failure(ClaimLoginError.unauthorized))  // 真连接里 4401 关闭被翻成 unauthorized
            case .unknownCode: push(.success(try frame(["type": "error", "error": ["code": "too_many", "message": "too many pairing sessions"]])))
            case .silent: break
            }
        }
    }
    func receive() async throws -> Data {
        try await withCheckedThrowingContinuation { c in
            lock.lock()
            if !inbox.isEmpty { let r = inbox.removeFirst(); lock.unlock(); c.resume(with: r); return }
            if closed { lock.unlock(); c.resume(throwing: URLError(.cancelled)); return }
            waiter = c; lock.unlock()
        }
    }
    func close() {
        lock.lock(); closed = true; let w = waiter; waiter = nil; lock.unlock()
        w?.resume(throwing: URLError(.cancelled))
    }
}

var failed = 0
func check(_ ok: Bool, _ name: String) { print((ok ? "PASS " : "FAIL ") + name); if !ok { failed += 1 } }
func run(_ core: FakeCore, pub: String? = nil, timeout: TimeInterval = 20) async -> Result<AuthResult, Error> {
    do { return .success(try await ClaimLogin.login(corePub: pub ?? core.pubB64url, claim: "CLAIM-0123456789abcdef", nodeId: "n1",
                                                     displayName: "测试 Mac", transport: core, timeout: timeout)) }
    catch { return .failure(error) }
}

let ok = FakeCore(.ok)
if case .success(let r) = await run(ok) {
    check(r.access == "AT" && r.refresh == "RT" && r.expiresIn == 900 && r.ownerID == "o1" && r.roster.count == 1, "成功拿到令牌")
} else { check(false, "成功拿到令牌") }
let h = ok.hello ?? [:]
check(h["access_token"] == nil, "hello 不含 access_token")
check(h["claim"] as? String == "CLAIM-0123456789abcdef" && h["type"] as? String == "hello" && h["platform"] as? String == "macos"
      && h["node_id"] as? String == "n1" && h["display_name"] as? String == "测试 Mac" && h["last_seq"] as? Int == 0, "hello 含 claim 等字段")

if case .failure(ClaimLoginError.unauthorized) = await run(FakeCore(.unauthorizedFrame)) { check(true, "error{unauthorized} → unauthorized") } else { check(false, "error{unauthorized} → unauthorized") }
if case .failure(ClaimLoginError.unauthorized) = await run(FakeCore(.close4401)) { check(true, "4401 关闭 → unauthorized") } else { check(false, "4401 关闭 → unauthorized") }

let t0 = Date()
if case .failure(ClaimLoginError.timeout) = await run(FakeCore(.silent), timeout: 0.5) {
    check(Date().timeIntervalSince(t0) < 3, "超时 → timeout")
} else { check(false, "超时 → timeout") }
check(ClaimLogin.totalTimeout == 20, "总超时 20 秒")

let local = FakeCore(.local)
let localHello = ["type": "hello", "access_token": "AT-local", "bound": "local-fixture", "connection_role": "control"]
let verified = try await ClaimLogin.handshake(corePub: local.pubB64url, hello: localHello, transport: local, timeout: 1)
check(verified["host_id"] as? String == "local-fixture" && verified["core_id"] as? String == "mac-solo" &&
      verified["auth"] == nil && local.hello?["access_token"] as? String == "AT-local", "本机试连保留 hello_ok 的身份，已有令牌不要求再签发")
if case .failure(ClaimLoginError.badResponse) = await run(FakeCore(.local)) { check(true, "claim 仍要求 hello_ok.auth") }
else { check(false, "claim 仍要求 hello_ok.auth") }

let wrong = FakeCore(.ok)
if case .failure(ClaimLoginError.network(let e)) = await run(wrong, pub: FakeCore(.ok).pubB64url), case NoiseError.pinMismatch = e {
    check(wrong.sends == 1 && wrong.hello == nil, "公钥对不上不发 msg3")
} else { check(false, "公钥对不上不发 msg3") }

check(ClaimLogin.noiseURL(relayURL: "https://relay.example/", hostId: "abc")?.absoluteString == "wss://relay.example/h/abc/v1/noise", "中继地址拼接")

// 加入链接：同一段握手，hello 带 pairing_token、不带 claim；拿回 hello_ok.auth 原文
let jc = FakeCore(.ok)
if let r = try? await ClaimLogin.login(corePub: jc.pubB64url, hello: ClaimLogin.joinHello(token: "PT-1", nodeId: "n1", displayName: "测试 Mac"), transport: jc, timeout: 20) {
    check(r.auth.access == "AT" && r.raw["host_id"] as? String == "abc", "加入链接：拿到令牌和 auth 原文")
} else { check(false, "加入链接：拿到令牌和 auth 原文") }
let jh = jc.hello ?? [:]
check(jh["pairing_token"] as? String == "PT-1" && jh["claim"] == nil && jh["access_token"] == nil && jh["platform"] as? String == "macos", "加入链接 hello 带 pairing_token")
let jr = FakeCore(.unauthorizedFrame)
do {
    _ = try await ClaimLogin.login(corePub: jr.pubB64url, hello: ClaimLogin.joinHello(token: "PT-old", nodeId: "n1", displayName: "测试 Mac"), transport: jr, timeout: 20)
    check(false, "加入链接令牌用过 / 过期 → unauthorized")
} catch ClaimLoginError.unauthorized { check(true, "加入链接令牌用过 / 过期 → unauthorized") } catch { check(false, "加入链接令牌用过 / 过期 → unauthorized") }
// 终态白名单（ClaimLoginError.terminalCodes）只有契约那 5 个码；白名单之外的码不算终态：
// 只是这条入口这次不可用，加入那条路要继续试名册里的下一条地址（以前 .refused 也算终态，Core 在 hello 阶段回 too_many 就把整份名册判死）
check(ClaimLoginError.terminalCodes == ["unauthorized", "node_taken", "device_removed", "client_too_old", "wrong_core"], "终态白名单就是契约那 5 个码")
check([ClaimLoginError.unauthorized, .nodeTaken, .deviceRemoved, .clientTooOld, .wrongCore].allSatisfy { $0.isTerminal }, "白名单里 5 个档位都算终态")
check([ClaimLoginError.badResponse, .timeout, .refused("too_many"), .refused("bad_request"), .refused("")].allSatisfy { !$0.isTerminal }, "帧不对 / 超时 / 白名单外的 refused 都不算终态")
check(!ClaimLoginError.network(URLError(.cannotConnectToHost)).isTerminal, "连不上不算终态")
let unknown = FakeCore(.unknownCode)
do {
    _ = try await ClaimLogin.login(corePub: unknown.pubB64url, hello: ClaimLogin.joinHello(token: "PT-1", nodeId: "n1", displayName: "测试 Mac"), transport: unknown, timeout: 20)
    check(false, "unknown code（too_many）→ 码保真、不算终态")
} catch let e as ClaimLoginError {
    check(e.code == "too_many" && !e.isTerminal, "unknown code（too_many）→ 码保真，不算终态（继续试下一条地址）")
} catch { check(false, "unknown code（too_many）→ 码保真、不算终态") }

check(ClaimLogin.noiseURL(base: "http://192.168.1.8:18820/")?.absoluteString == "ws://192.168.1.8:18820/v1/noise"
      && ClaimLogin.noiseURL(base: "https://relay.example/h/abc")?.absoluteString == "wss://relay.example/h/abc/v1/noise"
      && ClaimLogin.noiseURL(base: "ftp://x") == nil, "加入链接地址拼接")
print(failed == 0 ? "ALL PASS" : "\(failed) FAILED")
exit(failed == 0 ? 0 : 1)

// FamiliarKit 单测：swiftc 把 FamiliarKit/Sources 和本文件编成一个可执行文件，在 Mac 上跑（不联网、不建 App）。跑法：bash ios/scripts/test_familiarkit.sh
import CryptoKit
import Foundation

var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ label: String) { if a == b { print("  ✓ \(label)") } else { print("  ✗ \(label)：\(a) ≠ \(b)"); fails += 1 } }
func ok(_ c: Bool, _ label: String) { eq(c, true, label) }
func b64url(_ d: Data) -> String { d.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "") }

let phone = DeviceIdentity(nodeID: "ios-1234abcd", displayName: "Yoli 的 iPhone")

print("名册与地址类型")
eq(RosterEntry.kindOf("http://192.168.1.8:18810"), "lan", "局域网")
eq(RosterEntry.kindOf("http://100.101.1.2:18810"), "tailscale", "tailnet")
eq(RosterEntry.kindOf("https://familiar.example.com"), "public", "https 域名算公网")
eq(RosterEntry.kindOf("https://relay.example/h/abcdefghijklmnop"), "relay", "中继")
eq(RosterEntry.kindOf("http://127.0.0.1:18810"), "local", "回环")
eq(RosterEntry(core_id: "c", url: "http://192.168.1.8", priority: 0, kind: "public").resolvedKind, "public", "名册给了 kind 就用它")
eq(RosterEntry.httpBases("https://relay.example/h/abcdefghijklmnop", known: ["http://192.168.1.8", "https://p.example", "https://p.example"]), ["https://p.example"], "中继不转 HTTP：换公网入口，去重")
eq(RosterEntry.httpBases("https://relay.example/h/abcdefghijklmnop", known: []), ["https://relay.example/h/abcdefghijklmnop"], "没有公网入口就原样")
eq(RosterEntry.httpBases("http://192.168.1.8", known: ["https://p.example"]), ["http://192.168.1.8"], "非中继原样")

print("登录")
eq(phone.platform, "ios", "iPhone 报 ios")
eq(phone.family, "phone", "设备算手机")
eq(phone.legacy().platform, "web", "旧 Core 退路报 web")
eq(phone.legacy().family, "phone", "退路照样算手机")
eq(phone.loginFields["device_family"] as? String, "phone", "登录字段带 device_family")
func cls(_ code: Int, _ body: String) -> CoreError? {
    do { _ = try CoreHTTP.check(code, Data(body.utf8)); return nil } catch { return error as? CoreError }
}
eq(cls(403, #"{"error":{"code":"device_removed"}}"#), .deviceRemoved, "403 device_removed")
eq(cls(403, #"{"error":{"code":"lan_only"}}"#), .lanOnly, "403 lan_only")
eq(cls(429, "{}"), .tooMany, "429")
eq(cls(503, #"{"error":{"code":"not_primary"}}"#), .notPrimary, "503 not_primary")
ok(cls(400, #"{"error":{"code":"bad_request"}}"#)?.isBadRequest == true, "400 认作旧 Core 不认 platform")
eq(cls(200, "{}"), nil, "200 通过")
let auth = try! CoreHTTP.parseAuth(["access_token": "AT", "refresh_token": "RT", "expires_in": 900, "owner_id": "o",
                                     "roster": [["core_id": "c", "url": "http://192.168.1.8:18810", "priority": 0, "kind": "lan"]], "core_pub": "K"])
eq(auth, AuthResult(access: "AT", refresh: "RT", expiresIn: 900, roster: [RosterEntry(core_id: "c", url: "http://192.168.1.8:18810", priority: 0, kind: "lan")], ownerID: "o", corePub: "K"), "parseAuth")
ok((try? CoreHTTP.pollResult(["status": "pending"])) == .some(nil), "login_poll pending → nil")
ok((try? CoreHTTP.pollResult(["status": "approved", "access_token": "a", "refresh_token": "r"]))??.access == "a", "login_poll approved → 令牌")
do { _ = try CoreHTTP.pollResult(["status": "denied"]); ok(false, "login_poll denied 抛错") } catch CoreError.remote(let s, _) { eq(s, "denied", "login_poll denied 抛错") } catch { ok(false, "login_poll denied 抛错") }

final class Calls: @unchecked Sendable { var platforms: [String] = [] }
let calls = Calls()
let legacyOK = try? await CoreHTTP.withLegacy(phone) { d -> String in
    calls.platforms.append(d.platform)
    if d.platform == "ios" { throw CoreError.http(400, "bad_request") }
    return d.platform
}
eq(legacyOK, "web", "旧 Core 回 400：改报 web 再试一次")
eq(calls.platforms, ["ios", "web"], "只多试一次")
calls.platforms = []
let noRetry: String? = try? await CoreHTTP.withLegacy(phone) { d -> String in calls.platforms.append(d.platform); throw CoreError.tooMany }
eq(noRetry, nil, "别的错误不重试")
eq(calls.platforms, ["ios"], "别的错误只试一次")

print("加入链接登录（假 Core）")
enum Mode { case ok, unauthorizedFrame, silent }
final class FakeCore: ClaimTransport, @unchecked Sendable {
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
    var pub: String { b64url(s.publicKey.rawRepresentation) }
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
            case .ok: push(.success(try frame(["type": "hello_ok", "core_id": "c1", "auth": [
                "access_token": "AT", "refresh_token": "RT", "expires_in": 900, "owner_id": "o1",
                "roster": [["core_id": "c1", "url": "http://192.168.1.8:18820", "priority": 0]]]])))
            case .unauthorizedFrame: push(.success(try frame(["type": "error", "error": ["code": "unauthorized"]])))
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
let jc = FakeCore(.ok)
if let r = try? await ClaimLogin.login(corePub: jc.pub, hello: ClaimLogin.joinHello(token: "PT-1", device: phone), transport: jc, timeout: 20) {
    eq(r.auth.access, "AT", "拿到令牌")
    eq(r.raw["owner_id"] as? String, "o1", "auth 原文")
} else { ok(false, "拿到令牌") }
let jh = jc.hello ?? [:]
eq(jh["pairing_token"] as? String, "PT-1", "hello 带 pairing_token")
ok(jh["access_token"] == nil, "hello 不带 access_token")
eq(jh["platform"] as? String, "ios", "hello 报 ios")
eq(jh["device_family"] as? String, "phone", "hello 报 phone")
eq(jh["node_id"] as? String, "ios-1234abcd", "hello 带 node_id")
do {
    let f = FakeCore(.unauthorizedFrame)
    _ = try await ClaimLogin.login(corePub: f.pub, hello: ClaimLogin.joinHello(token: "PT-old", device: phone), transport: f, timeout: 20)
    ok(false, "令牌用过 / 过期 → unauthorized")
} catch ClaimLoginError.unauthorized { ok(true, "令牌用过 / 过期 → unauthorized") } catch { ok(false, "令牌用过 / 过期 → unauthorized：\(error)") }
do {
    let f = FakeCore(.silent)
    _ = try await ClaimLogin.login(corePub: f.pub, hello: ClaimLogin.joinHello(token: "PT", device: phone), transport: f, timeout: 0.3)
    ok(false, "超时")
} catch ClaimLoginError.timeout { ok(true, "超时") } catch { ok(false, "超时：\(error)") }
do {
    let f = FakeCore(.ok)
    _ = try await ClaimLogin.login(corePub: FakeCore(.ok).pub, hello: ClaimLogin.joinHello(token: "PT", device: phone), transport: f, timeout: 5)
    ok(false, "公钥对不上")
} catch ClaimLoginError.network(let w) { eq(w, "pin", "公钥对不上：不发 msg3"); }
catch { ok(false, "公钥对不上：\(error)") }
eq(ClaimLogin.noiseURL(base: "http://192.168.1.8:18820/")?.absoluteString, "ws://192.168.1.8:18820/v1/noise", "地址拼接 ws")
eq(ClaimLogin.noiseURL(base: "https://relay.example/h/abcdefghijklmnop")?.absoluteString, "wss://relay.example/h/abcdefghijklmnop/v1/noise", "地址拼接 wss")
eq(ClaimLogin.noiseURL(base: "ftp://x"), nil, "非 http(s) 不认")

print("长连接")
let h = CoreLink.hello(token: "AT", device: phone, lastSeq: 7, build: "123", route: "lan", tz: "Asia/Shanghai")
eq(h["platform"] as? String, "ios", "hello 报 ios")
eq(h["access_token"] as? String, "AT", "hello 带令牌")
eq(h["last_seq"] as? Int, 7, "last_seq")
eq(h["route"] as? String, "lan", "route")
ok(CoreLink.hello(token: "AT", device: phone, lastSeq: 0, build: nil, route: "weird", tz: "")["route"] == nil, "认不得的 route、空 tz 不带")
eq(CoreLink.socketURL("https://p.example/", noise: true)?.absoluteString, "wss://p.example/v1/noise", "Noise 地址")
eq(CoreLink.socketURL("http://192.168.1.8:18810", noise: false)?.absoluteString, "ws://192.168.1.8:18810/v1/ws", "明文地址")
let big = Data(repeating: 65, count: NoiseXX.chunk * 2 + 10)
let bl = CoreLink.blocks(big)
eq(bl.count, 3, "大帧分 3 块")
eq(bl.map { $0.first! }, [0, 0, 1], "只有末块 bit0 = 1")
eq(bl.reduce(0) { $0 + $1.count - 1 }, big.count, "内容不丢")
eq(CoreLink.blocks(Data()).count, 1, "空帧也发一块")
let r1 = CoreLink.invokeResult(id: "inv_1", result: .success(["x": 1]))
eq(r1["invoke_id"] as? String, "inv_1", "invoke 结果带 invoke_id")
eq(r1["ok"] as? Bool, true, "成功")
let r2 = CoreLink.invokeResult(id: "inv_2", result: .failure(NodeError.unsupported("photos.list")))
eq((r2["error"] as? [String: Any])?["code"] as? String, "not_supported", "没有的能力回 not_supported")

print("原生能力登记")
@MainActor final class Echo: NodeCapability {
    var commands: [[String: Any]] { [["name": "echo.say", "description": "回声", "params_schema": [String: Any](), "timeout_ms": 1000]] }
    var permissions: [String: String] { ["photos": "granted"] }
    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] { ["said": params["text"] ?? ""] }
}
await MainActor.run {
    var changed = 0
    NodeHost.shared.onChange = { changed += 1 }
    NodeHost.shared.add(Echo())
    eq(changed, 1, "加模块会通知重新 node.register")
    eq(NodeHost.shared.commands.compactMap { $0["name"] as? String }, ["echo.say"], "命令汇总")
    eq(NodeHost.shared.permissions, ["photos": "granted"], "授权汇总")
}
let said = try? await NodeHost.shared.invoke("echo.say", params: ["text": "hi"])
eq(said?["said"] as? String, "hi", "invoke 交给声明了这条命令的模块")
do { _ = try await NodeHost.shared.invoke("nope", params: [:]); ok(false, "没人认的命令") } catch let e as NodeError { eq(e.code, "not_supported", "没人认的命令") }

print("壳")
let ws = Shell.webSession(auth: auth, roster: [RosterEntry(core_id: "c", url: "http://192.168.1.8:18810", priority: 0, kind: "lan"),
                                                RosterEntry(core_id: "c", url: "http://127.0.0.1:18810", priority: 0)],
                          base: "http://192.168.1.8:18810", nodeID: phone.nodeID, now: Date(timeIntervalSince1970: 1))
eq((ws["roster"] as? [[String: Any]])?.compactMap { $0["url"] as? String }, ["http://192.168.1.8:18810"], "页面会话名册去掉回环")
eq((ws["roster"] as? [[String: Any]])?.first?["kind"] as? String, "lan", "保留 kind")
eq(ws["saved_at"] as? Int, 1000, "saved_at 是毫秒")
eq(ws["node_id"] as? String, "ios-1234abcd", "node_id")
let nj = Shell.nativeJSON(.init(nodeID: "ios-1", displayName: "a\u{2028}b\"", session: nil, app: ["version": "0.3.9", "build": "1"],
                                theme: "system", customEntry: nil, tabOrder: ["chat"], pendingShareCode: nil))
let parsed = try? JSONSerialization.jsonObject(with: Data(nj.utf8)) as? [String: Any]
eq(parsed?["platform"] as? String, "ios", "__PAM_NATIVE__.platform = ios")
eq(parsed?["capabilities"] as? [String], Shell.capabilities, "声明能力")
ok(parsed?["session"] is NSNull, "没会话是 null")
eq(parsed?["display_name"] as? String, "a\u{2028}b\"", "名字转义后原样")
ok(!nj.contains("\u{2028}"), "U+2028 已转义")
eq(Shell.json("x</script>"), "\"x<\\/script>\"", "字符串编码")
eq(Shell.backoff(failures: 0, drops: 1), 0, "连上后第一次断开立刻重连")
eq(Shell.backoff(failures: 0, drops: 3), 0.5, "反复断开稍等")
eq(Shell.backoff(failures: 1, drops: 0), 0.5, "第 1 次失败 0.5 s")
eq(Shell.backoff(failures: 5, drops: 0), 8, "第 5 次 8 s")
eq(Shell.backoff(failures: 9, drops: 0), 15, "封顶 15 s")
eq(Shell.backoff(failures: 11, drops: 0), 60, "10 次后 60 s")
ok(Shell.allowedFileURL("http://192.168.1.8:18810/v1/artifacts/a1/file?token=x") != nil, "产物文件")
ok(Shell.allowedFileURL("https://p.example/v1/files/f1/member?path=a") != nil, "附件成员")
ok(Shell.allowedFileURL("https://p.example/v1/exports/e1") != nil, "导出")
ok(Shell.allowedFileURL("https://p.example/v1/data/export") == nil, "别的接口不认")
ok(Shell.allowedFileURL("file:///etc/passwd") == nil, "本地文件不认")
eq(Shell.safeName("../a/b:c"), ".._a_b_c", "去掉分隔符")
eq(Shell.safeName(".."), "file", "..")
eq(Shell.fileFailReason(status: 401), "auth", "401")
eq(Shell.fileFailReason(status: 404), "gone", "404")
eq(Shell.fileFailReason(status: 502), "network", "502")
ok(!Shell.isExternal(URL(string: "http://192.168.1.8:18810/#/chat")!, pageBase: "http://192.168.1.8:18810/"), "Core 自己的页面留在壳里")
ok(Shell.isExternal(URL(string: "https://example.com/")!, pageBase: "http://192.168.1.8:18810/"), "外部网站交系统")
ok(Shell.isExternal(URL(string: "mailto:a@b.c")!, pageBase: nil), "mailto 交系统")
ok(!Shell.isExternal(URL(string: "about:blank")!, pageBase: nil), "about:blank 不交")
eq(AppLockPolicy.normalized(42), 900, "不认的时长回默认 15 分钟")
eq(AppLockPolicy.normalized(60), 60, "1 分钟")
let t0 = Date()
ok(AppLockPolicy.shouldLock(enabled: true, afterS: 60, leftAt: nil, now: t0), "冷启动必锁")
ok(!AppLockPolicy.shouldLock(enabled: true, afterS: 60, leftAt: t0, now: t0.addingTimeInterval(30)), "没到时间不锁")
ok(AppLockPolicy.shouldLock(enabled: true, afterS: 60, leftAt: t0, now: t0.addingTimeInterval(61)), "到时间锁")
ok(AppLockPolicy.shouldLock(enabled: true, afterS: 0, leftAt: t0, now: t0), "立即")
ok(!AppLockPolicy.shouldLock(enabled: false, afterS: 0, leftAt: nil, now: t0), "没开不锁")

print("首次打开（同 Mac）")
let pub = b64url(Data(repeating: 7, count: 32))
let jd = try! JSONSerialization.data(withJSONObject: ["v": 1, "t": "PT", "k": pub, "h": "abcdefghijklmnop",
                                                       "r": [["url": "http://192.168.1.8:18820/", "kind": "lan"]]])
let join = FirstOpen.parseJoin("扫到的：familiar://join#" + b64url(jd))
eq(join?.token, "PT", "加入链接")
eq(join?.roster.first?.url, "http://192.168.1.8:18820", "名册去末尾斜杠")
eq(FirstOpen.parseEntry("192.168.1.8:18810")?.url, "http://192.168.1.8:18810", "入口地址没写协议按 http")
eq(FrontEntries.candidates(active: "http://192.168.1.8:18810", roster: ["https://p.example", "https://relay.example/h/abcdefghijklmnop"], onLocal: false),
   ["http://192.168.1.8:18810/", "https://p.example/"], "页面候选：当前入口 + https 公网，中继不行")
eq(FrontEntries.candidates(active: "https://relay.example/h/abcdefghijklmnop", roster: [], onLocal: false), [], "只有中继时没有页面候选")

await nodeTests()
await phoneTaskTests()
controlTests()
await stdTests()

print(fails == 0 ? "全部通过" : "\(fails) 处失败")
exit(fails == 0 ? 0 : 1)

// iPhone 端协议冒烟（不建 App）：用 FamiliarKit 对一台真 Core 走一遍 —— platform=ios 登录、Noise 长连接（钉 core_pub）、
// node.register、devices.list 里是 ios / phone、发一条 chat.stream 被 Core 接下。跑法：bash ios/scripts/smoke_core.sh <Core 地址>
import Foundation

@MainActor
func smoke(_ base: String) async -> Bool {
    var ok = true
    func check(_ c: Bool, _ label: String) { print((c ? "  ✓ " : "  ✗ ") + label); if !c { ok = false } }
    let device = DeviceIdentity(nodeID: "ios-smoke\(Int.random(in: 100...999))", displayName: "冒烟 iPhone")
    guard await CoreHTTP.healthy(base) else { print("  ✗ \(base) 的 /v1/health 不通"); return false }
    let auth: AuthResult
    do { auth = try await CoreHTTP.login(base, device: device) } catch { print("  ✗ 登录失败：\(error)"); return false }
    check(!auth.access.isEmpty && !auth.refresh.isEmpty, "platform=ios 登录拿到令牌")
    check(!auth.corePub.isEmpty, "登录回了 core_pub")
    let pin = NoiseXX.pin(fromB64url: auth.corePub)
    let link = CoreLink(entry: RosterEntry(core_id: "c", url: base, priority: 0), accessToken: auth.access, device: device, pin: pin)
    let ready: Bool = await withCheckedContinuation { c in
        var done = false
        link.onReady = { _ in if !done { done = true; c.resume(returning: true) } }
        link.onClose = { why in print("    断开：\(why)"); if !done { done = true; c.resume(returning: false) } }
        link.connect()
        Task { try? await Task.sleep(nanoseconds: 10_000_000_000); if !done { done = true; c.resume(returning: false) } }
    }
    check(ready, pin == nil ? "明文长连接 hello_ok" : "Noise 长连接 hello_ok（钉住 core_pub）")
    guard ready else { return false }
    try? await Task.sleep(nanoseconds: 500_000_000)  // node.register 在 hello_ok 后异步发
    do {
        let r = try await link.request("devices.list", [:])
        let me = (r["devices"] as? [[String: Any]] ?? []).first { $0["node_id"] as? String == device.nodeID }
        check(me?["platform"] as? String == "ios", "devices.list 里 platform = ios")
        check(me?["device_family"] as? String == "phone", "devices.list 里 device_family = phone")
        check(me?["online"] as? Bool == true, "设备在线（node.register 生效）")
    } catch { check(false, "devices.list：\(error)") }
    do {
        let r = try await link.request("chat.stream", ["text": "iPhone 冒烟：你好", "session_id": NSNull()])
        check(r["session_id"] != nil || r["message_id"] != nil || !r.isEmpty, "chat.stream 被接下：\(r.keys.sorted())")
    } catch { check(false, "chat.stream：\(error)") }
    do {
        let p = try await link.request("devices.pairing.create", [:])
        let j = FirstOpen.parseJoin(p["link"] as? String ?? "")
        check(j != nil, "「添加手机」的二维码链接能解析")
        if let j {
            let phone2 = DeviceIdentity(nodeID: "ios-join\(Int.random(in: 100...999))", displayName: "扫码 iPhone")
            let raw = try await ClaimLogin.join(base: base, corePub: j.corePub, token: j.token, device: phone2)
            let s = FirstOpen.joinSession(auth: raw, join: j, worked: 0)
            check((try? CoreHTTP.parseAuth(s)) != nil, "扫码加入（Noise + pairing_token）拿到令牌")
            do {
                _ = try await ClaimLogin.join(base: base, corePub: j.corePub, token: j.token, device: phone2)
                check(false, "同一个二维码第二次用被拒")
            } catch ClaimLoginError.unauthorized { check(true, "同一个二维码第二次用被拒") }
        }
    } catch { check(false, "扫码加入：\(error)") }
    do {
        let a = try await CoreHTTP.refresh(base, token: auth.refresh, nodeID: device.nodeID)
        check(a.refresh != auth.refresh, "刷新令牌轮换")
    } catch { check(false, "刷新：\(error)") }
    link.close()
    return ok
}

let base = CommandLine.arguments.dropFirst().first ?? "http://127.0.0.1:18810"
let ok = await smoke(base)
print(ok ? "冒烟通过" : "冒烟失败")
exit(ok ? 0 : 1)

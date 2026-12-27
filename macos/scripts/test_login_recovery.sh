#!/bin/bash
# 令牌作废 / 重新加入之后的出路（docs/design/identity-system.md，统一登录后只剩三条通道）：
#   1. LoginRecovery.verdict：什么情况下算「令牌确实作废」（纯逻辑）；
#   2. 真实 CoreHTTP.login（device 通道）：请求体只有 node_id / platform / display_name / device_family（+ rejoin / bound），
#      不再有 passphrase 字段；401 / 503 原样抛给调用方（公网入口不免登录 → 转「需要重新加入」）；
#   3. 真实 FirstOpen.parseJoin / joinSession（join 通道）：familiar://join#… 与 https://…#join=… 两种形状都认，名册顺序对；
#   4. 真实 AppState.signedOutByWeb（logout 通道）：退出登录 = 丢内存令牌 + 清钥匙串 + 断开重连，入口 / 名册不动。
# 跑法：bash macos/scripts/test_login_recovery.sh；需要 python3 与 swiftc。不建 App、不联网、不碰钥匙串和 UserDefaults。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=$(mktemp -d "${TMPDIR:-/tmp}/pam-test-login-recovery.XXXXXX")
trap 'rm -rf "$OUT"' EXIT
python3 -I - Sources/PamMac/AppState.swift Sources/PamMac/CoreClient.swift "$OUT/main.swift" <<'PY'
import pathlib, sys
app = pathlib.Path(sys.argv[1]).read_text()
core = pathlib.Path(sys.argv[2]).read_text()

a = app.index('    func signedOutByWeb() {')
a_end = app.index('\n', a)
r_start = app.index('    func resetThisMac() {', a_end)
r_end = app.index('    private func closePreviousConnection() {', r_start)
signed_out = app[a:a_end + 1] + '\n' + app[r_start:r_end].rstrip() + '\n'

c = core.index('    /// 登录 / 刷新 / 申请带上设备绑定的 host_id')
d = core.index('    /// 验证新本机核时不用旧主机的绑定', c)
device = core[c:d].rstrip() + '\n'

prefix = '''import Foundation
struct AuthResult: Equatable { let access: String; let rejoin: Bool }
enum CoreError: Error, Equatable { case http(Int, String), bad(String) }
enum Store {
    static let nodeID = "mac-node-1"; static let displayName = "我的 Mac"; static var boundHost = ""
    static var forgetCalls = 0
    static func forgetCore() { forgetCalls += 1; Keychain.clearSession() }
}
enum Keychain {
    static var setCalls = 0; static var lastValue: String? = "unset"; static var clearCalls = 0
    static func set(_ v: String?) { setCalls += 1; lastValue = v }
    /// 退出登录：凭据文件里的刷新令牌 + 设备凭据一起清（AppState.signedOutByWeb 走这条）
    static func clearSession() { clearCalls += 1; setCalls += 1; lastValue = nil }
    /// 重置本机设置：同步清掉 refresh_token + device_secret（AppState.resetThisMac 走这条）
    static func clearSessionNow() { clearCalls += 1; setCalls += 1; lastValue = nil }
}
enum OwnMachineEntry { static func clear() {} }
final class FakeClient { var closed = false; func close() { closed = true } }
enum Conn: Equatable { case offline, connected }

enum CoreHTTP {
    static var lastPath = ""
    static var lastBody: [String: Any] = [:]
    static var reply: [String: Any] = ["access_token": "AT"]
    static var error: CoreError?
    static func post(_ base: String, _ path: String, _ body: [String: Any], timeout: TimeInterval = 10) async throws -> [String: Any] {
        lastPath = path; lastBody = body
        if let error { throw error }
        return reply
    }
    static func parseAuth(_ o: [String: Any]) throws -> AuthResult {
        AuthResult(access: o["access_token"] as? String ?? "", rejoin: o["rejoin"] as? Bool ?? false)
    }
'''
prefix += device
prefix += '''}

final class Harness {
    static let reloadWebNote = Notification.Name("test.reloadWebNote")
    var showsFirstOpen = false
    var stopCalls = 0
    var client: FakeClient? = FakeClient()
    var accessToken: String? = "old-access"
    var refreshToken: String? = "old-refresh"
    var conn: Conn = .connected
    var removed = true
    var firstRun = false
    var reverify = false
    var wrongCore = false
    var loginIssue: String?
    var entryInvite = false
    var corePub = ""
    var firstOpenNotice: String?
    func stopConnection() {
        stopCalls += 1
        client?.close(); client = nil
        accessToken = nil; refreshToken = nil
        conn = .offline
    }
'''
suffix = '''
}
var failures = 0
func check(_ name: String, _ ok: Bool) {
    print((ok ? "ok  " : "FAIL") + " " + name)
    if !ok { failures += 1 }
}
func reset(_ reply: [String: Any] = ["access_token": "AT"], error: CoreError? = nil) {
    CoreHTTP.lastPath = ""; CoreHTTP.lastBody = [:]; CoreHTTP.reply = reply; CoreHTTP.error = error
    Store.boundHost = ""; Store.forgetCalls = 0; Keychain.setCalls = 0; Keychain.clearCalls = 0; Keychain.lastValue = "unset"
}

// 1. device 通道：/v1/auth/login 的请求体（没有 passphrase，带设备身份；bound 只在本机绑定时带）
reset()
let d1 = try await CoreHTTP.login("https://core.example")
check("device 通道打的是 /v1/auth/login", CoreHTTP.lastPath == "/v1/auth/login")
check("device 通道的请求体没有 passphrase 字段（口令已物理删除）", CoreHTTP.lastBody["passphrase"] == nil)
check("device 通道带 node_id / platform=macos / device_family=computer",
      CoreHTTP.lastBody["node_id"] as? String == "mac-node-1" && CoreHTTP.lastBody["platform"] as? String == "macos"
      && CoreHTTP.lastBody["device_family"] as? String == "computer")
check("device 通道默认不带 rejoin", CoreHTTP.lastBody["rejoin"] == nil && !d1.rejoin)
check("device 通道默认不带 bound", CoreHTTP.lastBody["bound"] == nil)

reset()
Store.boundHost = "host-abc"
_ = try await CoreHTTP.login("https://core.example", rejoin: true)
check("device 通道：绑定这台 Core 时带 bound", CoreHTTP.lastBody["bound"] as? String == "host-abc")
check("device 通道：被移除后带 rejoin:true", CoreHTTP.lastBody["rejoin"] as? Bool == true)

// 2. 公网入口不免登录：401 / 503 原样抛（调用方据此转「需要重新加入」），不吞成 success
reset(error: CoreError.http(401, "unauthorized"))
var saw401 = false
do { _ = try await CoreHTTP.login("https://core.example") } catch CoreError.http(let c, _) where c == 401 { saw401 = true }
check("公网入口 401 原样抛出（转「需要重新加入」）", saw401 && CoreHTTP.lastPath == "/v1/auth/login")

reset(error: CoreError.http(503, "no_owner"))
var saw503 = false
do { _ = try await CoreHTTP.login("https://core.example") } catch CoreError.http(let c, _) where c == 503 { saw503 = true }
check("核心还没有主人时 503 原样抛出", saw503)

// 3. logout 通道：signedOutByWeb 经 resetThisMac 停连接、清绑定与凭据、清移除态
reset()
let h = Harness()
let oldClient = h.client
var reloaded = 0
let tok = NotificationCenter.default.addObserver(forName: Harness.reloadWebNote, object: nil, queue: nil) { _ in reloaded += 1 }
h.signedOutByWeb()
check("退出登录：停掉连接并清掉内存令牌", h.stopCalls == 1 && oldClient?.closed == true && h.client == nil && h.accessToken == nil && h.refreshToken == nil && h.conn == .offline)
check("退出登录：调用 Store.forgetCore 清掉绑定和凭据", Store.forgetCalls == 1 && Keychain.clearCalls == 2 && Keychain.lastValue == nil)
check("退出登录：已移除标记清掉且未在首启页时不额外发重载通知", !h.removed && reloaded == 0)

// 4. 已在首启页收到退出登录/重置：发一次重载通知刷新页面状态
reset()
let onFirstOpen = Harness(); onFirstOpen.showsFirstOpen = true
onFirstOpen.signedOutByWeb()
check("首启页重置：发重载通知且照常清理", onFirstOpen.stopCalls == 1 && Store.forgetCalls == 1 && reloaded == 1)
NotificationCenter.default.removeObserver(tok)

print(failures == 0 ? "device / logout 全部通过" : "\\(failures) 处失败")
exit(failures == 0 ? 0 : 1)
'''
pathlib.Path(sys.argv[3]).write_text(prefix + signed_out + suffix)
PY
# 纯逻辑：LoginRecovery.verdict
cat >"$OUT/verdict.swift" <<'SW'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ label: String) { if a == b { print("  ✓ \(label)") } else { print("  ✗ \(label)：\(a) ≠ \(b)"); fails += 1 } }
typealias T = RefreshTry
let remoteRej = T(loopback: false, outcome: .rejected), remoteDown = T(loopback: false, outcome: .unreachable), remoteOther = T(loopback: false, outcome: .other)
let localRej = T(loopback: true, outcome: .rejected), localDown = T(loopback: true, outcome: .unreachable)
eq(LoginRecovery.verdict([remoteRej]), .tokenDead, "云端明确拒绝 → 作废")
eq(LoginRecovery.verdict([remoteRej, localDown]), .tokenDead, "云端拒绝、本机核连不上 → 作废")
eq(LoginRecovery.verdict([remoteDown, localRej]), .keep, "云端连不上、只有本机核拒绝 → 不算（本机核不认云端签发的令牌）")
eq(LoginRecovery.verdict([localRej]), .tokenDead, "名册里只有本机核、它拒绝 → 作废")
eq(LoginRecovery.verdict([remoteDown, remoteDown]), .keep, "纯断网 → 不算")
eq(LoginRecovery.verdict([remoteOther]), .keep, "太频繁 / 只允许局域网 → 不算")
eq(LoginRecovery.verdict([]), .keep, "没试过任何入口 → 不算")
eq(LoginRecovery.anyRejected([remoteDown, localRej]), true, "任一入口拒绝过（含本机核）→ 仍走免登录")
eq(LoginRecovery.anyRejected([remoteDown, remoteOther]), false, "没有拒绝 → 不重新登录")
print(fails == 0 ? "verdict 全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
SW
# join 通道：真实 FirstOpen.parseJoin / joinSession
cat >"$OUT/join.swift" <<'SW'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ label: String) { if a == b { print("  ✓ \(label)") } else { print("  ✗ \(label)：\(a) ≠ \(b)"); fails += 1 } }
func b64url(_ d: Data) -> String { d.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "") }
let pub = b64url(Data(repeating: 7, count: 32))
func payload(_ over: [String: Any] = [:]) -> String {
    var o: [String: Any] = ["v": 1, "t": "PT", "k": pub, "h": "abcdefghijklmnop",
                            "r": [["url": "http://192.168.1.8:18820/", "kind": "lan"], ["url": "https://relay.example/h/abcdefghijklmnop", "kind": "relay"]]]
    for (k, v) in over { o[k] = v }
    return b64url(try! JSONSerialization.data(withJSONObject: o))
}
let p = payload()
let schemeLink = "familiar://join#" + p
let webLink = "https://relay.example/h/abcdefghijklmnop#join=" + p
for (name, link) in [("scheme", schemeLink), ("https", webLink)] {
    let j = FirstOpen.parseJoin("在服务器上打出来的：" + link + " 1 天内有效")
    eq(j?.token, "PT", "\(name) 加入链接：夹在一段话里也认")
    eq(j?.roster, [FirstOpen.Join.Addr(url: "http://192.168.1.8:18820", kind: "lan"),
                   FirstOpen.Join.Addr(url: "https://relay.example/h/abcdefghijklmnop", kind: "relay")], "\(name)：名册去末尾斜杠、保留类型")
    eq(j?.hostId, "abcdefghijklmnop", "\(name)：host_id")
    eq(FirstOpen.joinLinkRange(in: link).map { String(link[$0]) }, link, "\(name)：只取链接那一段")
    eq(FirstOpen.parseEntry(link), nil, "\(name)：加入链接不当入口地址")
}
eq(FirstOpen.parseJoin("familiar://join#" + payload(["v": 2])), nil, "版本不是 1 不认")
eq(FirstOpen.parseJoin("familiar://join#" + payload(["t": ""])), nil, "没令牌不认")
eq(FirstOpen.parseJoin("familiar://join#" + payload(["k": "AAAA"])), nil, "core_pub 不是 32 字节不认")
eq(FirstOpen.parseJoin("familiar://join#" + payload(["r": []])), nil, "名册空不认")
eq(FirstOpen.parseJoin("https://relay.example/h/abcdefghijklmnop#join=!!!"), nil, "https 形状乱码不认")
eq(FirstOpen.parseJoin("https://relay.example/h/abcdefghijklmnop"), nil, "没有 #join= 的普通地址不是加入链接")
if let j = FirstOpen.parseJoin(webLink) {
    let s = FirstOpen.joinSession(auth: ["access_token": "AT", "refresh_token": "RT", "roster": [
        ["core_id": "c", "url": "http://10.0.0.2:18820", "priority": 0],
        ["core_id": "c", "url": "http://192.168.1.8:18820", "priority": 0],
        ["core_id": "c", "url": "http://127.0.0.1:18821", "priority": 0],
        ["core_id": "c", "url": "http://localhost:18821", "priority": 0]]], join: j, worked: 1)
    let r = s["roster"] as? [[String: Any]] ?? []
    eq(r.map { $0["url"] as? String ?? "" }, ["http://192.168.1.8:18820", "https://relay.example/h/abcdefghijklmnop", "http://10.0.0.2:18820"],
       "会话名册：链接里的在前，Core 报的去重补在后，服务器的回环地址不要")
    eq(r.map { $0["priority"] as? Int ?? 99 }, [0, -1, 0], "连上的那条最优先")
    eq(s["core_pub"] as? String, pub, "auth 没带 core_pub 用链接里的")
    eq(s["access_token"] as? String, "AT", "令牌原样")
}
print(fails == 0 ? "join 全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
SW
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
mkdir "$OUT/v" && cp "$OUT/verdict.swift" "$OUT/v/main.swift"
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/verdict" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/v/main.swift" Sources/PamMac/LoginRecovery.swift) "$OUT/v/main.swift"
"$OUT/verdict"
mkdir "$OUT/j" && cp "$OUT/join.swift" "$OUT/j/main.swift"
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/join" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/j/main.swift" Sources/PamMac/FirstOpen.swift) "$OUT/j/main.swift"
"$OUT/join"
swiftc -swift-version 5 ${ARGS[@]+"${ARGS[@]}"} "$OUT/main.swift" -o "$OUT/run"
"$OUT/run"

#!/bin/bash
# 验证真实 AppState.refresh 的入口回退，以及令牌作废后的处理（清掉作废令牌、转入重新验证，LoginRecovery.swift），不联网、不读写正式钥匙串。
# 跑法：bash macos/scripts/test_auth_refresh.sh；需要 python3 与 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=$(mktemp -d "${TMPDIR:-/tmp}/pam-test-auth-refresh.XXXXXX")
trap 'rm -rf "$OUT"' EXIT
python3 -I - Sources/PamMac/AppState.swift "$OUT/main.swift" <<'PY'
import pathlib, sys
source = pathlib.Path(sys.argv[1]).read_text()
start = source.index('    @discardableResult\n    func refresh() async -> Bool {')
end = source.index('\n    // MARK: 与 web', start)
method = source[start:end]
prefix = '''import Foundation
struct AuthResult { let token: String }
enum CoreError: Error { case http(Int, String), deviceRemoved, notPrimary(String), wrongCore(String), lanOnly, tooMany }
enum Reply { case ok, status(Int), removed, unavailable, topology, wrongCore, lanOnly, tooMany }
struct RosterEntry {
    let url: String
    static func isLoopback(_ u: String) -> Bool { u.contains("127.0.0.1") }
    static func isRelay(_ u: String) -> Bool { u.contains("relay") }
    static func kindOf(_ u: String) -> String? { nil }
}
/// 契约 2 的 hello 换令牌：refresh 用刷新令牌，secret 用设备凭据（pds_…）
enum HelloAuth { case refresh(String), secret(String) }
@MainActor enum Keychain {
    static var token: String? = "saved-test-token"
    static var secret: String? = nil
    static var cleared = 0
    static func get() async -> String? { token }
    static func set(_ t: String?) { token = t; if t == nil { cleared += 1 } }
    static func deviceSecret() async -> String? { secret }
    static func setDeviceSecret(_ s: String?) { secret = s }
}
@MainActor enum CoreHTTP {
    static var replies: [Reply] = []
    static var calls: [String] = []
    static func refresh(_ base: String, token: String) async throws -> AuthResult {
        calls.append(base)
        switch replies.removeFirst() {
        case .ok: return AuthResult(token: "rotated-test-token")
        case .status(let code): throw CoreError.http(code, "test")
        case .removed: throw CoreError.deviceRemoved
        case .unavailable: throw URLError(.timedOut)
        case .topology: throw CoreError.notPrimary("primary")
        case .wrongCore: throw CoreError.wrongCore("bbbbbbbbbbbbbbbb")
        case .lanOnly: throw CoreError.lanOnly
        case .tooMany: throw CoreError.tooMany
        }
    }
}
@MainActor enum Store {
    static var firstOpenPending = false
    static var boundLocal = false
}
@MainActor final class Harness {
    var firstRun = false
    var removed = false
    var reverify = false
    var loginIssue: String?
    /// 契约 2：Core 的 Noise 公钥（空 = 老 Core，不在明文连接上换令牌）
    var corePub = ""
    /// 契约 2：HTTP 刷新整轮都只是连不上时，选路循环改用 Noise WS 的 hello 换令牌
    var httpRefreshUnreachable = false
    var refreshTask: Task<Void, Never>?
    var refreshInFlight = false
    var refreshToken: String? = "saved-test-token"
    var loginBase: String?
    var loginCalls = 0
    var applied: String?
    var topologies = 0
    var targets: [String] = []
    func authTargets() -> [String] { targets }
    func autoLogin() async -> Bool { loginCalls += 1; return true }
    var wrongCore = false
    func apply(_ auth: AuthResult, from base: String? = nil) -> Bool { applied = auth.token; return true }
    func adoptTopology(_ topology: String) { topologies += 1 }
'''
suffix = r'''
}
var failures = 0
func check(_ name: String, _ ok: Bool) {
    print((ok ? "ok  " : "FAIL") + " " + name)
    if !ok { failures += 1 }
}
@MainActor func scenario(_ replies: [Reply], targets: [String]? = nil, boundLocal: Bool = false, firstOpenPending: Bool = false) async -> (Harness, Bool) {
    CoreHTTP.replies = replies
    CoreHTTP.calls = []
    Keychain.token = "saved-test-token"
    Keychain.cleared = 0
    Store.boundLocal = boundLocal
    Store.firstOpenPending = firstOpenPending
    let state = Harness()
    state.targets = targets ?? replies.indices.map { "entry-\($0)" }
    return (state, await state.refresh())
}
let (recovered, success) = await scenario([.status(401), .ok])
check("首入口401后继续用现有令牌刷新第二入口", success && recovered.applied != nil && recovered.loginCalls == 0 && CoreHTTP.calls == ["entry-0", "entry-1"])
let (forbidden, recovered403) = await scenario([.status(403), .ok])
check("普通403也不提前重新登录", recovered403 && forbidden.loginCalls == 0 && forbidden.applied != nil)
let (expired, relogged) = await scenario([.status(401), .status(403)])
check("全部拒绝判定令牌作废：清令牌并进入重新验证，不静默重登", !relogged && expired.reverify && expired.refreshToken == nil && Keychain.token == nil && expired.loginCalls == 0 && CoreHTTP.calls.count == 2)
let (offline, offlineResult) = await scenario([.unavailable, .unavailable])
check("纯网络失败保留身份不重新登录", !offlineResult && offline.loginCalls == 0 && offline.refreshToken != nil)
let (removed, removedResult) = await scenario([.removed, .ok])
check("设备移除立即停住，不试其他入口", !removedResult && removed.removed && removed.loginCalls == 0 && CoreHTTP.calls.count == 1)
let (wrong, wrongResult) = await scenario([.wrongCore, .wrongCore])
check("连到的不是绑定的 Familiar：不签令牌、不重新登录，停在选择页", !wrongResult && wrong.wrongCore && wrong.applied == nil && wrong.loginCalls == 0 && CoreHTTP.calls.count == 2)
let (wrongThenOk, wrongThenOkResult) = await scenario([.wrongCore, .ok])
check("一个入口不是绑定的、另一个是：用对的那个，不置选择页", wrongThenOkResult && !wrongThenOk.wrongCore && wrongThenOk.applied != nil)
let (topology, topologyResult) = await scenario([.topology, .ok])
check("非主核更新拓扑后继续刷新", topologyResult && topology.topologies == 1 && topology.loginCalls == 0)
// ---- 令牌作废后的处理（LoginRecovery）----
let (dead, deadResult) = await scenario([.status(401), .status(401)])
check("全部入口 401：清钥匙串一次、标记重新验证，不再静默重登", !deadResult && dead.refreshToken == nil && Keychain.token == nil && Keychain.cleared == 1 && dead.reverify && dead.loginCalls == 0)
let (remoteGone, _) = await scenario([.unavailable, .status(401)], targets: ["https://core.example", "http://127.0.0.1:8765"], boundLocal: true)
check("云端连不上、只有本机核 401（已绑定本机）：不算令牌作废，令牌留着，走本机免登录", remoteGone.refreshToken != nil && Keychain.token != nil && !remoteGone.reverify && remoteGone.loginCalls == 1)
let (soloDead, soloDeadResult) = await scenario([.status(401)], targets: ["http://127.0.0.1:8765"], boundLocal: true)
check("只连本机核而它 401：令牌作废，清掉并标记重新验证", !soloDeadResult && soloDead.refreshToken == nil && Keychain.token == nil && soloDead.reverify && soloDead.loginCalls == 0)
let (remoteDead, _) = await scenario([.status(403), .unavailable], targets: ["https://core.example", "http://127.0.0.1:8765"])
check("云端明确拒绝、本机核连不上：令牌作废", remoteDead.refreshToken == nil && Keychain.token == nil && remoteDead.reverify)
let (remoteDead2, remoteDead2Result) = await scenario([.status(401), .status(401)], targets: ["https://core.example", "http://127.0.0.1:8765"])
check("云端和本机核都 401：令牌作废（云端的拒绝算数）", !remoteDead2Result && remoteDead2.refreshToken == nil && remoteDead2.reverify && remoteDead2.loginCalls == 0)
let (limited, limitedResult) = await scenario([.tooMany, .lanOnly])
check("太频繁 / 只允许局域网：没有拒绝令牌的结论，不清令牌、不重新登录", !limitedResult && limited.refreshToken != nil && Keychain.token != nil && !limited.reverify && limited.loginCalls == 0 && limited.loginIssue == "lan_only")
let (netDown, _) = await scenario([.unavailable])
check("纯断网不清令牌", netDown.refreshToken != nil && Keychain.token != nil && !netDown.reverify)
let (okAfter401, okAfter401Result) = await scenario([.status(401), .ok], targets: ["https://a.example", "https://b.example"])
check("第一个入口 401、第二个换到新令牌：不清令牌", okAfter401Result && okAfter401.reverify == false && Keychain.cleared == 0)
CoreHTTP.replies = [.ok]; CoreHTTP.calls = []; Store.firstOpenPending = false; Store.boundLocal = false
let saved = Harness(); saved.refreshToken = nil; saved.targets = ["saved"]
let savedResult = await saved.refresh()
check("内存无令牌时读取持久化令牌", savedResult && saved.applied != nil && saved.loginCalls == 0)
Keychain.token = nil; Store.firstOpenPending = false; Store.boundLocal = false
let fresh = Harness(); fresh.refreshToken = nil
let freshResult = await fresh.refresh()
check("没有保存令牌时进入重新验证而非静默重登", !freshResult && fresh.reverify && fresh.loginCalls == 0)
Store.firstOpenPending = true
let pending = Harness(); pending.refreshToken = nil
let pendingResult = await pending.refresh()
check("首启试连（firstOpenPending）走 autoLogin", pendingResult && pending.loginCalls == 1)
print(failures == 0 ? "ALL PASS" : "\(failures) FAILED")
exit(failures == 0 ? 0 : 1)
'''
pathlib.Path(sys.argv[2]).write_text(prefix + method + suffix)
PY
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -swift-version 5 ${ARGS[@]+"${ARGS[@]}"} "$OUT/main.swift" -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/LoginRecovery.swift)
"$OUT/run"

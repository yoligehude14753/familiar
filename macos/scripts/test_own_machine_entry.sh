#!/bin/bash
# OwnMachineEntry.swift 的回归测试：接管授权、接管后连接顺序（剔除出厂地址、上次成功在前、中继在后、去重）、save/load/markReachable 往返。
# 跑法：bash macos/scripts/test_own_machine_entry.sh；需要 Command Line Tools 的 swiftc。编译产物在 $TMPDIR/pam-test-own-machine-entry.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-own-machine-entry.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import CryptoKit
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
let A = OwnMachineEntry.self
// 生产名册判定与真实的迁移逻辑共用。旧凭据读取必须在临时 HOME 中禁用。
SecretFile.homeOverride = CommandLine.arguments[1]
KeychainGate.loginKeychainProbe = { false }
LegacyKeychain.readOne = { _ in fatalError("不应访问旧钥匙串") }
LegacyKeychain.readAll = { _ in fatalError("不应访问凭据库") }
let m0 = AdoptedMachine(hostId: "abcdefghijklmnop", corePub: "pub", relayURL: "https://relay.example.com/", coreId: "core-1", adoptedAt: 1, lastOkURL: nil)
// 连接顺序
let heyi = "http://10.10.11.198:18810", cf = "https://familiar.yoliyoli.uk", edge = "https://familiar.203-0-113-7.sslip.io:8443"
let boot = [heyi, cf, edge]
let lan = "http://192.168.1.5:18810", ts = "http://100.70.1.2:18810"
let roster = [RosterEntry(core_id: "core-1", url: ts, priority: 1), RosterEntry(core_id: "core-1", url: lan, priority: 0),
              RosterEntry(core_id: "bootstrap-0", url: cf + "/", priority: 2), RosterEntry(core_id: "core-1", url: heyi, priority: 3)]
var m = m0; m.lastOkURL = ts
let plan = A.connectionPlan(adopted: m, roster: roster, bootstrap: boot)
eq(plan.map(\.url), [ts, lan, "https://relay.example.com/h/abcdefghijklmnop"], "上次成功在前、名册按 priority、中继最后、出厂剔除、去重")
eq(plan.contains { boot.contains($0.url) || $0.url.hasPrefix(cf) }, false, "不含任何出厂地址")
eq(plan.last?.kind, "relay", "中继条目 kind")
eq(plan.map(\.priority), [-1, 0, 2], "lastOk 为名册最小 -1、名册保持原 priority、中继为最大 +1（ts 已由 lastOk 占位去重）")
// 去重：lastOk 与名册只差大小写/末尾斜杠、名册里已有中继地址，都只出现一次
let relayU = "https://relay.example.com/h/abcdefghijklmnop"
var mDup = m0; mDup.lastOkURL = "HTTP://192.168.1.5:18810/"
let dup = A.connectionPlan(adopted: mDup, roster: [RosterEntry(core_id: "core-1", url: lan, priority: 0), RosterEntry(core_id: "core-1", url: relayU + "/", priority: 1)], bootstrap: boot)
eq(dup.count, 2, "大小写/末尾斜杠/中继重复都去重")
eq(dup.first?.url, "HTTP://192.168.1.5:18810/", "去重保留排在前面的 lastOk")
let mOnlyRelay = A.connectionPlan(adopted: m0, roster: [RosterEntry(core_id: "bootstrap-0", url: heyi, priority: 0)], bootstrap: boot)
eq(mOnlyRelay.map(\.url), ["https://relay.example.com/h/abcdefghijklmnop"], "名册全是出厂：只剩中继")
var mBoot = m0; mBoot.lastOkURL = heyi
eq(A.connectionPlan(adopted: mBoot, roster: [], bootstrap: boot).map(\.url), ["https://relay.example.com/h/abcdefghijklmnop"], "上次成功是出厂地址也剔除")
eq(A.connectionPlan(adopted: nil, roster: roster, bootstrap: boot), roster, "没接管：原样")
eq(A.allowsLocalCore(adopted: m0), false, "接管远端不拉本地核")
eq(ShellBinding().ownsLocalCore, false, "无绑定不能授权启动本机核")
// 持久化往返（独立 suite）
let suite = "dev.yoli.pam.test.ownmachine." + UUID().uuidString
let d = UserDefaults(suiteName: suite)!
d.removePersistentDomain(forName: suite)
eq(A.load(d), nil, "空 suite")
A.markReachable(url: ts, d); eq(A.load(d), nil, "没接管时 markReachable 不写")
A.save(m0, d); eq(A.load(d), m0, "save/load")
A.markReachable(url: lan, d); eq(A.load(d)?.lastOkURL, lan, "markReachable 记下地址")
eq(A.load(d)?.hostId, m0.hostId, "其他字段不变")
d.removePersistentDomain(forName: suite)
// 情况 D 独立本机核
A.adoptSolo(url: "http://127.0.0.1:18820", d); eq(A.load(d)?.hostId, A.soloHostID, "独立本机核记成已接管")
eq(A.load(d)?.lastOkURL, "http://127.0.0.1:18820", "独立本机核：只记本机地址")
eq(A.connectionPlan(adopted: A.load(d), roster: [], bootstrap: []).map(\.url), ["http://127.0.0.1:18820"], "独立本机核：连接顺序只有它，没有中继")
eq(A.allowsLocalCore(adopted: A.load(d)), true, "mac-solo 允许自愈")
let dataDir = URL(fileURLWithPath: SecretFile.home).appendingPathComponent(".pam-solo")
func restore() -> ShellBinding.Startup { ShellBinding.restore(defaults: d, bundleID: suite, dataDir: dataDir) }
eq(restore(), .unconfigured, "只有接管记录不能启动")
eq(SecretSession.setToken("test-refresh", bundleID: suite), true, "写入测试令牌")
eq(restore(), .unconfigured, "缺失本机数据不能启动")
try FileManager.default.createDirectory(at: dataDir, withIntermediateDirectories: true)
eq(restore(), .unconfigured, "空目录缺身份私钥不能启动")
let soloKey = Curve25519.KeyAgreement.PrivateKey()
let soloPub = soloKey.publicKey.rawRepresentation.base64EncodedString()
    .replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
    .trimmingCharacters(in: CharacterSet(charactersIn: "="))
let keysDir = dataDir.appendingPathComponent("keys")
try FileManager.default.createDirectory(at: keysDir, withIntermediateDirectories: true)
try soloKey.rawRepresentation.write(to: keysDir.appendingPathComponent("noise.key"))
d.set(soloPub, forKey: "core_pub")
eq(restore(), .local, "旧版 mac-solo 记录迁入后可恢复本机核")
eq(ShellBinding.current.ownsLocalCore, true, "完整本机绑定有自愈权限")
eq(A.load(d), nil, "已删除旧接管记录")
eq(A.load()?.hostId, A.soloHostID, "默认入口从绑定快照取接管记录")
eq(ShellBinding.update(refresh: "test-remote", replace: true) { $0 = ShellBinding(adopted: m0) }, true, "切换到远端")
eq(restore(), .remote, "仅有中继时远端接管也能恢复")
eq(ShellBinding.current.base, relayU, "没有直连路线时使用中继")
eq(ShellBinding.current.ownsLocalCore, false, "残留本机目录不能给远端接管授权")
A.markReachable(base: lan, hostId: "aaaaaaaaaaaaaaaa")
eq(A.load()?.lastOkURL, nil, "不记其他主机的地址")
A.markReachable(base: lan, hostId: m0.hostId)
eq(restore(), .remote, "记住直连路线后仍恢复远端")
eq(A.load()?.lastOkURL, lan, "正确的主机地址已写入快照")
// 启动判定 / 外部绑定 / 可恢复凭据（撞上 hotfix 的 mac-solo / device_secret / 外部绑定隔离）
let solo = AdoptedMachine(hostId: A.soloHostID, corePub: "", relayURL: "", coreId: A.soloHostID, adoptedAt: 1, lastOkURL: "http://127.0.0.1:18820")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil, bootstrap: []), true, "全空 → 首次")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil, hasDeviceSecret: true), false, "只有 device_secret → 非首次")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: solo, localCorePresent: false), true, "悬挂 mac-solo → 进首启")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: solo, localCorePresent: true), false, "mac-solo 数据还在 → 非首次")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: false), true, "悬挂旧 roster 无凭据 → 启动期清残骸")
eq(A.hasExternalBinding(boundHost: "abcdefghijklmnop", boundLocal: false, rosterURLs: [], hasCustomEntry: false), true, "bound_host 非本机 → 外部绑定")
let external = A.hasExternalBinding(boundHost: m0.hostId, boundLocal: false, rosterURLs: [], hasCustomEntry: false, adopted: solo)
eq(external, true, "v0.6.3 的远端 bound_host 优先于遗留 mac-solo")
eq(A.shouldCleanDanglingStartup(hasSession: true, hasRefreshToken: true, hasRoster: true, adopted: solo,
    localCorePresent: false, hasDeviceSecret: true, hasExternalBinding: external, boundLocal: false), false,
    "删除本机数据和启动项后保留远端凭据")
A.save(m0, d); A.clearLegacySolo(d)
eq(A.load(d), m0, "清理旧本机标记不影响远端接管")
A.save(solo, d); A.clearLegacySolo(d)
eq(A.load(d), nil, "清除旧偏好中的 mac-solo")
eq(A.hasExternalBinding(boundHost: "", boundLocal: false, rosterURLs: ["https://familiar.example.com"], hasCustomEntry: false), true, "外部 roster → 外部绑定")
eq(A.hasExternalBinding(boundHost: "", boundLocal: false, rosterURLs: ["http://127.0.0.1:18820"], hasCustomEntry: false), false, "loopback roster → 非外部绑定")
d.removePersistentDomain(forName: suite)
print(fails == 0 ? "全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
. scripts/lib/clt_overlay.sh
clt_overlay "$OUT"
STUB=scripts/lib/stubs/StoreDeps.swift
swiftc ${ARGS[@]+"${ARGS[@]}"} -module-name PamMac -o "$OUT/run" "$STUB" \
  $(python3 -I scripts/lib/swift_deps.py --stub "$STUB" Sources/PamMac/ShellBinding.swift) "$OUT/main.swift"
HOME="$OUT" CFFIXED_USER_HOME="$OUT" "$OUT/run" "$OUT"

# ── AppState 启动判定接线（静态核对）──
python3 -I - Sources/PamMac/AppState.swift Sources/PamMac/CoreClient.swift Sources/PamMac/WebView.swift <<'PY'
import pathlib, sys
app = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
core = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")
wv = pathlib.Path(sys.argv[3]).read_text(encoding="utf-8")
fails = []
def need(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)
need("let creds = FirstRun.credentialState()" in app and "let hasSession = creds.hasAny" in app
     and "OwnMachineEntry.isFirstRun(hasSession: hasSession" in app
     and "hasDeviceSecret: creds.hasDeviceSecret" in app and "hasExternalBinding: hasExternalBinding" in app,
     "AppState.init 用真实凭据状态（refresh_token / device_secret）判定首次，并传入外部绑定")
need("OwnMachineEntry.shouldCleanDanglingStartup(hasSession: hasSession" in app
     and "hasDeviceSecret: creds.hasDeviceSecret" in app and "hasExternalBinding: hasExternalBinding" in app
     and "OwnMachineEntry.clear()" in app and "Store.forgetCore()" in app
     and "Keychain.clearDanglingCredentialRemnants()" in app,
     "AppState.init 仅在无凭据 / 无外部绑定 / 本机核不在时清理残骸，且不写死 hasSession: false")
need("static func hasExternalBinding() -> Bool" in app and "let hasExternalBinding = Self.hasExternalBinding(binding)" in app
     and "OwnMachineEntry.hasExternalBinding(boundHost: binding.boundHost, boundLocal: binding.boundLocal" in app
     and "rosterURLs: binding.roster.map(" in app and "hasCustomEntry: binding.customEntry != nil" in app
     and "!Store.bootstrap(for: binding).isEmpty || hasExternalBinding(binding)" in app,
     "首启与缺少会话时均读取原始 bound_host / bound_local / roster / custom_entry，并保护 bootstrap")
need("if !creds.hasAny, hasExternalBinding, !cleanFirstRun" in app and "reverify = true" in app,
     "无凭据但有外部绑定 → 进入 reverify，保留 roster / bound_host / core_pub / last_seq / node_id")
need("if FirstRun.credentialState().hasAny" in app and "if Self.hasExternalBinding()" in app,
     "fallbackToBundledFirstOpenForMissingSession 不误杀可恢复凭据或外部绑定")
need('guard let a = o["access_token"] as? String, !a.isEmpty' in core
     and 'let r = o["refresh_token"] as? String, !r.isEmpty' in core,
     "CoreHTTP.parseAuth 拒绝缺失或空串 access_token / refresh_token")
need('guard let access = s["access_token"] as? String, !access.isEmpty' in app
     and 'let refresh = s["refresh_token"] as? String, !refresh.isEmpty' in app,
     "AppState.adoptWebSession 拒绝缺失或空串令牌，避免把有效 session.json 覆写成空令牌")
need("let wantsLocal = soloAdopted || Store.boundLocal" in app and "OwnMachineEntry.allowsLocalCore(adopted: adopted)" in app,
     "startConnection 对 boundLocal / mac-solo 确定性拉起本机核")
need("FirstOpen.relayEntryNeedsSession(hostId: e.hostId" in app and "firstopen.entry 拒绝无会话的中继入口" in app,
     "connectEntryFromWeb 拒绝无会话的中继入口并留在首屏")
need("FirstOpen.relayEntryNeedsSession(hostId: e.host_id" in app,
     "connectEntry 自身也守住中继无会话入口")
need("return ([\"ok\": false, \"error\": \"needs_session\"" in wv,
     "WebView 把明确错误回首屏")
need("why.isUnauthorizedHello, Self.isPureRelayEntry(used)" in app and "dropDeadToken()" in app,
     "AppState 纯中继 hello 令牌被拒清令牌并转 reverify")
sys.exit(1 if fails else 0)
PY

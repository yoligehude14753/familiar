#!/bin/bash
# OwnMachineEntry.swift 的回归测试：首次判定、接管后连接顺序（剔除出厂地址、上次成功在前、中继在后、去重）、save/load/markReachable 往返。
# 跑法：bash macos/scripts/test_own_machine_entry.sh；需要 Command Line Tools 的 swiftc。编译产物在 $TMPDIR/pam-test-own-machine-entry.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-own-machine-entry.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
// RosterEntry 最小替身（同 DesktopCore.swift 签名，kindOf 只保留测试用到的分支）
struct RosterEntry: Codable, Equatable {
    var core_id: String
    var url: String
    var priority: Int
    var kind: String? = nil
    static func isRelay(_ u: String) -> Bool { u.range(of: #"/h/[a-z2-7]{16}/?$"#, options: .regularExpression) != nil }
    static func kindOf(_ u: String) -> String? {
        if isRelay(u) { return "relay" }
        return u.hasPrefix("https") ? "public" : "lan"
    }
    static func isLoopback(_ u: String) -> Bool {
        guard let h = URL(string: u)?.host?.trimmingCharacters(in: CharacterSet(charactersIn: "[]")) else { return false }
        return h == "127.0.0.1" || h == "localhost" || h == "::1"
    }
}
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
let A = OwnMachineEntry.self
// 首次判定
let m0 = AdoptedMachine(hostId: "abcdefghijklmnop", corePub: "pub", relayURL: "https://relay.example.com/", coreId: "core-1", adoptedAt: 1, lastOkURL: nil)
let solo = AdoptedMachine(hostId: A.soloHostID, corePub: "", relayURL: "", coreId: A.soloHostID, adoptedAt: 1, lastOkURL: "http://127.0.0.1:18820")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil), true, "四项都没有：首次")
eq(A.isFirstRun(hasSession: true, hasRefreshToken: false, hasRoster: false, adopted: nil), false, "有会话")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: true, hasRoster: false, adopted: nil), false, "有刷新令牌")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil), true, "公开包只剩悬挂的旧 roster、无凭据且本机核不在：干净首次态")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: true), false, "本机核数据 / plist 还在：老用户不算首次")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: m0), false, "接管过外部自有机器")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: solo, localCorePresent: false), true, "悬挂 mac-solo（无 token 且无 .pam-solo / plist）：进首启")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: solo, localCorePresent: true), false, "mac-solo 老用户数据目录 / plist 还在：保持非首次")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: true, hasRoster: true, adopted: solo, localCorePresent: false), false, "有刷新令牌的老用户绝不被误退首启（即使 mac-solo 数据被清）")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil, bootstrap: ["https://familiar.example"]), false, "内部包（有出厂入口）不进首次页")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil, bootstrap: []), true, "公开包（出厂入口为空）进首次页")
// 启动期静默清理判定：悬挂 mac-solo / 无凭据 roster 残骸要清；老用户 / 外部自有机器 / 本机核还在都不清
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: solo, localCorePresent: false), true, "悬挂 mac-solo：启动期清掉接管记录")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: false), true, "悬挂旧 roster 无凭据：启动期清掉残骸")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: true), false, "本机核还在：不清")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: true, hasRoster: true, adopted: solo, localCorePresent: false), false, "有刷新令牌：老用户不清")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: m0, localCorePresent: false), false, "外部自有机器接管记录：不当本机残骸清")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil, localCorePresent: false), false, "本来全空就在首启，无需清理")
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
eq(A.allowsLocalCore(adopted: m0), false, "接管外部远端机器后不拉本地核")
eq(A.allowsLocalCore(adopted: nil), true, "没接管可拉本地核")
eq(A.allowsLocalCore(adopted: solo), true, "本机核 mac-solo 允许拉起本地核（不再被 allowsLocalCore 拦死）")

// ── 启动判定三场景：仅 device_secret / 无凭据有外部绑定 / 纯本机残骸清理 ──
// 1) 仅 device_secret（无 refresh_token）是可恢复凭据（契约 2 的 4401 回退），绝不能判首次或清残骸
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil, hasDeviceSecret: true), false,
   "仅 device_secret：有可恢复凭据，非首次")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: false, hasDeviceSecret: true), false,
   "仅 device_secret + 悬挂本机 roster：保留配置，非首次")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: false, hasDeviceSecret: true), false,
   "仅 device_secret：启动期不清理 roster / 不触发 forgetCore")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: solo, localCorePresent: false, hasDeviceSecret: true), false,
   "仅 device_secret + 悬挂 mac-solo：不清接管记录")

// 2) 无凭据但存在外部绑定（bound_host 非仅本机 / 外部 roster / 自选入口）：非首次、不清理，交给 reverify 保留配置
eq(A.hasExternalBinding(boundHost: "abcdefghijklmnop", boundLocal: false, rosterURLs: [], hasCustomEntry: false), true,
   "bound_host 非空且非本机绑定 → 外部绑定")
eq(A.hasExternalBinding(boundHost: "abcdefghijklmnop", boundLocal: true, rosterURLs: [], hasCustomEntry: false), false,
   "bound_host 仅本机绑定（bound_local=true）→ 不算外部绑定")
eq(A.hasExternalBinding(boundHost: "", boundLocal: false, rosterURLs: ["https://familiar.example.com"], hasCustomEntry: false), true,
   "roster 含非 loopback 入口 → 外部绑定")
eq(A.hasExternalBinding(boundHost: "", boundLocal: false, rosterURLs: ["http://127.0.0.1:18820", "http://localhost:18820", "http://[::1]:18820"], hasCustomEntry: false), false,
   "roster 全是 loopback → 不算外部绑定")
eq(A.hasExternalBinding(boundHost: "", boundLocal: false, rosterURLs: [], hasCustomEntry: true), true,
   "自选入口非空 → 外部绑定")
let extBound = A.hasExternalBinding(boundHost: "abcdefghijklmnop", boundLocal: false, rosterURLs: [], hasCustomEntry: false)
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil, localCorePresent: false, hasExternalBinding: extBound), false,
   "无凭据 + 外部 bound_host → 非首次（保留配置等 reverify）")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: false, hasExternalBinding: extBound), false,
   "无凭据 + 外部 bound_host → 启动期不清理")
let extRoster = A.hasExternalBinding(boundHost: "", boundLocal: false, rosterURLs: ["https://familiar.example.com"], hasCustomEntry: false)
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: false, hasExternalBinding: extRoster), false,
   "无凭据 + 外部 roster → 非首次（不误杀外部绑定）")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: false, hasExternalBinding: extRoster), false,
   "无凭据 + 外部 roster → 启动期不清理")

// 3) 纯本机残骸（无凭据、仅 loopback roster / bound_local、无外部绑定、本机核不在）：仍能自愈清理
let localBound = A.hasExternalBinding(boundHost: "mac-local-host", boundLocal: true,
                                      rosterURLs: ["http://127.0.0.1:18820", "http://localhost:18820"], hasCustomEntry: false)
eq(localBound, false, "纯本机残骸：bound_local + loopback roster → 无外部绑定")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: false, hasExternalBinding: localBound), true,
   "纯本机残骸 → 首次分流")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: false, hasExternalBinding: localBound), true,
   "纯本机残骸 → 启动期清理残骸")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: solo, localCorePresent: false, hasExternalBinding: localBound), true,
   "纯本机 mac-solo 悬挂记录 → 首次分流")
eq(A.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: solo, localCorePresent: false, hasExternalBinding: localBound), true,
   "纯本机 mac-solo 悬挂记录 → 启动期清理")

// 持久化往返（独立 suite）
let suite = "dev.yoli.pam.test.ownmachine.\(getpid())"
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
eq(A.allowsLocalCore(adopted: A.load(d)), true, "独立本机核 mac-solo：允许 SoloCore 启动 / 自愈")
d.removePersistentDomain(forName: suite)
print(fails == 0 ? "全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/OwnMachineEntry.swift) "$OUT/main.swift"
mkdir -p "$OUT/home"
HOME="$OUT/home" CFFIXED_USER_HOME="$OUT/home" "$OUT/run"

# ── AppState 启动判定接线（静态核对）──
python3 -I - Sources/PamMac/AppState.swift Sources/PamMac/CoreClient.swift <<'PY'
import pathlib, sys
app = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
core = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")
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
need("static func hasExternalBinding() -> Bool" in app
     and "OwnMachineEntry.hasExternalBinding(boundHost: Store.boundHost, boundLocal: Store.boundLocal" in app
     and "hasCustomEntry: Store.customEntry != nil" in app,
     "AppState.hasExternalBinding 读取 bound_host / bound_local / roster / custom_entry")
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
sys.exit(1 if fails else 0)
PY

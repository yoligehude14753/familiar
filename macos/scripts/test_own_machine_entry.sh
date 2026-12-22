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
}
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
let A = OwnMachineEntry.self
// 首次判定
let m0 = AdoptedMachine(hostId: "abcdefghijklmnop", corePub: "pub", relayURL: "https://relay.example.com/", coreId: "core-1", adoptedAt: 1, lastOkURL: nil)
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil), true, "四项都没有：首次")
eq(A.isFirstRun(hasSession: true, hasRefreshToken: false, hasRoster: false, adopted: nil), false, "有会话")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: true, hasRoster: false, adopted: nil), false, "有刷新令牌")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil), false, "有名册")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: m0), false, "接管过")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil, bootstrap: ["https://familiar.example"]), false, "内部包（有出厂入口）不进首次页")
eq(A.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil, bootstrap: []), true, "公开包（出厂入口为空）进首次页")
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
eq(A.allowsLocalCore(adopted: m0), false, "接管后不拉本地核"); eq(A.allowsLocalCore(adopted: nil), true, "没接管可拉本地核")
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
eq(A.allowsLocalCore(adopted: A.load(d)), false, "独立本机核：不再拉 HA 本地核")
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
"$OUT/run"

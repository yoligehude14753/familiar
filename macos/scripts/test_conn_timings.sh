#!/bin/bash
# ConnTimings.swift 的回归测试：握手上限（局域网 6 s、其余 20 s）、重连退避（0.5 起 ×2、封顶 15 s 一直 15 s、抖动只缩短、版本对不上 60 s）、
# 并发第二次尝试选哪条（EntryRace.alternate）、最近成功入口缓存（RouteStats.lastGood）的写入与作废、本机地址变化判定。
# 只覆盖纯逻辑；AppState.connectOnce 的赛跑编排依赖整个 App，由 CI 的 swift build 编译把关。
# 跑法：bash macos/scripts/test_conn_timings.sh；需要 Command Line Tools 的 swiftc。编译产物在 $TMPDIR/pam-test-conn-timings.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-conn-timings.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
func near(_ a: Double, _ b: Double, _ what: String) { if abs(a - b) > 1e-9 { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
let lan = "http://10.10.11.198:18810", lan2 = "http://192.168.199.118:18810", ts = "http://100.87.251.9:18810", cf = "https://familiar.yoliyoli.uk"
let edge = "https://familiar.203-0-113-7.sslip.io:8443", relay = "https://relay.yoliyoli.uk/h/egkcnouvxxqy3fjy"

// 握手上限
for u in [lan, lan2, "http://127.0.0.1:18810", "http://localhost:18810", "http://172.16.0.5:1", "http://172.31.9.9:1"] { near(ConnTimings.helloTimeout(u), 6, "局域网 6 s：\(u)") }
for u in [ts, cf, edge, relay, "http://172.32.0.1:1", "http://8.8.8.8:80", "http://100.64.0.1:1"] { near(ConnTimings.helloTimeout(u), 20, "其余 20 s：\(u)") }

// 重连退避：连续没连上 1…12 次 = 0.5, 1, 2, 4, 8, 15, 15 …（rnd = 0 不缩短）；不再有 60 s
let seq = (1...12).map { ConnTimings.reconnectDelay(failures: $0, justDropped: false, rnd: 0) }
eq(seq, [0.5, 1, 2, 4, 8, 15, 15, 15, 15, 15, 15, 15], "退避序列封顶 15 s 一直是 15 s")
eq(ConnTimings.reconnectDelay(failures: 1000, justDropped: false, rnd: 0), 15, "失败很多次仍是 15 s")
eq(seq.max()! <= 15, true, "任何失败次数都不超过 15 s")
// 抖动只缩短，最多 25%
for f in 1...12 {
    let hi = ConnTimings.reconnectDelay(failures: f, justDropped: false, rnd: 0), lo = ConnTimings.reconnectDelay(failures: f, justDropped: false, rnd: 1)
    near(lo, hi * 0.75, "failures=\(f) 抖动下限 75%")
    for r in stride(from: 0.0, through: 1.0, by: 0.1) {
        let d = ConnTimings.reconnectDelay(failures: f, justDropped: false, rnd: r)
        eq(d <= hi + 1e-12 && d >= lo - 1e-12, true, "failures=\(f) rnd=\(r) 在 [下限, 上限] 内")
    }
}
near(ConnTimings.reconnectDelay(failures: 1, justDropped: false, rnd: -5), 0.5, "rnd 越界按 0")
near(ConnTimings.reconnectDelay(failures: 1, justDropped: false, rnd: 9), 0.375, "rnd 越界按 1")
// 连上过又断开：第一次立即重连、之后 0.5 s；版本对不上 60 s
near(ConnTimings.reconnectDelay(failures: 0, justDropped: false, rnd: 0.5), 0, "没失败没断开：立即")
near(ConnTimings.reconnectDelay(failures: 0, justDropped: true, rnd: 0.5), 0, "连上过又断开：立即重连（唯一的快速路径）")
near(ConnTimings.reconnectDelay(failures: 11, justDropped: false, versionHold: true, rnd: 1), 60, "版本对不上：60 s 不抖动")
near(ConnTimings.reconnectDelay(failures: 3, justDropped: false, versionHold: false, rnd: 0), 2, "没版本问题：不放慢")
// S03-F1：health 通、hello 一直失败（握手前失败只加 failures）：连续 5 次后的等待单调不减且第 5 次 ≥ 4 s，不再每 0.5 s 一次
let handshake = (1...5).map { ConnTimings.reconnectDelay(failures: $0, justDropped: false, rnd: 0) }
eq(handshake == handshake.sorted(), true, "握手前连续失败：等待单调不减")
eq(handshake[4] >= 4, true, "握手前第 5 次失败：至少等 4 s")
// 默认随机参数也在范围里
for _ in 0..<200 { let d = ConnTimings.reconnectDelay(failures: 6, justDropped: false); eq(d >= 11.25 - 1e-9 && d <= 15 + 1e-9, true, "默认随机在 [11.25, 15]") }

// 本机地址变化
eq(ConnTimings.addressChanged(prev: nil, now: "en0=10.0.0.2"), false, "还没记录")
eq(ConnTimings.addressChanged(prev: "en0=10.0.0.2", now: "en0=10.0.0.2"), false, "没变")
eq(ConnTimings.addressChanged(prev: "en0=10.0.0.2", now: "en0=192.168.1.9"), true, "换了子网")
eq(ConnTimings.addressChanged(prev: "en0=10.0.0.2", now: ""), false, "没地址是断网，由路径状态管")
eq(ConnTimings.addressChanged(prev: "", now: "en0=10.0.0.2"), false, "从断网回来不算地址变（路径状态管）")
let sig = ConnTimings.ipv4Signature(); eq(sig.contains("lo0"), false, "回环不计入")
eq(ConnTimings.ipv4Signature(), sig, "同一时刻两次读取一致")

// 并发第二次尝试选哪条
let urls = [lan, ts, cf, edge, relay], kinds: [String?] = ["lan", "tailscale", "cf", "edge", "relay"]
var s = RouteStats()
eq(EntryRace.alternate(primary: lan, urls: urls, kinds: kinds, stats: s), 1, "没量过：按档位，lan 之后是 tailscale（同档按名册序）")
eq(EntryRace.alternate(primary: ts, urls: urls, kinds: kinds, stats: s), 0, "首选 tailscale：备选取局域网（0 档）")
eq(EntryRace.alternate(primary: lan, urls: [lan], kinds: ["lan"], stats: s), nil, "名册只有一条：没有备选")
eq(EntryRace.alternate(primary: lan, urls: [], kinds: [], stats: s), nil, "名册空：没有备选")
eq(EntryRace.alternate(primary: "http://x:1", urls: urls, kinds: kinds, stats: s), 0, "首选不在名册里：从全名册选")
s.ok(cf, rtt: 0.05); s.ok(edge, rtt: 0.9)
eq(EntryRace.alternate(primary: ts, urls: urls, kinds: kinds, stats: s), 0, "档位优先于代价：局域网仍排前")
eq(EntryRace.alternate(primary: lan, urls: [lan, cf, edge], kinds: ["lan", "cf", "edge"], stats: s), 1, "同档取代价低的")
s.fail(lan)
eq(EntryRace.alternate(primary: ts, urls: urls, kinds: kinds, stats: s), 2, "刚失败的（skip）排到最后：不选局域网，选 cf")
s = RouteStats()
s.handshakeFail(ts); s.handshakeFail(ts)
eq(s.demoted(ts), true, "握手连续失败两次降档")
eq(EntryRace.alternate(primary: lan, urls: [lan, ts, relay], kinds: ["lan", "tailscale", "relay"], stats: s), 2, "降档的排在中继之后：降档入口不选")
s = RouteStats(); s.fail(lan); s.fail(ts); s.fail(cf)
eq(EntryRace.alternate(primary: edge, urls: urls, kinds: kinds, stats: s), 4, "没失败过的（中继）排在刚失败的前面")
eq(EntryRace.alternate(primary: edge, urls: [lan, ts, cf, edge], kinds: ["lan", "tailscale", "cf", "edge"], stats: s), 0, "备选全都刚失败：仍选一条（可能刚恢复），按档位")

// 最近成功入口缓存
var clock = Date(timeIntervalSince1970: 1_000_000)
let m = RouteStats(now: { clock })
eq(m.lastGood == nil, true, "没连过：没有缓存")
m.ok(cf, rtt: 0.1); eq(m.lastGood == nil, true, "health 通不算（要 hello_ok）")
m.handshakeOk(cf); eq(m.lastGood, cf, "hello_ok 记下")
m.handshakeOk(ts); eq(m.lastGood, ts, "换一条 hello_ok：以最近一次为准")
m.fail(cf); eq(m.lastGood, ts, "别的入口失败不影响")
m.fail(ts); eq(m.lastGood == nil, true, "这条失败（心跳超时 / 连着时断开）作废")
m.handshakeOk(edge); m.handshakeFail(edge); eq(m.lastGood == nil, true, "握手不通作废")
m.handshakeOk(edge); m.echo(edge, rtt: 30); eq(m.lastGood == nil, true, "回音慢到算失败：作废")
m.handshakeOk(edge); m.echo(edge, rtt: 0.2); eq(m.lastGood, edge, "回音正常：保留")
m.clear(); eq(m.lastGood == nil, true, "网络变化 clear：作废")
m.handshakeOk(relay); m.holdForRestart(); m.fail(relay); m.handshakeFail(relay)
eq(m.lastGood, relay, "Core 说了要重启：入口不通不是入口坏，缓存保留")
clock = clock.addingTimeInterval(RouteStats.restartHold + 1); m.fail(relay)
eq(m.lastGood == nil, true, "重启保护过期后失败：作废")
m.handshakeOk(lan); m.clearDemoted(); eq(m.lastGood, lan, "clearDemoted 不动缓存")

if fails > 0 { print("\(fails) 项失败"); exit(1) }
print("OK")
MAIN
CLT="$(xcode-select -p)"
ARGS=()
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/EntryHealth.swift Sources/PamMac/DisconnectReason.swift Sources/PamMac/ConnTimings.swift) "$OUT/main.swift"
"$OUT/run"

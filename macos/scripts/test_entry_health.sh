#!/bin/bash
# EntryHealth.swift 的回归测试：不在家时（局域网不通、tailscale 心跳超时）页面候选不含中继和局域网；选路按入口质量（RouteStats）、连着时换不换（shouldSwitch）；
# 换线上限跟 Core 下发（RouteConfig）；长连接存活判定（PingLiveness）：回音慢不等于断、被挂起（合盖 / 主线程被占）后醒来不误判。
# 跑法：bash macos/scripts/test_entry_health.sh；需要 Command Line Tools 的 swiftc。编译产物在 $TMPDIR/pam-test-entry-health.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-entry-health.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
let lan = "http://10.10.11.198:18810", ts = "http://100.87.251.9:18810", cf = "https://familiar.yoliyoli.uk"
let edge = "https://familiar.203-0-113-7.sslip.io:8443", relay = "https://relay.yoliyoli.uk/h/egkcnouvxxqy3fjy"
let roster = [lan, ts, cf, edge, relay]
// 页面候选
eq(FrontEntries.candidates(active: ts, roster: roster, onLocal: false), [ts + "/", cf + "/", edge + "/"], "连 tailscale：不再试局域网和中继")
eq(FrontEntries.candidates(active: relay, roster: roster, onLocal: false), [cf + "/", edge + "/"], "连中继：中继不托管页面，直接公网")
eq(FrontEntries.candidates(active: cf, roster: roster, onLocal: false), [cf + "/", edge + "/"], "连 CF")
eq(FrontEntries.candidates(active: "http://127.0.0.1:18810", roster: roster, onLocal: true), ["http://127.0.0.1:18810/"], "本地核只用本地核")
// 页面加载好之后原生换入口（0.3.9.1 M1：局域网 ↔ 公网来回切时整页重载、回到主聊天）
eq(FrontEntries.shouldMovePage(loadedLocal: false, targetLocal: false, loadedAlive: true), false, "同一台云端 Core 换入口、页面所在入口还通：不重载")
eq(FrontEntries.shouldMovePage(loadedLocal: false, targetLocal: false, loadedAlive: false), true, "页面所在入口不通了：换")
eq(FrontEntries.shouldMovePage(loadedLocal: false, targetLocal: true, loadedAlive: true), true, "换到本地核（令牌不同）：换")
eq(FrontEntries.shouldMovePage(loadedLocal: true, targetLocal: false, loadedAlive: true), true, "从本地核回云端：换")
eq(FrontEntries.settleSeconds >= 10, true, "换页前先等入口稳定")
eq(FrontEntries.carryRoute(from: URL(string: lan + "/#/settings/permissions"), to: cf + "/"), cf + "/#/settings/permissions", "带上设置页路由")
eq(FrontEntries.carryRoute(from: URL(string: lan + "/#/chat?s=s_1"), to: cf + "/"), cf + "/#/chat?s=s_1", "带上旁聊路由")
eq(FrontEntries.carryRoute(from: URL(string: lan + "/"), to: cf + "/"), cf + "/", "没有路由")
eq(FrontEntries.carryRoute(from: URL(string: "about:blank"), to: cf + "/"), cf + "/", "兜底页不带")
eq(FrontEntries.carryRoute(from: nil, to: cf + "/"), cf + "/", "第一次加载")
// 入口质量 RouteStats：代价 = 延迟 + 失败率 × 8 s
let st = RouteStats()
eq(st.cost(ts) == nil, true, "没量过：没有代价")
st.ok(ts, rtt: 1); eq(st.cost(ts), 1, "成功一次：只有延迟")
st.fail(ts); eq(st.cost(ts), 1 + 0.25 * 8, "心跳超时一次：失败率 1/4"); eq(st.skip(ts), true, "刚失败：这一档没探通时不等它")
st.ok(ts); eq(st.skip(ts), false, "又成功了"); eq(st.cost(ts), 1 + 0.1875 * 8, "失败率衰减")
st.clear(); eq(st.cost(ts) == nil, true, "网络变了清空")
st.ok(ts, rtt: 0.1); st.echo(ts, rtt: 5); eq(st.failRate(ts), 0.25, "心跳往返比探测超时（http 3 s）还慢：算失败")
st.echo(ts, rtt: 0.2); eq(st.failRate(ts), 0.1875, "心跳正常：算成功")
st.echo(cf, rtt: 5); eq(st.failRate(cf), 0, "https 探测超时 8 s：5 s 的回音不算失败")
// 选路 RoutePick：假探测（秒数, 通不通），没列的永远不回
let kinds = ["lan", "tailscale", "public", "public", "relay"]
func fake(_ plan: [String: (Double, Bool)]) -> @Sendable (String) async -> Bool {
  { u in
    guard let p = plan[u] else { try? await Task.sleep(nanoseconds: 60_000_000_000); return false }
    try? await Task.sleep(nanoseconds: UInt64(p.0 * 1e9)); return p.1
  }
}
func pick(_ urls: [String], _ k: [String?], _ plan: [String: (Double, Bool)], _ mem: RouteStats = RouteStats(), settle: Double = 0.08) async -> (String?, Double) {
  let t = Date(); let i = await RoutePick.pick(urls, kinds: k, stats: mem, lanWait: 0.15, settle: settle, probe: fake(plan))
  return (i.map { urls[$0] }, Date().timeIntervalSince(t))
}
var (hit, sec) = await pick(roster, kinds, [lan: (0.02, true), cf: (0, true), relay: (0, true)])
eq(hit, lan, "在家：局域网通就用"); eq(sec < 0.14, true, "在家：不等公网")
(hit, sec) = await pick(roster, kinds, [cf: (0.01, true), edge: (0.04, true), relay: (0, true)])
eq(hit, cf, "在外面：公网，同档都没量过时先回的（edge 在 settle 内回来但更慢）"); eq(sec >= 0.14 && sec < 0.6, true, "在外面：只多等局域网 0.15 s，不等 tailnet 超时（\(sec)）")
(hit, _) = await pick([ts, cf], ["tailscale", "public"], [ts: (0.12, true), cf: (0.01, true)])
eq(hit, cf, "tailnet 走中转慢：用公网")
(hit, _) = await pick([ts, cf], ["tailscale", "public"], [ts: (0.005, true), cf: (0.06, true)])
eq(hit, ts, "tailnet 直连快：用 tailnet")
(hit, _) = await pick([cf, edge, relay], ["public", "public", "relay"], [cf: (0.005, false), edge: (0.01, false), relay: (0, true)])
eq(hit, relay, "公网都不通才用中继")
(hit, _) = await pick([cf, relay], ["public", "relay"], [cf: (0.005, false), relay: (0.005, false)])
eq(hit, nil, "都不通")
let mem = RouteStats(); mem.fail(lan); mem.fail(ts)
(hit, sec) = await pick(roster, kinds, [cf: (0.005, true), relay: (0, true)], mem)
eq(hit, cf, "失败过：照常选公网"); eq(sec < 0.12, true, "刚失败过的局域网不再等（\(sec)）")
let mem2 = RouteStats()
(hit, _) = await pick([lan, cf], ["lan", "public"], [lan: (0.25, false), cf: (0.005, true)], mem2)
try? await Task.sleep(nanoseconds: 200_000_000)
eq(mem2.skip(lan), true, "选完后没回的探测照样记进质量")
// 11-11 现场：Cloudflare 一半超时但先回，edge 一向稳、刚断过一次、晚到 60 ms：仍选 edge
let mem3 = RouteStats()
for i in 0..<6 { if i % 2 == 0 { mem3.fail(cf) } else { mem3.ok(cf, rtt: 3) } }
for _ in 0..<6 { mem3.ok(edge, rtt: 1) }
mem3.fail(edge)
(hit, _) = await pick([cf, edge], ["public", "public"], [cf: (0.005, true), edge: (0.06, true)], mem3, settle: 0.3)
eq(hit, edge, "不稳的 CF 先回也不选它")
let mem4 = RouteStats(); for _ in 0..<4 { mem4.fail(edge) }; mem4.ok(edge, rtt: 3)
(hit, sec) = await pick([cf, edge], ["public", "public"], [cf: (0.005, true)], mem4, settle: 0.3)
eq(hit, cf, "已知更差的不等"); eq(sec < 0.1, true, "已知更差的不等（\(sec)）")
eq(RoutePick.decide(tiers: [0, 1, 2], cost: [nil, 0.1, 0.05], skip: [false, false, false], done: [nil, true, true], settled: false, lanOpen: true), RoutePick.wait, "局域网等待期内不选公网")
eq(RoutePick.decide(tiers: [1, 1, 1], cost: [7, 1, nil], skip: [false, false, false], done: [true, nil, false], settled: false, lanOpen: false), RoutePick.wait, "历史更好的还没回：等 settle")
eq(RoutePick.decide(tiers: [1, 1, 1], cost: [7, 1, nil], skip: [false, false, false], done: [true, nil, false], settled: true, lanOpen: false), 0, "settle 到了：用已回的")
eq(RoutePick.decide(tiers: [0, 1], cost: [9, 1], skip: [true, false], done: [nil, true], settled: false, lanOpen: true), 1, "刚失败的局域网不等")
// 连着时换不换（滞回）
eq(RoutePick.shouldSwitch(curTier: 1, curCost: 1, bestTier: 0, bestCost: 2.5), true, "局域网出现：换")
eq(RoutePick.shouldSwitch(curTier: 1, curCost: 1, bestTier: 0, bestCost: nil), true, "局域网没量过：照旧换")
eq(RoutePick.shouldSwitch(curTier: 1, curCost: 0.061, bestTier: 0, bestCost: 4.593), false, "低档但超过 3 倍且超过 1 s：不换")
eq(RoutePick.shouldSwitch(curTier: 1, curCost: 1, bestTier: 0, bestCost: 5), false, "低档 5 倍、5 s：不换")
eq(RoutePick.shouldSwitch(curTier: 1, curCost: 0.1, bestTier: 0, bestCost: 0.9), true, "9 倍但不到 1 s：换")
eq(RoutePick.shouldSwitch(curTier: 1, curCost: 2, bestTier: 0, bestCost: 5.9), true, "不到 3 倍：换")
eq(RoutePick.shouldSwitch(curTier: 1, curCost: 9, bestTier: 2, bestCost: 0.1), false, "不往中继换")
eq(RoutePick.shouldSwitch(curTier: 1, curCost: 7, bestTier: 1, bestCost: 1.1), true, "同档明显更好：换")
eq(RoutePick.shouldSwitch(curTier: 1, curCost: 1.5, bestTier: 1, bestCost: 0.9), false, "只好一点：不换")
eq(RoutePick.shouldSwitch(curTier: 1, curCost: 1.8, bestTier: 1, bestCost: 0.85), false, "不到 1 s：不换")
// 两次定时之间只看记录（betterKnown）：当前入口明显变差就去比；没量过 / 刚失败的局域网、只是略好的不算
let memB = RouteStats()
memB.ok(cf, rtt: 1.5); memB.ok(edge, rtt: 1); memB.fail(edge); memB.fail(edge)
let bk = { (cur: String, s: RouteStats) in RoutePick.betterKnown(cur: cur, urls: [lan, edge, cf], kinds: ["lan", "public", "public"], stats: s) }
eq(bk(edge, memB), true, "连着的入口代价 ~4.5 s、另一条 1.5 s：去比")
eq(bk(cf, memB), false, "局域网没量过：不探")
memB.fail(lan)
eq(bk(cf, memB), false, "局域网刚失败：不探")
memB.ok(lan, rtt: 0.05)
eq(bk(cf, memB), false, "刚失败过一次：代价 ~6 s，低档也不换")
for _ in 0..<4 { memB.ok(lan, rtt: 0.05) }
eq(bk(cf, memB), true, "局域网稳定通了：去比")
// 探测通、握手连续不通的入口降到最后一档：同一个网络上一直选别的，网络变化或用户点重试才恢复
let mem5 = RouteStats()
mem5.handshakeFail(lan)
(hit, _) = await pick(roster, kinds, [lan: (0.005, true), cf: (0.01, true), relay: (0, true)], mem5)
eq(hit, lan, "握手不通一次：还按原档")
mem5.handshakeFail(lan)
eq(mem5.tier(lan, kind: "lan"), RouteStats.demotedTier, "握手不通两次：降档")
(hit, _) = await pick(roster, kinds, [lan: (0.005, true), cf: (0.01, true), relay: (0, true)], mem5)
eq(hit, cf, "降档后探测照样通也选公网")
eq(RoutePick.shouldSwitch(curTier: mem5.tier(cf, kind: "public"), curCost: mem5.cost(cf), bestTier: mem5.tier(lan, kind: "lan"), bestCost: mem5.cost(lan)), false, "连着公网时不换回降档的局域网")
(hit, _) = await pick([lan, cf], ["lan", "public"], [lan: (0.005, true), cf: (0.005, false)], mem5)
eq(hit, lan, "别的都不通时仍试降档的")
mem5.clearDemoted()
eq(mem5.tier(lan, kind: "lan"), 0, "用户点重试：恢复")
mem5.handshakeFail(lan); mem5.handshakeFail(lan); mem5.clear()
eq(mem5.demoted(lan), false, "网络变化：恢复")
mem5.handshakeFail(lan); mem5.handshakeOk(lan); mem5.handshakeFail(lan)
eq(mem5.demoted(lan), false, "握手通过一次就重新计")
// Core 说 bye（重启 / 停服）后到下次连上之前，断开和握手不通都不记；重连后 started_at 变了也不记（T-384）
var clock = Date(timeIntervalSince1970: 1_000_000)
let mem6 = RouteStats(now: { clock })
mem6.ok(lan, rtt: 0.03); mem6.holdForRestart()
mem6.fail(lan); mem6.handshakeFail(lan); mem6.handshakeFail(lan)
eq(mem6.failRate(lan), 0, "bye 之后：不记失败")
eq(mem6.demoted(lan), false, "bye 之后：不降档")
mem6.handshakeOk(lan); mem6.fail(lan)
eq((mem6.failRate(lan) ?? 0) > 0, true, "重新连上后照常记")
let mem7 = RouteStats(now: { clock })
mem7.holdForRestart(); clock = clock.addingTimeInterval(RouteStats.restartHold + 1); mem7.fail(cf)
eq((mem7.failRate(cf) ?? 0) > 0, true, "说了 bye 却一直没回来：过了窗口照常记")
eq(RouteStats.dropCounts(bye: true, before: 5, after: 5), false, "先说了 bye：不算入口坏")
eq(RouteStats.dropCounts(bye: false, before: 5, after: 9), false, "started_at 变了（Core 重启）：不算")
eq(RouteStats.dropCounts(bye: false, before: 5, after: 5), true, "同一个 Core 进程上断开：算")
eq(RouteStats.dropCounts(bye: false, before: nil, after: 9), true, "老 Core 不带 started_at：照旧算")
// 长连接存活判定（PingLiveness）：按 250 ms 一拍走，rx = 最近一次入站帧
func run(_ live: inout PingLiveness, from: Double, to: Double, rx: Double, probe: Bool = false, uploading: Bool = false) -> (PingLiveness.Action, Double) {
    var t = from, p = probe
    while t < to { t += 0.25; let a = live.step(now: t, lastRx: rx, probe: p, uploading: uploading); p = false; if a != .none { return (a, t) } }
    return (.none, t)
}
do {  // 空闲：25 s 发 ping，等 10 s 没回音才判死（原来 3 s）
    var l = PingLiveness(now: 0)
    var r = run(&l, from: 0, to: 60, rx: 0); eq(r.0, .ping, "空闲发 ping"); eq(r.1, 25, "空闲 25 s 才发")
    r = run(&l, from: 25, to: 34.75, rx: 0); eq(r.0, .none, "回音晚 9 s 多：不断")
    r = run(&l, from: 34.75, to: 60, rx: 0); eq(r.0, .dead(.heartbeatTimeout), "10 s 没回音判死"); eq(r.1 > 35 && r.1 <= 35.5, true, "判死时刻")
}
do {  // 回音到了：接着走下一轮
    var l = PingLiveness(now: 0)
    _ = run(&l, from: 0, to: 60, rx: 0)
    let r = run(&l, from: 25, to: 49, rx: 26); eq(r.0, .none, "有回音不判死")
    eq(run(&l, from: 49, to: 60, rx: 26).0, .ping, "下一轮心跳")
}
do {  // 急探（网络变了 / 唤醒）：5 s
    var l = PingLiveness(now: 0)
    eq(run(&l, from: 0, to: 1, rx: 0, probe: true).0, .ping, "probe 立刻发")
    eq(run(&l, from: 0.25, to: 5, rx: 0).0, .none, "5 s 内不判")
    eq(run(&l, from: 5, to: 9, rx: 0).0, .dead(.heartbeatTimeout), "急探 5 s 判死")
}
do {  // 等回音时被挂起（主线程被大命令占住 / 合盖）：醒来不当场判死，重新等一个窗口；回音到了就没事
    var l = PingLiveness(now: 0)
    _ = run(&l, from: 0, to: 60, rx: 0)                       // 25 s 发了 ping
    eq(l.step(now: 325, lastRx: 0, probe: false, uploading: false), .none, "挂起 5 分钟后的第一拍：不判死")
    eq(run(&l, from: 325, to: 334, rx: 325.5).0, .none, "回音随后到：连接照用")
}
do {  // 挂起后连接真的没了：等满窗口后判死，但原因不是「心跳超时」，AppState 不冷却这个入口
    var l = PingLiveness(now: 0)
    _ = run(&l, from: 0, to: 60, rx: 0)
    _ = l.step(now: 325, lastRx: 0, probe: false, uploading: false)
    let r = run(&l, from: 325, to: 400, rx: 0); eq(r.0, .dead(.wake), "挂起后判死的原因"); eq(r.1 > 335 && r.1 <= 335.5, true, "从醒来起等满 10 s")
}
do {  // 空闲时被挂起：醒来马上探一次，不等下一个 25 s
    var l = PingLiveness(now: 0)
    eq(l.step(now: 3, lastRx: 0, probe: false, uploading: false), .ping, "醒来立刻探")
    eq(run(&l, from: 3, to: 7.75, rx: 0).0, .none, "急探窗口内")
    eq(run(&l, from: 7.75, to: 12, rx: 0).0, .dead(.wake), "没回音判死、不算入口不好")
}
do {  // 上传中：ping 排在数据后面，等 60 s
    var l = PingLiveness(now: 0)
    _ = run(&l, from: 0, to: 60, rx: 0)
    eq(run(&l, from: 25, to: 84, rx: 0, uploading: true).0, .none, "上传中不按 10 s 判")
    eq(run(&l, from: 84, to: 90, rx: 0, uploading: true).0, .dead(.heartbeatTimeout), "上传中 60 s 判死")
}
do {  // 换线上限跟 Core 下发（hello_ok.client_config route.*），没下发 / 旧 Core / 怪值用本地默认，同 web / Android
    let d = UserDefaults(suiteName: "pam-test-entry-health-\(getpid())")!
    defer { d.removePersistentDomain(forName: "pam-test-entry-health-\(getpid())") }
    RouteConfig.apply(nil, defaults: d)
    eq(RoutePick.switchDownMaxRatio, 3.0, "没下发：默认 3 倍"); eq(RoutePick.switchDownMaxCost, 1.0, "没下发：默认 1 s")
    eq(RoutePick.shouldSwitch(curTier: 1, curCost: 0.4, bestTier: 0, bestCost: 1.5), false, "默认：低档但慢 3 倍多、超 1 s 不换")
    RouteConfig.apply(["values": ["route": ["switch_down_max_ratio": 5, "switch_down_max_cost_ms": 2000]], "rev": "r1"], defaults: d)
    eq(RoutePick.switchDownMaxRatio, 5.0, "下发 5 倍"); eq(RoutePick.switchDownMaxCost, 2.0, "下发 2000 ms")
    eq(RoutePick.shouldSwitch(curTier: 1, curCost: 0.4, bestTier: 0, bestCost: 1.5), true, "下发后：2 s 以内照换")
    RouteConfig.load(defaults: d)
    eq(RouteConfig.ratio, 5.0, "存进 UserDefaults，重启读回")
    RouteConfig.apply(["values": ["route": ["switch_down_max_ratio": 0, "switch_down_max_cost_ms": "1000"]], "rev": "r2"], defaults: d)
    eq(RoutePick.switchDownMaxRatio, 3.0, "0 / 字符串不认：回默认"); eq(RoutePick.switchDownMaxCost, 1.0, "回默认 1 s")
    RouteConfig.apply(["values": ["route": ["switch_down_max_ratio": true]], "rev": "r3"], defaults: d)
    eq(RoutePick.switchDownMaxRatio, 3.0, "布尔不认")
    RouteConfig.apply(["values": ["route": ["switch_down_max_ratio": 4.5]], "rev": "r4"], defaults: d)
    RouteConfig.apply(nil, defaults: d)
    eq(RoutePick.switchDownMaxRatio, 3.0, "旧 Core 没带：清掉，回默认"); eq(d.object(forKey: RouteConfig.defaultsKey) == nil, true, "缓存也清掉")
}
do {  // 首批请求没回音（FirstReply）：没回过任何 res、请求还在等、发出之后链路上没有任何入站帧，才怀疑；其余都不动
    let t0 = Date(timeIntervalSince1970: 1000)
    eq(FirstReply.suspect(replied: false, pending: true, lastRx: t0 - 5, sentAt: t0), true, "发出后一帧入站都没有：怀疑")
    eq(FirstReply.suspect(replied: false, pending: true, lastRx: t0, sentAt: t0), true, "最后一帧和发出同一刻：仍算没有回音")
    eq(FirstReply.suspect(replied: false, pending: true, lastRx: t0 + 2, sentAt: t0), false, "发出后来过帧（链路活着、Core 只是慢）：不动")
    eq(FirstReply.suspect(replied: true, pending: true, lastRx: t0 - 5, sentAt: t0), false, "这条连接回过 res：线路验证过，只走原来的超时")
    eq(FirstReply.suspect(replied: false, pending: false, lastRx: t0 - 5, sentAt: t0), false, "请求已经回了：不动")
    eq(FirstReply.wait + PingLiveness.urgentWait <= 11, true, "怀疑 + 急探最迟 11 s 判死（原来 30 s 超时 + 5 s）")
    eq(FirstReply.applies(timeout: 30), true, "默认 30 s 的请求：插手")
    eq(FirstReply.applies(timeout: 10), false, "超时短于怀疑 + 急探的请求：不插手")
    // 合起来：6 s 静默 → 急探；急探窗口内回音到了就不判死；没到才判死
    var l = PingLiveness(now: 0)
    eq(run(&l, from: 0, to: 1, rx: 0, probe: true).0, .ping, "怀疑后急探发 ping")
    eq(run(&l, from: 0.25, to: 4.5, rx: 3).0, .none, "探测窗口内回音到了：连接照用")
    var l2 = PingLiveness(now: 0)
    _ = run(&l2, from: 0, to: 1, rx: 0, probe: true)
    eq(run(&l2, from: 0.25, to: 9, rx: 0).0, .dead(.heartbeatTimeout), "急探 5 s 内没回音：判死，由 AppState 重连选路")
}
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
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/EntryHealth.swift Sources/PamMac/DisconnectReason.swift) "$OUT/main.swift"
"$OUT/run"

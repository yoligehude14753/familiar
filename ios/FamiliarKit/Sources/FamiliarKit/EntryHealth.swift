// 入口存活判定（PingLiveness）、每条入口的质量（RouteStats）、选路（RoutePick）、页面候选（FrontEntries）：
// 从 macos/Sources/PamMac/EntryHealth.swift 原样搬来（三端同一套，docs/design/conn-route.md）；iPhone 没有本地核，FrontEntries.candidates 总传 onLocal: false。
import Foundation

struct PingLiveness {
    static let tick: TimeInterval = 0.25
    static let idlePing: TimeInterval = 25
    static let urgentWait: TimeInterval = 5
    static let idleWait: TimeInterval = 10
    static let busyWait: TimeInterval = 60     // 隧道上传中：ping 排在没发完的数据后面
    static let suspendGap: TimeInterval = 1.5
    static let wakeGrace: TimeInterval = 30
    static let timeoutReason = "心跳超时"
    static let wakeReason = "挂起后连接已断"

    enum Action: Equatable { case none, ping, dead(String) }

    private var lastPing: TimeInterval
    private var lastTick: TimeInterval
    private var pingAt: TimeInterval?
    private var waitFrom: TimeInterval = 0
    private var wait: TimeInterval = 0
    private var wokeAt: TimeInterval = -.infinity

    init(now: TimeInterval) { lastPing = now; lastTick = now }

    /// 走一拍。lastRx：最近一次入站帧的时间；probe：有人要求立刻探一次。返回 .ping 时调用方发 ping。
    mutating func step(now: TimeInterval, lastRx: TimeInterval, probe: Bool, uploading: Bool) -> Action {
        let woke = now - lastTick - Self.tick >= Self.suspendGap
        lastTick = now
        if woke { wokeAt = now }
        if let sent = pingAt {
            if lastRx >= sent { pingAt = nil; return .none }
            if woke { waitFrom = now; lastPing = now; return .none }  // 这次 ping 的等待从醒来算起
            guard now - waitFrom > (uploading ? max(wait, Self.busyWait) : wait) else { return .none }
            return .dead(now - wokeAt <= Self.wakeGrace ? Self.wakeReason : Self.timeoutReason)
        }
        let urgent = probe || woke
        guard urgent || now - lastPing >= Self.idlePing else { return .none }
        lastPing = now; pingAt = now; waitFrom = now
        wait = urgent ? Self.urgentWait : Self.idleWait
        return .ping
    }
}

/// 每条入口最近的质量（同 web net.ts RouteStats、Android net/RouteStats.kt；docs/design/conn-route.md）：成功率和延迟各一个滑动平均（新样本占 1/4）。
/// 样本：health 探测（成功带耗时）、连着时的心跳回音（带往返时间，比探测超时还慢算失败）、握手不通 / 心跳超时 / 连着时断开（失败）。代价 = 延迟 + 失败率 × 8 s。
/// 网络路径变化时清空（AppState.startNetworkWatch）。替代原来「心跳超时冷却 2 分钟」「探不通 5 分钟不等」两种硬标记。
final class RouteStats: @unchecked Sendable {
    static let alpha = 0.25, failPenalty: TimeInterval = 8, defaultRtt: TimeInterval = 1, skipSeconds: TimeInterval = 300
    private struct S { var rtt: TimeInterval?; var fail: Double; var lastFailAt: Date; var lastOk: Bool }
    private var m: [String: S] = [:]
    /// 每条入口连续握手不通的次数（health 通不算握手成功，hello_ok 才算）；不随 ok / fail 衰减
    private var hs: [String: Int] = [:]
    /// 连续握手不通几次就降档：排到所有档之后，同一个网络上一直这样，直到网络变化（clear）或用户点重试（clearDemoted）
    static let demoteAfter = 2, demotedTier = 3
    private let lock = NSLock()
    private let now: () -> Date
    init(now: @escaping () -> Date = Date.init) { self.now = now }

    /// rtt = health 探测耗时或心跳往返时间
    func ok(_ url: String, rtt: TimeInterval? = nil) {
        lock.withLock {
            guard var s = m[url] else { m[url] = S(rtt: rtt, fail: 0, lastFailAt: .distantPast, lastOk: true); return }
            if let r = rtt { s.rtt = s.rtt.map { $0 + (r - $0) * Self.alpha } ?? r }
            s.fail *= 1 - Self.alpha; s.lastOk = true
            m[url] = s
        }
    }
    /// 心跳回音：比 health 探测的超时还慢就算失败（同一条线路探测也会判不通），否则带往返时间算一次成功
    func echo(_ url: String, rtt: TimeInterval) { if rtt > Self.probeTimeout(url) { fail(url) } else { ok(url, rtt: rtt) } }
    /// health 探测超时（CoreHTTP.health）：https 8 s、其余 3 s
    static func probeTimeout(_ url: String) -> TimeInterval { url.hasPrefix("https://") ? 8 : 3 }
    func fail(_ url: String) {
        lock.withLock {
            guard var s = m[url] else { m[url] = S(rtt: nil, fail: 1, lastFailAt: now(), lastOk: false); return }
            s.fail += (1 - s.fail) * Self.alpha; s.lastFailAt = now(); s.lastOk = false
            m[url] = s
        }
    }
    /// 估计代价（秒）；没有样本时 nil
    func cost(_ url: String) -> TimeInterval? { lock.withLock { m[url].map { ($0.rtt ?? Self.defaultRtt) + $0.fail * Self.failPenalty } } }
    /// 最近一次是失败、且不到 skipSeconds：这一档还没有探通的时候不等它
    func skip(_ url: String) -> Bool { lock.withLock { m[url].map { !$0.lastOk && now().timeIntervalSince($0.lastFailAt) < Self.skipSeconds } ?? false } }
    func failRate(_ url: String) -> Double? { lock.withLock { m[url]?.fail } }
    /// 网络变化：上一个网络的质量和降档都不作数
    func clear() { lock.withLock { m = [:]; hs = [:] } }
    /// 握手不通（health 通、hello_ok 没等到）：记一次失败，并连续计数
    func handshakeFail(_ url: String) { fail(url); lock.withLock { hs[url, default: 0] += 1 } }
    /// hello_ok：这条入口握手通了
    func handshakeOk(_ url: String) { ok(url); lock.withLock { hs[url] = nil } }
    func demoted(_ url: String) -> Bool { lock.withLock { (hs[url] ?? 0) >= Self.demoteAfter } }
    func clearDemoted() { lock.withLock { hs = [:] } }
    /// 选路用的档位：降档的排到最后
    func tier(_ url: String, kind: String?) -> Int { demoted(url) ? Self.demotedTier : RoutePick.tier(kind) }
}

/// 选路（三端同一套，web net.ts decideRoute / shouldSwitch、Android AuthApi.decideRoute / shouldSwitch）：名册里的入口全部同时探 /v1/health。
/// 档位：0 局域网 / 本机；1 tailnet 和公网（同档按质量）；2 中继（自己回 health、总是最快，但长连接最容易断，前两档都不通才用）。
/// 局域网通就用；公网先通时最多再等局域网 lanWait。同档挑代价最低的；还有没回的、而它可能更好（没量过或历史代价更低）时，第一条探通后最多再等 settle。
enum RoutePick {
    static let lanWait: TimeInterval = 1, settle: TimeInterval = 1
    /// 连着时换到同档另一条的门槛：代价不到当前一半、且至少省 1 s
    static let switchMinGain: TimeInterval = 1
    static let wait = -1, none = -2
    static func tier(_ kind: String?) -> Int { kind == "relay" ? 2 : (kind == "lan" || kind == "local") ? 0 : 1 }

    /// 纯决策：cost[i] 现在的估计代价（探通的已含这次耗时）；skip[i] 最近失败过；done[i] 探测结果（nil = 还在探）；
    /// settled = 第一条探通后已过 settle；lanOpen = 还在局域网等待期。返回下标、wait 或 none
    static func decide(tiers: [Int], cost: [TimeInterval?], skip: [Bool], done: [Bool?], settled: Bool, lanOpen: Bool) -> Int {
        let anyOk = done.contains { $0 == true }
        for t in 0...RouteStats.demotedTier {
            let ok = tiers.indices.filter { tiers[$0] == t && done[$0] == true }
            let pend = tiers.indices.filter { tiers[$0] == t && done[$0] == nil }
            if let best = ok.min(by: { (cost[$0] ?? .infinity) < (cost[$1] ?? .infinity) }) {
                let bestCost = cost[best] ?? .infinity
                // 只按代价比：刚断过一次、但一向比先回的那条好得多的入口照样等它
                if !settled && pend.contains(where: { (cost[$0] ?? -1) < bestCost }) { return wait }
                return best
            }
            if pend.contains(where: { !skip[$0] }) && !(t == 0 && !lanOpen && anyOk) { return wait }
        }
        return done.allSatisfy { $0 != nil } ? none : wait
    }

    /// 连着 cur 时要不要换到 best：更低一档就换，更高一档不换；同档要明显更好
    static func shouldSwitch(curTier: Int, curCost: TimeInterval?, bestTier: Int, bestCost: TimeInterval?) -> Bool {
        if bestTier != curTier { return bestTier < curTier }
        guard let c = curCost, let b = bestCost else { return false }
        return b * 2 < c && c - b >= switchMinGain
    }

    /// 并发探测 + decide；探测结果（成功带耗时）记进 stats，选完后没回的探测照常跑完
    static func pick(_ urls: [String], kinds: [String?], stats: RouteStats, lanWait: TimeInterval = lanWait, settle: TimeInterval = settle,
                     probe: @escaping @Sendable (String) async -> Bool) async -> Int? {
        guard !urls.isEmpty else { return nil }
        let start = Date()
        let tiers = zip(urls, kinds).map { stats.tier($0, kind: $1) }, skip = urls.map { stats.skip($0) }
        var done = [Bool?](repeating: nil, count: urls.count)
        var cont: AsyncStream<(Int, Bool)?>.Continuation!
        let stream = AsyncStream<(Int, Bool)?> { cont = $0 }
        let c = cont!
        for (i, u) in urls.enumerated() {
            Task.detached {
                let t0 = Date()
                let ok = await probe(u)
                if ok { stats.ok(u, rtt: Date().timeIntervalSince(t0)) } else { stats.fail(u) }
                c.yield((i, ok))
            }
        }
        if tiers.contains(0) { Task.detached { try? await Task.sleep(nanoseconds: UInt64(lanWait * 1_000_000_000)); c.yield(nil) } }
        var it = stream.makeAsyncIterator()
        // 等待期以定时事件为准：醒来那一刻再比 Date() 可能差一点没到，之后没有探测回来就永远等下去（同 web net.ts pickRoute）
        var lanClosed = !tiers.contains(0), settled = false, settleArmed = false
        while true {
            let r = decide(tiers: tiers, cost: urls.map { stats.cost($0) }, skip: skip, done: done, settled: settled,
                           lanOpen: !lanClosed && Date().timeIntervalSince(start) < lanWait)
            if r >= 0 || r == none { c.finish(); return r >= 0 ? r : nil }
            guard let ev = await it.next() else { return nil }
            if let (i, ok) = ev {
                if i < 0 { settled = true; continue }
                done[i] = ok
                if ok && !settleArmed {
                    settleArmed = true
                    Task.detached { try? await Task.sleep(nanoseconds: UInt64(settle * 1_000_000_000)); c.yield((-1, true)) }
                }
            } else { lanClosed = true }
        }
    }
}

enum FrontEntries {
    static func isRelay(_ u: String) -> Bool { u.range(of: #"/h/[a-z2-7]{16}/?$"#, options: .regularExpression) != nil }  // 同 web client.ts isRelay

    /// 页面候选（不含覆盖地址）：当前核心（中继除外）→ 名册里其他 https 公网入口，按名册顺序、去重，都以 / 结尾
    static func candidates(active: String, roster: [String], onLocal: Bool) -> [String] {
        let slash = { (u: String) in u.hasSuffix("/") ? u : u + "/" }
        var out: [String] = []
        if !isRelay(active) { out.append(slash(active)) }
        guard !onLocal else { return out }
        for u in roster where u.hasPrefix("https://") && !isRelay(u) {
            let p = slash(u)
            if !out.contains(p) { out.append(p) }
        }
        return out
    }

    /// 页面已从 loaded 加载好，原生连接换到了 target 那条入口之后多久再定要不要整页换过去（来回抖动时不跟着切）
    static let settleSeconds: TimeInterval = 15

    /// 要不要把已加载好的页面整页换到新入口。同一台云端 Core 的另一条入口（局域网 ↔ 公网）且页面所在入口还通：不换，
    /// 页面自己的 WebSocket 按名册重新选路，整页重载会丢路由、滚动位置和草稿（0.3.9.1 M1）；换进 / 换出本地核（令牌不是同一台发的）或页面所在入口不通了才换。
    static func shouldMovePage(loadedLocal: Bool, targetLocal: Bool, loadedAlive: Bool) -> Bool {
        loadedLocal || targetLocal || !loadedAlive
    }

    /// 整页换入口时带上当前页面的 hash 路由（#/settings/permissions、#/chat?s=…）；兜底页（about:blank / data:）和没有路由时就是 base
    static func carryRoute(from current: URL?, to base: String) -> String {
        guard let u = current, let s = u.scheme?.lowercased(), s == "http" || s == "https",
              let f = u.fragment, !f.isEmpty, f != "/" else { return base }
        return base + "#" + f
    }
}

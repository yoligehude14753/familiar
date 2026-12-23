// 入口选择的规则（不在家时 11-06 实测：tailscale 走 DERP 时 health 回得了、长连接却反复心跳超时，局域网地址根本不通）：
// 1. 选路按每条入口最近的成功率和延迟（RouteStats + RoutePick，docs/design/conn-route.md）：心跳超时、握手不通都记成那条入口的失败，代价跟着涨。
// 2. 前端页面候选：当前核心之外只再试 https 公网入口；中继不托管页面（GET 404），局域网 / tailnet 原生没选它就是不通或更慢，每个白等 10 s。
//    纯中继 Core（名册只剩中继、没有公网 https 域名）没有可托管的页面：已有会话且包内前端在时回落到 `app://familiar/index.html`（firstOpen=false，带中继 base 的 session）。
// 3. 页面加载好之后原生换了入口：同一台云端 Core 且页面所在入口还通就不重载；必须换时等 15 s 稳定再换，并带上 hash 路由。
// 4. 长连接存活判定（PingLiveness，CoreClient 每 250 ms 走一拍）：空闲 25 s 发 ping、等回音 10 s；急探（网络变了、唤醒、刚被挂起过）等 5 s。
//    一拍来晚了 1.5 s 以上 = 刚才被挂起过（合盖睡眠，或主线程被一条大命令占住——11-11 线上 find 20 万个文件、ffmpeg 截帧时连着 5 次「心跳超时」）：
//    挂起的那段收不了帧，不算「没回音」，马上探一次、重新等；这之后 30 s 内判死的不算入口不好（reason 是 .wake 不是 .heartbeatTimeout，不记失败）。
// 测试：macos/scripts/test_entry_health.sh
import Foundation

struct PingLiveness {
    static let tick: TimeInterval = 0.25
    static let idlePing: TimeInterval = 25
    static let urgentWait: TimeInterval = 5
    static let idleWait: TimeInterval = 10
    static let busyWait: TimeInterval = 60     // 隧道上传中：ping 排在没发完的数据后面
    static let suspendGap: TimeInterval = 1.5
    static let wakeGrace: TimeInterval = 30

    enum Action: Equatable { case none, ping, dead(DisconnectReason) }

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
            return .dead(now - wokeAt <= Self.wakeGrace ? .wake : .heartbeatTimeout)
        }
        let urgent = probe || woke
        guard urgent || now - lastPing >= Self.idlePing else { return .none }
        lastPing = now; pingAt = now; waitFrom = now
        wait = urgent ? Self.urgentWait : Self.idleWait
        return .ping
    }
}

/// 刚连上、这条连接还没回过任何 res 时，首批请求（node.register 等）没回音的判定（同 web client.ts watchFirstReply、Android CoreClient.firstReplyWatch）：
/// 请求发出 [wait] 秒内链路上一帧入站都没有，就让存活检测马上探一次（PingLiveness 急探 5 s 没回音判死、AppState 重连选路），不等 30 s 请求超时。
/// 2026-11-15 手机走公网入口，连接只活 82 s，三个廉价请求同时没回包。有任何入站帧（Core 只是慢、链路是活的）就不动。
enum FirstReply {
    static let wait: TimeInterval = 6
    /// 请求自己的超时比「怀疑 + 急探」还短就不插手：它超时时自会走原来的探测
    static func applies(timeout: TimeInterval) -> Bool { timeout > wait + PingLiveness.urgentWait }
    /// replied：这条连接上收到过 res；pending：这个请求还没回；lastRx：最近一次入站帧；sentAt：请求发出的时刻
    static func suspect(replied: Bool, pending: Bool, lastRx: Date, sentAt: Date) -> Bool { !replied && pending && lastRx <= sentAt }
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
    /// 最近一次 hello_ok 的入口：下次连接先直连它，不先把名册探一遍（探测上限 8 s，这条刚通过，直连比探一遍快也稳）。
    /// 这条入口握手 / 心跳失败、或网络变了（clear）就作废——换了网络，它在新网络上通不通没有依据
    private var good: String?
    var lastGood: String? { lock.withLock { good } }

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
            guard now() >= holdUntil else { return }
            if good == url { good = nil }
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
    func clear() { lock.withLock { m = [:]; hs = [:]; good = nil } }
    /// Core 说了要重启 / 停服（bye 帧）后到下次连上之前：各入口不通是 Core 不在，不记成入口坏了（最多 restartHold 秒）
    static let restartHold: TimeInterval = 120
    private var holdUntil = Date.distantPast
    func holdForRestart() { lock.withLock { holdUntil = now().addingTimeInterval(Self.restartHold) } }
    private var held: Bool { lock.withLock { now() < holdUntil } }
    /// 握手不通（health 通、hello_ok 没等到）：记一次失败，并连续计数
    func handshakeFail(_ url: String) { if held { return }; fail(url); lock.withLock { hs[url, default: 0] += 1 } }
    /// hello_ok：这条入口握手通了
    func handshakeOk(_ url: String) { lock.withLock { holdUntil = .distantPast }; ok(url); lock.withLock { hs[url] = nil; good = url } }
    /// 连着时断开要不要记成这条入口坏了一次：Core 先说了 bye（重启 / 停服）不记；重连后 hello_ok.started_at 和断开前不同（Core 重启过，没来得及说 bye）也不记
    static func dropCounts(bye: Bool, before: Int64?, after: Int64?) -> Bool {
        if bye { return false }
        if let b = before, let a = after, b != a { return false }
        return true
    }
    func demoted(_ url: String) -> Bool { lock.withLock { (hs[url] ?? 0) >= Self.demoteAfter } }
    func clearDemoted() { lock.withLock { hs = [:] } }
    /// 选路用的档位：降档的排到最后
    func tier(_ url: String, kind: String?) -> Int { demoted(url) ? Self.demotedTier : RoutePick.tier(kind) }
}

/// Core 下发的选路阈值（hello_ok.client_config / config.updated 的 values.route，docs/design/hotcfg.md §2）：只认正数，
/// 整份替换并存进 UserDefaults（没连上时用上次的）；旧 Core 没带 client_config 时清掉，全用 RoutePick 的默认值。同 web clientConfig.ts、Android ClientConfig.kt
enum RouteConfig {
    static let defaultsKey = "pam.client_config.route"
    private static let lock = NSLock()
    nonisolated(unsafe) private static var cur: (ratio: Double?, costMs: Double?)?

    static var ratio: Double? { snapshot().ratio }
    static var costMs: Double? { snapshot().costMs }

    /// client_config = {values, rev}；nil = 旧 Core 没带这个字段
    static func apply(_ clientConfig: [String: Any]?, defaults d: UserDefaults = .standard) {
        let route = (clientConfig?["values"] as? [String: Any])?["route"] as? [String: Any] ?? [:]
        let v = (ratio: positive(route["switch_down_max_ratio"]), costMs: positive(route["switch_down_max_cost_ms"]))
        lock.lock(); cur = v; lock.unlock()
        var keep: [String: Double] = [:]
        if let r = v.ratio { keep["switch_down_max_ratio"] = r }
        if let c = v.costMs { keep["switch_down_max_cost_ms"] = c }
        if keep.isEmpty { d.removeObject(forKey: defaultsKey) } else { d.set(keep, forKey: defaultsKey) }
    }

    /// 启动时读上次存下的（测试可传自己的 UserDefaults）
    static func load(defaults d: UserDefaults = .standard) {
        let m = d.dictionary(forKey: defaultsKey) ?? [:]
        let v = (ratio: positive(m["switch_down_max_ratio"]), costMs: positive(m["switch_down_max_cost_ms"]))
        lock.lock(); cur = v; lock.unlock()
    }

    private static func snapshot() -> (ratio: Double?, costMs: Double?) {
        lock.lock(); let c = cur; lock.unlock()
        if let c { return c }
        load()
        lock.lock(); defer { lock.unlock() }
        return cur ?? (nil, nil)
    }

    private static func positive(_ x: Any?) -> Double? {
        if x is Bool { return nil }
        guard let n = x as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return nil }
        let d = n.doubleValue
        return d.isFinite && d > 0 ? d : nil
    }
}

/// 选路（三端同一套，web net.ts decideRoute / shouldSwitch、Android AuthApi.decideRoute / shouldSwitch）：名册里的入口全部同时探 /v1/health。
/// 档位：0 局域网 / 本机；1 tailnet 和公网（同档按质量）；2 中继（自己回 health、总是最快，但长连接最容易断，前两档都不通才用）。
/// 局域网通就用；公网先通时最多再等局域网 lanWait。同档挑代价最低的；还有没回的、而它可能更好（没量过或历史代价更低）时，第一条探通后最多再等 settle。
enum RoutePick {
    static let lanWait: TimeInterval = 1, settle: TimeInterval = 1
    /// 连着时换到同档另一条的门槛：代价不到当前一半、且至少省 1 s
    static let switchMinGain: TimeInterval = 1
    /// 连着时换到更低一档的上限：那条量过的代价超过当前的这么多倍、且超过 switchDownMaxCost 就不换（低档但很慢的不换）。
    /// Core 下发（hello_ok.client_config route.*，见 RouteConfig）优先，没下发用这里的默认值，同 web / Android
    static let defaultSwitchDownMaxRatio = 3.0, defaultSwitchDownMaxCost: TimeInterval = 1
    static var switchDownMaxRatio: Double { RouteConfig.ratio ?? defaultSwitchDownMaxRatio }
    static var switchDownMaxCost: TimeInterval { RouteConfig.costMs.map { $0 / 1000 } ?? defaultSwitchDownMaxCost }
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

    /// 连着 cur 时要不要换到 best：更低一档就换（量过的代价超过当前 switchDownMaxRatio 倍且超过 switchDownMaxCost 时不换），更高一档不换；同档要明显更好
    static func shouldSwitch(curTier: Int, curCost: TimeInterval?, bestTier: Int, bestCost: TimeInterval?) -> Bool {
        if bestTier > curTier { return false }
        if bestTier < curTier {
            guard let c = curCost, let b = bestCost else { return true }
            return b <= c * switchDownMaxRatio || b <= switchDownMaxCost
        }
        guard let c = curCost, let b = bestCost else { return false }
        return b * 2 < c && c - b >= switchMinGain
    }

    /// 只看已有记录、不探（同 web net.ts betterKnown、Android AuthApi.betterKnown）：有没有量过、最近没失败、按 shouldSwitch 值得换过去的入口。
    /// 连着时每 evalEvery 看一次，看得出来才真去探一遍再换；没量过的不算，不在家时局域网地址不会每 10 s 探一遍
    static func betterKnown(cur: String, urls: [String], kinds: [String?], stats: RouteStats) -> Bool {
        let kindOf = Dictionary(zip(urls, kinds), uniquingKeysWith: { a, _ in a })
        let curTier = stats.tier(cur, kind: kindOf[cur] ?? nil), curCost = stats.cost(cur)
        return zip(urls, kinds).contains { u, k in
            guard u != cur, let c = stats.cost(u), !stats.skip(u) else { return false }
            return shouldSwitch(curTier: curTier, curCost: curCost, bestTier: stats.tier(u, kind: k), bestCost: c)
        }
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
    /// 包内前端地址：未登录首屏（首启 / 重新加入 / 被移除）与纯中继会话没有可托管页面时的回落页，同一个地址、由 firstOpen 区分。
    static let bundledEntry = "app://familiar/index.html"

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

    /// 最终页面候选：首启 / 重新加入 / 被移除（firstOpen）只走包内前端；其余要有会话（令牌 + 已连上的核心地址）；
    /// 顺序 = 覆盖地址 → 当前核心 / 名册里其他 https 公网入口 → 包内会话页（app://familiar/index.html，firstOpen=false）。
    /// 只要包内前端可用，候选末尾始终带上它：名册里某个 https / 局域网入口不可达时 WebView.fallThrough 能立刻落到
    /// 包内会话页（session.base 走 activeURL 即中继 / 当前核心），不会再被空候选或死 https 卡成永久黄小鸡。
    static func pageCandidates(active: String, roster: [String], onLocal: Bool, hasSession: Bool, firstOpen: Bool,
                               bundledReady: Bool, overrideURL: String = "") -> [String] {
        if firstOpen { return [bundledEntry] }
        guard hasSession, !active.isEmpty else { return [] }
        var out: [String] = []
        if !overrideURL.isEmpty { out.append(overrideURL) }
        let pages = candidates(active: active, roster: roster, onLocal: onLocal)
        for p in pages where !out.contains(p) { out.append(p) }
        if bundledReady, !out.contains(bundledEntry) { out.append(bundledEntry) }
        return out
    }

    /// 页面已从 loaded 加载好，原生连接换到了 target 那条入口之后多久再定要不要整页换过去（来回抖动时不跟着切）
    static let settleSeconds: TimeInterval = 15

    /// 要不要把已加载好的页面整页换到新入口。同一台云端 Core 的另一条入口（局域网 ↔ 公网）且页面所在入口还通：不换，
    /// 页面自己的 WebSocket 按名册重新选路，整页重载会丢路由、滚动位置和草稿（0.3.9.1 M1）；换进 / 换出本地核（令牌不是同一台发的）或页面所在入口不通了才换。
    static func shouldMovePage(loadedLocal: Bool, targetLocal: Bool, loadedAlive: Bool) -> Bool {
        loadedLocal || targetLocal || !loadedAlive
    }

    /// 整页换入口时带上当前页面的 hash 路由（#/settings/permissions、#/chat?s=…）；兜底页（about:blank / data:）和没有路由时就是 base。
    /// 包内会话页（纯中继回落的 app://familiar/index.html）切回核心托管入口时也带上正常 hash 路由（#join= 这类首屏载荷不带）。
    static func carryRoute(from current: URL?, to base: String) -> String {
        guard let u = current, let s = u.scheme?.lowercased(),
              let f = u.fragment, !f.isEmpty, f != "/" else { return base }
        let bundled = s == "app" && u.host?.lowercased() == "familiar"
        guard s == "http" || s == "https" || bundled else { return base }
        if bundled, !f.hasPrefix("/") { return base }
        return base + "#" + f
    }
}

// 连接时序与入口赛跑的纯逻辑（三端同一组：Android net/ConnTimings.kt + EntryRace.kt、web net.ts NET / raceAlternate / jitteredBackoff）。
// 2026-11-16 国内到 Cloudflare 入口 / 中继的实测：TLS 握手 p90 约 6 s、WS 升级 p90 约 7.7 s、health 成功率约 70%——慢但能通的相当多，原来握手上限 15–25 s 不一，
// 重试在连续失败 10 次后退到 60 s 一次。现在：握手上限统一 20 s（局域网 6 s）；首选入口 1.5 s 还没 hello_ok 就并发起名册里的下一条（先 hello_ok 的为准，另一条取消）；
// 重试封顶 15 s 一直是 15 s、每次最多缩短 25%；最近一次 hello_ok 的入口优先直连（RouteStats.lastGood），网络变了作废。
// 只依赖 Foundation + EntryHealth.swift（RouteStats / RoutePick），macos/scripts/test_conn_timings.sh 单独编译跑。
import Foundation

enum ConnTimings {
    /// 连一条入口，从开连接到 hello_ok 的上限（局域网以外一律这个值，含中继、tailnet、公网）
    static let helloSeconds: TimeInterval = 20
    /// 局域网（http 私网地址 / 本机）：正常 < 0.1 s，连不上就该尽快换下一条
    static let helloLanSeconds: TimeInterval = 6
    /// 首选入口这么久还没 hello_ok，并发起下一条入口；先 hello_ok 的为准，其余取消
    static let raceDelay: TimeInterval = 1.5
    /// 重连退避封顶 15 s、抖动最多缩短 25%
    static let backoffMax: TimeInterval = 15, backoffJitter = 0.25
    /// 协议版本对不上（要升级 App / 服务器）时的重试间隔：不是线路问题，不必勤
    static let versionHoldSeconds: TimeInterval = 60

    private static let privateLan = try! NSRegularExpression(pattern: #"^http://(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)"#)

    static func helloTimeout(_ url: String) -> TimeInterval {
        let r = NSRange(url.startIndex..., in: url)
        return privateLan.firstMatch(in: url, range: r) != nil ? helloLanSeconds : helloSeconds
    }

    /// 下一次重连前等多久。failures = 连续没连上的次数（握手前失败 +1，hello_ok 归零；退避只看这一个计数）；
    /// justDropped = 这次是连上过又断开（readyThisConnect）：唯一的快速路径，立即重连；versionHold = 协议版本对不上；
    /// rnd ∈ [0, 1]：抖动只缩短（[d × (1 − jitter), d]），中继 / Cloudflare 出一次问题，所有端的 0.5 / 1 / 2 s … 是同一个节拍，恢复那一刻一起冲上去，错开后摊开。
    /// 以前另有一个 drops 计数，握手前失败只加 drops 不加 failures，health 通、hello 一直失败时每 0.5 s 重连一次（S03-F1）
    static func reconnectDelay(failures: Int, justDropped: Bool, versionHold: Bool = false, rnd: Double = Double.random(in: 0...1)) -> TimeInterval {
        if versionHold { return versionHoldSeconds }
        if justDropped || failures == 0 { return 0 }
        let d = min(backoffMax, 0.5 * pow(2.0, Double(min(failures - 1, 30)))) // 0.5 起 ×2，封顶后一直是封顶值（原来 10 次后 60 s）
        return d * (1 - backoffJitter * min(1, max(0, rnd)))
    }

    /// 本机物理网卡（en*）的 IPv4 地址串，排序后拼起来：变了 = 换了 Wi-Fi 子网 / DHCP 换址（NWPath 的接口名不变时看不出来）
    static func ipv4Signature() -> String {
        var head: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&head) == 0, let first = head else { return "" }
        defer { freeifaddrs(head) }
        var out: [String] = []
        var p: UnsafeMutablePointer<ifaddrs>? = first
        while let i = p {
            let a = i.pointee
            if let sa = a.ifa_addr, sa.pointee.sa_family == UInt8(AF_INET), (a.ifa_flags & UInt32(IFF_UP)) != 0, (a.ifa_flags & UInt32(IFF_LOOPBACK)) == 0 {
                let name = String(cString: a.ifa_name)
                if name.hasPrefix("en") {
                    var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
                    if getnameinfo(sa, socklen_t(sa.pointee.sa_len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 { out.append("\(name)=\(String(cString: host))") }
                }
            }
            p = a.ifa_next
        }
        return out.sorted().joined(separator: ",")
    }

    /// 本机地址集合变了：两次都有地址才算（没地址是断网，由路径状态管）；prev nil = 还没记录
    static func addressChanged(prev: String?, now: String) -> Bool {
        guard let p = prev, !p.isEmpty, !now.isEmpty else { return false }
        return p != now
    }
}

enum EntryRace {
    /// 首选 primary 之外的下一条入口（返回 urls 的下标）：最近没失败的排前面（失败过的不是不用，可能刚恢复），再按档位（降档的最后）、代价（没量过按默认）。
    /// 名册里没有别的入口返回 nil
    static func alternate(primary: String, urls: [String], kinds: [String?], stats: RouteStats) -> Int? {
        let idx = urls.indices.filter { urls[$0] != primary }
        return idx.min { a, b in
            let (ua, ub) = (urls[a], urls[b])
            let (sa, sb) = (stats.skip(ua), stats.skip(ub))
            if sa != sb { return !sa }
            let (ta, tb) = (stats.tier(ua, kind: kinds[a]), stats.tier(ub, kind: kinds[b]))
            if ta != tb { return ta < tb }
            let (ca, cb) = (stats.cost(ua) ?? RouteStats.defaultRtt, stats.cost(ub) ?? RouteStats.defaultRtt)
            if ca != cb { return ca < cb }
            return a < b
        }
    }
}

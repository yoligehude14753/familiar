// 入口赛跑（happy eyeballs，RFC 8305 的思路放在「入口」这一层）与 health 探测全失败时的盲连。纯逻辑，单测 net/EntryRaceTest.kt。
// 为什么：选路（AuthApi.pick）先并发探 /v1/health、挑一条、再连它的 Noise WS；这条握手一旦卡住（国内到 Cloudflare 的 TLS / 升级时延 p90 约 6–8 s，卡死的占一成多），
// 要等满握手上限才换下一条，再加退避和下一轮的 health 探测——一次卡死就是十几到几十秒「连不上」。
// 做法：CoreClient 连首选入口，RACE_DELAY_MS（1.5 s）还没 hello_ok 就并发起 [alternate] 选出的下一条，先 hello_ok 的为准，另一条取消；首选在 1.5 s 内就失败则立刻起下一条。
package dev.yoli.pam.net

object EntryRace {
    /**
     * 首选 [primary] 之外的下一条入口：candidates 里按「档位（降档的最后）→ 代价（没量过按默认）」最靠前的一条，不含 primary 本身。
     * 最近失败过且还没恢复的（[RouteStats.skip]）排到没失败的后面，不是不用：它可能刚好恢复。没有别的入口返回 null。
     * 只在两条入口「同属一个 Core」时有意义——候选来自会话自己的名册，和选路用同一份。
     */
    fun alternate(primary: String, candidates: List<String>, kinds: Map<String, String>, stats: RouteStats): String? {
        val p = AuthApi.normalize(primary)
        return candidates.map(AuthApi::normalize).distinct().filter { it != p }
            .sortedWith(compareBy<String>({ stats.skip(it) }, { stats.tier(it, kinds[it] ?: AuthApi.urlKind(it)) }, { stats.cost(it) ?: RouteStats.DEFAULT_RTT_MS }))
            .firstOrNull()
    }

    /**
     * 所有入口的 health 探测都没通时（探测上限 https 8 s、http 3 s，比一次真握手的 12 s 紧）：不直接报「连不上」，挑一条真去握手。
     * 只挑「探测超时 / 说不清」的（[RouteDiag.TIMEOUT]、[RouteDiag.UNREACHABLE]）：被拒绝、DNS 解析不了、证书不对、HTTP 报错这些是立刻有结论的失败，真握手也不会成。
     * 按 [round]（第几次盲连，从 0 数）在候选里轮流：先档位低、代价小的，下一轮换下一条，所有入口轮流有机会；返回 null = 没有值得盲连的。
     */
    fun blindPick(tried: List<RouteTry>, stats: RouteStats, round: Int): String? {
        val pool = tried.filter { it.reason == RouteDiag.TIMEOUT || it.reason == RouteDiag.UNREACHABLE }
            .sortedWith(compareBy<RouteTry>({ stats.tier(it.url, it.kind) }, { stats.cost(it.url) ?: RouteStats.DEFAULT_RTT_MS }))
        if (pool.isEmpty()) return null
        return pool[Math.floorMod(round, pool.size)].url
    }
}

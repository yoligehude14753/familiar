// 每条入口最近的质量（同 web net.ts RouteStats、macOS EntryHealth.swift RouteStats；规则见 docs/design/conn-route.md）：
// 成功率和延迟各一个滑动平均（新样本占 1/4）。样本来自选路前的 health 探测（成功带延迟）、连着时的心跳回音（带往返时间，比探测超时还慢算失败）、
// 请求超时 / 握手不通 / 连着时断开（失败）。代价 = 延迟 + 失败率 × 8 s：一半超时的入口哪怕偶尔快，也比偶尔断一次的稳定入口贵得多。
// 进程内，网络变了清空（CoreService）。
package dev.yoli.pam.net

class RouteStats(private val now: () -> Long = System::currentTimeMillis) {
    private data class S(val rttMs: Double?, val fail: Double, val lastFailAt: Long, val lastOk: Boolean)
    private val m = java.util.concurrent.ConcurrentHashMap<String, S>()
    /** 每条入口连续握手不通的次数（health 通不算握手成功，hello_ok 才算）；不随 ok / fail 衰减 */
    private val hs = java.util.concurrent.ConcurrentHashMap<String, Int>()
    /** Core 说了要重启 / 停服（bye 帧）后到下次连上之前：各入口不通是 Core 不在，不记成入口坏了（最多 [RESTART_HOLD_MS]） */
    @Volatile private var holdUntil = 0L

    /** 收到 bye：Core 要重启或停服 */
    fun holdForRestart() { holdUntil = now() + RESTART_HOLD_MS }
    private fun held() = now() < holdUntil

    /** 最近一次 hello_ok 的入口（规整后）：下次连接先直连它，不先把名册探一遍（探测上限 8 s，这条线路刚通过，比探一遍快也稳）。
     *  这条入口握手 / 心跳失败、或网络变了（Wi-Fi↔蜂窝、IP 变）就作废——换了网络，它在新网络上通不通没有依据 */
    @Volatile private var good: String? = null
    fun lastGood(): String? = good

    /** 握手不通（health 通、hello_ok 没等到）：记一次失败，并连续计数 */
    fun handshakeFail(url: String) { if (held()) return; fail(url); hs.merge(AuthApi.normalize(url), 1, Int::plus) }

    /** hello_ok：这条入口握手通了 */
    fun handshakeOk(url: String) { holdUntil = 0; ok(url); hs.remove(AuthApi.normalize(url)); good = AuthApi.normalize(url) }

    /** 降档了：连续握手不通够 [DEMOTE_AFTER] 次。同一个网络上一直这样，直到网络变化（[clear]）或用户点重试（[clearDemoted]） */
    fun demoted(url: String): Boolean = (hs[AuthApi.normalize(url)] ?: 0) >= DEMOTE_AFTER

    fun clearDemoted() = hs.clear()

    /** 选路用的档位：降档的排到所有档之后 */
    fun tier(url: String, kind: String?): Int = if (demoted(url)) DEMOTED_TIER else AuthApi.routeTier(kind)

    /** 成功一次；rttMs = health 探测耗时或心跳往返时间 */
    fun ok(url: String, rttMs: Long? = null) {
        m.compute(AuthApi.normalize(url)) { _, s ->
            val r = rttMs?.toDouble()?.coerceAtLeast(0.0)
            if (s == null) S(r, 0.0, 0, true)
            else S(if (r == null) s.rttMs else s.rttMs?.let { it + (r - it) * ALPHA } ?: r, s.fail * (1 - ALPHA), s.lastFailAt, true)
        }
    }

    /** 匹配 probe_id 的真实心跳往返：记录实际延迟并算一次成功。慢 pong 只说明链路慢，不再按 HTTP health 上限记成线路失败。 */
    fun echo(url: String, rttMs: Long) = ok(url, rttMs)

    fun fail(url: String) {
        if (held()) return
        if (good == AuthApi.normalize(url)) good = null
        m.compute(AuthApi.normalize(url)) { _, s ->
            if (s == null) S(null, 1.0, now(), false) else S(s.rttMs, s.fail + (1 - s.fail) * ALPHA, now(), false)
        }
    }

    /** 估计代价（ms）；没有任何样本时 null（不知道好坏） */
    fun cost(url: String): Double? = m[AuthApi.normalize(url)]?.let { (it.rttMs ?: DEFAULT_RTT_MS) + it.fail * FAIL_PENALTY_MS }

    /** 最近一次是失败、且不到 [SKIP_MS]：选路不等它（它要是回了照常参选） */
    fun skip(url: String): Boolean = m[AuthApi.normalize(url)]?.let { !it.lastOk && now() - it.lastFailAt < SKIP_MS } ?: false

    fun failRate(url: String): Double? = m[AuthApi.normalize(url)]?.fail

    /** 网络变化：上一个网络的质量和降档都不作数 */
    fun clear() { m.clear(); hs.clear(); good = null }

    companion object {
        const val ALPHA = 0.25
        const val FAIL_PENALTY_MS = 8_000.0
        /** 只有失败样本、没量到过延迟时按这个算 */
        const val DEFAULT_RTT_MS = 1_000.0
        const val SKIP_MS = 300_000L
        const val DEMOTE_AFTER = 2
        const val DEMOTED_TIER = 3
        const val RESTART_HOLD_MS = 120_000L
        /** health 探测超时：https 8 s（要多握几次手）、其余 3 s */
        fun probeTimeoutMs(url: String) = if (AuthApi.normalize(url).startsWith("https://")) 8_000L else 3_000L
        /** 连着时断开要不要记成这条入口坏了一次：Core 先说了 bye（重启 / 停服）不记；重连后 hello_ok.started_at 和断开前不同（Core 重启过，没来得及说 bye）也不记 */
        fun dropCountsAgainstRoute(bye: Boolean, before: Long?, after: Long?): Boolean = !bye && !(before != null && after != null && before != after)
    }
}

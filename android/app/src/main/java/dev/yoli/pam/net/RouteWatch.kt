// 连着时也按质量选路（docs/design/conn-route.md；三端同一套，web client.ts recheck、macOS AppState.recheckRoute）。
// 什么时候重新比一次：每 [periodMs]；当前入口变差（连续请求超时，CoreClient.onDegraded）；名册变了（hello_ok.roster，比如来了局域网 / 国内入口）；
// 每 [evalMs] 看一眼已有的质量记录，已经能看出别的入口明显更好时（[likelyBetter]）。
// 比的方法和连之前一样（全部并发探 + decideRoute），按 AuthApi.shouldSwitch 决定换不换；要换时等到空闲（没有进行中的回复、没有没回的请求、
// 没在上传）再断开、直连新入口（CoreClient.switchTo），hello 带 last_seq 补推，界面 5 s 内不显示断开，用户看不到。
// 不依赖 Android，单测 net/RouteWatchTest.kt。
package dev.yoli.pam.net

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

class RouteWatch(
    private val stats: RouteStats,
    /** 现在连着哪条（规整后的地址）；没连着 null */
    private val current: () -> String?,
    /** 这时候的候选和名册 kind（同连之前选路用的那份） */
    private val candidates: () -> Pair<List<String>, Map<String, String>>,
    private val pick: suspend (List<String>, Map<String, String>) -> String?,
    private val idle: () -> Boolean,
    private val switchTo: (String) -> Unit,
    private val log: (String) -> Unit = {},
    private val periodMs: Long = 300_000,
    private val minGapMs: Long = 20_000,
    /** 每隔这么久拿已有的质量记录（心跳回音、超时、断开、上次探测）比一下，不发请求；看着有明显更好的就马上真比一次 */
    private val evalMs: Long = 10_000,
    private val idlePollMs: Long = 1_000,
    private val idleMaxMs: Long = 600_000,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
    /** 同一 URL 快速重连时仅比 URL 看不出换代；有代次就同时核对它 */
    private val generation: () -> Long = { 0L },
) {
    private val kick = Channel<String>(Channel.CONFLATED)
    private var last = Long.MIN_VALUE / 2

    /** 当前入口变差 / 名册变了：尽快比一次（和上一次至少隔 [minGapMs]） */
    fun poke(why: String) { kick.trySend(why) }

    fun start(scope: CoroutineScope): Job = scope.launch {
        var since = clock()
        while (true) {
            val why = withTimeoutOrNull(evalMs) { kick.receive() }
                ?: if (clock() - since >= periodMs) "periodic" else if (likelyBetter()) "stats" else continue
            val wait = last + minGapMs - clock()
            if (wait > 0) delay(wait)
            last = clock()
            since = last
            runCatching { checkOnce(why) }
        }
    }

    /** 只看已有记录：名册里有哪条按 [AuthApi.shouldSwitch] 比当前这条明显更好（11-12 K20：当前入口代价 4514、另一条 1585，
     *  却要等两次 30 s 请求超时或 5 分钟定时才比，卡了近 2 分钟） */
    fun likelyBetter(): Boolean {
        val cur = current() ?: return false
        val (c, kinds) = candidates()
        return AuthApi.betterKnown(cur, c, kinds, stats)
    }

    /** 比一次；换了返回新入口 */
    suspend fun checkOnce(why: String = "manual"): String? {
        val cur = current() ?: return null
        val gen = generation()
        val (c, kinds) = candidates()
        val list = (c.map(AuthApi::normalize) + cur).distinct()
        val best = pick(list, kinds)?.let(AuthApi::normalize) ?: return null
        if (best == cur) return null
        fun tier(u: String) = stats.tier(u, kinds[u] ?: AuthApi.urlKind(u)) // 握手不通被降档的不算「更低一档」
        if (!AuthApi.shouldSwitch(tier(cur), stats.cost(cur), tier(best), stats.cost(best))) return null
        val until = clock() + idleMaxMs
        while (!idle()) {
            if (current() != cur || generation() != gen || clock() > until) return null
            delay(idlePollMs)
        }
        if (current() != cur || generation() != gen || !idle()) return null
        log("换入口（$why）：${RouteDiag.label(cur)} 代价 ${stats.cost(cur)?.toInt()} → ${RouteDiag.label(best)} 代价 ${stats.cost(best)?.toInt()}")
        switchTo(best)
        return best
    }
}

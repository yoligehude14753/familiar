// Core 回过 source_off 的源的「暂停 → 到点自动再试」状态机（纯逻辑，DataSources 持有一份）。
// 11-19 事故：Core 回 source_off 后手机停采，到期却没有任何东西去重新挂采集器，只能等用户回前台，通知断了 4 小时 43 分。
// 现在：每次回 source_off 记一次「连续被关」，按 5→10→20→30 分钟（上限 30）退避，到点由 DataSources 的定时器放开再试；
// 再试时 Core 若还关着会再回 source_off，于是再停、退避更久（不空转烧电）；一次上报被 Core 认了就清零；
// 用户在数据源页明确改开关（ingest.updated）、重新连上 Core（hello）、自愈（heal）都立即放开再试，但不清零连续次数。
package dev.yoli.pam.node

import java.util.concurrent.ConcurrentHashMap

class CoreOffGate {
    private val offUntil = ConcurrentHashMap<String, Long>()
    private val strikes = ConcurrentHashMap<String, Int>()
    private val sinceMs = ConcurrentHashMap<String, Long>()

    fun isOff(source: String, now: Long): Boolean = (offUntil[source] ?: 0L) > now
    fun offUntil(source: String): Long = offUntil[source] ?: 0L
    fun strikes(source: String): Int = strikes[source] ?: 0
    fun offSince(source: String): Long = sinceMs[source] ?: 0L
    fun anyTracked(): Boolean = offUntil.isNotEmpty()

    /** Core 又回了 source_off：已经停着就不动（不叠加次数、不延期）；否则记一次，返回这次要停多久，null＝本来就停着 */
    fun mark(source: String, now: Long): Long? {
        if (isOff(source, now)) return null
        val n = (strikes[source] ?: 0) + 1
        strikes[source] = n
        val wait = backoffMs(n)
        offUntil[source] = now + wait
        sinceMs[source] = now
        return wait
    }

    /** 放开再试（到点 / hello / heal / 数据源页改开关）。resetStrikes＝用户明确改了开关：退避从头算。返回是否真的放开了什么 */
    fun release(source: String?, resetStrikes: Boolean = false): Boolean {
        val keys = if (source == null) offUntil.keys.toList() else listOf(source)
        var changed = false
        for (k in keys) {
            if (offUntil.remove(k) != null) changed = true
            if (resetStrikes) strikes.remove(k)
        }
        if (resetStrikes && source == null) strikes.clear()
        return changed
    }

    /** 这个源上报被 Core 认了：它是开着的，连续次数清零 */
    fun ok(source: String) { strikes.remove(source); sinceMs.remove(source) }

    companion object {
        const val BASE_MS = 5 * 60_000L
        const val MAX_MS = 30 * 60_000L
        /** 第 n 次（从 1 起）连续被关后等多久再试：5、10、20、30、30… */
        fun backoffMs(n: Int): Long = if (n <= 1) BASE_MS else minOf(MAX_MS, BASE_MS shl (minOf(n, 10) - 1))
    }
}

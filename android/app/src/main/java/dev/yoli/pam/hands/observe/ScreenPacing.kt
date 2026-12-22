// 读屏的节奏（docs/design/screen-msg.md「不影响用户」）：数值由 Core 的 screen.plan 给（policies/ingest.toml [screen]，能热改），
// 问不到用默认。节奏只为不影响他，不为少读：屏幕变了安静 debounce 读一次，一直在变时从第一次变化起最多 max_wait 读一次；
// 某个 App 读一次（取节点树 + 识字）平均超过 slow_read_ms，这个 App 两次读之间至少隔「平均耗时 × slow_gap_factor」，最多 max_gap_ms。纯 Kotlin。
package dev.yoli.pam.hands.observe

import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.jsonPrimitive

data class ScreenPlan(
    val debounceMs: Long = 2_000,
    val maxWaitMs: Long = 6_000,
    val slowReadMs: Long = 150,
    val slowGapFactor: Double = 20.0,
    val maxGapMs: Long = 60_000,
    val ocr: Boolean = true,
    /** 树上读到的字少于这么多就截图识字（列表里一个字都读不出来时也截） */
    val ocrTextBelow: Int = 20,
) {
    companion object {
        fun of(o: JsonObject?): ScreenPlan {
            val d = ScreenPlan()
            if (o == null) return d
            return ScreenPlan(
                debounceMs = o.long("debounce_ms")?.coerceIn(200, 30_000) ?: d.debounceMs,
                maxWaitMs = o.long("max_wait_ms")?.coerceIn(500, 120_000) ?: d.maxWaitMs,
                slowReadMs = o.long("slow_read_ms")?.coerceIn(10, 10_000) ?: d.slowReadMs,
                slowGapFactor = runCatching { o["slow_gap_factor"]?.jsonPrimitive?.doubleOrNull }.getOrNull()?.coerceIn(1.0, 1000.0) ?: d.slowGapFactor,
                maxGapMs = o.long("max_gap_ms")?.coerceIn(1_000, 600_000) ?: d.maxGapMs,
                ocr = o.bool("ocr") ?: d.ocr,
                ocrTextBelow = o.long("ocr_text_below")?.toInt()?.coerceIn(0, 1000) ?: d.ocrTextBelow,
            )
        }
    }
}

/** 按包记读一次的平均耗时，算这个包下一次最早什么时候能读。 */
class ScreenPacing(private val now: () -> Long = { System.nanoTime() / 1_000_000 }) {
    private val cost = HashMap<String, Long>()
    private val last = HashMap<String, Long>()

    @Synchronized fun record(pkg: String, ms: Long) {
        cost[pkg] = cost[pkg]?.let { (it * 2 + ms) / 3 } ?: ms
        last[pkg] = now()
        if (cost.size > 200) cost.keys.firstOrNull()?.let { cost.remove(it); last.remove(it) }
    }

    @Synchronized fun averageMs(pkg: String): Long? = cost[pkg]

    /** 离这个包下一次能读还要等多久（毫秒）；不慢的包是 0。 */
    @Synchronized fun waitFor(pkg: String?, plan: ScreenPlan): Long {
        if (pkg == null) return 0
        val c = cost[pkg] ?: return 0
        if (c < plan.slowReadMs) return 0
        val gap = (c * plan.slowGapFactor).toLong().coerceAtMost(plan.maxGapMs)
        return ((last[pkg] ?: 0L) + gap - now()).coerceAtLeast(0L)
    }
}

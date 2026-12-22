// 手机动作只在此等一次：树与像素谁先满足就返回。
// 两个引擎调用 Settle.await；单测注入假时钟与信号。
// 不处理模型 Wait；倒计时等待由循环按模型回复的 Wait 逐次执行。
package dev.yoli.pam.hands

import dev.yoli.pam.hands.vision.ScreenDiff
import dev.yoli.pam.proto.long
import kotlinx.serialization.json.JsonObject

object Settle {
    const val POLL_MS = 350L
    /** 画面一直在动（轮播、倒计时）时最多等这么久 */
    const val STABLE_CAP_MS = 2_500L
    /** 动作后白屏（加载中）最多等这么久 */
    const val LOAD_CAP_MS = 8_000L
    /** 动作后画面还没动：至少看这么久再算落定（点下去到页面开始切换有几百毫秒） */
    const val QUIET_MS = 700L

    /** 这几个阈值由 Core policy `[phone_settle]` 随 phone.task 的 `settle` 下发；没下发（旧 Core）或值不合理时用上面的默认值。 */
    data class Config(
        val pollMs: Long = POLL_MS, val stableCapMs: Long = STABLE_CAP_MS, val loadCapMs: Long = LOAD_CAP_MS,
        val quietMs: Long = QUIET_MS,
    ) {
        companion object {
            fun parse(o: JsonObject?): Config {
                if (o == null) return Config()
                fun ms(k: String, def: Long, lo: Long, hi: Long) = o.long(k)?.takeIf { it in lo..hi } ?: def
                return Config(ms("poll_ms", POLL_MS, 100, 2_000), ms("stable_cap_ms", STABLE_CAP_MS, 0, 10_000), ms("load_cap_ms", LOAD_CAP_MS, 0, 30_000),
                    ms("quiet_ms", QUIET_MS, 0, 5_000))
            }
        }
    }

    val COUNTED = setOf("TYPE_WINDOW_STATE_CHANGED", "TYPE_WINDOW_CONTENT_CHANGED", "TYPE_VIEW_SCROLLED", "TYPE_WINDOWS_CHANGED")
    class Tree(val quietForMs: () -> Long, val changed: () -> Boolean, val close: () -> Unit = {})
    data class Outcome(val grid: IntArray?, val ms: Long, val changed: Boolean, val loading: Boolean, val by: String)

    suspend fun await(tree: Tree?, before: IntArray?, peek: suspend () -> IntArray?, now: () -> Long,
                      pause: suspend (Long) -> Unit, cfg: Config = Config()): Outcome {
        val start = now()
        var previous: IntArray? = null
        var last: IntArray? = null
        var loading = false
        var changed = false
        var nextPixel = start
        try {
            if (tree == null && before == null) return Outcome(null, 0, false, false, "cap")
            while (true) {
                var elapsed = now() - start
                if (tree != null && (tree.quietForMs() >= 400 || elapsed >= 1_000) && tree.changed())
                    return Outcome(last, elapsed, true, loading, "tree")
                if (before != null && now() >= nextPixel) {
                    val g = peek()
                    if (g == null && tree == null) return Outcome(last, now() - start, changed, loading, "cap")
                    if (g != null) {
                        last = g
                        changed = ScreenDiff.changed(before, g)
                        loading = ScreenDiff.plain(g)
                        val stable = previous?.let { !ScreenDiff.changed(it, g) } ?: false
                        previous = g
                        elapsed = now() - start
                        if (stable && !loading && (changed || elapsed >= cfg.quietMs))
                            return Outcome(g, elapsed, changed, false, "pixel")
                    }
                    nextPixel = now() + cfg.pollMs
                }
                elapsed = now() - start
                val cap = if (loading) cfg.loadCapMs else cfg.stableCapMs
                if (elapsed >= cap) return Outcome(last, elapsed, changed, loading, "cap")
                val pixelGap = if (before == null) 150L else (nextPixel - now()).coerceAtLeast(1)
                pause(minOf(150L, pixelGap, cap - elapsed))
            }
        } finally {
            tree?.close?.invoke()
        }
    }
}

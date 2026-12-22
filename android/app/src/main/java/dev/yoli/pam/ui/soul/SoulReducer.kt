// soul.state 的校验与显示归并（B:soul-avatar 规格 §5.1，契约 proto/CONTRACT.md「soul 状态」）：纯函数，JVM 单元测试覆盖（SoulReducerTest）。
// 每个会话一个槽，新事件整体替换旧的；ttl 以客户端收到时起算，到期显示 next；底色之间切换去抖 events.base_debounce_ms。
// 与 web/src/components/soul/reducer.ts 同一套规则。
package dev.yoli.pam.ui.soul

import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull

val MOODS = listOf("idle", "listening", "thinking", "working", "sleepy", "happy", "excited", "surprised", "concerned", "sad", "proud", "playful")

data class SoulIn(val mood: String, val action: String?, val emoji: String?, val intensity: Double, val ttlMs: Long, val next: String)
/** quiet：来自快照、补推或过期事件（E4），只恢复状态，mood 变了也不播入场动作 */
data class Slot(val s: SoulIn, val at: Long, val prev: String, val changedAt: Long, val quiet: Boolean = false)
data class SoulView(val mood: String, val intensity: Double, val loop: String?, val leftMs: Long)

object SoulReducer {
    private val letterDigitSpace = Regex("[\\p{L}\\p{N}\\s]")

    /** 单个 emoji：不超过 maxUtf16 个 UTF-16 码元，不含字母、数字、空白，至少一个码点在 emoji / 符号区 */
    fun validEmoji(e: String?, maxUtf16: Int = 16): String? {
        if (e.isNullOrEmpty() || e.length > maxUtf16 || letterDigitSpace.containsMatchIn(e)) return null
        val ok = e.codePoints().anyMatch { cp -> cp >= 0x1F000 || cp in 0x2600..0x27BF || cp in 0x2B00..0x2BFF || cp in 0x2190..0x21FF || cp == 0x2764 || cp in 0x1F1E6..0x1F1FF || cp in 0x2300..0x23FF }
        return if (ok) e else null
    }

    fun knownAction(p: SoulPolicy, a: String?): String? {
        if (a.isNullOrEmpty()) return null
        return if (p.obj("action.ms").containsKey(a) || a in p.strs("action.loops")) a else null
    }

    private fun JsonObject.s(k: String) = (this[k] as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull
    private fun JsonObject.n(k: String) = (this[k] as? JsonPrimitive)?.takeIf { !it.isString }?.doubleOrNull

    /** E1：mood 不认识按 idle；action 不认识丢掉；intensity 非数字 0.6、夹 0–1；emoji 不合格丢掉；情绪类 ttl 夹到范围 */
    fun validate(p: SoulPolicy, j: JsonObject): SoulIn {
        val mood = j.s("mood")?.takeIf { it in MOODS } ?: "idle"
        val intensity = j.n("intensity")?.coerceIn(0.0, 1.0) ?: p.d("events.default_intensity", 0.6)
        var ttl = (j.n("ttl_ms") ?: 0.0).toLong().coerceAtLeast(0)
        if (mood !in p.strs("events.base_moods").ifEmpty { listOf("idle", "listening", "thinking", "working", "sleepy") }) {
            val lo = p.d("events.overlay_ttl_min_ms", 1200.0).toLong()
            val hi = p.d("events.overlay_ttl_max_ms", 30000.0).toLong()
            ttl = if (ttl > 0) ttl.coerceIn(lo, hi) else p.d("events.overlay_ttl_default_ms", 4000.0).toLong()
        }
        return SoulIn(mood, knownAction(p, j.s("action")), validEmoji(j.s("emoji"), p.d("bubble.max_utf16", 16.0).toInt()),
            intensity, ttl, j.s("next")?.takeIf { it in MOODS } ?: "idle")
    }

    fun apply(prev: Slot?, s: SoulIn, now: Long, p: SoulPolicy, quiet: Boolean = false): Slot {
        val shown = if (prev != null) display(prev, now, p).mood else "idle"
        return Slot(s, now, shown, if (shown == s.mood) (prev?.changedAt ?: now) - 1_000_000_000L else now, quiet)
    }

    fun display(slot: Slot?, now: Long, p: SoulPolicy): SoulView {
        if (slot == null) return SoulView("idle", 0.5, null, 0)
        val s = slot.s
        if (s.ttlMs > 0 && now - slot.at >= s.ttlMs) return SoulView(s.next, 0.5, null, 0)
        val base = p.strs("events.base_moods")
        val deb = p.d("events.base_debounce_ms", 300.0).toLong()
        if (slot.prev in base && s.mood in base && slot.prev != s.mood && now - slot.changedAt < deb) return SoulView(slot.prev, 0.5, null, deb - (now - slot.changedAt))
        val loop = s.action?.takeIf { it in p.strs("action.loops") }
        return SoulView(s.mood, s.intensity, loop, if (s.ttlMs > 0) s.ttlMs - (now - slot.at) else 0)
    }

    /** E4：补推（seq ≤ hello 时的 soul.seq）或收到时已过 stale_ms 的事件只恢复状态，不播动作、不出气泡 */
    fun playable(seq: Long?, helloSeq: Long, ageMs: Long, p: SoulPolicy): Boolean {
        if (seq != null && seq > 0 && seq <= helloSeq) return false
        return ageMs <= p.d("events.stale_ms", 2000.0).toLong()
    }

    /** 快照里 ttl_ms 是剩余时间，不带 action */
    fun fromSnapshot(p: SoulPolicy, j: JsonObject, now: Long): Slot {
        val v = validate(p, JsonObject(j - "action" - "emoji"))
        val ttl = (j.n("ttl_ms") ?: 0.0).toLong().coerceAtLeast(0)
        return Slot(v.copy(ttlMs = ttl), now, v.mood, now - 1_000_000_000L, quiet = true)
    }

    /** E7 旧 Core 兼容：没有引擎时按 delta.* 推出底色 */
    fun compat(event: String): Pair<String, String?>? = when (event) {
        "delta.message_start" -> "thinking" to null
        "delta.tool_started" -> "working" to null
        "delta.turn_done" -> "idle" to null
        else -> null
    }

    fun bubbleHold(p: SoulPolicy, ttl: Long): Long {
        val lo = p.d("bubble.hold_min_ms", 1200.0).toLong(); val hi = p.d("bubble.hold_max_ms", 4000.0).toLong()
        return if (ttl > 0) ttl.coerceIn(lo, hi) else p.d("bubble.hold_default_ms", 2400.0).toLong()
    }
}

// 曝光判定（纯逻辑，单元测试覆盖）：可见比例 ≥ minFraction 且连续停留 ≥ minDwellMs 才算看过；
// drain() 取出待上报的 id 与平均停留时长，已上报的不再重复。
package dev.yoli.pam.ui

class SeenTracker(private val minFraction: Float = 0.6f, private val minDwellMs: Long = 800) {
    private val since = HashMap<String, Long>()
    private val pending = LinkedHashMap<String, Long>()
    private val reported = HashSet<String>()

    /** visible：id → 可见比例（0–1）；already：Core 已标记 seen 的 id。 */
    fun update(visible: Map<String, Float>, now: Long, already: Set<String> = emptySet()) {
        since.keys.retainAll { (visible[it] ?: 0f) >= minFraction }
        for ((id, f) in visible) {
            if (f < minFraction || id in reported || id in already) continue
            val t0 = since.getOrPut(id) { now }
            if (now - t0 >= minDwellMs) pending[id] = now - t0
        }
    }

    fun drain(): Pair<List<String>, Long?> {
        if (pending.isEmpty()) return emptyList<String>() to null
        val ids = pending.keys.toList()
        val avg = pending.values.average().toLong()
        reported += ids
        pending.clear()
        ids.forEach { since.remove(it) }
        return ids to avg
    }

    companion object {
        /** 列表项在视口里的可见比例。 */
        fun fraction(offset: Int, size: Int, viewportStart: Int, viewportEnd: Int): Float {
            if (size <= 0) return 0f
            val top = maxOf(offset, viewportStart)
            val bottom = minOf(offset + size, viewportEnd)
            return ((bottom - top).coerceAtLeast(0).toFloat() / size).coerceIn(0f, 1f)
        }
    }
}

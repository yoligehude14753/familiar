// 出处：nanoMuse android/src/android/app/src/main/java/com/openminis/app/accessibility/NodeRegistry.kt（GPL-3.0-or-later，commit f86708a）
// AccessibilityNodeInfo 每次枚举都是新对象，没有持久身份；ui.tree 给每个节点发一个短 id，几秒后 ui.tap node_id 还能找回它。60 秒过期。
package dev.yoli.pam.accessibility

import android.view.accessibility.AccessibilityNodeInfo
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong

class NodeRegistry {
    private data class Entry(val node: AccessibilityNodeInfo, val createdAt: Long)

    private val map = ConcurrentHashMap<String, Entry>()
    private val seq = AtomicLong(0)

    fun put(node: AccessibilityNodeInfo): String {
        evictExpired()
        val id = java.lang.Long.toString(seq.incrementAndGet() and 0xFFFFFL, 36).padStart(4, '0')
        map[id] = Entry(node, System.currentTimeMillis())
        return id
    }

    fun get(id: String): AccessibilityNodeInfo? {
        val e = map[id] ?: return null
        if (System.currentTimeMillis() - e.createdAt > TTL_MS) {
            map.remove(id)
            return null
        }
        return e.node
    }

    fun clear() = map.clear()

    private fun evictExpired() {
        val now = System.currentTimeMillis()
        map.entries.removeIf { now - it.value.createdAt > TTL_MS }
    }

    companion object {
        const val TTL_MS = 60_000L
    }
}

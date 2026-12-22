package dev.yoli.pam.node

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.SourceFix
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** 推过来的输入断线不丢（FAMILIAR 主动性设计 §2）：断线期间产生的事件连上后全部按序到达、回应丢了重发也不重复 */
class DataOutboxTest {
    /** 和 Core device_data.publish 一样：按（源, 队列）记收到的最大序号，不大于它的算重发；online=false 发不出去，loseAck=true 收下了但回应丢了 */
    private class FakeCore {
        var online = false
        var loseAck = false
        val got = mutableMapOf<String, MutableList<String>>()
        val batches = mutableListOf<Int>()
        private val marks = mutableMapOf<String, Pair<String, Long>>()

        suspend fun send(source: String, queue: String, items: List<JsonObject>, seqs: List<Long>): Long? {
            if (!online) return null
            batches += items.size
            val last = marks[source]?.takeIf { it.first == queue }?.second ?: 0L
            items.zip(seqs).filter { it.second > last }.forEach { got.getOrPut(source) { mutableListOf() } += it.first["text"]!!.jsonPrimitive.content }
            val acked = maxOf(last, seqs.max())
            marks[source] = queue to acked
            return if (loseAck) null else acked
        }
    }

    private fun item(t: String) = jsonOf("text" to t)

    @Test fun offlineEventsAllArriveInOrderAfterReconnect() = runBlocking {
        val store = MemoryOutbox("q1")
        val core = FakeCore()
        val sender = OutboxSender(store, core::send)
        // 断线期间：通知 5 条、短信 2 条，期间试过几次补传都发不出去
        (1..3).forEach { store.add("notifications", listOf(item("n$it")), 1000L) }
        assertEquals(0, sender.drain({ true }, 1000L))
        store.add("sms", listOf(item("s1"), item("s2")), 1000L)
        store.add("notifications", listOf(item("n4"), item("n5")), 1000L)
        assertEquals(0, sender.drain({ true }, 1000L))
        assertEquals(5, store.count("notifications"))
        // 连上
        core.online = true
        assertEquals(7, sender.drain({ true }, 2000L))
        assertEquals(listOf("n1", "n2", "n3", "n4", "n5"), core.got["notifications"])
        assertEquals(listOf("s1", "s2"), core.got["sms"])
        assertEquals(0, store.count("notifications") + store.count("sms"))
    }

    @Test fun lostAckResendIsNotDuplicated() = runBlocking {
        val store = MemoryOutbox("q1")
        val core = FakeCore().apply { online = true; loseAck = true }
        val sender = OutboxSender(store, core::send)
        store.add("notifications", listOf(item("a"), item("b")), 0L)
        sender.drain({ true }, 0L) // Core 收下了，回应丢了：手机这边留着
        assertEquals(2, store.count("notifications"))
        store.add("notifications", listOf(item("c")), 0L)
        core.loseAck = false
        sender.drain({ true }, 0L) // 原样重发 a、b，带上 c
        assertEquals(listOf("a", "b", "c"), core.got["notifications"])
        assertEquals(0, store.count("notifications"))
    }

    @Test fun bigBacklogGoesInBatchesOfAtMost200() = runBlocking {
        val store = MemoryOutbox()
        val core = FakeCore().apply { online = true }
        store.add("notifications", (1..450).map { item("n$it") }, 0L)
        assertEquals(450, OutboxSender(store, core::send).drain({ true }, 0L))
        assertEquals(listOf(200, 200, 50), core.batches)
        assertEquals((1..450).map { "n$it" }, core.got["notifications"])
    }

    @Test fun capsExpiryAndSwitchedOffSources() = runBlocking {
        val store = MemoryOutbox()
        store.add("location", (1..OutboxLimits.PER_SOURCE_MAX + 10).map { item("l$it") }, 0L)
        assertEquals(OutboxLimits.PER_SOURCE_MAX, store.count("location"))
        assertEquals("l11", store.peek("location", 1).single().item["text"]!!.jsonPrimitive.content) // 丢的是最旧的
        store.add("sms", listOf(item("old")), 0L)
        store.add("sms", listOf(item("new")), OutboxLimits.MAX_AGE_MS)
        store.prune(OutboxLimits.MAX_AGE_MS + 1)
        assertEquals(listOf("new"), store.peek("sms", 10).map { it.item["text"]!!.jsonPrimitive.content })
        val core = FakeCore().apply { online = true }
        OutboxSender(store, core::send).drain({ it == "sms" }, OutboxLimits.MAX_AGE_MS + 1) // 位置的开关关了：整源丢，不报
        assertEquals(0, store.count("location"))
        assertTrue("location" !in core.got)
    }

    /** T-113：Core 说某个源关着（source_off）时这个源整源丢、不重发，别的源照发；Core 落库出错（回 null）的不删，下次重发 */
    @Test fun coreSaysSourceOffDropsThatSourceOnly() = runBlocking {
        val store = MemoryOutbox("q1")
        val core = FakeCore().apply { online = true }
        store.add("sms", listOf(item("s1")), 0L)
        store.add("notifications", listOf(item("n1")), 0L)
        val sender = OutboxSender(store) { source, q, items, seqs -> if (source == "sms") OutboxSender.OFF else core.send(source, q, items, seqs) }
        assertEquals(1, sender.drain({ true }, 0L))
        assertEquals(0, store.count("sms"))
        assertEquals(listOf("n1"), core.got["notifications"])
        store.add("notifications", listOf(item("n2")), 0L)
        OutboxSender(store) { _, _, _, _ -> null }.drain({ true }, 0L)
        assertEquals(1, store.count("notifications"))
    }

    /** S18-F3：一个源一直被 Core 拒（store_failed 之类，回 SKIP）时，这个源留着下次再发，排在它后面的源照常发上去 */
    @Test fun oneRejectedSourceDoesNotBlockOthers() = runBlocking {
        val store = MemoryOutbox("q1")
        val core = FakeCore().apply { online = true }
        store.add("sms", listOf(item("s1")), 0L)
        store.add("notifications", listOf(item("n1")), 0L)
        val sender = OutboxSender(store) { source, q, items, seqs -> if (source == "sms") OutboxSender.SKIP else core.send(source, q, items, seqs) }
        assertEquals(1, sender.drain({ true }, 0L))
        assertEquals(listOf("n1"), core.got["notifications"])
        assertEquals(1, store.count("sms"))
        assertEquals(1, OutboxSender(store, core::send).drain({ true }, 0L)) // Core 好了：留着的那条补上
        assertEquals(listOf("s1"), core.got["sms"])
    }

    @Test fun sourceFixKeepsOnlyPhoneSideFixes() {
        val fixes = jsonOf("platform" to "android", "fixes" to listOf(
            jsonOf("source" to "android.notifications", "fix" to "notification_access"),
            jsonOf("source" to "android.sms", "fix" to "app_permissions"),
            jsonOf("source" to "android.photos", "fix" to "app_permissions"),
            jsonOf("source" to "mac.fs", "fix" to "mac_permissions"),
        ))
        assertEquals(listOf("notification_access", "app_permissions"), SourceFix.parse(fixes))
        assertEquals(emptyList<String>(), SourceFix.parse(null))
    }
}

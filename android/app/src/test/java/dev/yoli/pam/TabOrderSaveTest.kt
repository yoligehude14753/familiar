// 主栏保存（TabOrder.save）：没换位不重发；连着改几次时回包乱序，只认最后一次发出去的回包。
// 运行：./gradlew :app:testCnDebugUnitTest --tests '*TabOrderSaveTest'
package dev.yoli.pam

import dev.yoli.pam.ui.TabOrder
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Test

class TabOrderSaveTest {
    private fun obj(pinned: List<String>, custom: Boolean) = JsonObject(mapOf("pinned" to JsonArray(pinned.map(::JsonPrimitive)), "custom" to JsonPrimitive(custom)))
    private fun pinnedOf(p: JsonObject) = (p["pinned"] as JsonArray).map { (it as JsonPrimitive).content }

    @Test fun unchangedOrderIsNotSentAgain() = runBlocking {
        val calls = mutableListOf<String>()
        TabOrder.resetForTest({ m, p -> calls += m; obj(pinnedOf(p), true) }, this)
        TabOrder.applyRemote(obj(listOf("chat", "memory"), true))
        TabOrder.save(listOf("chat", "memory")); yield() // 长按拖了一下，松手时顺序没变
        TabOrder.save(listOf("memory")); yield()           // 聊天不在会补到最前，规整后一样
        assertEquals(emptyList<String>(), calls)
        TabOrder.save(listOf("chat", "feed")); yield()     // 真换了才发
        assertEquals(listOf("nav.bar.set"), calls)
        TabOrder.resetForTest(null, null)
    }

    @Test fun lateReplyOfAnEarlierSaveDoesNotPutTheOldOrderBack() = runBlocking {
        val gates = mutableListOf<CompletableDeferred<Unit>>()
        TabOrder.resetForTest({ _, p ->
            val ids = pinnedOf(p); val g = CompletableDeferred<Unit>(); gates += g; g.await(); obj(ids, true)
        }, this)
        TabOrder.applyRemote(obj(listOf("chat", "memory"), true))
        TabOrder.save(listOf("chat", "feed")); yield()
        TabOrder.save(listOf("chat", "goals")); yield()
        assertEquals(2, gates.size)
        gates[1].complete(Unit); yield()   // 后发的先回
        gates[0].complete(Unit); yield(); yield() // 先发的晚到
        assertEquals(listOf("chat", "goals"), TabOrder.state.value)
        TabOrder.resetForTest(null, null)
    }
}

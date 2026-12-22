// 首屏缓存（net/ViewCache.kt + ui/Components.kt 的 LoaderCache + ChatLogic 的恢复规则）：
// 按「这台 Familiar + 这个主人」隔开、清会话全删、空列表不当内容、冷启动先画上次的主聊天但不覆盖已有内容。
package dev.yoli.pam

import dev.yoli.pam.net.ViewCache
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.LoaderCache
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class ViewCacheTest {
    @get:Rule val tmp = TemporaryFolder()

    private var scope: String? = ViewCache.scopeOf("host-a", "owner-1")
    private fun cache() = ViewCache(tmp.root.resolve("vc"), { scope })

    @Test fun roundTripSurvivesNewInstance() {
        val c = cache()
        c.put(ViewCache.CHAT_MAIN, """{"messages":[]}""")
        c.flush()
        // 新实例（进程重启）从磁盘读到
        assertEquals("""{"messages":[]}""", cache().get(ViewCache.CHAT_MAIN))
    }

    @Test fun otherHostOrOwnerReadsNothing() {
        val c = cache()
        c.put(ViewCache.GOALS_P1, "[1]"); c.flush()
        scope = ViewCache.scopeOf("host-b", "owner-1"); assertNull(cache().get(ViewCache.GOALS_P1))
        scope = ViewCache.scopeOf("host-a", "owner-2"); assertNull(cache().get(ViewCache.GOALS_P1))
        scope = ViewCache.scopeOf("host-a", "owner-1"); assertEquals("[1]", cache().get(ViewCache.GOALS_P1))
    }

    @Test fun noSessionMeansNoCache() {
        scope = null
        val c = cache()
        c.put(ViewCache.GOALS_P1, "[1]"); c.flush()
        assertNull(c.get(ViewCache.GOALS_P1))
        assertNull(ViewCache.scopeOf("", ""))
        scope = ViewCache.scopeOf("host-a", "owner-1")
        assertNull(cache().get(ViewCache.GOALS_P1)) // 没登录时没有写进去
    }

    @Test fun clearDeletesEverythingIncludingOtherScopes() {
        val c = cache()
        c.put(ViewCache.GOALS_P1, "[1]")
        scope = ViewCache.scopeOf("host-b", "owner-9"); c.put(ViewCache.TASKS, "[2]"); c.flush()
        c.clear(); c.flush()
        scope = ViewCache.scopeOf("host-a", "owner-1"); assertNull(cache().get(ViewCache.GOALS_P1))
        scope = ViewCache.scopeOf("host-b", "owner-9"); assertNull(cache().get(ViewCache.TASKS))
        assertNull(c.get(ViewCache.TASKS))
    }

    @Test fun removeAndOversizeDropTheEntry() {
        val c = cache()
        c.put(ViewCache.CHAT_MAIN, "{}"); c.flush()
        c.remove(ViewCache.CHAT_MAIN); c.flush()
        assertNull(cache().get(ViewCache.CHAT_MAIN))
        c.put(ViewCache.CHAT_MAIN, "{}")
        c.put(ViewCache.CHAT_MAIN, "x".repeat(ViewCache.MAX_BYTES + 1)); c.flush() // 太大：不存，旧的也删掉，不留过期内容
        assertNull(cache().get(ViewCache.CHAT_MAIN))
    }

    @Test fun corruptFileIsJustAMiss() {
        val c = cache()
        c.put(ViewCache.GOALS_P1, "not json"); c.flush()
        val lc = LoaderCache.objs(ViewCache.GOALS_P1)
        val raw = cache().get(ViewCache.GOALS_P1)!!
        assertNull(runCatching { lc.decode(kotlinx.serialization.json.Json.parseToJsonElement(raw)) }.getOrNull())
    }

    @Test fun loaderCacheListRoundTripAndEmptyIsNotContent() {
        val lc = LoaderCache.objs(ViewCache.GOALS_P1)
        val goals: List<JsonObject> = listOf(jsonOf("goal_id" to "g1", "title" to "跑步"), jsonOf("goal_id" to "g2"))
        val back = lc.decode(kotlinx.serialization.json.Json.parseToJsonElement(lc.encode(goals).toString()))
        assertEquals(goals, back)
        // 缓存里是空列表：当没有缓存（不先闪「还没有」）；不是数组也当没有
        assertNull(lc.decode(JsonArray(emptyList())))
        assertNull(lc.decode(jsonOf("goals" to 1)))
    }

    @Test fun restoreOnlyIntoEmptyMainChatBeforeHistoryArrives() {
        assertTrue(ChatLogic.canRestore(isMain = true, loaded = false, empty = true))
        assertFalse(ChatLogic.canRestore(isMain = true, loaded = true, empty = true)) // 历史已经回来了
        assertFalse(ChatLogic.canRestore(isMain = true, loaded = false, empty = false)) // 已有内容不覆盖
        assertFalse(ChatLogic.canRestore(isMain = false, loaded = false, empty = true)) // 切去旁聊了
    }

    @Test fun restoredMessagesAreNeverStreaming() {
        val msgs = listOf(
            ChatMsg("m1", "user", "你好"),
            ChatMsg("m2", "assistant", "我在……", streaming = true),
            ChatMsg("m3", "system", "不进历史"),
        )
        val r = ChatLogic.restorable(msgs)
        assertEquals(listOf("m1", "m2"), r.map { it.id })
        assertTrue(r.none { it.streaming })
        assertNotNull(r.firstOrNull { it.id == "m2" })
    }
}

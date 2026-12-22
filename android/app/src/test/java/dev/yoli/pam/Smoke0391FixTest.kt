// 0.3.9.1 Android 冒烟修复：A2 产物卡重复、A3「重新连接」没反应、A4 搜索 / 打开网页文案、A6 停止键无结果、A7 卡片按钮第一下被吞。
package dev.yoli.pam

import androidx.compose.foundation.OverscrollEffect
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.nestedscroll.NestedScrollSource
import androidx.compose.ui.unit.Velocity
import dev.yoli.pam.ui.BrowserReconnect
import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.Presentation
import dev.yoli.pam.ui.TapThroughOverscroll
import dev.yoli.pam.ui.toolActivityRes
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class Smoke0391FixTest {
    // A4：Core 发 web_search / web_fetch.open，以前按前缀 web 全落到「正在浏览网页…」
    @Test fun webToolsGetTheirOwnActivity() {
        assertEquals(R.string.act_search, toolActivityRes("web_search"))
        assertEquals(R.string.act_open_page, toolActivityRes("web_fetch.open"))
        assertEquals(R.string.act_open_page, toolActivityRes("web_fetch"))
        assertEquals(R.string.act_browse, toolActivityRes("web_fetch.find"))
        assertEquals(R.string.act_browse, toolActivityRes("web_fetch.cite"))
        // 别名和兜底不变
        assertEquals(R.string.act_search, toolActivityRes("browser.search"))
        assertEquals(R.string.act_open_page, toolActivityRes("browser.open"))
        assertEquals(R.string.act_browse, toolActivityRes("web_other"))
        assertEquals(R.string.act_generic, toolActivityRes("something_new"))
    }

    private fun card(id: String, kind: String = "file", art: String? = null) =
        Presentation(id, kind, JsonObject(if (art != null) mapOf("artifact_id" to JsonPrimitive(art)) else emptyMap()))

    // A2：同一产物在一条消息里被引用两次，只画一张
    @Test fun sameArtifactCardShownOnce() {
        val ps = listOf(card("p1", art = "art_c7"), card("p2", art = "art_c7"), card("p3", art = "art_x"))
        assertEquals(listOf("p1", "p3"), ChatLogic.dedupeCards(ps).map { it.id })
    }

    @Test fun dedupeKeepsDifferentKindsAndCardsWithoutArtifact() {
        val ps = listOf(card("p1", "file", "a"), card("p2", "letter", "a"), card("p3", "option"), card("p4", "option"), card("p1", "file", "a"))
        assertEquals(listOf("p1", "p2", "p3", "p4"), ChatLogic.dedupeCards(ps).map { it.id })
    }

    // A6：停止键按了一定要发出去；主聊天 id 还没解析出来时用别名 main
    @Test fun stopAlwaysHasATargetInMainChat() {
        assertEquals("s1", ChatLogic.stopTarget("s1", "m", true))
        assertEquals("m", ChatLogic.stopTarget(null, "m", true))
        assertEquals("main", ChatLogic.stopTarget(null, null, true))
        assertNull(ChatLogic.stopTarget(null, null, false))
    }

    @Test fun stopRetriesOnlyTransportFailures() {
        assertTrue(ChatLogic.stopRetryable("offline"))
        assertTrue(ChatLogic.stopRetryable("timeout"))
        assertTrue(ChatLogic.stopRetryable("disconnected"))
        assertFalse(ChatLogic.stopRetryable("not_found"))
        assertFalse(ChatLogic.stopRetryable(null))
    }

    // A8：Core 只回可见消息，一页不满不等于到顶；拉空或没长出新消息才算到顶
    @Test fun shortPageIsNotTheTop() {
        assertTrue(ChatLogic.hasOlder(got = 7, grew = true))
        assertFalse(ChatLogic.hasOlder(got = 0, grew = false))
        assertFalse(ChatLogic.hasOlder(got = 30, grew = false)) // Core 没理会 before、回了已有的那批
    }

    // A3：页里没接住「重新连接」就整页重载
    @Test fun reconnectFallsBackToReload() {
        assertFalse(BrowserReconnect.needReload("true"))
        assertTrue(BrowserReconnect.needReload("false"))
        assertTrue(BrowserReconnect.needReload("null"))
        assertTrue(BrowserReconnect.needReload(null))
        assertTrue(BrowserReconnect.stalled(clickedAt = 1000, lastPostAt = 900))
        assertFalse(BrowserReconnect.stalled(clickedAt = 1000, lastPostAt = 1200))
    }

    // A7：回弹没收完时容器会把按下当成「停住滚动」吃掉；包一层后照常转发，只是不报告进行中
    @Test fun overscrollNeverReportsInProgress() {
        var scrolled: Offset? = null
        var flung: Velocity? = null
        val inner = object : OverscrollEffect {
            override fun applyToScroll(delta: Offset, source: NestedScrollSource, performScroll: (Offset) -> Offset): Offset { scrolled = delta; return performScroll(delta) }
            override suspend fun applyToFling(velocity: Velocity, performFling: suspend (Velocity) -> Velocity) { flung = velocity; performFling(velocity) }
            override val isInProgress = true
        }
        val o = TapThroughOverscroll(inner)
        assertFalse(o.isInProgress)
        assertEquals(Offset(0f, 5f), o.applyToScroll(Offset(0f, 5f), NestedScrollSource.UserInput) { it })
        assertEquals(Offset(0f, 5f), scrolled)
        runBlocking { o.applyToFling(Velocity(0f, 9f)) { it } }
        assertEquals(Velocity(0f, 9f), flung)
    }
}

// 清空对话（chat.clear）的纯逻辑：分界点之前的去掉、本机在发的和没办完的事留着并排最上、翻页游标、审批卡过滤、分隔行位置、顶部「已清空 · 撤销」何时在。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ChatClearTest {
    private val t = 1_800_000_000_000L
    private fun m(id: String, at: Long, role: String = "assistant") = ChatMsg(id, role, id, createdAt = (at / 1000.0).toString())

    @Test fun applyDropsBeforeCutKeepsOpenAndLocal() {
        val msgs = listOf(m("a", t - 3000), m("card", t - 2000), m("b", t - 1000), m("local-1", t - 500, "user"), m("c", t + 1000))
        val out = ChatClear.apply(msgs, t, setOf("card"))
        assertEquals(listOf("card", "local-1", "c"), out.map { it.id })
        assertTrue(out[0].kept && out[0].cleared)
        assertFalse(out[2].kept || out[2].cleared)
    }

    @Test fun applyMatchesToolsRowOfKeptMessage() {
        val out = ChatClear.apply(listOf(m("card:tools", t - 10), m("card", t - 5)), t, setOf("card"))
        assertEquals(listOf("card:tools", "card"), out.map { it.id })
        assertTrue(out.all { it.kept })
    }

    @Test fun applyIsIdempotent() {
        val once = ChatClear.apply(listOf(m("card", t - 5), m("x", t + 5)), t, setOf("card"))
        assertEquals(once, ChatClear.apply(once, t, setOf("card")))
    }

    @Test fun messagesAfterClearShowNormally() {
        val out = ChatClear.apply(listOf(m("proactive", t + 60_000), m("task", t + 120_000)), t, emptySet())
        assertEquals(listOf("proactive", "task"), out.map { it.id })
        assertTrue(out.none { it.kept || it.cleared })
    }

    @Test fun oldestSkipsKeptAndLocal() {
        val msgs = ChatClear.keptFirst(listOf(m("x", t + 5), m("card", t - 5).copy(kept = true), m("local-2", t + 9)))
        assertEquals("card", msgs[0].id)
        assertEquals("x", ChatClear.oldestId(msgs))
        assertEquals("card", ChatClear.oldestId(listOf(m("card", t - 5).copy(kept = true))))
    }

    @Test fun approvalFilter() {
        assertTrue(ChatClear.showApproval("approved", t / 1000 - 10, null))
        assertTrue(ChatClear.showApproval("pending", t / 1000 - 10, t))
        assertFalse(ChatClear.showApproval("approved", t / 1000 - 10, t))
        assertTrue(ChatClear.showApproval("approved", t / 1000 + 10, t))
        assertFalse(ChatClear.showApproval("denied", t - 10, t)) // 毫秒也认
    }

    @Test fun dividerAfterLastClearedRun() {
        val wide = listOf(m("a", 1).copy(cleared = true), m("b", 2).copy(cleared = true), m("c", t + 1))
        assertEquals("b", ChatClear.lastCleared(wide))
        assertEquals("k", ChatClear.lastCleared(listOf(m("k", 1).copy(cleared = true, kept = true), m("c", t + 1))))
        assertNull(ChatClear.lastCleared(listOf(m("c", t + 1))))
    }

    @Test fun undoRowWhileUndoableAndNothingSent() {
        val now = t
        val after = listOf(m("p1", t + 1000), m("card", t - 5).copy(kept = true, cleared = true))
        assertEquals("clr_1", ChatClear.undoRow("clr_1", now + 60_000, false, after, now)) // 主动消息、没办完的事不算
        assertNull(ChatClear.undoRow("clr_1", now + 60_000, false, after + m("local-1", t + 2000, "user"), now)) // 清空后发了消息
        assertNull(ChatClear.undoRow("clr_1", now - 1, false, after, now)) // 过了撤销时间
        assertNull(ChatClear.undoRow("clr_1", now + 60_000, true, after, now)) // 在看清空前的
        assertNull(ChatClear.undoRow(null, now + 60_000, false, emptyList(), now))
    }
}

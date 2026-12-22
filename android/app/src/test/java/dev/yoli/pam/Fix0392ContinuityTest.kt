// 0.3.9.1 冒烟 A8（Android）：冷启动时主聊天不再被补推来的别的会话事件劫持；审批卡按时间插回消息之间，没有 messageId 的旧卡不再堆在末尾。
package dev.yoli.pam

import dev.yoli.pam.ui.Approval
import dev.yoli.pam.ui.ApprovalCard
import dev.yoli.pam.ui.ApprovalRows
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.ChatViewModel
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class Fix0392ContinuityTest {
    private val t = 1_794_312_000_000L
    private fun msg(id: String, at: Long, role: String = "assistant") = ChatMsg(id, role, id, createdAt = (t + at).toString())
    private fun card(id: String, at: Long, status: String = "approved", messageId: String? = null) =
        Approval(id, ApprovalCard("send"), status, null, false, "schedule", "", "main", messageId, if (at <= 0) 0 else t + at)

    @Test fun mainChatOnlyTakesMainSessionEvents() {
        // 冷启动：sessions.list 还没回（mainSessionId=null），补推的第一批是 Mac 旁聊 ses_7e83… 的事件
        assertFalse(ChatViewModel.isMainEvent("ses_7e83de952c76", null))
        assertTrue(ChatViewModel.isMainEvent("main", null))
        assertTrue(ChatViewModel.isMainEvent("main", "main"))
        assertFalse(ChatViewModel.isMainEvent("ses_732bbdf4a288", "main"))
    }

    @Test fun approvalsPlacedByTimeNotPiledAtBottom() {
        val ms = listOf(msg("u1", 1000, "user"), msg("a1", 2000), msg("u2", 5000, "user"), msg("a2", 6000))
        val cards = listOf(card("cron", 3000), card("old", 500), card("pend", 400, "pending"), card("hit", 9000, "denied", "a1"),
            card("miss", 5500, messageId = "msg_tool_step"), card("nots", 0))
        fun ids(rows: List<Any>) = rows.map { if (it is ChatMsg) it.id else (it as Approval).id }
        // 翻到顶：更早的已决定卡在最前；定时任务发的卡（没有 messageId）按时间插回；最后只剩待批的和没有时间的
        assertEquals(listOf("old", "u1", "a1", "cron", "hit", "u2", "miss", "a2", "pend", "nots"), ids(ApprovalRows.build(ms, ms, cards, hasMore = false)))
        // 没翻到顶：比已加载消息都早的已决定卡先不画
        assertEquals(listOf("u1", "a1", "cron", "hit", "u2", "miss", "a2", "pend", "nots"), ids(ApprovalRows.build(ms, ms, cards, hasMore = true)))
        // 秒级时间戳也认
        val secs = Approval("s", ApprovalCard("send"), "approved", null, false, "schedule", "", "main", null, (t + 3000) / 1000)
        assertEquals(listOf("u1", "a1", "s", "u2", "a2"), ids(ApprovalRows.build(ms, ms, listOf(secs), hasMore = false)))
    }
}

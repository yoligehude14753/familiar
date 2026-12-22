// 重拉历史时手机任务卡的结算（ChatLogic.mergeHistory / settlePhone）：本地工具步（带耗时）以本地为准，
// 但漏了结束事件的手机卡要以历史里已结束的那份为准；历史比本地旧时不倒退。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ChatHistoryPhoneCardTest {
    private fun card(ended: Boolean, state: String = if (ended) "done" else "working") = PhoneCardInfo(runId = "r1", title = "t", state = state, ended = ended)
    private fun tool(id: String, phone: PhoneCardInfo?, name: String = "phone.use") = ToolCall(id, name, "ok", startedMs = 1000, endedMs = 2000, phone = phone)
    private fun msg(vararg t: ToolCall) = ChatMsg("m1", "assistant", "好", tools = t.toList())

    @Test fun historyEndedCardReplacesLocalWorkingCardEvenWhenLocalToolsWin() {
        val out = ChatLogic.mergeHistory(listOf(msg(tool("t1", card(false)))), listOf(msg(tool("t1", card(true)))))
        assertTrue(out[0].tools[0].phone!!.ended)
        assertEquals(1000L, out[0].tools[0].startedMs) // 本地耗时仍在
    }

    @Test fun olderWorkingHistoryNeverReopensAnEndedLocalCardAndKeepsNewerProgress() {
        val ended = ChatLogic.mergeHistory(listOf(msg(tool("t1", card(true)))), listOf(msg(tool("t1", card(false)))))
        assertTrue(ended[0].tools[0].phone!!.ended)
        val choose = ChatLogic.mergeHistory(listOf(msg(tool("t1", card(false, "choose")))), listOf(msg(tool("t1", card(false, "working")))))
        assertEquals("choose", choose[0].tools[0].phone!!.state)
    }

    @Test fun otherToolsAndUnmatchedPhoneCardsAreUntouched() {
        val plain = tool("t2", null, "web_search")
        val out = ChatLogic.settlePhone(listOf(plain, tool("t3", card(false))), listOf(tool("t2", card(true)), tool("t9", card(true))))
        assertEquals(plain, out[0])
        assertFalse(out[1].phone!!.ended)
    }
}

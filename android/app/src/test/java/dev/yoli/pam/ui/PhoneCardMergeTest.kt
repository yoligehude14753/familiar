// 手机任务卡的更新顺序（ui/PhoneCardLogic.kt PhoneCards.merge / withCard）：结束是终态，晚到的旧回包不能把已结束的卡翻回进行中。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PhoneCardMergeTest {
    private fun card(run: String, ended: Boolean, state: String = if (ended) "done" else "working") = PhoneCardInfo(runId = run, title = "t", state = state, ended = ended)

    @Test fun lateWorkingReplyDoesNotReopenAnEndedCard() {
        val ended = card("r1", true)
        assertTrue(PhoneCards.merge(ended, card("r1", false)).ended)
        val msgs = listOf(ChatMsg("m1", "assistant", "", tools = listOf(ToolCall("t1", "phone.use", "ok", phone = ended))))
        val out = PhoneCards.withCard(msgs, card("r1", false))
        assertTrue(out[0].tools[0].phone!!.ended)
    }

    @Test fun endingAndOrdinaryUpdatesStillApplyAndOtherRunsAreUntouched() {
        assertTrue(PhoneCards.merge(card("r1", false), card("r1", true)).ended)
        assertEquals("choose", PhoneCards.merge(card("r1", false), card("r1", false, "choose")).state)
        assertFalse(PhoneCards.merge(null, card("r1", false)).ended)
        val msgs = listOf(ChatMsg("m1", "assistant", "", tools = listOf(ToolCall("t1", "phone.use", "ok", phone = card("r2", false)))))
        assertEquals("choose", PhoneCards.withCard(msgs, card("r2", false, "choose"))[0].tools[0].phone!!.state)
        assertEquals(msgs, PhoneCards.withCard(msgs, card("zzz", true)))
    }
}

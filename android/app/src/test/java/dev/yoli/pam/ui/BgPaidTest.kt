// 后台也用付费 key（ui/ModelSource.kt parseBgPaid / moneyText，同 web lib/bgPaid）与刷新后挂回上一轮失败说明（ChatLogic.restoreTurnError，同 web turnErrorRestore）
package dev.yoli.pam.ui

import dev.yoli.pam.proto.jsonOf
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class BgPaidTest {
    @Test fun parsesViewAndMoney() {
        val v = ModelSourceLogic.parseBgPaid(jsonOf("on" to true, "asked" to true, "cap" to 2_000_000, "cap_default" to 2_000_000, "today" to 123_000,
            "cost" to jsonOf("amount" to 0.25, "currency" to "CNY"), "cap_cost" to null, "held" to "cap"))!!
        assertEquals(BgPaid(true, true, 2_000_000, 2_000_000, 123_000, Money(0.25, "CNY"), null, "cap"), v)
        assertEquals("约 ¥0.25", ModelSourceLogic.moneyText(v.cost, en = false))
        assertEquals("about $120", ModelSourceLogic.moneyText(Money(120.0, "USD"), en = true))
        assertNull(ModelSourceLogic.moneyText(null, en = false)) // 认不出价：只写 token
        assertNull(ModelSourceLogic.parseBgPaid(null)) // 旧 Core
    }

    @Test fun emptyReplyKeepsRetryOnUserMessageAcrossReload() {
        val reason = "这次没有收到回复"
        val user = ChatMsg("u1", "user", "你好")
        val blank = ChatMsg("a1", "assistant", " \n")
        val expected = StatusNote("failed", user.id, reason)
        val (messages, note) = ChatLogic.turnEndNote(listOf(user, blank), "error", null, false, null, failReason = reason)
        assertEquals(expected, note)
        assertEquals(note?.after, messages.last(ChatLogic::shown).id)
        val history = listOf(user.copy(turnError = TurnError(reason)), blank)
        assertEquals(expected, ChatLogic.restoreTurnError(history).second)
        assertNull(ChatLogic.restoreTurnError(history + ChatMsg("a2", "assistant", "你好！")).second)
    }

    @Test fun restoresLastTurnError() {
        val ask = PaidAsk("b", "DeepSeek", "老王")
        val u = ChatMsg("u1", "user", "你好", turnError = TurnError("朋友的共享失效了", "kicked", ask))
        val (m0, n0) = ChatLogic.restoreTurnError(listOf(u))
        assertEquals(listOf(u), m0)
        assertEquals(StatusNote("failed", "u1", "朋友的共享失效了", "kicked", ask), n0)
        val (m1, n1) = ChatLogic.restoreTurnError(listOf(u, ChatMsg("a1", "assistant", "我先", status = "failed")))
        assertNull(n1)
        assertEquals("朋友的共享失效了", m1[1].failReason)
        assertEquals(ask, m1[1].paidAsk)
        assertNull(ChatLogic.restoreTurnError(listOf(u, ChatMsg("a2", "assistant", "好的"))).second) // 重试后已正常答了
        assertNull(ChatLogic.restoreTurnError(listOf(u.copy(turnError = null))).second)
        val parsed = ModelSourceLogic.parseTurnError(jsonOf("kind" to "share_kicked", "message" to "被移出了", "detail" to ""))
        assertEquals(TurnError("被移出了", null, null), parsed) // 选过「不换」：Core 不带 paid_ask
    }
}

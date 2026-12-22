// 没有聊天页的发送入口（通知回复、快速对话）也带 client_message_id（R-06）：回执丢了重发同一个编号，Core 按它去重，不会多一条、也不会误报没发出去。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.service.NotificationActions
import dev.yoli.pam.ui.ChatLogic
import kotlinx.serialization.json.JsonArray
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class SendCmidTest {
    private val cmidRule = Regex("[A-Za-z0-9_.:-]{8,128}") // Core rpc.CLIENT_MID

    @Test fun notificationReplyAlwaysCarriesAValidCmid() {
        val cmid = ChatLogic.newCmid()
        val plain = NotificationActions.replyParams("好的，晚点聊", null, cmid)
        assertEquals(cmid, plain.str("client_message_id"))
        assertEquals("好的，晚点聊", plain.str("text"))
        assertTrue(cmidRule.matches(plain.str("client_message_id")!!))
        val quoted = NotificationActions.replyParams("好的", "m_42", cmid)
        assertEquals(cmid, quoted.str("client_message_id"))
        assertEquals("m_42", quoted.str("reply_to"))
        // 两次回复各自一个编号
        assertNotEquals(ChatLogic.newCmid(), ChatLogic.newCmid())
    }

    private fun history(vararg m: kotlinx.serialization.json.JsonObject) = JsonArray(m.toList())

    @Test fun findSentPrefersTheCmid() {
        val cmid = "cm_aaaaaaaa-1111"
        // 回执丢了、Core 已收下：历史里那条的 message_id 就是我们发的编号
        val h = history(
            jsonOf("role" to "user", "text" to "好的", "message_id" to "m_old", "created_at" to 1_000L), // 更早的同文字一条：不能被当成这次发的
            jsonOf("role" to "user", "text" to "好的", "message_id" to cmid, "created_at" to 100_000L),
        )
        assertEquals(cmid, NotificationActions.findSentIn(h, cmid, "好的", 99_000L))
        // 同文字但早于这次发送、编号也对不上：确实没收下（以前按文字会误认成已发出，或反过来重复发）
        val onlyOld = history(jsonOf("role" to "user", "text" to "好的", "message_id" to "m_old", "created_at" to 1_000L))
        assertEquals("", NotificationActions.findSentIn(onlyOld, cmid, "好的", 99_000L))
        // assistant 的消息不算
        val asst = history(jsonOf("role" to "assistant", "text" to "好的", "message_id" to cmid, "created_at" to 100_000L))
        assertEquals("", NotificationActions.findSentIn(asst, cmid, "好的", 99_000L))
    }

    @Test fun findSentFallsBackToTextForAnOldCore() {
        // 旧 Core 不认编号、自己起了 message_id：退回按文字 + 时间（时钟差 60 s 内算同一条）
        val h = history(jsonOf("role" to "user", "text" to " 好的 ", "message_id" to "m_new", "created_at" to 70_000L))
        assertEquals("m_new", NotificationActions.findSentIn(h, "cm_bbbbbbbb-2222", "好的", 100_000L))
    }

    @Test fun quickChatRetryReusesTheCmidForTheSameText() {
        val first = ChatLogic.cmidFor(null, "今天吃什么")
        assertTrue(cmidRule.matches(first))
        // 发送失败（超时 / 离线）后记下 (文字, 编号)，用户点重发同一句：同一个编号
        assertTrue(ChatLogic.keepCmid("timeout") && ChatLogic.keepCmid("offline") && ChatLogic.keepCmid(null))
        val prev = "今天吃什么" to first
        assertEquals(first, ChatLogic.cmidFor(prev, "今天吃什么"))
        // 改了内容：新编号
        val other = ChatLogic.cmidFor(prev, "明天吃什么")
        assertNotEquals(first, other)
        assertTrue(cmidRule.matches(other))
        // 正文超长（Core 明确拒绝、不会收下）不记
        assertTrue(!ChatLogic.keepCmid("text_too_long"))
        // 注入的生成器只在没有可沿用的编号时才调用
        var calls = 0
        assertEquals(first, ChatLogic.cmidFor(prev, "今天吃什么") { calls++; "cm_never_used" })
        assertEquals(0, calls)
        assertEquals("cm_fresh_001", ChatLogic.cmidFor(null, "x") { calls++; "cm_fresh_001" })
        assertEquals(1, calls)
    }
}

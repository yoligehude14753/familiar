// 跨会话通信（session_comm）纯逻辑：meta.comm 解析（只认 user + origin comm/comm_idle/workflow_done）、连续跨会话消息分段、模块关着不折叠。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.CommMeta
import dev.yoli.pam.ui.CommState
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CommTest {
    private fun j(s: String) = Json.parseToJsonElement(s).jsonObject

    @Test fun parsesCommMeta() {
        val c = CommState.parse(j("""{"role":"user","origin":"comm","text":"hi","meta":{"comm":{"delivery_id":"dlv_1","from_session":"ses_a","from_title":"写周报","from_address":"写周报","hop":2}}}"""))!!
        assertEquals("ses_a", c.fromSession); assertEquals("写周报", c.fromTitle); assertEquals(2, c.hop); assertEquals(false, c.idle)
        assertTrue(CommState.parse(j("""{"role":"user","origin":"comm_idle","meta":{"comm":{"from_session":"main","from_title":"主要聊天"}}}"""))!!.idle)
        assertNull(CommState.parse(j("""{"role":"assistant","origin":"comm","meta":{"comm":{}}}""")))
        assertNull(CommState.parse(j("""{"role":"user","origin":"chat","meta":{"comm":{}}}""")))
        assertNull(CommState.parse(jsonOf("role" to "user", "origin" to "comm")))
    }

    @Test fun groupsConsecutiveRuns() {
        val c = CommMeta("d", "ses_a", "甲", "甲", 1, false)
        val msgs = listOf(ChatMsg("u1", "user", "x"), ChatMsg("c1", "user", "a", comm = c), ChatMsg("c2", "user", "b", comm = c),
            ChatMsg("a1", "assistant", "y"), ChatMsg("c3", "user", "z", comm = c))
        val r = CommState.runs(msgs, on = true)
        assertEquals("c1" to 2, r["c1"]); assertEquals("c1" to 2, r["c2"])
        assertNull(r["c3"]) // 单条不折叠
        assertTrue(CommState.runs(msgs, on = false).isEmpty()) // 模块关着不折叠
    }
}

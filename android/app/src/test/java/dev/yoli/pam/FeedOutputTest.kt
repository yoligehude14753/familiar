package dev.yoli.pam

import dev.yoli.pam.ui.feedOutputCard
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** 动态里「做好的结果」那条（unit.card）：和 web test/feedOutput.test.ts 同一组断言——主聊天回到对话不带会话、旁聊带会话、缺字段的退路。 */
class FeedOutputTest {
    private fun unit(card: String?): JsonObject = Json.parseToJsonElement("""{"unit_id":"u1","title":"t","card":${card ?: "null"}}""").jsonObject

    @Test
    fun mainChatBacksWithMessageOnly() {
        val c = feedOutputCard(unit("""{"kind":"letter","artifact_id":"art_1","source":"chat","session_id":"main","message_id":"msg_1","main":true}"""))!!
        assertEquals("art_1", c.artifactId)
        assertEquals(null to "msg_1", c.back())
    }

    @Test
    fun sideChatBacksWithSession() {
        val c = feedOutputCard(unit("""{"kind":"file","artifact_id":"art_2","source":"task","session_id":"ses_2","message_id":null,"main":false}"""))!!
        assertEquals("ses_2" to null, c.back())
    }

    @Test
    fun noCardOrNoArtifactOrNoSession() {
        assertNull(feedOutputCard(unit(null)))
        assertNull(feedOutputCard(unit("""{"kind":"letter","artifact_id":"","main":true}""")))
        assertNull(feedOutputCard(unit("""{"kind":"letter","artifact_id":"art_3","main":false}"""))!!.back())
    }
}

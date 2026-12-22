package dev.yoli.pam.node

import dev.yoli.pam.proto.jsonOf
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class NotificationsWatcherTest {
    private fun n(pkg: String = "com.tencent.mm", text: String = "家里水快喝完了", ongoing: Boolean = false, category: String? = "msg", messages: Int = 0) =
        jsonOf("package" to pkg, "text" to text, "ongoing" to ongoing, "category" to category,
            "messages" to JsonArray(List(messages) { jsonOf("sender" to "LL", "text" to "在吗") }))

    @Test fun imMessageReported() = assertTrue(NotificationsWatcher.reportable(n()))
    @Test fun emptyTextWithMessagesReported() = assertTrue(NotificationsWatcher.reportable(n(text = "", messages = 1)))
    @Test fun systemUiDropped() = assertFalse(NotificationsWatcher.reportable(n(pkg = "com.android.systemui", category = null)))
    @Test fun emptyDropped() = assertFalse(NotificationsWatcher.reportable(n(pkg = "com.example", text = " ", category = null)))
    @Test fun ongoingDropped() = assertFalse(NotificationsWatcher.reportable(n(ongoing = true)))
    @Test fun progressDropped() = assertFalse(NotificationsWatcher.reportable(n(pkg = "com.example", text = "下载中 40%", category = "progress")))

    private fun chat(text: String, vararg said: String) = jsonOf("package" to "com.tencent.mm", "title" to "LL", "text" to text,
        "messages" to JsonArray(said.map { jsonOf("sender" to "LL", "text" to it) }))
    private fun texts(p: LinkedHashMap<String, JsonObject>) = p.values.map { (it["text"] as JsonPrimitive).content }

    /** 一个会话一条通知、1 秒内更新两次（「看这个」→「[2条]LL: [图片]」）：两版都报，前一句不丢 */
    @Test fun burstOnOneConversationKeepsEveryVersion() {
        val p = LinkedHashMap<String, JsonObject>()
        NotificationsWatcher.queue(p, "0|com.tencent.mm|LL", chat("看这个"))
        NotificationsWatcher.queue(p, "0|com.tencent.mm|LL", chat("[2条]LL: [图片]"))
        assertEquals(listOf("看这个", "[2条]LL: [图片]"), texts(p))
        // MessagingStyle：新一版带着旧消息，最后一句不同就是新的一版
        val q = LinkedHashMap<String, JsonObject>()
        NotificationsWatcher.queue(q, "k", chat("", "看这个"))
        NotificationsWatcher.queue(q, "k", chat("", "看这个", "[图片]"))
        assertEquals(2, q.size)
    }

    /** 内容没变的更新（重发、改了时间、对账再过一遍）只报一份，排到最后；别的 App、别的通知各自一份，行为同以前 */
    @Test fun unchangedUpdateIsReportedOnce() {
        val p = LinkedHashMap<String, JsonObject>()
        NotificationsWatcher.queue(p, "a", chat("在吗"))
        NotificationsWatcher.queue(p, "b", jsonOf("package" to "com.example.news", "title" to "早报", "text" to "今天有雨"))
        NotificationsWatcher.queue(p, "a", chat("在吗"))
        assertEquals(listOf("今天有雨", "在吗"), texts(p))
    }
}

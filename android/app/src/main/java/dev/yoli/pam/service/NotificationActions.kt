// 通知按钮动作的执行（在 CoreService 里跑，specs/notifications-delivery.md §5.3、§5.4、§6.3）：
// 回复固定发进主聊天（ack 超时先查 chat.history 确认，确认不了只提示去看看，不叫用户重发）；只有通知本身在主聊天时才带引用 reply_to（别的会话的消息引不进主聊天），主聊天正在回复就等它答完再发（最多 60 s）；
// 发出后只认这一轮的回答（delta.message_start.reply_to_message_id == 这次发出的消息 id）追加进同一条通知（最多 10 分钟）。
// 通知上不再有审批按钮（规矩《审批卡》§7 推荐 A）：这里只剩回复；审批点开 App 里的卡再批。失败只给人话提示，不带原始错误。
package dev.yoli.pam.service

import android.content.Intent
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.ui.ChatLogic
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.emitAll
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.withTimeoutOrNull

class NotificationActions(private val client: CoreClient, private val notifier: Notifier) {
    /** 通知里回复后等主聊天这一轮的回答（§5.4）：inputId 是 chat.stream 回的用户消息 id，answers 是回它的助手消息 id；
     *  echo：从旁聊等别的会话的通知回复时，回答另开主聊天那一条通知，先补上用户那句作上文 */
    class Awaiting(val kind: Notifier.Kind, val sessionId: String, val until: Long, val inputId: String?, var echo: String? = null) {
        val answers: MutableSet<String> = java.util.Collections.synchronizedSet(HashSet())
    }
    @Volatile var awaiting: Awaiting? = null
    /** 最近一次通知里回复的去处：这一轮派出的子 agent 交回结果（bot_message{source:reply}）也追加进同一条通知，30 分钟内有效 */
    data class LastReply(val kind: Notifier.Kind, val sessionId: String, val until: Long)
    @Volatile var lastReply: LastReply? = null

    companion object {
        /** 通知回复发给 Core 的 chat.stream 参数：每次回复一个 client_message_id（Core 按它去重，回执丢了重发同一个不会多一条）；引用只在通知本身在主聊天时带 */
        fun replyParams(text: String, quote: String?, cmid: String): JsonObject =
            if (quote != null) jsonOf("text" to text, "reply_to" to quote, "client_message_id" to cmid)
            else jsonOf("text" to text, "client_message_id" to cmid)

        /** 在 chat.history 的 messages 里找刚发的这句：先按编号（Core 直接拿 client_message_id 当 message_id）；
         *  Core 太旧不认编号时才退回按文字 + 时间；确实没有返回 "" */
        fun findSentIn(msgs: JsonArray, cmid: String, text: String, sentAt: Long): String {
            val users = msgs.mapNotNull { (it as? JsonObject)?.takeIf { m -> m.str("role") == "user" } }
            users.firstOrNull { it.str("message_id") == cmid }?.let { return cmid }
            return users.firstNotNullOfOrNull {
                it.takeIf { m -> m.str("text")?.trim() == text && (m.long("created_at") ?: 0) >= sentAt - 60_000 }?.str("message_id") // 手机和 Core 时钟可能差几十秒
            } ?: ""
        }
    }

    suspend fun run(i: Intent) {
        when (i.action) {
            NotificationActionReceiver.ACTION_REPLY -> reply(
                Notifier.Kind.byId(i.getIntExtra(Notifier.EXTRA_KIND, 0)) ?: Notifier.Kind.Other,
                i.getStringExtra(Notifier.EXTRA_SESSION) ?: "main",
                i.getStringExtra(Notifier.EXTRA_TEXT) ?: return,
                i.getStringExtra(Notifier.EXTRA_MESSAGE),
            )
        }
    }

    private suspend fun reply(kind: Notifier.Kind, sid: String, text: String, replyTo: String?) {
        // 引用只在通知本身是主聊天时带：别的会话里的消息不在主聊天，带上 Core 会丢掉引用（或旧版报错）
        val quote = replyTo?.takeIf { sid == "main" }
        val cmid = ChatLogic.newCmid() // 这一次回复的编号：busy 等待后重发、超时后确认，都是同一个
        val params = replyParams(text, quote, cmid)
        val deadline = System.currentTimeMillis() + 60_000
        while (true) {
            val sentAt = System.currentTimeMillis()
            val r = runCatching { client.request("chat.stream", params, timeoutMs = 10_000, waitConnectedMs = 10_000) }
            val code = (r.exceptionOrNull() as? RpcException)?.code
            // 请求已发出但 ack 超时：Core 可能已经收下。查主聊天最近的消息确认，确认不了就不说“没发出去”，免得用户重发一遍
            var inputId = r.getOrNull()?.str("message_id")
            // 已发出、回执前连接断了（CoreClient.failPending 的 "disconnected"）同样可能已收下：和超时一样先查（findSent 会等重连）
            val maybeSent = code == "timeout" || code == "disconnected"
            if (maybeSent) {
                val f = findSent(cmid, text, sentAt)
                if (f == null) { notifier.replyUnsure(kind, sid); return }
                if (f.isEmpty()) break
                inputId = f
            }
            if (r.isSuccess || maybeSent) {
                val now = System.currentTimeMillis()
                // 回答进主聊天：通知本身在主聊天就追加回原通知；旁聊等别的会话的通知，回答另开主聊天那一条（点开落到主聊天，§5.4）
                val (k, s) = if (sid == "main") kind to sid else Notifier.Kind.Other to "main"
                awaiting = Awaiting(k, s, now + 10 * 60_000, inputId, echo = text.takeIf { sid != "main" })
                lastReply = LastReply(k, s, now + 30 * 60_000)
                return
            }
            if (code != "busy" || System.currentTimeMillis() > deadline) break
            if (!awaitMainIdle(deadline)) break // 主聊天正在回复：等它这一轮 delta.turn_done 再发（§5.3 第 4 步），60 s 还没完就算失败
        }
        notifier.replyFailed(kind, sid, text)
    }

    /** 等主聊天这一轮结束：收到主聊天的 delta.turn_done，或工作状态（agent.status）回到空闲；到 deadline 返回 false。
     *  先看工作状态，避免 busy 回执和 turn_done 之间已经结束、事件错过后白等 */
    private suspend fun awaitMainIdle(deadline: Long): Boolean {
        val left = deadline - System.currentTimeMillis()
        if (left <= 0) return false
        return withTimeoutOrNull(left) {
            merge(
                client.events.filter { it.event == "delta.turn_done" && (it.payload.str("session_id") ?: "main") == "main" }.map { },
                // 工作状态先等 1 s 再看：busy 回执可能早于 agent.status，立刻看会读到旧的空闲、马上又撞 busy
                flow { delay(1_000); emitAll(client.status.filter { it["main"]?.busy == false }.map { }) },
            ).first()
            true
        } ?: false
    }

    /** 超时后查主聊天：找到刚发的这句返回它的 message_id；确实没有返回 ""；查不了返回 null */
    private suspend fun findSent(cmid: String, text: String, sentAt: Long): String? {
        val r = runCatching { client.request("chat.history", jsonOf("limit" to 10), timeoutMs = 10_000, waitConnectedMs = 10_000) }.getOrNull() ?: return null
        val msgs = (r["messages"] as? JsonArray) ?: return null
        return findSentIn(msgs, cmid, text, sentAt)
    }
}

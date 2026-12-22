// 排队列表（T-019，docs/design/chat-queue.md，与 web lib/chat.ts 同一套规则）：回复进行中发的话排在输入框上方，一轮结束按先后一条一条发。
// 这里只放纯逻辑（解析、合并、挪位置、行上文案），界面在 ChatQueue.kt，状态在 ChatViewModel。测试：QueueLogicTest
package dev.yoli.pam.ui

import dev.yoli.pam.net.Uploads
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

/** 排着的一条。local = 还没收到 chat.stream 的 ack；error = 没进排队（行上标原因，可重试）；cmid = 本端发出时的 client_message_id（重试沿用） */
data class QueuedMsg(
    val id: String, val text: String, val attachments: List<Uploads.Attachment> = emptyList(),
    val local: Boolean = false, val error: String? = null, val cmid: String? = null,
    val firstScreenId: String? = null,
    val annualReportTrigger: Boolean = false, // 未编辑的专用年报入口：只能留在主聊，编辑成普通文本后 Core 清除
    val retryable: Boolean = true, // 过期首屏入口等明确不可重试的失败仍保留原因，但不给重试按钮
    val steer: Boolean = false, // delivery=steer：这条排着的话是「插入」（下一步之前交给当前这一轮），否则是「排队」
)

object QueueLogic {
    /** chat.queue.updated / chat.history 的 items：[{message_id, text, delivery, attachments?}] */
    fun parse(items: List<JsonObject>, atts: (JsonObject) -> List<Uploads.Attachment>): List<QueuedMsg> =
        items.mapNotNull { o ->
            QueuedMsg(
                o.str("message_id") ?: return@mapNotNull null, o.str("text").orEmpty(), atts(o),
                annualReportTrigger = o.bool("annual_report_trigger") == true,
                steer = o.str("delivery") == SteerLogic.STEER,
            )
        }

    fun parse(o: JsonObject, key: String, atts: (JsonObject) -> List<Uploads.Attachment>): List<QueuedMsg>? =
        if (o[key] == null) null else parse(o.objs(key), atts)

    /** Core 给的为准；本端还没 ack 的（local）和没进去的（error）接在后面。
     *  去重按 cmid（CONTRACT「chat.history 合并」规则 1）：Core 拿 client_message_id 当 message_id，ack 丢了时本地那条的 id 还是 local…，按 id 永远对不上 */
    fun merge(mine: List<QueuedMsg>, core: List<QueuedMsg>): List<QueuedMsg> {
        val ids = core.mapTo(HashSet()) { it.id }
        val keep = HashMap<String, QueuedMsg>()
        for (x in mine) { keep[x.id] = x; x.cmid?.let { keep[it] = x } }
        val merged = core.map { c ->
            val old = keep[c.id] ?: return@map c
            c.copy(
                cmid = c.cmid ?: old.cmid,
                firstScreenId = if (c.annualReportTrigger || c.firstScreenId != null) c.firstScreenId ?: old.firstScreenId else null,
                annualReportTrigger = c.annualReportTrigger, // Core 是专用 trigger 是否仍在的权威（另一端编辑后这里随之解除）
            )
        }
        return merged + mine.filter { (it.local || it.error != null) && it.id !in ids && it.cmid !in ids }
    }

    /** 拖动 / 上移下移：把 id 挪到第 to 位（按挪完的位置算） */
    fun move(ids: List<String>, id: String, to: Int): List<String> {
        if (id !in ids) return ids
        val rest = ids.filter { it != id }
        val at = to.coerceIn(0, rest.size)
        return rest.subList(0, at) + id + rest.subList(at, rest.size)
    }

    /** 行上显示：有文字用文字；只有附件写「N 张图片」（全是图）/「N 个文件」 */
    sealed interface Label {
        data class Text(val text: String) : Label
        data class Images(val n: Int) : Label
        data class Files(val n: Int) : Label
    }

    fun label(q: QueuedMsg): Label = when {
        q.text.isNotBlank() -> Label.Text(q.text)
        q.attachments.isNotEmpty() && q.attachments.all { it.kind == "image" } -> Label.Images(q.attachments.size)
        else -> Label.Files(q.attachments.size)
    }

    /** 未编辑的专用年报入口不能移旁聊；普通消息 / 已编辑成普通文本的队列项可以 */
    fun canMoveToSide(q: QueuedMsg): Boolean = !q.annualReportTrigger

    /** 队列失败保留原 cmid / firstScreenId / 触发状态；仅 expired 等不可重试错误把 retryable 置 false */
    fun failedItem(q: QueuedMsg, message: String, retryable: Boolean): QueuedMsg = q.copy(error = message, retryable = retryable)

    /** 删一条排着的话时要告诉 Core 删哪个 id：已进排队的用 Core 的 id；本端没收到 ack 的（超时、断线）Core 可能其实已收下，
     *  Core 拿 client_message_id 当 message_id，按它删，不然这条在本地消失、Core 还会照样发出去；连编号都没有就是没发出过，只删本地 */
    fun coreIdToDelete(q: QueuedMsg): String? = if (q.local) q.cmid else q.id

    /** 回复进行中这条要不要进排队：普通 chat.stream 消息才排；斜杠命令、群聊、新旁聊第一条、带额外参数的（改一下）照原样发 */
    fun queues(turnActive: Boolean, method: String, text: String, isGroup: Boolean, hasSession: Boolean, extra: Boolean): Boolean =
        turnActive && method == "chat.stream" && !extra && !isGroup && hasSession && !ChatLogic.isCommand(text)
}

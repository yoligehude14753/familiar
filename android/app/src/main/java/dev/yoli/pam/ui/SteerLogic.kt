// 给在途的一轮 / 任务说话（CONTRACT chat.steer.updated；M39 排队 / 插入、M46 给任务补充的话；与 web lib/steer.ts 同一套）：
// 状态由 Core 推，字由端按状态写。对象是正在跑的这一轮（kind=turn）用「插入」造句；对象是手机 / 浏览器任务说「送达」。用词见 docs/design/glossary.md「插入」。
// 纯逻辑，界面在 ChatMessage.kt / ChatQueue.kt / ChatComposer.kt，状态在 ChatViewModel。测试：SteerLogicTest
package dev.yoli.pam.ui

import androidx.annotation.StringRes
import dev.yoli.pam.R
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.json.JsonObject

/** 一句话的去向：kind = turn（并进这一轮）/ phone / browser（转给任务）/ null（没并进去，只有 rejected）；state = queued / delivered / queued_for_next_turn / cancelled / rejected */
data class SteerInfo(val kind: String?, val state: String)

object SteerLogic {
    /** chat.history 消息的 steer、delta.message_start 的 steer、chat.steer.updated 的 steer：{target?:{kind,id}, as?, state} */
    fun parse(o: JsonObject?): SteerInfo? {
        if (o == null) return null
        val state = o.str("state")?.takeIf { it.isNotBlank() } ?: return null
        return SteerInfo(o.obj("target")?.str("kind"), state)
    }

    /** 这条话下面的小字；不认识的状态不写 */
    @StringRes fun note(s: SteerInfo?): Int? {
        if (s == null) return null
        val task = s.kind == "phone" || s.kind == "browser"
        return when (s.state) {
            "queued" -> if (task) R.string.steer_task_queued else R.string.steer_turn_queued
            "delivered" -> if (task) R.string.steer_task_delivered else R.string.steer_turn_delivered
            "queued_for_next_turn" -> if (task) R.string.steer_task_next else R.string.steer_turn_next
            "cancelled" -> if (task) R.string.steer_task_cancelled else R.string.steer_turn_cancelled
            "rejected" -> if (task) R.string.steer_task_rejected else R.string.steer_turn_rejected
            else -> null
        }
    }

    /** 回复进行中发话的两种方式（chat.stream 的 mode / reply.prefs 的 busy_send）：队尾排队 / 插入当前这一轮 */
    const val QUEUE = "queue"
    const val STEER = "steer"
    @StringRes fun modeLabel(mode: String): Int = if (mode == STEER) R.string.q_mode_steer else R.string.q_mode_queue
}

/** 回复进行中再发消息的默认方式（reply.prefs.busy_send，存在主机上、所有设备共用）：设置页读写，聊天页用它给本地排队行先标对的样子（ack 回来以 Core 为准） */
object ReplyPrefs {
    private val _busySend = MutableStateFlow(SteerLogic.QUEUE)
    val busySend: StateFlow<String> = _busySend

    fun set(v: String?) { _busySend.value = if (v == SteerLogic.STEER) SteerLogic.STEER else SteerLogic.QUEUE }

    /** 连上后读一次；读不到就保持原值（按排队） */
    suspend fun load(client: CoreClient) {
        runCatching { client.request("reply.prefs.get") }.onSuccess { set(it.str("busy_send")) }
    }
}

// 临时聊天流的身份、UTF-8 偏移与快照归并；不持久化临时正文。
// 运行 StreamV2Test 验证重放、缺口、重连与终态围栏。
// 仅依赖 Kotlin/JVM；网络请求和 UI 由 ChatViewModel 接线。
package dev.yoli.pam.proto

class StreamV2 {
    data class Identity(val epoch: String, val session: String, val turn: String, val message: String, val generation: String)
    data class Channel(val text: String, val end: Long)
    enum class Result { APPLIED, IGNORE, SNAPSHOT }
    private data class Delta(val id: Identity, val channel: String, val start: Long, val end: Long, val text: String)
    private data class Message(var identity: Identity? = null, var request: String? = null,
                               var waiting: Boolean = false, var terminal: Boolean = false,
                               var channels: Map<String, Channel> = emptyMap(), val pending: MutableList<Delta> = mutableListOf())
    private val messages = mutableMapOf<String, Message>()

    fun begin(message: String) { messages.getOrPut(message) { Message() } }
    fun channels(message: String): Map<String, Channel> = messages[message]?.channels.orEmpty()
    fun request(message: String, request: String): Boolean {
        val m = messages.getOrPut(message) { Message() }
        if (m.terminal || m.waiting) return false
        m.request = request; m.waiting = true; m.pending.clear()
        return true
    }
    fun requestFailed(message: String, request: String) {
        messages[message]?.takeIf { it.request == request }?.waiting = false
    }
    fun reconnect() { messages.values.forEach { it.waiting = false; it.request = null; it.pending.clear() } }
    fun clear() = messages.clear()
    fun terminal(message: String) {
        messages.getOrPut(message) { Message() }.apply { terminal = true; waiting = false; request = null; channels = emptyMap(); pending.clear() }
    }
    /** 终态已处理过：重复的 message_done / 终态快照只需忽略，不再重拉历史 */
    fun isTerminal(message: String) = messages[message]?.terminal == true
    fun append(id: Identity, channel: String, start: Long, end: Long, text: String): Result {
        val m = messages[id.message] ?: return Result.SNAPSHOT
        if (m.terminal) return Result.IGNORE
        if (m.waiting) { m.pending += Delta(id, channel, start, end, text); return Result.IGNORE }
        if (m.identity != id) return Result.SNAPSHOT
        val previous = m.channels[channel] ?: Channel("", 0)
        if (end <= previous.end) return Result.IGNORE
        if (start != previous.end || end - start != text.toByteArray(Charsets.UTF_8).size.toLong()) return Result.SNAPSHOT
        m.channels = m.channels + (channel to Channel(previous.text + text, end))
        return Result.APPLIED
    }
    fun snapshot(id: Identity, request: String, channels: Map<String, Channel>): Result {
        val m = messages[id.message] ?: return Result.IGNORE
        if (m.terminal || m.request != request) return Result.IGNORE
        if (channels.values.any { it.end != it.text.toByteArray(Charsets.UTF_8).size.toLong() }) { m.waiting = false; return Result.SNAPSHOT }
        if (!m.waiting && m.identity == id && m.channels.any { (key, value) -> value.end > (channels[key]?.end ?: 0) }) return Result.IGNORE
        m.identity = id; m.channels = channels; m.waiting = false
        val pending = m.pending.toList(); m.pending.clear()
        for (frame in pending) {
            if (append(frame.id, frame.channel, frame.start, frame.end, frame.text) == Result.SNAPSHOT) return Result.SNAPSHOT
        }
        return Result.APPLIED
    }
    fun acceptsSnapshot(message: String, request: String) = messages[message]?.let { !it.terminal && it.request == request } == true
}

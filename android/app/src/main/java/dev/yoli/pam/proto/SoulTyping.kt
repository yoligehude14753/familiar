// soul.typing 节流（proto/CONTRACT.md「soul 状态」，B:soul-engine）：输入框有内容且在敲字时每 intervalMs 发一次 typing:true；
// 清空、发送、离开时发一次 typing:false。Core 据此把形象切到 listening。纯 Kotlin，单元测试覆盖；发送由调用方注入。
// 用法：val t = SoulTyping({ client.typingPingMs }) { on -> send(on) }；t.input(text, now)；t.stop()
package dev.yoli.pam.proto

class SoulTyping(private val intervalMs: () -> Long, private val send: (Boolean) -> Unit) {
    private var on = false
    private var last = 0L

    fun input(text: String, nowMs: Long = System.currentTimeMillis()) {
        if (text.isBlank()) return stop()
        if (!on || nowMs - last >= intervalMs()) {
            on = true
            last = nowMs
            send(true)
        }
    }

    fun stop() {
        if (!on) return
        on = false
        last = 0
        send(false)
    }
}

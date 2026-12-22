// soul.typing 节流与 hello_ok.soul 解析（B:soul-engine）。
package dev.yoli.pam

import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.SoulTyping
import org.junit.Assert.assertEquals
import org.junit.Test

class SoulTypingTest {
    @Test fun throttlesAndStops() {
        val sent = mutableListOf<Boolean>()
        val t = SoulTyping({ 3000 }) { sent += it }
        t.input("你", 0)
        t.input("你好", 1000)
        t.input("你好呀", 3100)
        t.input("", 3200)
        t.stop()
        assertEquals(listOf(true, true, false), sent)
    }

    @Test fun parsesTypingPing() {
        val f = FrameCodec.decode("""{"type":"hello_ok","core_id":"heyi","seq":5,"soul":{"states":[],"seq":5,"typing_ping_ms":2000}}""")
        assertEquals("heyi", (f as? Frame.HelloOk)?.coreId)
        assertEquals(5L, (f as? Frame.HelloOk)?.seq)
        assertEquals(2000L, (f as? Frame.HelloOk)?.typingPingMs)
    }
}

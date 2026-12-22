package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** 录音转文字：Core 下发的 max_seconds 要夹住，不然一个大数就把整段声音解进内存，字节数还在 Int 里溢出。 */
class MediaTextCapTest {
    @Test fun secondsAreClampedAndDefaulted() {
        assertEquals(300, MediaTextRules.secondsOf(null))
        assertEquals(1, MediaTextRules.secondsOf(0))
        assertEquals(1, MediaTextRules.secondsOf(-50))
        assertEquals(120, MediaTextRules.secondsOf(120))
        assertEquals(MediaTextRules.MAX_SECONDS_CAP, MediaTextRules.secondsOf(36_000))
        assertEquals(MediaTextRules.MAX_SECONDS_CAP, MediaTextRules.secondsOf(Int.MAX_VALUE))
    }

    @Test fun pcmBytesNeverOverflow() {
        assertEquals(300 * 16_000 * 2, MediaTextRules.pcmBytes(300))
        // 旧写法 maxSeconds * RATE * 2 在 Int 里：70000 秒会变成负数
        assertTrue(MediaTextRules.pcmBytes(70_000) > 0)
        assertEquals(MediaTextRules.MAX_SECONDS_CAP * 16_000 * 2, MediaTextRules.pcmBytes(Int.MAX_VALUE))
        assertEquals(0, MediaTextRules.pcmBytes(-3))
    }

}

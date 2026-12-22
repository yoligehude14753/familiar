package dev.yoli.pam.node

import org.junit.Assert.*
import org.junit.Test

/** 11-19：Core 回 source_off 后手机永久停采、到期无人重试。这里钉住：到点能自动恢复、被明确关掉的再被回 source_off 仍停、退避有上限。 */
class CoreOffGateTest {
    private val min = 60_000L

    @Test fun offThenAutoRecoversAfterBackoff() {
        val g = CoreOffGate()
        assertNotNull(g.mark("notifications", 0))
        assertTrue(g.isOff("notifications", 4 * min))
        // 到点：定时器放开 → 不再是关的，采集器会被重新挂上（DataSources.active 看的就是 isOff）
        assertTrue(g.release("notifications"))
        assertFalse(g.isOff("notifications", 5 * min))
    }

    @Test fun userDisabledSourceStaysOffBecauseCoreRepliesSourceOffAgain() {
        val g = CoreOffGate()
        g.mark("sms", 0); g.release("sms")           // 再试
        val wait = g.mark("sms", 6 * min)             // Core 还关着：再回 source_off
        assertNotNull(wait)
        assertTrue(g.isOff("sms", 7 * min))           // 仍然停
        assertEquals(10 * min, wait)                  // 且退避更久
        assertEquals(2, g.strikes("sms"))
    }

    @Test fun backoffCapsAtThirtyMinutes() {
        assertEquals(listOf(5L, 10, 20, 30, 30, 30).map { it * min }, (1..6).map { CoreOffGate.backoffMs(it) })
        assertEquals(30 * min, CoreOffGate.backoffMs(100))
        val g = CoreOffGate(); var now = 0L; var last = 0L
        repeat(12) { last = g.mark("x", now)!!; g.release("x"); now += last }
        assertEquals(30 * min, last)
    }

    @Test fun markWhileAlreadyOffDoesNotStackOrExtend() {
        val g = CoreOffGate()
        g.mark("a", 0)
        assertNull(g.mark("a", 1 * min))
        assertEquals(1, g.strikes("a"))
        assertEquals(5 * min, g.offUntil("a"))
    }

    @Test fun reconnectAndHealReleaseButKeepStrikes_userToggleResets() {
        val g = CoreOffGate()
        g.mark("a", 0); g.release("a"); g.mark("a", 6 * min)
        assertTrue(g.release(null))                  // hello：全部放开
        assertEquals(2, g.strikes("a"))              // 不清零：还关着就继续退避
        g.mark("a", 7 * min)
        g.release("a", resetStrikes = true)          // 用户在数据源页改了开关
        assertEquals(0, g.strikes("a"))
    }

    @Test fun acceptedUploadResetsStrikes() {
        val g = CoreOffGate()
        g.mark("a", 0); g.release("a")
        g.ok("a")
        assertEquals(5 * min, g.mark("a", 10 * min))
    }
}

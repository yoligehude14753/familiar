// 副屏上启动 App 后的等待（照 Mika AndroidScreen.waitStable 的 EventClock.awaitQuiet 与 selfcheck/AndroidSelfCheck.awaitFrame）：
// 等界面安静、等第一帧，都有上限。时钟和等待由测试注入，不真的睡。
package dev.yoli.pam.hands.display

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AgentScreenWaitTest {
    /** 假时钟：sleep 只把时间往前拨。 */
    private class Clock {
        var now = 1_000L
        val sleeps = mutableListOf<Long>()
        val sleep: suspend (Long) -> Unit = { sleeps += it; now += it }
    }

    @Test fun `first frame arriving a little late is waited for`() = runBlocking {
        val c = Clock()
        var polls = 0
        val frame = AgentScreen.awaitFrame(sleep = c.sleep) { if (++polls < 4) null else "frame" }
        assertEquals("frame", frame)
        assertEquals(4, polls)
        assertEquals(3 * AgentScreen.FRAME_POLL_MS, c.now - 1_000L)
    }

    @Test fun `a frame that is already there is returned without waiting`() = runBlocking {
        val c = Clock()
        assertEquals("frame", AgentScreen.awaitFrame(sleep = c.sleep) { "frame" })
        assertTrue(c.sleeps.isEmpty())
    }

    @Test fun `waiting for the first frame gives up after the cap`() = runBlocking {
        val c = Clock()
        var polls = 0
        assertNull(AgentScreen.awaitFrame<String>(sleep = c.sleep) { polls++; null })
        assertEquals(AgentScreen.FRAME_TRIES, polls)
        assertEquals(AgentScreen.FRAME_TRIES * AgentScreen.FRAME_POLL_MS, c.now - 1_000L)
    }

    @Test fun `settles once the screen has been quiet long enough`() = runBlocking {
        val c = Clock()
        // 启动后 700 ms 内界面一直有事件，之后安静
        val last = { minOf(c.now, 1_700L) }
        assertTrue(AgentScreen.awaitQuiet(AgentScreen.QUIET_MS, AgentScreen.SETTLE_CAP_MS, { c.now }, c.sleep, last))
        assertEquals(1_700L + AgentScreen.QUIET_MS, c.now)
    }

    @Test fun `a screen with no events settles after the quiet time`() = runBlocking {
        val c = Clock()
        assertTrue(AgentScreen.awaitQuiet(AgentScreen.QUIET_MS, AgentScreen.SETTLE_CAP_MS, { c.now }, c.sleep) { 1_000L })
        assertEquals(1_000L + AgentScreen.QUIET_MS, c.now)
    }

    @Test fun `a screen that never goes quiet stops at the cap`() = runBlocking {
        val c = Clock()
        assertFalse(AgentScreen.awaitQuiet(AgentScreen.QUIET_MS, AgentScreen.SETTLE_CAP_MS, { c.now }, c.sleep) { c.now })
        assertEquals(1_000L + AgentScreen.SETTLE_CAP_MS, c.now)
    }
}

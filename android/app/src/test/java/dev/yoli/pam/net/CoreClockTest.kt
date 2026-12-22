package dev.yoli.pam.net

import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 「10 分钟内的事件才弹」按 Core 钟比（G-C8-07）：手机钟快 / 慢都不影响；时刻全是固定值，不读真实时间。 */
class CoreClockTest {
    private val core = 1_800_000_000_000L

    @After fun reset() = CoreClock.note(null)

    @Test fun phoneClockFastStillNotifies() {
        val local = core + 30 * 60_000L // 手机钟快 30 分钟
        CoreClock.note(core, local)
        assertTrue(CoreClock.fresh(core - 60_000, local + 5_000))
        assertFalse(CoreClock.fresh(core - 11 * 60_000, local))
    }

    @Test fun phoneClockSlowDoesNotReplayHistory() {
        val local = core - 2 * 3600_000L // 手机钟慢 2 小时：补推的历史不当新事件
        CoreClock.note(core, local)
        assertFalse(CoreClock.fresh(core - 60 * 60_000, local))
        assertTrue(CoreClock.fresh(core - 60_000, local))
        assertFalse(CoreClock.fresh(null, local))
    }

    @Test fun oldCoreWithoutNowFallsBackToLocalClock() {
        CoreClock.note(null, core + 30 * 60_000L)
        assertFalse(CoreClock.fresh(core - 60_000, core + 30 * 60_000L))
        assertTrue(CoreClock.fresh(core - 60_000, core))
    }
}

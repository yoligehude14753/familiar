package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** 交办的事 › 只读弹层：后台命令的输出没有事件推，必须定时重拉；其余种类也要有兜底间隔 */
class DelegatedSheetPollTest {
    @Test fun commandOutputPollsAtTheBarRate() { assertEquals(Delegated.POLL_MS, Delegated.sheetPollMs("command")) }

    @Test fun subagentHasASlowerFallbackNotNone() {
        val m = Delegated.sheetPollMs("subagent")
        assertTrue(m > Delegated.POLL_MS)
        assertTrue(m <= 60_000L)
    }
}

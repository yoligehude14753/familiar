// bugs-0.3.9.2 A5 / A9：手机任务跨短暂断线——回调 Core 遇到断线 / 没连上时在窗口内重试，别的错误照抛；
// 存活检测在结果帧没发完或长命令在跑时放宽等 pong，不把慢上行当成断线。
package dev.yoli.pam.net

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class ReconnectLivenessTest {
    private fun err(code: String) = RpcException(code, shown = code)

    @Test fun retriesTransientUntilBack() = runBlocking {
        var calls = 0
        var t = 0L
        val r = Reconnect.retrying(windowMs = 30_000, now = { t }, pause = { t += 1_000 }) {
            calls++
            if (calls < 4) throw err(if (calls % 2 == 0) "offline" else "disconnected")
            "ok"
        }
        assertEquals("ok", r)
        assertEquals(4, calls)
    }

    @Test fun givesUpAfterWindowAndPassesOtherErrors() = runBlocking {
        var t = 0L
        var calls = 0
        try {
            Reconnect.retrying(windowMs = 5_000, now = { t }, pause = { t += 1_000 }) { calls++; throw err("offline") }
            fail()
        } catch (e: RpcException) {
            assertEquals("offline", e.code)
        }
        assertEquals(6, calls)
        calls = 0
        try {
            Reconnect.retrying(now = { 0L }, pause = {}) { calls++; throw err("denied") }
            fail()
        } catch (e: RpcException) {
            assertEquals("denied", e.code)
        }
        assertEquals(1, calls)
    }

    @Test fun pongWaitWidensWhenBusy() {
        assertEquals(3_000L, Liveness.pongWaitMs(3_000, 0, uploading = false, longInvoke = false))
        assertEquals(Liveness.BUSY_PONG_MS, Liveness.pongWaitMs(3_000, 200_000, uploading = false, longInvoke = false)) // 截图结果帧还在发
        assertEquals(Liveness.BUSY_PONG_MS, Liveness.pongWaitMs(3_000, 0, uploading = true, longInvoke = true))
        assertEquals(Liveness.LONG_INVOKE_PONG_MS, Liveness.pongWaitMs(3_000, 0, uploading = false, longInvoke = true))
    }

    @Test fun noStallProbeWhileLongInvokeRuns() {
        assertTrue(Liveness.stalled(activeTurns = true, sinceRxMs = 2_500, stallMs = 2_000, longInvoke = false))
        assertFalse(Liveness.stalled(activeTurns = true, sinceRxMs = 60_000, stallMs = 2_000, longInvoke = true)) // 等审批的几分钟不每 2 s 探一次
        assertFalse(Liveness.stalled(activeTurns = false, sinceRxMs = 60_000, stallMs = 2_000, longInvoke = false))
    }
}

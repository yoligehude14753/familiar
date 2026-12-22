// 隧道等回应头要看得见调用方的取消：OkHttp 的 cancel 不打断拦截器线程，直接 future.get 会一直占着线程到读超时。
package dev.yoli.pam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeoutException
import java.util.concurrent.atomic.AtomicBoolean

class TunnelAwaitHeadTest {
    @Test fun canceledCallStopsWaitingLongBeforeReadTimeout() {
        val f = CompletableFuture<String>()
        val canceled = AtomicBoolean(false)
        Thread { Thread.sleep(150); canceled.set(true) }.start()
        val t0 = System.nanoTime()
        try {
            Tunnel.awaitHead(f, 60_000, { canceled.get() }, pollMs = 20)
            fail("应当因取消而停止等待")
        } catch (e: Tunnel.Companion.CanceledWhileWaiting) {
            assertTrue("取消后要很快退出", (System.nanoTime() - t0) / 1_000_000 < 3_000)
        }
    }

    @Test fun headArrivingIsReturnedAndTimeoutStillTimesOut() {
        val ok = CompletableFuture<String>().also { it.complete("200") }
        assertEquals("200", Tunnel.awaitHead(ok, 5_000, { false }, pollMs = 20))
        try {
            Tunnel.awaitHead(CompletableFuture<String>(), 100, { false }, pollMs = 20)
            fail("应当超时")
        } catch (e: TimeoutException) { /* 预期 */ }
    }

    @Test fun alreadyCanceledNeverWaits() {
        try {
            Tunnel.awaitHead(CompletableFuture<String>(), 60_000, { true }, pollMs = 20)
            fail("应当立刻停止")
        } catch (e: Tunnel.Companion.CanceledWhileWaiting) { /* 预期 */ }
    }
}

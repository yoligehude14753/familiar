package dev.yoli.pam.accessibility

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.CountDownLatch
import kotlin.concurrent.thread

// 主线程忙过了时限：调用方已经当「没成」，之后才轮到的派发不能再点出去（否则和重试叠成两下，付款按钮上是重复扣款）。
// 已经派出去、到点没回执的：报「已派未确认」，不报成没成（r2 S15-F2，Lean late_gesture_reported_failed）。
class GestureWaitTest {
    @Test fun lateDispatchAfterTimeoutIsDropped() {
        val queued = mutableListOf<Runnable>()
        var sends = 0
        val r = GestureWait.await({ queued += it }, 30) { _ -> sends++; true }
        assertEquals(GestureWait.Outcome.NOT_SENT, r)
        assertFalse(r.delivered)
        queued.forEach { it.run() } // 主线程终于腾出手
        assertEquals("超时后不能再派出手势", 0, sends)
    }

    @Test fun normalDispatchStillReportsResult() {
        var sends = 0
        assertEquals(GestureWait.Outcome.DONE, GestureWait.await({ it.run() }, 1_000) { done -> sends++; done(true); true })
        assertEquals(GestureWait.Outcome.FAILED, GestureWait.await({ it.run() }, 1_000) { done -> done(false); true })
        assertEquals("系统没收下就是失败", GestureWait.Outcome.FAILED, GestureWait.await({ it.run() }, 1_000) { _ -> false })
        assertEquals(1, sends)
    }

    @Test fun lateCompletion_reportsUnconfirmed() {
        // timeout 3000 的缩小版：派发在时限内发生，回执在时限之后才到
        var cb: ((Boolean) -> Unit)? = null
        val r = GestureWait.await({ it.run() }, 30) { done -> cb = done; true }
        assertEquals(GestureWait.Outcome.UNCONFIRMED, r)
        assertTrue("已派出去的算送到，上层不能再换通道补点", r.delivered)
        assertEquals(GestureWait.Outcome.UNCONFIRMED, GestureWait.lastOutcome())
        cb!!(true) // 晚到的回执不改变已返回的结果，也不抛
    }

    @Test fun dispatchedOnOtherThreadButNoReceipt_isUnconfirmed() {
        val sent = CountDownLatch(1)
        // 派发在别的线程上做完（join），回执一直不来：结果只取决于状态，不取决于线程调度快慢
        val r = GestureWait.await({ job -> thread { job.run() }.join() }, 50) { _ -> sent.countDown(); true }
        assertTrue(sent.await(1, java.util.concurrent.TimeUnit.SECONDS))
        assertEquals(GestureWait.Outcome.UNCONFIRMED, r)
    }

    @Test fun clearLastForgetsPreviousOutcome() {
        GestureWait.await({ it.run() }, 1_000) { done -> done(true); true }
        GestureWait.clearLast()
        assertEquals(null, GestureWait.lastOutcome())
    }
}

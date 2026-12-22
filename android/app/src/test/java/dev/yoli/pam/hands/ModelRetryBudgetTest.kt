package dev.yoli.pam.hands

import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/** 调模型的重试预算要把「失败那一次本身花的时间」也算进去：超时一次就是 120 s，之前只算退避的几秒，一步最多耗 8 分钟、整件任务没有上限。 */
class ModelRetryBudgetTest {
    private class Clock { var t = 0L }

    @Test fun timeoutsSpendTheBudgetByTheirOwnDuration() = runBlocking {
        val clock = Clock()
        val spent = ModelRetry.Spent()
        var calls = 0
        val retry = ModelRetry(jitter = { 0.0 })
        try {
            retry.call(spent, { clock.t }, { clock.t += it }) { calls++; clock.t += 120_000; throw RpcException("timeout") }
            fail("应该抛出")
        } catch (e: RpcException) { assertEquals("timeout", e.code) }
        // 120 s + 1 s + 120 s + 2 s + 120 s = 363 s：第三次失败后预算（300 s）已超，不发第四次
        assertEquals(3, calls)
        assertTrue(spent.ms > retry.taskWaitBudgetMs)
    }

    @Test fun budgetIsSharedAcrossStepsOfOneTask() = runBlocking {
        val clock = Clock()
        val spent = ModelRetry.Spent()
        val retry = ModelRetry(jitter = { 0.0 })
        var calls = 0
        // 第一步：两次超时后成功
        val ok = retry.call(spent, { clock.t }, { clock.t += it }) { calls++; clock.t += 120_000; if (calls < 3) throw RpcException("timeout") else "ok" }
        assertEquals("ok", ok)
        // 第二步：任务已为重试花了 ~243 s，再超时一次（120 s）就不该再试
        var c2 = 0
        try { retry.call(spent, { clock.t }, { clock.t += it }) { c2++; clock.t += 120_000; throw RpcException("timeout") } } catch (_: RpcException) {}
        assertEquals(1, c2)
    }

    @Test fun fastTransientErrorsStillGetAllRetries() = runBlocking {
        val clock = Clock()
        val retry = ModelRetry(jitter = { 0.0 })
        var calls = 0
        try { retry.call(ModelRetry.Spent(), { clock.t }, { clock.t += it }) { calls++; throw RpcException("offline") } } catch (_: RpcException) {}
        assertEquals(4, calls) // 首次 + 3 次重试，和以前一样
    }

    @Test fun permanentErrorsAndStopAreNotRetried() = runBlocking {
        val retry = ModelRetry(jitter = { 0.0 })
        var calls = 0
        try { retry.call(ModelRetry.Spent(), { 0L }, {}) { calls++; throw RpcException("quota_exceeded") } } catch (_: RpcException) {}
        assertEquals(1, calls)
        calls = 0
        try { retry.call(ModelRetry.Spent(), { 0L }, {}, giveUp = { true }) { calls++; throw RpcException("timeout") } } catch (_: RpcException) {}
        assertEquals(1, calls)
    }
}

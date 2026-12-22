// 停得掉（产品 11-11 §2.3）：喊停时规划循环正挂在等审批 / 等模型里也要当下结束；强制结束取消跑任务的协程；后台巡视给用户交办的任务让路。
// 11-11 真机：付款任务停在待批的卡上，phone.task.cancel 三次都回 cancelled:true，任务仍 running，占了手机 7 分钟。
package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaLoop
import dev.yoli.pam.hands.mika.MikaPort
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private val PAY = ScreenSnapshot("s1", "com.sankuai.meituan", listOf(
    UiElement("@e1", "Button", "极速支付", 500, 500, listOf(230, 230, 270, 270), null, true, false, false)), 1000, 2000, hash = 1)

private class OnePage : MikaPort {
    val acts = mutableListOf<MikaAction>()
    override suspend fun observe() = PAY
    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult { acts += a; return ActResult(true, true) }
}

/** Core 那头：审批一直不回（卡在待批的卡上）；模型可选一直不回。 */
private class HangingCore(private val hangModel: Boolean = false) : PhoneCoreLink {
    val asked = CompletableDeferred<Unit>()
    var approveCancelled = false
    override suspend fun model(system: String, messages: List<Pair<String, String>>): String {
        if (hangModel) { asked.complete(Unit); awaitCancellation() }
        return """{"countdown":null,"action":"tap","ref":"@e1","label":"极速支付"}"""
    }
    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?): PhoneApproval {
        asked.complete(Unit)
        try { awaitCancellation() } finally { approveCancelled = true }
    }
    override suspend fun progress(step: Int, text: String) {}
}

class PhoneStopTest {
    private val req = PhoneTaskRequest(goal = "在美团确认订单页点极速支付", runId = "prun_x", constraints = NO_CONSTRAINTS, sessionId = NO_SESSION)

    @Test fun raceReturnsTheValueWhenNobodyStops() = runBlocking {
        assertEquals("ok", StopSignal().race { delay(10); "ok" })
    }

    @Test fun raceGivesUpTheMomentStopIsRequested() = runBlocking {
        val stop = StopSignal()
        var cancelled = false
        val r = async { stop.race { try { awaitCancellation() } finally { cancelled = true } } }
        delay(20)
        stop.request("用户按了停止")
        assertNull(withTimeout(2_000) { r.await() })
        assertTrue(cancelled)
        assertNull(stop.race { "不该再跑" })  // 已经喊停：不再发起新的等待
    }

    @Test fun stopWhileWaitingForApprovalEndsTheLoopWithoutTapping() = runBlocking {
        val stop = StopSignal()
        val core = HangingCore()
        val port = OnePage()
        val run = async { MikaLoop(port, StoppableLink(core, stop)).run(req, stop) }
        withTimeout(2_000) { core.asked.await() }  // 循环挂在 phone.task.approve 上
        stop.request("用户按了停止")
        val r = withTimeout(2_000) { run.await() }
        assertEquals("stopped", r.outcome)
        assertEquals("用户按了停止", r.message)
        assertTrue(port.acts.isEmpty())  // 没批准就没点
        assertTrue(core.approveCancelled)
    }

    @Test fun stopWhileWaitingForTheModelEndsTheLoop() = runBlocking {
        val stop = StopSignal()
        val core = HangingCore(hangModel = true)
        val run = async { MikaLoop(OnePage(), StoppableLink(core, stop)).run(req, stop) }
        withTimeout(2_000) { core.asked.await() }
        stop.request("用户按了停止")
        val r = withTimeout(2_000) { run.await() }
        // 循环把它记成调模型失败；PhoneTaskCommands 见喊停过会改记 stopped。这里只要求它当下结束、不再往下走
        assertTrue(r.outcome in setOf("failed", "stopped"))
    }

    @Test fun forcedCancelKillsTheJobAndOnlyItsOwnRun() = runBlocking {
        val cur = PhoneTaskRunner.Current("prun_a", PhoneEngines.MIKA, 0, StopSignal())
        assertTrue(PhoneTaskRunner.claim(cur))
        try {
            val job = launch { awaitCancellation() }
            cur.job = job
            assertFalse(PhoneTaskRunner.cancel("prun_other", "别的任务", force = true))  // 点名别的 run_id：不动这一件
            assertNull(cur.stop.requested)
            assertTrue(PhoneTaskRunner.cancel("prun_a", "已按要求停下"))
            assertEquals("已按要求停下", cur.stop.requested)
            assertFalse(job.isCancelled)  // 不带 force：只喊停，等它自己收尾
            assertTrue(PhoneTaskRunner.cancel("prun_a", "已按要求停下", force = true))
            assertTrue(cur.forced && job.isCancelled)
            assertTrue(PhoneTaskRunner.get("prun_a") === cur) // 取消请求不是退出确认，占位仍在
        } finally {
            PhoneTaskRunner.release(cur)
        }
    }

    @Test fun backgroundWatchYieldsToAUserTaskButAUserTaskDoesNot() = runBlocking {
        val watch = PhoneTaskRunner.Current("watch-1", PhoneTaskRunner.WATCH, 0, StopSignal())
        assertTrue(PhoneTaskRunner.claim(watch))
        val patrol = launch { watch.stop.await(); PhoneTaskRunner.release(watch) }  // 巡视听到喊停就放手
        assertTrue(PhoneTaskRunner.yieldBackground(waitMs = 2_000, pollMs = 10))
        patrol.join()
        assertTrue(PhoneTaskRunner.yieldBackground())  // 空着

        val task = PhoneTaskRunner.Current("prun_b", PhoneEngines.MIKA, 0, StopSignal())
        assertTrue(PhoneTaskRunner.claim(task))
        try {
            assertFalse(PhoneTaskRunner.yieldBackground(waitMs = 50, pollMs = 10))
            assertNull(task.stop.requested)  // 用户交办的任务不会被后来的挤掉
        } finally {
            PhoneTaskRunner.release(task)
        }
    }
}

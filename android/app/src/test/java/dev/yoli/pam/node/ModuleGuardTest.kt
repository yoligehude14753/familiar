// 执行前守卫（node/ModuleGuard.kt）：高敏模块的开关在审批 / 授权框这类挂起点之后还要再判一次；等的工夫里模块被关，挂起的询问立刻取消、
// 回 module_disabled，不等用户点；已经在跑的长任务被请求停下而不是被硬取消。审批器用假的（CompletableDeferred 当用户的答复）。
package dev.yoli.pam.node

import android.content.ContextWrapper
import android.content.pm.PackageManager
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withContext
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class ModuleGuardTest {
    private class ModuleOff : RuntimeException("module_disabled")

    private val smsOn = MutableStateFlow(true)
    private val watch = ModuleWatch(PhoneModules.SMS, smsOn) { ModuleOff() }

    /** 假的审批器：用户的答复由测试给；记下询问是否被撤掉（对应 NodePolicy.ask 的 finally 把框撤出队列、收掉通知） */
    private class FakeApprover {
        val answer = CompletableDeferred<Boolean>()
        var withdrawn = false
        suspend fun ask(): Boolean = try { answer.await() } finally { withdrawn = !answer.isCompleted }
    }

    /** NodeExecutor.execute 的同一套顺序：审批（挂起点）→ 审批后复查 → 副作用 */
    private suspend fun sendSms(approver: FakeApprover, sent: MutableList<String>): String = withContext(watch) {
        watch.requireOn()
        val allowed = ModuleGuard.waiting { approver.ask() }
        if (!allowed) return@withContext "denied"
        watch.requireOn()
        watch.running(null) { sent += "hi"; "sent" }
    }

    @Test fun approvedWhileModuleStaysOnRuns() = runTest {
        val approver = FakeApprover()
        val sent = mutableListOf<String>()
        val call = async { sendSms(approver, sent) }
        runCurrent()
        approver.answer.complete(true)
        assertEquals("sent", call.await())
        assertEquals(listOf("hi"), sent)
    }

    @Test fun turningModuleOffWhileWaitingCancelsTheAskWithoutUserAnswer() = runTest {
        val approver = FakeApprover()
        val sent = mutableListOf<String>()
        val call = async { runCatching { sendSms(approver, sent) } }
        runCurrent()
        smsOn.value = false
        val outcome = call.await()
        assertTrue(outcome.exceptionOrNull() is ModuleOff)
        assertTrue("询问应被撤掉，不等用户点", approver.withdrawn)
        assertTrue(sent.isEmpty())
        // 旧弹框上晚到的「允许」没有任何效果
        approver.answer.complete(true)
        runCurrent()
        assertTrue(sent.isEmpty())
    }

    @Test fun moduleTurnedOffRightAfterApprovalIsCaughtBeforeSideEffect() = runTest {
        val sent = mutableListOf<String>()
        val outcome = runCatching {
            withContext(watch) {
                ModuleGuard.waiting { smsOn.value = false; true } // 用户点允许的同一刻，另一端关了模块
                watch.requireOn()
                sent += "hi"
            }
        }
        assertTrue(outcome.exceptionOrNull() is ModuleOff)
        assertTrue(sent.isEmpty())
    }

    @Test fun moduleAlreadyOffNeverAsks() = runTest {
        smsOn.value = false
        var asked = false
        val outcome = runCatching { withContext(watch) { ModuleGuard.waiting { asked = true } } }
        assertTrue(outcome.exceptionOrNull() is ModuleOff)
        assertFalse(asked)
    }

    @Test fun commandsNotManagedByModulesAreUnaffected() = runTest {
        smsOn.value = false
        assertEquals("ok", ModuleGuard.waiting { "ok" })
    }

    @Test fun blockReturningNullRunsOnceWithAndWithoutWatch() = runTest {
        var guardedCalls = 0
        val guarded: String? = withContext(watch) { ModuleGuard.waiting<String?> { guardedCalls++; null } }
        assertEquals(null, guarded)
        assertEquals(1, guardedCalls)
        var plainCalls = 0
        val plain: String? = ModuleGuard.waiting<String?> { plainCalls++; null }
        assertEquals(null, plain)
        assertEquals(1, plainCalls)
    }

    /** 协程调试模式（单测开着断言）跨 async 边界会复制异常以补全栈，所以比类型和消息，不比同一实例 */
    @Test fun otherFailuresPassThroughUnchanged() = runTest {
        val outcome = runCatching { withContext(watch) { ModuleGuard.waiting<Unit> { throw IllegalStateException("boom") } } }
        val failure = outcome.exceptionOrNull()
        assertTrue(failure is IllegalStateException)
        assertEquals("boom", failure?.message)
    }

    @Test fun runningLongTaskIsAskedToStopNotHardCancelled() = runTest {
        val finish = CompletableDeferred<String>()
        var stopRequests = 0
        val task = async { watch.running({ stopRequests++; finish.complete("stopped") }) { finish.await() } }
        runCurrent()
        smsOn.value = false
        runCurrent()
        assertEquals(1, stopRequests)
        assertEquals("任务自己收尾、照实回结果", "stopped", task.await())
    }

    // ---------- 系统授权框（PermissionBroker.ensure）同一个守卫 ----------
    private val calendar = listOf("android.permission.READ_CALENDAR")
    private val noneGranted = object : ContextWrapper(null) {
        override fun checkPermission(permission: String, pid: Int, uid: Int): Int = PackageManager.PERMISSION_DENIED
    }

    @Test fun permissionDialogNotYetShownIsWithdrawnWhenModuleTurnsOff() = runTest {
        val broker = PermissionBroker(noneGranted).apply { uiAttached = true }
        val call = async { runCatching { withContext(watch) { broker.ensure(calendar) } } }
        runCurrent()
        smsOn.value = false
        assertTrue(call.await().exceptionOrNull() is ModuleOff)
        // 申请作废：界面之后才来认领也不弹
        var claimed: Boolean? = null
        backgroundScope.launch { broker.asks.collect { claimed = broker.begin(it) } }
        runCurrent()
        assertEquals(false, claimed)
    }
}

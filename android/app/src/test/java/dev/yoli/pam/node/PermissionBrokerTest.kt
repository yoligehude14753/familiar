// 弹系统授权框的通道（node/PermissionBroker.kt）：「每项只问一次」要靠它分清框弹没弹出来——弹出来才调 onShown，
// 没弹出来的（不在前台、被挡住、到点）作废且之后不会补弹；一次只弹一个；申请早于界面开始收也不丢。
package dev.yoli.pam.node

import android.content.ContextWrapper
import android.content.pm.PackageManager
import dev.yoli.pam.node.PermissionBroker.Outcome
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class PermissionBrokerTest {
    private val granted = mutableSetOf<String>()
    private val ctx = object : ContextWrapper(null) {
        override fun checkPermission(permission: String, pid: Int, uid: Int): Int =
            if (permission in granted) PackageManager.PERMISSION_GRANTED else PackageManager.PERMISSION_DENIED
    }
    private val broker = PermissionBroker(ctx).apply { uiAttached = true }
    private val calendar = listOf("android.permission.READ_CALENDAR")
    private val location = listOf("android.permission.ACCESS_FINE_LOCATION", "android.permission.ACCESS_COARSE_LOCATION")

    /** 假的 MainActivity：收到申请就弹框（认领），用户按 [answer] 点；null = 框一直开着没人点 */
    private fun TestScope.activity(answer: ((Array<String>) -> Unit)?) = backgroundScope.launch {
        broker.asks.collect { ask ->
            if (broker.begin(ask) && answer != null) { answer(ask.perms); broker.finish(emptyMap()) }
        }
    }

    @Test fun alreadyGrantedNeedsNoDialog() = runTest {
        granted += calendar
        var shown = 0
        activity { error("不该弹框") }
        assertEquals(Outcome.Granted, broker.ensure(calendar) { shown++ })
        assertEquals(0, shown)
    }

    @Test fun nothingIsShownWhileTheUiIsNotInForeground() = runTest {
        broker.uiAttached = false
        var shown = 0
        assertEquals(Outcome.NotShown, broker.ensure(calendar) { shown++ })
        activity { error("回到前台后也不该补弹") }
        broker.uiAttached = true
        runCurrent()
        assertEquals(0, shown)
    }

    @Test fun shownAndAllowed() = runTest {
        activity { granted += it }
        var shown = 0
        assertEquals(Outcome.Granted, broker.ensure(calendar) { shown++ })
        assertEquals(1, shown)
        assertFalse(broker.dialogOpen(calendar))
    }

    @Test fun shownAndRefused() = runTest {
        activity { }
        var shown = 0
        assertEquals(Outcome.Refused, broker.ensure(calendar) { shown++ })
        assertEquals(1, shown)
    }

    @Test fun onlyMissingPermissionsAreRequestedAndAnyOfPassesWithOne() = runTest {
        val asked = mutableListOf<List<String>>()
        activity { asked += it.toList(); granted += location[1] } // 用户选了「大致位置」
        assertEquals(Outcome.Granted, broker.ensure(location, anyOf = true))
        assertEquals(listOf(location), asked)
        // 全都要的：还缺精确位置，只申请缺的那一项
        assertEquals(Outcome.Refused, broker.ensure(location))
        assertEquals(listOf(location, listOf(location[0])), asked)
    }

    @Test fun noAnswerWithinTheBudgetLeavesTheDialogOpen() = runTest {
        activity(null)
        var shown = 0
        assertEquals(Outcome.NoAnswer, broker.ensure(calendar, timeoutMs = 3_000) { shown++ })
        assertEquals(3_000, currentTime) // 只等调用方给的预算
        assertEquals(1, shown)
        assertTrue(broker.dialogOpen(calendar))
        assertFalse(broker.dialogOpen(location))
        broker.finish(emptyMap()) // 用户后来点了
        assertFalse(broker.dialogOpen(calendar))
    }

    @Test fun requestMadeBeforeTheActivityStartsCollectingIsStillShown() = runTest {
        // 点通知冷启动：申请先到，MainActivity 后开始收
        val outcome = async { broker.ensure(calendar, timeoutMs = 60_000) }
        runCurrent()
        activity { granted += it }
        assertEquals(Outcome.Granted, outcome.await())
    }

    @Test fun neverShownWithinTheBudgetIsWithdrawnForGood() = runTest {
        var shown = 0
        assertEquals(Outcome.NotShown, broker.ensure(calendar, timeoutMs = 2_000) { shown++ }) // 应用锁一直锁着：没人弹
        activity { granted += it } // 解锁后收到这条过期的申请
        runCurrent()
        assertEquals(0, shown)
        assertFalse(broker.granted(calendar[0]))
    }

    @Test fun zeroBudgetShowsNothing() = runTest {
        activity { granted += it }
        var shown = 0
        assertEquals(Outcome.NotShown, broker.ensure(calendar, timeoutMs = -500) { shown++ })
        runCurrent()
        assertEquals(0, shown)
    }

    @Test fun leavingForegroundBeforeTheDialogShowsEndsTheWait() = runTest {
        val outcome = async { broker.ensure(calendar, timeoutMs = Long.MAX_VALUE) }
        runCurrent()
        broker.uiAttached = false
        assertEquals(Outcome.NotShown, outcome.await())
        assertEquals(0, currentTime)
    }

    @Test fun leavingForegroundWhileTheDialogIsOpenKeepsWaitingForTheAnswer() = runTest {
        activity(null)
        val outcome = async { broker.ensure(calendar, timeoutMs = 60_000) }
        runCurrent()
        broker.uiAttached = false // 框开着时切到别的 App
        advanceTimeBy(30_000)
        granted += calendar // 回来点了允许
        broker.finish(emptyMap())
        assertEquals(Outcome.Granted, outcome.await())
    }

    @Test fun oneDialogAtATimeAndAnAbandonedOneDoesNotBlockTheNext() = runTest {
        activity(null)
        assertEquals(Outcome.NoAnswer, broker.ensure(calendar, timeoutMs = 1_000))
        // 上一个框还开着：第二个申请弹不出来
        var shown = 0
        assertEquals(Outcome.NotShown, broker.ensure(location, timeoutMs = 1_000) { shown++ })
        assertEquals(0, shown)
        broker.abandon() // 界面关了，那个框的结果不会再回来
        assertEquals(Outcome.NoAnswer, broker.ensure(location, timeoutMs = 1_000) { shown++ })
        assertEquals(1, shown)
    }

    @Test fun cancelledRequestIsNotShownLater() = runTest {
        var shown = 0
        val job = launch { broker.ensure(calendar, timeoutMs = 60_000) { shown++ } }
        runCurrent()
        job.cancel()
        activity { granted += it }
        runCurrent()
        assertEquals(0, shown)
    }
}

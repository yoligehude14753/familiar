// 「一键开齐」清单的规则（node/PermChecklist.kt）：行序、不适用的行不列、助手配对排第一又能让到最后、
// 主按钮的下一步（去哪一项 / 等助手 / 再看一遍 / 完成）、读不到的行不原地打转、进度计数。
package dev.yoli.pam.node

import dev.yoli.pam.node.PermChecklist.Action
import dev.yoli.pam.node.PermGuide.State
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PermChecklistTest {
    private val all: (String) -> Boolean = { true }
    private val full = PermChecklist.items(all)

    private fun states(vararg on: String): (String) -> State = { if (it in on) State.On else State.Off }

    @Test fun orderPutsPairingFirstThenPopupsThenSettingsPages() {
        assertEquals(
            listOf(PermGuide.PHONE_SHELL, PermChecklist.RUNTIME, PermGuide.NOTIF_ACCESS, PermGuide.USAGE, PermGuide.BATTERY, PermGuide.A11Y, PermGuide.MIUI_POPUP),
            full,
        )
    }

    @Test fun notApplicableRowsAreLeftOut() {
        // 不是小米、系统低于 Android 12（没有无线调试配对）：只剩弹框、通知使用权、使用情况、电池、无障碍
        val items = PermChecklist.items({ it != PermGuide.MIUI_POPUP && it != PermGuide.PHONE_SHELL })
        assertEquals(listOf(PermChecklist.RUNTIME, PermGuide.NOTIF_ACCESS, PermGuide.USAGE, PermGuide.BATTERY, PermGuide.A11Y), items)
    }

    @Test fun skippingPairingMovesItToTheEnd() {
        val items = PermChecklist.items(all, skippedShell = true)
        assertEquals(PermGuide.PHONE_SHELL, items.last())
        assertEquals(PermChecklist.RUNTIME, items.first())
        assertEquals(full.size, items.size)
    }

    @Test fun skippingPairingWhenNotListedChangesNothing() {
        val items = PermChecklist.items({ it != PermGuide.PHONE_SHELL }, skippedShell = true)
        assertFalse(PermGuide.PHONE_SHELL in items)
    }

    @Test fun firstActionIsTheFirstRowAndMarkedFirst() {
        assertEquals(Action.Go(PermGuide.PHONE_SHELL, first = true), PermChecklist.action(full, states(), emptySet()))
    }

    @Test fun nextActionSkipsRowsAlreadyOn() {
        val on = states(PermGuide.PHONE_SHELL, PermChecklist.RUNTIME, PermGuide.NOTIF_ACCESS)
        assertEquals(Action.Go(PermGuide.USAGE, first = false), PermChecklist.action(full, on, setOf(PermGuide.PHONE_SHELL)))
    }

    @Test fun visitedButStillOffRowsAreLeftForLaterNotRepeatedImmediately() {
        // 助手配对去过了、没配成：先去后面的行，不原地再跳一次
        val a = PermChecklist.action(full, states(), setOf(PermGuide.PHONE_SHELL))
        assertEquals(Action.Go(PermChecklist.RUNTIME, first = false), a)
    }

    @Test fun everyRowVisitedButSomeStillOffOffersRetry() {
        val a = PermChecklist.action(full, states(PermChecklist.RUNTIME), full.toSet())
        assertEquals(Action.Retry, a)
    }

    @Test fun allOnIsDone() {
        assertEquals(Action.Done, PermChecklist.action(full, { State.On }, emptySet()))
    }

    @Test fun unreadableRowIsVisitedOnceThenNotChased() {
        // 小米个别开关读不到：去过一次就不再追，整张清单算走完
        val st: (String) -> State = { if (it == PermGuide.MIUI_POPUP) State.Unknown else State.On }
        assertEquals(Action.Go(PermGuide.MIUI_POPUP, first = true), PermChecklist.action(full, st, emptySet()))
        assertEquals(Action.Done, PermChecklist.action(full, st, setOf(PermGuide.MIUI_POPUP)))
    }

    @Test fun waitsWhileTheHelperIsTurningThingsOn() {
        assertEquals(Action.Wait, PermChecklist.action(full, states(PermGuide.PHONE_SHELL), emptySet(), busy = true))
    }

    @Test fun doneAfterThePairingTurnedEverythingOn() {
        // 配对成功后助手把后面的行都开了：状态全 On，主按钮直接是完成
        assertEquals(Action.Done, PermChecklist.action(full, { State.On }, setOf(PermGuide.PHONE_SHELL)))
    }

    @Test fun runtimeRowIsOnOnlyWhenEveryApplicablePopupIsGranted() {
        val keys = listOf("sms", "contacts", "photos")
        assertEquals(State.On, PermChecklist.runtimeState(keys) { true })
        assertEquals(State.Off, PermChecklist.runtimeState(keys) { it != "photos" })
        assertEquals(State.On, PermChecklist.runtimeState(emptyList()) { false })
    }

    @Test fun countsOnRowsOverTotal() {
        assertEquals(2 to full.size, PermChecklist.counts(full, states(PermGuide.USAGE, PermGuide.BATTERY)))
    }

    @Test fun pairingStepsShowWhileItIsCurrentOrWasVisitedButNotOnceOn() {
        assertTrue(PermChecklist.showShellSteps(PermGuide.PHONE_SHELL, State.Off, visited = false))
        assertTrue(PermChecklist.showShellSteps(PermGuide.USAGE, State.Off, visited = true))
        assertFalse(PermChecklist.showShellSteps(PermGuide.USAGE, State.Off, visited = false))
        assertFalse(PermChecklist.showShellSteps(PermGuide.PHONE_SHELL, State.On, visited = true))
    }
}

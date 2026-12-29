// 被清理 / 强停后自己回来的规则（hands/shell/HelperRestore.kt，照 Mika）
package dev.yoli.pam.hands.shell

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class HelperRestoreTest {
    @get:org.junit.Rule val strings = dev.yoli.pam.hands.PhoneTextRule()

    @Test fun usbStartedHelperThatDiedIsLostNotUnpaired() {
        assertTrue(ShellRecovery.lostWithoutPairing(paired = false, usbStarted = true))
        assertFalse(ShellRecovery.lostWithoutPairing(paired = false, usbStarted = false)) // 从没有过助手：仍是没配对
        assertFalse(ShellRecovery.lostWithoutPairing(paired = true, usbStarted = true)) // 配对过：走原来的重连
    }

    private val pkg = "dev.yoli.pam"
    private val me = "dev.yoli.pam/dev.yoli.pam.accessibility.PamAccessibilityService"

    @Test fun wishAlwaysRevivesAndOnlyRestoresAccessibilityTheUserStillHasOn() {
        assertEquals(3, RestoreWish.flags(accessibilityDeclined = false, accessibilityListed = true))
        assertEquals(1, RestoreWish.flags(accessibilityDeclined = true, accessibilityListed = true)) // 用户亲手关的不替他开
        assertEquals(1, RestoreWish.flags(accessibilityDeclined = false, accessibilityListed = false)) // 从没开过
    }

    @Test fun helperRestoresAtMostThreeTimesInTenMinutes() {
        val p = HelperRestorePolicy()
        val wish = RestoreWish.REVIVE
        assertEquals(HelperRestorePolicy.Decision.AppBack, p.decide(wish, appBack = true, now = 0)) // 等的 8 秒里自己回来了
        assertEquals(HelperRestorePolicy.Decision.NotWanted, p.decide(0, appBack = false, now = 0)) // 还没交来心愿
        repeat(3) { assertEquals(HelperRestorePolicy.Decision.Restore, p.decide(wish, false, 1_000L * it)) }
        assertEquals(HelperRestorePolicy.Decision.BackedOff, p.decide(wish, false, 60_000)) // 一拉起来就又死：停手
        assertEquals(HelperRestorePolicy.Decision.Restore, p.decide(wish, false, 10 * 60_000L + 2_000)) // 窗口过去再拉
    }

    @Test fun offWifiOnlyWhenNoWifiAndWirelessDebuggingKnownOff() {
        assertTrue(ShellRecovery.offWifi(wifi = false, wireless = false))
        assertFalse(ShellRecovery.offWifi(wifi = false, wireless = null)) // 读不到：不下结论
        assertFalse(ShellRecovery.offWifi(wifi = false, wireless = true)) // 热点等：无线调试还开着，照常连
        assertFalse(ShellRecovery.offWifi(wifi = true, wireless = false)) // 有 Wi-Fi：走原来的自动打开
    }

    @Test fun offWifiStopsRetryingEvenIfWeCanTurnItOn() {
        assertFalse(ShellRecovery.worthRetrying(rePair = false, wirelessOff = true, canTurnOnWireless = true, offWifi = true))
        assertTrue(ShellRecovery.worthRetrying(rePair = false, wirelessOff = true, canTurnOnWireless = true, offWifi = false))
    }

    @Test fun offWifiDetailTellsReasonAndWayOut() {
        val off = ShellRecovery.offWifiDetail(usbDebugging = false)
        assertTrue(off.contains("没连 Wi-Fi") && off.contains("回到 Wi-Fi") && off.contains("USB 调试") && off.contains("不用插线"))
        val on = ShellRecovery.offWifiDetail(usbDebugging = true)
        assertTrue(on.contains("回到 Wi-Fi") && !on.contains("不用插线")) // 已经开着就不再劝
        assertTrue(ShellRecovery.offWifiTaskNote(false).contains("USB 调试"))
        assertFalse(ShellRecovery.offWifiTaskNote(true).contains("USB 调试"))
        for (t in listOf(off, on, ShellRecovery.offWifiTaskNote(false))) assertFalse(t.contains("Core") || t.contains("中继") || t.contains("同步"))
    }

    @Test fun offWifiNoticeOncePerDayOnlyWhenUsbDebuggingOff() {
        val day = ShellRecovery.OFF_WIFI_NOTICE_GAP_MS
        assertTrue(ShellRecovery.tellOffWifi(offWifi = true, usbDebugging = false, lastToldAt = 0, now = 1_000))
        assertFalse(ShellRecovery.tellOffWifi(true, false, lastToldAt = 1_000, now = 1_000 + day - 1)) // 24 小时内不重复
        assertTrue(ShellRecovery.tellOffWifi(true, false, lastToldAt = 1_000, now = 1_000 + day))
        assertFalse(ShellRecovery.tellOffWifi(true, usbDebugging = true, lastToldAt = 0, now = 1_000)) // USB 调试开着：助手本不会停
        assertFalse(ShellRecovery.tellOffWifi(offWifi = false, usbDebugging = false, lastToldAt = 0, now = 1_000))
    }

    @Test fun reconnectBacksOffLikeMika() {
        assertEquals(listOf(0L, 2_000L, 4_000L, 8_000L, 16_000L), (0 until ShellRecovery.MAX_ATTEMPTS).map(ShellRecovery::backoffMs))
        assertEquals(30_000L, ShellRecovery.backoffMs(9))
    }

    @Test fun reconnectStopsWhenOnlyTheUserCanFixIt() {
        assertTrue(ShellRecovery.worthRetrying(rePair = false, wirelessOff = false, canTurnOnWireless = false))
        assertFalse(ShellRecovery.worthRetrying(rePair = true, wirelessOff = false, canTurnOnWireless = true)) // 要重新配对
        assertFalse(ShellRecovery.worthRetrying(rePair = false, wirelessOff = true, canTurnOnWireless = false)) // 无线调试关着、自己开不了
        assertTrue(ShellRecovery.worthRetrying(rePair = false, wirelessOff = true, canTurnOnWireless = true)) // 开机后 Wi-Fi 还没连上：接着试
    }

    @Test fun helperWritesAccessibilityBackWithoutTouchingOtherServices() {
        val enable = "settings put secure accessibility_enabled 1"
        assertEquals(listOf("settings put secure enabled_accessibility_services 'com.a/.S:$me'", enable), ShellRecovery.accessibilityCommands("com.a/.S\n", pkg))
        assertEquals(listOf("settings put secure enabled_accessibility_services '$me'", enable), ShellRecovery.accessibilityCommands("null", pkg))
        assertEquals(listOf(enable), ShellRecovery.accessibilityCommands("com.a/.S:$me", pkg)) // 已在列表里：只开总开关
    }

    @Test fun unboundAccessibilityIsRepairedOnlyWhenFamiliarMayAndCan() {
        fun e(connected: Boolean = false, ever: Boolean = true, declined: Boolean = false, unlocked: Boolean = true, canWrite: Boolean = true) =
            A11yRepair.eligible(connected, ever, declined, unlocked, canWrite)
        assertTrue(e())
        assertFalse(e(connected = true))
        assertFalse(e(ever = false)) // 从没开过：不替用户开
        assertFalse(e(declined = true)) // 用户亲手关的
        assertFalse(e(unlocked = false)) // 开机后还没解锁，服务本来就绑不上
        assertFalse(e(canWrite = false)) // 没授权也没助手
    }

    @Test fun wirelessSwitchChangeReconnectsOnlyWhenPairedAndHelperIsGone() {
        assertTrue(ShellRecovery.reconnectOnWirelessChange(running = false, paired = true))
        assertFalse(ShellRecovery.reconnectOnWirelessChange(running = true, paired = true)) // 助手在着不用动
        assertFalse(ShellRecovery.reconnectOnWirelessChange(running = false, paired = false)) // 没配对过：不去连
    }

    @Test fun unmarkedPhoneWithAKeyTriesARealConnectionOnce() {
        val now = 1_000_000L
        val gap = ShellRecovery.PROBE_GAP_MS
        assertTrue(ShellRecovery.probeUnmarked(paired = false, keyStored = true, wifi = true, wireless = true, lastFailedAt = 0, now = now))
        assertFalse(ShellRecovery.probeUnmarked(true, true, true, true, 0, now)) // 记过配对：走原来的重连
        assertFalse(ShellRecovery.probeUnmarked(false, false, true, true, 0, now)) // 没有钥匙：没配对过，不去试
        assertFalse(ShellRecovery.probeUnmarked(false, true, false, true, 0, now)) // 没连 Wi-Fi
        assertFalse(ShellRecovery.probeUnmarked(false, true, true, false, 0, now)) // 无线调试关着：不替没配对的人打开
        assertFalse(ShellRecovery.probeUnmarked(false, true, true, null, 0, now)) // 读不到：不下结论
        assertFalse(ShellRecovery.probeUnmarked(false, true, true, true, lastFailedAt = now - gap + 1, now = now)) // 刚被拒：先别扫
        assertTrue(ShellRecovery.probeUnmarked(false, true, true, true, lastFailedAt = now - gap, now = now))
        assertTrue(ShellRecovery.probeUnmarked(false, true, true, true, lastFailedAt = now + 5_000, now = now)) // 时钟倒退：不算
    }

    @Test fun wirelessSwitchChangeReconnectsWhenMarkedOrWorthProbing() {
        assertTrue(ShellRecovery.reconnectOnWirelessChange(running = false, paired = false, probe = true))
        assertFalse(ShellRecovery.reconnectOnWirelessChange(running = true, paired = false, probe = true))
        assertFalse(ShellRecovery.reconnectOnWirelessChange(running = false, paired = false, probe = false))
    }
}

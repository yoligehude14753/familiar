package dev.yoli.pam.hands.shell

import dev.yoli.pam.hands.shell.PairPlan.Action
import dev.yoli.pam.hands.shell.PairPlan.Next
import dev.yoli.pam.hands.shell.PairPlan.Page
import dev.yoli.pam.hands.shell.PairPlan.Why
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 配对前提的穷举测试：PairPlan 只依赖 [PhoneSnapshot]；每种组合的动作（直接办 / 引导到哪页 / 等 / 进入配对）都在这里钉死。 */
class PairPlanSnapshotTest {
    private fun <T> v(x: T) = Reading(x, "test", Trust.Verified)
    private fun unknown() = Reading(false, "test", Trust.Unknown)

    private fun snap(
        wifi: WifiLink = WifiLink.Connected, dev: Boolean = true, wireless: Boolean = true, secure: Boolean = false,
        a11y: Boolean = true, restricted: Boolean = false, running: Boolean = false, paired: Boolean = false,
    ) = PhoneSnapshot(v(wifi), v(dev), v(wireless), v(secure), v(a11y), v(restricted), paired, running)

    private fun next(s: PhoneSnapshot, p: PairPlan.Progress = PairPlan.Progress()) = PairPlan.next(s, p)

    @Test fun pairingDoesNotWriteSettingsEvenWithPreviouslyGrantedAccess() {
        val progress = PairPlan.Progress()
        assertEquals(Next.Guide(Page.AboutPhone, Why.DeveloperOff), PairPlan.userManagedNext(snap(dev = false, secure = true), progress))
        assertEquals(Next.Guide(Page.WirelessDebugging, Why.WirelessNoPermission), PairPlan.userManagedNext(snap(wireless = false, secure = true), progress))
        assertEquals(Next.Pair(PairPlan.Mode.EnableA11y), PairPlan.userManagedNext(snap(a11y = false, secure = true), progress))
        assertEquals(Next.Pair(PairPlan.Mode.CodeOnly), PairPlan.userManagedNext(snap(a11y = false, secure = true), progress.copy(skipA11y = true)))
    }

    // ---- 2026-11-19 用户在场的那次：没开无线调试（Wi‑Fi 总开关还关着）→ 以前一律「去 Wi‑Fi 页」不说为什么 ----

    @Test fun wifiRadioOffGuidesToTheWifiSwitchPanelAndSaysWhy() {
        assertEquals(Next.Guide(Page.WifiPanel, Why.WifiRadioOff), next(snap(wifi = WifiLink.RadioOff, wireless = false, secure = true)))
        assertEquals(Next.Guide(Page.WifiPanel, Why.WifiRadioOff), next(snap(wifi = WifiLink.RadioOff, wireless = false, secure = false)))
    }

    @Test fun wifiOnButNotYetConnectedWaitsBeforeSendingTheUserAnywhere() {
        val s = snap(wifi = WifiLink.NotConnected, wireless = false, secure = true)
        assertEquals(Next.Wait(Why.WifiReconnecting), next(s))
        assertEquals(Next.Wait(Why.WifiReconnecting), next(s, PairPlan.Progress(wifiWaitMs = PairPlan.WIFI_RECONNECT_WAIT_MS - 1)))
        assertEquals(Next.Guide(Page.WifiList, Why.WifiNotConnected), next(s, PairPlan.Progress(wifiWaitMs = PairPlan.WIFI_RECONNECT_WAIT_MS)))
    }

    @Test fun connectedWifiWithWirelessDebuggingOffNeverGoesToTheWifiPage() {
        // 连着 Wi‑Fi（含「已连但无网」「双 Wi‑Fi」，快照里都是 Connected）、无线调试关：有授权直接开，没授权才去无线调试页
        assertEquals(Next.Do(Action.TurnOnWirelessDebugging), next(snap(wireless = false, secure = true)))
        assertEquals(Next.Guide(Page.WirelessDebugging, Why.WirelessNoPermission), next(snap(wireless = false, secure = false)))
    }

    @Test fun writeRefusedOrRevertedBySystemFallsBackToTheWirelessDebuggingPageOnce() {
        val failed = PairPlan.Progress(wirelessWriteFailed = true)
        assertEquals(Next.Guide(Page.WirelessDebugging, Why.WirelessNotAllowedHere), next(snap(wireless = false, secure = true), failed))
    }

    // ---- 开发者选项 ----

    @Test fun developerOptionsOffIsEnabledDirectlyWithSecureSettingsElseGuidedToAboutPhone() {
        assertEquals(Next.Do(Action.EnableDeveloperOptions), next(snap(dev = false, secure = true)))
        assertEquals(Next.Guide(Page.AboutPhone, Why.DeveloperOff), next(snap(dev = false, secure = false)))
        assertEquals(Next.Guide(Page.AboutPhone, Why.DeveloperWriteRefused), next(snap(dev = false, secure = true), PairPlan.Progress(developerWriteFailed = true)))
    }

    @Test fun developerOptionsComeBeforeWifiBecauseAboutPhoneNeedsNoWifi() {
        assertEquals(Next.Guide(Page.AboutPhone, Why.DeveloperOff), next(snap(dev = false, wifi = WifiLink.RadioOff)))
        assertEquals(Next.Do(Action.EnableDeveloperOptions), next(snap(dev = false, wifi = WifiLink.RadioOff, secure = true)))
    }

    // ---- 无障碍 / 受限制设置：前提都齐之后才轮到 ----

    @Test fun accessibilityIsEnabledDirectlyWithSecureSettingsAndSkipsTheRestrictedLock() {
        assertEquals(Next.Do(Action.EnableAccessibility), next(snap(a11y = false, secure = true, restricted = true)))
        assertEquals(Next.Pair(PairPlan.Mode.EnableA11y), next(snap(a11y = false, secure = false)))
        assertEquals(Next.Pair(PairPlan.Mode.Unlock), next(snap(a11y = false, secure = false, restricted = true)))
        assertEquals(Next.Pair(PairPlan.Mode.EnableA11y), next(snap(a11y = false, secure = true), PairPlan.Progress(a11yWriteFailed = true)))
    }

    @Test fun userWhoSkippedAccessibilityIsNotForcedAndGetsCodeOnly() {
        assertEquals(Next.Pair(PairPlan.Mode.CodeOnly), next(snap(a11y = false, secure = true), PairPlan.Progress(skipA11y = true)))
    }

    @Test fun everythingReadyGoesStraightToPairing() {
        assertEquals(Next.Pair(PairPlan.Mode.Auto), next(snap()))
        assertEquals(Next.Pair(PairPlan.Mode.Auto), next(snap(secure = true)))
    }

    @Test fun alreadyRunningNeedsNothing() {
        assertEquals(Next.Done, next(snap(wifi = WifiLink.RadioOff, dev = false, wireless = false, running = true)))
    }

    // ---- 读不到的项不拦路、不跳页 ----

    @Test fun unreadableReadingsNeverBlockOrJump() {
        val s = PhoneSnapshot(Reading(WifiLink.Connected, "x", Trust.Unknown), unknown(), unknown(), v(true), v(true), v(false), false, false)
        assertEquals(Next.Pair(PairPlan.Mode.Auto), next(s))
        assertEquals(PairPlan.NotFound.WindowClosed, PairPlan.notFound(s))
    }

    // ---- 穷举：所有组合都必须满足的不变式 ----

    @Test fun everyCombinationHonoursTheInvariants() {
        val bools = listOf(false, true)
        var n = 0
        for (wifi in WifiLink.values()) for (dev in bools) for (wireless in bools) for (secure in bools) for (a11y in bools) for (restricted in bools)
            for (waitMs in listOf(0L, PairPlan.WIFI_RECONNECT_WAIT_MS)) for (wFail in bools) {
                n++
                val s = snap(wifi, dev, wireless, secure, a11y, restricted)
                val r = next(s, PairPlan.Progress(wifiWaitMs = waitMs, wirelessWriteFailed = wFail))
                val label = "wifi=$wifi dev=$dev wireless=$wireless secure=$secure a11y=$a11y restricted=$restricted wait=$waitMs wFail=$wFail -> $r"
                // 1 能直接办的绝不跳页：有授权时不会因为开发者选项 / 无线调试 / 无障碍去设置页（写失败过的除外）
                if (secure && !wFail) {
                    assertFalse(label, r is Next.Guide && r.why in setOf(Why.DeveloperOff, Why.WirelessNoPermission))
                    assertFalse(label, r is Next.Guide && r.page == Page.AboutPhone)
                }
                // 2 Wi‑Fi 页只在 Wi‑Fi 真的有问题时出现，且一定带原因
                if (r is Next.Guide && (r.page == Page.WifiPanel || r.page == Page.WifiList)) {
                    assertTrue(label, wifi != WifiLink.Connected)
                    assertTrue(label, dev)
                }
                // 3 Wi‑Fi 连着时绝不去 Wi‑Fi 页、也绝不等 Wi‑Fi
                if (wifi == WifiLink.Connected) assertFalse(label, r is Next.Wait || (r is Next.Guide && r.why in setOf(Why.WifiRadioOff, Why.WifiNotConnected)))
                // 4 进入配对 ⇔ 开发者选项开、Wi‑Fi 连着、无线调试开（授权下 EnableAccessibility 先于配对）
                val ready = dev && wifi == WifiLink.Connected && wireless
                assertEquals(label, ready, r is Next.Pair || r == Next.Do(Action.EnableAccessibility))
                // 5 无线调试页只在 Wi‑Fi 连着、开发者选项开时才引导（没 Wi‑Fi 时系统会把它拨回去）
                if (r is Next.Guide && r.page == Page.WirelessDebugging) assertTrue(label, dev && wifi == WifiLink.Connected && !wireless)
                // 6 写无线调试只在 Wi‑Fi 连着时
                if (r == Next.Do(Action.TurnOnWirelessDebugging)) assertTrue(label, wifi == WifiLink.Connected && secure && !wFail)
                // 7 一定有结果（不会既不办也不指）
                assertTrue(label, r is Next.Do || r is Next.Guide || r is Next.Wait || r is Next.Pair)
            }
        assertEquals(3 * 2 * 2 * 2 * 2 * 2 * 2 * 2, n)
    }

    // ---- 快照里 Wi‑Fi 的判断 ----

    @Test fun wifiClassification() {
        fun w(nets: List<WifiNet>?, radio: Boolean?) = PhoneSnapshot.wifiOf(nets, radio)
        // 双 Wi‑Fi：只要有一个带地址的就是连着
        assertEquals(WifiLink.Connected, w(listOf(WifiNet(false, false), WifiNet(true, true)), true).value)
        // 已连但没外网 / 需要登录（validated=false）也是连着：配对走局域网
        assertEquals(WifiLink.Connected, w(listOf(WifiNet(true, false)), true).value)
        // 有网络对象但还没拿到地址：不算连上
        assertEquals(WifiLink.NotConnected, w(listOf(WifiNet(false, false)), true).value)
        // 没网络：看总开关
        assertEquals(WifiLink.RadioOff, w(emptyList(), false).value)
        assertEquals(WifiLink.NotConnected, w(emptyList(), true).value)
        // 总开关读不到但有网络：连着；网络读不到总开关关：关着；都读不到：Unknown 且按连着
        assertEquals(WifiLink.Connected, w(listOf(WifiNet(true, true)), null).value)
        assertEquals(WifiLink.RadioOff, w(null, false).value)
        val u = w(null, null)
        assertEquals(Trust.Unknown, u.trust)
        assertEquals(WifiLink.Connected, u.value)
    }
}

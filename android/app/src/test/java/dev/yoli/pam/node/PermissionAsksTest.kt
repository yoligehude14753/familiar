// 授权协调者（node/PermissionAsks.kt）：两份「问过」记录什么时候记、弹框 / 通知 / 拒绝 / 去设置怎么选、授权后先刷新健康缓存再上报。
// 对应 PR #1 审查 #6（模块申请没记系统层 asked）、#9（照片补问通知发不出也记了问过）、#10（健康授权完上报旧值）。
package dev.yoli.pam.node

import dev.yoli.pam.ui.SysPerms
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PermissionAsksTest {
    /** 两份落盘记录：guided_v.<项> 和系统层 asked.<项> */
    private class Ledger : PermissionAsks.Ledger {
        val guidedItems = mutableSetOf<String>()
        val systemAskedItems = mutableSetOf<String>()
        override fun guided(item: String) = item in guidedItems
        override fun markGuided(item: String) { guidedItems += item }
        override fun markSystemAsked(item: String) { systemAskedItems += item }
    }

    /** 假的手机；[answer] 是系统框的结果，NotShown = 框没弹出来 */
    private class Phone(var foreground: Boolean = true, var canNotify: Boolean = true,
                        var answer: PermissionBroker.Outcome = PermissionBroker.Outcome.Refused) : PermGuide.Asker {
        var dialogs = 0
        var notifications = 0
        override fun foreground() = foreground
        override suspend fun dialog(onShown: () -> Unit): PermissionBroker.Outcome {
            if (answer != PermissionBroker.Outcome.NotShown) { dialogs++; onShown() }
            return answer
        }
        override fun dialogOpen() = false
        override fun canNotify() = canNotify
        override fun notifyUser() { notifications++ }
        override fun granted(item: String) = false
    }

    private fun ask(item: String, ledger: Ledger, phone: Phone) = runBlocking { PermissionAsks.askOnce(item, ledger, phone) }

    // #6：系统框真弹出来时两份都记；权限页靠 asked 才能把「拒绝且不再询问」认成 Denied、带去设置页
    @Test fun shownDialogRecordsBothLedgers() {
        val ledger = Ledger()
        assertEquals(PermGuide.Reply.Denied, ask("contacts", ledger, Phone()))
        assertEquals(setOf("contacts"), ledger.guidedItems)
        assertEquals(setOf("contacts"), ledger.systemAskedItems)
    }

    @Test fun grantedDialogAlsoRecordsSystemAsked() {
        val ledger = Ledger()
        assertEquals(PermGuide.Reply.Proceed, ask("calendar", ledger, Phone(answer = PermissionBroker.Outcome.Granted)))
        assertTrue("calendar" in ledger.systemAskedItems)
    }

    // 发了通知：Familiar 这一次问过了（guided），但系统框还没弹过，不能记 asked（否则权限页会把从没弹过的当成永久拒绝）
    @Test fun notificationRecordsGuidedButNotSystemAsked() {
        val ledger = Ledger(); val phone = Phone(foreground = false)
        assertEquals(PermGuide.Reply.NotificationSent, ask("photos", ledger, phone))
        assertEquals(1, phone.notifications)
        assertTrue(ledger.guided("photos"))
        assertFalse("photos" in ledger.systemAskedItems)
    }

    // #9：通知发不出去、框也没弹：什么都不记，不占掉唯一的一次；之后在前台用到还能弹框
    @Test fun nothingRecordedWhenNeitherDialogNorNotificationReachedTheUser() {
        val ledger = Ledger(); val phone = Phone(foreground = false, canNotify = false)
        assertEquals(PermGuide.Reply.Denied, ask("photos", ledger, phone))
        assertTrue(ledger.guidedItems.isEmpty()); assertTrue(ledger.systemAskedItems.isEmpty())
        assertEquals(0, phone.notifications)
        phone.foreground = true
        ask("photos", ledger, phone)
        assertEquals(1, phone.dialogs)
        assertTrue(ledger.guided("photos") && "photos" in ledger.systemAskedItems)
    }

    @Test fun dialogNotShownAndNoNotificationRecordsNothing() {
        val ledger = Ledger()
        assertEquals(PermGuide.Reply.Denied, ask("location", ledger, Phone(canNotify = false, answer = PermissionBroker.Outcome.NotShown)))
        assertTrue(ledger.guidedItems.isEmpty()); assertTrue(ledger.systemAskedItems.isEmpty())
    }

    // #9：前台时照片补问也弹系统框（旧 MediaReask 在受限模式下前台也只发通知）
    @Test fun foregroundAskShowsDialogInsteadOfNotification() {
        val ledger = Ledger(); val phone = Phone(foreground = true)
        ask(MediaReask.ITEM, ledger, phone)
        assertEquals(1, phone.dialogs); assertEquals(0, phone.notifications)
    }

    @Test fun askedOnceThenOnlyDenies() {
        val ledger = Ledger(); val phone = Phone()
        ask("sms", ledger, phone)
        phone.foreground = false
        assertEquals(PermGuide.Reply.Denied, ask("sms", ledger, phone))
        assertEquals(1, phone.dialogs); assertEquals(0, phone.notifications)
    }

    // 模块打开 / 权限页 / 首启自己弹框时：两份一起记
    @Test fun recordDialogShownMarksEveryItemInBothLedgers() {
        val ledger = Ledger()
        PermissionAsks.recordDialogShown(listOf("sms", "sms_send"), ledger)
        assertEquals(setOf("sms", "sms_send"), ledger.guidedItems)
        assertEquals(setOf("sms", "sms_send"), ledger.systemAskedItems)
    }

    // ---------------- 「去开启」走哪条路 ----------------

    @Test fun turnOnRouteAsksDialogOnlyWhenNeverAsked() {
        assertEquals(PermissionAsks.TurnOn.Dialog("contacts"), PermissionAsks.turnOnRoute("contacts", SysPerms.State.NotDetermined, 34))
        // 拒绝且不再询问（asked 记了、系统不要求解释）：去应用权限页，不再 requestPermissions（点了没反应）
        assertEquals(PermissionAsks.TurnOn.AppDetails, PermissionAsks.turnOnRoute("contacts", SysPerms.State.Denied, 34))
    }

    @Test fun turnOnRouteNotificationsGoToNotificationSettingsOnceAsked() {
        assertEquals(PermissionAsks.TurnOn.Dialog("notifications"), PermissionAsks.turnOnRoute("notifications", SysPerms.State.NotDetermined, 34))
        assertEquals(PermissionAsks.TurnOn.NotificationSettings, PermissionAsks.turnOnRoute("notifications", SysPerms.State.Denied, 34))
    }

    @Test fun turnOnRoutePhotosReasksWhenPartial() {
        assertEquals(PermissionAsks.TurnOn.Dialog("photos"), PermissionAsks.turnOnRoute("photos", SysPerms.State.Approximate, 34))
        assertEquals(PermissionAsks.TurnOn.AppDetails, PermissionAsks.turnOnRoute("photos", SysPerms.State.Denied, 34))
    }

    @Test fun turnOnRouteBackgroundLocation() {
        // 前台定位还没问过：先问前台定位
        assertEquals(PermissionAsks.TurnOn.Dialog("location"),
            PermissionAsks.turnOnRoute("location_always", SysPerms.State.NotDetermined, 34, foregroundLocation = SysPerms.State.NotDetermined))
        // Android 11+ 系统不为后台定位弹框
        assertEquals(PermissionAsks.TurnOn.AppDetails,
            PermissionAsks.turnOnRoute("location_always", SysPerms.State.NotDetermined, 30, foregroundLocation = SysPerms.State.Granted))
        assertEquals(PermissionAsks.TurnOn.Dialog("location_always"),
            PermissionAsks.turnOnRoute("location_always", SysPerms.State.NotDetermined, 29, foregroundLocation = SysPerms.State.Granted))
    }

    // 模块打开时：拒绝且不再询问的项改走去设置那一步（要靠 #6 补上的 asked 记录才判得出 Denied）
    @Test fun moduleStepByDialogOnlyWhenTheSystemWillStillShowIt() {
        assertTrue(PermissionAsks.byDialog("sms", SysPerms.State.NotDetermined, 34, hasRuntimePermissions = true))
        assertFalse(PermissionAsks.byDialog("sms", SysPerms.State.Denied, 34, hasRuntimePermissions = true))
        assertFalse(PermissionAsks.byDialog("location_always", SysPerms.State.NotDetermined, 30, hasRuntimePermissions = true))
        assertFalse(PermissionAsks.byDialog("health", SysPerms.State.NotDetermined, 34, hasRuntimePermissions = false))
    }

    // ---------------- 授权后刷新上报 ----------------

    // #10：先刷新健康缓存，再报给 Core；顺序反了报上去的就是授权前的旧值
    @Test fun refreshUpdatesHealthCacheBeforeReporting() {
        val calls = mutableListOf<String>()
        var healthCache = false
        val refresher = object : PermissionAsks.Refresher {
            override suspend fun refreshHealth() { healthCache = true; calls += "health" }
            override fun reportToCore() { calls += "report:$healthCache" }
        }
        runBlocking { PermissionAsks.refresh(refresher) }
        assertEquals(listOf("health", "report:true"), calls)
    }

    @Test fun refreshStillReportsWhenHealthLookupFails() {
        var reported = false
        val refresher = object : PermissionAsks.Refresher {
            override suspend fun refreshHealth() { error("Health Connect 不可用") }
            override fun reportToCore() { reported = true }
        }
        runBlocking { PermissionAsks.refresh(refresher) }
        assertTrue(reported)
    }

    // ---------------- 照片补问的回话 ----------------

    @Test fun mediaReaskPromptedOnlyWhenSomethingReachedTheUser() {
        assertTrue(MediaReask.prompted(PermGuide.Reply.NotificationSent))
        assertTrue(MediaReask.prompted(PermGuide.Reply.AwaitingAnswer))
        assertTrue(MediaReask.prompted(PermGuide.Reply.Proceed))
        assertTrue(MediaReask.prompted(null)) // 同一项正被另一条命令问着
        assertFalse(MediaReask.prompted(PermGuide.Reply.Denied))
    }
}

// 系统授权什么时候要（node/PermGuide.kt）：受限模式首启只要通知 + 后台运行、其余用到时问一次（前台弹框，否则发通知，问到了才算一次）；
// 无限制模式的批量申请、引导页列的项、回来后的下一项、升级后只补新项、系统没弹框的兜底项、小米专有权限一项开齐、受限制的设置判断。
package dev.yoli.pam.node

import android.content.pm.PackageInstaller
import java.io.File
import org.w3c.dom.Element
import javax.xml.parsers.DocumentBuilderFactory
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PermGuideTest {
    /** 落盘的 guided.<项>；重启 = 同一个 Disk */
    private class Disk : PermGuide.Io {
        val marks = mutableSetOf<String>()
        override fun guided(item: String) = item in marks
        override fun markGuided(item: String) { marks += item }
    }

    private val all: (String) -> Boolean = { true }

    // 无限制模式（appMayChangeSystemGrants）仍保留首启一次申请缺的全部可弹框项
    @Test fun unrestrictedFirstOpenStillAsksEveryMissingDirectPermissionAtOnce() {
        val granted = setOf("notifications")
        val asks = PermGuide.directAsks(all, { it in granted }, Disk())
        assertEquals(listOf("sms", "sms_send", "contacts", "calendar", "call_log", "phone_call", "photos", "location", "microphone"), asks)
    }

    // 受限模式首启只要通知 + 后台运行（小米另加自启动），别的一项都不要（用户 2026-11-30）
    @Test fun restrictedFirstOpenOnlyAsksNotificationsAndBackground() {
        assertEquals(listOf("notifications"), PermGuide.firstRunDirect(all, { false }, Disk()))
        assertEquals(listOf(PermGuide.BATTERY, PermGuide.MIUI_AUTOSTART), PermGuide.firstRunSettings(all, { false }, Disk()))
        val notMiui: (String) -> Boolean = { it != PermGuide.MIUI_AUTOSTART }
        assertEquals(listOf(PermGuide.BATTERY), PermGuide.firstRunSettings(notMiui, { false }, Disk()))
        val firstRun = PermGuide.FIRST_RUN_DIRECT + PermGuide.FIRST_RUN_SETTINGS
        val later = PermGuide.DIRECT - "notifications" + PermGuide.SETTINGS - PermGuide.BATTERY +
            listOf("calendar_write", "location_always", "recordings", "health", PermGuide.MIUI_SMS, PermGuide.MIUI_NOTIF, PermGuide.MIUI_LOCKSCREEN)
        for (item in later) assertFalse("$item 不该在首启要", item in firstRun)
        assertFalse("受限模式首启不推无线调试配对", PermGuide.PHONE_SHELL in firstRun)
    }

    @Test fun restrictedFirstOpenSkipsWhatIsAlreadyOn() {
        assertEquals(emptyList<String>(), PermGuide.firstRunDirect(all, { it == "notifications" }, Disk()))
        assertEquals(listOf(PermGuide.MIUI_AUTOSTART), PermGuide.firstRunSettings(all, { it == PermGuide.BATTERY }, Disk()))
        // Android 12 及以下没有通知权限这一项
        assertEquals(emptyList<String>(), PermGuide.firstRunDirect({ it != "notifications" }, { false }, Disk()))
    }

    @Test fun restrictedFirstOpenAsksEachItemOnlyOnce() {
        val disk = Disk()
        (PermGuide.firstRunDirect(all, { false }, disk) + PermGuide.firstRunSettings(all, { false }, disk)).forEach(disk::markGuided) // 首启问过、用户都拒或跳过
        assertEquals(emptyList<String>(), PermGuide.firstRunDirect(all, { false }, disk))
        assertEquals(emptyList<String>(), PermGuide.firstRunSettings(all, { false }, disk))
    }

    @Test fun upgradedXiaomiUserIsNotAskedForAutostartAgain() {
        // 旧版引导里自启动并在「小米专有权限」一项里：走过那一项的老用户升级后不再单独问
        val disk = Disk()
        listOf("notifications", PermGuide.BATTERY, PermGuide.MIUI_POPUP).forEach(disk::markGuided)
        assertEquals(emptyList<String>(), PermGuide.firstRunSettings(all, { false }, disk))
    }

    /** 假的手机：记下弹了几次框、发了几条通知；[answer] 是用户对系统框的反应 */
    private class Phone(var foreground: Boolean = true, var canNotify: Boolean = true,
                        var answer: PermissionBroker.Outcome = PermissionBroker.Outcome.Refused) : PermGuide.Asker {
        var dialogs = 0
        var notifications = 0
        var open = false
        val grantedItems = mutableSetOf<String>()
        override fun foreground() = foreground
        override suspend fun dialog(onShown: () -> Unit): PermissionBroker.Outcome {
            if (answer != PermissionBroker.Outcome.NotShown) { dialogs++; onShown() }
            open = answer == PermissionBroker.Outcome.NoAnswer
            return answer
        }
        override fun dialogOpen() = open
        override fun canNotify() = canNotify
        override fun notifyUser() { notifications++ }
        override fun granted(item: String) = item in grantedItems
    }

    private fun use(item: String, disk: PermGuide.Io, phone: Phone) = runBlocking { PermGuide.askOnce(item, disk, phone) }

    // 用到时才问：第一次在前台弹框；用户没给，之后不管前台后台都只回 permission_denied，不再弹框、不发通知
    @Test fun onDemandAsksOncePerItemThenOnlyDenies() {
        val disk = Disk(); val phone = Phone()
        assertEquals(PermGuide.Reply.Denied, use("calendar", disk, phone)) // 第一次、在前台：弹系统框，用户点了不允许
        assertEquals(1, phone.dialogs)
        assertEquals(PermGuide.Reply.Denied, use("calendar", disk, phone))
        phone.foreground = false
        assertEquals(PermGuide.Reply.Denied, use("calendar", disk, phone))
        assertEquals(1, phone.dialogs); assertEquals(0, phone.notifications)
        phone.foreground = true
        assertEquals(PermGuide.Reply.Denied, use("contacts", disk, phone)) // 别的项各问各的
        assertEquals(2, phone.dialogs)
    }

    @Test fun onDemandProceedsWhenTheUserAllows() {
        val disk = Disk(); val phone = Phone(answer = PermissionBroker.Outcome.Granted)
        assertEquals(PermGuide.Reply.Proceed, use("calendar", disk, phone))
        assertEquals(1, phone.dialogs)
    }

    @Test fun onDemandBackgroundNotificationIsSentAtMostOnce() {
        val disk = Disk(); val phone = Phone(foreground = false)
        val replies = (1..5).map { use("photos", disk, phone) }
        assertEquals(listOf(PermGuide.Reply.NotificationSent) + List(4) { PermGuide.Reply.Denied }, replies)
        assertEquals(1, phone.notifications) // 用户划掉也不会再发
        // 发过通知后回到前台再用到也不弹框（通知已算那一次）
        phone.foreground = true
        assertEquals(PermGuide.Reply.Denied, use("photos", disk, phone))
        assertEquals(0, phone.dialogs)
    }

    @Test fun onDemandWithoutNotificationsDoesNotBurnTheOneAsk() {
        // 通知被关、发不出去：什么也没问到，不记「问过」，等下次在前台用到时还能弹一次框
        val disk = Disk(); val phone = Phone(foreground = false, canNotify = false)
        assertEquals(PermGuide.Reply.Denied, use("location", disk, phone))
        assertFalse(disk.guided("location")); assertEquals(0, phone.notifications)
        phone.foreground = true
        assertEquals(PermGuide.Reply.Denied, use("location", disk, phone))
        assertEquals(1, phone.dialogs); assertTrue(disk.guided("location"))
    }

    @Test fun onDemandFallsBackToNotificationWhenTheDialogCouldNotBeShown() {
        // 判完前台刚好退到后台 / 被应用锁挡住：框没弹出来，改发通知，仍只算一次
        val disk = Disk(); val phone = Phone(answer = PermissionBroker.Outcome.NotShown)
        assertEquals(PermGuide.Reply.NotificationSent, use("contacts", disk, phone))
        assertEquals(0, phone.dialogs); assertEquals(1, phone.notifications)
        assertEquals(PermGuide.Reply.Denied, use("contacts", disk, phone))
        assertEquals(1, phone.notifications)
        // 框没弹出来、通知也发不了：不记，下次再问
        val quiet = Phone(canNotify = false, answer = PermissionBroker.Outcome.NotShown)
        assertEquals(PermGuide.Reply.Denied, use("calendar", disk, quiet))
        assertFalse(disk.guided("calendar"))
    }

    @Test fun onDemandDialogLeftOpenIsNotAskedAgain() {
        // 框弹出来了、用户还没点命令就到点了（比如切到了别的 App）：说明框还开着；之后不再弹第二个框、也不补发通知
        val disk = Disk(); val phone = Phone(answer = PermissionBroker.Outcome.NoAnswer)
        assertEquals(PermGuide.Reply.AwaitingAnswer, use("calendar", disk, phone))
        assertTrue(disk.guided("calendar"))
        phone.foreground = false
        assertEquals(PermGuide.Reply.AwaitingAnswer, use("calendar", disk, phone))
        phone.open = false // 用户回来点了不允许
        assertEquals(PermGuide.Reply.Denied, use("calendar", disk, phone))
        assertEquals(1, phone.dialogs); assertEquals(0, phone.notifications)
    }

    @Test fun onDemandSharesTheGuidedRecordWithFirstRunAndUpgrades() {
        // 和首启共用 guided_v.<项>：老用户升级前在首启问过的项，用到时也不再问
        val disk = VersionDisk(10)
        disk.markGuided("location")
        disk.build = 11
        val phone = Phone()
        assertEquals(PermGuide.Reply.Denied, use("location", disk, phone))
        assertEquals(0, phone.dialogs); assertEquals(0, phone.notifications)
    }

    @Test fun onDemandDoesNotRepeatTheSameSystemDialogForASiblingItem() {
        // 读日历和改日历是同一个系统框：读日历被拒过，改日历不再弹；反过来也一样（短信、发短信同理）
        val disk = Disk(); val phone = Phone()
        assertEquals(PermGuide.Reply.Denied, use("calendar", disk, phone))
        assertEquals(PermGuide.Reply.Denied, use("calendar_write", disk, phone))
        assertEquals(PermGuide.Reply.Denied, use("sms_send", disk, phone))
        assertEquals(PermGuide.Reply.Denied, use("sms", disk, phone))
        assertEquals(2, phone.dialogs)
        // 读日历给了：改日历照常申请（同组，系统直接给，不弹框）
        val allowed = Phone(answer = PermissionBroker.Outcome.Granted)
        val disk2 = Disk().also { it.markGuided("calendar") }
        allowed.grantedItems += "calendar"
        assertEquals(PermGuide.Reply.Proceed, use("calendar_write", disk2, allowed))
    }

    @Test fun directAsksOnlyOnceEvenIfDenied() {
        val disk = Disk()
        PermGuide.directAsks(all, { false }, disk).forEach(disk::markGuided) // 首次打开：全部申请，用户全拒
        assertEquals(emptyList<String>(), PermGuide.directAsks(all, { false }, disk)) // 重启 / 再打开：不再弹
    }

    @Test fun notApplicableItemsAreSkipped() {
        // API 32 没有通知权限；不是小米不列通知类短信、锁屏/悬浮通知、后台弹出界面；某项不适用就不列
        val applicable: (String) -> Boolean = { it != "notifications" && it != PermGuide.A11Y && it != PermGuide.APP_PERMS && it != PermGuide.MIUI_NOTIF && it != PermGuide.MIUI_POPUP && it != PermGuide.PHONE_SHELL }
        assertFalse("notifications" in PermGuide.directAsks(applicable, { false }, Disk()))
        assertEquals(listOf(PermGuide.NOTIF_ACCESS, PermGuide.USAGE, PermGuide.BATTERY), PermGuide.settingsTodo(applicable, { false }, Disk()))
    }

    @Test fun guidePageWalksEachSettingOnceAndSkipsGranted() {
        val todo = PermGuide.settingsTodo(all, { false }, Disk())
        assertEquals(PermGuide.SETTINGS, todo)
        val on = mutableSetOf<String>()
        val visited = mutableSetOf<String>()
        // 批量申请时系统没弹框的那几项：先去应用权限页；回来时还是没开
        assertEquals(PermGuide.APP_PERMS, PermGuide.nextStep(todo, visited) { it in on }); visited += PermGuide.APP_PERMS
        // 通知使用权；回来时用户打开了
        assertEquals(PermGuide.NOTIF_ACCESS, PermGuide.nextStep(todo, visited) { it in on }); visited += PermGuide.NOTIF_ACCESS; on += PermGuide.NOTIF_ACCESS
        // 小米的锁屏 / 悬浮通知不在引导里（Familiar 和 shell 都开不了、也读不到，只在 设置 › 权限 列一行）
        assertFalse(PermGuide.MIUI_NOTIF in todo)
        // 自动下一项：使用情况访问；回来时没开（跳过）
        assertEquals(PermGuide.USAGE, PermGuide.nextStep(todo, visited) { it in on }); visited += PermGuide.USAGE
        // 电池优化在别处已经开了：直接跳过它
        on += PermGuide.BATTERY
        // 无线调试配对排在无障碍前面（配对后无障碍由 Familiar 自己打开）
        assertEquals(PermGuide.PHONE_SHELL, PermGuide.nextStep(todo, visited) { it in on }); visited += PermGuide.PHONE_SHELL
        assertEquals(PermGuide.A11Y, PermGuide.nextStep(todo, visited) { it in on }); visited += PermGuide.A11Y
        // 小米：最后一项「小米专有权限」（通知类短信、后台弹出界面、锁屏显示同一页）+ 自启动
        assertEquals(PermGuide.MIUI_POPUP, PermGuide.nextStep(todo, visited) { it in on }); visited += PermGuide.MIUI_POPUP
        assertNull(PermGuide.nextStep(todo, visited) { it in on }) // 走完了，没开的那项也不再跳第二次
    }

    @Test fun upgradeOnlyShowsItemsNeverGuided() {
        val disk = Disk()
        PermGuide.SETTINGS.filter { it != PermGuide.A11Y }.forEach(disk::markGuided) // 上一版走完引导页时还没有无障碍这一项
        assertEquals(listOf(PermGuide.A11Y), PermGuide.settingsTodo(all, { false }, disk)) // 升级到带 Familiar 无障碍服务的版本后打开：只补这一项
        disk.markGuided(PermGuide.A11Y)
        assertEquals(emptyList<String>(), PermGuide.settingsTodo(all, { false }, disk))
    }

    @Test fun accessibilityIsFamiliarOwnService() {
        assertEquals("dev.yoli.pam/dev.yoli.pam.accessibility.PamAccessibilityService", PermGuide.a11yComponent("dev.yoli.pam"))
        val withMika = "com.wangzan101.mika/com.wangzan101.mika.a11y.MikaAccessibilityService"
        assertFalse(PermGuide.a11yOn(withMika, "dev.yoli.pam")) // 只开了独立 Mika App 的不算
        assertFalse(PermGuide.a11yOn(null, "dev.yoli.pam"))
        assertTrue(PermGuide.a11yOn("$withMika:dev.yoli.pam/dev.yoli.pam.accessibility.PamAccessibilityService", "dev.yoli.pam"))
        assertTrue(PermGuide.a11yOn("dev.yoli.pam.global/.accessibility.PamAccessibilityService", "dev.yoli.pam.global"))
        assertFalse(PermGuide.a11yOn("dev.yoli.pam.global/dev.yoli.pam.accessibility.PamAccessibilityService", "dev.yoli.pam"))
        assertTrue(PermGuide.A11Y in PermGuide.SETTINGS)
    }

    @Test fun upgradeAddsMiuiNotifSmsOnceOnXiaomi() {
        val disk = Disk()
        listOf(PermGuide.APP_PERMS, PermGuide.NOTIF_ACCESS, PermGuide.USAGE, PermGuide.BATTERY, PermGuide.A11Y, PermGuide.PHONE_SHELL).forEach(disk::markGuided) // 0.3.9.1 走完的引导页
        assertEquals(listOf(PermGuide.MIUI_POPUP), PermGuide.settingsTodo(all, { false }, disk)) // 小米手机只补「小米专有权限」这一步（通知类短信并在里面）
        assertFalse(PermGuide.MIUI_SMS in PermGuide.SETTINGS)
        disk.markGuided(PermGuide.MIUI_POPUP) // 跳过去一次（不管开没开）
        assertEquals(emptyList<String>(), PermGuide.settingsTodo(all, { false }, disk))
    }

    @Test fun restrictedLockFollowsOpModeAndFallsBackToInstallSource() {
        val sideload = PackageInstaller.PACKAGE_SOURCE_DOWNLOADED_FILE
        assertFalse(PermGuide.restrictedLocked(32, android.app.AppOpsManager.MODE_IGNORED, sideload))
        assertTrue(PermGuide.restrictedLocked(33, android.app.AppOpsManager.MODE_IGNORED, null))
        assertTrue(PermGuide.restrictedLocked(34, android.app.AppOpsManager.MODE_ERRORED, PackageInstaller.PACKAGE_SOURCE_STORE))
        assertFalse(PermGuide.restrictedLocked(34, android.app.AppOpsManager.MODE_ALLOWED, sideload)) // 用户解锁后：不再受限
        assertTrue(PermGuide.restrictedLocked(34, null, sideload))
        assertFalse(PermGuide.restrictedLocked(34, null, PackageInstaller.PACKAGE_SOURCE_STORE))
    }

    @Test fun restrictedSettingsOnlyForSideloadedOnAndroid13Plus() {
        assertFalse(PermGuide.restricted(32, PackageInstaller.PACKAGE_SOURCE_DOWNLOADED_FILE))
        assertTrue(PermGuide.restricted(33, PackageInstaller.PACKAGE_SOURCE_DOWNLOADED_FILE))
        assertTrue(PermGuide.restricted(35, PackageInstaller.PACKAGE_SOURCE_LOCAL_FILE))
        assertTrue(PermGuide.restricted(34, null)) // 读不到来源：多给说明
        assertFalse(PermGuide.restricted(34, PackageInstaller.PACKAGE_SOURCE_STORE))
    }

    @Test fun miuiPopupIsGuidedOnceAfterUpgrade() {
        val disk = Disk()
        PermGuide.SETTINGS.filter { it != PermGuide.MIUI_POPUP }.forEach(disk::markGuided) // 0.3.9.2 走完了引导页，那时还没有小米这一项
        val miui: (String) -> Boolean = { true }
        assertEquals(listOf(PermGuide.MIUI_POPUP), PermGuide.settingsTodo(miui, { false }, disk)) // 小米手机升级后打开：只补这一项
        disk.markGuided(PermGuide.MIUI_POPUP) // 跳过去一次（没开也算）
        assertEquals(emptyList<String>(), PermGuide.settingsTodo(miui, { false }, disk)) // 之后不再打扰
        // 别的手机上永远不列
        assertEquals(emptyList<String>(), PermGuide.settingsTodo({ it != PermGuide.MIUI_POPUP }, { false }, Disk().also { d ->
            PermGuide.SETTINGS.filter { it != PermGuide.MIUI_POPUP }.forEach(d::markGuided) }))
    }

    /** 真实落盘的样子：guided.<项> = 记下时的 versionCode；build 是现在装的版本 */
    private class VersionDisk(var build: Long) : PermGuide.Io {
        val raw = mutableMapOf<String, Any>()
        override fun guided(item: String) = PermGuide.guidedNow(item, raw[item], build)
        override fun markGuided(item: String) { raw[item] = build }
    }

    @Test fun upgradeDoesNotReaskRuntimePermissionsAlreadyGuided() {
        // 用户 2026-11-11：引导过的项升级后不再弹（推翻 bugs-0.3.9.2 P1 的「升级后再问一轮还缺的」）。缺的只在 设置 › 权限 被动显示
        val disk = VersionDisk(451568)
        val granted = mutableSetOf("notifications", "location")
        PermGuide.directAsks(all, { it in granted }, disk).forEach(disk::markGuided) // 首启全部申请，部分被拒
        assertEquals(emptyList<String>(), PermGuide.directAsks(all, { it in granted }, disk)) // 同一版重启：不再弹
        disk.build = 451700 // 升级：仍然不再弹已经引导过的（哪怕还没授权）
        assertEquals(emptyList<String>(), PermGuide.directAsks(all, { it in granted }, disk))
    }

    @Test fun upgradeStillAsksBrandNewPermissionOnce() {
        // 只有「从没引导过的新项」升级后会补一次（比如某版新增一条运行时权限）
        val disk = VersionDisk(10)
        PermGuide.DIRECT.filter { it != "microphone" }.forEach(disk::markGuided) // 上一版引导时还没有麦克风这一项
        disk.build = 11
        assertEquals(listOf("microphone"), PermGuide.directAsks(all, { false }, disk))
        disk.markGuided("microphone")
        assertEquals(emptyList<String>(), PermGuide.directAsks(all, { false }, disk)) // 补过一次就不再问
    }

    @Test fun upgradeDoesNotReopenGuidePageForSettingsAlreadyGuided() {
        val disk = VersionDisk(10)
        PermGuide.settingsTodo(all, { false }, disk).forEach(disk::markGuided) // 首启全跳过
        assertEquals(emptyList<String>(), PermGuide.settingsTodo(all, { false }, disk))
        disk.build = 11 // 升级后仍不再弹引导页（缺的在权限页被动显示）
        assertEquals(emptyList<String>(), PermGuide.settingsTodo(all, { false }, disk))
    }

    @Test fun anyGuidedRecordCountsAsGuidedAcrossVersions() {
        // 旧版（0.3.9.2 前）存的 Boolean true，和这版的 versionCode，升级后都算「引导过」，不再重复要
        assertTrue(PermGuide.guidedNow("sms", true, 451700)) // 旧 Boolean 记录也算
        assertTrue(PermGuide.guidedNow(PermGuide.A11Y, true, 451700))
        assertTrue(PermGuide.guidedNow(PermGuide.MIUI_NOTIF, true, 451700))
        assertTrue(PermGuide.guidedNow("sms", 451568L, 451700)) // 换了版本号也仍算引导过
        assertTrue(PermGuide.guidedNow("sms", 451700L, 451700))
        assertFalse(PermGuide.guidedNow("sms", null, 1)) // 从没引导过的：首启照常要一次
        assertFalse(PermGuide.guidedNow("sms", false, 1))
    }

    @Test fun autoDeniedOnlyWhenSystemShowedNoDialog() {
        val asks = listOf("sms", "contacts", "calendar")
        // 一下子就回来、一项没给：系统不再弹框（之前被拒两次）
        assertEquals(asks, PermGuide.autoDenied(asks, { false }, 120))
        // 用户看了框再点拒绝：不算
        assertEquals(emptyList<String>(), PermGuide.autoDenied(asks, { false }, 4_000))
        // 回来得快但给了一项（单项、系统记住了「仅本次」之类）：不算
        assertEquals(emptyList<String>(), PermGuide.autoDenied(asks, { it == "sms" }, 120))
        assertEquals(emptyList<String>(), PermGuide.autoDenied(emptyList(), { false }, 0))
    }

    @Test fun miuiExtrasNeedPopupAndLockscreenAndNotDeniedSms() {
        assertTrue(PermGuide.miuiExtrasOn(popup = true, lockscreen = true, notifSms = true))
        assertTrue(PermGuide.miuiExtrasOn(popup = true, lockscreen = true, notifSms = null)) // 通知类短信读不到：不卡住
        assertFalse(PermGuide.miuiExtrasOn(popup = true, lockscreen = true, notifSms = false)) // bugs-0.3.9.2 P2：10018 = ignore
        assertFalse(PermGuide.miuiExtrasOn(popup = true, lockscreen = false, notifSms = true)) // 10020 = ignore
        assertFalse(PermGuide.miuiExtrasOn(popup = false, lockscreen = true, notifSms = true)) // 10021 = ignore
        assertFalse(PermGuide.miuiExtrasOn(popup = null, lockscreen = null, notifSms = null))
    }

    // 首次打开主路径只有一步「开启无线调试并配对」；不愿配对、系统太旧、助手已在、什么都不缺时走逐项引导
    @Test fun oneStepIsTheMainPathOnlyWhenPairingCanHelp() {
        assertTrue(PermGuide.oneStep(supported = true, shellRunning = false, declinedPairing = false, missingAny = true))
        assertFalse(PermGuide.oneStep(supported = false, shellRunning = false, declinedPairing = false, missingAny = true)) // Android 11 及以下没有无线调试配对
        assertFalse(PermGuide.oneStep(supported = true, shellRunning = true, declinedPairing = false, missingAny = true)) // 助手已在：它开不了的才列出来
        assertFalse(PermGuide.oneStep(supported = true, shellRunning = false, declinedPairing = true, missingAny = true)) // 点过「逐项手动开」不再问
        assertFalse(PermGuide.oneStep(supported = true, shellRunning = false, declinedPairing = false, missingAny = false))
    }

    @Test fun miuiSecurityBlockGetsOneRetryThenManual() {
        assertEquals(PermGuide.AfterGrant.RetryMiuiSecurity, PermGuide.afterGrant(blockedByMiuiSecurity = true, alreadyRetried = false))
        assertEquals(PermGuide.AfterGrant.Manual, PermGuide.afterGrant(blockedByMiuiSecurity = true, alreadyRetried = true))
        assertEquals(PermGuide.AfterGrant.Manual, PermGuide.afterGrant(blockedByMiuiSecurity = false, alreadyRetried = false))
    }

    @Test fun pairChecklistTicksByItselfAsEachSwitchTurnsOn() {
        fun marks(dev: Boolean, wifi: Boolean = true, wireless: Boolean = false, paired: Boolean = false, running: Boolean = false, manual: Set<PermGuide.PairStep> = emptySet()) =
            PermGuide.pairMarks(dev, wifi, wireless, paired, running, manual)
        val d = PermGuide.PairStep.Dev; val f = PermGuide.PairStep.Wifi; val w = PermGuide.PairStep.Wireless; val p = PermGuide.PairStep.Pair
        val done = PermGuide.Mark.Done; val cur = PermGuide.Mark.Current; val todo = PermGuide.Mark.Todo
        assertEquals(mapOf(d to cur, f to done, w to todo, p to todo), marks(dev = false)) // 全新手机：先点 7 次版本号
        assertEquals(mapOf(d to done, f to done, w to cur, p to todo), marks(dev = true)) // 版本号点完，下一步自动亮起
        assertEquals(mapOf(d to done, f to cur, w to todo, p to todo), marks(dev = true, wifi = false)) // 没连 Wi-Fi：卡在第二步
        assertEquals(mapOf(d to done, f to done, w to done, p to cur), marks(dev = true, wireless = true)) // 无线调试开了：轮到配对
        assertEquals(mapOf(d to cur, f to done, w to todo, p to todo), marks(dev = false, wireless = true)) // 开发者选项关了，无线调试的值作废
        assertTrue(marks(dev = true, wireless = true, paired = true).values.all { it == done }) // 配上了：全部打勾
        assertTrue(marks(dev = false, wifi = false, running = true).values.all { it == done }) // 助手已经在跑（电脑起的）：全部打勾
    }

    @Test fun iHaveTurnedItOnLetsTheUserOverrideAnUnreadableSwitch() {
        val w = PermGuide.PairStep.Wireless; val p = PermGuide.PairStep.Pair
        // 系统读不准无线调试（读到 false）：点了「我已经打开了」就算做完，下一步亮起
        val m = PermGuide.pairMarks(devOptions = true, wifi = true, wirelessDebugging = false, paired = false, running = false, manualDone = setOf(w))
        assertEquals(PermGuide.Mark.Done, m.getValue(w)); assertEquals(PermGuide.Mark.Current, m.getValue(p))
        // 点回去「重做」：从集合里拿掉，又回到当前步
        val again = PermGuide.pairMarks(true, true, false, false, false, emptySet())
        assertEquals(PermGuide.Mark.Current, again.getValue(w))
        // 配对这一步不能手动标完（配上了自然打勾）
        assertEquals(PermGuide.Mark.Current, PermGuide.pairMarks(true, true, true, false, false, setOf(p)).getValue(p))
    }

    @Test fun pairLinesPairAndCodeTickTogetherAndFinishedStepsAreOnlyKeptIfTheyWereOpenAtStart() {
        val m = PermGuide.pairMarks(devOptions = true, wifi = true, wirelessDebugging = true, paired = false, running = false)
        assertEquals(listOf(PermGuide.PairLine.Wireless, PermGuide.PairLine.Pair, PermGuide.PairLine.Code), PermGuide.pairLines(devShown = false, wifiShown = false, marks = m).map { it.first })
        val all = PermGuide.pairLines(devShown = true, wifiShown = true, marks = m)
        assertEquals(listOf(PermGuide.PairLine.Dev, PermGuide.PairLine.Wifi, PermGuide.PairLine.Wireless, PermGuide.PairLine.Pair, PermGuide.PairLine.Code), all.map { it.first })
        assertEquals(PermGuide.Mark.Done, all.first().second) // 刚才才做完的留着，打上勾
        assertEquals(all[3].second, all[4].second)
    }

    @Test fun stuckAtPointsToTheLikelyStep() {
        assertEquals(PermGuide.PairStep.Wifi, PermGuide.stuckAt(wirelessOff = true, failed = false, wifi = false))
        assertEquals(PermGuide.PairStep.Wireless, PermGuide.stuckAt(wirelessOff = true, failed = false, wifi = true))
        assertEquals(PermGuide.PairStep.Pair, PermGuide.stuckAt(wirelessOff = false, failed = true, wifi = true))
        assertNull(PermGuide.stuckAt(wirelessOff = false, failed = false, wifi = true)) // 连接中等：不下结论
    }

    @Test fun a11yRowIsOptionalAndNeverTheCurrentStep() {
        assertEquals(PermGuide.Mark.Todo, PermGuide.a11yMark(false))
        assertEquals(PermGuide.Mark.Done, PermGuide.a11yMark(true))
    }

    @Test fun noVendorSpecificItemsInTheGuideList() {
        assertTrue(PermGuide.SETTINGS.none { it.startsWith("vendor_") })
        assertEquals(PermGuide.SETTINGS.distinct(), PermGuide.SETTINGS)
    }

    @Test fun guideCopyNeverSendsTheUserToDeveloperMode() {
        for (path in listOf("src/main/res/values/strings_perm_guide.xml", "src/global/res/values/strings_perm_guide.xml")) {
            val file = File(path).takeIf { it.isFile } ?: File("app/$path")
            val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(file).getElementsByTagName("string")
            val mine = (0 until nodes.length).map { nodes.item(it) as Element }.filter { node ->
                val name = node.getAttribute("name")
                listOf("pg1_", "pair_notify_", "nps_shell_need_", "pg_why_phone_shell").any(name::startsWith)
            }
            assertTrue("$path 引导文案没读到", mine.isNotEmpty())
            for (node in mine) for (bad in listOf("开发者模式", "开发者选项", "Developer options", "developer mode", "Developer mode", "a developer"))
                assertFalse("${node.getAttribute("name")} 里不该引导开发者模式：$bad", node.textContent.contains(bad))
        }
    }
}

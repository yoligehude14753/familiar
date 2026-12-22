// 高敏手机模块（PhoneModules）：命令 / 权限项 / 上报源 → 模块的映射对得上真实注册的命令和数据源；开关怎么算（表未知按关、旧 Core 跟无限制模式走）；关着的模块命令不上报。
// 跑：cd android && ./gradlew testCnDebugUnitTest --tests dev.yoli.pam.node.PhoneModulesTest
package dev.yoli.pam.node

import dev.yoli.pam.net.ClientConfig
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.ModuleStore
import dev.yoli.pam.ui.Modules
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class PhoneModulesTest {
    @Before fun resetStore() { ModuleStore.resetForTest(null); ClientConfig.resetForTest(null) }
    @After fun cleanStore() { ModuleStore.resetForTest(null); ClientConfig.resetForTest(null) }

    private fun tableOf(vararg enabledById: Pair<String, Boolean>): JsonObject =
        JsonObject(enabledById.associate { (moduleId, enabled) -> moduleId to jsonOf("enabled" to enabled) })

    private fun installTable(vararg enabledById: Pair<String, Boolean>) = ModuleStore.replace(tableOf(*enabledById))

    private fun setUnrestricted(on: Boolean) =
        ClientConfig.onSnapshot(buildJsonObject { put("values", buildJsonObject { put("edition", buildJsonObject { put("unrestricted", on) }) }) })

    private val registeredCommandNames: Set<String> by lazy {
        NodeExecutor.commandModules().flatMap { module -> module.specs.map { it.name } }.toSet()
    }

    @Test fun moduleIdsAreTheOnesCoreImplements() {
        assertEquals(
            listOf("phone_sms", "phone_calls", "phone_calendar_write", "phone_geofence",
                "phone_notifications", "phone_usage", "phone_health", "phone_control"),
            PhoneModules.ALL,
        )
    }

    @Test fun everyManagedCommandIsARealRegisteredCommand() {
        val unknown = PhoneModules.managedCommands - registeredCommandNames
        assertTrue("命令表里有手机并没注册的命令名：$unknown", unknown.isEmpty())
    }

    /** 碰短信、通话、改日程、地理围栏、别的 App 通知、使用情况、已装 App、健康、操作手机的命令一条都不能漏。
     *  新加一条注册命令时这里会提醒：要么归进某个模块，要么写进 UNMANAGED 并说明为什么不算高敏 */
    @Test fun everyRegisteredCommandIsClassified() {
        val unclassified = registeredCommandNames.filter { PhoneModules.moduleOfCommand(it) == null && it !in UNMANAGED && !it.startsWith("ui.navigate.") }
        assertTrue("没归类的命令（归进模块，或加进 UNMANAGED）：$unclassified", unclassified.isEmpty())
    }

    @Test fun commandMapping() {
        assertEquals(PhoneModules.SMS, PhoneModules.moduleOfCommand("message.search"))
        assertEquals(PhoneModules.SMS, PhoneModules.moduleOfCommand("message.attachment.get"))
        assertEquals(PhoneModules.SMS, PhoneModules.moduleOfCommand("message.draft"))
        assertEquals(PhoneModules.SMS, PhoneModules.moduleOfCommand("message.send"))
        assertEquals(PhoneModules.CALLS, PhoneModules.moduleOfCommand("call_log.search"))
        assertEquals(PhoneModules.CALLS, PhoneModules.moduleOfCommand("phone.dial"))
        listOf("calendar.events.create", "calendar.events.update", "calendar.events.delete", "calendar.reminders.set", "calendar.reminders.remove").forEach {
            assertEquals(it, PhoneModules.CALENDAR_WRITE, PhoneModules.moduleOfCommand(it))
        }
        listOf("geofence.set", "geofence.remove", "geofence.list").forEach { assertEquals(it, PhoneModules.GEOFENCE, PhoneModules.moduleOfCommand(it)) }
        assertEquals(PhoneModules.NOTIFICATIONS, PhoneModules.moduleOfCommand("notifications.get"))
        assertEquals(PhoneModules.NOTIFICATIONS, PhoneModules.moduleOfCommand("notifications.action"))
        assertEquals(PhoneModules.USAGE, PhoneModules.moduleOfCommand("usage.summary"))
        assertEquals(PhoneModules.USAGE, PhoneModules.moduleOfCommand("apps.list"))
        assertEquals(PhoneModules.HEALTH, PhoneModules.moduleOfCommand("health.read"))
        assertEquals(PhoneModules.CONTROL, PhoneModules.moduleOfCommand("phone.task"))
        assertEquals(PhoneModules.CONTROL, PhoneModules.moduleOfCommand("phone.observe"))
        // 已在跑的手机任务的查 / 停 / 让路 / 接着做 / 接回都不受管（Core REGISTRY phone_control 同款）
        listOf("phone.task.status", "phone.task.cancel", "phone.task.pause", "phone.task.resume", "phone.task.attach").forEach {
            assertNull(it, PhoneModules.moduleOfCommand(it))
        }
        // 读日程、通讯录、当前位置、照片不受管
        listOf("calendar.search", "calendar.range", "calendar.reminders.list", "contacts.search", "contacts.summary", "location.get", "photos.search").forEach {
            assertNull(it, PhoneModules.moduleOfCommand(it))
        }
    }

    @Test fun permissionItemAndSourceMapping() {
        assertEquals(PhoneModules.SMS, PhoneModules.moduleOfPermissionItem("sms"))
        assertEquals(PhoneModules.SMS, PhoneModules.moduleOfPermissionItem("sms_send"))
        assertEquals(PhoneModules.SMS, PhoneModules.moduleOfPermissionItem(PermGuide.MIUI_SMS))
        assertEquals(PhoneModules.CALLS, PhoneModules.moduleOfPermissionItem("call_log"))
        assertEquals(PhoneModules.CALLS, PhoneModules.moduleOfPermissionItem("phone_call"))
        assertEquals(PhoneModules.CALENDAR_WRITE, PhoneModules.moduleOfPermissionItem("calendar_write"))
        assertEquals(PhoneModules.GEOFENCE, PhoneModules.moduleOfPermissionItem("location_always"))
        assertEquals(PhoneModules.NOTIFICATIONS, PhoneModules.moduleOfPermissionItem(PermGuide.NOTIF_ACCESS))
        assertEquals(PhoneModules.USAGE, PhoneModules.moduleOfPermissionItem(PermGuide.USAGE))
        assertEquals(PhoneModules.HEALTH, PhoneModules.moduleOfPermissionItem("health"))
        assertEquals(PhoneModules.CONTROL, PhoneModules.moduleOfPermissionItem(PermGuide.A11Y))
        assertEquals(PhoneModules.CONTROL, PhoneModules.moduleOfPermissionItem(PermGuide.PHONE_SHELL))
        // 首启要的两项、日常用到才问的几项不受管
        listOf("notifications", "background", "calendar", "contacts", "photos", "location", "microphone", "recordings").forEach {
            assertNull(it, PhoneModules.moduleOfPermissionItem(it))
        }

        assertEquals(PhoneModules.SMS, PhoneModules.moduleOfSource("sms"))
        assertEquals(PhoneModules.CALLS, PhoneModules.moduleOfSource("call_log"))
        assertEquals(PhoneModules.GEOFENCE, PhoneModules.moduleOfSource("geofences"))
        assertEquals(PhoneModules.NOTIFICATIONS, PhoneModules.moduleOfSource("notifications"))
        assertEquals(PhoneModules.HEALTH, PhoneModules.moduleOfSource("health"))
        assertEquals(PhoneModules.CONTROL, PhoneModules.moduleOfSource("screen"))
        assertEquals(PhoneModules.CONTROL, PhoneModules.moduleOfSource("app_watch"))
        assertNull(PhoneModules.moduleOfSource("contacts"))
        assertNull(PhoneModules.moduleOfSource("battery"))
    }

    @Test fun everyManagedSourceIsARealDataSource() {
        val realSourceIds = DataSources.Source.entries.map { it.id }.toSet()
        val unknown = PhoneModules.managedSources - realSourceIds
        assertTrue("上报源表里有不存在的源：$unknown", unknown.isEmpty())
    }

    /** 权限项名要和权限页的系统授权行（SysPerms 的 key）、PermGuide 常量一致：拼错一个，那一项就永远不会被藏起来 */
    @Test fun everyManagedPermissionItemIsAKnownItem() {
        val known = setOf("sms", "sms_send", "call_log", "phone_call", "calendar_write", "location_always", "health",
            PermGuide.MIUI_SMS, PermGuide.NOTIF_ACCESS, PermGuide.USAGE, PermGuide.A11Y, PermGuide.PHONE_SHELL)
        assertEquals(known, PhoneModules.managedPermissionItems)
        assertEquals(listOf("notifications_access", "usage_access", "accessibility", "phone_shell", "miui_notif_sms"),
            listOf(PermGuide.NOTIF_ACCESS, PermGuide.USAGE, PermGuide.A11Y, PermGuide.PHONE_SHELL, PermGuide.MIUI_SMS))
    }

    @Test fun askItemsCoverEveryManagedItemAndGeofenceAsksForegroundLocationFirst() {
        assertEquals(listOf("location", "location_always"), PhoneModules.askItems(PhoneModules.GEOFENCE))
        assertEquals(listOf(PermGuide.PHONE_SHELL, PermGuide.A11Y), PhoneModules.askItems(PhoneModules.CONTROL))
        val asked = PhoneModules.ALL.flatMap(PhoneModules::askItems).toSet()
        assertTrue(asked.containsAll(PhoneModules.managedPermissionItems))
    }

    @Test fun unknownTableTreatsHighRiskAsOffEvenInUnrestrictedMode() {
        setUnrestricted(true)
        assertFalse(ModuleStore.state.value.known)
        assertFalse(PhoneModules.commandAllowed("message.search"))
        assertFalse(PhoneModules.permissionItemAllowed("sms"))
        assertFalse(PhoneModules.sourceAllowed("health"))
        assertTrue(PhoneModules.commandAllowed("contacts.search"))
        assertTrue(PhoneModules.permissionItemAllowed("contacts"))
        assertTrue(PhoneModules.sourceAllowed("battery"))
    }

    @Test fun knownTableFollowsCoreSwitches() {
        setUnrestricted(true)
        installTable(PhoneModules.SMS to true, PhoneModules.HEALTH to false, PhoneModules.CONTROL to false)
        assertTrue(PhoneModules.commandAllowed("message.send"))
        assertTrue(PhoneModules.permissionItemAllowed("sms_send"))
        // 表里写明关着的，无限制模式开着也照表关
        assertFalse(PhoneModules.commandAllowed("health.read"))
        assertFalse(PhoneModules.sourceAllowed("health"))
        assertFalse(PhoneModules.permissionItemAllowed(PermGuide.A11Y))
    }

    /** 旧 Core：模块表已知但没有这八个 id。受限模式按关，无限制模式照旧全开（旧 Core 上没处打开它们，不能让无限制用户的能力无声消失） */
    @Test fun oldCoreWithoutTheseIdsFollowsUnrestrictedMode() {
        installTable("feed" to true)
        assertFalse(PhoneModules.commandAllowed("usage.summary"))
        assertFalse(PhoneModules.permissionItemAllowed("sms"))
        setUnrestricted(true)
        assertTrue(PhoneModules.commandAllowed("usage.summary"))
        assertTrue(PhoneModules.permissionItemAllowed("sms"))
        assertTrue(PhoneModules.sourceAllowed("screen"))
    }

    @Test fun snapshotChangesOnlyWhenAPhoneModuleFlips() {
        val off = PhoneModules.Switches(Modules.parse(tableOf(PhoneModules.SMS to false, "feed" to true))!!, unrestricted = false)
        val feedFlipped = PhoneModules.Switches(Modules.parse(tableOf(PhoneModules.SMS to false, "feed" to false))!!, unrestricted = false)
        val smsOn = PhoneModules.Switches(Modules.parse(tableOf(PhoneModules.SMS to true, "feed" to false))!!, unrestricted = false)
        assertEquals("别的模块变了不重报命令", off.snapshot(), feedFlipped.snapshot())
        assertTrue(off.snapshot() != smsOn.snapshot())
        assertEquals(true, smsOn.snapshot()[PhoneModules.SMS])
    }

    private val sampleSpecs = listOf(
        CommandSpec("contacts.search", "d"),
        CommandSpec("message.search", "d"),
        CommandSpec("message.send", "d", defaultAssistantOnly = true),
        CommandSpec("health.read", "d"),
        CommandSpec("phone.task", "d"),
        CommandSpec("phone.task.cancel", "d"),
    )

    @Test fun offModuleCommandsAreNotReported() {
        val onlySmsOn: (String) -> Boolean = { it == PhoneModules.SMS }
        val names = PhoneModules.reportableSpecs(sampleSpecs, defaultAssistant = true, moduleOn = onlySmsOn).map { it.name }
        assertEquals(listOf("contacts.search", "message.search", "message.send", "phone.task.cancel"), names)
    }

    @Test fun defaultAssistantFilterStillApplies() {
        val allOn: (String) -> Boolean = { true }
        val names = PhoneModules.reportableSpecs(sampleSpecs, defaultAssistant = false, moduleOn = allOn).map { it.name }
        assertFalse("message.send" in names)
        assertTrue("health.read" in names && "phone.task" in names)
    }

    @Test fun unknownTableReportsNoHighRiskCommands() {
        val names = PhoneModules.reportableSpecs(sampleSpecs, defaultAssistant = true).map { it.name }
        assertEquals(listOf("contacts.search", "phone.task.cancel"), names)
    }

    companion object {
        /** 不归任何高敏模块的注册命令：首启 / 日常用到才问的数据（日程读、通讯录、照片、前台定位）、闹钟提醒、设备状态、
         *  Familiar 自己的本机浏览器、数据源自愈、在跑手机任务的查停；通讯录写在 Core 侧归 accounts 模块（Android 不另管）。ui.navigate.* 另判 */
        val UNMANAGED = setOf(
            "battery.get", "network.state", "clipboard.get", "clipboard.set", "notify",
            "contacts.search", "contacts.create", "contacts.update", "contacts.delete", "contacts.summary",
            "calendar.search", "calendar.reminders.list", "calendar.range",
            "photos.search", "photos.upload", "photos.upload_status", "photos.upload_cancel", "photos.save", "photos.save_status", "photos.meta_summary",
            // 录音取回（D14）：和 photos.* 同一类「按需读本机媒体原件」——受系统 READ_MEDIA_AUDIO 与 Core 数据源开关约束，不算 8 个高敏模块
            "media.list", "media.fetch",
            "location.get",
            "alarm.set", "alarm.update", "alarm.dismiss", "alarm.list", "alarm.dismiss_all",
            "reminder.set", "reminder.update", "reminder.dismiss", "reminder.snooze", "reminder.list", "reminder.dismiss_all",
            "browser.open", "browser.status", "browser.close", "browser.act",
            "datasource.heal",
            "phone.task.status", "phone.task.cancel", "phone.task.pause", "phone.task.resume", "phone.task.attach",
        )
    }
}

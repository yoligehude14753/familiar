// 呈现规则（ui/ModuleOffNotice.kt）：被功能开关关着的手机能力，权限项 / 上报源在权限页、首次引导、一键开齐清单里不列，
// 但汇总入口要把「哪几个功能被关着」数对——多算会让用户跑去打开一个其实开着的功能，少算就是这次的 w18 缺陷（静默少几项）。
// 门控本身仍然只问 PhoneModules；这里只验证「被挡掉的是哪几个模块」这一步。
// 跑：cd android && ./gradlew testCnDebugUnitTest --tests dev.yoli.pam.ui.ModuleOffNoticeTest
package dev.yoli.pam.ui

import dev.yoli.pam.net.ClientConfig
import dev.yoli.pam.node.PhoneModules
import dev.yoli.pam.proto.jsonOf
import kotlinx.serialization.json.JsonObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class ModuleOffNoticeTest {
    @Before fun resetStore() { ModuleStore.resetForTest(null); ClientConfig.resetForTest(null) }
    @After fun cleanStore() { ModuleStore.resetForTest(null); ClientConfig.resetForTest(null) }

    private fun install(vararg enabledById: Pair<String, Boolean>) =
        ModuleStore.replace(JsonObject(enabledById.associate { (id, on) -> id to jsonOf("enabled" to on) }))

    private fun sw() = PhoneModules.switches()

    /** 表还不知道（没连过 Core、没缓存）按关：汇总要把受管的模块都算进去，一项都不能漏 */
    @Test fun unknownTableHidesEveryManagedItem() {
        assertEquals(listOf(PhoneModules.CONTROL), ModuleOff.hiddenModules(listOf("accessibility", "phone_shell"), emptyList(), sw()))
        assertEquals(listOf(PhoneModules.SMS), ModuleOff.hiddenModules(listOf("sms", "sms_send"), emptyList(), sw()))
    }

    /** 关着的模块只管自己那几项：同一张列表里，别的模块开着的项不算被挡 */
    @Test fun onlyItemsOfOffModulesCount() {
        install(PhoneModules.CONTROL to false, PhoneModules.SMS to true)
        assertEquals(listOf(PhoneModules.CONTROL),
            ModuleOff.hiddenModules(listOf("accessibility", "sms", "notifications", "microphone"), emptyList(), sw()))
    }

    @Test fun nothingHiddenWhenEverythingIsOn() {
        install(PhoneModules.CONTROL to true, PhoneModules.USAGE to true)
        assertTrue(ModuleOff.hiddenModules(listOf("accessibility", "phone_shell", "usage_access"), emptyList(), sw()).isEmpty())
    }

    /** 不归任何模块管的项（通知、麦克风、照片）永远不算被挡：汇总不能把它们算进去 */
    @Test fun unmanagedItemsAreNeverHidden() {
        assertTrue(ModuleOff.hiddenModules(listOf("notifications", "microphone", "photos", "contacts"), emptyList(), sw()).isEmpty())
    }

    /** 主动上报源同样要算（操作手机的屏幕源、短信源） */
    @Test fun sourcesCountToo() {
        install(PhoneModules.CONTROL to false, PhoneModules.SMS to false)
        assertEquals(listOf(PhoneModules.SMS, PhoneModules.CONTROL),
            ModuleOff.hiddenModules(emptyList(), listOf("screen", "app_watch", "sms"), sw()))
    }

    /** 顺序跟注册表（PhoneModules.ALL）走，同一个模块只出一次：同一张卡里不会出现两行一样的 */
    @Test fun orderAndDedup() {
        install(PhoneModules.CONTROL to false, PhoneModules.USAGE to false)
        assertEquals(listOf(PhoneModules.USAGE, PhoneModules.CONTROL),
            ModuleOff.hiddenModules(listOf("accessibility", "usage_access", "phone_shell", "accessibility"), emptyList(), sw()))
    }
}

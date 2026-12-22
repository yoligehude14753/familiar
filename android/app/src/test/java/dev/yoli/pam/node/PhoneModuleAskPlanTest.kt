// 打开高敏手机模块时问授权的步骤（PhoneModuleAskPlan）：弹框项并成一步排前面、设置项各一步、开着的和这台手机没有的不问、每步只走一次。
// 跑：cd android && ./gradlew testCnDebugUnitTest --tests dev.yoli.pam.node.PhoneModuleAskPlanTest
package dev.yoli.pam.node

import dev.yoli.pam.node.PhoneModuleAskPlan.Step
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PhoneModuleAskPlanTest {
    private val everywhere: (String) -> Boolean = { true }
    private val nothingGranted: (String) -> Boolean = { false }
    private val runtimeItems = setOf("sms", "sms_send", "call_log", "phone_call", "calendar_write", "location", "location_always")

    @Test fun smsAsksBothSmsItemsInOneDialogThenXiaomiPage() {
        val steps = PhoneModuleAskPlan.steps(PhoneModules.SMS, everywhere, nothingGranted) { it in runtimeItems }
        assertEquals(listOf(Step.Runtime(listOf("sms", "sms_send")), Step.Settings(PermGuide.MIUI_SMS)), steps)
    }

    @Test fun itemsNotOnThisPhoneAndAlreadyGrantedAreSkipped() {
        val notXiaomi: (String) -> Boolean = { it != PermGuide.MIUI_SMS }
        val readGranted: (String) -> Boolean = { it == "sms" }
        assertEquals(listOf(Step.Runtime(listOf("sms_send"))),
            PhoneModuleAskPlan.steps(PhoneModules.SMS, notXiaomi, readGranted) { it in runtimeItems })
        assertEquals(emptyList<Step>(), PhoneModuleAskPlan.steps(PhoneModules.SMS, notXiaomi, { true }) { it in runtimeItems })
    }

    /** Android 11+ 后台定位不能弹框：前台定位弹框在前，后台定位去设置在后 */
    @Test fun geofenceAsksForegroundLocationBeforeBackground() {
        val backgroundOnlyInSettings: (String) -> Boolean = { it in runtimeItems && it != "location_always" }
        assertEquals(listOf(Step.Runtime(listOf("location")), Step.Settings("location_always")),
            PhoneModuleAskPlan.steps(PhoneModules.GEOFENCE, everywhere, nothingGranted, backgroundOnlyInSettings))
    }

    /** 受限模式下操作手机要先配对无线调试、再开无障碍；Android 12 以下没有配对，只问无障碍 */
    @Test fun phoneControlLeadsToPairingThenAccessibility() {
        assertEquals(listOf(Step.Settings(PermGuide.PHONE_SHELL), Step.Settings(PermGuide.A11Y)),
            PhoneModuleAskPlan.steps(PhoneModules.CONTROL, everywhere, nothingGranted) { false })
        assertEquals(listOf(Step.Settings(PermGuide.A11Y)),
            PhoneModuleAskPlan.steps(PhoneModules.CONTROL, { it != PermGuide.PHONE_SHELL }, nothingGranted) { false })
    }

    @Test fun eachStepIsAskedOnceAndStepsGrantedMeanwhileAreSkipped() {
        val steps = PhoneModuleAskPlan.steps(PhoneModules.CONTROL, everywhere, nothingGranted) { false }
        assertEquals(steps[0], PhoneModuleAskPlan.next(steps, emptySet(), nothingGranted))
        // 拒了 / 跳过配对：接着问无障碍，不再回头问配对
        assertEquals(steps[1], PhoneModuleAskPlan.next(steps, setOf(steps[0]), nothingGranted))
        // 配对成功后 Familiar 自己开了无障碍：无障碍那步不再问，整轮结束
        assertNull(PhoneModuleAskPlan.next(steps, setOf(steps[0])) { true })
        assertNull(PhoneModuleAskPlan.next(steps, steps.toSet(), nothingGranted))
    }

    @Test fun moduleWithoutItemsOrUnknownIdAsksNothing() {
        assertEquals(emptyList<Step>(), PhoneModuleAskPlan.steps("feed", everywhere, nothingGranted) { true })
    }
}

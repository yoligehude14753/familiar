// 「去开无障碍」的跳转顺序（accessibility/A11ySettings.kt）：Android 11+ 先试 Familiar 的无障碍详情页，再列表页，最后应用信息页。
package dev.yoli.pam.accessibility

import dev.yoli.pam.accessibility.A11ySettings.Step
import org.junit.Assert.assertEquals
import org.junit.Test

class A11ySettingsTest {
    @Test fun detailsFirstOnAndroid11AndUp() {
        assertEquals(listOf(Step.Details, Step.List, Step.AppInfo), A11ySettings.plan(30))
        assertEquals(listOf(Step.Details, Step.List, Step.AppInfo), A11ySettings.plan(35))
    }

    @Test fun android10GoesStraightToTheList() {
        assertEquals(listOf(Step.List, Step.AppInfo), A11ySettings.plan(29))
    }

    @Test fun detailsActionIsTheSettingsConstant() {
        assertEquals("android.settings.ACCESSIBILITY_DETAILS_SETTINGS", A11ySettings.ACTION_DETAILS)
    }
}

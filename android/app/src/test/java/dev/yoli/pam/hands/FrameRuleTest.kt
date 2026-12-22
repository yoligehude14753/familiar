// 没人看手机卡时每步传不传后台屏画面（FrameRule，Core policy [phone_frames] 下发）：Wi-Fi 每步传，按流量计费只在第一步、最后一步、等用户时传。
package dev.yoli.pam.hands

import dev.yoli.pam.proto.jsonOf
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class FrameRuleTest {
    @Test fun defaultsSendEveryStepOnWifiAndKeyStepsOnMetered() {
        val r = FrameRule()
        assertTrue((1..5).all { r.afterStep(it, metered = false) })
        assertFalse(r.afterStep(0, metered = false)) // 一句状态不算一步
        assertTrue(r.afterStep(1, metered = true))
        assertFalse((2..5).any { r.afterStep(it, metered = true) })
        assertTrue(r.keyMoment(metered = true) && r.keyMoment(metered = false))
    }

    @Test fun parsesCoreRuleAndIgnoresUnknownModes() {
        assertEquals(FrameRule(), FrameRule.parse(null))
        val r = FrameRule.parse(jsonOf("unmetered" to "key_steps", "metered" to "none"))
        assertFalse(r.afterStep(2, metered = false))
        assertFalse(r.afterStep(1, metered = true) || r.keyMoment(metered = true))
        assertEquals(FrameRule.KEY_STEPS, FrameRule.parse(jsonOf("metered" to "sometimes")).metered)
    }
}

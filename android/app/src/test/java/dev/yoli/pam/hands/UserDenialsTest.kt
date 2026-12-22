package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

// 2026-11-19 真机：用户在卡上拒绝「上海虹桥站」后，模型对同一个按钮改报 risk=none，被当成放行点掉了。拒绝要在这一件任务里按（App + 按钮名）记住，换 risk 标签也不行。
class UserDenialsTest {
    private fun tap(label: String, risk: String? = null, x: Int? = 316) = MikaAction.Tap(null, x, 300, label, risk = risk)
    private val byUser = PhoneApproval(false, "拒绝", decision = "deny")
    private val byRule = PhoneApproval(false, "按规则停下", decision = "hold")
    private val ok = PhoneApproval(true, "")

    @Test fun deniedButtonIsBlockedEvenWithRiskNoneAndOtherCoordinates() {
        val d = UserDenials()
        d.record(tap("上海虹桥站", "outbound"), "ctrip.android.view", byUser)
        assertTrue(d.blocks(tap("上海虹桥站", "none", x = 330), "ctrip.android.view"))
        assertTrue(d.blocks(tap(" 上海虹桥 站", null), "ctrip.android.view"))
    }

    @Test fun otherButtonOtherAppAndNonTapAreNotBlocked() {
        val d = UserDenials()
        d.record(tap("发送"), "a.b", byUser)
        assertFalse(d.blocks(tap("取消"), "a.b"))
        assertFalse(d.blocks(tap("发送"), "c.d"))
        assertFalse(d.blocks(MikaAction.Wait(500L), "a.b"))
    }

    @Test fun approvedOrRuleHoldIsNotRemembered() {
        val d = UserDenials()
        d.record(tap("提交"), "a.b", ok)
        d.record(tap("提交"), "a.b", byRule)
        assertFalse(d.blocks(tap("提交"), "a.b"))
    }

    @Test fun hitsCountUpToGiveUp() {
        val d = UserDenials()
        repeat(UserDenials.GIVE_UP - 1) { d.hit() }
        assertEquals(UserDenials.GIVE_UP, d.hit())
    }

    @Test fun streakResetsWhenAnotherTapPasses() {
        val d = UserDenials()
        d.record(tap("发送"), "a.b", byUser)
        d.hit(); d.hit()
        assertFalse(d.blocks(tap("取消"), "a.b"))
        assertEquals(1, d.hit())
    }

    // 只认模型写的 label 时：换个说法、不写 label 只给 ref / 坐标，就绕过了用户刚做的拒绝（付款页「提交订单」）
    private fun el(ref: String, name: String, b: List<Int>) = UiElement(ref, "button", name, 0, 0, b, null, true, false, false)
    private val screen = ScreenSnapshot("s1", "ctrip.android.view", listOf(el("e1", "提交订单", listOf(400, 700, 600, 800)), el("e2", "返回", listOf(50, 50, 150, 150))), 1000, 2000)
    private fun refTap(label: String, risk: String? = null) = MikaAction.Tap("e1", null, null, label, risk = risk)

    @Test fun denialFollowsTheElementNotTheWordingOfTheLabel() {
        val d = UserDenials()
        d.record(refTap("确认付款", "money"), "ctrip.android.view", byUser, screen)
        assertTrue(d.blocks(refTap("", "none"), "ctrip.android.view", screen))
        assertTrue(d.blocks(refTap("下一步", "none"), "ctrip.android.view", screen))
        assertTrue(d.blocks(MikaAction.Tap(null, 500, 750, "", risk = "none"), "ctrip.android.view", screen))
        assertTrue(d.blocks(tap("提交订单", "none"), "ctrip.android.view", screen))
    }

    @Test fun otherElementsOnTheSameScreenAreNotBlocked() {
        val d = UserDenials()
        d.record(refTap("确认付款", "money"), "ctrip.android.view", byUser, screen)
        assertFalse(d.blocks(MikaAction.Tap("e2", null, null, "", risk = "none"), "ctrip.android.view", screen))
        assertFalse(d.blocks(refTap("", "none"), "other.app", screen))
        assertFalse(d.blocks(MikaAction.Tap("e9", null, null, "", risk = "none"), "ctrip.android.view", screen))
    }
}

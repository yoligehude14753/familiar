package dev.yoli.pam.hands

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

// 付款守卫停住时手机怎么写（verify-12306-1505 问题 2）：只有用户在卡上拒了 / 卡超时才写「用户没批准」；
// Familiar 按规则停下（decision=hold）照 Core 的说明写，不让操作器和交回的说明以为是谁拒绝了。
class PhoneApprovalTest {
    private val rule = "按任务交代（只读 / 只看不买）没有点「提交订单」，也不出卡；这不是用户拒绝。"

    @Test fun holdByRuleIsNotUserDenial() {
        val ap = PhoneApproval(false, rule, decision = "hold")
        assertFalse(ap.byUser)
        assertFalse(ap.refusal().contains("用户没批准"))
        assertTrue(ap.refusal().startsWith("没有点：按任务交代"))
        assertTrue(ap.feedback("提交订单").contains("不是用户拒绝") && !ap.feedback("提交订单").contains("用户没有批准"))
    }

    @Test fun userDenialAndTimeoutSaySo() {
        assertEquals("用户没批准，没有点", PhoneApproval(false, "用户没有批准，没有点", decision = "deny").refusal())
        assertEquals("审批超时没人批，没有点", PhoneApproval(false, "审批超时，没有点", decision = "timed_out").refusal())
        assertTrue(PhoneApproval(false, "用户没有批准，没有点", decision = "deny_session").feedback("去支付").contains("用户没有批准「去支付」"))
    }

    @Test fun oldCoreWithoutDecisionFallsBackToItsMessage() {
        assertTrue(PhoneApproval(false, "用户没有批准，没有点").byUser)
        assertFalse(PhoneApproval(false, "这件任务已经停了，没有点").byUser)
        assertFalse(PhoneApproval(false, "这件任务已经停了，没有点", decision = "voided").refusal().contains("用户"))
    }
}

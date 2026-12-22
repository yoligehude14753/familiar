package dev.yoli.pam

import dev.yoli.pam.ui.Approval
import dev.yoli.pam.ui.ApprovalCard
import dev.yoli.pam.ui.ApprovalOutcome
import org.junit.Assert.assertEquals
import org.junit.Test

/** 审批卡状态行接上批准后的结果，喊停 / 归档作废的写「已作废」不写「已过期」（T-184）；和 web test/approvalOutcome.test.ts 同一套 */
class ApprovalOutcomeTest {
    private fun ap(status: String, state: String? = null, label: String? = null) =
        Approval("ap_1", ApprovalCard("send", channel = "email"), status, null, false, "chat", "", null, null, 0L, outcomeState = state, outcomeLabel = label)

    @Test fun resultAppended() {
        val ok = "check" to "已批准"
        assertEquals("check" to "已批准 · 已发出", ApprovalOutcome.apply(ap("approved", "sent", "已发出"), ok))
        assertEquals("close" to "已批准 · 没付成：余额不足", ApprovalOutcome.apply(ap("approved", "unpaid", "没付成：余额不足"), ok))
        assertEquals("clock" to "已批准 · 结果不明，可能已经生效", ApprovalOutcome.apply(ap("approved", "unknown", "结果不明，可能已经生效"), ok))
        assertEquals(ok, ApprovalOutcome.apply(ap("approved"), ok))
    }

    @Test fun voidedReplacesExpired() {
        val expired = "clock" to "已过期，没有发送。"
        assertEquals("close" to "已作废：停下了，没有执行", ApprovalOutcome.apply(ap("timed_out", "voided", "已作废：停下了，没有执行"), expired))
        assertEquals(expired, ApprovalOutcome.apply(ap("timed_out"), expired))
    }
}

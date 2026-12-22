package dev.yoli.pam

import dev.yoli.pam.ui.stateLabelRes
import dev.yoli.pam.ui.wfStopReason
import dev.yoli.pam.ui.wfStopReasonRes
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Core 给的结构化码（共享来源 state_code、工作流 stop_reason）→ 文案资源；端上不再读中文原话（unify-structured-fields）。 */
class StructuredCodesTest {
    @Test fun shareStateCode() {
        assertEquals(R.string.shr_st_quota_short, stateLabelRes("owner_limit", "owner_quota_short"))
        assertEquals(R.string.shr_st_owner_limit, stateLabelRes("owner_limit", "owner_limit"))
        assertEquals(R.string.shr_st_owner_limit, stateLabelRes("owner_limit", null))  // 旧 Core 没给码：通用文案，不去读 state_msg
        assertEquals(R.string.shr_st_kicked, stateLabelRes("kicked", ""))
        assertEquals(R.string.shr_st_daily, stateLabelRes("device_daily_limit"))
    }

    @Test fun workflowStopReason() {
        assertEquals(R.string.wf_stop_user, wfStopReasonRes("user_stop"))
        assertEquals(R.string.wf_stop_cancel, wfStopReasonRes("user_cancel"))
        assertEquals(R.string.wf_stop_timeout, wfStopReasonRes("approval_timeout"))
        assertEquals(R.string.wf_stop_off, wfStopReasonRes("module_off"))
        assertEquals(R.string.wf_stop_restart, wfStopReasonRes("core_restart"))
        assertNull(wfStopReasonRes("other"))
        assertNull(wfStopReasonRes(null))
        // 失败说明里带「重启」不再被当成重启；没有码就原文显示
        assertEquals("请重启浏览器后重试", wfStopReason("other", "请重启浏览器后重试"))
        assertEquals("用户停止", wfStopReason(null, "用户停止"))
    }
}

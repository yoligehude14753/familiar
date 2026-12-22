// 立即运行的结束判定（ui/TaskTracking.kt runEnd）：重连后补查看到「排队中」不能当成完成弹提示。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class RunEndTest {
    @Test fun queuedAndRunningAreStillPending() {
        assertEquals(RunEnd.Pending, runEnd("queued"))
        assertEquals(RunEnd.Pending, runEnd("running"))
    }

    @Test fun finishedStatusesMapToTheirNotice() {
        assertEquals(RunEnd.Done, runEnd("succeeded"))
        assertEquals(RunEnd.Failed, runEnd("failed"))
        assertEquals(RunEnd.Failed, runEnd("timeout"))
        assertEquals(RunEnd.Quiet, runEnd("cancelled"))
    }

    @Test fun unknownOrMissingStatusNeverClaimsDone() {
        // 缺 status（旧 Core 的 run_finished）算还没结束：不弹提示，交给 tasks.runs 补查（S11-F2）
        assertEquals(RunEnd.Pending, runEnd(null))
        assertEquals(RunEnd.Pending, runEnd(""))
        assertEquals(RunEnd.Quiet, runEnd("weird"))
    }
}

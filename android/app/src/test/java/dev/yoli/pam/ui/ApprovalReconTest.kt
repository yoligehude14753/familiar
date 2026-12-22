// 审批决定的「结果不明」对账（ui/ApprovalCards.kt ApprovalRecon）：本地超时 / 掉线后 Core 可能已经批了，卡不能报「没成功」。
package dev.yoli.pam.ui

import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ApprovalReconTest {
    @Test fun timeoutButCoreAlreadyApprovedIsNotAFailure() = runBlocking {
        assertTrue(ApprovalRecon.resolve(RpcException("timeout")) { "approved" })
        assertTrue(ApprovalRecon.resolve(RpcException("offline")) { "denied" })
        assertTrue(ApprovalRecon.resolve(java.io.IOException("x")) { "timed_out" })
    }

    @Test fun stillPendingOrUnreachableStaysAFailureAndCoreErrorsSkipReload() = runBlocking {
        assertFalse(ApprovalRecon.resolve(RpcException("timeout")) { "pending" })
        assertFalse(ApprovalRecon.resolve(RpcException("timeout")) { null })
        var reloads = 0
        assertFalse(ApprovalRecon.resolve(RpcException("forbidden", remote = true)) { reloads++; "approved" })
        assertEquals(0, reloads) // Core 明确回了错：没成，不去重拉
        assertFalse(ApprovalRecon.resolve(null) { "approved" })
    }
}

// 重连后审批卡按 Core 的列表对账（S10-F2）：本地待批 [a1, a2]，列表只剩 a2 → a1 不再可点；列表范围外的、已决定的卡不动。
package dev.yoli.pam

import dev.yoli.pam.ui.Approval
import dev.yoli.pam.ui.ApprovalCard
import dev.yoli.pam.ui.ChatLogic
import org.junit.Assert.assertEquals
import org.junit.Test

class ApprovalReconcileTest {
    private fun ap(id: String, status: String = "pending", session: String? = "s1", at: Long = 1L) =
        Approval(id, ApprovalCard("send"), status, null, false, "chat", "", session, null, at)

    @Test fun reconnect_replaces_pending() {
        val local = listOf(ap("a1", at = 1), ap("a2", at = 2))
        val out = ChatLogic.reconcileApprovals(local, listOf(ap("a2", at = 2))) { it.sessionId == "s1" }
        assertEquals(listOf("a2"), out.map { it.id })
    }

    @Test fun list_wins_and_new_cards_are_added() {
        val local = listOf(ap("a1"))
        val out = ChatLogic.reconcileApprovals(local, listOf(ap("a1", status = "approved"), ap("a3", at = 3))) { true }
        assertEquals(listOf("a1" to "approved", "a3" to "pending"), out.map { it.id to it.status })
    }

    @Test fun out_of_scope_and_decided_cards_are_kept() {
        val local = listOf(ap("other", session = "s2"), ap("done", status = "denied"))
        val out = ChatLogic.reconcileApprovals(local, emptyList()) { it.sessionId == "s1" }
        assertEquals(listOf("other", "done"), out.map { it.id })
    }
}

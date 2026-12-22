package dev.yoli.pam

import dev.yoli.pam.ui.grantOpts
import dev.yoli.pam.ui.ApprovalLayout
import dev.yoli.pam.ui.approvalLayout
import dev.yoli.pam.ui.approvalOf
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** 工作流运行详情里在等的卡（workflows.run_detail approvals，sentinel.view）：和聊天里那张按同一套解析、同一种画法、同样的放权选项 */
class WorkflowDetailCardsTest {
    private fun j(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject

    @Test fun stepCardKeepsGrantOptionsAndVia() {
        val a = approvalOf(j("""{"approval_id":"ap_1","status":"pending","session_id":"s_1","created_at":10,
            "source":{"kind":"chat","title":""},
            "options":[{"id":"allow_always:recipient","decision":"allow_always","label":"以后给张三都发","scope":"recipient","value":"张三"},{"id":"allow_always:channel","decision":"allow_always","label":"以后用邮件都发","scope":"channel","value":"email"},{"id":"deny","decision":"deny","label":""}],
            "card":{"kind":"send","channel":"email","recipient":"a@x.com","recipient_display":"张三","body":"hi",
              "via":{"kind":"workflow","title":"周报","workflow_run":"wr_1"}}}"""))!!
        assertEquals(ApprovalLayout.Standard, approvalLayout(a))
        assertEquals("workflow" to "周报", a.via)
        assertEquals(listOf("recipient", "channel"), a.grantOpts().map { it.scope })
    }

    @Test fun layoutFollowsCardKind() {
        val wf = approvalOf(j("""{"approval_id":"ap_2","status":"pending","card":{"kind":"workflow","name":"weekly","can_always":true}}"""))!!
        assertEquals(ApprovalLayout.Workflow, approvalLayout(wf))
        val pay = approvalOf(j("""{"approval_id":"ap_4","status":"pending","card":{"kind":"payment","merchant":"店"}}"""))!!
        assertEquals(ApprovalLayout.Standard, approvalLayout(pay))
    }

    @Test fun autoAuditAndBrokenRowsAreSkipped() {
        assertNull(approvalOf(j("""{"approval_id":"ap_5","auto":true,"card":{"kind":"send"}}""")))
        assertNull(approvalOf(j("""{"approval_id":"ap_6"}""")))
        assertNull(approvalOf(j("""{"card":{"kind":"send"}}""")))
    }
}

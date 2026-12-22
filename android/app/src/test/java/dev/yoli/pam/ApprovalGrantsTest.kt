package dev.yoli.pam

import dev.yoli.pam.ui.Approval
import dev.yoli.pam.ui.ApprovalCard
import dev.yoli.pam.ui.ApprovalGrants
import dev.yoli.pam.ui.ApprovalOpt
import dev.yoli.pam.ui.approvalOf
import dev.yoli.pam.ui.batchLabel
import dev.yoli.pam.ui.grantOpts
import dev.yoli.pam.ui.moreOpts
import dev.yoli.pam.ui.opt
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import dev.yoli.pam.ui.Granted
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 审批卡上直接给的放权按钮（design.md §6.5 同意原则）：和 web test/approvalOptions.test.ts 对同一套规则 */
class ApprovalGrantsTest {
    private fun ap(card: ApprovalCard, status: String = "pending", granted: Granted? = null) =
        Approval("ap_1", card, status, null, false, "chat", "", null, null, 0L, granted = granted)

    private fun o(id: String, label: String, scope: String? = null) = ApprovalOpt(id, id.substringBefore(':'), label, scope)

    @Test fun optionsAreCoreLabelsOnly() {
        val a = ap(ApprovalCard("send", channel = "email", recipient = "a@x.com")).copy(options = listOf(
            o("allow_once", "发出去"), o("deny", "不发"), o("allow_always:recipient", "以后都发给张三", "recipient"), o("deny_always:recipient", "别再发给张三", "recipient")))
        assertEquals("发出去", a.opt("allow_once")?.label)
        assertNull(a.opt("allow_session"))  // Core 没给的选项：不显示、不补默认文字
        assertEquals(listOf("recipient"), a.grantOpts().map { it.scope })
        assertEquals(listOf("deny_always:recipient"), a.moreOpts().map { it.id })
        assertTrue(ap(ApprovalCard("send")).options.isEmpty())
    }

    @Test fun batchLabelsOnlyFromTheCardsOwnOptions() {
        val send = ApprovalCard("send")
        val a = ap(send).copy(options = listOf(o("allow_once", "都发出去"), o("deny", "都不发"), o("dismiss", "先不管")))
        val b = ap(send).copy(options = listOf(o("allow_once", "都发出去"), o("deny", "都不发")))
        assertEquals("都发出去", batchLabel(listOf(a, b), "allow_once"))
        assertEquals("都不发", batchLabel(listOf(a, b), "deny"))
        assertEquals("先不管", a.opt("dismiss")?.label)
        assertNull(batchLabel(listOf(a, b.copy(options = listOf(o("allow_once", "发了吧"), o("deny", "都不发")))), "allow_once"))  // 各卡的字不一致：不出批量按钮
        assertNull(batchLabel(listOf(a, ap(send)), "allow_once"))  // 有一张 Core 没给字：端上不补「全部允许」
        assertNull(batchLabel(emptyList(), "deny"))
    }

    @Test fun parsesOptionsAndDropsUnlabeled() {
        val j = Json.parseToJsonElement("""{"approval_id":"a1","card":{"kind":"send"},"status":"pending","options":[
            {"id":"allow_once","decision":"allow_once","label":"发出去"},{"id":"deny","decision":"deny","label":"  "},{"id":"allow_session","decision":"allow_session"}]}""") as JsonObject
        assertEquals(listOf("allow_once"), approvalOf(j)!!.options.map { it.id })
    }

    @Test fun grantedLineIsCoreText() {
        val card = ApprovalCard("send", channel = "email", recipient = "a@x.com")
        assertNull(ApprovalGrants.granted(ap(card, status = "approved")))
        assertEquals("以后所有邮件都直接发", ApprovalGrants.granted(ap(card, status = "approved", granted = Granted("allow", "channel", "email", text = "以后所有邮件都直接发"))))
        assertEquals("以后不再发给 张三", ApprovalGrants.granted(ap(card, status = "denied", granted = Granted("deny", "recipient", "张三", text = "以后不再发给 张三"))))
        assertNull(ApprovalGrants.granted(ap(card, status = "approved", granted = Granted("allow", "channel", "email"))))  // Core 没给句子：不显示，端上不补
    }
}

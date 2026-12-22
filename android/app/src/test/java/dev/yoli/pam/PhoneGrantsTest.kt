package dev.yoli.pam

import dev.yoli.pam.ui.Approval
import dev.yoli.pam.ui.ApprovalCard
import dev.yoli.pam.ui.ApprovalGrants
import dev.yoli.pam.ui.Granted
import dev.yoli.pam.ui.PhoneGrants
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 手机 App 里的发送 / 删除卡（channel=app）的放权按钮、状态行、设置「记住的选择」的说法 */
class PhoneGrantsTest {
    private fun card(risk: String? = "outbound") = ApprovalCard("send", channel = "app", recipient = "com.tencent.mm", recipientDisplay = "微信", phoneRisk = risk)
    private fun ap(card: ApprovalCard, status: String = "pending", granted: Granted? = null) =
        Approval("ap_1", card, status, null, false, "chat", "", null, null, 0L, granted = granted)
    private fun obj(s: String) = Json.parseToJsonElement(s) as JsonObject

    @Test fun grantedStatusLineIsCoreText() {
        assertEquals("以后在 微信 里发送都直接做", ApprovalGrants.granted(ap(card(), "approved", granted = Granted("allow", "app", "微信", text = "以后在 微信 里发送都直接做"))))
        assertEquals("以后手机上不再发送", ApprovalGrants.granted(ap(card(), "denied", granted = Granted("deny", "kind", "outbound", text = "以后手机上不再发送"))))
        // Core 没给句子：状态行退回「已批准」，端上不按 scope 拼
        assertNull(ApprovalGrants.granted(ap(card(), "approved", granted = Granted("allow", "app", "微信"))))
    }

    @Test fun savedChoices() {
        assertEquals(R.string.apr_g_phone_app_send_fmt to "微信", PhoneGrants.saved(obj("""{"effect":"allow","scope_value":"com.tencent.mm:outbound","phone":{"app":"微信","risk":"outbound"}}""")))
        assertEquals(R.string.apr_g_phone_kind_delete to null, PhoneGrants.saved(obj("""{"effect":"allow","phone":{"app":null,"risk":"destructive"}}""")))
        assertEquals(R.string.apr_gd_phone_app_delete_fmt to "微信", PhoneGrants.saved(obj("""{"effect":"deny","phone":{"app":"微信","risk":"destructive"}}""")))
        assertEquals(R.string.apr_gd_phone_kind_send to null, PhoneGrants.saved(obj("""{"effect":"deny","phone":{"risk":"outbound"}}""")))
        assertNull(PhoneGrants.saved(obj("""{"effect":"allow","phone":null,"scope_kind":"recipient"}""")))
        assertNull(PhoneGrants.saved(obj("""{"effect":"allow","phone":{"app":"微信","risk":"money"}}""")))
    }

}

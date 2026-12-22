// 设置 › 权限「这件事里不再问」每行选哪句（ui/TaskGrants.kt，同 web test/taskGrants.test.ts）。单测读不到资源值，比资源 id 和参数。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.jsonOf
import org.junit.Assert.assertEquals
import org.junit.Test

class TaskGrantsTest {
    private fun g(vararg kv: Pair<String, Any?>) = jsonOf("effect" to "allow", "what" to "phone", "risk" to "outbound", "target" to "微信", *kv)

    @Test fun actionNamesWhoAndWhat() {
        assertEquals(GrantLine(R.string.np_tg_phone_send_fmt, "微信"), taskGrantAction(g()))
        assertEquals(GrantLine(R.string.np_tg_phone_del_fmt, "微信"), taskGrantAction(g("risk" to "destructive")))
        assertEquals(GrantLine(R.string.np_tg_phone_send), taskGrantAction(g("target" to "")))
        assertEquals(GrantLine(R.string.np_tg_email_fmt, "bob@example.com"), taskGrantAction(g("what" to "send", "channel" to "email", "target" to "bob@example.com")))
        assertEquals(GrantLine(R.string.np_tg_sms), taskGrantAction(g("what" to "send", "channel" to "sms", "target" to "")))
        assertEquals(GrantLine(R.string.np_tg_upload_fmt, "example.com"), taskGrantAction(g("what" to "web", "target" to "example.com", "upload" to true)))
        assertEquals(GrantLine(R.string.np_tg_tool), taskGrantAction(g("what" to "tool", "target" to "")))
    }

    @Test fun howItWasApproved() {
        assertEquals(R.string.np_tg_how_batch, taskGrantHow(g("how" to "batch")))
        assertEquals(R.string.np_tg_how_once, taskGrantHow(g("how" to "once")))
        assertEquals(R.string.np_tg_how_task_deny, taskGrantHow(g("how" to "task", "effect" to "deny")))
        assertEquals(R.string.np_tg_how_task_allow, taskGrantHow(g("how" to "task")))
    }

    @Test fun validUntilThisTaskEnds() {
        assertEquals(GrantLine(R.string.np_tg_until_phone_fmt, "给妈妈发照片"), taskGrantUntil(g("task" to jsonOf("kind" to "phone", "title" to "给妈妈发照片"))))
        assertEquals(GrantLine(R.string.np_tg_until_browser), taskGrantUntil(g("task" to jsonOf("kind" to "browser", "title" to ""))))
        assertEquals(GrantLine(R.string.np_tg_until_chat), taskGrantUntil(g("task" to jsonOf("kind" to "chat", "title" to "main"))))
    }
}

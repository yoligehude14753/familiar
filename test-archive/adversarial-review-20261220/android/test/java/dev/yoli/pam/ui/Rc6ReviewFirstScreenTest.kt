// W27 整改回归（Android 纯逻辑 + 接线）：首屏事件、失败气泡/队列项保留触发身份、过期入口不重发、已交付/真旧 Core 重试分流、专用队列项不可移旁聊直到编辑。
package dev.yoli.pam.ui

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class Rc6ReviewFirstScreenTest {
    private val annualId = "fs_annual_2026deadbeef"
    private val annualPrompt = "帮我生成 2026 AI 年报"

    @Test fun firstScreenLifecycleEventsRefreshAllClients() {
        val events = FirstScreenLogic.EVENTS
        for (event in listOf("home.updated", "onboarding.updated", "chat.queue.updated", "delta.message_start", "chat.cleared")) {
            assertTrue("缺首屏刷新事件 $event", event in events)
        }
        val starter = FsStarter(annualId, "annual_report", annualPrompt, annualPrompt, "trigger", emptyList())
        assertEquals(annualId, FirstScreenLogic.runId(starter))
        assertNull(FirstScreenLogic.runId(starter.copy(by = "pick")))
    }

    @Test fun failedBubbleAndQueueKeepOriginalTriggerIdentity() {
        val failed = ChatLogic.failedMessage(
            ChatMsg("local1", "user", annualPrompt, cmid = "cm_w27_original", firstScreenId = annualId),
            "这条首屏推荐已失效，请重新选择。",
            noResend = true,
        )
        assertTrue(failed.failed && failed.noResend)
        assertEquals("cm_w27_original", failed.cmid)
        assertEquals(annualId, failed.firstScreenId)

        val queued = QueuedMsg("local2", annualPrompt, local = true, cmid = "cm_w27_queue", firstScreenId = annualId, annualReportTrigger = true)
        val rejected = QueueLogic.failedItem(queued, "这条首屏推荐已失效，请重新选择。", retryable = false)
        assertFalse(rejected.retryable)
        assertEquals("cm_w27_queue", rejected.cmid)
        assertEquals(annualId, rejected.firstScreenId)
        assertTrue(rejected.annualReportTrigger)
        assertFalse(QueueLogic.canMoveToSide(rejected))

        val edited = rejected.copy(text = "帮我列一下这周要做的事", firstScreenId = null, annualReportTrigger = false)
        assertTrue(QueueLogic.canMoveToSide(edited))
    }

    @Test fun queueParserReadsAnnualTriggerFlagAndMergeKeepsLocalIdentity() {
        val raw = Json.parseToJsonElement(
            """{"items":[{"message_id":"u1","text":"$annualPrompt","annual_report_trigger":true},{"message_id":"u2","text":"普通文本"}]}""",
        ).jsonObject
        val items = QueueLogic.parse(raw, "items") { emptyList() }!!
        assertEquals(listOf("u1", "u2"), items.map { it.id })
        assertTrue(items[0].annualReportTrigger)
        assertFalse(QueueLogic.canMoveToSide(items[0]))
        assertFalse(items[1].annualReportTrigger)
        assertTrue(QueueLogic.canMoveToSide(items[1]))

        val pending = QueuedMsg("local1", annualPrompt, local = true, cmid = "cm_w27_merge", firstScreenId = annualId, annualReportTrigger = true)
        val merged = QueueLogic.merge(listOf(pending), emptyList<QueuedMsg>())
        assertEquals(1, merged.size)
        assertEquals("cm_w27_merge", merged[0].cmid)
        assertEquals(annualId, merged[0].firstScreenId)
        assertTrue(merged[0].annualReportTrigger)

        // 另一端把队列项编辑成普通文本：Core 广播无 annual_report_trigger，本端合并后必须解除锁定
        val editedElsewhere = QueueLogic.merge(
            listOf(pending),
            listOf(QueuedMsg("cm_w27_merge", "普通文本", cmid = "cm_w27_merge")),
        )
        val row = editedElsewhere.first()
        assertEquals("cm_w27_merge", row.id)
        assertEquals("cm_w27_merge", row.cmid)
        assertFalse(row.annualReportTrigger)
        assertNull(row.firstScreenId)
        assertTrue(QueueLogic.canMoveToSide(row))
    }

    @Test fun retryErrorSemanticsDoNotResendDeliveredOrUnsupported() {
        assertTrue(ChatLogic.retryResends("unknown_method"))
        for (code in listOf(null, "delivered", "not_supported", "busy", "not_found", "timeout", "offline")) {
            assertFalse(code.toString(), ChatLogic.retryResends(code))
        }
    }

    @Test fun expiredFirstScreenIsNotResendable() {
        assertTrue(ChatLogic.firstScreenExpired("expired"))
        assertTrue(ChatLogic.firstScreenExpired("bad_request", "这条首屏推荐已失效。"))
        assertTrue(ChatLogic.firstScreenExpired("bad_request", "This starter has expired."))
        assertFalse(ChatLogic.firstScreenExpired("bad_request", "另一个参数错误"))
        assertFalse(ChatLogic.canResend("expired"))
        assertFalse(ChatLogic.canResend("text_too_long"))
        assertTrue(ChatLogic.canResend("timeout"))
        assertTrue(ChatLogic.canResend(null))
    }

    @Test fun viewModelAndQueueUiWirePreservedIdentityAndGuards() {
        fun source(name: String): String {
            val path = "src/main/java/dev/yoli/pam/ui/$name.kt"
            return (File(path).takeIf { it.exists() } ?: File("app/$path")).readText()
        }
        val vm = source("ChatViewModel")
        assertTrue(vm.contains("firstScreenId = m.firstScreenId"))
        assertTrue(vm.contains("firstScreenId = q.firstScreenId"))
        assertTrue(vm.contains("firstScreenId = firstScreenId"))
        assertTrue(vm.contains("ChatLogic.retryResends"))
        assertTrue(vm.contains("\"delivered\""))
        val queue = source("ChatQueue")
        assertTrue(queue.contains("QueueLogic.canMoveToSide(q)"))
        assertTrue(queue.contains("if (q.retryable)"))
        val screen = source("ChatScreen")
        assertTrue(screen.contains("s.queue.isEmpty() && FirstScreenLogic.show(s.isMain, s.isGroup, s.loaded, s.loadFailed, visible.size)"))
    }
}

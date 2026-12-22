// RC6 R3 首屏/队列继发回归（Android）：duplicate 回执按权威历史/队列/忙闲状态恢复，不重发、不重复气泡。
package dev.yoli.pam.ui

import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class Rc6ReviewR3FirstScreenTest {
    private val cmid = "r3-android-duplicate-0001"
    private val prompt = "帮我生成 2026 AI 年报"

    private fun history() = listOf(
        ChatMsg(cmid, "user", prompt, createdAt = "1", cmid = cmid, firstScreenId = "fs_annual_2026deadbeef"),
        ChatMsg(
            "a-delivered", "assistant", "年度总结已交付。", createdAt = "2",
            presentations = listOf(Presentation("p-annual", "html_widget", Json.parseToJsonElement("""{"annual_report":true,"artifact_id":"art-1","html":"<p>report</p>"}""").jsonObject)),
        ),
    )

    @Test fun duplicateAckCompletedRestoresHistoryEmptyQueueAndIdleBusyWithoutDuplicates() {
        val ack = Json.parseToJsonElement(
            """{"message_id":"$cmid","session_id":"main","duplicate":true,"delivery":"queue","queued":true}""",
        ).jsonObject
        assertTrue(ChatLogic.isDuplicateAck(ack))
        assertFalse(ChatLogic.isDuplicateAck(Json.parseToJsonElement("""{"message_id":"$cmid","session_id":"main"}""").jsonObject))

        val stale = ChatState(
            sessionId = "main", isMain = true, turnActive = true, activity = "working",
            messages = listOf(ChatMsg("local1", "user", prompt, cmid = cmid, firstScreenId = "fs_annual_2026deadbeef", failed = true)),
            queue = listOf(QueuedMsg("local2", prompt, local = true, error = "没发出去", cmid = cmid, firstScreenId = "fs_annual_2026deadbeef")),
        )
        val next = ChatLogic.reconcileDuplicate(stale, cmid, history(), emptyList(), ack.str("session_id"), 1)

        assertEquals("duplicate 不得重发，历史只保留一条用户消息和一条已交付回复", listOf(cmid, "a-delivered"), next.messages.map { it.id })
        assertEquals(1, next.messages.count { it.role == "user" })
        assertEquals(1, next.messages.count { it.role == "assistant" })
        assertEquals("p-annual", next.messages.last().presentations.single().id)
        assertTrue(next.queue.isEmpty())
        assertFalse(next.turnActive)
        assertEquals("idle", next.activity)
        assertEquals("idle", next.busy)
        assertNull(next.turn)
        assertTrue(next.messages.none { ChatLogic.live(it) })
    }

    @Test fun duplicateAckStillQueuedKeepsOneAuthoritativeQueuedRowAndWorkingBusy() {
        val ack = Json.parseToJsonElement(
            """{"message_id":"$cmid","session_id":"main","duplicate":true,"delivery":"queue","queued":true}""",
        ).jsonObject
        val stale = ChatState(
            sessionId = "main", isMain = true, turnActive = true, activity = "working",
            queue = listOf(QueuedMsg("local2", prompt, local = true, error = "没发出去", cmid = cmid)),
        )
        val coreQueue = listOf(QueuedMsg(cmid, prompt))
        val next = ChatLogic.reconcileDuplicate(stale, cmid, emptyList(), coreQueue, "working", 0)

        assertEquals(1, next.queue.size)
        assertEquals(cmid, next.queue.single().id)
        assertFalse(next.queue.single().local)
        assertNull(next.queue.single().error)
        assertTrue(next.messages.isEmpty())
        assertTrue(next.turnActive)
        assertEquals("working", next.busy)
    }

    @Test fun viewModelHandlesDuplicateBeforeNormalAckAndReconcilesThroughHistoryAndStatus() {
        fun source(name: String): String {
            val path = "src/main/java/dev/yoli/pam/ui/$name.kt"
            return (File(path).takeIf { it.exists() } ?: File("app/$path")).readText()
        }
        val vm = source("ChatViewModel")
        assertTrue(vm.contains("r.bool(\"duplicate\") == true"))
        assertTrue(vm.contains("reconcileDuplicateAck("))
        assertTrue(vm.contains("reconcileDuplicate("))
        assertTrue(vm.contains("loadHistory(dropCmid"))
        assertTrue(vm.contains("\"sessions.list\""))
        assertTrue(vm.contains("r.bool(\"queued\") == true && mid != null"))
        // duplicate 成功分支必须在普通 queued 映射之前截走并完成权威对账，且不再次调用 sendRaw / chat.stream。
        val duplicateAt = vm.indexOf("r.bool(\"duplicate\") == true")
        val queueMapAt = vm.indexOf("r.bool(\"queued\") == true && mid != null")
        assertTrue(vm.substring(duplicateAt, duplicateAt + 700).contains("reconcileDuplicateAck("))
        assertTrue(queueMapAt > duplicateAt)
    }
}

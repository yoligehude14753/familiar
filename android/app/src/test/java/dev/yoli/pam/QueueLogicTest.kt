// 排队列表（T-019）：回复进行中哪些消息进排队、Core 列表与本地未 ack 的合并、拖动挪位置、只有附件的行文案、两个渠道的文案齐全。
package dev.yoli.pam

import dev.yoli.pam.net.Uploads
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.QueueLogic
import dev.yoli.pam.ui.QueueLogic.Label
import dev.yoli.pam.ui.QueuedMsg
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import org.w3c.dom.Element
import javax.xml.parsers.DocumentBuilderFactory

class QueueLogicTest {
    private fun att(kind: String) = Uploads.Attachment("f", "a", "", 1, kind, "")

    @Test fun onlyPlainMessagesDuringAReplyQueue() {
        assertTrue(QueueLogic.queues(true, "chat.stream", "顺便看看发票", isGroup = false, hasSession = true, extra = false))
        assertFalse(QueueLogic.queues(false, "chat.stream", "顺便看看发票", false, true, false)) // 没在回复：照常发
        assertFalse(QueueLogic.queues(true, "chat.stream", "/status", false, true, false))     // 斜杠命令照常发
        assertFalse(QueueLogic.queues(true, "chat.stream", "x", isGroup = true, hasSession = true, extra = false))
        assertFalse(QueueLogic.queues(true, "chat.stream", "x", false, hasSession = false, extra = false)) // 新旁聊第一条
        assertFalse(QueueLogic.queues(true, "brief.revise", "x", false, true, extra = true))
    }

    @Test fun parseReadsItemsAndKeepsMissingKeyApart() {
        val o = kotlinx.serialization.json.Json.parseToJsonElement("""{"items":[{"message_id":"u1","text":"一"},{"text":"没 id"}]}""") as JsonObject
        val q = QueueLogic.parse(o, "items") { emptyList() }!!
        assertEquals(listOf("u1"), q.map { it.id })
        assertEquals("一", q[0].text)
        assertNull(QueueLogic.parse(jsonOf("messages" to emptyList<String>()), "queue") { emptyList() }) // 旧 Core 没给 queue：不动本地
    }

    @Test fun mergeTakesCoreAndKeepsUnackedAndFailed() {
        val mine = listOf(QueuedMsg("local1", "a", local = true), QueuedMsg("u1", "b"), QueuedMsg("local2", "c", local = true, error = "x"))
        assertEquals(listOf("u2", "local1", "local2"), QueueLogic.merge(mine, listOf(QueuedMsg("u2", "d"))).map { it.id })
    }

    @Test fun moveCountsPositionAfterRemoval() {
        assertEquals(listOf("b", "c", "a"), QueueLogic.move(listOf("a", "b", "c"), "a", 2))
        assertEquals(listOf("c", "a", "b"), QueueLogic.move(listOf("a", "b", "c"), "c", 0))
        assertEquals(listOf("a", "c", "b"), QueueLogic.move(listOf("a", "b", "c"), "b", 9))
        assertEquals(listOf("a", "b"), QueueLogic.move(listOf("a", "b"), "x", 0))
    }

    @Test fun attachmentOnlyRowsSayHowMany() {
        assertEquals(Label.Images(2), QueueLogic.label(QueuedMsg("u", "", listOf(att("image"), att("image")))))
        assertEquals(Label.Files(2), QueueLogic.label(QueuedMsg("u", " ", listOf(att("image"), att("file")))))
        assertEquals(Label.Text("看这个"), QueueLogic.label(QueuedMsg("u", "看这个", listOf(att("image")))))
    }

    @Test fun editingIsLocalAndDequeueDoesNotDiscardDraft() {
        fun source(name: String): String {
            val path = "src/main/java/dev/yoli/pam/ui/$name.kt"
            return (File(path).takeIf { it.exists() } ?: File("app/$path")).readText()
        }
        val vm = source("ChatViewModel")
        val lifecycle = vm.substringAfter("fun queueEdit(q:").substringBefore("fun queueSave(")
        assertFalse(lifecycle.contains("g.client.request"))
        assertFalse(lifecycle.contains("queueCall("))
        val gone = lifecycle.substringAfter("private fun editingGone()")
        assertFalse(gone.contains("editing = null"))
        assertTrue(gone.contains("editUnavailable = true"))
        assertFalse(vm.contains("\"editing\" to"))
        assertFalse(source("ChatScreen").contains("if (editing == null) { Drafts.put"))
    }

    @Test fun queueSaveCannotClearDraftBeforeAckOrFallThroughToSend() {
        fun source(name: String): String {
            val path = "src/main/java/dev/yoli/pam/ui/$name.kt"
            return (File(path).takeIf { it.exists() } ?: File("app/$path")).readText()
        }
        val composer = source("ChatComposer")
        val save = composer.substringAfter("if (onSaveEdit != null) {\n").substringBefore("val isCmd")
        assertTrue(save.contains("onSaveEdit(now.trim()"))
        assertTrue(save.contains("return"))
        listOf("Uploads.take(", "Uploads.discard(", "setText(", "onSend(").forEach { assertFalse(save.contains(it)) }
        val vm = source("ChatViewModel").substringAfter("fun queueSave(").substringBefore("fun queueToSide(")
        val request = vm.indexOf("g.client.request(\"chat.queue.edit\", params)")
        val clear = vm.indexOf("onSaved()")
        val fail = vm.indexOf("catch (error:")
        assertTrue(request >= 0 && clear > request && fail > clear)
        assertFalse(vm.substring(fail).contains("onSaved()"))
        assertTrue(source("ChatScreen").contains("vm.queueSave(t, a, ::clearEditDraft)"))
    }

    @Test fun queueSaveIsDisabledWhileSavingOrUnavailableAndNeverResumesOffline() {
        val path = "src/main/java/dev/yoli/pam/ui/ChatComposer.kt"
        val composer = (File(path).takeIf { it.exists() } ?: File("app/$path")).readText()
        val send = composer.substringAfter("fun send(mode:").substringBefore("val add =")
        assertTrue(send.contains("if (onSaveEdit != null && (editSaving || editUnavailable)) return"))
        val offline = send.substringAfter("SendGate.Verdict.Offline -> {").substringBefore("if (waitingOnline)")
        assertTrue(offline.contains("if (onSaveEdit != null) { snack.show(tr(R.string.cc_send_offline_kept)); return }"))
        assertTrue(composer.contains("if (onSaveEdit != null && (editSaving || editUnavailable)) RoundIcon(icon, desc, Muse.textTertiary.copy(alpha = 0.5f), false, {})"))
        assertTrue(composer.contains("if (editUnavailable) R.string.q_edit_gone else R.string.q_edit_hint"))
    }

    @Test fun stringsInBothChannels() {
        fun load(dir: String): Map<String, String> {
            val f = File(dir).takeIf { it.exists() } ?: File("app/$dir")
            val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(f).getElementsByTagName("string")
            return (0 until nodes.length).associate { i ->
                val node = nodes.item(i) as Element
                node.getAttribute("name") to node.textContent
            }
        }
        val cn = load("src/main/res/values/strings_queue.xml")
        val en = load("src/global/res/values/strings_queue.xml")
        assertEquals(cn.keys, en.keys)
        assertTrue(cn.isNotEmpty())
        for (k in cn.keys) assertEquals(k, Regex("""%\d+\$[sd]""").findAll(cn[k]!!).map { it.value }.sorted().toList(), Regex("""%\d+\$[sd]""").findAll(en[k]!!).map { it.value }.sorted().toList())
    }
}

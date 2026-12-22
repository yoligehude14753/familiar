// 聊天同步的两条跨端规则：逐条跑共享用例 proto/vectors/chat-history-merge.json（ChatLogic.mergeHistory / QueueLogic.merge）
// 和 chat-turn-end-note.json（ChatLogic.turnEndNote）；web 的 chatSync.test.ts 读同一份文件，所以两端一致。
package dev.yoli.pam

import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.QueueLogic
import dev.yoli.pam.ui.QueuedMsg
import dev.yoli.pam.ui.StatusNote
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.File

class ChatSyncVectorsTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "proto/vectors/chat-history-merge.json").exists() }
    private fun cases(name: String) = Json.parseToJsonElement(File(root, "proto/vectors/$name.json").readText()).jsonObject["cases"]!!.jsonArray.map { it.jsonObject }

    private fun JsonObject.s(key: String): String? = (this[key] as? kotlinx.serialization.json.JsonPrimitive)?.contentOrNull
    private fun JsonObject.b(key: String): Boolean = (this[key] as? kotlinx.serialization.json.JsonPrimitive)?.booleanOrNull == true
    private fun ids(o: JsonObject, key: String) = o[key]?.jsonArray?.map { it.jsonPrimitive.content } ?: emptyList()

    private fun msg(o: JsonObject) = ChatMsg(o.s("id")!!, o.s("role")!!, o.s("text").orEmpty(), streaming = o.b("streaming"), cmid = o.s("cmid"), failed = o.b("failed"))

    @Test fun historyMergeVectors() {
        for (c in cases("chat-history-merge")) {
            val name = c.s("name")!!
            val input = c["input"]!!.jsonObject
            val expect = c["expect"]!!.jsonObject
            if (input.s("fn") == "mergeQueue") {
                fun q(o: JsonObject) = QueuedMsg(o.s("id")!!, o.s("text").orEmpty(), local = o.b("local"), cmid = o.s("cmid"))
                val out = QueueLogic.merge(input["mine"]!!.jsonArray.map { q(it.jsonObject) }, input["core"]!!.jsonArray.map { q(it.jsonObject) })
                assertEquals(name, ids(expect, "ids"), out.map { it.id })
                continue
            }
            val out = ChatLogic.mergeHistory(input["local"]!!.jsonArray.map { msg(it.jsonObject) }, input["page"]!!.jsonArray.map { msg(it.jsonObject) },
                deleted = ids(input, "deleted").toSet())
            assertEquals(name, ids(expect, "ids"), out.map { it.id })
            expect["streaming"]?.jsonObject?.forEach { (id, want) -> assertEquals("$name $id", want.jsonPrimitive.boolean, out.first { it.id == id }.streaming) }
            expect["text"]?.jsonObject?.forEach { (id, want) -> assertEquals("$name $id", want.jsonPrimitive.content, out.first { it.id == id }.text) }
        }
    }

    // 后台回合由 origin 判（同 ChatViewModel 的 QUIET_ORIGINS）；用例里只用到 proactive
    private val quietOrigins = setOf("proactive", "proactive_work", "handoff", "schedule", "subagent", "workflow", "todo")

    @Test fun turnEndNoteVectors() {
        for (c in cases("chat-turn-end-note")) {
            val name = c.s("name")!!
            val input = c["input"]!!.jsonObject
            val expect = c["expect"]!!.jsonObject
            val prior = (input["note"] as? JsonObject)?.let { StatusNote(it.s("kind")!!, it.s("after")!!) }
            val (msgs, note) = ChatLogic.turnEndNote(input["messages"]!!.jsonArray.map { msg(it.jsonObject) }, input.s("status"), input.s("how"),
                quiet = input.s("origin") in quietOrigins, note = prior)
            val want = expect["note"].let { if (it == null || it is JsonNull) null else it.jsonObject.let { o -> o.s("kind") to o.s("after") } }
            assertEquals(name, want, note?.let { it.kind to it.after })
            val marked = msgs.filter { it.status != null }.associate { it.id to it.status }
            assertEquals(name, expect["status"]!!.jsonObject.mapValues { it.value.jsonPrimitive.content }, marked)
        }
    }
}

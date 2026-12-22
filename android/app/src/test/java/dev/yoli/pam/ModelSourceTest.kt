package dev.yoli.pam

import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.FreeEntry
import dev.yoli.pam.ui.ModelSourceLogic
import dev.yoli.pam.ui.PaidAsk
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ModelSourceTest {
    private fun j(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject
    private fun line(o: String, model: String? = null) =
        ModelSourceLogic.line(ModelSourceLogic.parseSource(j(o), model)!!, { "来自 $it" }, "平台模型", "付费")

    @Test
    fun platformReplyNamesPlatform() {
        // 平台和共享背后的模型 id 是内部名，不写（同 web sourceLine）；自己加的来源才带模型名
        assertEquals("来自 平台模型", line("""{"id":"platform","kind":"platform","name":"平台模型","paid":false}""", "qwen3.6-35b"))
        assertEquals("来自 官方免费算力", line("""{"id":"s","kind":"share","name":"官方免费算力","official":true}""", "qwen3"))
        assertEquals("来自 来源A · m-a", line("""{"id":"a","kind":"user","name":"来源A"}""", "m-a"))
    }

    @Test
    fun normalReplyShowsNothingUnderIt() {
        // 回复下面只在没用上本该用的来源（instead_of）时说一句；正常用主力来源什么都不显示，来源只在长按菜单里
        val fmt = { n: String, u: String -> "共享来源「$n」暂时用不了，这条改用「$u」回答" }
        for (o in listOf("""{"id":"platform","kind":"platform","name":"平台模型"}""", """{"id":"u1","kind":"user","name":"DeepSeek","paid":true,"model":"deepseek-chat"}""",
            """{"id":"s","kind":"share","name":"老王"}""", """{"id":"s","kind":"share","name":"老王","instead_of":{"id":"x"}}"""))
            assertNull(ModelSourceLogic.fallbackNote(ModelSourceLogic.parseSource(j(o))!!, fmt, "平台模型"))
    }

    @Test
    fun paidUserSourceIsMarked() {
        assertEquals("来自 DeepSeek · deepseek-chat · 付费", line("""{"id":"u1","kind":"user","name":"DeepSeek","paid":true,"model":"deepseek-chat"}"""))
    }

    @Test
    fun missingSourceIsNull() {
        assertNull(ModelSourceLogic.parseSource(null))
        assertNull(ModelSourceLogic.parseSource(j("""{"name":"x"}""")))
    }

    @Test
    fun paidAskNeedsSourceName() {
        val a = ModelSourceLogic.parseAsk(j("""{"source":{"id":"u1","name":"DeepSeek"},"primary":{"name":"平台模型"},"reason_kind":"upstream_down"}"""))
        assertEquals(PaidAsk("u1", "DeepSeek", "平台模型"), a)
        assertNull(ModelSourceLogic.parseAsk(j("""{"source":{"id":"u1"}}""")))
        assertNull(ModelSourceLogic.parseAsk(null))
    }

    @Test
    fun freeComputeOnIsOneTap() {
        assertEquals(FreeEntry.USE, ModelSourceLogic.freeEntry(j("""{"state":"on","name":"官方免费算力","in_order":false}""")))
        assertEquals(FreeEntry.ADDED, ModelSourceLogic.freeEntry(j("""{"state":"on","in_order":true}""")))
    }

    /** 用户 11-10 21:27 定：本阶段不开放、不展示——关着或 models.list 不带这个字段时整行不画，也没有「即将开放」 */
    @Test
    fun freeComputeOffIsHidden() {
        assertNull(ModelSourceLogic.freeEntry(j("""{"state":"off"}""")))
        assertNull(ModelSourceLogic.freeEntry(null))
    }

    @Test
    fun skippedShareNote() {
        val fmt = { n: String, u: String -> "共享来源「$n」暂时用不了，这条改用「$u」回答" }
        val withNote = ModelSourceLogic.parseSource(j("""{"id":"platform","kind":"platform","name":"平台模型","instead_of":{"id":"s","name":"老王","code":"daily_limit","note":"共享来源「老王」今天的额度用完了，这条改用「平台模型」回答"}}"""))!!
        assertEquals("共享来源「老王」今天的额度用完了，这条改用「平台模型」回答", ModelSourceLogic.fallbackNote(withNote, fmt, "平台模型"))
        val bare = ModelSourceLogic.parseSource(j("""{"id":"d","kind":"user","name":"DeepSeek","instead_of":{"id":"s","name":"老王"}}"""))!!
        assertEquals("共享来源「老王」暂时用不了，这条改用「DeepSeek」回答", ModelSourceLogic.fallbackNote(bare, fmt, "平台模型"))
        assertNull(ModelSourceLogic.fallbackNote(ModelSourceLogic.parseSource(j("""{"id":"d","kind":"user","name":"D"}"""))!!, fmt, "平台模型"))
    }

    @Test
    fun historyReloadKeepsAskAndSource() {
        val ask = PaidAsk("u1", "DeepSeek", "平台模型")
        val src = ModelSourceLogic.parseSource(j("""{"id":"platform","kind":"platform","name":"平台模型"}"""))
        val local = ChatMsg(id = "m1", role = "assistant", text = "半句", status = "failed", failReason = "主力不可用", paidAsk = ask, modelSource = src)
        val fromCore = ChatMsg(id = "m1", role = "assistant", text = "半句", status = "failed")
        val m = ChatLogic.mergeHistory(listOf(local), listOf(fromCore)).single()
        assertEquals(ask, m.paidAsk)
        assertEquals("主力不可用", m.failReason)
        assertEquals(src, m.modelSource)
        // Core 那边已经成功（重试后同 id 不再失败）：不留旧的问话
        val ok = ChatLogic.mergeHistory(listOf(local), listOf(fromCore.copy(status = "done"))).single()
        assertNull(ok.paidAsk)
    }
}

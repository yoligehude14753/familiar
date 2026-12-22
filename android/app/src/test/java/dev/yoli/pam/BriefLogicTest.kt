package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.Assumption
import dev.yoli.pam.ui.BriefEdit
import dev.yoli.pam.ui.BriefLogic
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 任务理解条与「优化」按钮的规则（docs/design/intent.md），与 web/test/brief.test.ts 同一组用例 */
class BriefLogicTest {
    private val raw = jsonOf(
        "kind" to "dev", "goal" to "给博客加 RSS", "deliverables" to listOf("/rss.xml"), "acceptance" to listOf("能被阅读器订阅"), "constraints" to emptyList<String>(),
        "assumptions" to listOf(jsonOf("item" to "条目数", "default" to "最近 20 篇"), jsonOf("item" to "格式", "default" to "RSS 2.0")),
        "question" to null, "revision" to 1, "updated_at" to 1, "by" to "familiar",
    )
    private val b = BriefLogic.parse(raw)!!

    @Test fun parse() {
        assertEquals("给博客加 RSS", b.goal)
        assertEquals(listOf(Assumption("条目数", "最近 20 篇"), Assumption("格式", "RSS 2.0")), b.assumptions)
        assertNull(b.question)
        assertFalse(b.byUser)
        assertNull(BriefLogic.parse(null))
        assertNull(BriefLogic.parse(jsonOf("goal" to " ")))
        assertTrue(BriefLogic.parse(jsonOf("goal" to "x", "by" to "user"))!!.byUser)
    }

    @Test fun noChangeNoRevise() {
        assertNull(BriefLogic.revisePatch(b, BriefLogic.editOf(b)))
        assertNull(BriefLogic.revisePatch(b, BriefLogic.editOf(b).copy(goal = "  给博客加 RSS ", note = "  ")))
        assertNull(BriefLogic.revisePatch(b, BriefEdit("", emptyList(), "")))
    }

    @Test fun onlyChangedFields() {
        assertEquals(jsonOf("goal" to "给博客加 Atom"), BriefLogic.revisePatch(b, BriefEdit("给博客加 Atom", listOf("最近 20 篇", "RSS 2.0"), "")))
        val p = BriefLogic.revisePatch(b, BriefEdit(b.goal, listOf("全部文章", " "), "标题用中文"))!!
        assertEquals(setOf("assumptions", "note"), p.keys)
        val asm = p["assumptions"] as JsonArray
        assertEquals("全部文章", asm[0].jsonObject["default"]!!.jsonPrimitive.content)
        assertEquals("RSS 2.0", asm[1].jsonObject["default"]!!.jsonPrimitive.content) // 空的回落原值
        assertEquals(JsonPrimitive("标题用中文"), p["note"])
    }
}

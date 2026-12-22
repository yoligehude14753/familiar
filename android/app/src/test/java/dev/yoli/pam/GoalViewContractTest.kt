package dev.yoli.pam

import dev.yoli.pam.ui.GoalState
import dev.yoli.pam.ui.GoalViewLogic
import dev.yoli.pam.ui.LastStep
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

/** 目标视图跨端契约：同一组目标 JSON（proto/fixtures/goal_view/goals.json，真实目标 goal_174426dcaae3 的形状 + 长标题 / 已完成 / 只有描述 / 摘要带进展），
 *  Android（ui/GoalViewLogic.kt）推出的状态、一句话标题、摘要、描述折叠、差一步短卡和样例里的 expect 一样；web 的 goalView.test.ts 断言同一份 expect，所以两端一致。
 *  单测里读不到资源值：状态标签按 R.string 的名字去 src/main/res/values 里取中文原文（cn 渠道就是这些字）。 */
class GoalViewContractTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "proto/fixtures/goal_view/goals.json").exists() }
    private val fixture = Json.parseToJsonElement(File(root, "proto/fixtures/goal_view/goals.json").readText()).jsonObject

    private val strings: Map<String, String> by lazy {
        val out = mutableMapOf<String, String>()
        File(root, "android/app/src/main/res/values").listFiles { f -> f.name.endsWith(".xml") }!!.forEach { f ->
            val doc = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(f)
            val nodes = doc.getElementsByTagName("string")
            for (i in 0 until nodes.length) {
                val n = nodes.item(i)
                out[n.attributes.getNamedItem("name").nodeValue] = n.textContent.replace("\\'", "'").replace("\\\"", "\"")
            }
        }
        out
    }
    private val names: Map<Int, String> by lazy { R.string::class.java.fields.associate { it.getInt(null) to it.name } }
    private fun label(res: Int) = strings.getValue(names.getValue(res))

    private fun obj(vararg kv: Pair<String, String>): JsonObject = buildJsonObject { kv.forEach { (k, v) -> put(k, v) } }
    private fun step(state: String, progressState: String? = null, progressLabel: String = "", did: String = "做了 A", where: String = "a/b/c.md（说明）", step: String = "你定", effect: String = "点了会怎样") =
        LastStep(did, where, step, effect, state, progressState, progressLabel)

    @Test fun fixtureHasTheCasesBothClientsCheck() {
        val cases = fixture["cases"]!!.jsonArray.map { it.jsonObject }
        assertTrue(cases.size >= 6)
        assertTrue(cases.map { it["name"]!!.jsonPrimitive.content }.containsAll(listOf("real_waiting", "real_taken_failed", "loop_doing_long_title", "completed_short")))
        assertTrue(cases.all { it.containsKey("expect") })
    }

    @Test fun androidDerivesWhatTheContractSays() {
        val cases = fixture["cases"]!!.jsonArray.map { it.jsonObject }
        assertTrue("契约夹具不能为空", cases.isNotEmpty())
        for (c in cases) {
            val name = c["name"]!!.jsonPrimitive.content
            val g = c["goal"]!!.jsonObject
            val exp = c["expect"]!!.jsonObject
            val title = g["title"]!!.jsonPrimitive.content
            val head = GoalViewLogic.headline(title)
            assertEquals(name, exp["headline"]!!.jsonPrimitive.content, head)
            assertEquals(name, exp["fullTitle"]!!.jsonPrimitive.boolean, head != title)
            val st = GoalViewLogic.goalState(g)
            assertEquals(name, exp["state"]!!.jsonPrimitive.content, st.code)
            assertEquals(name, exp["label"]!!.jsonPrimitive.content, label(st.labelRes))
            assertEquals(name, exp["tone"]!!.jsonPrimitive.content, GoalViewLogic.stateTone(g).code)
            val b = GoalViewLogic.blurb(g)
            assertEquals(name, exp["blurb"]!!.jsonObject["text"]!!.jsonPrimitive.content, b.text)
            assertEquals(name, exp["blurb"]!!.jsonObject["more"]!!.jsonPrimitive.content, b.more)
            val d = GoalViewLogic.descFold(g["description"]?.jsonPrimitive?.content)
            assertEquals(name, exp["desc"]!!.jsonObject["inline"]!!.jsonPrimitive.content, d.inline)
            assertEquals(name, exp["desc"]!!.jsonObject["folded"]!!.jsonPrimitive.boolean, d.folded)
            val want = exp["cards"]!!.jsonArray.map { it.jsonObject }.map { listOf("key", "icon", "title", "status", "tone").map { k -> it[k]!!.jsonPrimitive.content } }
            val got = GoalViewLogic.stepCards(dev.yoli.pam.ui.LoopLogic.of(g)?.lastStep).map { listOf(it.key, it.icon, it.title, it.status, it.tone.code) }
            assertEquals(name, want, got)
        }
    }

    @Test fun realGoalGetsFourShortCardsAndAShortTitle() {
        val g = fixture["cases"]!!.jsonArray.map { it.jsonObject }.first { it["name"]!!.jsonPrimitive.content == "real_waiting" }["goal"]!!.jsonObject
        assertEquals(GoalState.Waiting, GoalViewLogic.goalState(g))
        val headline = GoalViewLogic.headline(g["title"]!!.jsonPrimitive.content)
        assertTrue(headline.isNotBlank())
        assertTrue(GoalViewLogic.widthOf(headline) <= GoalViewLogic.TITLE_EM)
        val cards = GoalViewLogic.stepCards(dev.yoli.pam.ui.LoopLogic.of(g)?.lastStep)
        assertEquals(listOf("did", "where", "step", "effect"), cards.map { it.key })
        cards.forEach { assertTrue("${it.key} 标题太长：${it.title}", GoalViewLogic.widthOf(it.title) <= 19.0) }
        assertTrue(cards.all { it.title.isNotBlank() })
        assertFalse("产物短标题不应包含目录", cards[1].title.contains("/"))
        assertFalse(GoalViewLogic.blurb(g).text.contains("on_track") || GoalViewLogic.blurb(g).more.contains("on_track"))
        assertTrue(GoalViewLogic.descFold(g["description"]!!.jsonPrimitive.content).folded)
    }

    @Test fun oneLineShortStaysCutsAtClauseAndNeverSplitsWords() {
        val o = GoalViewLogic::oneLine
        assertEquals("回收站功能缺口收尾", o("回收站功能缺口收尾", 26.0))
        assertEquals("要不要跑一次真实验证…", o("你定一件事：要不要跑一次真实验证（在你本地跑 test_trash.py），或者直接按这份核对把这件事算完成。", 18.0))
        assertEquals("我在云端复制一份仓库副本跑…", o("我在云端复制一份仓库副本跑 core/tests/test_trash.py 给你看结果", 18.0))
        assertEquals("一二三四五六七八九…", o("一二三四五六七八九十一二三四五六七八九十", 10.0))
        assertEquals("", o("", 10.0))
        assertEquals("", o(null, 10.0))
        assertEquals("a b c", o("  a   b \n c ", 10.0))
    }

    @Test fun cleanMomentumDropsOnlyTheStateTail() {
        assertEquals("验证留给他定。", GoalViewLogic.cleanMomentum("验证留给他定。（on_track）"))
        assertEquals("落后了 (behind) 一点", GoalViewLogic.cleanMomentum("落后了 (behind) 一点 (at_risk)"))
        assertEquals("读到第 5 章（共 8 章）", GoalViewLogic.cleanMomentum("读到第 5 章（共 8 章）"))
        assertEquals("", GoalViewLogic.cleanMomentum(null))
    }

    @Test fun blurbAndDescFold() {
        assertEquals("一句话" to "进展", obj("summary" to "一句话", "momentum" to "进展（on_track）").let { GoalViewLogic.blurb(it) }.let { it.text to it.more })
        assertEquals("同一句" to "", obj("summary" to "同一句", "momentum" to "同一句").let { GoalViewLogic.blurb(it) }.let { it.text to it.more })
        assertEquals("只有进展" to "", obj("momentum" to "只有进展").let { GoalViewLogic.blurb(it) }.let { it.text to it.more })
        assertEquals("第一行" to "", obj("description" to "\n  第一行  \n第二行").let { GoalViewLogic.blurb(it) }.let { it.text to it.more })
        assertEquals("" to "", GoalViewLogic.blurb(JsonObject(emptyMap())).let { it.text to it.more })
        assertEquals("每周日 20:00 整理" to false, GoalViewLogic.descFold("每周日 20:00 整理").let { it.inline to it.folded })
        assertEquals("" to true, GoalViewLogic.descFold("第一行\n第二行").let { it.inline to it.folded })
        assertEquals("" to true, GoalViewLogic.descFold("字".repeat(61)).let { it.inline to it.folded })
        assertEquals("" to false, GoalViewLogic.descFold("  ").let { it.inline to it.folded })
        assertEquals("" to false, GoalViewLogic.descFold(null).let { it.inline to it.folded })
    }

    @Test fun cardsAfterTakingKeepThreeAndFollowCoreProgress() {
        val taken = GoalViewLogic.stepCards(step("taken", "done", "办成了"))
        assertEquals(listOf(listOf("did", "done", "ok"), listOf("where", "ready", "ok"), listOf("step", "text:办成了", "ok")), taken.map { listOf(it.key, it.status, it.tone.code) })
        assertEquals(GoalViewLogic.CardStatus.Text("办成了"), GoalViewLogic.cardStatus(taken[2]))
        assertEquals(GoalViewLogic.CardStatus.Res(R.string.gv_card_working), GoalViewLogic.cardStatus(GoalViewLogic.stepCards(step("taken"))[2]))
        val waiting = GoalViewLogic.stepCards(step("waiting"))
        assertEquals(listOf("did", "where", "step", "effect"), waiting.map { it.key })
        assertEquals("c.md", waiting[1].title)
        assertEquals(listOf("did", "where", "step"), GoalViewLogic.stepCards(step("declined")).map { it.key })
        assertTrue(GoalViewLogic.stepCards(LastStep("", "", "", "", "waiting")).isEmpty())
        assertTrue(GoalViewLogic.stepCards(null).isEmpty())
    }

    @Test fun everyNewStringHasEnglish() {
        val en = File(root, "android/app/src/global/res/values/strings_loop.xml").readText()
        val zh = File(root, "android/app/src/main/res/values/strings_loop.xml").readText()
        val ids = Regex("name=\"(gv_\\w+)\"").findAll(zh).map { it.groupValues[1] }.toList()
        assertTrue(ids.size >= 10)
        ids.forEach { assertTrue(it, en.contains("name=\"$it\"")) }
    }
}

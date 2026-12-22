// 目标页按项目分组的纯逻辑（ui/GoalGroups.kt GoalGroupLogic）：归得出的按整条链分段、同一件大事下面的挨着、归不出的原样留着；
// 「放到哪个项目」的请求参数、改名只发改过的那几层；外加两个渠道 strings_goal_groups.xml 的键与占位符一致。
package dev.yoli.pam

import dev.yoli.pam.ui.GoalGroupLogic
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class GoalGroupLogicTest {
    private fun j(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject
    private val a = """{"node_id":"a","name":"记账应用"}"""
    private val b = """{"node_id":"b","name":"导出功能"}"""
    private val c = """{"node_id":"c","name":"搬家"}"""
    private fun goal(id: String, under: String? = null) = j(if (under != null) "{\"goal_id\":\"$id\",\"under\":$under}" else "{\"goal_id\":\"$id\"}")
    private fun ids(l: List<JsonObject>) = l.map { it["goal_id"].toString().trim('"') }

    @Test fun sortedIntoSectionsByWholeChainAndRestStaysAsIs() {
        val (sections, rest) = GoalGroupLogic.split(listOf(
            goal("1", "[$a,$b]"), goal("2"), goal("3", "[$c]"), goal("4", "[$a]"), goal("5", "[$a,$b]"), goal("6", "null"), goal("7", "[]"),
        ))
        assertEquals(listOf("2", "6", "7"), ids(rest))
        val got = sections.associate { s -> s.chain.joinToString(" › ") { it.name } to ids(s.goals) }
        assertEquals(mapOf("搬家" to listOf("3"), "记账应用" to listOf("4"), "记账应用 › 导出功能" to listOf("1", "5")), got)
        val tops = sections.map { it.chain.first().name }
        assertEquals(tops.indexOf("记账应用") + 1, tops.lastIndexOf("记账应用")) // 同一件大事下面的两段挨着
    }

    @Test fun nothingGroupedMeansNoSections() {
        val (sections, rest) = GoalGroupLogic.split(listOf(goal("1"), goal("2")))
        assertTrue(sections.isEmpty())
        assertEquals(listOf("1", "2"), ids(rest))
    }

    @Test fun sameNameDifferentProjectsAreTwoSections() {
        val (sections, _) = GoalGroupLogic.split(listOf(goal("1", """[{"node_id":"x","name":"同名"}]"""), goal("2", """[{"node_id":"y","name":"同名"}]""")))
        assertEquals(listOf("x", "y"), sections.map { it.key })
    }

    @Test fun chainTextKeepsArrowWithTheNextName() {
        assertEquals("记账应用 ›\u00A0导出功能", GoalGroupLogic.chainText(listOf("记账应用", "导出功能")))
        assertEquals("搬家", GoalGroupLogic.chainText(listOf("搬家")))
        assertEquals("b", GoalGroupLogic.current(goal("1", "[$a,$b]")))
        assertEquals("", GoalGroupLogic.current(goal("2")))
        assertEquals(listOf("记账应用", "导出功能"), GoalGroupLogic.path(j("""{"node_id":"b","name":"导出功能","path":["记账应用","导出功能"]}""")))
        assertEquals(listOf("搬家"), GoalGroupLogic.path(j("""{"node_id":"c","name":"搬家"}""")))
    }

    @Test fun moveParamsForExistingNewAndNone() {
        assertEquals(j("""{"goal_id":"g1","node_id":"a"}"""), GoalGroupLogic.moveParams("g1", "a", ""))
        assertEquals(j("""{"goal_id":"g1","name":"装修"}"""), GoalGroupLogic.moveParams("g1", GoalGroupLogic.NEW, "  装修 "))
        assertNull(GoalGroupLogic.moveParams("g1", GoalGroupLogic.NEW, "   "))
        assertEquals(j("""{"goal_id":"g1"}"""), GoalGroupLogic.moveParams("g1", "", "没用上"))
    }

    @Test fun renameSendsOnlyChangedLevels() {
        val chain = listOf(GoalGroupLogic.Ref("a", "记账应用"), GoalGroupLogic.Ref("b", "导出功能"))
        assertEquals(emptyList<Pair<String, String>>(), GoalGroupLogic.renames(chain, listOf("记账应用", " 导出功能 ")))
        assertEquals(listOf("b" to "导出"), GoalGroupLogic.renames(chain, listOf("记账应用", "导出")))
        assertEquals(listOf("a" to "小账本"), GoalGroupLogic.renames(chain, listOf(" 小账本", "  ")))
    }

    @Test fun stringsExistInBothChannelsWithSamePlaceholders() {
        fun load(dir: String): Map<String, String> {
            val f = File(dir).takeIf { it.isFile } ?: File("app/$dir")
            return Regex("""<string name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL).findAll(f.readText()).associate { it.groupValues[1] to it.groupValues[2] }
        }
        fun ph(s: String) = Regex("""%\d+\$[sd]""").findAll(s).map { it.value }.sorted().toList()
        val cn = load("src/main/res/values/strings_goal_groups.xml")
        val global = load("src/global/res/values/strings_goal_groups.xml")
        assertTrue(cn.isNotEmpty())
        assertEquals(cn.keys, global.keys)
        for ((k, v) in cn) { assertTrue("空：$k", v.isNotBlank() && global[k]!!.isNotBlank()); assertEquals("占位符不一致：$k", ph(v), ph(global[k]!!)) }
    }

    // 聊天里标签链上点一层：去目标页那一组；这一层自己没挂目标就去它下面的第一组；只认整段 id
    @Test fun labelChainTapFindsItsSection() {
        val keys = listOf("a/b", "ab", "c")
        assertEquals(0, GoalGroupLogic.sectionFor(keys, "a/b"))
        assertEquals(0, GoalGroupLogic.sectionFor(keys, "a"))
        assertEquals(2, GoalGroupLogic.sectionFor(keys, "c"))
        assertEquals(-1, GoalGroupLogic.sectionFor(keys, "x"))
        assertEquals(-1, GoalGroupLogic.sectionFor(keys, null))
        assertEquals(-1, GoalGroupLogic.sectionFor(keys, ""))
    }
}

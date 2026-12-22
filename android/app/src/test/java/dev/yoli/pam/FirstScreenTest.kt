// 装完首屏（MVP A3，ui/FirstScreen.kt）：何时画（只在拉到且为空的主聊天）、home.first_screen 回包解析（来源与条数不读）、
// 三条固定入口的文案与顺序、年报 trigger 点选带 first_screen_id 而另两条不带、渲染上限恒为三条（没有「再看几条」的展开）。
package dev.yoli.pam

import dev.yoli.pam.ui.FirstScreenLogic
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class FirstScreenTest {
    private fun obj(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject

    private val ready = obj("""{"state":"ready","total":4,"reading":true,
        "sources":[{"source":"android.notifications","label":"手机通知","observations":3,"reading":false},{"source":"android.sms","label":"短信","observations":0,"reading":true},{"source":"android.calendar","label":"手机日历","observations":1,"reading":false}],
        "starters":[{"id":"annual-2026","kind":"annual_report","text":"帮我生成 2026 AI 年报","prompt":"帮我生成 2026 AI 年报","by":"trigger","source_labels":[],"refs":[]},
                    {"id":"recent-days","kind":"recent_activity","text":"我这几天忙了啥，帮我梳理一下","prompt":"我这几天忙了啥，帮我梳理一下","by":"pick","source_labels":[],"refs":[]},
                    {"id":"remember-me","kind":"memory_review","text":"mili，你记得我什么？","prompt":"mili，你记得我什么？","by":"pick","source_labels":[],"refs":[]},
                    {"id":"overflow","kind":"idea","text":"不应出现在首屏的第四条","prompt":"第四条","by":"pick","source_labels":[],"refs":[]},
                    {"id":"fs_bad","text":""}]}""")

    @Test fun showsOnlyOnLoadedEmptyMainChat() {
        assertTrue(FirstScreenLogic.show(isMain = true, isGroup = false, loaded = true, loadFailed = false, count = 0))
        assertFalse(FirstScreenLogic.show(isMain = true, isGroup = false, loaded = false, loadFailed = false, count = 0)) // 历史还没回来：不闪
        assertFalse(FirstScreenLogic.show(isMain = true, isGroup = false, loaded = true, loadFailed = false, count = 1))
        assertFalse(FirstScreenLogic.show(isMain = false, isGroup = false, loaded = true, loadFailed = false, count = 0))
        assertFalse(FirstScreenLogic.show(isMain = true, isGroup = true, loaded = true, loadFailed = false, count = 0))
        assertFalse(FirstScreenLogic.show(isMain = true, isGroup = false, loaded = true, loadFailed = true, count = 0))
    }

    // Core 的三条固定入口（年报 trigger + 两条 pick）按给的顺序解析；没有文字的示例不画；来源与条数不读
    @Test fun parsesThreeStartersAndIgnoresSourceCounts() {
        val d = FirstScreenLogic.parse(ready)
        assertEquals(listOf("annual-2026", "recent-days", "remember-me", "overflow"), d.starters.map { it.id })
        assertEquals(listOf(
            "帮我生成 2026 AI 年报",
            "我这几天忙了啥，帮我梳理一下",
            "mili，你记得我什么？",
        ), d.starters.take(3).map { it.text })
    }

    // by=trigger（年报）带 first_screen_id（Core 靠它认出专用触发）；另两条 by=pick 就是普通消息
    @Test fun annualReportTriggerSendsFirstScreenIdButOtherTwoPromptsDoNot() {
        val st = FirstScreenLogic.parse(ready).starters
        assertEquals("annual-2026", FirstScreenLogic.runId(st[0]))
        assertNull(FirstScreenLogic.runId(st[1]))
        assertNull(FirstScreenLogic.runId(st[2]))
    }

    // 只有三条、不展开：上限恒为 3，Core 多给（第四条 / 更多灵感）也不画，也没有「再看几条」
    @Test fun firstScreenNeverShowsMoreThanTheThreeSelectedStarters() {
        assertEquals(3, FirstScreenLogic.SHOWN)
        val st = FirstScreenLogic.parse(ready).starters
        assertEquals(listOf("annual-2026", "recent-days", "remember-me"), FirstScreenLogic.shown(st).map { it.id })
        val many = FirstScreenLogic.parse(obj("""{"state":"no_sources","sources":[],"starters":[""" +
            (0 until 8).joinToString(",") { """{"id":"p$it","kind":"idea","text":"灵感 $it","prompt":"灵感 $it","by":"pick"}""" } + """]}""")).starters
        assertEquals(3, FirstScreenLogic.shown(many).size)
    }

    // 进门选项（by=pick）是普通消息
    @Test fun picksRemainOrdinaryPrompts() {
        val st = FirstScreenLogic.parse(obj("""{"state":"no_sources","sources":[],"starters":[{"id":"p0","kind":"idea","text":"灵感 0","prompt":"灵感 0","by":"pick"}]}""")).starters
        assertNull(FirstScreenLogic.runId(st[0]))
    }

    @Test fun parsesFeedDoingCard() {
        assertNull(FirstScreenLogic.parse(ready).doing)                          // 动态关着 / 旧 Core：没有这张卡
        assertNull(FirstScreenLogic.parse(obj("""{"doing":{"state":"odd"}}""")).doing)
        val w = FirstScreenLogic.parse(obj("""{"doing":{"kind":"feed","state":"working","units":[]}}""")).doing!!
        assertEquals("working", w.state)
        val d = FirstScreenLogic.parse(obj("""{"doing":{"kind":"feed","state":"done","units":[{"unit_id":"u1","title":"一条"},{"unit_id":"u2"}]}}""")).doing!!
        assertEquals(listOf("u1" to "一条"), d.units)
        assertTrue(FirstScreenLogic.EVENTS.containsAll(listOf("home.updated", "feed.updated", "workflow.updated")))
        assertTrue(FirstScreenLogic.EVENTS.contains("onboarding.updated")) // 首屏三条跟着引导完成走
    }

    @Test fun greetingByHour() {
        assertEquals(R.string.fs_hi_night, FirstScreenLogic.greeting(3))
        assertEquals(R.string.fs_hi_morning, FirstScreenLogic.greeting(8))
        assertEquals(R.string.fs_hi_noon, FirstScreenLogic.greeting(12))
        assertEquals(R.string.fs_hi_afternoon, FirstScreenLogic.greeting(15))
        assertEquals(R.string.fs_hi_evening, FirstScreenLogic.greeting(21))
    }
}

// 联网步骤（冒烟 M6）：与 web/test/webSteps.test.ts 同一组规则——优先用 Core 的 web、旧 Core 从 args 取，搜索去重、同网址只算一次、
// 失败后又打开成功的不算没打开、页内查找不算来源；实时（工具挂在隐藏工具步上）与刷新后（并到有正文的回复上）归到同一条。
package dev.yoli.pam

import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.ToolCall
import dev.yoli.pam.ui.WebInfo
import dev.yoli.pam.ui.WebSource
import dev.yoli.pam.ui.WebStepLogic
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class WebStepLogicTest {
    private fun t(name: String, status: String, web: WebInfo? = null, args: String? = null) = ToolCall(name + status + web, name, status, args = args, web = web)

    @Test fun parsesCoreWebField() {
        val o = Json.parseToJsonElement("""{"kind":"open","url":"https://a.example/1","title":"A","error":null}""").jsonObject
        assertEquals(WebInfo("open", url = "https://a.example/1", title = "A"), WebStepLogic.parse(o))
        assertNull(WebStepLogic.parse(null))
    }

    @Test fun parsesSources() {
        val o = Json.parseToJsonElement("""{"kind":"search","query":"q","sources":[{"title":"A","url":"https://a.example/1"},{"title":"","url":"https://b.example"},{"title":"x","url":"javascript:1"}]}""").jsonObject
        assertEquals(listOf(WebSource("https://a.example/1", "A"), WebSource("https://b.example")), WebStepLogic.parse(o)!!.sources)
        assertEquals(emptyList<WebSource>(), WebStepLogic.parse(Json.parseToJsonElement("""{"kind":"search","query":"q","sources":[]}""").jsonObject)!!.sources)
        assertNull(WebStepLogic.parse(Json.parseToJsonElement("""{"kind":"search","query":"q"}""").jsonObject)!!.sources) // 旧 Core
    }

    @Test fun summarizeGroupsSourcesByQuery() {
        val src = { n: Int, from: Int -> (from until from + n).map { WebSource("https://s$it.example/p", "T$it") } }
        val w = WebStepLogic.summarize(listOf(
            t("web_search", "running", WebInfo("search", query = "q1")),
            t("web_search", "ok", WebInfo("search", query = "q1", sources = src(4, 0))),
            ToolCall("again", "web_search", "ok", web = WebInfo("search", query = "q1", sources = src(2, 2) + src(2, 4))),
            t("web_search", "ok", WebInfo("search", query = "q2", sources = emptyList())),
            t("web_search", "ok", WebInfo("search", query = "old")),
        ))
        assertEquals(listOf("q1", "q2", "old"), w.searches)
        assertEquals((0..5).map { "T$it" }, w.found["q1"]!!.map { it.title })
        assertEquals(emptyList<WebSource>(), w.found["q2"])
        assertNull(w.found["old"])
        assertEquals(6, w.sourceCount)
    }

    @Test fun stepPrefersWebThenArgs() {
        assertEquals("日本 人口", WebStepLogic.step(t("web_search", "running", WebInfo("search", query = "日本 人口")))!!.query)
        assertEquals("旧版", WebStepLogic.step(t("web_search", "ok", args = "query: 旧版\nmax_results: 5"))!!.query)
        assertEquals("https://a.example/x", WebStepLogic.step(t("web_fetch.open", "ok", args = "url: https://a.example/x"))!!.url)
        assertNull(WebStepLogic.step(t("web_fetch.open", "running", args = "ref: r1"))!!.url)
        assertNull(WebStepLogic.step(t("web_fetch.open", "ok", args = "url: javascript:alert(1)"))!!.url)
        assertEquals("denied", WebStepLogic.step(t("browser.open", "denied", args = "url: https://c.example"))!!.error)
        assertNull(WebStepLogic.step(t("cron.list", "ok")))
        assertEquals("example.com/a/b", WebStepLogic.shortUrl("https://www.example.com/a/b/?q=1"))
        assertEquals("news.example.com", WebStepLogic.host("https://news.example.com/x"))
    }

    @Test fun summarizeDedupes() {
        val w = WebStepLogic.summarize(listOf(
            t("web_search", "ok", WebInfo("search", query = "q1")), t("web_search", "ok", WebInfo("search", query = "q1")),
            t("web_search", "ok", WebInfo("search", query = "q2")),
            t("web_fetch.open", "error", WebInfo("open", url = "https://a.example/1", error = "抓取失败：超时")),
            t("web_fetch.open", "ok", WebInfo("open", url = "https://a.example/1", title = "A")),
            t("web_fetch.open", "ok", WebInfo("open", url = "https://a.example/1")),
            t("web_fetch.open", "error", WebInfo("open", url = "https://b.example/2", error = "抓取失败：403")),
            t("web_fetch.find", "ok", WebInfo("find", url = "https://a.example/1")),
            t("cron.list", "ok"),
        ))
        assertEquals(listOf("q1", "q2"), w.searches)
        assertEquals(listOf("https://a.example/1" to "A"), w.opened.map { it.url to it.title })
        assertEquals(listOf("https://b.example/2"), w.failed.map { it.url })
    }

    @Test fun liveAndHistoryLandOnSameReply() {
        val s = t("web_search", "ok", WebInfo("search", query = "新闻"))
        val o = t("web_fetch.open", "ok", WebInfo("open", url = "https://a.example/1", title = "A 页"))
        val live = listOf(
            ChatMsg("u1", "user", "查新闻"),
            ChatMsg("a1", "assistant", "", tools = listOf(s)), ChatMsg("a2", "assistant", "", tools = listOf(o)),
            ChatMsg("a3", "assistant", "查好了"),
        )
        val hist = listOf(ChatMsg("u1", "user", "查新闻"), ChatMsg("a3", "assistant", "查好了", tools = listOf(s, o)))
        val a = WebStepLogic.toolsByShown(live, ChatLogic::shown)
        val b = WebStepLogic.toolsByShown(hist, ChatLogic::shown)
        assertEquals(setOf("a3"), a.keys)
        assertEquals(WebStepLogic.summarize(a["a3"]!!), WebStepLogic.summarize(b["a3"]!!))
    }
}

// 联网步骤（0.3.9.1 冒烟 M6）：web_search 搜了什么（0.3.9.3 起带搜到的来源）、web_fetch 打开了哪个网址、哪些没打开。与 web lib/webSteps.ts 同规则。
// 数据来自 Core 的 tool_started / tool_completed / chat.history.tools[] 的 web 字段（proto/CONTRACT.md「联网步骤」）；
// 旧 Core 没有 web 时从 args 文本（ChatLogic.argsText 的「key: value」行）里取 query / url。
package dev.yoli.pam.ui

import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject

data class WebSource(val url: String, val title: String? = null)

/** sources：搜索完成后的来源清单（Core 0.3.9.3 起）；旧 Core 不带为 null，带了空清单 = 确实没搜到 */
data class WebInfo(val kind: String, val query: String? = null, val url: String? = null, val title: String? = null, val error: String? = null,
                   val sources: List<WebSource>? = null)

data class WebStep(val kind: String, val status: String, val query: String? = null, val url: String? = null, val title: String? = null, val error: String? = null,
                   val sources: List<WebSource>? = null)

/** found：每个搜索词搜到的来源（同词搜几次合并、网址去重）；Core 没给来源清单的词不在里面 */
data class WebSummary(val searches: List<String>, val opened: List<WebStep>, val failed: List<WebStep>, val found: Map<String, List<WebSource>> = emptyMap()) {
    val empty get() = searches.isEmpty() && opened.isEmpty() && failed.isEmpty()
    /** 去重后的来源总数（不同搜索词搜到同一网址只算一次） */
    val sourceCount get() = found.values.flatten().map { it.url }.toSet().size
}

object WebStepLogic {
    private val SEARCH = setOf("web_search", "browser.search")
    private val OPEN = setOf("web_fetch", "web_fetch.open", "browser.open")
    private val FIND = setOf("web_fetch.find", "web_fetch.cite")

    fun parse(o: JsonObject?): WebInfo? {
        val kind = o?.str("kind") ?: return null
        val sources = (o["sources"] as? JsonArray)?.let { _ -> o.objs("sources").mapNotNull { x -> http(x.str("url"))?.let { WebSource(it, x.str("title")?.takeIf(String::isNotBlank)) } } }
        return WebInfo(kind, o.str("query"), o.str("url"), o.str("title"), o.str("error"), sources)
    }

    private fun http(u: String?) = u?.takeIf { Regex("^https?://", RegexOption.IGNORE_CASE).containsMatchIn(it) }
    private fun arg(args: String?, key: String) = args?.lineSequence()?.firstOrNull { it.startsWith("$key: ") }?.removePrefix("$key: ")?.takeIf { it.isNotBlank() }

    fun step(t: ToolCall): WebStep? {
        val w = t.web
        val kind = w?.kind ?: when (t.name) { in SEARCH -> "search"; in FIND -> "find"; in OPEN -> "open"; else -> return null }
        val query = w?.query ?: if (kind == "search") arg(t.args, "query") else null
        val url = http(w?.url) ?: if (w == null) http(arg(t.args, "url")) else null
        val error = w?.error ?: if (t.status != "ok" && t.status != "running") t.status else null
        return WebStep(kind, t.status, query, url, w?.title, error, w?.sources?.mapNotNull { x -> http(x.url)?.let { x } })
    }

    fun host(u: String): String = Regex("^https?://(www\\.)?([^/?#:]+)", RegexOption.IGNORE_CASE).find(u)?.groupValues?.get(2) ?: ""

    /** 活动行上网址的写法：域名 + 路径（去掉协议、查询串和末尾 /），太长截掉中间 */
    fun shortUrl(u: String, max: Int = 48): String {
        var s = u.replace(Regex("^https?://(www\\.)?", RegexOption.IGNORE_CASE), "").replace(Regex("[?#].*$"), "").trimEnd('/')
        if (s.length > max) s = s.take(max - 13) + "…" + s.takeLast(12)
        return s
    }

    /** 搜索去重；同一网址只算一次，失败后又打开成功的不算没打开；页内查找 / 引用读的是已打开的页，不算来源 */
    fun summarize(tools: List<ToolCall>): WebSummary {
        val searches = mutableListOf<String>()
        val found = LinkedHashMap<String, MutableList<WebSource>>()
        val pages = LinkedHashMap<String, WebStep>()
        var anon = 0
        for (t in tools) {
            val s = step(t) ?: continue
            if (s.kind == "search") {
                val q = s.query ?: continue
                if (q !in searches) searches += q
                val src = s.sources ?: continue
                val list = found.getOrPut(q) { mutableListOf() }
                src.forEach { x -> if (list.none { it.url == x.url }) list += x }
                continue
            }
            if (s.kind != "open") continue
            val key = s.url ?: "#${anon++}"
            val prev = pages[key]
            if (prev == null || (prev.error != null && s.error == null)) pages[key] = s
            else if (s.error == null && prev.title == null && s.title != null) pages[key] = prev.copy(title = s.title)
        }
        return WebSummary(searches, pages.values.filter { it.error == null }, pages.values.filter { it.error != null }, found)
    }

    /** 显示出来的助手消息 → 它前面这一段（上一条显示的消息之后、到它为止）调过的工具。
     *  实时：每一步的工具挂在那一步的（隐藏的）助手消息上；刷新后 chat.history 已并到下一条有正文的回复上，两种都归到同一条 */
    fun toolsByShown(messages: List<ChatMsg>, shown: (ChatMsg) -> Boolean): Map<String, List<ToolCall>> {
        val out = HashMap<String, List<ToolCall>>()
        var acc = emptyList<ToolCall>()
        for (m in messages) {
            if (m.role == "user") { acc = emptyList(); continue }
            if (m.tools.isNotEmpty()) acc = acc + m.tools
            if (shown(m)) { if (acc.isNotEmpty()) out[m.id] = acc; acc = emptyList() }
        }
        return out
    }
}

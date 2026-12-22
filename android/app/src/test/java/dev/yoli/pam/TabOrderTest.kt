// 主栏（TabOrder）：存 Core 跨设备同步（nav.bar.*），本机只缓存 Core 给过的结果、旧本机顺序不当来源；「开关」和「放主栏」分开，最多 5 个、聊天固定、满了不自动挤；抽屉只画主栏，没有「更多」区。
// 另测灵感「显示哪些」子页的分组（visibilityGroups）。
// 运行：./gradlew :app:testCnDebugUnitTest --tests '*TabOrder*'
// 依赖：JUnit，无需设备。
package dev.yoli.pam

import dev.yoli.pam.ui.Tab
import dev.yoli.pam.ui.TabOrder
import dev.yoli.pam.ui.visibilityGroups
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TabOrderTest {
    private val all: (Tab) -> Boolean = { true }
    private fun ids(vararg t: Tab) = t.map { it.id }

    @Test fun defaultIsThreeMainEntries() {
        // D7：主栏锁死聊 / 动态 / 目标三项，「产物」已移进设置
        assertEquals(listOf(Tab.Chat, Tab.Feed, Tab.Goals), TabOrder.bar(null, all).bar)
        assertEquals(listOf("chat", "feed", "goals"), TabOrder.ids(null))
    }

    @Test fun idsMatchWebPageKeys() {
        assertEquals(listOf("chat", "feed", "goals", "artifacts", "memory", "inspiration", "skills", "browser", "workflows"), Tab.entries.map { it.id })
        assertEquals(Tab.Workflows, Tab.byId("workflows"))
        assertTrue(Tab.Browser.opensPage && Tab.Workflows.opensPage && !Tab.Goals.opensPage)
    }

    @Test fun cacheOnlyTrustsCoreResults() {
        // 升级前本机存的顺序（大写枚举名 / @pin 前缀）不当来源
        assertNull(TabOrder.fromCache("Chat,Feed,Goals,Artifacts,Memory"))
        assertNull(TabOrder.fromCache("@pin,Chat,Skills"))
        assertNull(TabOrder.fromCache(null))
        assertEquals(listOf("chat", "memory"), TabOrder.fromCache("@core,memory,memory"))
        assertEquals(listOf("chat", "feed", "future_page"), TabOrder.norm(listOf("feed", "future_page")))
    }

    @Test fun barOnlyPinnedAndOn() {
        val off = setOf(Tab.Goals, Tab.Skills)
        val b = TabOrder.bar(listOf("chat", "goals", "future_page", "memory"), { it !in off })
        assertEquals(listOf(Tab.Chat, Tab.Memory), b.bar)
        assertEquals(listOf("chat", "goals", "future_page", "memory"), b.pinned)
        assertTrue(Tab.Inspiration !in b.bar && Tab.Workflows !in b.bar)
    }

    @Test fun barCappedAtFive() {
        val b = TabOrder.bar(Tab.entries.map { it.id }, all)
        assertEquals(TabOrder.MAX, b.bar.size)
        assertEquals(Tab.entries.take(TabOrder.MAX), b.bar)
    }

    @Test fun pinWhenFullRefusedUnpinFrees() {
        val five = ids(Tab.Chat, Tab.Feed, Tab.Goals, Tab.Artifacts, Tab.Memory)
        assertNull(TabOrder.toggle(five, all, Tab.Inspiration, true))
        val four = TabOrder.toggle(five, all, Tab.Memory, false)!!
        assertEquals(five - "memory" + "inspiration", TabOrder.toggle(four, all, Tab.Inspiration, true))
        assertEquals(five + "inspiration", TabOrder.toggle(five, { it != Tab.Memory }, Tab.Inspiration, true)) // 关着的占位不算数
        assertEquals(listOf("chat", "feed", "goals", "artifacts", "future_page", "skills"), TabOrder.toggle(listOf("chat", "feed", "goals", "artifacts", "future_page"), all, Tab.Skills, true)) // 不认识的不算数
        assertEquals(five, TabOrder.toggle(five, all, Tab.Chat, false))
    }

    @Test fun reorderKeepsHiddenPinnedAtEnd() {
        assertEquals(listOf("memory", "chat", "feed", "inspiration"), TabOrder.reorder(listOf("chat", "inspiration", "feed", "memory"), listOf(Tab.Memory, Tab.Chat, Tab.Feed)))
    }

    @Test fun syncsWithCore() = runBlocking {
        val calls = mutableListOf<Pair<String, JsonObject>>()
        var get: () -> JsonObject = { obj(listOf("chat", "memory"), true) }
        TabOrder.resetForTest({ m, p -> calls += m to p; if (m == "nav.bar.get") get() else obj((p["pinned"] as? JsonArray)?.map { (it as JsonPrimitive).content } ?: listOf("chat", "feed", "goals", "artifacts"), p["pinned"] !is JsonNull) }, this)
        TabOrder.sync()
        assertEquals(listOf("chat", "memory"), TabOrder.state.value)
        TabOrder.applyRemote(obj(listOf("chat", "inspiration"), true)) // 别的设备改了
        assertEquals(listOf("chat", "inspiration"), TabOrder.state.value)
        TabOrder.save(listOf("chat", "feed", "skills")); yield()
        assertEquals(listOf("chat", "feed", "skills"), TabOrder.state.value)
        assertEquals("nav.bar.set", calls.last().first)
        TabOrder.reset(); yield()
        assertNull(TabOrder.state.value)
        assertEquals(JsonNull, calls.last().second["pinned"])
        // 断线：留着
        TabOrder.applyRemote(obj(listOf("chat", "memory"), true))
        get = { throw dev.yoli.pam.net.RpcException("timeout", shown = "timeout") }
        TabOrder.sync()
        assertEquals(listOf("chat", "memory"), TabOrder.state.value)
        // 老 Core：默认，之后改了不发 set
        get = { throw dev.yoli.pam.net.RpcException("unknown_method", shown = "x") }
        TabOrder.sync()
        assertNull(TabOrder.state.value)
        val n = calls.size
        TabOrder.save(listOf("chat", "memory")); yield()
        assertEquals(listOf("chat", "memory"), TabOrder.state.value)
        assertEquals(n, calls.size)
        TabOrder.resetForTest(null, null)
    }

    private fun obj(pinned: List<String>, custom: Boolean) = JsonObject(mapOf("pinned" to JsonArray(pinned.map(::JsonPrimitive)), "custom" to JsonPrimitive(custom)))

    private fun entry(id: String, cat: String?, name: String = id) =
        JsonObject(buildMap { put("id", JsonPrimitive(id)); put("name", JsonPrimitive(name)); if (cat != null) put("market_category", JsonPrimitive(cat)) })

    @Test fun visibilityGroupsByCategoryAndFilters() {
        val es = listOf(entry("a", "写作"), entry("b", "研究"), entry("c", "写作", "Weekly"), entry("d", null))
        val g = visibilityGroups(es, "", "其他")
        assertEquals(listOf("写作", "研究", "其他"), g.map { it.first })
        assertEquals(listOf("a", "c"), g[0].second.map { (it["id"] as JsonPrimitive).content })
        assertEquals(listOf("c"), visibilityGroups(es, "week", "其他").flatMap { it.second }.map { (it["id"] as JsonPrimitive).content })
        assertEquals(listOf("研究"), visibilityGroups(es, "研究", "其他").map { it.first })
    }
}

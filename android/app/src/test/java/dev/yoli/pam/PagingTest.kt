// M20：目标列表和记忆页分页、按需取。
// 目标页请求带 view=lite 和 limit，下一页用上一页的 next_cursor；候选上级查询使用专用接口；记忆页首屏只发一个 memory.page。
package dev.yoli.pam

import dev.yoli.pam.net.GoalPages
import dev.yoli.pam.net.ParentCandidates
import dev.yoli.pam.proto.str
import dev.yoli.pam.ui.MemLogic
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class PagingTest {
    private fun obj(s: String) = Json.parseToJsonElement(s).jsonObject

    @Test fun goalsFirstPageParamsAreLiteWithLimit() {
        assertEquals(obj("""{"view":"lite","limit":50}"""), GoalPages.params())
        assertEquals(obj("""{"status":"completed","view":"lite","limit":50,"cursor":"50"}"""), GoalPages.params(mapOf("status" to "completed"), "50"))
    }

    @Test fun goalsRestPagesFollowNextCursorUntilDone() = runBlocking {
        val calls = mutableListOf<Pair<String, JsonObject>>()
        val pages = mapOf(
            null to """{"goals":[{"goal_id":"a"}],"groups":[{"node_id":"n"}],"next_cursor":"50","total":3}""",
            "50" to """{"goals":[{"goal_id":"b"}],"groups":[],"next_cursor":"100","total":3}""",
            "100" to """{"goals":[{"goal_id":"c"}],"next_cursor":null,"total":3}""")
        val seen = mutableListOf<Int>()
        var first: JsonObject? = null
        val all = GoalPages.loadAll({ m, p -> calls += m to p; obj(pages.getValue(p.str("cursor"))) }, mapOf("source" to "system"), { first = it }, { seen += it.size })
        assertEquals(listOf("a", "b", "c"), all.map { it.str("goal_id") })
        assertEquals(listOf(2, 3), seen)  // 每取到一页就给「到目前为止的全部」
        assertEquals(1, first!!["groups"]!!.let { (it as kotlinx.serialization.json.JsonArray).size })  // groups 取第一页的
        assertEquals(listOf(null, "50", "100"), calls.map { it.second.str("cursor") })
        assertTrue(calls.all { it.first == "goals.list" && it.second.str("view") == "lite" && it.second.str("limit") == "50" && it.second.str("source") == "system" })
    }

    @Test fun goalsFirstPageIsAllNoMoreRequests() = runBlocking {
        var n = 0
        GoalPages.loadAll({ _, _ -> n++; obj("""{"goals":[],"next_cursor":null}""") })
        assertEquals(1, n)
    }

    @Test fun parentCandidatesUsesCoreQueryOnly() = runBlocking {
        val calls = mutableListOf<Pair<String, JsonObject>>()
        val r = ParentCandidates.load({ m, p -> calls += m to p; obj("""{"goals":[{"goal_id":"x","title":"X","status":"active","parent_id":null}]}""") }, "g1")
        assertEquals(listOf("goals.parent_candidates"), calls.map { it.first })
        assertEquals("g1", calls[0].second.str("goal_id"))
        assertEquals(listOf("x"), r.map { it.str("goal_id") })
    }

    @Test fun memoryFirstScreenIsOneRequest() = runBlocking {
        val calls = mutableListOf<Pair<String, JsonObject>>()
        val d = MemLogic.load({ m, p -> calls += m to p
            obj("""{"portrait":{"text":"t","updated_at":1},"count":8,"totals":{"recent":3,"preference":5,"fact":0,"ongoing":0,"boundary":0},
              "sections":[{"key":"recent","items":[{"claim_id":"a","text":"A"}],"groups":[],"total":3,"next_cursor":"1"}],"retracted":[],"changes":[],"unclaimed":null}""") }, null)
        assertEquals(1, calls.size)
        assertEquals("memory.page", calls[0].first)
        assertEquals("""["portrait","recent","changes","retracted","unclaimed"]""", calls[0].second["sections"].toString())
        assertEquals(50, calls[0].second["limit"].toString().toInt())
        assertEquals(listOf("recent"), d.sections.map { it.first })
        assertEquals(8, d.count); assertEquals(5, d.totals["preference"]); assertEquals("1", d.nexts["recent"])
    }

    @Test fun memoryExpandAndMoreMergeSectionsWithoutDupes() = runBlocking {
        val calls = mutableListOf<JsonObject>()
        val first = MemLogic.page(obj("""{"portrait":{"text":"t"},"count":4,"totals":{"recent":1,"preference":3},
            "sections":[{"key":"recent","items":[{"claim_id":"a","text":"A"}],"total":1,"next_cursor":null}]}"""))
        val req: suspend (String, JsonObject) -> JsonObject = { _, p -> calls += p
            if (p["cursor"] == null) obj("""{"sections":[{"key":"preference","items":[{"claim_id":"p1","text":"P1"},{"claim_id":"p2","text":"P2"}],"groups":[],"total":3,"next_cursor":"2"}]}""")
            else obj("""{"sections":[{"key":"preference","items":[{"claim_id":"p3","text":"P3"}],"groups":[],"total":3,"next_cursor":null}]}""") }
        var d = MemLogic.ensure(req, first, "preference")
        assertEquals(listOf("recent", "preference"), d.sections.map { it.first })
        assertEquals("2", d.nexts["preference"])
        assertEquals(d, MemLogic.ensure(req, d, "preference")); assertEquals(1, calls.size)  // 取过的不再取
        d = MemLogic.more(req, d, "preference")
        assertEquals(listOf("p1", "p2", "p3"), d.sections[1].second.map { it.id })
        assertTrue(d.nexts["preference"] == null)
        assertEquals("2", calls[1]["cursor"]!!.toString().trim('"'))
        // 要定位的条目在没取过的节里：先取到
        val d2 = MemLogic.withClaims(req, first, listOf("p3"))
        assertTrue(d2.sections.any { s -> s.second.any { it.id == "p3" } })
    }

    @Test fun memoryRefreshOnlyRefetchesLoadedSections() = runBlocking {
        val calls = mutableListOf<JsonObject>()
        val have = MemLogic.page(obj("""{"count":2,"totals":{"recent":1,"preference":1},"sections":[{"key":"recent","items":[{"claim_id":"a","text":"A"}]}]}"""))
        val withPref = MemLogic.withSection(have, "preference", obj("""{"sections":[{"key":"preference","items":[{"claim_id":"p","text":"P"}],"total":1}]}"""), false)
        MemLogic.load({ _, p -> calls += p; obj("""{"count":2,"totals":{"recent":1,"preference":1},"sections":[{"key":"${p["sections"]!!.toString().let { if (it.contains("preference")) "preference" else "recent" }}","items":[],"total":1}]}""") }, withPref)
        assertEquals(2, calls.size)  // 第一节 + 取过的偏好；没取过的节不重拉
    }
}

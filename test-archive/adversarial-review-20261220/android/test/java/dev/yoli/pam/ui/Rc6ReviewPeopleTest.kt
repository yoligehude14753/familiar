package dev.yoli.pam.ui

import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

/** RC6 W31：人物分页只在旧 Core 明确 unknown_method 时降级；超时/保存失败保留当前页与候选；合并前别名可本地搜。 */
class Rc6ReviewPeopleTest {
    private fun obj(text: String) = Json.parseToJsonElement(text).jsonObject

    private fun homeJson(askId: String = "ps_1", why: String = "Both pages list Ann") = obj(
        """{"circles":{"rows":[],"total":0},"loose":{"rows":[{"kind":"person","slug":"ann","display_name":"Ann"}],"total":1},"folded":true,""" +
            """"ask":[{"pair_id":"$askId","why":"$why","a":{"kind":"person","slug":"ann","display_name":"Ann"},""" +
            """"b":{"kind":"person","slug":"ann-2","display_name":"Ann"}}]}"""
    )

    private fun legacyHome() = PeopleGroupLogic.Home(
        PeopleGroupLogic.Paged(emptyList(), 0),
        PeopleGroupLogic.Paged(listOf(RosterRow("person", "legacy", "Legacy", "", "", "")), 1),
        folded = false,
    )

    @Test fun timedOutPageDoesNotFallBackAndKeepsCurrentAskAfterSaveFailure() = runBlocking {
        val prior = peopleHomeWith("", { homeJson() }, { error("首次首屏不该走旧名单") })
        assertEquals("ps_1", PeopleGroupLogic.askSlot(prior.ask)?.pairId)

        val methods = mutableListOf<String>()
        // 对应 PeopleScreen.answerAsk：先本地 dismissed + pairId，people.same 写失败后 dismissed 复原并 reload。
        var dismissed = setOf("ps_1")
        dismissed = dismissed - "ps_1"
        var thrown: RpcException? = null
        try {
            peopleHomeWith(
                "",
                { methods += "people.page"; throw RpcException("timeout", remote = true) },
                { methods += "people.index"; legacyHome() },
            )
        } catch (e: RpcException) {
            thrown = e
        }

        assertNotNull(thrown)
        assertEquals("timeout", thrown?.code)
        assertEquals(listOf("people.page"), methods) // people.index 可用也不请求
        assertTrue(Loader.keepAfterFailure(listOf(""), listOf(""))) // Loader 保留同一查询词的当前页
        assertNotNull(PeopleGroupLogic.askSlot(prior.ask, dismissed)) // 保存失败回滚后候选不消失
        assertEquals("ps_1", PeopleGroupLogic.askSlot(prior.ask, dismissed)?.pairId)
    }

    @Test fun timeoutOtherErrorsAndCancellationNeverUseLegacyRoster() = runBlocking {
        for (error in listOf(RpcException("timeout", remote = true), RpcException("internal"), IOException("offline"))) {
            val methods = mutableListOf<String>()
            var thrown: Throwable? = null
            try {
                peopleHomeWith(
                    "Ann",
                    { methods += "people.page"; throw error },
                    { methods += "people.index"; legacyHome() },
                )
            } catch (e: Throwable) {
                thrown = e
            }
            assertSame(error, thrown)
            assertEquals(listOf("people.page"), methods)

            val findMethods = mutableListOf<String>()
            var findThrown: Throwable? = null
            try {
                peopleFindWith(
                    "Ann",
                    { findMethods += "people.page"; throw error },
                    { findMethods += "people.index"; emptyList() },
                )
            } catch (e: Throwable) {
                findThrown = e
            }
            assertSame(error, findThrown)
            assertEquals(listOf("people.page"), findMethods)
        }

        val cancelled = CancellationException("leave screen")
        val methods = mutableListOf<String>()
        var thrown: Throwable? = null
        try {
            peopleHomeWith("", { methods += "people.page"; throw cancelled }, { methods += "people.index"; legacyHome() })
        } catch (e: Throwable) {
            thrown = e
        }
        assertSame(cancelled, thrown)
        assertEquals(listOf("people.page"), methods)
    }

    @Test fun onlyExplicitUnknownMethodFallsBackForHomeAndFind() = runBlocking {
        val homeArgs = mutableListOf<String>()
        val home = peopleHomeWith(
            "Ann",
            { throw RpcException("unknown_method") },
            { q -> homeArgs += q; legacyHome() },
        )
        assertEquals(listOf("Ann"), homeArgs)
        assertEquals(listOf("legacy"), home.loose.rows.map { it.slug })

        val findArgs = mutableListOf<String>()
        val rows = peopleFindWith(
            "Ann",
            { throw RpcException("unknown_method") },
            { q -> findArgs += q; listOf(RosterRow("person", "ann", "Ann", "", "", "")) },
        )
        assertEquals(listOf("Ann"), findArgs)
        assertEquals(listOf("ann"), rows.map { it.slug })
    }

    @Test fun mergedAliasIsParsedAndFoundByLegacyLocalSearch() {
        val row = rosterRow(obj("""{"kind":"person","slug":"li-ming","display_name":"Li Ming","nickname":"","first_name":"","summary":"","aliases":["老李","Li Ming"]}"""))
        assertEquals(listOf("老李", "Li Ming"), row.aliases)
        assertTrue(row.searchText.contains("老李"))
        val home = PeopleGroupLogic.fromRoster(listOf(row), emptyMap(), "老李")
        assertEquals(listOf("li-ming"), home.loose.rows.map { it.slug })
        val none = PeopleGroupLogic.fromRoster(listOf(row), emptyMap(), "不存在")
        assertNull(none.loose.rows.firstOrNull())
    }
}

// 设置 › 模型「同时能处理几个请求」（ui/ConcurrencyLogic.kt）：与 web/test/concurrency.test.ts 同一组规则——没改过时说按的是哪个数、
// 降下来时那一句、跟着变的两件事（只有 1 个时不分）、写死的说明不跟着变；旧 Core 不带时不画。
package dev.yoli.pam

import dev.yoli.pam.ui.Conc
import dev.yoli.pam.ui.ConcLine
import dev.yoli.pam.ui.ConcurrencyLogic
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ConcurrencyLogicTest {
    private fun obj(s: String) = Json.parseToJsonElement(s).jsonObject
    private val base = Conc(value = null, auto = null, set = 2, now = 2, why = null)

    @Test fun parsesRowAndOldCoreHasNone() {
        val c = ConcurrencyLogic.parse(obj("""{"concurrency":{"value":null,"auto":8,"set":4,"now":2,"why":"error","min":1,"max":16}}"""))!!
        assertEquals(Conc(null, 8, 4, 2, "error", 1, 16), c)
        assertNull(ConcurrencyLogic.parse(obj("""{"id":"x"}""")))
        assertNull(ConcurrencyLogic.derived(obj("""{"sources":[]}""")))
    }

    @Test fun optionsOneToSixteen() {
        assertEquals((1..16).toList(), ConcurrencyLogic.options(base))
        assertEquals(20, ConcurrencyLogic.options(base.copy(set = 20)).last())
    }

    @Test fun defaultLineOnlyWhenNotSet() {
        assertEquals(ConcLine(R.string.conc_default_fmt, 2), ConcurrencyLogic.defaultLine(base))
        assertEquals(ConcLine(R.string.conc_default_auto_fmt, 4), ConcurrencyLogic.defaultLine(base.copy(auto = 8, set = 4)))
        assertNull(ConcurrencyLogic.defaultLine(base.copy(value = 6, set = 6)))
    }

    @Test fun downLineWhenReduced() {
        assertEquals(ConcLine(R.string.conc_down_error_fmt, 3), ConcurrencyLogic.downLine(base.copy(set = 6, now = 3, why = "error")))
        assertEquals(ConcLine(R.string.conc_down_slow_fmt, 3), ConcurrencyLogic.downLine(base.copy(set = 6, now = 3, why = "slow")))
        assertNull(ConcurrencyLogic.downLine(base.copy(set = 6, now = 6)))
    }

    @Test fun derivedRowsAndFixed() {
        val d = ConcurrencyLogic.derived(obj("""{"concurrency":{"main":"platform","background":3,"friends":1}}"""))!!
        assertEquals("platform", d.main)
        assertEquals(ConcLine(R.string.conc_bg_value_fmt, 3), ConcurrencyLogic.backgroundValue(d))
        assertEquals(ConcLine(R.string.conc_bg_sub), ConcurrencyLogic.backgroundSub(d))
        assertEquals(ConcLine(R.string.conc_friends_value_fmt, 1), ConcurrencyLogic.friendsValue(d))
        assertEquals(ConcLine(R.string.conc_friends_none), ConcurrencyLogic.friendsValue(d.copy(friends = 0)))
        assertEquals(ConcLine(R.string.conc_friends_unlimited), ConcurrencyLogic.friendsValue(d.copy(friends = null)))
        val f = ConcurrencyLogic.derived(obj("""{"concurrency":{"main":"platform","background":4,"friends":1,"fixed":{"background":true,"friends":false}}}"""))!!
        assertTrue(f.bgFixed)
        assertFalse(f.friendsFixed)
        assertEquals(ConcLine(R.string.conc_fixed), ConcurrencyLogic.backgroundSub(f))
        assertEquals(ConcLine(R.string.conc_friends_sub), ConcurrencyLogic.friendsSub(f))
    }

    @Test fun derivedRowsEditableWithFollowBack() {
        val d = ConcurrencyLogic.derived(obj("""{"concurrency":{"main":"platform","background":4,"friends":3,"fixed":{"background":true,"friends":true},"editable":{"background":true,"friends":true},"min":1,"max":16}}"""))!!
        val (bg, fr) = ConcurrencyLogic.rows(d)
        assertEquals(listOf("background", 4, true, true), listOf(bg.key, bg.n, bg.fixed, bg.editable))
        assertEquals(listOf("friends", 3, true, true), listOf(fr.key, fr.n, fr.fixed, fr.editable))
        assertEquals(ConcLine(R.string.conc_fixed), fr.sub)
        assertEquals((1..16).toList(), ConcurrencyLogic.derivedOptions(d, 4))
        assertEquals(20, ConcurrencyLogic.derivedOptions(d, 20).last())
        val none = ConcurrencyLogic.rows(d.copy(friends = 0, friendsFixed = false))[1]
        assertNull(none.n)
        assertEquals(ConcLine(R.string.conc_friends_none), none.value)
        assertFalse(ConcurrencyLogic.rows(d.copy(friendsEditable = false))[1].editable)
        val old = ConcurrencyLogic.derived(obj("""{"concurrency":{"main":"platform","background":3,"friends":1}}"""))!!
        assertFalse(ConcurrencyLogic.rows(old)[0].editable)  // 旧 Core 不带 editable：只显示
    }
}

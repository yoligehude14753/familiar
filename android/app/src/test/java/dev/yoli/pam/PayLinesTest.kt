package dev.yoli.pam

import dev.yoli.pam.ui.LinePick
import dev.yoli.pam.ui.PayLine
import dev.yoli.pam.ui.PayLines
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.long
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/** 手机付款卡逐样商品行：金额重算、keep 生成（CONTRACT approval.decide 的 keep） */
class PayLinesTest {
    // 购物车：牛奶 2 件 ¥59.80、面包 1 件 ¥12.00、原有的猫粮 ¥88.00（默认不勾）；页面合计 ¥159.80，要付 ¥71.80
    private val lines = listOf(
        PayLine("牛奶", "1L", 2, 5980, true),
        PayLine("面包", null, 1, 1200, true),
        PayLine("猫粮", "2kg", 1, 8800, false, "购物车里原有的，不是这次要买的"),
    )
    private val d = PayLines.defaults(lines)

    private fun keepOf(picks: List<LinePick>, l: List<PayLine> = lines) = PayLines.keep(l, picks)?.map { it.jsonObject.let { o -> o["index"]!!.jsonPrimitive.int to o["qty"]?.jsonPrimitive?.int } }

    @Test fun parse() {
        val o = Json.parseToJsonElement("""{"name":"牛奶","spec":null,"qty":2,"subtotal_minor":5980,"keep":false,"note":"购物车里原有的"}""") as JsonObject
        assertEquals(PayLine("牛奶", null, 2, 5980, false, "购物车里原有的"), PayLines.parse(o))
        val bare = Json.parseToJsonElement("""{"name":"x","qty":null,"subtotal_minor":null,"keep":true}""") as JsonObject
        assertEquals(PayLine("x", null, null, null, true, null), PayLines.parse(bare))
    }

    @Test fun defaultsPayCoreAmountAndSendNoKeep() {
        assertEquals(7180L, PayLines.total(lines, d, 7180, 15980))
        assertFalse(PayLines.changed(lines, d))
        assertNull(PayLines.keep(lines, d))
    }

    @Test fun removeAndQty() {
        val noBread = PayLines.toggle(lines, d, 1)
        assertEquals(5980L, PayLines.total(lines, noBread, 7180, 15980))
        assertEquals(listOf(0 to 2), keepOf(noBread))
        // 牛奶 2 → 3：加一件单价 ¥29.90
        val more = PayLines.setQty(lines, d, 0, 3)
        assertEquals(10170L, PayLines.total(lines, more, 7180, 15980))
        assertEquals(8970L, PayLines.subtotal(lines[0], more[0]))
        assertEquals(listOf(0 to 3, 1 to 1), keepOf(more))
        // 勾上原有的猫粮
        val withCat = PayLines.toggle(lines, d, 2)
        assertEquals(15980L, PayLines.total(lines, withCat, 7180, 15980))
        assertEquals(listOf(0 to 2, 1 to 1, 2 to 1), keepOf(withCat))
    }

    @Test fun noPageTotalAddsBackDefaultRemoved() {
        val more = PayLines.setQty(lines, d, 1, 2)
        assertEquals(8380L, PayLines.total(lines, more, 7180, null))
    }

    @Test fun roundsToMinorUnit() {
        val l = listOf(PayLine("三件装", null, 3, 1000, true), PayLine("别的", null, 1, 500, true))
        val p = PayLines.setQty(l, PayLines.defaults(l), 0, 2) // 1000 / 3 × 2 = 666.67
        assertEquals(1167L, PayLines.total(l, p, 1500, null))
        assertEquals(667L, PayLines.subtotal(l[0], p[0]))
    }

    @Test fun qtyClampedAndBackToDefaultIsUnchanged() {
        assertEquals(99, PayLines.setQty(lines, d, 0, 120)[0].qty)
        assertEquals(1, PayLines.setQty(lines, d, 0, 0)[0].qty)
        val back = PayLines.setQty(lines, PayLines.setQty(lines, d, 0, 5), 0, 2)
        assertFalse(PayLines.changed(lines, back))
        assertNull(PayLines.keep(lines, back))
    }

    @Test fun keepsAtLeastOne() {
        val onlyMilk = PayLines.toggle(lines, d, 1)
        assertSame(onlyMilk, PayLines.toggle(lines, onlyMilk, 0))
    }

    @Test fun linesWithoutSubtotalAreLocked() {
        val l = listOf(PayLine("赠品", null, 1, null, true), PayLine("书", null, 2, 4000, true), PayLine("没读到件数", null, null, 900, true))
        val p = PayLines.defaults(l)
        assertSame(p, PayLines.toggle(l, p, 0))
        assertSame(p, PayLines.setQty(l, p, 0, 3))
        assertSame(p, PayLines.setQty(l, p, 2, 3))
        assertFalse(PayLines.canChangeQty(l[2]))
        assertTrue(PayLines.canToggle(l[2]))
        // 去掉没读到件数的那行：keep 只列留下的，件数不明的不带 qty
        val noThird = PayLines.toggle(l, p, 2)
        assertEquals(4000L, PayLines.total(l, noThird, 4900, null))
        val book = PayLines.toggle(l, PayLines.toggle(l, p, 1), 2)
        assertEquals(listOf(0 to 1, 2 to null), keepOf(PayLines.toggle(l, p, 1), l))
        assertEquals(listOf(0 to 1), keepOf(book, l))
    }

    @Test fun removedLineIgnoresQty() {
        val p = PayLines.toggle(lines, PayLines.setQty(lines, d, 1, 4), 1)
        assertSame(p, PayLines.setQty(lines, p, 1, 5))
        assertEquals(5980L, PayLines.total(lines, p, 7180, 15980))
    }

    /** 三端同一份用例 proto/vectors/pay-edited-total.json：改单后合计不按行取整、.5 进位（S16-F2） */
    @Test fun editedTotalSharedVectors() {
        val file = listOf("../proto/vectors/pay-edited-total.json", "../../proto/vectors/pay-edited-total.json", "proto/vectors/pay-edited-total.json")
            .map { java.io.File(it) }.first { it.exists() }
        val doc = Json.parseToJsonElement(file.readText()).jsonObject
        assertEquals("pay-edited-total", doc["rule"]!!.jsonPrimitive.content)
        for (c in doc["cases"]!!.jsonArray) {
            val o = c.jsonObject
            val input = o["input"]!!.jsonObject
            val ls = input["lines"]!!.jsonArray.map { l -> PayLine("x", null, l.jsonObject["qty"]!!.jsonPrimitive.int, l.jsonObject["subtotal_minor"]!!.jsonPrimitive.long, true) }
            val kept = input["keep"]!!.jsonArray.associate { k -> k.jsonObject["index"]!!.jsonPrimitive.int to k.jsonObject["qty"]!!.jsonPrimitive.int }
            val picks = ls.mapIndexed { i, l -> LinePick(kept.containsKey(i), kept[i] ?: l.qty) }
            assertEquals(o["name"]!!.jsonPrimitive.content, o["expect"]!!.jsonPrimitive.long,
                PayLines.total(ls, picks, null, input["page_total_minor"]!!.jsonPrimitive.long))
        }
    }
}

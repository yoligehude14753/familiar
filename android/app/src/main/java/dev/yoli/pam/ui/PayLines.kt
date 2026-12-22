// 手机付款卡的逐样商品行（CONTRACT approval.decide 的 keep）：解析、按勾选与件数重算要付金额、生成 keep。纯逻辑，便于单测。
package dev.yoli.pam.ui

import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

data class PayLine(val name: String, val spec: String? = null, val qty: Int? = null, val subtotalMinor: Long? = null, val keep: Boolean = true, val note: String? = null)

/** 一行当前的选择：留不留、几件（qty 为 null = Core 没读到件数） */
data class LinePick(val keep: Boolean, val qty: Int?)

object PayLines {
    const val MIN_QTY = 1
    const val MAX_QTY = 99

    fun parse(o: JsonObject) = PayLine(
        name = o.str("name").orEmpty(), spec = o.str("spec")?.takeIf { it.isNotBlank() },
        qty = o.long("qty")?.toInt()?.takeIf { it > 0 }, subtotalMinor = o.long("subtotal_minor"),
        keep = o.bool("keep") != false, note = o.str("note")?.takeIf { it.isNotBlank() },
    )

    fun defaults(lines: List<PayLine>) = lines.map { LinePick(it.keep, it.qty) }

    /** 没有小计的行算不出金额变化，Core 也不收对它的改动 */
    fun canToggle(l: PayLine) = l.subtotalMinor != null
    fun canChangeQty(l: PayLine) = l.subtotalMinor != null && l.qty != null

    /** 点勾选；去掉后一样不剩时不动 */
    fun toggle(lines: List<PayLine>, picks: List<LinePick>, i: Int): List<LinePick> {
        if (!canToggle(lines[i])) return picks
        val next = picks.toMutableList().also { it[i] = it[i].copy(keep = !it[i].keep) }
        return if (next.none { it.keep }) picks else next
    }

    fun setQty(lines: List<PayLine>, picks: List<LinePick>, i: Int, qty: Int): List<LinePick> {
        if (!canChangeQty(lines[i]) || !picks[i].keep) return picks
        return picks.toMutableList().also { it[i] = it[i].copy(qty = qty.coerceIn(MIN_QTY, MAX_QTY)) }
    }

    fun changed(lines: List<PayLine>, picks: List<LinePick>): Boolean =
        lines.indices.any { i -> picks[i].keep != lines[i].keep || (picks[i].keep && picks[i].qty != lines[i].qty) }

    /** 没改时就是 Core 的 amount_minor；改过 = 页面合计（没给就用 amount_minor 加回默认去掉那几行的小计）− 去掉那几样的小计 ± 改动件数 × 单价，四舍五入到最小货币单位 */
    fun total(lines: List<PayLine>, picks: List<LinePick>, amountMinor: Long?, pageTotalMinor: Long?): Long? {
        if (amountMinor != null && !changed(lines, picks)) return amountMinor
        val base = pageTotalMinor ?: amountMinor?.let { a -> a + lines.filter { !it.keep }.sumOf { it.subtotalMinor ?: 0L } } ?: return null
        var t = base.toDouble()
        lines.forEachIndexed { i, l ->
            val sub = l.subtotalMinor ?: return@forEachIndexed
            val p = picks[i]
            if (!p.keep) t -= sub
            else if (l.qty != null && p.qty != null && p.qty != l.qty) t += (p.qty - l.qty).toDouble() * sub / l.qty
        }
        return Math.round(t)
    }

    /** 这一行按当前件数的小计（件数没改就是 Core 给的） */
    fun subtotal(l: PayLine, p: LinePick): Long? {
        val sub = l.subtotalMinor ?: return null
        if (l.qty == null || p.qty == null || p.qty == l.qty) return sub
        return Math.round(sub.toDouble() * p.qty / l.qty)
    }

    /** 批准时带的 keep：和默认一样时 null（照旧只发 allow_once）；只列留下的行，件数没读到的不带 qty */
    fun keep(lines: List<PayLine>, picks: List<LinePick>): JsonArray? {
        if (!changed(lines, picks)) return null
        return buildJsonArray {
            picks.forEachIndexed { i, p ->
                if (p.keep) add(buildJsonObject { put("index", i); p.qty?.let { put("qty", it) } })
            }
        }
    }
}

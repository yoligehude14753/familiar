package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

// 付款卡要显示的文字（MEITUAN-RUN-1824 第 6 条：两端卡片信息一致）：卡名、顶上提示、逐行（Core card.rows 拼好）、批后状态。
// 和 web lib/payCard.ts 同一套规则；跨端契约样例 proto/fixtures/approval_cards/cards.json（test PayCardContractTest）。
// 纯函数：文案给资源 id + 参数（单测里读不到资源值，由测试按 res/values 解析），ApprovalCardView 用 Txt.text() 取字。

/** 付款卡一行：key = items / amount / address / eta / charge / page_total / shop / count / field；warn：没读到，要用户在手机上核对；note：行下的小字 */
data class PayRow(val key: String, val label: String, val value: String, val warn: Boolean = false, val note: String? = null) {
    companion object {
        fun parse(o: JsonObject) = PayRow(o.str("key").orEmpty(), o.str("label").orEmpty(), o.str("value").orEmpty(), o.str("tone") == "warn", o.str("note")?.takeIf { it.isNotBlank() })
    }
}

/** 一段字：资源 id + 参数，或现成的字（Core 给的） */
data class Txt(val res: Int? = null, val args: List<String> = emptyList(), val raw: String? = null) {
    fun text(): String = raw ?: dev.yoli.pam.tr(res!!, *args.toTypedArray())
}

data class PayRowView(val key: String, val label: Txt, val value: String, val warn: Boolean, val note: String?)
data class PayCardModel(val cat: Txt, val head: Txt, val notice: Txt?, val rows: List<PayRowView>, val lines: List<String>, val status: Txt?)

object PayCardView {
    /** 行标签按 key 换成界面语言；认不出的 key 照 Core 给的 label */
    fun label(r: PayRow): Txt = when (r.key) {
        "items" -> Txt(R.string.apr_f_items)
        "amount" -> Txt(R.string.apr_row_amount)
        "address" -> Txt(R.string.apr_row_address)
        "eta" -> Txt(R.string.apr_row_eta)
        "charge" -> Txt(R.string.apr_row_charge)
        "page_total" -> Txt(R.string.apr_row_page_total)
        "shop" -> Txt(R.string.apr_row_shop)
        "count" -> Txt(R.string.apr_row_count)
        else -> Txt(raw = r.label)
    }

    /** 老 Core 没给 rows 时按原来的字段拼（商品 / 金额 / fields），不猜地址时效 */
    private fun legacy(c: ApprovalCard, sep: String): List<PayRow> {
        val out = mutableListOf<PayRow>()
        if (c.items.isNotEmpty() && c.screenshotUrl == null) out += PayRow("items", "", c.items.joinToString(sep), note = if (c.itemsPartial) dev.yoli.pam.tr(R.string.apr_items_partial) else null)
        money(c.amountMinor, c.currency, c.amount).takeIf { it.isNotBlank() }?.let { out += PayRow("amount", "", it) }
        c.fields.forEach { (k, v) -> if (v.isNotBlank()) out += PayRow("field", k, v, warn = c.amountMissing && k == "金额") }
        return out
    }

    fun of(a: Approval, name: String): PayCardModel {
        val c = a.card
        val m = c.domain.ifBlank { c.merchant }
        val s = PayStage.of(c.stage)
        val rows = (c.rows ?: legacy(c, dev.yoli.pam.tr(R.string.apr_sep))).map { PayRowView(it.key, label(it), it.value, it.warn, it.note) }
        val status = when (a.status) { "approved" -> Txt(s.allowed); "denied" -> Txt(s.denied); "timed_out" -> Txt(s.expired); else -> null }
        val showPhoneNotice = c.reviewOn == "phone" && !(c.itemsPartial && rows.any { it.key == "items" })
        return PayCardModel(Txt(s.cat), if (m.isNotBlank()) Txt(s.head, listOf(name, m)) else Txt(s.headAny, listOf(name)),
            if (showPhoneNotice) Txt(R.string.apr_pay_note_phone) else null, rows, c.lines.map { it.name }, status)
    }

    fun rowsOf(c: JsonObject): List<PayRow>? = (c["rows"] as? kotlinx.serialization.json.JsonArray)?.mapNotNull { (it as? JsonObject)?.let(PayRow::parse) }
    fun reviewOnOf(c: JsonObject): String? = c.str("review_on")?.takeIf { it == "phone" || it == "site" }
}

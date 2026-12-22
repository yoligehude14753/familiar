// 「主动消息」设置页 T-205 的纯逻辑（原型 G57–G63）：从哪些地方主动的六个来源开关、「你说过不要的事」每行的灰字和撤回后的提示。
// 和 web lib/proactiveText.ts（visibleSources / dontMeta / withdrawnToast）同一套规则；文字只给 R.string + 参数（Txt），单测按资源名取原文。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject
import java.time.ZoneId
import java.util.Locale

data class ProSource(val key: String, val enabled: Boolean)

/** scope：kind = 这一类（这类事以后不用管、👎、按类说的），one = 只这一件；at / until 毫秒，until null = 不到期 */
data class ProDontRow(val id: String, val what: String, val scope: String, val said: String, val type: String, val at: Long?, val until: Long?)

object ProDont {
    /** 来源键 → 名字；顺序同 Core。Android 读得到别人发来的消息，六个都显示（iPhone 才不显示那一行） */
    val SOURCES = linkedMapOf(
        "message" to R.string.pnt_src_message, "order" to R.string.pnt_src_order, "file" to R.string.pnt_src_file,
        "photo" to R.string.pnt_src_photo, "calendar" to R.string.pnt_src_calendar, "outside" to R.string.pnt_src_outside,
    )

    fun sources(j: JsonObject): List<ProSource> =
        j.objs("sources").mapNotNull { s -> s.str("key")?.takeIf { it in SOURCES }?.let { ProSource(it, s.bool("enabled") ?: true) } }

    /** 旧 Core 没有 dont 字段 → null（整节不显示）；有字段但空 → 空表（显示空态） */
    fun rows(j: JsonObject): List<ProDontRow>? {
        if (!j.containsKey("dont")) return null
        return j.objs("dont").mapNotNull { r ->
            val id = r.str("id") ?: return@mapNotNull null
            ProDontRow(id, r.str("what") ?: "", r.str("scope") ?: "one", r.str("said") ?: "", r.str("type") ?: "", r.long("at"), r.long("until"))
        }
    }

    /** 第一行：这一类 / 只这一件 · 哪天说的 · 到哪天；第二行：他当时的话（👎 写「点了 👎」），没有就 null */
    fun meta(r: ProDontRow, loc: Locale = dev.yoli.pam.L.locale(), zone: ZoneId = ZoneId.systemDefault(), now: Long = System.currentTimeMillis()): Pair<List<Txt>, Txt?> {
        val parts = mutableListOf(Txt(if (r.scope == "kind") R.string.pnt_scope_kind else R.string.pnt_scope_one))
        r.at?.let { parts += Txt(raw = ForgetCard.mdDay(it, loc, zone, now)) }
        r.until?.let { parts += Txt(R.string.pnt_until_fmt, listOf(ForgetCard.mdDay(it, loc, zone, now))) }
        val said = when {
            r.said == "👎" -> Txt(R.string.pnt_thumbs)
            r.said.isNotBlank() -> Txt(R.string.pnt_said_fmt, listOf(r.said))
            else -> null
        }
        return parts to said
    }

    fun withdrawn(r: ProDontRow) = Txt(R.string.pnt_withdrawn_fmt, listOf(r.what))
}

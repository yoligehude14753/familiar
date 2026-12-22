// 模型来源在聊天和设置里的显示（MVP A1，同 web lib/modelSource.ts）：回复下面默认不标来源，只有没用上本该用的来源时说一句（fallbackNote）；用了哪个来源在长按菜单里一行（line）；主力不可用、被拦在付费来源前时的「换 / 不换」；
// 官方免费算力入口开着一点即用、关着（默认）不展示。字段见 proto/CONTRACT.md「实际来源」「付费来源闸门」、models.free_compute.get。纯逻辑，文案由调用方传入。
package dev.yoli.pam.ui

import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

/** 排在前面的朋友的共享没用上、这条换了来源答：note 是 Core 按界面语言写好的一句话 */
data class InsteadOf(val id: String, val name: String, val code: String? = null, val note: String? = null)

data class ModelSource(val id: String, val kind: String, val name: String, val paid: Boolean = false, val official: Boolean = false, val model: String? = null,
                       val insteadOf: InsteadOf? = null)

data class PaidAsk(val sourceId: String, val sourceName: String, val primaryName: String? = null)

/** 用户消息上记着的这一轮失败（chat.history 的 turn_error）：Core 给的说明、原始错误、「换 / 不换」（用户选过就不带） */
data class TurnError(val reason: String, val detail: String? = null, val ask: PaidAsk? = null)

/** 金额（Core 按公开价估的「约」）：amount + CNY / USD */
data class Money(val amount: Double, val currency: String)

/** 后台也用付费 key（T-066，CONTRACT models.bg_paid.get）：开关、每日上限、今天后台在付费 key 上用了多少、约多少钱、到没到上限（off / cap） */
data class BgPaid(val on: Boolean, val asked: Boolean, val cap: Long, val capDefault: Long, val today: Long, val cost: Money? = null, val capCost: Money? = null, val held: String? = null)

enum class FreeEntry { USE, ADDED }

object ModelSourceLogic {
    val POLICIES = listOf("ask", "allow", "never")

    /** delta.message_done / chat.history 的 model_source（message_done 的上游模型名在外层 model） */
    fun parseSource(o: JsonObject?, model: String? = null): ModelSource? {
        val id = o?.str("id") ?: return null
        val alt = o.obj("instead_of")?.let { a -> a.str("name")?.takeIf { it.isNotEmpty() }?.let { InsteadOf(a.str("id").orEmpty(), it, a.str("code"), a.str("note")) } }
        return ModelSource(id, o.str("kind") ?: "user", o.str("name").orEmpty(), o.bool("paid") == true, o.bool("official") == true,
            o.str("model") ?: model?.takeIf { it.isNotEmpty() }, alt)
    }

    /** 「共享来源「老王」今天的额度用完了，这条改用「平台模型」回答」；Core 没给说明时用 fallback(共享名, 实际来源名)；没换来源 null */
    fun fallbackNote(s: ModelSource, fallback: (String, String) -> String, platformName: String): String? {
        val a = s.insteadOf ?: return null
        return a.note?.takeIf { it.isNotEmpty() } ?: fallback(a.name, if (s.kind == "platform") platformName else s.name)
    }

    /** delta.turn_done / chat.history 的 paid_ask：要有被拦下的来源名字才算 */
    fun parseAsk(o: JsonObject?): PaidAsk? {
        val s = o?.obj("source") ?: return null
        val name = s.str("name")?.takeIf { it.isNotEmpty() } ?: return null
        return PaidAsk(s.str("id").orEmpty(), name, o.obj("primary")?.str("name"))
    }

    /** 长按菜单里那一行：「来自 DeepSeek · deepseek-chat · 付费」；平台组用 platformName。模型名只给用户自己加的来源写：
     *  平台和共享算力背后的模型 id 是内部名，用户看不懂（同 web sourceLine，bugs-0.3.9.2 N14） */
    fun line(s: ModelSource, from: (String) -> String, platformName: String, paidWord: String): String =
        listOfNotNull(from(if (s.kind == "platform") platformName else s.name), s.model?.takeIf { s.kind == "user" && it.isNotEmpty() }, if (s.paid) paidWord else null).joinToString(" · ")

    fun parseTurnError(o: JsonObject?): TurnError? {
        val msg = o?.str("message")?.takeIf { it.isNotBlank() } ?: return null
        return TurnError(msg, o.str("detail")?.takeIf { it.isNotBlank() }, parseAsk(o.obj("paid_ask")))
    }

    private fun money(o: JsonObject?): Money? {
        val a = (o?.get("amount") as? kotlinx.serialization.json.JsonPrimitive)?.content?.toDoubleOrNull() ?: return null
        return Money(a, o.str("currency")?.takeIf { it.isNotBlank() } ?: return null)
    }

    fun parseBgPaid(o: JsonObject?): BgPaid? {
        o ?: return null
        return BgPaid(o.bool("on") == true, o.bool("asked") == true, o.long("cap") ?: 0L, o.long("cap_default") ?: 0L, o.long("today") ?: 0L,
            money(o.obj("cost")), money(o.obj("cap_cost")), o.str("held")?.takeIf { it.isNotBlank() })
    }

    /** 「约 ¥0.25」/「about $0.40」（同 web lib/bgPaid money）；没有金额 null */
    fun moneyText(m: Money?, en: Boolean): String? {
        m ?: return null
        val sym = when (m.currency) { "CNY" -> "¥"; "USD" -> "$"; else -> m.currency + " " }
        val n = if (m.amount >= 100) "%.0f".format(java.util.Locale.ROOT, m.amount) else "%.2f".format(java.util.Locale.ROOT, m.amount)
        return (if (en) "about " else "约 ") + sym + n
    }

    /** 官方免费算力入口：开着可点「一键使用」，已加入不再点；关着（默认，或旧 Core 没这个字段）返回 null，整行不画、不写「即将开放」 */
    fun freeEntry(fc: JsonObject?): FreeEntry? = when {
        fc?.str("state") != "on" -> null
        fc?.bool("in_order") == true -> FreeEntry.ADDED
        else -> FreeEntry.USE
    }
}

// 心情（表情回应）与引用的客户端常量和纯函数（B:react-ui，specs/agent-react-ui.md RU-E1 RU-E2 RU-Q3 RU-C1 RU-M4）
// 快捷 6 个照 Muse；完整选择器数据与 web web/src/lib/reactions.ts 同一份，core/tests/test_reactions_ui.py 比对。改这里要同时改 web
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import kotlinx.serialization.json.JsonObject
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

/** tone：这个表情的落地动画色组（red / yellow / blue / accent），Core 给（reactions[].tone）；没有（旧 Core、乐观更新找不到）按默认色 */
data class Reaction(val by: String, val emoji: String, val tone: String? = null)
/** 引用目标：messageId 为 null 时是旧格式（正文「> …」），不可点；role 为 null 时不写眉标 */
/** deleted = 被引用的那条不在了（reply_to.missing 或收到 message.deleted），不可点；unavailable = 行还在但不可见（missing 而没有 deleted）：写「原消息不可用」，否则写「消息已删除」 */
data class MsgQuote(val messageId: String?, val role: String?, val text: String, val deleted: Boolean = false, val presentationId: String? = null, val unavailable: Boolean = false)

object Reactions {
    /** Muse 的 6 个；Core 没下发托盘（旧版、未连上）时兜底 */
    val QUICK = listOf("👍", "❤️", "😂", "😮", "😢", "🙏")
    /** 快捷心情以 core.status.reactions.tray 为准（按 policy 下发，CONTRACT）；on = features.reactions，false 时不出心情入口 */
    var tray by androidx.compose.runtime.mutableStateOf(QUICK)
    var on by androidx.compose.runtime.mutableStateOf(true)
    /** 托盘里每个表情的色组（core.status.reactions.tones）：点托盘表情当场做动画用 */
    var tones by androidx.compose.runtime.mutableStateOf<Map<String, String>>(emptyMap())
    fun applyStatus(s: JsonObject?) {
        if (s == null) return
        val t = ((s["reactions"] as? JsonObject)?.get("tray") as? kotlinx.serialization.json.JsonArray).orEmpty()
            .mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.takeIf { p -> p.isString }?.content?.takeIf(String::isNotBlank) }
        tray = t.ifEmpty { QUICK }
        tones = ((s["reactions"] as? JsonObject)?.get("tones") as? JsonObject)?.mapNotNull { (k, v) -> (v as? kotlinx.serialization.json.JsonPrimitive)?.takeIf { it.isString }?.content?.let { k to it } }?.toMap().orEmpty()
        on = (s["features"] as? JsonObject)?.get("reactions")?.toString() != "false"
    }
    /** 快捷按钮的无障碍名：6 个有专名，policy 加的其余表情读「留下心情{e}」 */
    fun quickName(e: String) = QUICK_NAMES[e] ?: tr(R.string.react_with, e)
    val QUICK_NAMES get() = mapOf(
        "👍" to tr(R.string.react_thumbs), "❤️" to tr(R.string.react_heart), "😂" to tr(R.string.react_laugh),
        "😮" to tr(R.string.react_wow), "😢" to tr(R.string.react_sad), "🙏" to tr(R.string.react_pray),
    )

    /** 一个码位 + 可选 U+FE0F（数据里只放单码位 emoji） */
    fun split(s: String): List<String> {
        val out = ArrayList<String>()
        var i = 0
        while (i < s.length) {
            val cp = s.codePointAt(i); var j = i + Character.charCount(cp)
            if (j < s.length && s[j] == '️') j++
            out += s.substring(i, j); i = j
        }
        return out
    }

    data class Category(val id: String, val icon: String, val emojis: List<String>)

    // EMOJI-DATA-START（两端同一份；改动后跑 core/tests/test_reactions_ui.py）
    val CATEGORIES = listOf(
        Category(id = "smileys", icon = "😀", emojis = split("😀😃😄😁😆😅🤣😂🙂🙃😉😊😇🥰😍🤩😘😗😚😙😋😛😜🤪😝🤑🤗🤭🤫🤔🤐🤨😐😑😶😏😒🙄😬🤥😌😔😪🤤😴😷🤒🤕🤢🤮🤧🥵🥶🥴😵🤯🤠🥳😎🤓🧐😕😟🙁😮😯😲😳🥺😦😧😨😰😥😢😭😱😖😣😞😓😩😫🥱😤😡😠🤬😈👿💀💩🤡👻👽🤖😺😸😹😻😼😽🙀😿😾🙈🙉🙊👶🧒👦👧🧑👨👩🧓👴👵")),
        Category(id = "gestures", icon = "👍", emojis = split("👋🤚🖐️✋🖖👌🤌🤏✌️🤞🤟🤘🤙👈👉👆👇☝️👍👎✊👊🤛🤜👏🙌👐🤲🤝🙏✍️💅🤳💪🦾👂👃🧠👀👁️👅👄")),
        Category(id = "hearts", icon = "❤️", emojis = split("❤️🧡💛💚💙💜🖤🤍🤎💔❣️💕💞💓💗💖💘💝💟💌💋😻")),
        Category(id = "animals", icon = "🐶", emojis = split("🐶🐱🐭🐹🐰🦊🐻🐼🐨🐯🦁🐮🐷🐸🐵🐔🐧🐦🐤🦆🦅🦉🐺🐴🦄🐝🐛🦋🐌🐞🐢🐍🐙🦀🐠🐬🐳🦈🌸🌷🌹🌻🌼🌱🌲🍀🍁🍂🌈🌙⭐🔥💧🌊")),
        Category(id = "food", icon = "🍎", emojis = split("🍏🍎🍐🍊🍋🍌🍉🍇🍓🍈🍒🍑🥭🍍🥥🥝🍅🥑🥦🥕🌽🌶️🥔🍞🥐🧀🥚🍳🥞🥓🍗🍖🌭🍔🍟🍕🥪🌮🍜🍝🍣🍱🍤🍙🍚🍰🎂🧁🍦🍩🍪🍫🍬🍿☕🍵🥤🍺🍷🥂")),
        Category(id = "activities", icon = "⚽", emojis = split("⚽🏀🏈⚾🎾🏐🏉🎱🏓🏸🥊🎯⛳🎣🎿🏂🏋️🚴🏊🧘🏆🥇🎮🎲🧩🎨🎬🎤🎧🎸🎹🥁🎉🎊🎁🎈")),
        Category(id = "travel", icon = "✈️", emojis = split("🚗🚕🚌🚓🚑🚒🚲🛵🚄🚇✈️🚀🛸🚢⛵🏠🏢🏥🏫🏰🗼🗽⛰️🏔️🏖️🏝️🌋🌅🌃🎡🗺️🧭")),
        Category(id = "symbols", icon = "💯", emojis = split("💯✅❌❓❗‼️⁉️⚠️🚫⭕✔️➕➖💤💢💥💫💦💨🎵🎶💡🔔📌📎🔒🔑⏰⌛📅🆗🆕🆒🔝♻️🔴🟢🔵⚡")),
    )
    // EMOJI-DATA-END

    fun categoryName(id: String) = tr(when (id) {
        "smileys" -> R.string.emoji_cat_smileys; "gestures" -> R.string.emoji_cat_gestures; "hearts" -> R.string.emoji_cat_hearts
        "animals" -> R.string.emoji_cat_animals; "food" -> R.string.emoji_cat_food; "activities" -> R.string.emoji_cat_activities
        "travel" -> R.string.emoji_cat_travel; else -> R.string.emoji_cat_symbols
    })

    /** 每人每条最多一个：点同一个撤销，点别的替换（Muse B10） */
    fun next(current: String?, picked: String): String? = if (current == picked) null else picked

    /** 本地先改：只换 by=user 那一项 */
    fun withUser(list: List<Reaction>, emoji: String?, tone: String? = null): List<Reaction> = list.filter { it.by != "user" } + listOfNotNull(emoji?.let { Reaction("user", it, tone) })

    fun parse(o: JsonObject?, key: String = "reactions"): List<Reaction>? {
        val arr = o?.get(key) as? kotlinx.serialization.json.JsonArray ?: return null
        return arr.mapNotNull { e -> (e as? JsonObject)?.let { x -> val by = x.s("by"); val em = x.s("emoji"); if (by != null && em != null) Reaction(by, em, x.s("tone")) else null } }
    }

    /** react-core 的 reply_to 对象 {message_id, role, excerpt, missing?}；字符串（旧 Core：本轮对应的用户消息）不算引用 */
    fun parseQuote(o: JsonObject?): MsgQuote? {
        val r = o?.get("reply_to") as? JsonObject ?: return null
        if ((r["missing"] as? kotlinx.serialization.json.JsonPrimitive)?.content == "true")
            return MsgQuote(r.s("message_id"), r.s("role")?.takeIf { it == "user" || it == "assistant" }, "", deleted = true,
                unavailable = (r["deleted"] as? kotlinx.serialization.json.JsonPrimitive)?.content != "true")
        val text = (r.s("excerpt") ?: r.s("text") ?: "").trim()
        if (text.isEmpty()) return null
        return MsgQuote(r.s("message_id"), r.s("role")?.takeIf { it == "user" || it == "assistant" }, text, presentationId = r.s("presentation_id"))
    }

    private fun JsonObject.s(k: String) = (this[k] as? kotlinx.serialization.json.JsonPrimitive)?.takeIf { it.isString }?.content

    /** 旧格式：正文以「> 引用\n\n」开头（RU-Q3-5） */
    fun legacy(text: String): Pair<String, String>? {
        val m = Regex("^((?:> ?[^\\n]*\\n)+)\\n([\\s\\S]*)$").find(text) ?: return null
        val q = m.groupValues[1].lines().filter { it.isNotEmpty() }.joinToString(" ") { it.removePrefix(">").removePrefix(" ") }.trim()
        return if (q.isEmpty()) null else q to m.groupValues[2]
    }

    /** 预览文字：去 markdown 记号，压成一行，前 200 字；代码块写「[代码]」、图片写「图片」 */
    fun preview(s: String): String = s
        .replace(Regex("```[\\s\\S]*?```"), tr(R.string.quote_code)).replace(Regex("!\\[[^\\]]*]\\([^)]*\\)"), tr(R.string.quote_image))
        .replace(Regex("\\[([^\\]]*)]\\([^)]*\\)"), "$1").replace(Regex("\\[\\[[^\\]]*]]"), "").replace(Regex("<message_break\\s*/>"), " ")
        .replace(Regex("(?m)^\\s*(?:[-*+]|\\d+\\.|>|#+)\\s+"), "").replace(Regex("[*_`~]"), "").replace(Regex("\\s+"), " ").trim().take(200)

    /** 复制的纯文本：去记号，不截断，保留换行，列表写「• 」（RU-C1） */
    fun copyPlain(s: String): String = s
        .replace(Regex("\\[\\[[^\\]]*]]"), "").replace(Regex("[ \\t]*<message_break\\s*/>[ \\t]*"), "\n\n")
        .replace(Regex("```[^\\n]*\\n([\\s\\S]*?)```"), "$1")
        .replace(Regex("!\\[([^\\]]*)]\\([^)]*\\)"), "$1").replace(Regex("\\[([^\\]]*)]\\(([^)]*)\\)"), "$1")
        .replace(Regex("(?m)^#{1,6}\\s+"), "").replace(Regex("(?m)^\\s*>\\s?"), "")
        .replace(Regex("(?m)^(\\s*)[-*+]\\s+(?:\\[[ xX]]\\s+)?"), "$1• ")
        .replace(Regex("(\\*\\*|__)(.+?)\\1"), "$2").replace(Regex("(^|[^\\w*])\\*(?!\\s)([^*\\n]+?)\\*(?!\\w)"), "$1$2")
        .replace(Regex("~~(.+?)~~"), "$1").replace(Regex("`([^`\\n]+)`"), "$1")
        .replace(Regex("\\n{3,}"), "\n\n").trim()

    /** 「复制 Markdown」：保留 markdown 记号，只去掉内部标记（[[…]]）、把分条标记换成空行 */
    fun copyMarkdown(s: String): String = s
        .replace(Regex("\\[\\[[^\\]]*]]"), "").replace(Regex("[ \\t]*<message_break\\s*/>[ \\t]*"), "\n\n")
        .replace(Regex("\\n{3,}"), "\n\n").trim()

    /** 眉标：你回复了 Familiar / 你回复了你自己 / Familiar 回复了你 / Familiar 回复了自己的消息；目标角色未知不写 */
    fun eyebrow(from: String, target: String?, name: String): String? = when {
        target == null -> null
        from == "user" -> tr(R.string.you_replied_to, if (target == "assistant") name else tr(R.string.yourself))
        target == "user" -> tr(R.string.agent_replied_to, name, tr(R.string.reply_you))
        else -> tr(R.string.agent_replied_self, name)
    }

    fun replyingTo(role: String, name: String) = tr(R.string.replying_to, if (role == "assistant") name else tr(R.string.yourself))

    fun epochMs(v: String?): Long? {
        if (v.isNullOrBlank()) return null
        v.toDoubleOrNull()?.let { return if (it < 1e12) (it * 1000).toLong() else it.toLong() }
        return runCatching { Instant.parse(v).toEpochMilli() }.getOrNull()
            ?: runCatching { java.time.LocalDateTime.parse(v.replace(' ', 'T')).atZone(ZoneId.systemDefault()).toInstant().toEpochMilli() }.getOrNull()
    }

    /** 菜单时间行：今天 14:05 / 昨天 14:05 / 10月29日 14:05 / 往年带年份（英文 Today at 2:05 PM …） */
    fun menuTime(v: String?, now: Long = System.currentTimeMillis(), zone: ZoneId = ZoneId.systemDefault(), locale: Locale = dev.yoli.pam.L.locale()): String {
        val ms = epochMs(v) ?: return ""
        val t = Instant.ofEpochMilli(ms).atZone(zone)
        val today = Instant.ofEpochMilli(now).atZone(zone).toLocalDate()
        // 跟渠道包语言走（不跟系统）：中文 14:05，英文 2:05 PM（§9 RU-M4）
        val hm = t.format(DateTimeFormatter.ofPattern(if (locale.language == "zh") "HH:mm" else "h:mm a", if (locale.language == "zh") locale else Locale.US))
        val d: LocalDate = t.toLocalDate()
        return when {
            d == today -> tr(R.string.today_at, hm)
            d == today.minusDays(1) -> tr(R.string.yesterday_at, hm)
            d.year == today.year -> tr(R.string.date_at, tr(R.string.date_md, d.monthValue, d.dayOfMonth, MONTHS[d.monthValue - 1]), hm)
            else -> tr(R.string.date_at, tr(R.string.date_ymd, d.year, d.monthValue, d.dayOfMonth, MONTHS[d.monthValue - 1]), hm)
        }
    }
    private val MONTHS = listOf("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

    /** 色组枚举 → 落地动画的色序号（0 红粉 / 1 黄橙 / 2 蓝 / 3 accent），只是枚举到界面色的对照 */
    fun burstColor(tone: String?): Int = when (tone) { "red" -> 0; "yellow" -> 1; "blue" -> 2; else -> 3 }
}

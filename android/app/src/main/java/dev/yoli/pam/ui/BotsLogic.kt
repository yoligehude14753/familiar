// 多 Bot 与群聊的纯逻辑（docs/design/collab.md §3，proto/CONTRACT.md「多 Bot」「群聊」）：解析 Bot / BotGroup、显示名、@ 解析、
// 新建群聊收件人候选、模块开关探测、建群失败码到文案键。界面在 BotsScreens.kt / GroupScreens.kt，状态在 BotsViewModel.kt。
// 规则和 web 端一致；单测 app/src/test/java/dev/yoli/pam/BotsLogicTest.kt。
package dev.yoli.pam.ui

import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

data class Bot(
    val id: String, val name: String, val avatar: String = "", val label: String = "", val model: String? = null,
    val tools: List<String> = emptyList(), val purpose: String = "", val isMain: Boolean = false, val archived: Boolean = false,
    val sessionId: String? = null,
)

data class GroupMember(val botId: String, val name: String, val avatar: String = "", val label: String = "", val isMain: Boolean = false)

data class BotGroup(
    val id: String, val sessionId: String, val name: String, val displayName: String, val avatar: String = "",
    val members: List<GroupMember> = emptyList(), val typing: List<String> = emptyList(), val snippet: String = "",
    val unread: Int = 0, val updatedAt: Long? = null, val archived: Boolean = false,
)

/** 模块开关：bots、groups（groups 依赖 bots；关着时入口全隐藏）。known=false = 还没探测过（入口先不显示） */
data class ModuleFlags(val bots: Boolean = false, val groups: Boolean = false, val known: Boolean = false)

/** 新建群聊收件人下拉的一行：已有 Bot，或最后一行「新建 Bot「名字」」 */
sealed interface RecipientOption {
    data class Existing(val bot: Bot) : RecipientOption
    data class Create(val name: String) : RecipientOption
}

/** 已选的收件人 chip：已有 Bot（botId）或待建的新 Bot（只有名字） */
data class Recipient(val name: String, val botId: String? = null)

object BotsLogic {
    const val NAME_MAX = 40
    const val MAIN_BOT_ID = "bot_main"

    private fun isMain(o: JsonObject) = o.bool("is_main") == true || o.str("bot_id") == MAIN_BOT_ID
    private fun nameOf(o: JsonObject) = o.str("name").orEmpty().ifBlank {
        if (isMain(o)) dev.yoli.pam.IdentityCache.DEFAULT_NAME else ""
    }

    // 显式设置的图片和 emoji 优先，不能按名字判断是否是内置助手。
    fun useMiliAvatar(main: Boolean, avatar: String) = main && avatar.isBlank()

    fun parseBot(o: JsonObject) = Bot(
        id = o.str("bot_id") ?: "", name = nameOf(o), avatar = o.str("avatar") ?: "", label = o.str("label") ?: "",
        model = o.str("model")?.takeIf { it.isNotBlank() },
        tools = (o["tools"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull } ?: emptyList(),
        purpose = o.str("purpose") ?: "", isMain = isMain(o), archived = o.bool("archived") == true,
        sessionId = o.str("session_id"),
    )

    fun parseBots(r: JsonObject) = r.objs("bots").map(::parseBot)

    fun parseGroup(o: JsonObject, lang: String = "zh"): BotGroup {
        val members = o.objs("members").map { m ->
            GroupMember(m.str("bot_id") ?: "", nameOf(m), m.str("avatar") ?: "", m.str("label") ?: "", isMain(m))
        }
        val name = o.str("name") ?: ""
        return BotGroup(
            id = o.str("group_id") ?: "", sessionId = o.str("session_id") ?: "", name = name,
            displayName = o.str("display_name")?.takeIf { it.isNotBlank() } ?: displayName(name, members.map { it.name }, lang),
            avatar = o.str("avatar") ?: "", members = members,
            typing = (o["typing"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull } ?: emptyList(),
            snippet = o.str("snippet") ?: "", unread = o.long("unread_count")?.toInt() ?: 0, updatedAt = o.long("updated_at"),
            archived = o.bool("archived") == true,
        )
    }

    fun parseGroups(r: JsonObject, lang: String = "zh") = r.objs("groups").map { parseGroup(it, lang) }

    /** 群名：用户起的名字优先；没有就按成员拼「A、B 和 C」（英文 A, B and C），同 Core 的 display_name */
    fun displayName(name: String, members: List<String>, lang: String = "zh"): String {
        if (name.isNotBlank()) return name.trim()
        val ns = members.filter { it.isNotBlank() }
        val en = lang == "en"
        return when (ns.size) {
            0 -> ""
            1 -> ns[0]
            else -> ns.dropLast(1).joinToString(if (en) ", " else "、") + (if (en) " and " else " 和 ") + ns.last()
        }
    }

    /** 光标前正在输入的 @ 词：返回 @ 的位置和已输入部分；不在 @ 词里返回 null。@ 前面必须是开头或空白 */
    fun mentionQuery(text: String, cursor: Int = text.length): Pair<Int, String>? {
        val before = text.substring(0, cursor.coerceIn(0, text.length))
        val at = before.lastIndexOf('@')
        if (at < 0) return null
        if (at > 0 && !before[at - 1].isWhitespace()) return null
        val q = before.substring(at + 1)
        if (q.any { it.isWhitespace() } || q.length > NAME_MAX) return null
        return at to q
    }

    /** @ 菜单候选：成员名包含已输入部分（不分大小写），前缀匹配在前 */
    fun mentionMatches(members: List<GroupMember>, q: String): List<GroupMember> {
        val k = q.lowercase()
        return members.filter { it.name.lowercase().contains(k) }.sortedBy { if (it.name.lowercase().startsWith(k)) 0 else 1 }
    }

    /** 选中 @ 候选：把 @部分 换成 @名字 + 空格 */
    fun applyMention(text: String, at: Int, cursor: Int, name: String): String =
        text.substring(0, at) + "@" + name + " " + text.substring(cursor.coerceIn(at, text.length))

    /** 插入 @名字 后光标该停的位置：紧跟在插入的「@名字 」之后（不跳到末尾） */
    fun mentionCursor(at: Int, name: String): Int = at + name.length + 2

    /** 收件人输入框的占位字符：框里只剩它时再按退格（软键盘也会删掉它），就删最后一个 chip */
    const val CHIP_SENTINEL = "\u200B"

    /** 收件人输入变化：新值把占位删掉了（空输入时按退格）→ 删最后一个 chip；返回（去掉占位的输入, 删 chip 后的列表） */
    fun <T> recipientInput(newRaw: String, picked: List<T>): Pair<String, List<T>> {
        if (!newRaw.startsWith(CHIP_SENTINEL)) {
            val rest = newRaw.replace(CHIP_SENTINEL, "")
            return if (rest.isEmpty() && newRaw.isEmpty()) "" to picked.dropLast(1) else rest to picked
        }
        return newRaw.removePrefix(CHIP_SENTINEL).replace(CHIP_SENTINEL, "") to picked
    }

    /** 消息里 @ 了哪些成员（名字按长的先匹配，名字后面要么结束要么不是字母数字）；同 Core 路由的认法 */
    fun mentioned(text: String, members: List<GroupMember>): List<String> {
        val out = mutableListOf<String>()
        for (m in members.sortedByDescending { it.name.length }) {
            if (m.name.isBlank() || m.botId in out) continue
            var i = text.indexOf("@" + m.name)
            while (i >= 0) {
                val end = i + 1 + m.name.length
                val okBefore = i == 0 || text[i - 1].isWhitespace()
                val okAfter = end >= text.length || !text[end].isLetterOrDigit()
                if (okBefore && okAfter) { out += m.botId; break }
                i = text.indexOf("@" + m.name, i + 1)
            }
        }
        return out
    }

    /** 收件人下拉：未归档、没选过、名字含输入的已有 Bot；输入不和任何 Bot 重名时最后一行「新建 Bot「x」」 */
    fun recipientOptions(bots: List<Bot>, picked: List<Recipient>, input: String): List<RecipientOption> {
        val q = input.trim()
        val pickedIds = picked.mapNotNull { it.botId }.toSet()
        val pickedNames = picked.map { it.name.lowercase() }.toSet()
        // 已归档的也列（照 Grok 的 Hidden Bots：还是那个 Bot），排在没归档的后面、标「已归档」；选中后要先恢复
        val hits = bots.filter { it.id !in pickedIds && (q.isEmpty() || it.name.lowercase().contains(q.lowercase())) }
            .sortedWith(compareBy({ if (it.archived) 1 else 0 }, { if (it.name.lowercase().startsWith(q.lowercase())) 0 else 1 }))
        val exact = bots.any { it.name.equals(q, ignoreCase = true) } || q.lowercase() in pickedNames
        val create = if (q.isNotEmpty() && !exact && q.length <= NAME_MAX) listOf(RecipientOption.Create(q)) else emptyList()
        return hits.map { RecipientOption.Existing(it) } + create
    }

    /** 回车 / 确认输入：和已有 Bot 重名就直接选已有的，不新建（§3.6）；已选过的不重复加 */
    fun pick(bots: List<Bot>, picked: List<Recipient>, input: String): List<Recipient> {
        val q = input.trim()
        if (q.isEmpty() || q.length > NAME_MAX) return picked
        val hit = bots.firstOrNull { !it.archived && it.name.equals(q, ignoreCase = true) } ?: bots.firstOrNull { it.name.equals(q, ignoreCase = true) } // 重名的已归档 Bot 也直接选中它
        val r = if (hit != null) Recipient(hit.name, hit.id) else Recipient(q)
        if (picked.any { (r.botId != null && it.botId == r.botId) || it.name.equals(r.name, ignoreCase = true) }) return picked
        return picked + r
    }

    /** 选中的里面已归档的那些（要先恢复才能建群） */
    fun archivedPicked(bots: List<Bot>, picked: List<Recipient>): List<Bot> = picked.mapNotNull { r -> bots.firstOrNull { it.id == r.botId && it.archived } }

    /** groups.create 参数：已有的进 member_bot_ids，新名字进 new_bots */
    fun createParams(name: String, picked: List<Recipient>): Pair<List<String>, List<String>> =
        picked.mapNotNull { it.botId } to picked.filter { it.botId == null }.map { it.name }

    /** 建群失败的种类（§3.6）：failed = 没建成，rollback = 没建成且有新 Bot 没删掉，unsure = 超时 / 断线，不确定建没建好 */
    enum class CreateError { Failed, Rollback, Unsure, Archived }

    fun createError(code: String?): CreateError = when (code) {
        "group_create_failed", "group_needs_bot", "bad_request", "name_taken" -> CreateError.Failed
        "group_rollback_failed" -> CreateError.Rollback
        "bot_archived" -> CreateError.Archived // 端上的 Bot 列表旧了：重拉后按选中的 chip 显示「已归档，恢复后才能加进群」
        else -> CreateError.Unsure // timeout / disconnected / offline / 其他：结果不确定
    }


    /** Bot 头像：avatar 是 1–2 个字符（emoji / 字）就直接显示，否则取名字第一个字 */
    /** 编辑页可勾的工具命名空间（Figma S2）；其他的（手填过的）照样保留显示 */
    val TOOL_SPACES = listOf("pam", "browser", "cron")
    fun toolLabel(ns: String): Int = when (ns) { "pam" -> dev.yoli.pam.R.string.bt_tool_pam; "browser" -> dev.yoli.pam.R.string.bt_tool_browser; else -> dev.yoli.pam.R.string.bt_tool_cron }
    /** 点一行：""（同主 Bot）清空；其他切换 */
    fun toggleTool(sel: List<String>, ns: String): List<String> = when {
        ns.isEmpty() -> emptyList()
        ns in sel -> sel - ns
        else -> sel + ns
    }
    /** 设置列表的第二行：「标签 · 它做什么」，缺哪个省哪个 */
    fun botSub(label: String, purpose: String): String? = listOf(label.trim(), purpose.trim()).filter { it.isNotEmpty() }.joinToString(" · ").ifEmpty { null }

    /** avatar 是 Core 上的图片地址（上传的头像） */
    fun isImageAvatar(avatar: String): Boolean = avatar.trim().let { it.startsWith("/v1/files/") || it.startsWith("/v1/artifacts/") || it.startsWith("https://") }

    fun avatarText(avatar: String, name: String): String {
        val a = avatar.trim()
        if (a.isNotEmpty() && a.codePointCount(0, a.length) <= 2 && !a.startsWith("http")) return a
        val n = name.trim()
        return if (n.isEmpty()) "?" else String(Character.toChars(n.codePointAt(0))).uppercase()
    }

    /** 工具白名单输入：逗号 / 顿号 / 空格分隔，去重；空 = 同主 Bot */
    fun parseTools(s: String): List<String> = s.split(',', '，', '、', ' ', '\n').map { it.trim() }.filter { it.isNotEmpty() }.distinct()
}

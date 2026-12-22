// 目标列表卡片 / 详情页顶部用的「看得懂的」视图：状态、一句话标题、一句话摘要、「差一步」短步骤卡。
// 后端字段不变（goals.get / goals.list 的 title / summary / momentum / description / status / loop.last_step），这里只从现有字段推导，不新增字段、不改数据。
// 两端同一套规则：web 见 lib/goalView.ts；跨端契约是同一份 proto/fixtures/goal_view/goals.json（GoalViewContractTest、web/test/goalView.test.ts）。
// 不读资源也不碰 Context，单测直接覆盖；文案在 GoalParts.kt 按这里给的状态 / 资源 id 取。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

enum class GoalState(val code: String, val labelRes: Int) {
    Waiting("waiting", R.string.ls_waiting), Doing("doing", R.string.gv_state_doing), Done("done", R.string.gd_completed), Closed("closed", R.string.gv_state_closed),
}

/** 配色：Ok 绿 / Warn 琥珀 / Bad 红 / Accent 蓝 / None 灰 */
enum class GoalTone(val code: String) { None(""), Ok("ok"), Warn("warn"), Bad("bad"), Accent("accent") }

/** status：did 做完了 / ready 备好了 / waiting 等你定 / after_yes 点了才做 / declined 你说不要 / text:<Core 写好的进度> */
data class StepCard(val key: String, val icon: String, val title: String, val detail: String, val status: String, val tone: GoalTone)

data class Blurb(val text: String, val more: String)
data class DescFold(val inline: String, val folded: Boolean)

object GoalViewLogic {
    const val TITLE_EM = 26.0
    const val CARD_EM = 18.0

    /** 一个字的宽度（以一个汉字为 1）：拉丁字母、数字、空格算 0.55，代理对两半各 0.5 */
    private fun wOf(c: Int): Double = if (c in 0xD800..0xDFFF) 0.5 else if (c >= 0x2E80) 1.0 else 0.55
    fun widthOf(s: String): Double { var w = 0.0; for (ch in s) w += wOf(ch.code); return w }

    // 不能写 (?U)\s+：JVM 认 (?U)，Android 的 ICU 正则不认，类初始化抛 PatternSyntaxException → ExceptionInInitializerError，点「目标」页闪退。
    // 显式列出空白（与 web 的 JS \s 同一集合），两个引擎结果一致；RegexCompatTest 禁止再写 (?U)。
    private val SPACES = Regex("[\\t\\n\\u000B\\f\\r \\u00A0\\u1680\\u2000-\\u200A\\u2028\\u2029\\u202F\\u205F\\u3000\\uFEFF]+")
    private val PAREN = Regex("（[^（）]*）|\\([^()]*\\)")
    private val TAIL = Regex("[\\s，,、：:；;。.！!？?]+$")
    private val WORD = Regex("[A-Za-z0-9_.\\-/]")
    private val STATE_TAIL = Regex("\\s*[（(]\\s*(on_track|at_risk|behind)\\s*[）)]\\s*$")
    private val FILE_TOKEN = Regex("^\\s*([^\\s（(]+)")

    private fun collapse(s: String) = s.replace(SPACES, " ").trim()
    private fun stripParens(s: String): String { var t = s; while (true) { val n = t.replace(PAREN, ""); if (n == t) break; t = n }; return collapse(t) }
    private fun isWord(s: String?) = !s.isNullOrEmpty() && WORD.matches(s)

    /** 截成不超过 maxEm 宽的一句话：先去括号里的补充，去掉「你点头后：」这类短引子，取第一句，仍太长就在逗号处断（加「…」），再不行硬截加「…」（不把英文词、路径从中间截开） */
    fun oneLine(text: String?, maxEm: Double): String {
        var t = collapse(text.orEmpty())
        if (t.isEmpty() || widthOf(t) <= maxEm) return t
        val sp = stripParens(t); if (sp.isNotEmpty()) t = sp
        val ci = t.indexOfFirst { it == '：' || it == ':' }
        if (ci in 1..8) { val rest = t.substring(ci + 1).trim(); if (widthOf(rest) >= 6) t = rest }
        val si = t.indexOfFirst { it in "。！？!?；;" }
        if (si > 0) t = t.substring(0, si)
        t = t.replace(TAIL, "")
        if (widthOf(t) <= maxEm) return t
        var best = -1
        for (i in t.indices) {
            if (t[i] !in "，,、：:") continue
            val w = widthOf(t.substring(0, i)); if (w > maxEm - 1) break
            if (w >= 6) best = i
        }
        if (best > 0) return t.substring(0, best).replace(TAIL, "") + "…"
        var k = 0; var w = 0.0
        while (k < t.length && w + wOf(t[k].code) <= maxEm - 1) { w += wOf(t[k].code); k++ }
        if (k < t.length && t[k].code in 0xDC00..0xDFFF) k--
        if (k < t.length && isWord(t.getOrNull(k - 1)?.toString()) && isWord(t[k].toString())) {
            var j = k; while (j > 0 && isWord(t[j - 1].toString())) j--
            if (widthOf(t.substring(0, j)) >= 6) k = j
        }
        return t.substring(0, k.coerceAtLeast(0)).replace(TAIL, "") + "…"
    }

    // 旧版接手的目标会把项目的完整本机路径或其目录串写进标题前缀。
    fun displayTitle(raw: String): String {
        val colon = raw.indexOfFirst { it == '：' || it == ':' }
        if (colon < 0 || !raw.startsWith("Users-") && !raw.startsWith("home-") && !raw.startsWith("/Users/") && !raw.startsWith("/home/")) return raw
        return ShownPath.label(raw.substring(0, colon)) + raw.substring(colon)
    }

    /** 详情页顶部的一句话标题；本来就短的原样 */
    fun headline(title: String): String = oneLine(title, TITLE_EM)

    /** 摘要里模型带的「（on_track）」状态尾巴不给人看 */
    fun cleanMomentum(m: String?): String = collapse(m.orEmpty().replace(STATE_TAIL, ""))

    fun goalState(goal: JsonObject): GoalState {
        if (goal.str("status") == "completed") return GoalState.Done
        val l = LoopLogic.of(goal)
        if (LoopLogic.waitingYou(l)) return GoalState.Waiting
        if (l?.lastStep?.state == "declined" || goal.str("status") == "retired") return GoalState.Closed
        return GoalState.Doing
    }

    /** 状态配色：进行中的持续推进出错、卡住时跟着变色 */
    fun stateTone(goal: JsonObject): GoalTone = when (goalState(goal)) {
        GoalState.Waiting -> GoalTone.Warn
        GoalState.Done -> GoalTone.Ok
        GoalState.Closed -> GoalTone.None
        GoalState.Doing -> LoopLogic.of(goal)?.takeIf { LoopLogic.badge(it) }?.let {
            when (LoopLogic.tone(it)) { "bad" -> GoalTone.Bad; "warn" -> GoalTone.Warn; "ok" -> GoalTone.Ok; else -> GoalTone.Accent }
        } ?: GoalTone.Accent
    }

    /** 一句话摘要：目标自己的 summary，没有就取进展（momentum），再没有取描述第一行；more = 展开后多出来的进展 */
    fun blurb(goal: JsonObject): Blurb {
        val sum = collapse(goal.str("summary").orEmpty())
        val mom = cleanMomentum(goal.str("momentum"))
        if (sum.isNotEmpty()) return Blurb(sum, if (mom.isNotEmpty() && mom != sum) mom else "")
        if (mom.isNotEmpty()) return Blurb(mom, "")
        val first = goal.str("description").orEmpty().split('\n').map(::collapse).firstOrNull { it.isNotEmpty() }.orEmpty()
        return Blurb(oneLine(first, 60.0), "")
    }

    /** 描述：不长（一行、≤60 字）直接放；长的折叠成「查看全文」 */
    fun descFold(desc: String?): DescFold {
        val d = desc.orEmpty().trim()
        if (d.isEmpty()) return DescFold("", false)
        return if (d.length <= 60 && !d.contains('\n')) DescFold(d, false) else DescFold("", true)
    }

    private fun fileName(where: String): String {
        val tok = FILE_TOKEN.find(where)?.groupValues?.get(1).orEmpty()
        val base = tok.substring(tok.lastIndexOf('/') + 1)
        return if (base.isNotEmpty() && widthOf(base) <= 24) base else oneLine(where, CARD_EM)
    }

    /** 「差一步」：接过来的目标停在最后一步时，做了什么 / 产物 / 最后一步 / 点了会发生什么各一张短卡（标题一行，细节折叠）；点了「替我做」之后只留前三张 */
    fun stepCards(ls: LastStep?): List<StepCard> {
        if (ls == null) return emptyList()
        val out = mutableListOf<StepCard>()
        if (ls.did.isNotBlank()) out += StepCard("did", "check", oneLine(ls.did, CARD_EM), ls.did.trim(), "done", GoalTone.Ok)
        if (ls.where.isNotBlank()) out += StepCard("where", "file", fileName(ls.where), ls.where.trim(), "ready", GoalTone.Ok)
        if (ls.step.isNotBlank()) {
            val ps = ls.progressState
            val (icon, status, tone) = when (ls.state) {
                "declined" -> Triple("close", "declined", GoalTone.None)
                "taken" -> Triple(
                    if (ps == "done") "check" else if (ps == "failed") "warn" else "refresh", "text:" + ls.progressLabel,
                    if (ps == "done") GoalTone.Ok else if (ps == "failed") GoalTone.Bad else GoalTone.Accent,
                )
                else -> Triple("hand", "waiting", GoalTone.Warn)
            }
            out += StepCard("step", icon, oneLine(ls.step, CARD_EM), ls.step.trim(), status, tone)
        }
        if (ls.state == "waiting" && ls.effect.isNotBlank()) out += StepCard("effect", "info", oneLine(ls.effect, CARD_EM), ls.effect.trim(), "after_yes", GoalTone.None)
        return out
    }

    /** 卡上状态那一行的字（资源 id 或 Core 写好的进度；taken 但 Core 还没写进度时 res = gv_card_working） */
    sealed interface CardStatus {
        data class Res(val id: Int) : CardStatus
        data class Text(val s: String) : CardStatus
    }
    fun cardStatus(c: StepCard): CardStatus = when {
        c.status.startsWith("text:") -> c.status.substring(5).let { if (it.isEmpty()) CardStatus.Res(R.string.gv_card_working) else CardStatus.Text(it) }
        c.status == "done" -> CardStatus.Res(R.string.gv_card_done)
        c.status == "ready" -> CardStatus.Res(R.string.gv_card_ready)
        c.status == "waiting" -> CardStatus.Res(R.string.ls_waiting)
        c.status == "after_yes" -> CardStatus.Res(R.string.gv_card_after_yes)
        else -> CardStatus.Res(R.string.gv_card_declined)
    }
}

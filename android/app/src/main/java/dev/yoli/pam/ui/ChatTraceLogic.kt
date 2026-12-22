// 思考和过程展示的纯逻辑（design-trace.md，与 web lib/trace.ts 同规则，单元测试直接覆盖）：一条回复前面这一段的思考（delta.reasoning /
// chat.history reasoning[]）和工具步骤（label / step）排成一条时间线；界面只展示本地化动作、状态、网站来源和耗时。字段见 proto/CONTRACT.md「思考过程与步骤」。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

/** 一段思考；endedMs = null 表示还在想 */
data class Thought(val id: String, val text: String, val step: Int? = null, val startedMs: Long? = null, val endedMs: Long? = null, val durationMs: Long? = null)

/** turn.status（以及 agent.status / hello_ok.status 里的 turn）：这一轮此刻在做什么，状态行按 phase 选用本地化短语 */
data class TurnInfo(val phase: String, val text: String, val toolCallId: String? = null) {
    companion object {
        fun of(o: JsonObject?): TurnInfo? {
            val phase = o?.str("phase") ?: return null
            if (phase == "idle") return null
            return TurnInfo(phase, o.str("text").orEmpty(), o.str("tool_call_id"))
        }
    }
}

sealed interface TraceItem {
    data class Think(val r: Thought) : TraceItem
    data class Step(val t: ToolCall) : TraceItem
}

/** 折起来那一行的内容：步数、用时（null = 算不出）、结果（interrupted / failed / null） */
data class TraceSummary(val steps: Int, val spanMs: Long?, val end: String?)

object ChatTrace {
    /** 超过这么多步时，进行中只显示最后几步，上面收成「前面还有 N 步」（F04） */
    const val TAIL_STEPS = 4

    private fun silent(name: String) = name.endsWith("nothing_to_do") || name.endsWith("chat.react") || name.startsWith("avatar.")

    fun parseThoughts(m: JsonObject): List<Thought> = m.objs("reasoning").mapNotNull { r ->
        Thought(r.str("reasoning_id") ?: return@mapNotNull null, r.str("text").orEmpty(), r.long("step")?.toInt(), r.long("started_at"),
            r.long("ended_at"), r.long("duration_ms"))
    }

    /** delta.reasoning_done：这一段想完了 */
    fun endThought(list: List<Thought>, id: String, step: Int?, startedMs: Long?, endedMs: Long, durationMs: Long?): List<Thought> {
        val base = if (list.any { it.id == id }) list else list + Thought(id, "", step, startedMs)
        return base.map { if (it.id == id) it.copy(endedMs = endedMs, durationMs = durationMs ?: it.durationMs, startedMs = it.startedMs ?: startedMs) else it }
    }

    /** 回合结束：没等到 reasoning_done 的也算想完了 */
    fun closeAll(list: List<Thought>, now: Long): List<Thought> = if (list.none { it.endedMs == null }) list else list.map { if (it.endedMs == null) it.copy(endedMs = now) else it }

    /** 一条消息自己的思考和工具，按 step 排（同一步里思考在工具前面）；旧 Core 不带 step 时保持到达顺序 */
    fun itemsOf(m: ChatMsg): List<TraceItem> {
        val out = m.reasoning.filter { it.text.isNotEmpty() || it.endedMs == null }.map { TraceItem.Think(it) } +
            m.tools.filterNot { silent(it.name) }.map { TraceItem.Step(it) }
        if (out.any { stepOf(it) == null }) return out
        return out.withIndex().sortedWith(compareBy<IndexedValue<TraceItem>>({ stepOf(it.value)!! }, { if (it.value is TraceItem.Think) 0 else 1 }, { it.index })).map { it.value }
    }
    private fun stepOf(x: TraceItem) = when (x) { is TraceItem.Think -> x.r.step; is TraceItem.Step -> x.t.step }

    /** 显示出来的助手消息 → 它前面这一段（上一条显示的消息之后、到它为止）的思考和步骤（实时与历史两种归到同一条，同 web traceByShown） */
    fun byShown(messages: List<ChatMsg>, shown: (ChatMsg) -> Boolean): Map<String, List<TraceItem>> {
        val out = HashMap<String, List<TraceItem>>()
        var acc = emptyList<TraceItem>()
        for (m in messages) {
            if (m.role == "user") { acc = emptyList(); continue }
            acc = acc + itemsOf(m)
            if (shown(m)) { if (acc.isNotEmpty()) out[m.id] = acc; acc = emptyList() }
        }
        return out
    }

    /** 进行中的步骤列表：多于 TAIL_STEPS 步时只留最后几步，first = 收起的步数（思考块跟着它后面那一步走，不单独算步） */
    fun tail(items: List<TraceItem>, all: Boolean): Pair<Int, List<TraceItem>> {
        val steps = items.count { it is TraceItem.Step }
        if (all || steps <= TAIL_STEPS) return 0 to items
        var keep = 0; var from = items.size
        for (i in items.indices.reversed()) {
            if (items[i] is TraceItem.Step) { if (keep == TAIL_STEPS) break; keep++ }
            from = i
        }
        return (steps - keep) to items.subList(from, items.size)
    }

    /** 思考用了多久（秒，至少 1）；还在想时按 now 算 */
    fun thinkSeconds(r: Thought, now: Long = System.currentTimeMillis()): Long {
        val ms = r.durationMs ?: r.startedMs?.let { (r.endedMs ?: now) - it } ?: 0L
        return maxOf(1L, Math.round(ms / 1000.0))
    }

    /** 整段过程从第一件开始到最后一件结束用了多久；时间不全时按思考时长加起来，都没有就是 null */
    fun spanMs(items: List<TraceItem>): Long? {
        val starts = items.mapNotNull { when (it) { is TraceItem.Think -> it.r.startedMs; is TraceItem.Step -> it.t.startedMs } }
        val ends = items.mapNotNull { when (it) { is TraceItem.Think -> it.r.endedMs; is TraceItem.Step -> it.t.endedMs } }
        if (starts.isNotEmpty() && ends.isNotEmpty()) { val d = ends.max() - starts.min(); if (d > 0) return d }
        val think = items.sumOf { if (it is TraceItem.Think && it.r.endedMs != null) it.r.durationMs ?: 0L else 0L }
        return think.takeIf { it > 0 }
    }

    fun summary(items: List<TraceItem>, status: String?): TraceSummary =
        TraceSummary(items.count { it is TraceItem.Step }, spanMs(items), status?.takeIf { it == "interrupted" || it == "failed" })

    /** 用时拆成 时 / 分 / 秒（至少 1 秒），由界面按资源拼字 */
    fun spanParts(ms: Long): Triple<Long, Long, Long> {
        val s = maxOf(1L, Math.round(ms / 1000.0))
        return Triple(s / 3600, (s % 3600) / 60, s % 60)
    }

    /** 一步的状态：running / ok / fail（出错、没获批、停下都算） */
    fun stepState(t: ToolCall): String = when (t.status) { "running" -> "running"; "ok" -> "ok"; else -> "fail" }

    // 白名单只取公开来源的标题和搜索词。后台参数、提示词和工具原文不能当回退文本。
    private val internal = Regex("""[{}\r\n]|^\[|\b(?:prompt|\w+_id|(?:job|sip|run|task|msg|call|ses|art|file|node)_[\w-]+|[a-f\d]{12,})\b""", RegexOption.IGNORE_CASE)
    fun publicTarget(raw: String?): String? = raw?.trim()?.takeIf { it.isNotEmpty() && !internal.containsMatchIn(it) }

    /** 工具动作只用于选取本地化名称，旧版 args 是多行 key: value。 */
    private fun verb(t: ToolCall): String = t.args?.lineSequence()?.firstOrNull { it.startsWith("action: ") }
        ?.removePrefix("action: ")?.trim() ?: t.name.substringAfterLast('.')

    fun actionRes(t: ToolCall): Int {
        val group = t.name.removePrefix("pam__").removePrefix("pam.").substringBefore('.')
        return when {
            group == "cron" || group == "tasks" -> when (verb(t)) {
                "view", "get", "list" -> R.string.tr_schedule_view
                "add", "create" -> R.string.tr_schedule_add
                "update", "edit" -> R.string.tr_schedule_edit
                "remove", "delete" -> R.string.tr_schedule_cancel
                "runs" -> R.string.tt_view_runs
                else -> R.string.tt_label
            }
            group == "memory" || group.startsWith("memory_") -> if (verb(t) == "search" || group == "memory_search") R.string.mem_search else R.string.mem_title
            t.web?.kind == "search" || t.name == "browser.search" || group == "web_search" -> R.string.ws_search
            else -> when (group) {
                "device" -> R.string.tr_device
                "phone" -> R.string.family_phone
                "computer" -> R.string.family_computer
                "forget" -> R.string.mem_title
                "chat", "context" -> R.string.tr_chat_history
                "browser", "web_fetch" -> R.string.tool_web_access
                "file", "read", "write", "edit", "artifact" -> R.string.kind_file
                "widget" -> R.string.card_generic
                "exec" -> R.string.tool_exec
                "message" -> R.string.apr_ch_message
                "mail" -> R.string.apr_ch_email
                "calendar", "date" -> R.string.perm_calendar
                "goal", "user_goal" -> R.string.tab_goals
                "idea" -> R.string.idea
                "feed" -> R.string.tab_feed
                "subagent" -> R.string.dlg_kind_subagent
                "workflow" -> R.string.wf_title
                "permissions" -> R.string.row_permissions
                "brief" -> R.string.kind_brief
                "skill", "skill_search" -> R.string.sk_title
                else -> R.string.tool_generic
            }
        }
    }

    private val missingTask = Regex("没有这个定时任务|找不到这个定时任务|(?:job|task) not found", RegexOption.IGNORE_CASE)
    fun outcomeRes(t: ToolCall): Int? = when (t.status) {
        "ok", "running" -> null
        "denied" -> R.string.login_declined
        "cancelled" -> R.string.stopped
        else -> if (t.name.substringBefore('.') in setOf("cron", "tasks") && missingTask.containsMatchIn(t.label.orEmpty()))
            R.string.tr_schedule_missing else R.string.tr_failed
    }

    fun statusRes(turn: TurnInfo?, running: ToolCall?): Int = when (turn?.phase) {
        "approval" -> R.string.tr_wait_you
        "thinking" -> R.string.tr_thinking
        "writing" -> R.string.tr_writing
        else -> when {
            running == null -> if (turn?.phase == "tool") R.string.act_generic else R.string.tr_thinking
            running.name.substringBefore('.') in setOf("cron", "tasks") -> when (actionRes(running)) {
                R.string.tr_schedule_view -> R.string.act_cron_list
                R.string.tr_schedule_add -> R.string.act_cron_add
                R.string.tr_schedule_edit -> R.string.act_cron_update
                R.string.tr_schedule_cancel -> R.string.act_cron_remove
                R.string.tt_view_runs -> R.string.act_cron_runs
                else -> R.string.act_generic
            }
            else -> toolActivityRes(running.name)
        }
    }
}

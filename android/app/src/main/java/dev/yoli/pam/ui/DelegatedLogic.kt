package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

// 「交办的事」（T-021，CONTRACT chat.delegated / runs.stop / chat.delegated.view，同 web lib/delegated）：
// 每样派出去的事一行（种类 · 标题 / 已做多久 · 状态），点开只读看过程，能单停。停止键只停这一轮，不连带这里的。

data class DelegatedItem(
    val kind: String, val key: String, val title: String, val startedMs: Long?, val state: String,
    val sessionId: String? = null, val runId: String? = null, val taskId: String? = null, val messageId: String? = null,
) {
    val id get() = "$kind:$key"

    companion object {
        fun of(o: JsonObject): DelegatedItem? {
            val kind = o.str("kind") ?: return null
            val key = o.str("key") ?: return null
            val v = o.obj("view")
            return DelegatedItem(kind, key, o.str("title").orEmpty(), o.long("started_at"), o.str("state") ?: "running",
                v?.str("session_id"), v?.str("run_id"), v?.str("task_id"), v?.str("message_id"))
        }
        fun list(r: JsonObject): List<DelegatedItem> = r.objs("items").mapNotNull(::of)
    }
}

/** 已做多久：Mins(0) 刚开始，Mins(n) 已做 n 分钟（不到 1 小时），Hours(h, m) 已做 h 小时 m 分 */
sealed interface Elapsed {
    data class Mins(val m: Long) : Elapsed
    data class Hours(val h: Long, val m: Long) : Elapsed
}

object Delegated {
    const val POLL_MS = 5_000L
    val EVENTS = setOf("agent.status", "subagents.updated", "workflow.updated", "tasks.updated", "delta.turn_done", "delta.tool_started", "delta.tool_completed")

    fun kindRes(kind: String): Int? = when (kind) {
        "subagent" -> R.string.dlg_kind_subagent; "command" -> R.string.dlg_kind_command; "workflow" -> R.string.dlg_kind_workflow
        "browser" -> R.string.dlg_kind_browser; "phone" -> R.string.dlg_kind_phone
        "annual_report" -> R.string.dlg_kind_annual_report; else -> null
    }

    /** 排着的不写第几个（用户 11-12 定：「排着，前面的做完就开始」） */
    fun stateRes(state: String): Int = when (state) {
        "queued" -> R.string.dlg_queued; "needs_user" -> R.string.dlg_needs_user; "paused" -> R.string.dlg_paused; else -> R.string.dlg_running
    }

    /** 排着的、没有开始时间的不写已做多久 */
    fun elapsed(it: DelegatedItem, now: Long): Elapsed? {
        if (it.state == "queued") return null
        val m = (now - (it.startedMs ?: return null)).coerceAtLeast(0) / 60_000
        return if (m < 60) Elapsed.Mins(m) else Elapsed.Hours(m / 60, m % 60)
    }

    /** 只读弹层开着时多久自己重拉一次：后台命令 / 年报任务定时重拉进展；子任务有事件，也留一个兜底（事件丢了不至于一直旧） */
    fun sheetPollMs(kind: String): Long = if (kind == "command" || kind == "annual_report") POLL_MS else POLL_MS * 6

    /** 子任务、后台命令和年报任务在底部弹层里只读看（chat.delegated.view），其余开各自的页 / 卡 */
    fun opensInline(kind: String) = kind == "subagent" || kind == "command" || kind == "annual_report"

    /** 运行中心哪几种能单停（runs.stop）、按钮写什么：定时任务停的是「这一次」，任务本身照排程 */
    fun stopRes(kind: String): Int? = when (kind) {
        "scheduled" -> R.string.dlg_stop_once
        "command", "subagent", "workflow", "browser", "phone", "annual_report" -> R.string.dlg_stop
        else -> null
    }
}

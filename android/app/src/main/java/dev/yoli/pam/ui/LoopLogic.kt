// 目标的持续推进（loop）与后台总览的纯逻辑（proto/CONTRACT.md「loop 与系统预设目标」、goals.loop.update / goals.loop.runs / background.status）：
// 解析 Goal.loop、状态行该出哪一句、一圈的结果 / 为什么醒的词表、schedule_key 拆成结构、内置后台作业的名字。
// 不读资源也不碰 Context，单测直接覆盖；文案在 LoopViews.kt 按这里给的枚举 / 资源 id 取。旧 Core 没有 loop / preset 字段时按 null 处理。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.text
import kotlinx.serialization.json.JsonObject
import java.time.Instant
import java.time.ZoneId

enum class LoopStatus {
    Active, Paused, Stalled, Failing, Finished, Unknown;
    companion object {
        fun of(s: String?) = when (s) { "active" -> Active; "paused" -> Paused; "stalled" -> Stalled; "failing" -> Failing; "finished" -> Finished; else -> Unknown }
    }
}

enum class LoopRunStatus(val res: Int) {
    Running(R.string.lp_run_running), Succeeded(R.string.lp_run_succeeded), Partial(R.string.lp_run_partial), Quiet(R.string.lp_run_quiet),
    Failed(R.string.lp_run_failed), Cancelled(R.string.lp_run_cancelled), Unknown(R.string.lp_run_unknown);
    companion object {
        /** status 是统一词；succeeded 的细分在 reason_code：partial（这一圈没做完）/ quiet（没有新东西） */
        fun of(s: String?, reason: String? = null) = when {
            s == "succeeded" && reason == "partial" -> Partial; s == "succeeded" && reason == "quiet" -> Quiet
            s == "running" -> Running; s == "succeeded" -> Succeeded; s == "failed" -> Failed; s == "cancelled" -> Cancelled; else -> Unknown
        }
    }
}

/** 这一圈为什么醒；认不出的不写（res = null） */
enum class LoopTrigger(val res: Int?) {
    Start(R.string.lp_trig_start), Schedule(R.string.lp_trig_schedule), Wake(R.string.lp_trig_wake), Continue(R.string.lp_trig_continue),
    Retry(R.string.lp_trig_retry), Resume(R.string.lp_trig_resume), Manual(R.string.lp_trig_manual), Unknown(null);
    companion object {
        fun of(s: String?) = when (s) {
            "start" -> Start; "schedule" -> Schedule; "wake" -> Wake; "continue" -> Continue; "retry" -> Retry; "resume" -> Resume; "manual" -> Manual; else -> Unknown
        }
    }
}

data class LoopRun(
    val runId: String?, val trigger: LoopTrigger, val status: LoopRunStatus, val segment: String?,
    val at: Long?, val finishedAt: Long?, val note: String, val error: String?, val tokens: Long,
)

data class LoopSegment(val name: String, val progress: String, val next: String, val updatedAt: Long?)

/** Core 按用户时区算好的下次运行（loop.display.next） */
data class LoopNext(val atMs: Long, val localDate: String, val localTime: String, val day: String, val due: Boolean)

/** Core 算好的展示字段（loop.display）：端上只照它显示，不再从 status / running / next_run_at 自己判；旧 Core 没有时为 null（什么都不标） */
data class LoopDisplay(
    val on: Boolean, val state: String, val tone: String, val canResume: Boolean, val canRunNow: Boolean,
    val next: LoopNext?, val finish: String?, val waitingYou: Boolean,
)

data class LoopInfo(
    val display: LoopDisplay? = null,
    val status: LoopStatus, val reason: String?, val doneWhen: String, val untilAt: Long?, val every: String?,
    val progress: String, val next: String, val tried: List<String>, val segments: List<LoopSegment>,
    val rounds: Int, val running: Boolean, val nextRunAt: Long?, val waitingFor: String?,
    val lastRun: LoopRun?, val tokensToday: Long, val tokensTotal: Long,
    /** spend：用的是按量计费的云端 key，今天后台合计到了用户设的上限，明天再接着；本机 / 自己的服务器 / 朋友分享的算力没有这个上限 */
    val held: String? = null,
    /** Familiar 从哪接过来的（agent_history = 别的 AI 工具里做到一半的，开做了才是目标；还没开做的是后台候选） */
    val origin: String? = null,
    /** 接过来的目标：出处（哪个工具 · 项目 · 哪天接的） */
    val handoff: Handoff? = null,
    /** 接过来的目标停在最后一步等你定（T-079）；loop 已结束（reason=last_step） */
    val lastStep: LastStep? = null,
)

data class Handoff(val tool: String, val project: String, val since: Long?)

/** state：waiting 等你定 / taken 替你做了（progress 跟着主聊天那张卡走）/ declined 你说不要 */
data class LastStep(
    val did: String, val where: String, val step: String, val effect: String, val state: String,
    val progressState: String? = null, val progressLabel: String = "",
    val at: Long? = null, // 交出（停在「等你定」）的时间，毫秒
    val button: String = "", val no: String = "", // 两个按钮的字：模型交出最后一步时写的；空 = 没有这个按钮（端上没有兜底字）
    // 那张卡现在的版本、有没有可见快照、当前尝试：goals.last_step 的 do 必须带上（Core 只认版本化认领）
    val itemId: String? = null, val cardRevision: Long? = null, val hasSnapshot: Boolean = false, val activeAttemptId: String? = null,
) {
    val waiting get() = state == "waiting"
    /** 替你做了但没办成，且有可引用的失败尝试：按钮还在，再点一次以它为父显式重试（同主动卡） */
    val retry get() = state == "taken" && progressState == "failed" && !activeAttemptId.isNullOrBlank()
    /** 详情里这一版能执行：有卡、版本 ≥ 1、有快照；历史卡要先看新版 */
    val executable get() = !itemId.isNullOrBlank() && (cardRevision ?: 0L) >= 1L && hasSnapshot

    /** goals.last_step 的 do：带详情快照里那张卡的身份；requestId 是这一次点击（同一次点击的重传复用） */
    fun doParams(goalId: String, requestId: String): Map<String, Any?> = buildMap {
        put("goal_id", goalId); put("action", "do"); put("item_id", itemId); put("card_revision", cardRevision); put("request_id", requestId)
        if (retry) put("retry_of", activeAttemptId)
    }
}

/** goals.update 把目标标成完成 / 不再追踪时一起结束的东西（ended） */
data class GoalEnded(val loop: Boolean, val tasks: List<String>, val plans: Int, val subGoals: List<String>) {
    val empty get() = !loop && tasks.isEmpty() && plans == 0 && subGoals.isEmpty()
}

/** 状态行（两端统一的说法）：None = 不特别标（finished / 认不出的状态） */
sealed interface LoopLine {
    data object Running : LoopLine
    data class Next(val next: LoopNext) : LoopLine
    data object WaitingNew : LoopLine
    data object Held : LoopLine
    data object Active : LoopLine
    data object Paused : LoopLine
    data object Stalled : LoopLine
    data object Failing : LoopLine
    data object None : LoopLine
}

/** schedule_key / every 拆成结构；认不出的原样放 Other，界面退回 TaskLogic.cadence */
sealed interface Sched {
    data class Every(val n: Int, val unit: Char) : Sched // unit ∈ s m h d
    data class Daily(val hour: Int, val minute: Int) : Sched
    data class Hourly(val minute: Int?) : Sched
    data class Other(val key: String) : Sched
}

data class BgRunning(val kind: String, val key: String?, val name: String?, val startedAt: Long?)
data class BgLoop(val goalId: String, val title: String, val system: Boolean, val loop: LoopInfo?, val origin: String? = null) {
    /** 「后台在做什么」里归 Familiar：系统预设目标和从别的 AI 工具接过来的 */
    val familiar get() = system || origin != null
}
data class BgJob(
    val jobId: String, val kind: String, val name: String, val scheduleKey: String?, val nextRunAt: Long?,
    val enabled: Boolean, val running: Boolean, val lastStatus: String?, val lastAt: Long?,
    /** 上次那次是被后台总暂停停下的（last_run.error = paused） */
    val lastPaused: Boolean = false,
    /** last_run.reason_code（统一词之下的细分：timeout / nothing_to_do …） */
    val lastReason: String? = null,
)
/** background.status.budget：billing = own（本机 / 自己的服务器）/ cloud（按量计费的云端 key）/ shared（朋友分享）/ none；cloudDailyTokens 0 = 不限；
 *  bgPaid：「后台也用付费 key」开没开、今天用了多少（约多少钱）、到没到上限（同 设置 › 模型，旧 Core 没有） */
data class BgBudget(val billing: String, val cloudDailyTokens: Long, val cloudDefault: Long, val tokensToday: Long, val bgPaid: BgPaid? = null)
/** candidates：从别的 AI 工具理出来、还没开做的后台候选有几件（不进目标页）；
 *  halted：这次暂停那一刻停下的活的名字；stopped / kept：暂停时停什么、不停什么（Core 按实例语言给） */
data class BgStatus(val paused: Boolean, val foreground: Boolean, val running: List<BgRunning>, val loops: List<BgLoop>, val jobs: List<BgJob>, val budget: BgBudget? = null,
                    val candidates: Int = 0,
                    val halted: List<String> = emptyList(), val stopped: List<String> = emptyList(), val kept: List<String> = emptyList())

/** 运行中心的行（runs.status.jobs_ui，Core 始终带）：话和能做的操作都是 Core 按实例语言写好的，这里只拼；端上只读它。 */
data class JobAction(val id: String, val label: String)

data class JobRow(
    val jobId: String, val kind: String, val key: String, val stopKind: String, val stopKey: String, val title: String,
    val kindLabel: String, val stageLabel: String, val state: String, val why: String, val pinText: String, val parent: String?, val actions: List<JobAction>,
    /** Core 写好的状态短词（含 orphaned）；旧 Core 没这个字段时为空，只画 why */
    val stateLabel: String = "",
) {
    /** 「类 · 阶段或标题」（生成卡片：「生成卡片 · 在判断要不要提醒你」） */
    val name: String get() = listOf(kindLabel, stageLabel.ifBlank { title }).filter { it.isNotBlank() }.joinToString(" · ")

    /** 小字：状态 · 你调过的顺序 · 为什么在等；正在做的不写为什么 */
    val note: String get() = listOf(stateLabel, pinText, if (state == "running" || state == "starting") "" else why).filter { it.isNotBlank() }.joinToString(" · ")
}

data class JobCardGen(val label: String, val text: String, val items: List<JobRow>)

data class JobsUi(val rows: List<JobRow>, val cardGen: JobCardGen?)

object LoopLogic {
    const val SYSTEM = "system"

    /** Core 时间统一按毫秒；万一给了秒也认 */
    private fun ms(v: Long?): Long? = v?.let { if (it in 1 until 100_000_000_000L) it * 1000 else it }

    fun isSystem(goal: JsonObject?) = goal?.str("source") == SYSTEM

    /** 从别的 AI 工具接过来的目标（goals.list origin 非空）：目标页单独一组 */
    fun isHandoff(goal: JsonObject?) = !goal?.str("origin").isNullOrBlank()

    /** Goal.loop；没开、旧 Core 没这个字段、不是对象 → null */
    fun of(goal: JsonObject?): LoopInfo? = parse(goal?.obj("loop"))

    fun parse(o: JsonObject?): LoopInfo? {
        if (o == null) return null
        val segs = o.obj("segments")?.entries.orEmpty().mapNotNull { (name, v) ->
            (v as? JsonObject)?.let { LoopSegment(name, it.str("progress").orEmpty(), it.str("next").orEmpty(), ms(it.long("updated_at"))) }
        }
        return LoopInfo(
            status = LoopStatus.of(o.str("status")), reason = o.str("reason")?.takeIf { it.isNotBlank() },
            doneWhen = o.str("done_when").orEmpty(), untilAt = ms(o.long("until_at")), every = o.str("every")?.takeIf { it.isNotBlank() },
            progress = o.str("progress").orEmpty(), next = o.str("next").orEmpty(),
            tried = o.arr("tried").map { it.text() }.filter { it.isNotBlank() }, segments = segs,
            rounds = (o.long("rounds") ?: 0L).toInt(), running = o.bool("running") == true,
            nextRunAt = ms(o.long("next_run_at")), waitingFor = o.str("waiting_for"),
            lastRun = o.obj("last_run")?.let(::parseRun), tokensToday = o.long("tokens_today") ?: 0L, tokensTotal = o.long("tokens_total") ?: 0L,
            held = o.str("held")?.takeIf { it.isNotBlank() },
            display = o.obj("display")?.let(::parseDisplay),
            origin = o.str("origin")?.takeIf { it.isNotBlank() },
            handoff = o.obj("handoff")?.let { Handoff(it.str("tool").orEmpty(), ShownPath.label(it.str("project").orEmpty()), ms(it.long("since"))) },
            lastStep = o.obj("last_step")?.let {
                LastStep(it.str("did").orEmpty(), it.str("where").orEmpty(), it.str("step").orEmpty(), it.str("effect").orEmpty(),
                    it.str("state") ?: "waiting", it.obj("progress")?.str("state"), it.obj("progress")?.str("label").orEmpty(),
                    ms(it.long("at")), it.str("button").orEmpty().trim(), it.str("no").orEmpty().trim(),
                    itemId = it.str("item_id")?.takeIf { s -> s.isNotBlank() }, cardRevision = it.long("card_revision"),
                    hasSnapshot = it.obj("action_snapshot") != null, activeAttemptId = it.str("active_attempt_id")?.takeIf { s -> s.isNotBlank() })
            },
        )
    }

    private fun parseDisplay(d: JsonObject) = LoopDisplay(
        on = d.bool("on") == true, state = d.str("state").orEmpty(), tone = d.str("tone") ?: "none",
        canResume = d.bool("can_resume") == true, canRunNow = d.bool("can_run_now") == true,
        next = d.obj("next")?.let { LoopNext(it.long("at_ms") ?: 0L, it.str("local_date").orEmpty(), it.str("local_time").orEmpty(), it.str("day").orEmpty(), it.bool("due") == true) },
        finish = d.str("finish"), waitingYou = d.bool("waiting_you") == true,
    )

    /** 还在等你定：列表行写「等你定」，详情出两个按钮（Core 的 display.waiting_you） */
    fun waitingYou(l: LoopInfo?) = l?.display?.waitingYou == true

    /** 目标页「等你定」组的默认露出项数：再多折成「再显示 N 项」（不把上百项摊开；刚交出的排在最前，要处理的先看到） */
    const val WAITING_FOLD = 8

    /** 这件事「最近一次有动静」：交出（变成等你定）和目标最近更新取晚的那个（毫秒）；都没有是 0 */
    fun waitingSince(goal: JsonObject): Long = maxOf(of(goal)?.lastStep?.at ?: 0L, ms(goal.long("updated_at")) ?: 0L)

    /** 目标页：停在最后一步等你定的目标拎到最前，最近的排最前（同一时间保持原顺序）；其余留在原来的组里、顺序不变 */
    fun splitWaitingYou(goals: List<JsonObject>): Pair<List<JsonObject>, List<JsonObject>> =
        goals.partition { waitingYou(of(it)) }.let { (w, rest) -> w.sortedByDescending(::waitingSince) to rest }

    /** 等你定的四行：(带标签的格式串资源, 内容)，空的不列 */
    fun lastStepRows(ls: LastStep): List<Pair<Int, String>> = listOf(
        R.string.ls_did_fmt to ls.did, R.string.ls_where_fmt to ls.where, R.string.ls_step_fmt to ls.step, R.string.ls_effect_fmt to ls.effect,
    ).filter { it.second.isNotBlank() }

    /** last_run 用 at，goals.loop.runs 的每项用 started_at */
    fun parseRun(o: JsonObject) = LoopRun(
        runId = o.str("run_id"), trigger = LoopTrigger.of(o.str("trigger")), status = LoopRunStatus.of(o.str("status"), o.str("reason_code")),
        segment = o.str("segment")?.takeIf { it.isNotBlank() }, at = ms(o.long("at") ?: o.long("started_at")), finishedAt = ms(o.long("finished_at")),
        note = o.str("note").orEmpty(), error = o.str("error")?.takeIf { it.isNotBlank() }, tokens = o.long("tokens") ?: 0L,
    )

    fun ended(o: JsonObject?): GoalEnded? = o?.let {
        GoalEnded(it.bool("loop") == true, it.objs("tasks").map { t -> t.str("title").orEmpty() }, (it.long("plans") ?: 0L).toInt(),
            it.objs("sub_goals").map { t -> t.str("title").orEmpty() }).takeUnless { e -> e.empty }
    }

    /** runs.status 里的 jobs_ui；没带这个字段（读不出来）→ null（端上显示「现在没有在跑的」） */
    fun jobsUi(resp: JsonObject): JobsUi? {
        val u = resp.obj("jobs_ui") ?: return null
        fun row(o: JsonObject) = JobRow(
            jobId = o.str("job_id").orEmpty(), kind = o.str("kind").orEmpty(), key = o.str("key").orEmpty(),
            stopKind = o.obj("stop")?.str("kind") ?: o.str("kind").orEmpty(), stopKey = o.obj("stop")?.str("key") ?: o.str("key").orEmpty(),
            title = o.str("title").orEmpty(), kindLabel = o.str("kind_label").orEmpty(), stageLabel = o.str("stage_label").orEmpty(), state = o.str("state").orEmpty(),
            why = o.str("why").orEmpty(), pinText = o.str("pin_text").orEmpty(), parent = o.str("parent")?.takeIf { it.isNotBlank() },
            actions = o.objs("actions").map { JobAction(it.str("id").orEmpty(), it.str("label").orEmpty()) }.filter { it.id.isNotBlank() && it.label.isNotBlank() },
            stateLabel = o.str("state_label").orEmpty(),
        )
        val g = u.obj("card_gen")?.let { JobCardGen(it.str("label").orEmpty(), it.str("text").orEmpty(), it.objs("items").map(::row)) }
        return JobsUi(u.objs("rows").map(::row), g)
    }

    /** 这一行的操作怎么发：取消 = runs.stop（沿用 kind / key，再带 job_id）；先做 / 往后放 / 恢复 = runs.reorder */
    fun actionRequest(r: JobRow, a: JobAction): Pair<String, Map<String, Any?>> =
        if (a.id == "cancel") "runs.stop" to mapOf("kind" to r.stopKind, "key" to r.stopKey, "job_id" to r.jobId)
        else "runs.reorder" to mapOf("pin" to a.id, "job_id" to r.jobId)

    fun runs(resp: JsonObject): List<LoopRun> = resp.objs("runs").map(::parseRun)

    /** 状态行：按 Core 的 display.state 取枚举；没有 display / off 不标 */
    fun line(l: LoopInfo): LoopLine {
        val d = l.display ?: return LoopLine.None
        return when (d.state) {
            "running" -> LoopLine.Running
            "spend_held" -> LoopLine.Held
            "scheduled" -> d.next?.let { LoopLine.Next(it) } ?: LoopLine.Active
            "due", "bg_held" -> LoopLine.Active
            "waiting_new_data" -> LoopLine.WaitingNew
            "active" -> LoopLine.Active
            "paused" -> LoopLine.Paused
            "stalled" -> LoopLine.Stalled
            "failing" -> LoopLine.Failing
            else -> LoopLine.None
        }
    }

    /** 列表行上的持续推进小标记：开着且没结束 */
    fun badge(l: LoopInfo?) = l?.display?.on == true

    fun canPause(l: LoopInfo) = l.display?.let { it.on && !it.canResume } == true
    fun canResume(l: LoopInfo) = l.display?.canResume == true
    fun canRunNow(l: LoopInfo) = l.display?.canRunNow == true
    fun isRunning(l: LoopInfo) = l.display?.state == "running"
    /** 推进中、这会儿没在跑：详情里写「下次运行」那一格 */
    fun showsNext(l: LoopInfo) = canPause(l) && !isRunning(l)
    fun isPaused(l: LoopInfo) = l.display?.state == "paused"
    /** 目标结束时一起停的，目标重新打开后给「接着推进」（op=start 沿用原来的设置） */
    fun canContinue(l: LoopInfo, system: Boolean) = !system && l.display?.finish == "goal_done"
    fun canStop(l: LoopInfo, system: Boolean) = !system && badge(l)
    /** 系统预设目标那一组的开关：开 = 在推进；结束了不给开关 */
    fun switchOn(l: LoopInfo) = canPause(l)
    /** 状态行配色：Core 的 display.tone */
    fun tone(l: LoopInfo) = l.display?.tone ?: "none"

    /** 做到哪：progress 优先，没有就把各段 progress 拼起来 */
    fun shownProgress(l: LoopInfo, sep: String = "；"): String =
        l.progress.ifBlank { l.segments.map { it.progress }.filter { it.isNotBlank() }.joinToString(sep) }

    /** 目标列表行副标题：开着持续推进且写了做到哪就用它，否则原来的 momentum → summary → description */
    fun listSubtitle(goal: JsonObject): String {
        val l = of(goal)
        if (badge(l)) shownProgress(l!!).takeIf { it.isNotBlank() }?.let { return it }
        return listOf("momentum", "summary", "description").firstNotNullOfOrNull { goal.str(it)?.takeIf { s -> s.isNotBlank() } } ?: ""
    }

    /** 暂停 / 结束原因的文案；no_progress 已由「停下了」那句说清，报错文本只在上次运行里显示 */
    fun reasonRes(reason: String?): Int? = when (reason) {
        "user" -> R.string.lp_reason_user; "done" -> R.string.lp_reason_done; "deadline" -> R.string.lp_reason_deadline; "stopped" -> R.string.lp_reason_stopped
        "goal_done" -> R.string.lp_reason_goal_done
        else -> null
    }

    /** 下次运行是否在今天（今天只写时刻，跨天带日期） */
    fun sameDay(at: Long, now: Long = System.currentTimeMillis(), zone: ZoneId = ZoneId.systemDefault()): Boolean =
        Instant.ofEpochMilli(at).atZone(zone).toLocalDate() == Instant.ofEpochMilli(now).atZone(zone).toLocalDate()

    fun schedule(key: String?): Sched? {
        if (key.isNullOrBlank()) return null
        // 数字超范围（Core 脚本曾产出 24:00、超大间隔）一律当认不出：Int 溢出会在重组里抛，界面退回 TaskLogic.cadence
        Regex("^interval@(\\d+)([smhd])$").find(key)?.let { m ->
            val n = m.groupValues[1].toIntOrNull()?.takeIf { it in 1..1_000_000 } ?: return Sched.Other(key)
            return Sched.Every(n, m.groupValues[2][0])
        }
        Regex("^daily@(\\d{1,2}):(\\d{2})$").find(key)?.let { m ->
            val h = m.groupValues[1].toInt(); val mi = m.groupValues[2].toInt()
            return if (h in 0..23 && mi in 0..59) Sched.Daily(h, mi) else Sched.Other(key)
        }
        Regex("^hourly@?(\\d{0,2})$").find(key)?.let { return Sched.Hourly(it.groupValues[1].toIntOrNull()?.takeIf { m -> m in 1..59 }) }
        return Sched.Other(key)
    }

    /** 系统预设目标的工作段名（Core register_segment 起的）认得的换成人话；认不出返回 null，界面原样显示 */
    fun segRes(name: String): Int? = when (name) {
        "images" -> R.string.lp_seg_images; "review" -> R.string.lp_seg_review; "agent_sessions" -> R.string.lp_seg_agent_sessions
        else -> null
    }

    /** 内置后台作业按 kind（ingest 再看 job_id）给用户看得懂的名字；映射不到返回 null，界面退回 name */
    fun jobNameRes(kind: String?, jobId: String?): Int? = when (kind) {
        "feed" -> R.string.lp_job_feed; "ideas" -> R.string.lp_job_ideas; "memory" -> R.string.lp_job_memory; "proactive" -> R.string.lp_job_proactive
        "relationships" -> R.string.lp_job_relationships; "alignment" -> R.string.lp_job_alignment; "studying" -> R.string.lp_job_studying
        "skill_audit" -> R.string.lp_job_skill_audit; "diary" -> R.string.lp_job_diary; "trash_purge" -> R.string.lp_job_trash_purge
        "memory_portrait" -> R.string.lp_job_memory_portrait; "quiet_moment" -> R.string.lp_job_quiet_moment; "goals_bookkeeping" -> R.string.lp_job_goals_bookkeeping
        "ingest" -> when {
            jobId?.contains("summarize") == true -> R.string.lp_job_ingest_summarize
            jobId?.contains("ttl") == true -> R.string.lp_job_ingest_ttl
            else -> null
        }
        else -> null
    }

    fun bgStatus(o: JsonObject): BgStatus = BgStatus(
        paused = o.bool("paused") == true, foreground = o.bool("foreground") == true,
        running = o.objs("running").map { BgRunning(it.str("kind").orEmpty(), it.str("key"), it.str("name")?.takeIf { n -> n.isNotBlank() }, ms(it.long("started_at"))) },
        loops = o.objs("loops").mapNotNull { r ->
            val id = r.str("goal_id") ?: return@mapNotNull null
            BgLoop(id, r.str("title").orEmpty(), r.bool("system") == true || r.str("source") == SYSTEM, parse(r.obj("loop")), r.str("origin")?.takeIf { it.isNotBlank() })
        },
        jobs = o.objs("jobs").mapNotNull { j ->
            val id = j.str("job_id") ?: return@mapNotNull null
            val lr = j.obj("last_run")
            BgJob(id, j.str("kind").orEmpty(), j.str("name").orEmpty(), j.str("schedule_key"), ms(j.long("next_run_at")),
                j.bool("enabled") != false, j.bool("running") == true, lr?.str("status"), ms(lr?.long("at")), lr?.str("error") == "paused", lr?.str("reason_code"))
        },
        budget = o.obj("budget")?.let { b ->
            BgBudget(b.str("billing").orEmpty(), b.long("cloud_daily_tokens") ?: 0L, b.long("cloud_default") ?: 0L, b.long("tokens_today") ?: 0L,
                ModelSourceLogic.parseBgPaid(b.obj("bg_paid")))
        },
        candidates = o.long("candidates")?.toInt() ?: 0,
        halted = o.objs("halted").mapNotNull { h -> h.str("name")?.takeIf { it.isNotBlank() } },
        stopped = o.obj("scope")?.arr("stopped").orEmpty().map { it.text() }.filter { it.isNotBlank() },
        kept = o.obj("scope")?.arr("kept").orEmpty().map { it.text() }.filter { it.isNotBlank() },
    )

    /** 云端 key 每日上限的几档（token；0 = 不限，排最后）：当前值不在里面就补进去（同 web lib/goalLoop capOptions） */
    fun capOptions(cur: Long): List<Long> {
        val opts = listOf(500_000L, 1_000_000L, 2_000_000L, 5_000_000L, 10_000_000L)
        return (if (cur == 0L || cur in opts) opts else (opts + cur).sorted()) + 0L
    }
}

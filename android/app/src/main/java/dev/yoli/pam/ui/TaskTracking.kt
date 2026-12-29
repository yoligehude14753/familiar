// 定时任务追踪（specs/tasks-tracking.md）：目标页「追踪」里的任务行与留意清单行、任务详情底部表（运行记录 / 立即运行 / 编辑 / 删除 / 启用开关）、
// 主聊天里任务结果消息上方的小标签与「查看运行记录」。频率与时间文案、状态词表在 TaskLogic（纯函数）。
// 用法：GoalsScreen 里 TaskRow(t, subs, onOpen, onToggle)、TaskSheet(jobId, …)；聊天里 MsgLabelRow(label, onOpen)（旧 Core 没有 label 时 TaskLabel(onOpen)）。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.icu.text.MeasureFormat
import android.icu.util.Measure
import android.icu.util.MeasureUnit
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.L
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.text
import dev.yoli.pam.proto.arr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.time.format.TextStyle
import java.time.temporal.ChronoUnit
import java.util.Locale

object TaskLogic {
    private val loc: Locale get() = L.locale()
    private val zh get() = loc.language == "zh"

    fun isHeartbeat(t: JsonObject) = t.bool("is_heartbeat") == true
    fun enabled(t: JsonObject) = t.bool("enabled") != false
    fun name(t: JsonObject) = if (isHeartbeat(t)) tr(R.string.tt_watch_list) else t.str("name")?.ifBlank { null } ?: tr(R.string.tt_untitled)

    // 时间写法和 web format.ts 一致（B3/B4 §6）：中文 24 小时「09:00」，英文 12 小时「09:00 AM」
    private fun hm(h: Int, m: Int) = LocalTime.of(h, m).format(DateTimeFormatter.ofPattern(if (zh) "HH:mm" else "hh:mm a", loc))
    private fun hm(s: String): String { val (h, m) = s.split(":").map { it.toInt() }; return hm(h, m) }
    private fun list(a: List<String>) = a.joinToString(if (zh) "、" else ", ")

    /** 解析 Core 的时间（epoch 毫秒 / 秒 / ISO）为 Instant */
    fun instant(v: String?): Instant? {
        if (v.isNullOrBlank()) return null
        v.toDoubleOrNull()?.let { n -> return Instant.ofEpochMilli(if (n < 1e11) (n * 1000).toLong() else n.toLong()) }
        return runCatching { java.time.OffsetDateTime.parse(v).toInstant() }.getOrNull()
            ?: runCatching { Instant.parse(v) }.getOrNull()
            ?: runCatching { java.time.LocalDateTime.parse(v).atZone(ZoneId.systemDefault()).toInstant() }.getOrNull()
    }

    /** 今天 / 明天 / 昨天 HH:mm，其余“M月d日 HH:mm”/“MMM d HH:mm”（B4，和 web when() 一致） */
    fun whenLabel(v: String?): String {
        val i = instant(v) ?: return ""
        val z = ZoneId.systemDefault()
        val d = i.atZone(z)
        val days = ChronoUnit.DAYS.between(LocalDate.now(z), d.toLocalDate())
        val t = hm(d.hour, d.minute)
        return when (days) {
            0L -> tr(R.string.tt_today_fmt, t); 1L -> tr(R.string.tt_tomorrow_fmt, t); -1L -> tr(R.string.tt_yesterday_fmt, t)
            else -> d.format(DateTimeFormatter.ofPattern(if (zh) "M月d日" else "MMM d", loc)) + " " + t
        }
    }

    /** schedule_key 的人话（B3，与 web format.ts schedule() 同一套）；认不出写“自定义频率” */
    fun cadence(key: String?): String {
        if (key.isNullOrBlank()) return ""
        // 脏值（24:00、13 月、超大间隔）解析会抛：整行画不出来会带崩整页，统一退成「自定义频率」
        return runCatching { cadenceOf(key) }.getOrElse { tr(R.string.tt_custom_schedule) }
    }

    private fun cadenceOf(key: String): String {
        Regex("^daily@(\\d{1,2}:\\d{2})$").find(key)?.let { return tr(R.string.tt_daily_fmt, hm(it.groupValues[1])) }
        Regex("^weekly@([a-z,]+)-(\\d{1,2}:\\d{2})$", RegexOption.IGNORE_CASE).find(key)?.let { m ->
            val days = m.groupValues[1].split(",").map { d ->
                val i = listOf("mon", "tue", "wed", "thu", "fri", "sat", "sun").indexOf(d.lowercase())
                if (i < 0) d else java.time.DayOfWeek.of(i + 1).getDisplayName(TextStyle.SHORT, loc)
            }
            return tr(R.string.tt_weekly_fmt, list(days), hm(m.groupValues[2]))
        }
        Regex("^monthly@([\\d,]+)-(\\d{1,2}:\\d{2})$").find(key)?.let { return tr(R.string.tt_monthly_fmt, list(it.groupValues[1].split(",")), hm(it.groupValues[2])) }
        Regex("^yearly@(\\d+):(\\d+)-(\\d{1,2}:\\d{2})$").find(key)?.let { m ->
            val md = LocalDate.of(2024, m.groupValues[1].toInt(), m.groupValues[2].toInt()).format(DateTimeFormatter.ofPattern(if (zh) "M月d日" else "MMM d", loc))
            return tr(R.string.tt_yearly_fmt, md, hm(m.groupValues[3]))
        }
        Regex("^interval@(\\d+)([smhd])$").find(key)?.let { m ->
            val u = when (m.groupValues[2]) { "s" -> MeasureUnit.SECOND; "m" -> MeasureUnit.MINUTE; "h" -> MeasureUnit.HOUR; else -> MeasureUnit.DAY }
            val n = MeasureFormat.getInstance(loc, MeasureFormat.FormatWidth.WIDE).format(Measure(m.groupValues[1].toInt(), u))
            return tr(R.string.tt_every_fmt, n)
        }
        Regex("^hourly@?(\\d{0,2})$").find(key)?.let { m -> return if (m.groupValues[1].isNotEmpty()) tr(R.string.tt_hourly_at_fmt, m.groupValues[1]) else tr(R.string.tt_hourly) }
        Regex("^runonce@(.+)$").find(key)?.let { return tr(R.string.tt_once_fmt, whenLabel(it.groupValues[1])) }
        return tr(R.string.tt_custom_schedule)
    }

    /** 行副标题（B3/B4）：正在运行… / 已结束 / 已暂停（连续失败自动暂停另写） / 留意清单 / 一次性 / {频率} · 下次 {时间} */
    fun subtitle(t: JsonObject): String {
        val key = t.str("schedule_key")
        return when {
            t.str("state") == "running" -> tr(R.string.tt_running_ell)
            t.str("finished_reason") == "condition_met" -> tr(R.string.tt_done_condition)
            t.str("finished_reason") == "deadline" -> tr(R.string.tt_done_deadline)
            t.str("finished_reason") == "goal_done" -> tr(R.string.tt_done_goal)
            t.str("state") == "done" -> tr(R.string.tt_done)
            t.str("state") == "paused" || !enabled(t) -> when {  // 自动暂停（G2）：next_run_at = 下次试运行时间；为空 = 不再试运行，要用户自己打开开关
                t.str("paused_reason") != "failures" -> tr(R.string.tt_paused)
                t.str("next_run_at") != null -> tr(R.string.tt_paused_failures_retry_fmt, whenLabel(t.str("next_run_at")))
                else -> tr(R.string.tt_paused_failures_stopped)
            }
            isHeartbeat(t) -> (t.long("checklist_count") ?: 0L).toInt().let { n -> L.app?.resources?.getQuantityString(R.plurals.tt_heartbeat_sub, n, n, cadence(key)) ?: "" }
            key?.startsWith("runonce@") == true -> cadence(key)
            t.str("next_run_at") != null -> tr(R.string.tt_next_fmt, cadence(key), whenLabel(t.str("next_run_at")))
            else -> cadence(key)
        }
    }

    /** 结束条件一行（C4）：「{条件}时结束」/「{时间} 前结束」；已结束或没有条件时为空 */
    fun endLine(t: JsonObject): String = when {
        t.str("state") == "done" || t.str("finished_reason") != null -> ""
        !t.str("done_when").isNullOrBlank() -> tr(R.string.tt_ends_when_fmt, t.str("done_when")!!)
        t.str("until_at") != null -> tr(R.string.tt_ends_by_fmt, whenLabel(t.str("until_at")))
        else -> ""
    }

    /** 运行状态（C6，M44 统一词）：Core 只发 queued / running / succeeded / failed / cancelled，细分在 reason_code
     *  （failed + timeout = 超时，succeeded + nothing_to_do = 无事可做）；认不出的状态不展示内部代码 */
    fun statusLabel(s: String?, reason: String? = null) = tr(when {
        s == "failed" && reason == "timeout" -> R.string.tt_st_timeout
        s == "succeeded" && reason == "nothing_to_do" -> R.string.run_nothing_to_do
        s == "succeeded" -> R.string.succeeded; s == "failed" -> R.string.failed; s == "cancelled" -> R.string.cancelled
        s == "running" -> R.string.tt_st_running; s == "queued" -> R.string.tt_st_queued
        else -> R.string.tt_st_unknown
    })

    /** 触发方式（C7）：定时不写；手动 / 第 n 次重试 / 试运行（dependency_probe）；认不出的不写 */
    fun triggerLabel(r: JsonObject): String = when (r.str("trigger")) {
        "manual" -> tr(R.string.trig_manual)
        "retry" -> tr(R.string.tt_retry_n_fmt, ((r.long("attempt") ?: 2L) - 1).coerceAtLeast(1).toInt())
        "dependency_probe" -> tr(R.string.tt_trig_probe)
        else -> ""
    }

    /** 按错误码给固定文案（F2），不显示 Core 原文 */
    fun errText(e: Throwable) = tr(when ((e as? RpcException)?.code) {
        "not_found" -> R.string.tt_err_gone; "busy" -> R.string.tt_err_busy; "bad_request" -> R.string.tt_err_builtin; else -> R.string.tt_err_generic
    })
}

/** 一次「立即运行」到了什么地步：Pending = 还在排队或运行（继续等，不弹提示）；Quiet = 取消或认不出（不弹）。 */
enum class RunEnd { Pending, Done, Failed, Quiet }

/** 立即运行的 run 状态 → 要不要弹提示。排队中（queued）也是没结束：重连后补查看到它时不能当成「完成」 */
fun runEnd(status: String?): RunEnd = when (status) {
    // 没带 status（旧 Core 的 run_finished）也当没结束：不猜成功，交给 tasks.runs 补查
    null, "", "queued", "running" -> RunEnd.Pending
    "succeeded" -> RunEnd.Done
    "failed", "timeout" -> RunEnd.Failed
    else -> RunEnd.Quiet
}

/** 合并一项的字段（乐观更新用） */
fun JsonObject.with(vararg kv: Pair<String, Any?>): JsonObject = JsonObject(this + jsonOf(*kv))

// ---------- 追踪里的一行（B1）：图标 + 标题 + 一行副标题 + 右侧启用开关；暂停时图标和标题变淡 ----------
@Composable
fun TaskRow(t: JsonObject, subs: Boolean, onOpen: () -> Unit, hl: Boolean = false, onToggle: (Boolean) -> Unit) {
    val on = TaskLogic.enabled(t)
    val name = TaskLogic.name(t)
    Row(
        Modifier.fillMaxWidth().padding(bottom = 8.dp).heightIn(min = 56.dp).clip(RoundedCornerShape(16.dp)).background(if (hl) Muse.highlight else Muse.surface).border(1.dp, if (hl) Muse.accent else Muse.divider, RoundedCornerShape(16.dp))
            .clickable(onClickLabel = tr(R.string.tt_open_detail), onClick = onOpen).padding(12.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(if (TaskLogic.isHeartbeat(t)) FamiliarIcons.eye else FamiliarIcons.clock, null, tint = Muse.textTertiary,
            modifier = Modifier.size(20.dp).alpha(if (on) 1f else 0.5f))
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(name, style = MuseType.list, color = if (on) Muse.text else Muse.textSecondary, maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (subs) Text(TaskLogic.subtitle(t), style = MuseType.caption, color = Muse.textSecondary, maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
        if (t.str("state") != "done") TaskSwitch(on, name, onToggle)
    }
}

@Composable
private fun TaskSwitch(on: Boolean, name: String, onToggle: (Boolean) -> Unit) {
    val label = if (on) tr(R.string.tt_pause_fmt, name) else tr(R.string.tt_resume_fmt, name)
    Switch(on, onToggle, modifier = Modifier.semantics { contentDescription = label },
        colors = SwitchDefaults.colors(checkedTrackColor = Muse.accent, checkedThumbColor = Muse.surface, uncheckedTrackColor = Muse.fill, uncheckedBorderColor = Muse.divider, uncheckedThumbColor = Muse.textTertiary))
}

// ---------- 任务详情（C1–C12）：标题 + 副标题 + 开关；立即运行 / 编辑 / 删除；留意的事项；运行记录 ----------
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TaskSheet(
    jobId: String, fromList: JsonObject?, hlRun: String?, onDismiss: () -> Unit,
    onToggle: (JsonObject, Boolean) -> Unit, onRun: (JsonObject) -> Unit, onEdit: (JsonObject) -> Unit, onDelete: (JsonObject) -> Unit,
    onOpenMessage: (String?, String?) -> Unit,
) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    var data by remember(jobId) { mutableStateOf<JsonObject?>(null) }
    var failed by remember(jobId) { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(jobId, tick) {
        failed = false
        try {
            data = g.client.request("tasks.runs", jsonOf("job_id" to jobId, "limit" to 100)); failed = false
        } catch (e: CancellationException) { throw e } catch (e: Exception) {
            if ((e as? RpcException)?.code == "not_found") { snack.show(tr(R.string.tt_err_gone)); onDismiss() } else failed = true
        }
    }
    LaunchedEffect(jobId) { g.client.events.collect { if (it.event == "tasks.updated" && (it.payload.str("job_id") ?: jobId) == jobId) tick++ } }
    // 重连后重拉一次：断线期间错过的运行状态（F3）
    LaunchedEffect(jobId) { var first = true; g.client.state.collect { if (it is dev.yoli.pam.net.ConnState.Connected) { if (!first) tick++; first = false } } }
    var grantsGone by remember(jobId) { mutableStateOf(setOf<String>()) }
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    // 列表里的乐观状态（开关、刚点的立即运行）优先于这里上次拉到的
    val base = data?.obj("task")
    val t = base?.let { b -> if (fromList != null) b.with("enabled" to TaskLogic.enabled(fromList), "state" to fromList.str("state")) else b } ?: fromList
    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = Muse.surface) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).padding(bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (t == null) {  // 还没拉到：和 web 一样先给“定时任务”标题 + 骨架
                Text(tr(R.string.tt_label), style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
                if (failed) RunsError { tick++ } else RunsSkeleton(); return@Column
            }
            val name = TaskLogic.name(t)
            val running = t.str("state") == "running"
            Text(name, style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(TaskLogic.subtitle(t), style = MuseType.section, color = Muse.textSecondary, modifier = Modifier.weight(1f))
                if (t.str("state") != "done") TaskSwitch(TaskLogic.enabled(t), name) { onToggle(t, it) }
            }
            TaskLogic.endLine(t).takeIf { it.isNotEmpty() }?.let { Text(it, style = MuseType.body, color = Muse.textSecondary) }
            androidx.compose.foundation.layout.FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp), itemVerticalAlignment = Alignment.CenterVertically) {
                // 三个按钮同一种浅底胶囊，删除用 destructive 字色（和 web btn sm / danger-text 一致）
                if (t.str("state") != "done") ActionPill(if (running) tr(R.string.tt_running_ell) else tr(R.string.run_now), FamiliarIcons.play, enabled = !running) { onRun(t) }
                ActionPill(tr(R.string.tt_edit), FamiliarIcons.edit) { onEdit(t) }
                if (!TaskLogic.isHeartbeat(t)) ActionPill(tr(R.string.delete), FamiliarIcons.trash, color = Muse.destructive) { onDelete(t) }
            }
            if (TaskLogic.isHeartbeat(t)) Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(tr(R.string.tt_watch_items), style = MuseType.section, modifier = Modifier.semantics { heading() })
                base?.arr("checklist").orEmpty().forEach { Text("• " + it.text(), style = MuseType.body) }
            }
            // 只对这个定时任务记下的放行 / 拒绝（C11），可撤销
            val grants = data?.objs("grants").orEmpty().filter { it.str("grant_id") !in grantsGone }
            if (grants.isNotEmpty()) Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(tr(R.string.tt_grants), style = MuseType.section, modifier = Modifier.semantics { heading() })
                grants.forEach { gr ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(grantLabel(gr), style = MuseType.body, modifier = Modifier.weight(1f))
                        Text(tr(R.string.np_revoke), style = MuseType.caption, color = Muse.accent,
                            modifier = Modifier.clip(RoundedCornerShape(6.dp)).clickable(role = androidx.compose.ui.semantics.Role.Button) {
                                val id = gr.str("grant_id") ?: return@clickable
                                grantsGone = grantsGone + id
                                scope.launch {
                                    runCatching { g.client.request("grants.revoke", jsonOf("grant_id" to id)) }.onFailure { e ->
                                        when (PrefRecon.revokeOutcome(e)) {
                                            PrefRecon.Revoke.Done -> {}
                                            PrefRecon.Revoke.Reload -> { grantsGone = grantsGone - id; tick++ } // 结果不明：重拉，以 Core 现在的为准
                                            PrefRecon.Revoke.Rollback -> { grantsGone = grantsGone - id; snack.show(tr(R.string.tt_err_generic)) }
                                        }
                                    }
                                }
                            }.padding(horizontal = 8.dp, vertical = 6.dp))
                    }
                }
            }
            Text(tr(R.string.run_history), style = MuseType.section, modifier = Modifier.padding(top = 4.dp).semantics { heading() })
            val runs = data?.objs("runs")
            when {
                runs == null && failed -> RunsError { tick++ }
                runs == null -> RunsSkeleton()
                runs.isEmpty() -> Text(tr(R.string.tt_never_run), style = MuseType.body, color = Muse.textSecondary)
                else -> Column { runs.forEach { r -> RunRow(r, r.str("run_id") == hlRun, !TaskLogic.isHeartbeat(t)) { onOpenMessage(r.str("session_id"), r.str("message_id")) } } }
            }
        }
    }
}

@Composable
private fun ActionPill(text: String, icon: androidx.compose.ui.graphics.vector.ImageVector, enabled: Boolean = true, color: androidx.compose.ui.graphics.Color = Muse.text, onClick: () -> Unit) {
    Row(
        Modifier.clip(RoundedCornerShape(50)).background(Muse.fill).clickable(enabled = enabled, role = androidx.compose.ui.semantics.Role.Button, onClick = onClick)
            .heightIn(min = 44.dp).padding(horizontal = 12.dp, vertical = 7.dp).alpha(if (enabled) 1f else 0.45f),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Icon(icon, null, Modifier.size(18.dp), tint = color)
        Text(text, style = androidx.compose.material3.MaterialTheme.typography.labelMedium, color = color)
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun RunRow(r: JsonObject, hl: Boolean, canOpen: Boolean, onOpen: () -> Unit) {
    // 从聊天「查看运行记录」进来：把这次的那条滚到可见位置（D4，和 web scrollIntoView 一致）
    val bring = remember { BringIntoViewRequester() }
    LaunchedEffect(hl) { if (hl) { delay(150); bring.bringIntoView() } }
    val st = r.str("status")
    val (fg, bg) = when (st) {
        "succeeded" -> Muse.success to Muse.successFill
        "failed" -> Muse.destructive to Muse.destructiveFill
        "running" -> Muse.accent to Muse.accentSoft
        else -> Muse.textSecondary to Muse.fill
    }
    val trig = TaskLogic.triggerLabel(r)
    val linked = canOpen && !r.str("message_id").isNullOrBlank()
    Row(
        Modifier.fillMaxWidth().bringIntoViewRequester(bring).clip(RoundedCornerShape(10.dp))
            .background(if (hl) Muse.highlight else androidx.compose.ui.graphics.Color.Transparent)
            .then(if (linked) Modifier.clickable(role = androidx.compose.ui.semantics.Role.Button, onClickLabel = tr(R.string.jump_result), onClick = onOpen) else Modifier)
            .heightIn(min = 48.dp).padding(vertical = 8.dp, horizontal = if (hl) 8.dp else 0.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Chip(TaskLogic.statusLabel(st, r.str("reason_code")), fg, bg)
        Text(TaskLogic.whenLabel(r.str("scheduled_for") ?: r.str("started_at")) + if (trig.isNotEmpty()) " · $trig" else "", style = MuseType.bodyCompact, modifier = Modifier.weight(1f))
        if (linked) Icon(FamiliarIcons.chev, tr(R.string.tt_view_message), Modifier.size(18.dp), tint = Muse.textSecondary)
    }
}

@Composable
private fun RunsSkeleton() {
    Column(Modifier.semantics(mergeDescendants = true) { contentDescription = tr(R.string.loading) }, verticalArrangement = Arrangement.spacedBy(12.dp)) {
        repeat(2) { Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) { SkeletonBar(0.2f, 14.dp); SkeletonBar(0.5f, 14.dp) } }
    }
}

@Composable
private fun RunsError(onRetry: () -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(tr(R.string.tt_runs_failed), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.weight(1f, fill = false))
        Text(tr(R.string.tt_try_again), style = MuseType.body, color = Muse.accent,
            modifier = Modifier.padding(start = 8.dp).clip(RoundedCornerShape(6.dp)).clickable(onClickLabel = tr(R.string.tt_try_again), onClick = onRetry).padding(horizontal = 8.dp, vertical = 10.dp))
    }
}

// ---------- 主聊天：任务结果消息上方的小标签（D3/D4）：时钟 + “定时任务”，同一行右侧「查看运行记录」。不显示任务名（F02：测试/内部任务名不进聊天） ----------
@Composable
fun TaskLabel(onOpen: () -> Unit) {
    Row(Modifier.clip(RoundedCornerShape(8.dp)).clickable(role = androidx.compose.ui.semantics.Role.Button, onClick = onOpen).heightIn(min = 44.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Icon(FamiliarIcons.clock, null, Modifier.size(18.dp), tint = Muse.textSecondary)
        Text(tr(R.string.tt_label), style = MuseType.section)
        Text(tr(R.string.tt_view_runs), style = MuseType.caption, color = Muse.link)
    }
}

// 消息标签只提供类别、有效标题和状态。导航目标沿用原始数据，读屏名称取自可见内容。
@Composable
fun MsgLabelRow(l: MsgLabel, onOpen: (() -> Unit)?, onUp: ((Int) -> (() -> Unit)?)? = null) {
    val icon = when (l.kind) { "goal" -> FamiliarIcons.goal; "task" -> FamiliarIcons.clock; "follow" -> FamiliarIcons.eye; "reminder" -> FamiliarIcons.bell; else -> FamiliarIcons.sparkle }
    val title = GoalViewLogic.displayTitle(DiscoveryLogic.shownTopic(l.title)).takeIf { it.isNotBlank() && it != l.cat }
    val note = DiscoveryLogic.source(l.from).takeUnless { it.removePrefix("来自：").removePrefix("From: ").trim() == title }
    val button = androidx.compose.ui.semantics.Role.Button
    Column(Modifier.fillMaxWidth(BUBBLE_MAX).padding(bottom = 4.dp)) {
        if (l.chain.isNotEmpty()) androidx.compose.foundation.layout.FlowRow(
            horizontalArrangement = Arrangement.spacedBy(6.dp), itemVerticalAlignment = Alignment.CenterVertically,
        ) {
            l.chain.forEachIndexed { i, n ->
                val open = onUp?.invoke(i)
                val name = DiscoveryLogic.shownTopic(ShownPath.label(n.name))
                if (name.isBlank()) return@forEachIndexed
                Row(Modifier.then(if (open == null) Modifier else Modifier.clip(RoundedCornerShape(8.dp))
                    .clickable(role = button, onClick = open).heightIn(min = 44.dp)),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(name, style = MuseType.caption, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                    Icon(FamiliarIcons.chev, null, Modifier.size(16.dp), tint = Muse.textTertiary)
                }
            }
        }
        Row(Modifier.then(if (onOpen == null) Modifier else Modifier.clip(RoundedCornerShape(8.dp))
            .clickable(role = button, onClick = onOpen).heightIn(min = 44.dp)).padding(vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Icon(icon, null, Modifier.size(18.dp), tint = Muse.textSecondary)
            Column(Modifier.weight(1f, fill = false)) {
                androidx.compose.foundation.layout.FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), itemVerticalAlignment = Alignment.CenterVertically) {
                    Text(l.cat, style = MuseType.section)
                    l.status?.takeUnless { it == l.cat || it == title }?.let { Text(it, style = MuseType.caption, color = if (l.tone == "bad") Muse.destructive else Muse.textSecondary) }
                }
                if (title != null) Text(title, style = MuseType.list, maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
            if (onOpen != null) Icon(FamiliarIcons.chev, null, Modifier.size(16.dp), tint = Muse.textTertiary)
        }
        if (!note.isNullOrBlank()) Text(note, style = MuseType.caption, maxLines = 2, overflow = TextOverflow.Ellipsis)
    }
}

// ---------- 立即运行结束的提示（C2）：放在 MainScaffold 里，不跟目标页走，切到聊天或别的 tab 也会提示 ----------
object TaskRunWatch {
    val runs = java.util.concurrent.ConcurrentHashMap<String, String>() // 自己点了「立即运行」的 run_id → job_id
}

@Composable
fun TaskRunWatcher(onLocate: (String?, String?) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    fun done(status: String?, mid: String?) = when (runEnd(status)) {
        RunEnd.Failed -> snack.show(tr(R.string.tt_run_failed))
        RunEnd.Pending, RunEnd.Quiet -> {}
        RunEnd.Done -> snack.show(tr(R.string.tt_run_done), action = if (mid != null) tr(R.string.tt_view_message) else null) { onLocate(null, mid) }
    }
    LaunchedEffect(Unit) {
        g.client.events.collect { ev ->
            val p = ev.payload
            val rid = p.str("run_id")
            if (ev.event != "tasks.updated" || p.str("change") != "run_finished" || rid == null) return@collect
            val jid = TaskRunWatch.runs[rid] ?: return@collect
            if (runEnd(p.str("status")) != RunEnd.Pending) { if (TaskRunWatch.runs.remove(rid) != null) done(p.str("status"), p.str("message_id")) }
            else runCatching { g.client.request("tasks.runs", jsonOf("job_id" to jid, "limit" to 20)).objs("runs") }.onSuccess { rs ->
                // 旧 Core 的结束事件不带 status：按 tasks.runs 补查一次，到了终态才提示
                val r = rs.firstOrNull { it.str("run_id") == rid }
                if (r == null) TaskRunWatch.runs.remove(rid)
                else if (runEnd(r.str("status")) != RunEnd.Pending && TaskRunWatch.runs.remove(rid) != null) done(r.str("status"), r.str("message_id"))
            }
        }
    }
    // 断线期间错过的结束事件：重连后按 tasks.runs 补一次
    LaunchedEffect(Unit) {
        g.client.state.collect { st ->
            if (st !is dev.yoli.pam.net.ConnState.Connected) return@collect
            for ((rid, jid) in TaskRunWatch.runs.toMap()) {
                runCatching { g.client.request("tasks.runs", jsonOf("job_id" to jid, "limit" to 20)).objs("runs") }
                    .onSuccess { rs ->
                        val r = rs.firstOrNull { it.str("run_id") == rid }
                        if (r == null) TaskRunWatch.runs.remove(rid)
                        else if (runEnd(r.str("status")) != RunEnd.Pending && TaskRunWatch.runs.remove(rid) != null) done(r.str("status"), r.str("message_id"))
                    }
                    .onFailure { e -> if ((e as? RpcException)?.code == "not_found") TaskRunWatch.runs.remove(rid) }
            }
        }
    }
}

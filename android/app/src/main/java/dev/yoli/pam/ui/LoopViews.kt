// 持续推进（loop）的界面件：列表行上的状态行、「Familiar 自己在做的事」一行、目标详情的「持续推进」卡与「最近几圈」、
// 「让 Familiar 持续推进」小表单、「后台在做什么」底部弹层（只读总览 + 总暂停）。接过来的目标的「差一步」短卡和底部按钮在 GoalParts.kt（T-079）。逻辑在 LoopLogic（纯函数），这里只取文案和画。
// Core：goals.loop.update / goals.loop.runs / background.status / background.pause；事件 goal.updated / background.updated（proto/CONTRACT.md）。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.RadioButtonDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.L
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import java.text.NumberFormat
import java.time.Instant
import java.time.LocalTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/** 文案层：按 LoopLogic 的结果取资源 */
object LoopText {
    private val zh get() = L.locale().language == "zh"

    private fun hm(h: Int, m: Int) = LocalTime.of(h, m).format(DateTimeFormatter.ofPattern(if (zh) "HH:mm" else "hh:mm a", L.locale()))

    /** 今天只写时刻，跨天带日期（明天 / M月d日） */
    fun whenText(at: Long): String =
        if (LoopLogic.sameDay(at)) Instant.ofEpochMilli(at).atZone(ZoneId.systemDefault()).let { hm(it.hour, it.minute) } else TaskLogic.whenLabel(at.toString())

    /** Core 给了 day / local_time：今天只写时刻，其余带日期 */
    fun nextText(n: LoopNext): String = if (n.day == "today") n.localTime else TaskLogic.whenLabel(n.atMs.toString())

    fun line(l: LoopInfo): String? = when (val x = LoopLogic.line(l)) {
        LoopLine.Running -> tr(R.string.lp_running)
        is LoopLine.Next -> tr(R.string.lp_next_fmt, nextText(x.next))
        LoopLine.WaitingNew -> tr(R.string.lp_waiting_new)
        LoopLine.Held -> tr(R.string.lp_held)
        LoopLine.Active -> tr(R.string.lp_active)
        LoopLine.Paused -> tr(R.string.lp_paused)
        LoopLine.Stalled -> tr(R.string.lp_stalled)
        LoopLine.Failing -> tr(R.string.lp_failing)
        LoopLine.None -> null
    }

    fun sched(key: String?): String = when (val s = LoopLogic.schedule(key)) {
        null -> ""
        is Sched.Every -> when (s.unit) {
            's' -> tr(R.string.lp_sched_every_sec_fmt, s.n)
            'm' -> if (s.n == 1) tr(R.string.lp_sched_every_minute) else tr(R.string.lp_sched_every_min_fmt, s.n)
            'h' -> if (s.n == 1) tr(R.string.lp_sched_every_hour) else tr(R.string.lp_sched_every_hour_fmt, s.n)
            else -> if (s.n == 1) tr(R.string.lp_sched_every_day) else tr(R.string.lp_sched_every_day_fmt, s.n)
        }
        is Sched.Daily -> tr(R.string.lp_sched_daily_fmt, hm(s.hour.coerceIn(0, 23), s.minute.coerceIn(0, 59)))
        is Sched.Hourly -> if (s.minute == null) tr(R.string.lp_sched_every_hour) else tr(R.string.lp_sched_hourly_at_fmt, "%02d".format(s.minute))
        is Sched.Other -> TaskLogic.cadence(s.key)
    }

    fun count(n: Long): String = NumberFormat.getIntegerInstance(L.locale()).format(n)

    fun jobName(j: BgJob): String = LoopLogic.jobNameRes(j.kind, j.jobId)?.let { tr(it) } ?: j.name.ifBlank { j.kind }

    fun segName(name: String): String = LoopLogic.segRes(name)?.let { tr(it) } ?: name

    /** bad_request 的 message 是可以直接给用户看的话；其他按错误码给固定文案 */
    fun errText(e: Throwable): String = (e as? RpcException)?.takeIf { it.code == "bad_request" && it.raw.isNotBlank() }?.raw ?: userMessage(e)

    /** 「一起结束了：持续推进、定时任务「A」「B」、子目标「C」」；没有就空串 */
    fun ended(e: GoalEnded?): String {
        if (e == null || e.empty) return ""
        val q = { xs: List<String> -> xs.joinToString(if (zh) "" else ", ") { tr(R.string.lp_ended_quote_fmt, it) } }
        val parts = listOfNotNull(
            if (e.loop) tr(R.string.lp_ended_loop) else null,
            e.tasks.takeIf { it.isNotEmpty() }?.let { tr(R.string.lp_ended_tasks_fmt, q(it)) },
            if (e.plans > 0) tr(R.string.lp_ended_plans) else null,
            e.subGoals.takeIf { it.isNotEmpty() }?.let { tr(R.string.lp_ended_subs_fmt, q(it)) },
        )
        return tr(R.string.lp_ended_fmt, parts.joinToString(if (zh) "、" else "; "))
    }

    /** 勾完成后的提示：「已完成「X」。一起结束了：…」 */
    fun doneSnack(title: String, e: GoalEnded?): String =
        ended(e).takeIf { it.isNotBlank() }?.let { tr(R.string.lp_ended_join_fmt, tr(R.string.goal_completed_fmt, title), it) } ?: tr(R.string.goal_completed_fmt, title)

    /** 「从 Claude Code 接过来 · bookkeeping · 11月3日」；没记工具的写「从别的 AI 工具接过来」 */
    fun handoffLine(h: Handoff?): String {
        if (h == null) return ""
        val day = h.since?.let { Instant.ofEpochMilli(it).atZone(ZoneId.systemDefault()).format(DateTimeFormatter.ofPattern(if (zh) "M月d日" else "MMM d", L.locale())) }
        return listOfNotNull(if (h.tool.isNotBlank()) tr(R.string.ls_from_fmt, h.tool) else tr(R.string.ls_from_other), h.project.ifBlank { null }, day).joinToString(" · ")
    }

    /** 定了之后那一行：替你做了 → 卡上的进度；不要 → 结束。不写「已结束：做到了」 */
    fun lastStepResult(ls: LastStep): String = when (ls.state) {
        "declined" -> tr(R.string.ls_declined)
        "taken" -> listOf(tr(R.string.ls_taken), ls.progressLabel).filter { it.isNotBlank() }.joinToString(" · ")
        else -> ""
    }

    fun lineColor(l: LoopInfo): Color = when (LoopLogic.tone(l)) {
        "bad", "warn" -> Muse.destructive
        "ok" -> Muse.accent
        else -> Muse.textSecondary
    }
}

/** 列表行上的「等你定」（接过来的目标停在最后一步） */
@Composable
fun WaitingYouLine(modifier: Modifier = Modifier) {
    Row(modifier, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        Icon(FamiliarIcons.hand, null, tint = Muse.warn, modifier = Modifier.size(14.dp))
        Text(tr(R.string.ls_waiting), style = MuseType.caption, color = Muse.warn, maxLines = 1)
    }
}

/** 列表行上的小标记 + 状态行 */
@Composable
fun LoopStatusLine(l: LoopInfo, modifier: Modifier = Modifier) {
    val text = LoopText.line(l) ?: tr(R.string.lp_name)
    val color = LoopText.lineColor(l)
    Row(modifier, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        Icon(FamiliarIcons.refresh, null, tint = color, modifier = Modifier.size(14.dp))
        Text(text, style = MuseType.caption, color = color, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun LoopSwitch(on: Boolean, title: String, enabled: Boolean, onToggle: (Boolean) -> Unit) {
    val label = if (on) tr(R.string.lp_pause_fmt, title) else tr(R.string.lp_resume_fmt, title)
    Switch(on, onToggle, enabled = enabled, modifier = Modifier.semantics { contentDescription = label },
        colors = SwitchDefaults.colors(checkedTrackColor = Muse.accent, checkedThumbColor = Muse.surface, uncheckedTrackColor = Muse.fill, uncheckedBorderColor = Muse.divider, uncheckedThumbColor = Muse.textTertiary))
}

/** 「Familiar 自己在做的事」一行：标题、做到哪、状态行、暂停 / 恢复开关；不能拖、不能勾完成 */
@Composable
fun SystemGoalRow(goal: JsonObject, busy: Boolean, onOpen: () -> Unit, onToggle: (Boolean) -> Unit) {
    val title = goal.str("title") ?: ""
    val l = LoopLogic.of(goal)
    Row(
        Modifier.fillMaxWidth().heightIn(min = 56.dp).clip(RoundedCornerShape(10.dp)).clickable(onClickLabel = tr(R.string.goals_open_detail), onClick = onOpen).padding(vertical = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(FamiliarIcons.sparkle, null, tint = Muse.textTertiary, modifier = Modifier.size(20.dp))
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(title, style = MuseType.cardTitle, maxLines = 2, overflow = TextOverflow.Ellipsis)
            val p = l?.let { LoopLogic.shownProgress(it) }.orEmpty().ifBlank { LoopLogic.listSubtitle(goal) }
            if (p.isNotBlank()) Text(p, style = MuseType.body, color = Muse.textSecondary, maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (l != null && LoopLogic.badge(l)) LoopStatusLine(l)
        }
        if (l != null && LoopLogic.badge(l)) LoopSwitch(LoopLogic.switchOn(l), title, !busy, onToggle)
    }
}

@Composable
private fun LoopField(label: String, value: String, color: Color = Muse.text) {
    Column(Modifier.fillMaxWidth().padding(top = 10.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(label, style = MuseType.caption)
        Text(value, style = MuseType.body, color = color)
    }
}

/** 一圈的一行：时间 · 为什么醒 · 结果，下面是这一圈做了什么 */
@Composable
private fun RunLine(r: LoopRun, showTrigger: Boolean) {
    val parts = listOfNotNull(
        r.at?.let { TaskLogic.whenLabel(it.toString()) },
        r.segment?.let { LoopText.segName(it) },
        if (showTrigger) r.trigger.res?.let { tr(it) } else null,
        tr(r.status.res),
    )
    Column(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(parts.joinToString(" · "), style = MuseType.body, color = if (r.status == LoopRunStatus.Failed) Muse.destructive else Muse.text)
        if (r.note.isNotBlank()) Text(r.note, style = MuseType.body, color = Muse.textSecondary)
        if (r.status == LoopRunStatus.Failed && r.error != null) Text(r.error, style = MuseType.caption, maxLines = 2, overflow = TextOverflow.Ellipsis)
    }
}

/**
 * 目标详情的「持续推进」卡。system = 系统预设目标：显示各段，操作只有暂停 / 恢复 / 立即跑一圈。
 * onOp(op) 发 goals.loop.update，成功返回 true；失败的提示由调用方给。
 */
@Composable
fun LoopCard(goalId: String, l: LoopInfo, system: Boolean, onOp: suspend (String) -> Boolean, goalActive: Boolean = true) {
    val g = LocalGraph.current
    val scope = rememberCoroutineScope()
    var busy by remember(goalId) { mutableStateOf(false) }
    var confirmStop by remember(goalId) { mutableStateOf(false) }
    fun op(name: String) { if (busy) return; busy = true; scope.launch { try { onOp(name) } finally { busy = false } } }

    MuseCard(Modifier.padding(top = 20.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Icon(FamiliarIcons.refresh, null, tint = Muse.accent, modifier = Modifier.size(18.dp))
            Text(tr(R.string.lp_name), style = MuseType.section, modifier = Modifier.semantics { heading() })
        }
        if (!LoopLogic.badge(l)) {
            Text(listOfNotNull(tr(R.string.lp_finished), LoopLogic.reasonRes(l.reason)?.let { tr(it) }).joinToString(" · "),
                style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(top = 4.dp))
        } else {
            LoopText.line(l)?.let { Text(it, style = MuseType.body, color = LoopText.lineColor(l), modifier = Modifier.padding(top = 4.dp)) }
            if (LoopLogic.isPaused(l)) LoopLogic.reasonRes(l.reason)?.let { Text(tr(it), style = MuseType.caption, modifier = Modifier.padding(top = 2.dp)) }
        }

        if (!system) LoopField(tr(R.string.lp_done_when), l.doneWhen.ifBlank { tr(R.string.lp_forever) })
        l.untilAt?.let { LoopField(tr(R.string.lp_until), TaskLogic.whenLabel(it.toString())) }
        l.every?.let { LoopText.sched(it).takeIf { s -> s.isNotBlank() }?.let { s -> LoopField(tr(R.string.lp_pace), s) } }
        if (l.progress.isNotBlank()) LoopField(tr(R.string.lp_progress), l.progress)
        if (l.next.isNotBlank()) LoopField(tr(R.string.lp_next_step), l.next)
        if (l.tried.isNotEmpty()) LoopField(tr(R.string.lp_tried), l.tried.joinToString("\n") { "• $it" }, Muse.textSecondary)
        l.segments.forEach { s ->
            Column(Modifier.fillMaxWidth().padding(top = 10.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(LoopText.segName(s.name), style = MuseType.caption)
                if (s.progress.isNotBlank()) Text(s.progress, style = MuseType.body)
                if (s.next.isNotBlank()) Text(tr(R.string.lp_segment_next_fmt, s.next), style = MuseType.body, color = Muse.textSecondary)
                s.updatedAt?.let { Text(tr(R.string.lp_segment_updated_fmt, TaskLogic.whenLabel(it.toString())), style = MuseType.caption) }
            }
        }

        l.lastRun?.let { r ->
            Column(Modifier.fillMaxWidth().padding(top = 10.dp)) {
                Text(tr(R.string.lp_last_run), style = MuseType.caption)
                RunLine(r, showTrigger = false)
            }
        }
        if (LoopLogic.showsNext(l)) {
            when {
                l.display?.next != null -> LoopField(tr(R.string.lp_next_run), TaskLogic.whenLabel(l.display.next.atMs.toString()))
                l.display?.state == "waiting_new_data" -> LoopField(tr(R.string.lp_next_run), tr(R.string.lp_waiting_new))
            }
        }
        LoopField(tr(R.string.lp_usage), tr(R.string.lp_usage_fmt, LoopText.count(l.tokensToday), LoopText.count(l.tokensTotal)))
        LoopField(tr(R.string.lp_rounds), LoopText.count(l.rounds.toLong()))

        if (LoopLogic.badge(l)) Row(Modifier.padding(top = 14.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (LoopLogic.canPause(l)) Pill(tr(R.string.lp_pause), { op("pause") }, enabled = !busy, compact = true)
            if (LoopLogic.canResume(l)) Pill(tr(R.string.lp_resume), { op("resume") }, kind = PillKind.Primary, enabled = !busy, compact = true)
            if (LoopLogic.canPause(l)) Pill(if (LoopLogic.isRunning(l)) tr(R.string.lp_running) else tr(R.string.lp_run_now), { op("run") }, enabled = !busy && LoopLogic.canRunNow(l), compact = true)
            if (LoopLogic.canStop(l, system)) Pill(tr(R.string.lp_stop), { confirmStop = true }, kind = PillKind.Ghost, enabled = !busy, compact = true)
        } else if (goalActive && LoopLogic.canContinue(l, system)) Row(Modifier.padding(top = 14.dp)) {
            Pill(tr(R.string.lp_continue), { op("start") }, kind = PillKind.Primary, enabled = !busy, compact = true)
        }

        // 最近几圈：展开时才拉，这一圈有变化（圈数 / 上次运行）再重拉
        var open by remember(goalId) { mutableStateOf(false) }
        var runs by remember(goalId) { mutableStateOf<List<LoopRun>?>(null) }
        var failed by remember(goalId) { mutableStateOf(false) }
        var tick by remember(goalId) { mutableIntStateOf(0) }
        LaunchedEffect(open, goalId, l.rounds, l.lastRun?.runId, l.lastRun?.status, tick) {
            if (!open) return@LaunchedEffect
            try {
                runs = LoopLogic.runs(g.client.request("goals.loop.runs", jsonOf("goal_id" to goalId, "limit" to 10))); failed = false
            } catch (e: CancellationException) { throw e } catch (_: Exception) { failed = true }
        }
        HorizontalDivider(Modifier.padding(top = 14.dp), color = Muse.divider)
        Row(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).clickable(onClickLabel = tr(R.string.lp_recent_runs), role = Role.Button) { open = !open }
                .semantics(mergeDescendants = true) { stateDescription = if (open) tr(R.string.expanded) else tr(R.string.collapsed) }
                .padding(vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(tr(R.string.lp_recent_runs), style = MuseType.body, modifier = Modifier.weight(1f))
            Icon(FamiliarIcons.down, null, tint = Muse.textTertiary, modifier = Modifier.size(18.dp).rotate(if (open) 180f else 0f))
        }
        if (open) {
            val list = runs
            when {
                list == null && failed -> Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(tr(R.string.goals_load_failed), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.weight(1f, fill = false))
                    TextButton({ tick++ }) { Text(tr(R.string.retry), color = Muse.accent) }
                }
                list == null -> LoadingDots()
                list.isEmpty() -> Text(tr(R.string.lp_runs_empty), style = MuseType.body, color = Muse.textSecondary)
                else -> list.forEach { RunLine(it, showTrigger = true) }
            }
        }
    }

    if (confirmStop) AlertDialog(
        onDismissRequest = { confirmStop = false },
        title = { Text(tr(R.string.lp_stop_q), style = MuseType.cardTitle) },
        text = { Text(tr(R.string.lp_stop_body), style = MuseType.body) },
        confirmButton = { TextButton({ confirmStop = false; op("stop") }) { Text(tr(R.string.lp_stop), color = Muse.destructive) } },
        dismissButton = { TextButton({ confirmStop = false }) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 「让 Familiar 持续推进」：结束条件（可空）+ 节奏（让它自己定 / 每 2 小时 / 每天 9 点）→ op=start */
@Composable
fun StartLoopDialog(onDismiss: () -> Unit, onStart: suspend (doneWhen: String, every: String?) -> Boolean) {
    var text by remember { mutableStateOf("") }
    var every by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val paces = listOf(null to R.string.lp_pace_auto, "interval@2h" to R.string.lp_pace_2h, "daily@09:00" to R.string.lp_pace_daily9)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(tr(R.string.lp_start_menu), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                Text(tr(R.string.lp_start_intro), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(bottom = 12.dp))
                OutlinedTextField(text, { text = it }, Modifier.fillMaxWidth(), maxLines = 4, textStyle = MuseType.body,
                    placeholder = { Text(tr(R.string.lp_done_when_hint), style = MuseType.body, color = Muse.textTertiary) })
                Text(tr(R.string.lp_pace), style = MuseType.caption, modifier = Modifier.padding(top = 14.dp, bottom = 4.dp))
                paces.forEach { (v, res) ->
                    Row(
                        Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).selectable(every == v, role = Role.RadioButton) { every = v }.padding(vertical = 2.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        RadioButton(every == v, null, colors = RadioButtonDefaults.colors(selectedColor = Muse.accent, unselectedColor = Muse.textTertiary))
                        Text(tr(res), style = MuseType.body, modifier = Modifier.padding(start = 8.dp))
                    }
                }
            }
        },
        confirmButton = {
            TextButton({
                if (busy) return@TextButton
                busy = true
                scope.launch { try { onStart(text.trim(), every) } finally { busy = false } }
            }, enabled = !busy) { Text(tr(R.string.lp_start), color = if (busy) Muse.textTertiary else Muse.accent) }
        },
        dismissButton = { TextButton(onDismiss) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 统一行：每行「类 · 阶段或标题」+ 小字（Core 写好的），有操作的右边一个「⋯」；生成卡片汇总一行、点开才是逐条。
 *  行按 jobId 给 key（A20-001）：状态一变行会重排 / 增减，只按位置复用会让「⋯」菜单和它记住的状态挂到别的作业上。 */
@Composable
private fun JobsRows(ui: JobsUi, busy: Set<String>, stopping: Map<String, String>, onAct: (JobRow, JobAction) -> Unit) {
    if (ui.rows.isEmpty() && ui.cardGen == null) BgNote(tr(R.string.lp_bg_running_empty))
    ui.rows.forEach { r -> key(r.jobId) { JobRowView(r, r.jobId in busy, stopping.containsKey(r.jobId), onAct) } }
    ui.cardGen?.let { g ->
        var open by remember { mutableStateOf(false) }
        Row(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).clickable(onClickLabel = g.label) { open = !open }.padding(vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(g.label, style = MuseType.body)
                Text(g.text, style = MuseType.caption)
            }
            Text(if (open) "▾" else "▸", style = MuseType.body, color = Muse.textSecondary)
        }
        if (open) Column(Modifier.padding(start = 12.dp)) { g.items.forEach { r -> key(r.jobId) { JobRowView(r, r.jobId in busy, stopping.containsKey(r.jobId), onAct) } } }
    }
}

@Composable
private fun JobRowView(r: JobRow, busy: Boolean, stopping: Boolean, onAct: (JobRow, JobAction) -> Unit) {
    var menu by remember(r.jobId) { mutableStateOf(false) }
    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp, horizontal = if (r.parent != null) 12.dp else 0.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(r.name, style = MuseType.body, maxLines = 2, overflow = TextOverflow.Ellipsis)
            // 取消已提交、执行体还在退出：这一行只写「正在停止」，不再写原来的状态词（RunStop）
            val (noteRes, noteText) = RunStop.note(r, stopping)
            // 状态变了（走了下一步、开始停、停稳了）：菜单里那几项说的是旧状态，收起来，别让人对着过期动作点下去
            LaunchedEffect(noteRes, noteText, busy, stopping) { menu = false }
            when {
                noteRes != null -> Text(tr(noteRes), style = MuseType.caption, color = Muse.warn)
                !noteText.isNullOrBlank() -> Text(noteText, style = MuseType.caption)
            }
        }
        if (r.actions.isNotEmpty()) Box {
            TextButton({ menu = true }, enabled = !busy && !stopping) { Text("⋯", color = Muse.accent) }
            DropdownMenu(menu, { menu = false }, containerColor = Muse.surface) {
                r.actions.forEach { a -> DropdownMenuItem(text = { Text(a.label, style = MuseType.body) }, onClick = { menu = false; onAct(r, a) }) }
            }
        }
    }
}

/** 「后台在做什么」：顶部总暂停 + 说明；正在做；持续推进（你的 / Familiar 自己的）；内置后台作业（只读） */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun BackgroundSheet(onDismiss: () -> Unit, onOpenGoal: (String) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val st = rememberLoader { LoopLogic.bgStatus(g.client.request("background.status")) }
    var pausedLocal by remember { mutableStateOf<Boolean?>(null) } // 开关的乐观值，请求回来或事件到了清掉
    var switching by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) {
        var pending: Job? = null
        g.client.events.collect { e ->
            when (e.event) {
                "background.updated" -> { pausedLocal = null; st.reload() }
                "goal.updated" -> { pending?.cancel(); pending = scope.launch { delay(1_000); st.reload() } }
            }
        }
    }
    LaunchedEffect(Unit) { g.client.state.collect { if (it is dev.yoli.pam.net.ConnState.Connected && st.error != null) st.reload() } }
    // 运行中心的行（runs.status.jobs_ui，Core 始终带）：端上只读它，不再回退读别的字段
    var handedTick by remember { mutableStateOf(0) }
    var stopping by remember { mutableStateOf(setOf<String>()) } // 请求还在路上（只用来禁用菜单）
    var stopPending by remember { mutableStateOf<Map<String, String>>(emptyMap()) } // 取消已提交、执行体还在退出：jobId → run_id
    var unified by remember { mutableStateOf<JobsUi?>(null) }
    LaunchedEffect(handedTick) {
        runCatching { g.client.request("runs.status") }.onSuccess { r ->
            val ui = LoopLogic.jobsUi(r)
            unified = ui
            // 行已经不在了（执行体退出、登记表收工）或已是终态：不再写「正在停止」
            if (ui != null) stopPending = RunStop.prune(stopPending, ui.rows)
        }
    }
    LaunchedEffect(Unit) {
        g.client.events.collect { e ->
            if (e.event == "tasks.updated" && e.payload.str("change") == "run_finished") {
                stopPending = RunStop.finished(stopPending, e.payload.str("job_id"), e.payload.str("run_id"))
            }
            if (e.event in Delegated.EVENTS) handedTick++
        }
    }
    val polling = unified?.let { it.rows.isNotEmpty() || it.cardGen != null } == true
    LaunchedEffect(polling) { while (polling) { delay(Delegated.POLL_MS); handedTick++ } }
    fun actJob(r: JobRow, a: JobAction) {
        stopping = stopping + r.jobId
        scope.launch {
            try {
                val (method, params) = LoopLogic.actionRequest(r, a)
                val res = g.client.request(method, jsonOf(*params.toList().toTypedArray()))
                // 取消已提交、执行体还在退出（executing:true）：这一行留成「正在停止」，等 run_finished 或下次拉取
                if (method == "runs.stop") stopPending = RunStop.mark(stopPending, r.jobId, RunStop.executing(res))
            } catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(LoopText.errText(e)) }
            finally { stopping = stopping - r.jobId; handedTick++ }
        }
    }
    fun setPaused(p: Boolean) {
        if (switching) return
        switching = true; pausedLocal = p
        scope.launch {
            try {
                val r = g.client.request("background.pause", jsonOf("paused" to p))
                st.data = st.data?.copy(paused = r.bool("paused") ?: p)
            } catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(LoopText.errText(e)) }
            finally { pausedLocal = null; switching = false }
        }
    }
    fun setCap(n: Long, b: BgBudget) {
        if (switching) return
        switching = true
        scope.launch {
            try {
                g.client.request("background.budget", if (n == b.cloudDefault) jsonOf("cloud_daily_tokens" to null) else jsonOf("cloud_daily_tokens" to n))
                st.reload()
            } catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(LoopText.errText(e)) }
            finally { switching = false }
        }
    }

    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = Muse.surface) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).padding(bottom = 24.dp)) {
            Text(tr(R.string.lp_bg_title), style = MuseType.pageTitle, modifier = Modifier.padding(bottom = 12.dp).semantics { heading() })
            val d = st.data
            if (d == null) {
                if (st.error != null) Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(tr(R.string.goals_load_failed), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.weight(1f, fill = false))
                    TextButton(st::reload) { Text(tr(R.string.retry), color = Muse.accent) }
                } else LoadingDots()
                return@Column
            }
            val paused = pausedLocal ?: d.paused
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(tr(R.string.lp_bg_pause), style = MuseType.cardTitle, modifier = Modifier.weight(1f))
                Switch(paused, { setPaused(it) }, enabled = !switching, modifier = Modifier.semantics { contentDescription = tr(R.string.lp_bg_pause) },
                    colors = SwitchDefaults.colors(checkedTrackColor = Muse.accent, checkedThumbColor = Muse.surface, uncheckedTrackColor = Muse.fill, uncheckedBorderColor = Muse.divider, uncheckedThumbColor = Muse.textTertiary))
            }
            Text(tr(R.string.lp_bg_pause_note), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(top = 4.dp))
            if (paused) Text(tr(R.string.lp_bg_paused), style = MuseType.body, color = Muse.accent, modifier = Modifier.padding(top = 6.dp))
            else if (d.foreground) Text(tr(R.string.lp_bg_foreground), style = MuseType.caption, modifier = Modifier.padding(top = 6.dp))
            if (paused && d.halted.isNotEmpty()) BgList(tr(R.string.lp_bg_halted), d.halted)
            if (d.stopped.isNotEmpty()) BgList(tr(R.string.lp_bg_scope_stop), d.stopped)
            if (d.kept.isNotEmpty()) BgList(tr(R.string.lp_bg_scope_kept), d.kept)
            d.budget?.takeIf { it.billing == "cloud" && it.bgPaid?.on == false }?.let {
                Text(tr(R.string.lp_bg_paid_off), style = MuseType.caption, modifier = Modifier.padding(top = 14.dp))
            }
            d.budget?.takeIf { it.bgPaid?.on ?: (it.billing == "cloud") }?.let { b ->
                var open by remember { mutableStateOf(false) }
                val label = { n: Long -> (if (n == 0L) tr(R.string.lp_cap_off) else LoopText.count(n)) + if (n == b.cloudDefault) tr(R.string.lp_cap_default) else "" }
                Row(Modifier.padding(top = 14.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(tr(R.string.lp_cap_title), style = MuseType.cardTitle, modifier = Modifier.weight(1f))
                    Box {
                        TextButton({ open = true }, enabled = !switching) { Text(label(b.cloudDailyTokens), color = Muse.accent) }
                        DropdownMenu(open, { open = false }, containerColor = Muse.surface) {
                            LoopLogic.capOptions(b.cloudDailyTokens).forEach { n ->
                                DropdownMenuItem(text = { Text(label(n), style = MuseType.body) }, onClick = { open = false; setCap(n, b) })
                            }
                        }
                    }
                }
                Text(tr(R.string.lp_cap_note), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(top = 4.dp))
                val cost = ModelSourceLogic.moneyText(b.bgPaid?.cost, L.locale().language == "en")
                Text(if (cost != null) tr(R.string.mdl_bg_today_cost_fmt, LoopText.count(b.tokensToday), cost) else tr(R.string.lp_cap_used_fmt, LoopText.count(b.tokensToday)),
                    style = MuseType.caption, modifier = Modifier.padding(top = 2.dp))
                if (b.bgPaid?.held == "cap") Text(tr(R.string.mdl_bg_held), style = MuseType.caption.copy(color = Muse.warn), modifier = Modifier.padding(top = 2.dp))
            }

            BgHead(tr(R.string.lp_bg_running))
            val uni = unified
            if (uni != null) JobsRows(uni, stopping, stopPending, ::actJob) else BgNote(tr(R.string.lp_bg_running_empty))

            BgHead(tr(R.string.lp_name))
            if (d.loops.isEmpty()) BgNote(tr(R.string.lp_bg_loops_empty))
            d.loops.sortedBy { it.familiar }.forEach { b ->
                Row(
                    Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).clickable(onClickLabel = tr(R.string.goals_open_detail)) { onDismiss(); onOpenGoal(b.goalId) }.padding(vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Text(b.title, style = MuseType.body, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        Text(tr(if (b.familiar) R.string.lp_bg_familiar else R.string.lp_bg_yours), style = MuseType.caption)
                        b.loop?.let { LoopStatusLine(it) }
                    }
                    Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.size(20.dp))
                }
            }
            if (d.candidates > 0) BgNote(tr(R.string.lp_bg_candidates_fmt, d.candidates))

            BgHead(tr(R.string.lp_bg_jobs))
            if (d.jobs.isEmpty()) BgNote(tr(R.string.lp_bg_jobs_empty))
            d.jobs.forEach { j ->
                Column(Modifier.fillMaxWidth().padding(vertical = 6.dp).alpha(if (j.enabled) 1f else 0.55f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(LoopText.jobName(j), style = MuseType.body)
                    val first = listOfNotNull(LoopText.sched(j.scheduleKey).takeIf { it.isNotBlank() }, if (!j.enabled) tr(R.string.lp_bg_job_off) else null)
                    if (first.isNotEmpty()) Text(first.joinToString(" · "), style = MuseType.caption)
                    val last = when {
                        j.running -> tr(R.string.lp_running)
                        j.lastAt != null && j.lastPaused -> tr(R.string.lp_bg_job_last_fmt, TaskLogic.whenLabel(j.lastAt.toString()), tr(R.string.lp_bg_job_paused))
                        j.lastAt != null -> tr(R.string.lp_bg_job_last_fmt, TaskLogic.whenLabel(j.lastAt.toString()), TaskLogic.statusLabel(j.lastStatus, j.lastReason))
                        else -> tr(R.string.lp_bg_job_never)
                    }
                    val next = if (j.enabled && j.nextRunAt != null && !paused) tr(R.string.lp_bg_job_next_fmt, TaskLogic.whenLabel(j.nextRunAt.toString())) else null
                    Text(listOfNotNull(last, next).joinToString(" · "), style = MuseType.caption)
                }
            }
        }
    }
}

@Composable
private fun BgHead(text: String) = Text(text, style = MuseType.section, modifier = Modifier.padding(top = 22.dp, bottom = 6.dp).semantics { heading() })

@Composable
private fun BgList(title: String, items: List<String>) = Column(Modifier.padding(top = 8.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
    Text(title, style = MuseType.caption)
    items.forEach { Text("· $it", style = MuseType.body, color = Muse.textSecondary) }
}

@Composable
private fun BgNote(text: String) = Text(text, style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(vertical = 4.dp))

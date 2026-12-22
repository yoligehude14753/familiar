// 工作流（workflows 模块，docs/design/collab.md §4，Figma「9 工作流」370:29，同 web pages/Workflows.tsx / components/WorkflowCards.tsx）：
// 开关走模块框架 LocalModules.current.isOn("workflows")、聊天运行卡 WorkflowRunCard、工作流审批卡 WorkflowApprovalView、
// 工作流页 WorkflowsScreen（已存 + 运行记录 + 参数框）、运行详情 WorkflowRunScreen、子 agent 只读会话 WorkflowStepScreen。数据：workflows.*，收到 workflows.updated 重拉。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

/** LazyColumn 的 key 必须唯一，否则整页闪退。Core 的步骤、消息、运行偶尔缺 id 或重复：缺的、重复的补上序号，其余保持 prefix+id（滚动位置稳定） */
internal fun uniqueKeys(prefix: String, ids: List<String?>): List<String> {
    val seen = HashSet<String>()
    return ids.mapIndexed { i, id ->
        var k = prefix + (id?.takeIf { it.isNotBlank() } ?: "#$i")
        var n = 0
        while (!seen.add(k)) k = prefix + (id.orEmpty()) + "#" + i + (if (n++ > 0) ".$n" else "")
        k
    }
}

/** 同一件事同时只放一个在飞：连点「运行」「下一步」不会开出两次工作流。只在主线程用 */
internal class InFlight {
    private val keys = HashSet<String>()
    /** 已有同 key 在跑返回 false，block 不执行；否则执行，结束（含异常、取消）后放开 */
    suspend fun once(key: String, block: suspend () -> Unit): Boolean {
        if (!keys.add(key)) return false
        try { block() } finally { keys.remove(key) }
        return true
    }
}

/** 打开运行详情（运行卡「查看」、工作流页一行）：MainScaffold 提供 */
val LocalOpenWorkflowRun = staticCompositionLocalOf<(String) -> Unit> { {} }

private fun stTint(st: String) = when (st) { "running" -> Muse.accent; "succeeded" -> Muse.success; "failed" -> Muse.destructive; else -> Muse.textSecondary }

fun wfStatus(st: String, approval: Boolean = false): String = when (st) {
    "queued" -> tr(if (approval) R.string.wf_st_approval else R.string.wf_st_pending)
    "running" -> tr(R.string.wf_st_running); "succeeded" -> tr(R.string.wf_st_done); "failed" -> tr(R.string.wf_st_failed)
    else -> tr(R.string.wf_st_stopped)
}

fun wfDur(ms: Long?): String {
    if (ms == null) return ""
    val s = (ms / 1000).coerceAtLeast(0).toInt()
    if (s < 60) return tr(R.string.wf_sec_fmt, s)
    val m = s / 60
    return if (m < 60) tr(R.string.wf_min_fmt, m, s % 60) else tr(R.string.wf_hour_fmt, m / 60, m % 60)
}

/** 停止原因换成界面文案（同 web stopReason）：按 Core 给的 stop_reason 码（user_stop / user_cancel / approval_timeout / module_off / core_restart / other）取；
 *  码不认识、旧 Core 没给码就显示 Core 的原文（没有原文给通用句）。不再按 error 里的中文匹配。 */
fun wfStopReasonRes(code: String?): Int? = when (code) {
    "user_stop" -> R.string.wf_stop_user
    "user_cancel" -> R.string.wf_stop_cancel
    "approval_timeout" -> R.string.wf_stop_timeout
    "module_off" -> R.string.wf_stop_off
    "core_restart" -> R.string.wf_stop_restart
    else -> null
}
fun wfStopReason(code: String?, detail: String?): String =
    wfStopReasonRes(code)?.let { tr(it) } ?: detail?.takeIf { it.isNotBlank() } ?: tr(R.string.wf_stop_other)

/** 参数框里一项：先按 JSON 解析（列表、数字），不行就当文字（同 web parseArg） */
fun wfParseArg(v: String): JsonElement = runCatching { Json.parseToJsonElement(v.trim()) }.getOrElse { JsonPrimitive(v) }

private fun JsonElement?.plain(): String = when (this) {
    null -> "null"
    is JsonPrimitive -> contentOrNull ?: "null"
    is kotlinx.serialization.json.JsonArray -> joinToString(", ") { it.plain() }
    else -> toString()
}

@Composable
private fun StatusDot(st: String, cached: Boolean = false) {
    val m = Modifier.size(8.dp).clip(CircleShape)
    Box(if (cached) m.border(1.5.dp, Muse.textTertiary, CircleShape) else m.background(if (st == "queued" || st == "cancelled") Muse.textTertiary else stTint(st)))
}

@Composable
private fun Bar(done: Long, total: Long) {
    Box(Modifier.fillMaxWidth().height(4.dp).clip(RoundedCornerShape(2.dp)).background(Muse.fill)) {
        if (total > 0) Box(Modifier.fillMaxWidth((done.toFloat() / total).coerceIn(0f, 1f)).height(4.dp).background(Muse.accent))
    }
}

/** 运行中 / 失败 / 已停止 时用的动作：停止 → workflows.stop；重跑 → resume fresh；续跑 → resume。新运行打开详情 */
private suspend fun wfAct(client: CoreClient, method: String, params: JsonObject, snack: Snack, open: (String) -> Unit, current: String? = null): Boolean {
    val r = runCatching { client.request(method, params) }
    r.onSuccess { o -> o.str("run_id")?.takeIf { it != current }?.let(open) }
    r.onFailure { e ->
        snack.show(when {
            (e as? RpcException)?.code == "conflict" -> tr(R.string.wf_conflict)
            method == "workflows.stop" -> tr(R.string.wf_stop_failed)
            else -> tr(R.string.wf_failed_generic)
        })
    }
    return r.isSuccess
}

/** 聊天里的运行卡（Figma W1–W5）：名字、状态、阶段 + 进度条；结束后摘要 / 错误；查看 + 停止 / 重跑 / 续跑 */
@Composable
fun WorkflowRunCard(p: Presentation) {
    if (!LocalModules.current.isOn("workflows")) return // 工作流模块关着不显示
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val open = LocalOpenWorkflowRun.current
    val scope = rememberCoroutineScope()
    val d = p.data
    val s = p.state ?: JsonObject(emptyMap())
    val st = s.str("status") ?: "queued"
    val rid = d.str("run_id") ?: return
    val active = st == "queued" || st == "running"
    var busy by remember { mutableStateOf(false) }
    fun act(m: String, extra: Pair<String, Any?>? = null) {
        busy = true
        scope.launch { wfAct(g.client, m, if (extra == null) jsonOf("run_id" to rid) else jsonOf("run_id" to rid, extra), snack, open); busy = false }
    }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(FamiliarIcons.list, null, Modifier.size(20.dp), tint = Muse.textSecondary)
            Text(d.str("title") ?: d.str("name") ?: "", style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(start = 8.dp))
            Text(wfStatus(st, st == "queued"), style = MuseType.caption, color = stTint(st))
        }
        if (active) {
            val done = s.long("agents_done") ?: 0; val total = s.long("agents_total") ?: 0
            Text(if (st == "queued") tr(R.string.wf_after_confirm) else tr(R.string.wf_progress_fmt, s.str("phase") ?: d.str("title") ?: "", done.toInt(), total.toInt()),
                style = MuseType.caption, color = Muse.textSecondary)
            Bar(done, total)
        } else if (st == "succeeded") {
            // Core 对对象和数组只给序列化后的前 200 字，不能当作正文摘要。
            s.str("summary")?.trim()?.takeIf { text ->
                text.isNotEmpty() && (!(text.startsWith("{") || text.startsWith("[")) ||
                    (!text.endsWith("…") && runCatching { Json.parseToJsonElement(text) }.isFailure))
            }?.let {
                Box(Modifier.heightIn(max = 140.dp).clip(RoundedCornerShape(0.dp))) { MarkdownText(it, style = MuseType.body) }
            }
        } else {
            Text(if (st == "failed") s.str("error")?.ifBlank { null } ?: tr(R.string.wf_failed_generic) else wfStopReason(s.str("stop_reason"), s.str("error")),
                style = MuseType.body, color = if (st == "failed") Muse.destructive else Muse.text, maxLines = 4, overflow = TextOverflow.Ellipsis)
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Pill(tr(R.string.wf_view), { open(rid) }, Modifier.weight(1f), compact = true)
            when {
                active -> Pill(tr(R.string.wf_stop), { act("workflows.stop") }, Modifier.weight(1f), kind = PillKind.Destructive, enabled = !busy, compact = true)
                st == "succeeded" -> Pill(tr(R.string.wf_rerun), { act("workflows.resume", "fresh" to true) }, Modifier.weight(1f), enabled = !busy, compact = true)
                else -> Pill(tr(R.string.wf_resume), { act("workflows.resume") }, Modifier.weight(1f), enabled = !busy, compact = true)
            }
        }
    }
}

/** 工作流审批卡（Figma W5/W6）：「运行」allow_once、「始终允许这个工作流」allow_always + scope workflow（只在 can_always）、「取消」deny */
@Composable
fun WorkflowApprovalView(a: Approval, vm: ChatViewModel) {
    if (!LocalModules.current.isOn("workflows")) return // 工作流模块关着不显示
    val c = a.card.raw ?: return
    val pending = a.status == "pending"
    var busy by remember(a.id) { mutableStateOf<String?>(null) }
    fun go(d: String, scope: String? = null) { busy = d; vm.decide(a, d, null, scope) { busy = null } }
    val title = c.str("title") ?: c.str("name") ?: ""
    Box(Modifier.padding(top = 12.dp).appear()) {
        MuseCard(elevated = true, padding = androidx.compose.foundation.layout.PaddingValues(16.dp)) {
            Text(tr(R.string.wf_apr_title_fmt, title), style = MuseType.cardTitle, modifier = Modifier.semantics { heading() })
            c.str("description")?.takeIf { it.isNotBlank() }?.let { Text(it, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(top = 2.dp)) }
            val phases = c.objs("phases").mapNotNull { it.str("title") }
            val est = c.long("agents_estimate"); val max = (c.long("max_agents") ?: 10).toInt()
            val args = c.obj("args")?.entries?.joinToString(tr(R.string.wf_apr_arg_sep)) { (k, v) -> "$k = ${v.plain()}" }.orEmpty()
            Column(Modifier.padding(top = 10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                if (phases.isNotEmpty()) KV(tr(R.string.wf_apr_phases), phases.joinToString(" → "))
                KV(tr(R.string.wf_apr_estimate), if (est == null) tr(R.string.wf_apr_unknown_fmt, max) else tr(R.string.wf_apr_est_fmt, est.toInt(), max))
                if (args.isNotBlank()) KV(tr(R.string.wf_apr_args), args)
            }
            if (pending) {
                Text(tr(R.string.wf_apr_note), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(top = 10.dp, bottom = 12.dp))
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    a.opt("allow_once")?.let { o -> Pill(o.label, { go("allow_once") }, Modifier.fillMaxWidth(), kind = PillKind.Primary, enabled = busy == null, compact = true) }
                    a.grantOpts().forEach { o -> Pill(o.label, { go("allow_always", o.scope) }, Modifier.fillMaxWidth(), enabled = busy == null, compact = true) }
                    a.opt("deny")?.let { o -> Pill(o.label, { go("deny") }, Modifier.fillMaxWidth(), enabled = busy == null, compact = true) }
                }
            } else {
                val ok = a.status == "approved"
                Row(Modifier.padding(top = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(if (ok) FamiliarIcons.check else FamiliarIcons.close, null, Modifier.size(16.dp), tint = Muse.textSecondary)
                    Text(when { ok && a.decision == "allow_always" -> tr(R.string.wf_apr_allowed_always); ok -> tr(R.string.wf_apr_allowed)
                        a.status == "timed_out" -> tr(R.string.wf_apr_timed_out); else -> tr(R.string.wf_apr_denied) },
                        style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(start = 6.dp))
                }
            }
        }
    }
}

@Composable
private fun KV(k: String, v: String) {
    Row(verticalAlignment = Alignment.Top) {
        Text(k, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.width(64.dp).padding(top = 2.dp))
        Text(v, style = MuseType.body, modifier = Modifier.weight(1f))
    }
}

/** 拉一次 + 收到 workflows.updated / 重连时重拉 */
@Composable
private fun rememberWf(method: String, params: JsonObject, retry: Int, vararg keys: Any?): Pair<JsonObject?, Boolean> {
    val g = LocalGraph.current
    // keys 才是「换了一份数据」（换 run / 会话）：清成骨架屏。retry 只是「再拉一次」，旧数据留着直到新的回来
    var data by remember(*keys) { mutableStateOf<JsonObject?>(null) }
    var failed by remember(*keys) { mutableStateOf(false) }
    var tick by remember { mutableStateOf(0) }
    LaunchedEffect(*keys, retry, tick) {
        runCatching { g.client.request(method, params) }.onSuccess { data = it; failed = false }.onFailure { failed = true }
    }
    LaunchedEffect(*keys) { g.client.events.collect { if (it.event == "workflows.updated" || it.event == "approval.decided") tick++ } }
    OnReconnect { tick++ }
    return data to failed
}

@Composable
private fun WfHead(title: String, sub: String?, onBack: () -> Unit, right: (@Composable () -> Unit)? = null) {
    Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        IconButton(onBack) { Icon(FamiliarIcons.back, tr(R.string.back), tint = Muse.text) }
        Column(Modifier.weight(1f).padding(start = 4.dp)) {
            Text(title, style = MuseType.pageTitle, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.semantics { heading() })
            if (!sub.isNullOrBlank()) Text(sub, style = MuseType.caption, color = Muse.textSecondary)
        }
        if (right != null) Box(Modifier.padding(end = 10.dp)) { right() }
    }
}

/** 工作流页（Figma P2–P5）：已存的工作流（运行 / 运行… 出参数框）+ 运行记录 */
@Composable
fun WorkflowsScreen(onBack: () -> Unit, onOpen: (String) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var reload by remember { mutableStateOf(0) }
    val (saved, f1) = rememberWf("workflows.list_saved", jsonOf(), reload)
    val (runs, f2) = rememberWf("workflows.runs", jsonOf("limit" to 50), reload)
    var ask by remember { mutableStateOf<JsonObject?>(null) }
    val starting = remember { InFlight() }
    fun start(w: JsonObject, args: JsonObject? = null) {
        scope.launch {
            starting.once(w.str("name").orEmpty()) {
                runCatching { g.client.request("workflows.start", if (args == null) jsonOf("name" to w.str("name")) else jsonOf("name" to w.str("name"), "args" to args)) }
                    .onSuccess { ask = null; it.str("run_id")?.let(onOpen) }.onFailure { snack.show(tr(R.string.wf_start_failed)) }
            }
        }
    }
    Column(Modifier.fillMaxSize()) {
        WfHead(tr(R.string.wf_title), null, onBack)
        when {
            (f1 && saved == null) || (f2 && runs == null) -> Box(Modifier.weight(1f).fillMaxWidth()) { ErrorState("") { reload++ } }
            saved == null || runs == null -> SkeletonCards(3)
            else -> LazyColumn(Modifier.fillMaxSize().padding(horizontal = 12.dp)) {
                item { Text(tr(R.string.wf_saved), style = MuseType.section, modifier = Modifier.padding(start = 8.dp, top = 8.dp, bottom = 4.dp)) }
                val ws = saved.objs("workflows")
                if (ws.isEmpty()) item {
                    Column(Modifier.padding(start = 8.dp, end = 8.dp, bottom = 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(tr(R.string.wf_empty_saved), style = MuseType.cardTitle)
                        Text(tr(R.string.wf_empty_saved_body), style = MuseType.body, color = Muse.textSecondary)
                    }
                }
                val wk = uniqueKeys("w:", ws.map { it.str("name") })
                itemsIndexed(ws, key = { i, _ -> wk[i] }) { _, w -> SavedRow(w, onRun = { if (w.arr("args").isNotEmpty()) ask = w else start(w) }, onDelete = {
                    scope.launch { runCatching { g.client.request("workflows.delete_saved", jsonOf("name" to w.str("name"))) }.onSuccess { reload++ }.onFailure { snack.show(tr(R.string.wf_failed_generic)) } }
                }) }
                item { androidx.compose.material3.HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(horizontal = 8.dp, vertical = 8.dp)) }
                item { Text(tr(R.string.wf_runs), style = MuseType.section, modifier = Modifier.padding(start = 8.dp, bottom = 4.dp)) }
                val rs = runs.objs("runs")
                if (rs.isEmpty()) item { Text(tr(R.string.wf_empty_runs), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(start = 8.dp)) }
                val rk = uniqueKeys("r:", rs.map { it.str("run_id") })
                itemsIndexed(rs, key = { i, _ -> rk[i] }) { _, r -> RunRow(r) { r.str("run_id")?.let(onOpen) } }
            }
        }
    }
    ask?.let { w -> ArgsSheet(w, onDismiss = { ask = null }, onNext = { start(w, it) }) }
}

@Composable
private fun SavedRow(w: JsonObject, onRun: () -> Unit, onDelete: () -> Unit) {
    var menu by remember { mutableStateOf(false) }
    val last = w.obj("last_run")
    val err = w.str("error")
    Row(Modifier.fillMaxWidth().heightIn(min = 64.dp).clip(RoundedCornerShape(12.dp)).padding(horizontal = 8.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(w.str("title")?.ifBlank { null } ?: w.str("name") ?: "", style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
            w.str("description")?.takeIf { it.isNotBlank() }?.let { Text(it, style = MuseType.caption, color = Muse.textSecondary, maxLines = 2) }
            Text(when { err != null -> tr(R.string.wf_bad_script_fmt, err); last != null -> tr(R.string.wf_last_fmt, fmtTime(last.long("at")?.toString()), wfStatus(last.str("status") ?: "", true))
                else -> tr(R.string.wf_never) }, style = MuseType.caption, color = Muse.textSecondary)
        }
        Pill(if (w.arr("args").isNotEmpty()) tr(R.string.wf_run_args) else tr(R.string.wf_run), onRun, enabled = err == null, compact = true)
        Box {
            IconButton({ menu = true }) { Icon(FamiliarIcons.more, tr(R.string.more), tint = Muse.textSecondary) }
            DropdownMenu(menu, { menu = false }) {
                DropdownMenuItem(text = { Text(tr(R.string.wf_delete), color = Muse.destructive) }, onClick = { menu = false; onDelete() })
            }
        }
    }
}

@Composable
private fun RunRow(r: JsonObject, onClick: () -> Unit) {
    val st = r.str("status") ?: ""
    val waiting = st == "queued" && r.long("started_at") == null && r.str("approval_id") != null
    val meta = listOfNotNull(wfStatus(st, waiting), fmtTime(r.long("created_at")?.toString()),
        if (r.long("ended_at") != null) r.long("duration_ms")?.let { tr(R.string.wf_took_fmt, wfDur(it)) } else null).joinToString(" · ")
    Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).clip(RoundedCornerShape(12.dp)).clickable(onClick = onClick).padding(horizontal = 10.dp), verticalAlignment = Alignment.CenterVertically) {
        StatusDot(st)
        Column(Modifier.weight(1f).padding(start = 12.dp)) {
            Text(r.str("title") ?: r.str("name") ?: "", style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(meta, style = MuseType.caption, color = if (st == "failed") Muse.destructive else Muse.textSecondary)
        }
        Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textSecondary)
    }
}

/** 参数框（Figma P5）：args["k"] 必填、args.get("k", 默认) 选填并预填默认值；必填没填 → 红框 + 「缺少参数：k」 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ArgsSheet(w: JsonObject, onDismiss: () -> Unit, onNext: (JsonObject) -> Unit) {
    val specs = w.objs("args")
    val vals = remember { mutableStateMapOf<String, String>().apply { specs.forEach { a -> put(a.str("name") ?: "", a["default"].let { d -> if (d == null || d is kotlinx.serialization.json.JsonNull) "" else if (d is JsonPrimitive && d.isString) d.content else d.toString() }) } } }
    var miss by remember { mutableStateOf(emptySet<String>()) }
    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = Muse.surface) {
        Column(Modifier.imePadding().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).padding(bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(tr(R.string.wf_args_title_fmt, w.str("title")?.ifBlank { null } ?: w.str("name") ?: ""), style = MuseType.cardTitle)
            for (a in specs) {
                val n = a.str("name") ?: continue
                val req = a.bool("required") == true
                Spacer(Modifier.height(6.dp))
                Text(if (req) tr(R.string.wf_args_required_fmt, n) else tr(R.string.wf_args_optional_fmt, n, a["default"].plain()), style = MuseType.caption, color = Muse.textSecondary)
                BasicTextField(vals[n] ?: "", { vals[n] = it; if (it.isNotBlank()) miss = miss - n }, singleLine = true, textStyle = MuseType.body.copy(color = Muse.text), cursorBrush = SolidColor(Muse.accent),
                    modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Muse.fill)
                        .then(if (n in miss) Modifier.border(1.dp, Muse.destructive, RoundedCornerShape(12.dp)) else Modifier).padding(horizontal = 14.dp, vertical = 12.dp))
                if (n in miss) Text(tr(R.string.wf_args_missing_fmt, n), style = MuseType.caption, color = Muse.destructive)
            }
            Text(tr(R.string.wf_args_hint), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(top = 6.dp))
            Pill(tr(R.string.wf_next), {
                miss = specs.filter { it.bool("required") == true && vals[it.str("name")].isNullOrBlank() }.mapNotNull { it.str("name") }.toSet()
                if (miss.isEmpty()) onNext(JsonObject(specs.mapNotNull { a -> a.str("name")?.takeIf { !vals[it].isNullOrBlank() }?.let { it to wfParseArg(vals[it]!!) } }.toMap()))
            }, Modifier.fillMaxWidth().padding(top = 8.dp), kind = PillKind.Primary)
            Pill(tr(R.string.wf_apr_cancel), onDismiss, Modifier.fillMaxWidth())
        }
    }
}

/** 运行详情（Figma P6–P8）：按阶段分组的步骤（状态点、label、用时），失败的红色带错误；顶部停止 / 续跑 / 重跑；点一步进子 agent 会话 */
@Composable
fun WorkflowRunScreen(runId: String, vm: ChatViewModel, onBack: () -> Unit, onOpenRun: (String) -> Unit, onOpenStep: (String) -> Unit) {
    val g = LocalGraph.current
    val showLog = remember(g) { developerOptionsEnabled(g.app) }
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var reload by remember { mutableStateOf(0) }
    val (d, failed) = rememberWf("workflows.run_detail", jsonOf("run_id" to runId), reload, runId)
    var busy by remember { mutableStateOf(false) }
    fun act(m: String, extra: Pair<String, Any?>? = null) {
        busy = true
        scope.launch { if (wfAct(g.client, m, if (extra == null) jsonOf("run_id" to runId) else jsonOf("run_id" to runId, extra), snack, onOpenRun, current = runId)) reload++; busy = false }
    }
    val decided = vm.state.collectAsState().value.approvals.filter { it.status != "pending" }.associateBy { it.id }
    val run = d?.obj("run")
    if (run == null) {
        Column(Modifier.fillMaxSize()) {
            WfHead(tr(R.string.wf_title), null, onBack)
            if (failed) Box(Modifier.weight(1f).fillMaxWidth()) { ErrorState("") { reload++ } } else SkeletonCards(3)
        }
        return
    }
    val pending = d.objs("approvals").mapNotNull(::approvalOf)
    val st = run.str("status") ?: ""
    val active = st == "queued" || st == "running"
    val waiting = st == "queued" && run.long("started_at") == null
    val done = run.long("agents_done") ?: 0; val total = run.long("agents_total") ?: 0
    val sub = listOfNotNull(wfStatus(st, waiting), tr(R.string.wf_agents_fmt, done.toInt(), total.toInt()),
        if (!active) run.long("duration_ms")?.let { tr(R.string.wf_took_fmt, wfDur(it)) } else null,
        if (st == "cancelled") wfStopReason(run.str("stop_reason"), run.str("error")) else null).joinToString(" · ")
    Column(Modifier.fillMaxSize()) {
        WfHead(run.str("title") ?: "", sub, onBack) {
            when {
                // 顶部动作是胶囊（Figma P6–P8）：字短时 Pill 会被最小高度撑成圆，给个最小宽度
                active -> Pill(tr(R.string.wf_stop), { act("workflows.stop") }, Modifier.widthIn(min = 72.dp), kind = PillKind.Destructive, enabled = !busy, compact = true)
                st == "succeeded" -> Pill(tr(R.string.wf_rerun), { act("workflows.resume", "fresh" to true) }, Modifier.widthIn(min = 72.dp), enabled = !busy, compact = true)
                else -> Pill(tr(R.string.wf_resume), { act("workflows.resume") }, Modifier.widthIn(min = 72.dp), kind = PillKind.Primary, enabled = !busy, compact = true)
            }
        }
        LazyColumn(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
            if (active) item { Box(Modifier.padding(vertical = 6.dp)) { Bar(done, total) } }
            // 在等的卡（运行前确认、步骤要批准的动作）：和发起对话里的是同一张、同一套按钮和选项，这里也能直接批；
            // 批过之后先按聊天里那份画出结果行，收到 approval.decided 重拉后收起
            items(pending, key = { it.id }) { a ->
                val shown = decided[a.id] ?: a
                ApprovalAnyCard(shown, vm, assistantName())
            }
            if (st == "failed") run.str("error")?.let { e -> item {
                Text(e, style = MuseType.body, color = Muse.destructive, modifier = Modifier.fillMaxWidth().padding(vertical = 6.dp).clip(RoundedCornerShape(12.dp))
                    .background(Muse.destructive.copy(alpha = 0.08f)).padding(12.dp))
            } }
            if (st == "succeeded") run.str("summary")?.takeIf { it.isNotBlank() }?.let { summary -> item {
                val res = run["result"]
                if (res == null || res is JsonPrimitive) {
                    MarkdownText((res as? JsonPrimitive)?.contentOrNull ?: summary, Modifier.fillMaxWidth().padding(vertical = 12.dp), style = MuseType.body)
                } else {
                    // 结构化结果是用户的交付物，保留完整数据，默认折叠。
                    var expanded by remember(runId) { mutableStateOf(false) }
                    Row(Modifier.fillMaxWidth().clickable { expanded = !expanded }.heightIn(min = 48.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Text(tr(R.string.wf_result_data), style = MuseType.list, modifier = Modifier.weight(1f))
                        Icon(if (expanded) FamiliarIcons.expand else FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textSecondary)
                    }
                    if (expanded) MarkdownText("```json\n$res\n```", Modifier.fillMaxWidth().padding(vertical = 6.dp), style = MuseType.body)
                }
            } }
            for ((gi, grp) in d.objs("phases").withIndex()) {
                val title = grp.str("title") ?: ""
                if (title.isNotBlank()) item { Text(title, style = MuseType.section, modifier = Modifier.padding(top = 12.dp, bottom = 4.dp)) }
                val steps = grp.objs("steps")
                if (steps.isEmpty()) item { Text(if (active) tr(R.string.wf_st_pending) else tr(R.string.wf_not_started), style = MuseType.caption, color = Muse.textSecondary) }
                val sk = uniqueKeys("s$gi:", steps.map { it.str("step_id") })
                itemsIndexed(steps, key = { i, _ -> sk[i] }) { _, s -> StepRow(s) { s.str("session_id")?.let(onOpenStep) } }
            }
            if (showLog) d.str("log")?.takeIf { it.isNotBlank() }?.let { lg -> item {
                Text(tr(R.string.wf_log), style = MuseType.section, modifier = Modifier.padding(top = 16.dp, bottom = 4.dp))
                Text(lg, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(bottom = 24.dp))
            } }
        }
    }
}

@Composable
private fun StepRow(s: JsonObject, onClick: () -> Unit) {
    val st = s.str("status") ?: ""
    val cached = s.bool("cached") == true
    val right = when { cached -> tr(R.string.wf_cached); st == "running" -> tr(R.string.wf_running_fmt, wfDur(s.long("duration_ms"))); st == "queued" -> tr(R.string.wf_st_pending)
        st == "cancelled" -> tr(R.string.wf_st_stopped); else -> wfDur(s.long("duration_ms")) }
    val can = s.str("session_id") != null
    Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(12.dp)).then(if (can) Modifier.clickable(onClick = onClick) else Modifier).padding(horizontal = 6.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically) {
        StatusDot(st, cached)
        Column(Modifier.weight(1f).padding(start = 12.dp)) {
            Text(s.str("label")?.ifBlank { null } ?: tr(R.string.sr_untitled), style = MuseType.body, color = if (st == "failed") Muse.destructive else Muse.text)
            s.str("error")?.let { Text(it, style = MuseType.caption, color = Muse.destructive) }
        }
        Text(right, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(start = 8.dp))
        if (can) Icon(FamiliarIcons.chev, null, Modifier.size(16.dp), tint = Muse.textSecondary)
    }
}

/** 子 agent 会话（Figma P9）：派给它的任务和它交回的结果，没有输入框 */
@Composable
fun WorkflowStepScreen(runId: String, sessionId: String, onBack: () -> Unit) {
    var reload by remember { mutableStateOf(0) }
    val (h, failed) = rememberWf("chat.history", jsonOf("session_id" to sessionId, "limit" to 100), reload, sessionId)
    val (d, _) = rememberWf("workflows.run_detail", jsonOf("run_id" to runId), 0, runId)
    val step = d?.objs("steps")?.firstOrNull { it.str("session_id") == sessionId }
    Column(Modifier.fillMaxSize()) {
        WfHead(step?.str("label")?.ifBlank { null } ?: tr(R.string.wf_sub_agent), listOfNotNull(d?.obj("run")?.str("title"), step?.str("phase")).joinToString(" · "), onBack)
        Box(Modifier.weight(1f)) {
            when {
                h == null && failed -> ErrorState("") { reload++ }
                h == null -> SkeletonCards(2)
                else -> LazyColumn(Modifier.fillMaxSize().padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    val msgs = h.objs("messages")
                    val mk = uniqueKeys("m:", msgs.map { it.str("message_id") })
                    itemsIndexed(msgs, key = { i, _ -> mk[i] }) { _, m ->
                        val user = m.str("role") == "user"
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = if (user) Arrangement.End else Arrangement.Start) {
                            Box(Modifier.fillMaxWidth(BUBBLE_MAX).clip(RoundedCornerShape(22.dp)).background(if (user) Muse.userBubble else Muse.agentBubble).padding(horizontal = 14.dp, vertical = 10.dp)) {
                                val body = (m.str("text") ?: "").removePrefix("[子任务]\n")
                                if (user) Text(Md.linkify(body, Muse.userLink), color = Muse.userText, style = MuseType.body)
                                else MarkdownText(body, style = MuseType.body)
                            }
                        }
                    }
                }
            }
        }
        androidx.compose.material3.HorizontalDivider(color = Muse.divider)
        Text(tr(R.string.wf_read_only), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(horizontal = 16.dp, vertical = 16.dp))
    }
}


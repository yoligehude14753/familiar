// 点子详情（规格 ~/Documents/pam-muse-ref/specs/ideas-detail.md D01–D24）：Overlay.Idea 打开，跟手预测式返回由 MainScaffold 负责。
// 数据走 ideas.get；激活 ideas.execute（防重在 Core）；赞踩 ideas.feedback like/dislike/none；忽略在右上 ⋯ 菜单，撤销计时在 IdeaDismiss。
// 不显示分数、lane、执行指令、契约、内部 id 和任何英文枚举。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/** 忽略的撤销计时（D16）：5 秒内可撤销，到时才发 dismiss；挂在 Graph.scope 上，离开详情页照常提交。列表按 pending 先藏起来。 */
object IdeaDismiss {
    val pending = MutableStateFlow<Set<String>>(emptySet())
    private const val UNDO_MS = 5_000L

    fun start(g: Graph, snack: Snack, id: String, title: String) {
        if (id in pending.value) return
        pending.value = pending.value + id
        var timer: Job? = null
        val text = tr(R.string.idea_dismissed_fmt, title.take(16))
        snack.show(text, action = tr(R.string.undo), onAction = {
            timer?.cancel(); pending.value = pending.value - id
        })
        timer = g.scope.launch {
            delay(UNDO_MS)
            // 带撤销的 snackbar 是 Long（约 10 秒），5 秒到了只收自己这条；已换成别的提示就不动
            snack.host.currentSnackbarData?.takeIf { it.visuals.message == text }?.dismiss()
            try {
                g.client.request("ideas.feedback", jsonOf("idea_id" to id, "kind" to "dismiss"))
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                snack.show(tr(R.string.idea_dismiss_failed))
            } finally {
                pending.value = pending.value - id
            }
        }
    }
}

/** D18：列表已拿到的字段，进详情时先画头部和标题，其余分区骨架（内存里，不落盘） */
object IdeaPreview {
    private val m = java.util.concurrent.ConcurrentHashMap<String, JsonObject>()
    fun put(list: List<JsonObject>) { list.forEach { i -> i.str("idea_id")?.let { m[it] = i } } }
    fun get(id: String): JsonObject? = m[id]
}

private sealed interface DetailView {
    data object Loading : DetailView
    data object Error : DetailView
    data object Gone : DetailView
    data class Ok(val d: JsonObject) : DetailView
}

// D08：和 Core _no_notes 同一套写法（旧端 / 漏网兜底）；先去首尾括号和标点再比
private val NONE_NOTES = Regex("^(无|没有|暂无|并无|无需|不需要|没有需要|无前提|无需准备|none|none needed|nothing|nothing needed|n/?a|not needed|no prerequisites?)$", RegexOption.IGNORE_CASE)
private val NOTE_EDGE = Regex("^[\\s(（\\[【「\"'“”]+|[\\s)）\\]】」\"'“”。.，,!！]+$")
private fun noNotes(s: String) = NONE_NOTES.matches(s.replace(NOTE_EDGE, ""))

@Composable
fun IdeaDetailScreen(
    id: String, onBack: () -> Unit, onOpenChat: (String) -> Unit, onOpenArtifact: (String) -> Unit, onOpenGoals: (goalId: String?, jobId: String?) -> Unit,
) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var view by remember(id) { mutableStateOf<DetailView>(DetailView.Loading) }
    var tick by remember(id) { mutableIntStateOf(0) }
    var fb by remember(id) { mutableStateOf<String?>(null) }
    var starting by remember(id) { mutableStateOf(false) }
    var inspirationMaterials by remember(id) { mutableStateOf<Map<String, String>>(emptyMap()) }
    val inspirationVm: InspirationViewModel = androidx.lifecycle.viewmodel.compose.viewModel(key = "idea-inspiration-$id") { InspirationViewModel(g) }
    LaunchedEffect(id, tick) {
        try {
            val d = g.client.request("ideas.get", jsonOf("idea_id" to id)).obj("idea") ?: throw RpcException("not_found", "")
            view = DetailView.Ok(d); fb = d.str("feedback")
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            val code = (e as? RpcException)?.code
            view = if (code == "not_found") DetailView.Gone else if (view is DetailView.Ok) view else DetailView.Error
        }
    }
    val d = (view as? DetailView.Ok)?.d
    LaunchedEffect(d?.str("catalog_id")) {
        d?.str("catalog_id")?.let { inspirationVm.open(it) }
    }
    // D19：断线期间可能漏掉 ideas.updated，重新连上时重拉一次（首个状态不算）
    LaunchedEffect(id) {
        var was: Boolean? = null
        g.client.state.collect { st ->
            val up = st is ConnState.Connected
            if (up && was == false) tick++
            was = up
        }
    }
    // D19：只在和这一张有关的事件到达时重拉
    LaunchedEffect(id) {
        g.client.events.collect { e ->
            val p = e.payload
            val cur = (view as? DetailView.Ok)?.d
            val sid = cur?.str("session_id")
            when {
                e.event == "ideas.updated" -> if (p.str("idea_id") == null || p.str("idea_id") == id) tick++
                sid == null -> {}
                e.event.startsWith("approval.") -> if (p.str("session_id") == null || p.str("session_id") == sid) tick++
                e.event == "artifacts.updated" || e.event == "tasks.updated" -> if (cur.str("build_status") != "not_started") tick++
            }
        }
    }
    val start: () -> Unit = {
        if (!starting) {
            starting = true
            scope.launch {
                try {
                    val catalogId = d?.str("catalog_id")
                    val api = dev.yoli.pam.net.InspirationApi(g.client)
                    if (catalogId != null && d?.str("build_status") !in setOf("in_progress", "complete")) {
                        val bindings = kotlinx.serialization.json.buildJsonObject {
                            inspirationMaterials.forEach { (key, fileId) -> put(key, kotlinx.serialization.json.JsonPrimitive(fileId)) }
                        }
                        val readiness = api.readiness(catalogId, "user", bindings)
                        if (readiness.bool("ready") != true) {
                            snack.show(readiness.objs("blockers").joinToString(tr(R.string.insp_blocker_sep)) { it.str("message").orEmpty() }.ifBlank { tr(R.string.insp_prepare_first) })
                            return@launch
                        }
                    }
                    val r = if (catalogId == null) g.client.request("ideas.execute", jsonOf("idea_id" to id), timeoutMs = 60_000)
                        else api.executeIdea(id, inspirationMaterials)
                    r.str("session_id")?.let(onOpenChat)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    val code = (e as? RpcException)?.code
                    snack.show(tr(when (code) { "idea_unavailable" -> R.string.idea_unavailable; "not_found" -> R.string.idea_gone; else -> R.string.idea_start_failed }))
                    if (code == "idea_unavailable") tick++ else if (code == "not_found") view = DetailView.Gone
                } finally {
                    starting = false
                }
            }
        }
    }
    val feedback: (String) -> Unit = { k ->
        val prev = fb
        val next = if (fb == k) null else k
        fb = next
        scope.launch {
            try {
                g.client.request("ideas.feedback", jsonOf("idea_id" to id, "kind" to when (next) { "up" -> "like"; "down" -> "dislike"; else -> "none" }))
                if (next != null) snack.show(tr(if (next == "up") R.string.idea_more_toast else R.string.idea_less_toast))
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                fb = prev; snack.show(tr(R.string.idea_save_failed))
            }
        }
    }
    val canDismiss = d != null && d.str("status") == "active" && d.str("build_status") !in setOf("in_progress", "complete")

    Column(Modifier.fillMaxSize().background(Muse.bg)) {
        val ctx = androidx.compose.ui.platform.LocalContext.current
        // D17：系统分享只发标题和摘要（不发公开链接）
        val share: (() -> Unit)? = d?.let { x -> {
            val text = listOfNotNull(x.str("title"), x.str("summary")?.takeIf { it.isNotBlank() }).joinToString("\n")
            val send = android.content.Intent(android.content.Intent.ACTION_SEND).setType("text/plain").putExtra(android.content.Intent.EXTRA_TEXT, text)
            runCatching { ctx.startActivity(android.content.Intent.createChooser(send, tr(R.string.fc_share))) }
        } }
        DetailTopBar(onBack, share, if (canDismiss) ({ IdeaDismiss.start(g, snack, id, d?.str("title") ?: ""); onBack() }) else null)
        Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.TopCenter) {
            // 整页失败 / 已删除：不进滚动列，居中 PageState
            when (view) {
                DetailView.Error -> { PageState(PageKind.LoadFailed, tr(R.string.idea_open_failed), action = tr(R.string.idea_try_again), onAction = { view = DetailView.Loading; tick++ }); return@Box }
                DetailView.Gone -> { PageState(PageKind.Info, tr(R.string.idea_gone), action = tr(R.string.idea_back_to_list), onAction = onBack); return@Box }
                else -> {}
            }
            Column(
                Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxWidth().verticalScroll(rememberScrollState())
                    .padding(start = MuseSpacing.xl, end = MuseSpacing.xl, top = 8.dp, bottom = 24.dp),
            ) {
                when (val v = view) {
                    DetailView.Loading -> IdeaPreview.get(id)?.let { p -> Head(p); SectionsSkeleton() } ?: DetailSkeleton()
                    DetailView.Error, DetailView.Gone -> {}
                    is DetailView.Ok -> {
                        Head(v.d)
                        Sections(v.d, onOpenChat, onOpenArtifact, onOpenGoals)
                        val catalogId = v.d.str("catalog_id")
                        val inspirationDetail = inspirationVm.detail
                        if (catalogId != null && inspirationDetail != null && LocalModules.current.inspirationOn && v.d.str("build_status") !in setOf("in_progress", "complete")) {
                            val openInspiration = LocalOpenInspiration.current
                            InspirationMaterials(inspirationVm, catalogId, inspirationDetail.objs("prerequisites"),
                                onSetup = { openInspiration(catalogId) }, onBindings = { inspirationMaterials = it })
                        }
                        FeedbackRow(fb, feedback)
                    }
                }
            }
        }
        if (d != null) Footer(d, starting, start, onOpenChat)
    }
}

/** D02：左上圆形返回、居中“点子”、右上圆形 ⋯（菜单为空不显示） */
@Composable
private fun DetailTopBar(onBack: () -> Unit, onShare: (() -> Unit)?, onDismiss: (() -> Unit)?) {
    Box(Modifier.fillMaxWidth().background(Muse.bg).padding(horizontal = 14.dp, vertical = 6.dp)) {
        CircleIcon(FamiliarIcons.back, tr(R.string.back), Modifier.align(Alignment.CenterStart), onBack)
        Text(tr(R.string.idea), style = MuseType.cardTitle, textAlign = TextAlign.Center, modifier = Modifier.align(Alignment.Center).semantics { heading() })
        if (onShare != null || onDismiss != null) Box(Modifier.align(Alignment.CenterEnd)) {
            var open by remember { mutableStateOf(false) }
            CircleIcon(FamiliarIcons.more, tr(R.string.more), Modifier) { open = true }
            DropdownMenu(open, { open = false }) {
                onShare?.let { f -> DropdownMenuItem(text = { Text(tr(R.string.fc_share), style = MuseType.body) }, onClick = { open = false; f() }) }
                onDismiss?.let { f -> DropdownMenuItem(text = { Text(tr(R.string.dismiss), style = MuseType.body) }, onClick = { open = false; f() }) }
            }
        }
    }
}

@Composable
private fun CircleIcon(icon: ImageVector, desc: String, modifier: Modifier, onClick: () -> Unit) {
    Box(
        modifier.size(48.dp).clip(CircleShape).background(Muse.fill).clickable(onClickLabel = desc, onClick = onClick).semantics { role = Role.Button; contentDescription = desc },
        contentAlignment = Alignment.Center,
    ) { Icon(icon, null, tint = Muse.text, modifier = Modifier.size(20.dp)) }
}

/** D03–D05：图标 + “分类 · 日期”，标题全文，摘要 */
@Composable
private fun Head(d: JsonObject) {
    val meta = listOfNotNull(d.str("category_label")?.takeIf { it.isNotBlank() }, (d.str("date_label") ?: d.obj("labels")?.str("date"))?.takeIf { it.isNotBlank() }).joinToString(" · ")
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(bottom = 12.dp)) {
        Box(Modifier.size(40.dp), contentAlignment = Alignment.Center) {
            val ic = d.str("icon")?.takeIf { it.isNotBlank() }
            if (ic != null) Text(ic, fontSize = 24.sp, modifier = Modifier.semantics { contentDescription = "" })
            else Icon(FamiliarIcons.idea, null, modifier = Modifier.size(24.dp), tint = Muse.textSecondary)
        }
        if (meta.isNotEmpty()) Text(meta, style = MuseType.caption, modifier = Modifier.padding(start = 10.dp))
    }
    val title = d.str("title").orEmpty().trim()
    Text(title, style = MuseType.pageTitle)
    d.str("summary")?.trim()?.takeIf { it.isNotBlank() && it != title }?.let { Text(it, style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(top = 8.dp)) }
    Box(Modifier.size(24.dp))
}

@Composable
private fun Section(title: String, content: @Composable () -> Unit) {
    Column(Modifier.fillMaxWidth().padding(bottom = 24.dp)) {
        Text(title, style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp).semantics { heading() })
        content()
    }
}

@Composable
private fun Sections(d: JsonObject, onOpenChat: (String) -> Unit, onOpenArtifact: (String) -> Unit, onOpenGoals: (String?, String?) -> Unit) {
    val summary = d.str("summary")?.trim() ?: ""
    val why = d.str("rationale")?.trim()?.takeIf { it.isNotEmpty() && it != summary }
    val build = d.str("build_summary")?.takeIf { it.isNotBlank() }
    val items = d.objs("items").filter { !it.str("title").isNullOrBlank() }
    val outcome = d.str("outcome")?.takeIf { it.isNotBlank() }
    val notes = d.str("prerequisite_notes")?.trim()?.takeIf { it.isNotEmpty() && !noNotes(it) }
    val conns = d.objs("data_connections").filter { !it.str("source").isNullOrBlank() }
    val goal = d.obj("goal")
    val out = d.obj("outputs")
    val sess = out?.obj("session")
    val arts = out?.objs("artifacts").orEmpty()
    val tasks = out?.objs("tasks").orEmpty()
    val bs = d.str("build_status")
    val showResult = sess != null && (bs == "complete" || (bs == "failed" && arts.size + tasks.size > 0))

    val openInspiration = LocalOpenInspiration.current
    if (LocalModules.current.inspirationOn) d.str("catalog_id")?.let { catalogId ->
        Section(tr(R.string.insp_linked)) { Pill(tr(R.string.insp_view_prepare), { openInspiration(catalogId) }) }
    }
    why?.let { Section(tr(R.string.idea_why)) { Text(it, style = MuseType.body) } }
    if (build != null || items.isNotEmpty() || outcome != null) Section(tr(R.string.idea_plan)) {
        (build ?: outcome.takeIf { items.isEmpty() })?.let { Text(it, style = MuseType.body) }
        items.forEach { item ->
            val title = item.str("title").orEmpty().trim()
            Column(Modifier.fillMaxWidth().padding(top = 12.dp)) {
                Text(title, style = MuseType.list)
                item.str("summary")?.trim()?.takeIf { it.isNotBlank() && it != title }?.let {
                    Text(it, style = MuseType.section, modifier = Modifier.padding(top = 4.dp))
                }
            }
        }
    }
    notes?.let { Section(tr(R.string.idea_before)) { Text(it, style = MuseType.body) } }
    if (conns.isNotEmpty() || goal != null) Section(tr(R.string.idea_sources)) {
        conns.forEach { c ->
            LineRow(srcIcon(c.str("source") ?: ""), c.str("source") ?: "", c.str("why"),
                trailing = if (c.str("status") == "not_connected") tr(R.string.idea_not_connected) else null)
        }
        goal?.let { gl -> LineRow(FamiliarIcons.goal, tr(R.string.idea_related_goal_fmt, gl.str("title") ?: ""), null) { onOpenGoals(gl.str("goal_id"), null) } }
    }
    if (showResult) Section(tr(R.string.idea_result)) {
        LineRow(FamiliarIcons.chat, tr(R.string.idea_conversation_fmt, sess!!.str("title") ?: ""), null) { sess.str("session_id")?.let(onOpenChat) }
        arts.forEach { a -> LineRow(null, a.str("title") ?: "", null, badge = a.str("ext") ?: "") { a.str("artifact_id")?.let { ArtifactSeed.put(it, a.str("title"), a.str("ext")); onOpenArtifact(it) } } }
        tasks.forEach { t -> LineRow(FamiliarIcons.clock, tr(R.string.idea_task_fmt, t.str("title") ?: ""), null) { onOpenGoals(null, t.str("job_id")) } }
    }
}

private fun srcIcon(s: String): ImageVector = when {
    Regex("聊天|对话|chat|conversation", RegexOption.IGNORE_CASE).containsMatchIn(s) -> FamiliarIcons.chat
    Regex("目标|goal", RegexOption.IGNORE_CASE).containsMatchIn(s) -> FamiliarIcons.goal
    Regex("动态|feed", RegexOption.IGNORE_CASE).containsMatchIn(s) -> FamiliarIcons.feed
    Regex("网|搜索|web|search", RegexOption.IGNORE_CASE).containsMatchIn(s) -> FamiliarIcons.globe
    Regex("设备|电脑|手机|device|computer|phone|mac", RegexOption.IGNORE_CASE).containsMatchIn(s) -> FamiliarIcons.monitor
    else -> FamiliarIcons.diary
}

@Composable
private fun LineRow(icon: ImageVector?, text: String, sub: String?, trailing: String? = null, badge: String? = null, onClick: (() -> Unit)? = null) {
    Row(
        Modifier.fillMaxWidth().clip(androidx.compose.foundation.shape.RoundedCornerShape(8.dp))
            .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier).padding(vertical = 10.dp)
            .semantics(mergeDescendants = true) {},
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (icon != null) Icon(icon, null, tint = Muse.textSecondary, modifier = Modifier.size(20.dp))
        else FileBadge(badge.orEmpty(), height = 20)
        Column(Modifier.weight(1f).padding(start = 12.dp)) {
            Text(text, style = MuseType.body)
            sub?.takeIf { it.isNotBlank() }?.let { Text(it, style = MuseType.caption) }
        }
        trailing?.let { Text(it, style = MuseType.caption, modifier = Modifier.padding(start = 8.dp)) }
        if (onClick != null) Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.size(18.dp))
    }
}

/** D15：线性拇指，选中填充；再点取消 */
@Composable
private fun FeedbackRow(fb: String?, onClick: (String) -> Unit) {
    Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        listOf(Triple("up", R.string.idea_more_like, FamiliarIcons.like to FamiliarIcons.likeFilled),
            Triple("down", R.string.idea_less_like, FamiliarIcons.dislike to FamiliarIcons.dislikeFilled)).forEach { (k, label, icons) ->
            val on = fb == k
            val desc = tr(label)
            Box(
                Modifier.size(48.dp).clip(CircleShape).background(if (on) Muse.accentSoft else Muse.bg).clickable(onClickLabel = desc) { onClick(k) }
                    .semantics { role = Role.Button; contentDescription = desc; stateDescription = tr(if (on) R.string.selected else R.string.not_selected) },
                contentAlignment = Alignment.Center,
            ) { Icon(if (on) icons.second else icons.first, null, tint = if (on) Muse.accent else Muse.textSecondary, modifier = Modifier.size(20.dp)) }
        }
    }
}

/** D12：状态行 + 主按钮（全宽灰色胶囊）+ 失败时的次按钮（描边） */
@Composable
private fun Footer(d: JsonObject, starting: Boolean, onStart: () -> Unit, onOpenChat: (String) -> Unit) {
    val bs = d.str("build_status")
    val st = d.str("status")
    val sid = d.str("session_id")
    val chat: () -> Unit = { sid?.let(onOpenChat) }
    var status: String? = null
    var spin = false
    var main: Pair<String, () -> Unit>? = null
    var second: Pair<String, () -> Unit>? = null
    when {
        bs == "in_progress" -> {
            spin = true
            if (d.bool("waiting_approval") == true) { status = tr(R.string.idea_waiting); main = tr(R.string.idea_review) to chat }
            else { status = tr(R.string.idea_in_progress); main = tr(R.string.idea_see_progress) to chat }
        }
        bs == "complete" -> { status = tr(R.string.idea_completed); main = tr(R.string.idea_see_result) to chat }
        st == "dismissed" -> status = tr(R.string.idea_status_dismissed)
        st == "expired" -> status = tr(R.string.idea_status_expired)
        st == "retired" -> status = tr(R.string.idea_status_retired)
        bs == "failed" -> {
            status = tr(R.string.idea_failed); main = tr(R.string.idea_try_again_run) to onStart
            if (sid != null) second = tr(R.string.idea_open_chat) to chat
        }
        else -> main = tr(R.string.do_it) to onStart
    }
    if (status == null && main == null) return
    val busy = starting && main?.second === onStart
    Column(
        Modifier.fillMaxWidth().background(Muse.bg).navigationBarsPadding().padding(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        status?.let {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
                if (spin) CircularProgressIndicator(Modifier.size(12.dp).padding(end = 0.dp), strokeWidth = 1.5.dp, color = Muse.textSecondary)
                Text(it, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(start = if (spin) 6.dp else 0.dp))
            }
        }
        main?.let { (label, run) ->
            // D11：点击后转圈并禁用，读屏报“正在开始”
            val starting = tr(R.string.idea_starting)
            Box(Modifier.fillMaxWidth()) {
                // D11 / F20：照 Muse 卡内全宽灰色胶囊（ios-03 Open browser），和聊天点子卡一致
                Pill(label, run, Modifier.fillMaxWidth().semantics { if (busy) stateDescription = starting }, kind = PillKind.Secondary, enabled = !busy)
                if (busy) CircularProgressIndicator(Modifier.align(Alignment.CenterStart).padding(start = 20.dp).size(16.dp), strokeWidth = 2.dp, color = Muse.textSecondary)
            }
        }
        second?.let { (label, run) -> Pill(label, run, Modifier.fillMaxWidth(), kind = PillKind.Ghost) }
    }
}

@Composable
private fun SectionsSkeleton() {
    Column(Modifier.semantics { contentDescription = tr(R.string.loading) }) {
        SkeletonBar(0.4f)
        SkeletonBar(1f, modifier = Modifier.padding(top = 10.dp))
        SkeletonBar(0.8f, modifier = Modifier.padding(top = 8.dp))
    }
}

@Composable
private fun DetailSkeleton() {
    Column(Modifier.semantics { contentDescription = tr(R.string.loading) }) {
        SkeletonBar(1f, 40.dp, Modifier.size(40.dp))
        SkeletonBar(0.7f, 22.dp, Modifier.padding(top = 12.dp))
        SkeletonBar(0.9f, modifier = Modifier.padding(top = 10.dp))
        SkeletonBar(0.4f, modifier = Modifier.padding(top = 28.dp))
        SkeletonBar(1f, modifier = Modifier.padding(top = 10.dp))
        SkeletonBar(0.8f, modifier = Modifier.padding(top = 8.dp))
    }
}

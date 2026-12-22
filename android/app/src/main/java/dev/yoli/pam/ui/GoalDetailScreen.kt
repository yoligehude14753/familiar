// 目标详情（规格 ~/Documents/pam-muse-ref/specs/goals-detail.md）：Overlay.Goal 打开的 push 页，跟手预测式返回由 MainScaffold 负责。
// 自上而下：返回 / ⋯ → 一句话标题 + 状态标签（等你定 / 进行中 / 已完成）→ 摘要（2 行，展开）→ 来源与时间小字 → 「查看全文」→ 讨论 → 差一步短卡 → 子目标 → 建议 → 定时任务 → 活动（按天分组）；底部是「替我做最后一步」按钮条（GoalParts.kt）。居左，不画 momentum_status。
// Core：goals.get / update / delete / suggestions.decide、goal_prompt、goals.list、tasks.list、goals.loop.update / runs（proto/CONTRACT.md）。
// 持续推进卡在差一步之后（LoopViews.kt LoopCard）；接过来的目标停在最后一步时出「差一步」短卡代替持续推进卡（T-079）；没开的普通目标从 ⋯「让 Familiar 持续推进」开。系统预设目标（source=system）没有讨论线程和 ⋯ 菜单。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.text
import dev.yoli.pam.proto.arr
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter

private sealed interface GoalView {
    data object Loading : GoalView
    data object Error : GoalView
    data object Gone : GoalView
    data class Ok(val g: JsonObject) : GoalView
}

private enum class GoalDlg { Add, Nest, Rename, Delete, StartLoop }

/** 活动日期组头：今天 / 昨天 / “10月26日周一”（en “Mon, Oct 26”），规则同 web lib/format.ts dayLabel */
internal fun goalDayLabel(d: LocalDate, today: LocalDate = LocalDate.now()): String = when (d) {
    today -> tr(R.string.gd_today)
    today.minusDays(1) -> tr(R.string.gd_yesterday)
    else -> {
        val loc = dev.yoli.pam.L.locale()
        d.format(DateTimeFormatter.ofPattern(if (loc.language == "zh") "M月d日EEE" else "EEE, MMM d", loc))
    }
}

private fun ms(v: Long) = if (v < 100_000_000_000L) v * 1000 else v

@Composable
fun GoalDetailScreen(id: String, onBack: () -> Unit, onOpenGoal: (String) -> Unit, onOpenChat: (String) -> Unit, onOpenTask: (String) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var view by remember(id) { mutableStateOf<GoalView>(GoalView.Loading) }
    var tick by remember(id) { mutableIntStateOf(0) }
    var deleting by remember(id) { mutableStateOf(false) }
    LaunchedEffect(id, tick) {
        try {
            val d = g.client.request("goals.get", jsonOf("goal_id" to id)).objs("goals").firstOrNull() ?: throw RpcException("not_found")
            view = GoalView.Ok(d)
            liveGoalParent[id] = d.str("parent_goal_id") ?: d.str("parent_id")
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (!deleting) view = if ((e as? RpcException)?.code == "not_found") GoalView.Gone else if (view is GoalView.Ok) view else GoalView.Error // 已有内容时重拉失败保留旧内容
        }
    }
    val tasks = rememberLoader { g.client.request("tasks.list").objs("tasks") }
    ReloadOn(tasks, "tasks.updated")
    // 实时刷新：goal.updated / 本目标讨论线程的 sessions.updated 尾部去抖 2 s（别的聊天来消息不重拉）；本目标被删立即进“不存在”
    LaunchedEffect(id) {
        var pending: Job? = null
        g.client.events.collect { e ->
            if (e.event == "sessions.updated") {
                val sid = (view as? GoalView.Ok)?.g?.str("session_id")
                if (sid == null || e.payload.str("session_id") != sid) return@collect
            } else if (e.event != "goal.updated") return@collect
            if (e.event == "goal.updated" && e.payload.str("change") == "deleted" && e.payload.str("goal_id") == id) {
                pending?.cancel(); if (!deleting) view = GoalView.Gone; return@collect
            }
            pending?.cancel(); pending = scope.launch { delay(2_000); tick++ }
        }
    }
    var deciding by remember(id) { mutableStateOf<String?>(null) } // 建议请求返回前两个按钮置灰，防连点（同 web busy）

    fun act(block: suspend () -> Unit) = scope.launch {
        try { block() } catch (e: CancellationException) { throw e } catch (_: Exception) { snack.show(tr(R.string.action_failed)) }
    }
    fun update(vararg kv: Pair<String, Any?>, after: () -> Unit = {}) = act {
        val r = g.client.request("goals.update", jsonOf("goal_id" to id, *kv))
        r.objs("goals").firstOrNull()?.let { view = GoalView.Ok(it) }
        LoopText.ended(LoopLogic.ended(r.obj("ended"))).takeIf { it.isNotBlank() }?.let { snack.show(it) }
        after()
    }
    /** 持续推进的操作（goals.loop.update）：成功换上返回的目标；失败给服务端的话（bad_request）或按错误码的固定文案 */
    suspend fun loopOp(op: String, vararg extra: Pair<String, Any?>): Boolean = try {
        g.client.request("goals.loop.update", jsonOf("goal_id" to id, "op" to op, *extra)).objs("goals").firstOrNull()?.let { view = GoalView.Ok(it) }
        true
    } catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(LoopText.errText(e)); false }
    /** 等你最后一步（goals.last_step）：do = 替我做（主聊天里做，不花钱的不再出卡），no = 不要；目标随之结束，换上返回的目标 */
    suspend fun lastStep(action: String, openChat: (String) -> Unit): Boolean { return try {
        val shown = (view as? GoalView.Ok)?.g?.let { LoopLogic.of(it)?.lastStep }
        if (action == "do" && shown != null && !shown.executable) {
            // 还没有可执行版本：没出过卡的让 Core 先出卡（只出卡不执行），版本 0 的历史卡先 review 建第 1 版；刷新后按新版再由他点（同 web）
            val fresh = shown.itemId?.let { itemId ->
                val (m, p) = DiscoveryLogic.reviewCall(itemId)
                g.client.request(m, p)
                g.client.request("goals.get", jsonOf("goal_id" to id))
            } ?: g.client.request("goals.last_step", jsonOf("goal_id" to id, "action" to action), timeoutMs = 60_000)
            fresh.objs("goals").firstOrNull()?.let { view = GoalView.Ok(it) }
            snack.show(tr(R.string.pd_card_changed))
            return true
        }
        val params = if (action == "do") {
            checkNotNull(shown) { "没有等你定的最后一步" }
            // 同一次点击的重传复用同一个 request_id：按目标、卡、版本、父尝试固定派生（同 DiscoveryLogic.call）
            val identity = jsonOf("node" to g.nodeId, "goal" to id, "item" to shown.itemId, "revision" to shown.cardRevision, "retry_of" to shown.activeAttemptId.takeIf { shown.retry })
            jsonOf(*shown.doParams(id, java.util.UUID.nameUUIDFromBytes(identity.toString().toByteArray()).toString()).toList().toTypedArray())
        } else jsonOf("goal_id" to id, "action" to action)
        val r = g.client.request("goals.last_step", params, timeoutMs = 60_000)
        r.objs("goals").firstOrNull()?.let { view = GoalView.Ok(it) }
        if (action == "do" && r.bool("accepted") == false) snack.show(tr(R.string.pd_card_changed))
        else if (action == "do") r.str("session_id")?.let { sid -> snack.show(tr(R.string.ls_do_snack), action = tr(R.string.ls_view)) { openChat(sid) } }
        true
    } catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(LoopText.errText(e)); false } }
    /** 对话框用：请求返回前按钮置灰，防连点；成功返回 true */
    suspend fun attempt(block: suspend () -> Unit): Boolean = try { block(); true } catch (e: CancellationException) { throw e } catch (_: Exception) { snack.show(tr(R.string.action_failed)); false }

    val d = (view as? GoalView.Ok)?.g
    var dlg by remember(id) { mutableStateOf<GoalDlg?>(null) }
    val parent = d?.str("parent_goal_id") ?: d?.str("parent_id")

    val bar = d?.let { LoopLogic.of(it)?.lastStep }?.takeIf { it.waiting || it.retry }
    Column(Modifier.fillMaxSize().background(Muse.bg)) {
        Box(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 6.dp)) {
            NavCircle(FamiliarIcons.back, tr(R.string.back), Modifier.align(Alignment.CenterStart), onBack)
            // 系统预设目标没有删除 / 完成 / 子目标这些操作，⋯ 整个不给
            if (d != null && !LoopLogic.isSystem(d)) Box(Modifier.align(Alignment.CenterEnd)) {
                var open by remember { mutableStateOf(false) }
                NavCircle(FamiliarIcons.more, tr(R.string.gd_options), Modifier) { open = true }
                val done = d.str("status") == "completed"
                DropdownMenu(open, { open = false }, containerColor = Muse.surface) {
                    @Composable fun item(label: String, danger: Boolean = false, onClick: () -> Unit) =
                        DropdownMenuItem(text = { Text(label, style = MuseType.body, color = if (danger) Muse.destructive else Muse.text) }, onClick = { open = false; onClick() })
                    if (!done) item(tr(R.string.goal_complete)) { update("status" to "completed") }
                    else item(tr(R.string.gd_uncomplete)) { update("status" to "active") }
                    item(tr(R.string.gd_add_sub)) { dlg = GoalDlg.Add }
                    item(tr(R.string.gd_nest)) { dlg = GoalDlg.Nest }
                    if (parent != null) item(tr(R.string.gd_move_out)) {
                        act {
                            // 上移一级；读不到父目标（断线等）就报失败，不擅自变成根目标
                            val pg = g.client.request("goals.get", jsonOf("goal_id" to parent)).objs("goals").firstOrNull() ?: throw RpcException("not_found")
                            val up = pg.str("parent_goal_id") ?: pg.str("parent_id")
                            g.client.request("goals.update", jsonOf("goal_id" to id, "parent_goal_id" to up)).objs("goals").firstOrNull()?.let { view = GoalView.Ok(it) }
                        }
                    }
                    if (!done && !LoopLogic.badge(LoopLogic.of(d))) item(tr(R.string.lp_start_menu)) { dlg = GoalDlg.StartLoop }
                    item(tr(R.string.gd_rename)) { dlg = GoalDlg.Rename }
                    item(tr(R.string.delete), danger = true) { dlg = GoalDlg.Delete }
                }
            }
        }
        Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.TopCenter) {
            // 整页失败 / 已删除：不进滚动列，居中 PageState
            when (view) {
                GoalView.Error -> { PageState(PageKind.LoadFailed, action = tr(R.string.idea_try_again), modifier = Modifier.navigationBarsPadding(), onAction = { view = GoalView.Loading; tick++ }); return@Box }
                GoalView.Gone -> { PageState(PageKind.Info, tr(R.string.gd_gone), action = tr(R.string.back), onAction = onBack, modifier = Modifier.navigationBarsPadding()); return@Box }
                else -> {}
            }
            Column(
                Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxWidth().verticalScroll(rememberScrollState())
                    .padding(start = 20.dp, end = 20.dp, top = 8.dp, bottom = 24.dp).then(if (bar != null) Modifier else Modifier.navigationBarsPadding()),
            ) {
                when (val v = view) {
                    GoalView.Loading -> DetailSkeletonLeft()
                    GoalView.Gone, GoalView.Error -> {}
                    is GoalView.Ok -> Body(v.g, tasks.data.orEmpty(), onOpenGoal, onOpenChat, onOpenTask, onLoopOp = { op -> loopOp(op) },
                        onToggleSub = { sid, done -> act { g.client.request("goals.update", jsonOf("goal_id" to sid, "status" to if (done) "active" else "completed")); tick++ } },
                        deciding = deciding,
                        onDecide = { sug, accept ->
                            if (deciding != null) return@Body
                            deciding = sug
                            act {
                                try {
                                val r = g.client.request("goals.suggestions.decide", jsonOf("suggestion_id" to sug, "decision" to if (accept) "accept" else "dismiss"), timeoutMs = 60_000)
                                tick++
                                if (accept) r.obj("chat")?.str("session_id")?.let(onOpenChat)
                                } finally { deciding = null }
                            }
                        })
                }
            }
        }
        // 底部主按钮：接过来的目标停在最后一步时「替我做最后一步」「不要」（滚动区外，一直在手边）
        val gid = d?.str("goal_id")
        if (bar != null && gid != null) LastStepBar(gid, bar, { a -> lastStep(a, onOpenChat) })
    }

    when (dlg) {
        GoalDlg.Add -> TextDialog(tr(R.string.gd_add_sub), tr(R.string.gd_sub_name), tr(R.string.gd_add), "", { dlg = null }) { v ->
            attempt { g.client.request("goal_prompt", jsonOf("prompt" to v, "parent_goal_id" to id)); dlg = null; tick++ }
        }
        GoalDlg.Rename -> TextDialog(tr(R.string.gd_rename), "", tr(R.string.save), d?.str("title") ?: "", { dlg = null }) { v ->
            attempt { g.client.request("goals.update", jsonOf("goal_id" to id, "title" to v)).objs("goals").firstOrNull()?.let { view = GoalView.Ok(it) }; dlg = null }
        }
        GoalDlg.Nest -> NestSheet(id, { dlg = null }) { pid ->
            attempt { g.client.request("goals.update", jsonOf("goal_id" to id, "parent_goal_id" to pid)).objs("goals").firstOrNull()?.let { view = GoalView.Ok(it) }; dlg = null }
        }
        GoalDlg.StartLoop -> StartLoopDialog({ dlg = null }) { doneWhen, every ->
            val extra = listOfNotNull<Pair<String, Any?>>("done_when" to doneWhen, every?.let { "every" to it })
            loopOp("start", *extra.toTypedArray()).also { if (it) dlg = null }
        }
        GoalDlg.Delete -> AlertDialog(
            onDismissRequest = { dlg = null },
            title = { Text(tr(R.string.gd_delete_q), style = MuseType.cardTitle) },
            text = {
                androidx.compose.foundation.layout.Column {
                    Text(tr(R.string.gd_delete_body), style = MuseType.body)
                    DeleteDoing("goals.delete_preview", "goal_id", id)
                }
            },
            confirmButton = {
                Pill(tr(R.string.delete), {
                    if (deleting) return@Pill
                    deleting = true
                    scope.launch {
                        try {
                            g.client.request("goals.delete", jsonOf("goal_id" to id)); dlg = null; snack.show(tr(R.string.deleted)); onBack()
                        } catch (e: CancellationException) { throw e } catch (_: Exception) { deleting = false; snack.show(tr(R.string.action_failed)) }
                    }
                }, kind = PillKind.Destructive, enabled = !deleting, compact = true)
            },
            dismissButton = { TextButton({ dlg = null }) { Text(tr(R.string.cancel), color = Muse.text) } },
            containerColor = Muse.surface,
        )
        null -> {}
    }
}

@Composable
private fun NavCircle(icon: ImageVector, desc: String, modifier: Modifier, onClick: () -> Unit) {
    Box(
        modifier.size(44.dp).clip(CircleShape).background(Muse.fill).clickable(onClickLabel = desc, onClick = onClick).semantics { role = Role.Button; contentDescription = desc },
        contentAlignment = Alignment.Center,
    ) { Icon(icon, null, tint = Muse.text, modifier = Modifier.size(20.dp)) }
}

/** 讨论：次要胶囊按钮，前面带 discuss 图标（规格 3.6，与 web <Icon name="discuss"> 一致） */
@Composable
private fun DiscussPill(onClick: () -> Unit) {
    val label = tr(R.string.discuss)
    Row(
        Modifier.clip(RoundedCornerShape(50)).background(Muse.fill).clickable(onClickLabel = label, role = Role.Button, onClick = onClick)
            .heightIn(min = 44.dp).padding(horizontal = 14.dp, vertical = 7.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Icon(FamiliarIcons.discuss, null, tint = Muse.text, modifier = Modifier.size(16.dp))
        Text(label, style = MuseType.body.copy(fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)) // 同 web .btn：14 / 600
    }
}

@Composable
private fun DetailSkeletonLeft() {
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        listOf(0.55f to 22, 0.9f to 12, 0.7f to 12).forEach { (w, h) ->
            Box(Modifier.fillMaxWidth(w).height(h.dp).clip(RoundedCornerShape(6.dp)).background(Muse.fill))
        }
    }
}

@Composable
private fun SectionHead(text: String) =
    Text(text, style = MuseType.section, modifier = Modifier.padding(top = 28.dp, bottom = 8.dp).semantics { heading() })

@Composable
private fun Body(
    d: JsonObject, tasks: List<JsonObject>, onOpenGoal: (String) -> Unit, onOpenChat: (String) -> Unit, onOpenTask: (String) -> Unit,
    onLoopOp: suspend (String) -> Boolean,
    onToggleSub: (String, Boolean) -> Unit, deciding: String?, onDecide: (String, Boolean) -> Unit,
) {
    // 顶部：一句话标题 + 状态标签 + 摘要（2 行，带展开）+ 小字来源和时间 + 长描述折叠成「查看全文」；推导规则见 GoalViewLogic（后端字段不变）
    val title = GoalViewLogic.displayTitle(d.str("title").orEmpty())
    val head = GoalViewLogic.headline(title)
    val loop = LoopLogic.of(d)
    Text(head, style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
    GoalStateChip(d, Modifier.padding(top = 8.dp))
    val blurb = GoalViewLogic.blurb(d)
    if (blurb.text != title || blurb.more.isNotBlank()) GoalBlurb(d, Modifier.padding(top = 8.dp))
    val meta = listOfNotNull(
        LoopText.handoffLine(loop?.handoff).takeIf { it.isNotBlank() },
        d.long("updated_at")?.let { tr(R.string.gv_updated_fmt, fmtTime(ms(it).toString())) },
    ).joinToString(" · ")
    if (meta.isNotBlank()) Text(meta, style = MuseType.caption, modifier = Modifier.padding(top = 6.dp))
    val desc = GoalViewLogic.descFold(d.str("description"))
    if (desc.inline.isNotEmpty() && desc.inline != title && desc.inline != blurb.text) Text(desc.inline, style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(top = 8.dp))
    if (desc.folded || head != title) GoalFullText(title.takeIf { head != title }, if (desc.folded) d.str("description").orEmpty() else "", Modifier.padding(top = 4.dp))
    d.str("session_id")?.let { sid ->
        Row(Modifier.padding(top = 16.dp)) { DiscussPill { onOpenChat(sid) } }
    }
    val system = LoopLogic.isSystem(d)
    // 差一步：接过来的目标停在最后一步时，做了什么 / 产物 / 最后一步 / 点了会怎样各一张短卡，细节折叠；按钮在页面底部（LastStepBar）
    val cards = GoalViewLogic.stepCards(loop?.lastStep)
    if (cards.isNotEmpty()) {
        SectionHead(tr(R.string.gv_step_head))
        StepCardList(cards)
        loop?.lastStep?.takeIf { !it.waiting }?.let { ls ->
            Text(LoopText.lastStepResult(ls), style = MuseType.body, color = if (ls.retry) Muse.destructive else Muse.textSecondary, modifier = Modifier.padding(top = 8.dp))
        }
    }
    // 持续推进卡：开着的（含已结束的最后状态）都显示；系统预设目标只有暂停 / 恢复 / 立即跑一圈
    // 接过来的目标交出了最后一步：由「差一步」说，不再挂持续推进卡
    loop?.takeIf { it.lastStep == null }?.let { l -> d.str("goal_id")?.let { gid -> LoopCard(gid, l, system, onLoopOp, goalActive = (d.str("status") ?: "active") == "active") } }
    if (!system) d.str("goal_id")?.let { gid -> PlanSection(gid, onOpenChat) { SectionHead(tr(R.string.pw_plan_section)) } } // 助理自己拆的事：进度与每步（design §6.16）

    val subs = d.objs("sub_goals").sortedBy { if (it.str("status") == "completed") 1 else 0 }
    if (subs.isNotEmpty()) {
        SectionHead(tr(R.string.gd_subgoals))
        subs.forEach { s ->
            val sid = s.str("goal_id") ?: return@forEach
            val title = GoalViewLogic.displayTitle(s.str("title").orEmpty())
            val done = s.str("status") == "completed"
            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).clickable(onClickLabel = tr(R.string.goals_open_detail)) { onOpenGoal(sid) }.padding(vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                val label = if (done) tr(R.string.gd_uncomplete_fmt, title) else tr(R.string.goals_complete_fmt, title)
                GoalCheck(done, label) { onToggleSub(sid, done) }
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(title, style = MuseType.cardTitle, color = if (done) Muse.textTertiary else Muse.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    s.str("subtitle")?.takeIf { it.isNotBlank() }?.let { Text(it, style = MuseType.body, color = Muse.textSecondary, maxLines = 1, overflow = TextOverflow.Ellipsis) }
                }
                Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.padding(top = 1.dp).size(20.dp))
            }
        }
    }

    val sugs = d.objs("suggestions").filter { it.str("state") == "pending" && it.obj("idea")?.let { i -> (i.str("status") ?: "active") == "active" } == true }
    if (sugs.isNotEmpty()) {
        val openIdea = LocalOpenIdea.current
        SectionHead(tr(R.string.gd_suggestions))
        sugs.forEach { s ->
            val i = s.obj("idea")!!
            val sid = s.str("suggestion_id") ?: return@forEach
            Column(Modifier.fillMaxWidth().padding(vertical = 10.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                // 点标题和依据进该点子详情（ideas-detail D22），按钮仍可就地开始 / 忽略
                Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).clickable(onClickLabel = tr(R.string.idea_view_details)) { s.str("idea_id")?.let(openIdea) },
                    verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(i.str("title") ?: "", style = MuseType.cardTitle)
                (i.str("rationale")?.takeIf { it.isNotBlank() } ?: i.str("summary")?.takeIf { it.isNotBlank() })?.let {
                    Text(it, style = MuseType.body, color = Muse.textSecondary, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                }
                androidx.compose.foundation.layout.FlowRow(Modifier.padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Pill(tr(R.string.gd_lets_do_it), { onDecide(sid, true) }, kind = PillKind.Primary, enabled = deciding == null, compact = true)
                    Pill(tr(R.string.dismiss), { onDecide(sid, false) }, kind = PillKind.Ghost, enabled = deciding == null, compact = true)
                }
            }
        }
    }

    if (!system) d.str("goal_id")?.let { gid -> GoalDiscovery(gid, onOpenChat) { SectionHead(tr(R.string.pw_by_familiar)) } } // 目标下的主动留痕

    val made = d.objs("artifacts")
    if (made.isNotEmpty()) { // 这个目标做出的文件（T-146）：新的在前，点开进预览
        val openArtifact = LocalOpenArtifact.current
        SectionHead(tr(R.string.gd_made_files))
        made.forEach { f ->
            val aid = f.str("artifact_id") ?: return@forEach
            val title = f.str("title") ?: ""
            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).clickable(onClickLabel = title) { ArtifactSeed.put(aid, title, f.obj("file")?.str("ext")); openArtifact(aid) }.padding(vertical = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(title, style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.size(20.dp))
            }
        }
    }

    val tids = d.arr("task_ids").map { it.text() }
    val bound = tasks.filter { it.str("job_id") in tids && !TaskLogic.isHeartbeat(it) }
    if (bound.isNotEmpty()) {
        SectionHead(tr(R.string.gd_tasks))
        bound.forEach { t ->
            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).clickable(onClickLabel = tr(R.string.run_history)) { t.str("job_id")?.let(onOpenTask) }.padding(vertical = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Icon(FamiliarIcons.clock, null, tint = Muse.textTertiary, modifier = Modifier.padding(top = 1.dp).size(20.dp))
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(TaskLogic.name(t), style = MuseType.body)
                    Text(TaskLogic.subtitle(t), style = MuseType.caption)
                }
                Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.padding(top = 1.dp).size(20.dp))
            }
        }
    }

    SectionHead(tr(R.string.gd_activity))
    val z = ZoneId.systemDefault()
    val ups = d.objs("updates").mapNotNull { u -> u.long("at")?.let { at -> u to Instant.ofEpochMilli(ms(at)).atZone(z) } }.sortedByDescending { it.second }
    if (ups.isEmpty()) Text(tr(R.string.gd_activity_empty), style = MuseType.body, color = Muse.textSecondary)
    // 与 web toLocaleTimeString(2-digit) 一致：zh 24 小时制，en 12 小时制带 AM/PM
    val hm = dev.yoli.pam.L.locale().let { DateTimeFormatter.ofPattern(if (it.language == "zh") "HH:mm" else "hh:mm a", if (it.language == "zh") it else java.util.Locale.US) }
    ups.groupBy { it.second.toLocalDate() }.forEach { (day, list) ->
        Text(goalDayLabel(day), style = MuseType.section, modifier = Modifier.padding(top = 8.dp, bottom = 4.dp).semantics { heading() })
        list.forEach { (u, at) ->
            Column(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                if (u.str("source") == "proactive") Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(u.str("title") ?: "", style = MuseType.body, modifier = Modifier.weight(1f, fill = false))
                    Text(tr(R.string.gd_by_familiar), style = MuseType.caption, color = Muse.accent, maxLines = 1, modifier = Modifier.padding(start = 8.dp))
                } else Text(u.str("title") ?: "", style = MuseType.body)
                u.str("summary")?.takeIf { it.isNotBlank() }?.let { Text(it, style = MuseType.body, color = Muse.textSecondary) }
                Text(at.format(hm), style = MuseType.caption)
            }
        }
    }
}

@Composable
private fun TextDialog(title: String, placeholder: String, ok: String, initial: String, onDismiss: () -> Unit, onOk: suspend (String) -> Boolean) {
    var v by remember { mutableStateOf(TextFieldValue(initial, TextRange(0, initial.length))) }
    val fr = remember { FocusRequester() }
    LaunchedEffect(Unit) { fr.requestFocus() }
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    val value = v.text.trim()
    val can = value.isNotEmpty() && value != initial.trim() && !busy
    fun submit() { if (!can) return; busy = true; scope.launch { try { onOk(value) } finally { busy = false } } }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title, style = MuseType.cardTitle) },
        text = {
            OutlinedTextField(v, { v = it }, Modifier.fillMaxWidth().focusRequester(fr), singleLine = true, textStyle = MuseType.body,
                placeholder = if (placeholder.isNotEmpty()) ({ Text(placeholder, style = MuseType.body, color = Muse.textTertiary) }) else null,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done), keyboardActions = KeyboardActions(onDone = { submit() }))
        },
        confirmButton = { TextButton({ submit() }, enabled = can) { Text(ok, color = if (can) Muse.accent else Muse.textTertiary) } },
        dismissButton = { TextButton(onDismiss) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 设为子目标：底部弹层，每行“设为「{title}」的子目标” */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun NestSheet(goalId: String, onDismiss: () -> Unit, onPick: suspend (String) -> Boolean) {
    val g = LocalGraph.current
    val scope = rememberCoroutineScope()
    // 打开选择器才向 Core 取候选（不含自己、子孙和现在的上级，Core 算好）；开着时 goal.updated 尾部去抖 2 s 重取
    val cands = rememberLoader(goalId) { dev.yoli.pam.net.ParentCandidates.load({ m, p -> g.client.request(m, p) }, goalId) }
    LaunchedEffect(goalId) {
        var pending: Job? = null
        g.client.events.collect { e -> if (e.event == "goal.updated") { pending?.cancel(); pending = scope.launch { delay(2_000); cands.reload() } } }
    }
    val candidates = cands.data.orEmpty()
    var busy by remember { mutableStateOf(false) }
    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = Muse.surface) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).padding(bottom = 24.dp)) {
            Text(tr(R.string.gd_nest), style = MuseType.cardTitle, modifier = Modifier.padding(bottom = 8.dp).semantics { heading() })
            candidates.forEach { c ->
                val gid = c.str("goal_id") ?: return@forEach
                val label = tr(R.string.gd_nest_under_fmt, c.str("title") ?: "")
                Text(label, style = MuseType.body,
                    modifier = Modifier.fillMaxWidth().clickable(enabled = !busy, onClickLabel = label, role = Role.Button) { busy = true; scope.launch { try { onPick(gid) } finally { busy = false } } }.padding(vertical = 14.dp))
            }
        }
    }
}

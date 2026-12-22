// 目标页（specs/goals-list.md）：照 Muse 居左，「追踪」（助手追踪的事 + 定时任务）/「目标」（用户目标）两组，组间一条分隔线。
// 「Familiar 自己在做的事」（goals.list source=system，系统预设目标）另成一组，组尾和顶栏 ⋯ 都能打开「后台在做什么」（LoopViews.kt BackgroundSheet）；开着持续推进的目标行下多一行状态。
// 顶栏 ⋯（GoalsPageMenu，经 PageMenu 注册进 TopBar）里是列表选项（只存本机）和已完成的目标。
// 行：复选框（勾选即完成）+ 标题 + 副标题 + >；点行打开目标详情（GoalDetailScreen，MainScaffold 的 Overlay.Goal）。定时任务行与留意清单行在 TaskTracking.kt（开关在行上，点开任务详情）。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.text
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

private const val FOLD = 3 // 每组先露 3 项，多的折成「再显示 N 项」；只多 1 项时直接全露，不为 1 项占一行折叠行（自定，规格 E11、U09）

/** 组标题、分类名照 M10 实测约 17sp（规格 §5、U24）：用 MuseType.groupTitle，分类名同字号常规字重 */
private val groupTitleStyle get() = MuseType.groupTitle

/** 列表选项（⋯）：只存本机 SharedPreferences，不跨设备同步。顶栏菜单和列表共用这一份状态。 */
object GoalListOpts {
    private const val PREFS = "pam.goals.listopts"
    var goalsFirst by mutableStateOf(false)
    var subtitles by mutableStateOf(true)
    var autoSort by mutableStateOf(true)
    var showCompleted by mutableStateOf(false)
    var showBackground by mutableStateOf(false) // 「后台在做什么」底部弹层
    private var loaded = false
    fun load(c: Context) {
        if (loaded) return
        val p = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        goalsFirst = p.getBoolean("goals_first", false); subtitles = p.getBoolean("subtitles", true); autoSort = p.getBoolean("auto_sort", true)
        loaded = true
    }
    fun save(c: Context) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putBoolean("goals_first", goalsFirst).putBoolean("subtitles", subtitles).putBoolean("auto_sort", autoSort).apply()
    }
}

/** 顶栏右侧 ⋯（只在目标 tab，经 A:shell 的 PageMenu 注册）：优先显示（单选）/ 显示副标题 / 自动排序（勾选）/ 已完成的目标 */
@Composable
private fun GoalsPageMenu() {
    val ctx = LocalContext.current
    val o = GoalListOpts
    val first = tr(R.string.goals_show_first)
    PageMenu(listOf(
        PageMenuItem.Radio(first, tr(R.string.goals_tracking), !o.goalsFirst) { o.goalsFirst = false; o.save(ctx) },
        PageMenuItem.Radio(first, tr(R.string.goals_group), o.goalsFirst) { o.goalsFirst = true; o.save(ctx) },
        PageMenuItem.Divider,
        PageMenuItem.Toggle(tr(R.string.goals_show_subtitles), o.subtitles) { o.subtitles = it; o.save(ctx) },
        PageMenuItem.Toggle(tr(R.string.goals_sort_auto), o.autoSort) { o.autoSort = it; o.save(ctx) },
        PageMenuItem.Divider,
        PageMenuItem.Action(tr(R.string.goals_completed)) { o.showCompleted = true },
        PageMenuItem.Action(tr(R.string.lp_bg_entry)) { o.showBackground = true },
    ))
}

/** 列表只放根目标：没有 parent_id，或父目标不在当前列表里 */
private fun roots(all: List<JsonObject>): List<JsonObject> {
    val ids = all.mapNotNull { it.str("goal_id") }.toSet()
    return all.filter { val p = it.str("parent_id"); p == null || p !in ids }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun GoalsScreen(
    onLocate: (String?, String?) -> Unit, onDraft: (String) -> Unit,
    openTask: Pair<String, String?>? = null, onTaskOpened: () -> Unit = {}, onEditTask: (String) -> Unit = {},
    onOpenGoal: (String) -> Unit = {}, // 点行进目标详情（goals-detail）
    openGroup: String? = null, onGroupOpened: () -> Unit = {}, // 从聊天里消息顶上的标签点过来：滚到那一组（链上各层 id 连起来）
    covered: Boolean = false, // 详情覆盖目标页时由外层优先处理返回
) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    GoalListOpts.load(ctx) // 首帧之前同步读（幂等），避免先按默认值画一帧再跳
    val o = GoalListOpts
    GoalsPageMenu()
    val act = rememberAction()
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    // 上次拉到的先画（net/ViewCache.kt）：进目标页不再从骨架屏等 5 秒，后台再刷新
    val groupsCache = LoaderCache.objs(dev.yoli.pam.net.ViewCache.GOAL_GROUPS)
    var groups by remember { mutableStateOf(g.viewCache.get(groupsCache.key)?.let { s -> runCatching { groupsCache.decode(kotlinx.serialization.json.Json.parseToJsonElement(s)) }.getOrNull() } ?: emptyList()) } // goals.list 的 groups：现有的全部项目（「放到哪个项目」的选项）
    // 首屏取第一页（lite，每页 50）先画，其余页在后台接着取到取完（分组、父子要全了才完整）；缓存只存第一页
    val goalsRef = remember { arrayOfNulls<Loader<List<JsonObject>>>(1) }
    // 重拉时屏上已有更长的列表：后台补页补到不比它短才换上，免得先缩成第一页再长回去
    fun grow(list: List<JsonObject>) { goalsRef[0]?.let { l -> if ((l.data?.size ?: 0) <= list.size) l.data = list } }
    val goals = rememberLoader(cache = LoaderCache(dev.yoli.pam.net.ViewCache.GOALS_P1, { l -> kotlinx.serialization.json.JsonArray(l.take(dev.yoli.pam.net.GoalPages.PAGE)) }, LoaderCache.objs(dev.yoli.pam.net.ViewCache.GOALS_P1).decode)) {
        dev.yoli.pam.net.GoalPages.loadAll({ m, p -> g.client.request(m, p) },
            onFirst = { r -> groups = r.objs("groups"); g.viewCache.put(groupsCache.key, groupsCache.encode(groups).toString()); grow(r.objs("goals")) },
            onPage = { all -> grow(all) })
    }.also { goalsRef[0] = it }
    var renaming by remember { mutableStateOf<List<GoalGroupLogic.Ref>?>(null) }
    val homeList = androidx.compose.foundation.lazy.rememberLazyListState()
    var hlGroup by remember { mutableStateOf<String?>(null) } // 从标签点过来的那一组：组名亮着
    var goalView by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf<String?>(null) } // null = 一级页
    val listState = if (goalView == null) homeList else androidx.compose.runtime.key(goalView) { androidx.compose.foundation.lazy.rememberLazyListState() }
    val pendingScroll = remember { intArrayOf(-1) } // 切页后要滚到的条目（从标签点过来时是那一组）
    fun levelOneAll(target: String): (() -> Unit)? = if (goalView == null) ({ goalView = target }) else null
    var moving by remember { mutableStateOf<JsonObject?>(null) }
    val tasks = rememberLoader(cache = LoaderCache.objs(dev.yoli.pam.net.ViewCache.TASKS)) { g.client.request("tasks.list").objs("tasks") }
    // 系统预设目标（Familiar 自己在做的事）单独取；旧 Core 对 source=system 回 bad_request，取不到就整组不显示、不报错
    // 系统预设目标（Familiar 自己在做的事）单独取
    val system = rememberLoader(cache = LoaderCache.objs(dev.yoli.pam.net.ViewCache.GOALS_SYSTEM)) { dev.yoli.pam.net.GoalPages.loadAll({ m, p -> g.client.request(m, p) }, mapOf("source" to LoopLogic.SYSTEM)) }
    DebouncedReload(goals, "goal.updated")
    DebouncedReload(system, "goal.updated")
    DebouncedReload(tasks, "tasks.updated")
    var taskOpen by remember { mutableStateOf<Pair<String, String?>?>(null) } // job_id, 要高亮的 run_id（tasks-tracking C1/D4）
    val page = GoalsPage.of(goalView, detailOpen = taskOpen != null)
    androidx.activity.compose.BackHandler(enabled = !covered && page.pageHandlesBack) { goalView = (page.back() as? GoalsPage.Section)?.view }
    var confirmDelete by remember { mutableStateOf<JsonObject?>(null) }
    var hlJob by remember { mutableStateOf<String?>(null) } // 从聊天 / 目标详情打开的任务：列表里高亮这一行、展开折叠（和 web ?job= 一致）
    LaunchedEffect(openTask) { if (openTask != null) { taskOpen = openTask; hlJob = openTask.first; onTaskOpened() } }
    // 重连后重拉任务：断线期间错过的运行状态（F3；DebouncedReload 只在出错时重拉）
    LaunchedEffect(Unit) { var first = true; g.client.state.collect { if (it is dev.yoli.pam.net.ConnState.Connected) { if (!first) tasks.reload(); first = false } } }
    val hidden = remember { mutableStateListOf<String>() } // 刚勾完成、等 Core 回来前先藏起来

    fun patchTask(jid: String, vararg kv: Pair<String, Any?>) { tasks.data = tasks.data?.map { if (it.str("job_id") == jid) it.with(*kv) else it } }
    fun toggle(t: JsonObject, on: Boolean) {
        val jid = t.str("job_id") ?: return
        val before = t
        patchTask(jid, "enabled" to on, "state" to (if (t.str("state") == "running") "running" else if (on) "active" else "paused"))
        scope.launch {
            runCatching { g.client.request("tasks.update", jsonOf("job_id" to jid, "enabled" to on)).obj("task") }
                .onSuccess { r -> if (r != null) tasks.data = tasks.data?.map { if (it.str("job_id") == jid) r else it } }
                .onFailure { e ->
                    tasks.data = tasks.data?.map { if (it.str("job_id") == jid) before else it }
                    val gone = (e as? dev.yoli.pam.net.RpcException)?.code == "not_found"
                    snack.show(if (gone) TaskLogic.errText(e) else tr(R.string.tt_toggle_failed)); if (gone) tasks.reload()
                }
        }
    }
    fun runNow(t: JsonObject) {
        val jid = t.str("job_id") ?: return
        patchTask(jid, "state" to "running")
        scope.launch {
            runCatching { g.client.request("tasks.run", jsonOf("job_id" to jid)).str("run_id") }
                .onSuccess { rid -> if (rid != null) TaskRunWatch.runs[rid] = jid } // 结束提示由 MainScaffold 的 TaskRunWatcher 给
                .onFailure { e -> tasks.reload(); snack.show(TaskLogic.errText(e)) }
        }
    }
    fun deleteTask(t: JsonObject) {
        val jid = t.str("job_id") ?: return
        scope.launch {
            val result = runCatching { g.client.request("tasks.delete", jsonOf("job_id" to jid)) }
                .onSuccess { snack.show(tr(R.string.deleted)) }
                .onFailure { e ->
                    when ((e as? dev.yoli.pam.net.RpcException)?.code) {
                        "not_found" -> snack.show(tr(R.string.deleted))
                        "busy" -> snack.show(tr(R.string.tt_delete_busy)) // 运行里还有停不下来的回合（cascade.halt），什么都没删
                        else -> snack.show(TaskLogic.errText(e))
                    }
                }
            if (result.isSuccess || (result.exceptionOrNull() as? dev.yoli.pam.net.RpcException)?.code == "not_found") {
                tasks.data = tasks.data?.filter { it.str("job_id") != jid }
            }
            tasks.reload()
        }
    }
    fun complete(goal: JsonObject) {
        val id = goal.str("goal_id") ?: return
        hidden.add(id)
        scope.launch {
            runCatching { g.client.request("goals.update", jsonOf("goal_id" to id, "status" to "completed")) }
                .onSuccess { r -> snack.show(LoopText.doneSnack(GoalViewLogic.displayTitle(goal.str("title").orEmpty()), LoopLogic.ended(r.obj("ended")))); goals.reload() }
                .onFailure { hidden.remove(id); snack.show(tr(R.string.goal_complete_failed)) }
        }
    }
    val loopBusy = remember { mutableStateListOf<String>() }
    fun toggleLoop(goal: JsonObject, on: Boolean) {
        val id = goal.str("goal_id") ?: return
        if (id in loopBusy) return
        loopBusy.add(id)
        scope.launch {
            runCatching { g.client.request("goals.loop.update", jsonOf("goal_id" to id, "op" to if (on) "resume" else "pause")).objs("goals").firstOrNull() }
                .onSuccess { r -> if (r != null) system.data = system.data?.map { if (it.str("goal_id") == id) r else it } }
                .onFailure { e -> if (e is kotlinx.coroutines.CancellationException) throw e; snack.show(LoopText.errText(e)) }
            loopBusy.remove(id)
        }
    }
    fun reorder(ids: List<String>) {
        val pos = ids.withIndex().associate { it.value to it.index }
        goals.data = goals.data?.sortedBy { pos[it.str("goal_id")] ?: Int.MAX_VALUE }
        scope.launch {
            runCatching { g.client.request("goals.reorder", jsonOf("ids" to ids)) }
                .onFailure { snack.show(tr(R.string.goal_reorder_failed)); goals.reload() }
        }
    }

    // 刷新回来的 active 列表里已经没有的 id 就不用再藏：之后从详情或助手改回 active 的目标能正常回到列表
    LaunchedEffect(goals.data) { val live = goals.data.orEmpty().mapNotNull { it.str("goal_id") }.toSet(); hidden.retainAll(live) }
    val all = goals.data.orEmpty().filter { it.str("goal_id") !in hidden }
    val rs = roots(all).let { r -> if (o.autoSort) r.sortedByDescending { it.long("updated_at") ?: 0L } else r }
    val tracking = rs.filter { it.str("source") == "assistant_tracking" }
    // 归得出项目的每个项目一组（不分自己开的还是接过来的）；归不出的照原样分在「目标」和「从别的 AI 工具接过来的」里
    // 等你定的（接过来的目标停在最后一步）先单拎出来放在页顶：每组只露 3 项、其余折成「再显示 N 项」，它混在上百个目标里点不到（docs/design/loop.md T-079）
    val (waitingYou, notWaiting) = LoopLogic.splitWaitingYou(rs.filter { it.str("source") != "assistant_tracking" })
    val (sections, rest) = GoalGroupLogic.split(notWaiting)
    val mine = rest.filter { !LoopLogic.isHandoff(it) }
    val handoff = rest.filter { LoopLogic.isHandoff(it) }
    val taskList = tasks.data.orEmpty()
    val loading = (goals.loading && goals.data == null) || (tasks.loading && tasks.data == null)
    val failed = (goals.error != null && goals.data == null) || (tasks.error != null && tasks.data == null) // 目标和任务的错误合成一行（E26）

    val trackingGroup: @Composable () -> Unit = {
        val has = tracking.size + taskList.size > 0
        if (goalView == null) GroupHead(tr(R.string.goals_tracking)) {
            Box(Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.goals_track_new)) { onDraft(tr(R.string.goals_track_prefill) + " ") }
                .semantics { contentDescription = tr(R.string.goals_track_new); role = Role.Button }, contentAlignment = Alignment.Center) {
                Icon(FamiliarIcons.plus, null, tint = Muse.textTertiary, modifier = Modifier.size(24.dp))
            }
        }
        when {
            loading -> RowSkeleton()
            !has && !failed -> Note(tr(R.string.goals_tracking_empty))
            else -> {
                if (has) FoldList(forceOpen = goalView != null || (hlJob != null && taskList.any { it.str("job_id") == hlJob }), onAll = levelOneAll(VIEW_TRACKING), rows =
                    tracking.map { goal -> FoldRow(goal.str("goal_id") ?: "", true) { drag -> GoalRow(goal, o.subtitles, drag, { goal.str("goal_id")?.let(onOpenGoal) }) { complete(goal) } } } +
                        taskList.map { t -> FoldRow("task-" + (t.str("job_id") ?: ""), false) { _ -> TaskRow(t, o.subtitles, { taskOpen = (t.str("job_id") ?: "") to null }, hl = t.str("job_id") == hlJob) { on -> toggle(t, on) } } },
                    dragIds = if (o.autoSort) null else tracking.mapNotNull { it.str("goal_id") }, onReorder = ::reorder,
                )
                if (failed) ErrorLine { if (goals.error != null) goals.reload(); if (tasks.error != null) tasks.reload() }
            }
        }
    }
    val goalsGroup: (@Composable () -> Unit)? = if (mine.isNotEmpty() || loading) ({
        if (goalView == null) GroupHead(tr(R.string.goals_group))
        if (loading) RowSkeleton() else FoldList(
            mine.map { goal -> FoldRow(goal.str("goal_id") ?: "", true) { drag -> GoalRow(goal, o.subtitles, drag, { goal.str("goal_id")?.let(onOpenGoal) }, onMove = { moving = goal }) { complete(goal) } } },
            if (o.autoSort) null else mine.mapNotNull { it.str("goal_id") }, ::reorder,
            forceOpen = goalView != null, onAll = levelOneAll(VIEW_GOALS),
        )
    }) else null
    // 按项目分的组：组名是整条链，行尾能改名；组里不能拖
    val projectGroups: List<@Composable () -> Unit> = sections.map { s ->
        val group: @Composable () -> Unit = {
            val text = GoalGroupLogic.chainText(s.chain.map { it.name })
            Column(if (hlGroup == s.key) Modifier.background(Muse.accentSoft, RoundedCornerShape(8.dp)) else Modifier) { GroupHead(text) {
                Box(Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.gg_rename)) { renaming = s.chain }
                    .semantics { contentDescription = tr(R.string.gg_rename_fmt, text); role = Role.Button }, contentAlignment = Alignment.Center) {
                    Icon(FamiliarIcons.edit, null, tint = Muse.textTertiary, modifier = Modifier.size(18.dp))
                }
            } }
            FoldList(s.goals.map { goal ->
                FoldRow(goal.str("goal_id") ?: "", false) { drag ->
                    GoalRow(goal, o.subtitles, drag, { goal.str("goal_id")?.let(onOpenGoal) },
                        if (LoopLogic.isHandoff(goal)) LoopText.handoffLine(LoopLogic.of(goal)?.handoff) else "", onMove = { moving = goal }) { complete(goal) }
                }
            }, null, ::reorder, forceOpen = true)
        }
        group
    }
    // 从别的 AI 工具接过来、已经开做的：和用户自己的目标分开，不能拖；能勾完成（等于他收下了）。还没开做的是后台候选，不在这里
    val handoffGroup: (@Composable () -> Unit)? = if (handoff.isNotEmpty() && !loading) ({
        FoldList(handoff.map { goal -> FoldRow(goal.str("goal_id") ?: "", false) { drag -> GoalRow(goal, o.subtitles, drag, { goal.str("goal_id")?.let(onOpenGoal) }, LoopText.handoffLine(LoopLogic.of(goal)?.handoff), onMove = { moving = goal }) { complete(goal) } } },
            null, ::reorder, forceOpen = true)
    }) else null
    val sysList = system.data.orEmpty().filter { it.str("goal_id") != null }
    // 「Familiar 自己在做的事」：和用户目标分开，不能拖、不能勾完成；没有内容整组不显示。组尾是「后台在做什么」入口（⋯ 菜单里也有）
    val systemGroup: (@Composable () -> Unit)? = if (sysList.isNotEmpty()) ({
        sysList.forEach { sg ->
            val id = sg.str("goal_id")!!
            SystemGoalRow(sg, id in loopBusy, { onOpenGoal(id) }) { on -> toggleLoop(sg, on) }
        }
        Row(
            Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(10.dp)).clickable(onClickLabel = tr(R.string.lp_bg_entry), role = Role.Button) { o.showBackground = true },
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(tr(R.string.lp_bg_entry), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.weight(1f))
            Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.size(20.dp))
        }
    }) else null
    val waitingGroup: (@Composable () -> Unit)? = if (waitingYou.isNotEmpty() && !loading) ({
        GroupHead(tr(R.string.ls_waiting))
        FoldList(waitingYou.map { goal -> FoldRow(goal.str("goal_id") ?: "", false) { drag ->
            GoalRow(goal, o.subtitles, drag, { goal.str("goal_id")?.let(onOpenGoal) },
                if (LoopLogic.isHandoff(goal)) LoopText.handoffLine(LoopLogic.of(goal)?.handoff) else "", onMove = { moving = goal }) { complete(goal) } } },
            null, ::reorder, fold = LoopLogic.WAITING_FOLD)
    }) else null
    val currentView = goalView
    val lead = (if (o.goalsFirst) listOf(goalsGroup, trackingGroup) else listOf(trackingGroup, goalsGroup)).filterNotNull()
    // 「等你定的」是要他拍板的目标，Android 一直放在页顶，留在一级页
    val blocks: List<@Composable () -> Unit> = when (currentView) {
        null -> listOfNotNull(waitingGroup) + lead
        VIEW_TRACKING -> listOf(trackingGroup)
        VIEW_GOALS -> listOfNotNull(goalsGroup)
        VIEW_PROJECTS -> projectGroups
        VIEW_HANDOFF -> listOfNotNull(handoffGroup)
        VIEW_SYSTEM -> listOfNotNull(systemGroup)
        else -> emptyList()
    }
    val discoveries = rememberDiscoveries()
    val discoveryCount = discoveries?.rows?.let { it.done.size + it.oneStep.size + it.suggest.size } ?: 0
    val moreEntries = if (loading) emptyList() else listOf(
        MoreEntry(VIEW_DISCOVERY, tr(R.string.pw_discoveries), discoveryCount),
        MoreEntry(VIEW_PROJECTS, tr(R.string.goals_projects), sections.sumOf { it.goals.size }),
        MoreEntry(VIEW_HANDOFF, tr(R.string.lp_handoff_group), handoff.size),
        MoreEntry(VIEW_SYSTEM, tr(R.string.lp_system_group), sysList.size),
    ).filter { it.count > 0 }
    LaunchedEffect(currentView) {
        val target = pendingScroll[0]
        pendingScroll[0] = -1
        if (currentView == VIEW_PROJECTS && target >= 0) listState.requestScrollToItem(target)
    }
    // 先接走一次性请求，切页或离开目标 tab 后不再补跳。缓存和分批回填都可能只有部分项目。
    var pendingGroup by remember(currentView) { mutableStateOf<String?>(null) }
    LaunchedEffect(openGroup) {
        if (openGroup != null) { pendingGroup = openGroup; onGroupOpened() }
    }
    val group = pendingGroup
    if (group != null && openGroup == null) {
        val cancelled = covered || taskOpen != null || openTask != null || listState.isScrollInProgress ||
            renaming != null || moving != null || o.showCompleted || o.showBackground
        val ready = !goals.loading && (goals.data != null || goals.error != null)
        LaunchedEffect(group, ready, cancelled) {
            if (!ready && !cancelled) return@LaunchedEffect
            pendingGroup = null
            if (cancelled) return@LaunchedEffect
            val i = GoalGroupLogic.sectionFor(sections.map { it.key }, group)
            if (i < 0) return@LaunchedEffect
            hlGroup = sections[i].key
            val target = 1 + 2 * i // 第 0 项是页头，每组后面跟一段留白
            if (currentView == VIEW_PROJECTS) listState.requestScrollToItem(target)
            else { pendingScroll[0] = target; goalView = VIEW_PROJECTS }
        }
    }

    if (currentView == VIEW_DISCOVERY) {
        DiscoveryWindow(discoveries, onOpenChat = { onLocate(it, null) }) { GoalViewHead(goalViewTitle(currentView)) { goalView = null } }
    } else LazyColumn(Modifier.fillMaxSize(), state = listState, contentPadding = PaddingValues(bottom = 24.dp)) {
        item {
            if (currentView != null) GoalViewHead(goalViewTitle(currentView), onNew = if (currentView == VIEW_TRACKING) ({ onDraft(tr(R.string.goals_track_prefill) + " ") }) else null) { goalView = null }
            else SectionTitle(tr(R.string.tab_goals))
        }
        blocks.forEach { b ->
            item { Column(Modifier.padding(horizontal = 20.dp)) { b() } }
            item { Spacer(Modifier.height(16.dp)) }
        }
        if (currentView == null) item { MoreGroups(moreEntries) { goalView = it } }
    }

    if (o.showBackground) BackgroundSheet(onDismiss = { o.showBackground = false }, onOpenGoal = onOpenGoal)
    renaming?.let { chain -> RenameGroupDialog(chain, onDismiss = { renaming = null }) { goals.reload() } }
    moving?.let { goal -> MoveGoalDialog(goal, groups, onDismiss = { moving = null }) { goals.reload() } }
    if (o.showCompleted) CompletedDialog(onDismiss = { o.showCompleted = false }) { id -> hidden.remove(id); goals.reload() }
    taskOpen?.let { (jid, hlRun) ->
        TaskSheet(jid, taskList.firstOrNull { it.str("job_id") == jid }, hlRun, onDismiss = { taskOpen = null; hlJob = null },
            onToggle = ::toggle, onRun = ::runNow,
            onEdit = { t -> taskOpen = null; onEditTask(if (TaskLogic.isHeartbeat(t)) tr(R.string.tt_edit_watch_prefill) else tr(R.string.tt_edit_prefill_fmt, TaskLogic.name(t))) },
            onDelete = { t -> taskOpen = null; confirmDelete = t },
        ) { sid, mid -> taskOpen = null; onLocate(sid, mid) }
    }
    confirmDelete?.let { t ->
        AlertDialog(
            onDismissRequest = { confirmDelete = null },
            title = { Text(tr(R.string.tt_delete_q)) },
            text = {
                androidx.compose.foundation.layout.Column {
                    Text(tr(R.string.tt_delete_body_fmt, TaskLogic.name(t)), style = MuseType.body)
                    t.str("job_id")?.let { DeleteDoing("tasks.delete_preview", "job_id", it) }
                }
            },
            confirmButton = { TextButton({ confirmDelete = null; deleteTask(t) }) { Text(tr(R.string.delete), color = Muse.destructive) } },
            dismissButton = { TextButton({ confirmDelete = null }) { Text(tr(R.string.cancel)) } },
            containerColor = Muse.surface,
        )
    }
}

/** 收到事件后 2 秒尾部去抖再重拉（照 Muse GOAL_ACTIVITY_INVALIDATE_DEBOUNCE_MS）；重连且上次失败时立即重拉 */
@Composable
private fun DebouncedReload(loader: Loader<*>, event: String) {
    val g = LocalGraph.current
    val scope = rememberCoroutineScope()
    var pending by remember { mutableStateOf<Job?>(null) }
    LaunchedEffect(Unit) { g.client.events.collect { if (it.event == event) { pending?.cancel(); pending = scope.launch { delay(2_000); loader.reload() } } } }
    OnReconnect { loader.reload() }
}

@Composable
private fun GroupHead(text: String, trailing: (@Composable () -> Unit)? = null) {
    Row(Modifier.fillMaxWidth().heightIn(min = 44.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(text, style = groupTitleStyle, modifier = Modifier.weight(1f).semantics { heading() })
        trailing?.invoke()
    }
}

@Composable
private fun Note(text: String) = Text(text, style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp))

@Composable
private fun ErrorLine(onRetry: () -> Unit) {
    Row(Modifier.fillMaxWidth().padding(bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(tr(R.string.goals_load_failed), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.weight(1f, fill = false))
        Text(tr(R.string.retry), style = MuseType.body, color = Muse.accent,
            modifier = Modifier.padding(start = 8.dp).clip(RoundedCornerShape(6.dp)).clickable(onClickLabel = tr(R.string.retry), onClick = onRetry).padding(vertical = 4.dp, horizontal = 4.dp))
    }
}

@Composable
private fun RowSkeleton() {
    Column(Modifier.semantics(mergeDescendants = true) { contentDescription = tr(R.string.loading) }) {
        repeat(2) {
            Row(Modifier.fillMaxWidth().padding(vertical = 10.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Box(Modifier.size(20.dp).clip(RoundedCornerShape(5.dp)).background(Muse.skeleton))
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) { SkeletonBar(0.45f, 12.dp); SkeletonBar(0.75f, 10.dp) }
            }
        }
    }
}

// ---------- 折叠 + 组内手动拖动（长按拖，读屏用「上移 / 下移」自定义操作） ----------
internal class DragState(val move: (Int) -> Unit, val dragging: Boolean, val modifier: Modifier, val actions: List<CustomAccessibilityAction>)
private class FoldRow(val key: String, val draggable: Boolean, val content: @Composable (DragState?) -> Unit)

// 一级页只放「追踪」「目标」「主动发现」各前 3 项和「更多」入口；全部条目和其余分组在二级页（和 web #/goals?v=<view> 同一套名字）
private const val VIEW_TRACKING = "tracking"
private const val VIEW_GOALS = "goals"
private const val VIEW_DISCOVERY = "discovery"
private const val VIEW_PROJECTS = "projects"
private const val VIEW_HANDOFF = "handoff"
private const val VIEW_SYSTEM = "system"

private fun goalViewTitle(view: String): String = when (view) {
    VIEW_TRACKING -> tr(R.string.goals_tracking)
    VIEW_GOALS -> tr(R.string.goals_group)
    VIEW_DISCOVERY -> tr(R.string.pw_discoveries)
    VIEW_PROJECTS -> tr(R.string.goals_projects)
    VIEW_HANDOFF -> tr(R.string.lp_handoff_group)
    else -> tr(R.string.lp_system_group)
}

// onAll 不为空（一级页）：只露前 fold 项，组尾「全部 N 项」进二级页，不再原地展开
@Composable
private fun FoldList(rows: List<FoldRow>, dragIds: List<String>?, onReorder: (List<String>) -> Unit, forceOpen: Boolean = false, fold: Int = FOLD, onAll: (() -> Unit)? = null) {
    var open by remember { mutableStateOf(false) }
    val capped = onAll != null && !forceOpen
    val shown = if (capped) rows.take(fold) else if (open || forceOpen || rows.size <= fold + 1) rows else rows.take(fold)
    var dragKey by remember { mutableStateOf<String?>(null) }
    var dy by remember { mutableStateOf(0f) }
    val heights = remember { mutableStateMapOf<String, Int>() }
    fun move(id: String, to: Int) {
        val ids = dragIds ?: return
        val cur = ids.filter { it != id }.toMutableList()
        cur.add(to.coerceIn(0, cur.size), id)
        if (cur != ids) onReorder(cur)
    }
    Column {
        shown.forEach { r ->
            val idx = dragIds?.indexOf(r.key) ?: -1
            val drag = if (r.draggable && idx >= 0) {
                val h = (heights[r.key] ?: 1).toFloat()
                DragState(
                    move = { d -> move(r.key, idx + d) }, dragging = dragKey == r.key,
                    modifier = Modifier
                        .graphicsLayer { if (dragKey == r.key) { translationY = dy; shadowElevation = 12f } }
                        .pointerInput(r.key, idx, dragIds) {
                            detectDragGesturesAfterLongPress(
                                onDragStart = { dragKey = r.key; dy = 0f },
                                onDragEnd = { val steps = (dy / h).let { kotlin.math.round(it).toInt() }; dragKey = null; dy = 0f; if (steps != 0) move(r.key, idx + steps) },
                                onDragCancel = { dragKey = null; dy = 0f },
                            ) { ch, amt -> ch.consume(); dy += amt.y }
                        },
                    actions = listOfNotNull(
                        if (idx > 0) CustomAccessibilityAction(tr(R.string.goals_move_up)) { move(r.key, idx - 1); true } else null,
                        if (idx < dragIds!!.size - 1) CustomAccessibilityAction(tr(R.string.goals_move_down)) { move(r.key, idx + 1); true } else null,
                    ),
                )
            } else null
            Box(Modifier.onGloballyPositioned { heights[r.key] = it.size.height }) { r.content(drag) }
        }
        if (capped && rows.size > fold) Row(
            Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(12.dp))
                .clickable(onClickLabel = tr(R.string.goals_all_fmt, rows.size), role = Role.Button) { onAll?.invoke() }
                .padding(vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.size(20.dp))
            Text(tr(R.string.goals_all_fmt, rows.size), style = MuseType.body, color = Muse.textSecondary)
        }
        if (!capped && rows.size > fold + 1 && !forceOpen) Row(
            Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(12.dp))
                .clickable(onClickLabel = if (open) tr(R.string.goals_show_less) else tr(R.string.goals_show_more_fmt, rows.size - fold), role = Role.Button) { open = !open }
                .semantics(mergeDescendants = true) { stateDescription = if (open) tr(R.string.expanded) else tr(R.string.collapsed) }
                .padding(vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Icon(FamiliarIcons.grip, null, tint = Muse.textTertiary, modifier = Modifier.size(20.dp))
            Text(if (open) tr(R.string.goals_show_less) else tr(R.string.goals_show_more_fmt, rows.size - fold), style = MuseType.body, color = Muse.textSecondary)
        }
    }
}

@Composable
internal fun ChatDiscoveryScreen(exit: String, onOpenChat: (String) -> Unit, onBack: () -> Unit) {
    DiscoveryWindow(rememberDiscoveries(), onOpenChat, initialExit = exit) {
        GoalViewHead(tr(R.string.pw_discoveries), onBack = onBack)
    }
}

@Composable
private fun GoalViewHead(title: String, onNew: (() -> Unit)? = null, onBack: () -> Unit) {
    SubHead(title, onBack) {
        if (onNew != null) RoundButton(FamiliarIcons.plus, tr(R.string.goals_track_new), Modifier, onNew)
    }
}

private class MoreEntry(val view: String, val label: String, val count: Int)

// 分类共用一个列表，图标和数量都在固定区域，不挤压分类名称。
@Composable
private fun MoreGroups(entries: List<MoreEntry>, onOpen: (String) -> Unit) {
    if (entries.isEmpty()) return
    Column(Modifier.padding(horizontal = 20.dp)) {
        GroupHead(tr(R.string.more))
        MuseCard(padding = PaddingValues(0.dp)) {
            entries.forEachIndexed { i, entry ->
                if (i > 0) HorizontalDivider(Modifier.padding(start = 48.dp), color = Muse.divider)
                val icon = when (entry.view) {
                    VIEW_DISCOVERY -> FamiliarIcons.sparkle
                    VIEW_PROJECTS -> FamiliarIcons.folder
                    VIEW_HANDOFF -> FamiliarIcons.link
                    else -> FamiliarIcons.clock
                }
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 56.dp)
                        .clickable(onClickLabel = entry.label, role = Role.Button) { onOpen(entry.view) }
                        .padding(horizontal = 16.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Icon(icon, null, tint = Muse.textSecondary, modifier = Modifier.size(20.dp))
                    Text(entry.label, style = MuseType.list, modifier = Modifier.weight(1f))
                    Text(entry.count.toString(), style = MuseType.caption)
                    Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.size(18.dp))
                }
            }
        }
    }
}

/**
 * 目标列表的一行（标题 + 真实 `GoalStateLine` 状态行 + 勾选框 + 箭头）。
 * [locked]：3 步导览把 fixture 喂进来时只画外观、不接任何动作（不跳详情、不勾完成、不出箭头），
 *          与 Web 演示态给真实行加 locked 同一口径。
 */
@Composable
internal fun GoalRow(
    goal: JsonObject, subs: Boolean, drag: DragState?, onOpen: () -> Unit, meta: String = "",
    onMove: (() -> Unit)? = null, locked: Boolean = false,
    /** 只给导览演示行：状态行允许换行到 2 行、不截断（P3）；真实目标页不传，行高规范不变 */
    wrapState: Boolean = false,
    onDone: () -> Unit,
) {
    val title = GoalViewLogic.displayTitle(goal.str("title").orEmpty())
    // 接过来的目标：状态后面跟出处 · 项目 · 日期（meta 优先，导览演示行 subs = false 也要写这条）；和标题重复就不再说一遍
    val note = meta.ifBlank { if (subs) GoalViewLogic.blurb(goal).text else "" }.takeUnless { it == title }.orEmpty()
    Row(
        (drag?.modifier ?: Modifier).fillMaxWidth().padding(bottom = 8.dp).clip(RoundedCornerShape(16.dp)).background(if (drag?.dragging == true) Muse.accentSoft else Muse.surface).border(1.dp, Muse.divider, RoundedCornerShape(16.dp))
            .then(if (locked) Modifier else Modifier.clickable(onClickLabel = tr(R.string.goals_open_detail), onClick = onOpen))
            .semantics { if (drag != null) customActions = drag.actions }
            .padding(start = 4.dp, end = 12.dp, top = 12.dp, bottom = 12.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        GoalCheck(false, tr(R.string.goals_complete_fmt, title), enabled = !locked, onToggle = onDone)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(title, style = MuseType.list, maxLines = 2, overflow = TextOverflow.Ellipsis)
            // 状态行（等你定 / 进行中 / 已完成；开着持续推进的写它的状态）；导览演示行才允许换行到 2 行
            GoalStateLine(goal, note, wrap = wrapState)
        }
        if (onMove != null) Box(
            Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.gg_move), onClick = onMove)
                .semantics { contentDescription = tr(R.string.gg_move_fmt, title); role = Role.Button }, contentAlignment = Alignment.Center,
        ) { Icon(FamiliarIcons.more, null, tint = Muse.textTertiary, modifier = Modifier.padding(top = 1.dp).size(20.dp)) }
        // 有「移动」按钮时不再补一个箭头；导览演示行（locked）不画
        if (!locked && (drag != null || onMove == null)) Icon(if (drag != null) FamiliarIcons.dragLines else FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.size(18.dp))
    }
}

/** 已完成的目标：取消勾选 → goals.update active，回到列表 */
@Composable
private fun CompletedDialog(onDismiss: () -> Unit, onRestored: (String) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val done = rememberLoader { dev.yoli.pam.net.GoalPages.loadAll({ m, p -> g.client.request(m, p) }, mapOf("status" to "completed")) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(tr(R.string.goals_completed), style = MuseType.pageTitle) },
        text = {
            val doneAt = { c: JsonObject -> c.long("completed_at") ?: c.long("updated_at") } // 旧数据没有 completed_at 时退回 updated_at
            val list = done.data?.sortedByDescending { doneAt(it) ?: 0L }
            when {
                list == null && done.loading -> LoadingDots()
                list == null -> ErrorLine(done::reload)
                list.isEmpty() -> Text(tr(R.string.goals_completed_empty), style = MuseType.body, color = Muse.textSecondary)
                else -> Column(Modifier.verticalScroll(rememberScrollState())) {
                    list.forEach { c ->
                        val title = GoalViewLogic.displayTitle(c.str("title").orEmpty())
                        Row(Modifier.fillMaxWidth().padding(vertical = 10.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                            GoalCheck(true, tr(R.string.goals_uncomplete_fmt, title)) {
                                val id = c.str("goal_id")
                                if (id != null) {
                                    done.data = done.data?.filter { it.str("goal_id") != id }
                                    scope.launch {
                                        runCatching { g.client.request("goals.update", jsonOf("goal_id" to id, "status" to "active")) }
                                            .onSuccess { onRestored(id) }.onFailure { snack.show(tr(R.string.goal_restore_failed)); done.reload() }
                                    }
                                }
                            }
                            Column(Modifier.weight(1f)) {
                                Text(title, style = MuseType.cardTitle, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                doneAt(c)?.let { Text(tr(R.string.goals_completed_at_fmt, fmtTime(it.toString())), style = MuseType.caption, color = Muse.textSecondary) }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onDismiss) { Text(tr(R.string.done), color = Muse.accent) } },
        containerColor = Muse.surface,
    )
}

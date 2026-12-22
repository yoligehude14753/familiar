// 聊天页列表：分组气泡、三点「努力工作中」指示、往上滑到顶自动翻页、跟随底部（用户上滑后停止跟随）、
// "跳到最新"按钮 + 未读计数、按 highlightId 滚动并高亮。消息项见 ChatMessage.kt，卡片见 ChatCards.kt，输入框见 ChatComposer.kt。
package dev.yoli.pam.ui

import androidx.compose.foundation.gestures.animateScrollBy
import androidx.compose.foundation.gestures.scrollBy

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.isImeVisible
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.CompositingStrategy
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionOnScreen
import androidx.compose.ui.unit.toSize
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch

internal val ChatGutter = 20.dp

// 只让仍有内容可滚的边缘淡出。遮罩限于消息列表，保留首尾完整的气泡。
private fun Modifier.chatEdges(top: Boolean, bottom: Boolean): Modifier {
    if (!top && !bottom) return this
    return graphicsLayer { compositingStrategy = CompositingStrategy.Offscreen }.drawWithCache {
        // 横屏键盘弹出时仍给中间的正文留出足够高度。
        val edge = minOf(28.dp.toPx() / size.height.coerceAtLeast(1f), .22f)
        val mask = Brush.verticalGradient(
            edge * .15f to (if (top) Color.Transparent else Color.Black),
            edge to Color.Black,
            1f - edge to Color.Black,
            1f - edge * .15f to (if (bottom) Color.Transparent else Color.Black),
        )
        onDrawWithContent {
            drawContent()
            drawRect(mask, blendMode = BlendMode.DstIn)
        }
    }
}

@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
fun ChatScreen(vm: ChatViewModel, onOpenArtifact: (String) -> Unit, onOpenSession: (String) -> Unit, onOpenTask: (ChatMsg) -> Unit = {},
               onGroupInfo: (String) -> Unit = {}) {
    val s by vm.state.collectAsStateWithLifecycle()
    val mods0 = LocalModules.current
    // 零模型进聊硬闸门（P1-10）的数据源：models.list（装上本机模型 / 填 Key / 贴算力链接成功，Core 都会发 models.updated，收到就重读）。
    // 只在主聊天拉一次；旁聊 / 群聊不拉（它们没有「这台 Familiar 有没有模型」这个问题）。
    // 连接状态也算一个键（BUG-46）：断着的时候发出去的 models.list 是空回包，连上之后必须重拉一次，
    // 否则闸门拿“没有模型”一直挡着，装上模型回来也还是那张卡。
    val g0 = LocalGraph.current
    val conn0 by g0.client.state.collectAsStateWithLifecycle()
    val models = rememberLoader(s.isMain, conn0 is dev.yoli.pam.net.ConnState.Connected) {
        if (s.isMain) g0.client.request("models.list") else kotlinx.serialization.json.JsonObject(emptyMap())
    }
    ReloadOn(models, "models.updated")
    // 深链 / 通知进了关着的群聊或 Bot 单聊：显示「此功能已关闭」（modules.md 客户端第 4 条）
    if ((s.isGroup && mods0.isOff("groups")) || (s.kind == "bot" && mods0.isOff("bots"))) { ModuleOffScreen(onBack = vm::openMain); return }
    // 群聊（collab §3.7）：同一个聊天页按 kind=group 打开；成员、谁在输入从 BotsViewModel 取
    val bvm = LocalBots.current
    val bs = bvm?.state?.collectAsStateWithLifecycle()?.value
    val group = if (s.isGroup) bs?.groups?.firstOrNull { it.id == s.groupId } else null
    val typingMembers = if (group != null) bs?.typing?.get(group.id).orEmpty().mapNotNull { id -> group.members.firstOrNull { it.botId == id } ?: bs?.bot(id)?.let { GroupMember(it.id, it.name, it.avatar) } } else emptyList()
    val typingNames = typingMembers.map { it.name }.filter { it.isNotBlank() }
    var usageShown by remember(s.groupId) { mutableStateOf(s.isGroup && bvm?.usageNoticeSeen() == false) }
    val list = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val reduce = LocalReduceMotion.current
    // 手机任务卡（docs/design/phone-card.md）：每件事只画最新那次 phone.use 的卡；只有这次调用、没有正文的那步也要显示
    val phoneRuns = remember(s.messages) { PhoneCards.latest(s.messages) }
    val phoneStates = remember(s.messages, phoneRuns) { PhoneCards.states(s.messages, phoneRuns) }
    val shows = { m: ChatMsg -> PhoneCards.shown(m, phoneRuns) }
    val visible = remember(s.messages, phoneRuns) { s.messages.filter(shows) }
    val traces = remember(s.messages, phoneRuns) { ChatTrace.byShown(s.messages, shows) } // 每条回复前面的思考和步骤（design-trace）
    val last = visible.lastOrNull()
    // 三点（A:chat-status S03）：在忙，且最后一项不是正在增长的文字、也不是活动行 / 后台行；有卡片但正文未出时也显示
    val lastA = last?.takeIf { it.role == "assistant" }
    // 状态行（design-trace，代替三点）：最后那条回复在做时挂在它的过程顶上，否则单独一行；只取阶段和工具类型
    val statusHost = if (s.busy != "idle" && lastA != null && ChatLogic.live(lastA)) lastA.id else null
    val liveText = if (s.busy == "needs_approval" && s.turn == null) tr(R.string.tr_wait_you)
        else tr(ChatTrace.statusRes(s.turn, lastA?.let(::runningActivity)))
    val turnFrom = s.messages.indexOfLast { it.role == "user" }
    val thinking = !s.isGroup && s.busy == "working" && statusHost == null
    val groupTyping = s.isGroup && typingNames.isNotEmpty()
    val note = s.note?.takeIf { it.after == last?.id && !(it.kind == "max_steps" && s.turnActive) }
    // 审批卡（cards-approval CA-04）：插在发起它的那条助手消息后面（那条没显示就挂到它前面最近一条显示的消息）；找不到的放在末尾
    val here = vm.approvalsHere(s).filterNot { PhoneCards.approvalAbsorbed(it, phoneStates) }
    // 零模型硬闸门（P1-10 / P2-8）：以前只拦 Composer，空聊天的起始建议（FirstScreenBlock）、排队列表的「现在就发」、
    // DelegatedBar 这几条路都能绕过去。这里在列表之前算一次，下面这些入口都按它走。
    // 模型状态还没读回来（null）不拦：宁可先放行，也不要闪一下错误的卡片。
    val modelUsable = if (s.isMain) models.data?.let { dev.yoli.pam.ownmachine.ReadyChecks.models(it).first } else null
    val gated = ModelGate.block(s.isMain, s.isGroup, conn0 is dev.yoli.pam.net.ConnState.Connected, mods0.isOn("model_sources"), modelUsable)
    // 首跑引导这一刻是不是正盖在上面（ui/TourActive）：引导期间模型门这张卡让位，别和引导抢同一屏（见 ModelGate.cardVisible）。
    // 引导走完 / 跳过后它自动归 false，卡片照旧出现 —— 模型门没有被藏掉，只是排在引导之后。
    val touring by TourActive.on.collectAsState()
    val rows = remember(visible, s.messages, here, s.hasMore) { ApprovalRows.build(visible, s.messages, here, s.hasMore) }
    val vIndex = remember(visible) { visible.withIndex().associate { (i, m) -> m.id to i } }
    // 分组与时间分隔（chat-messages E06 E22）
    val layout = remember(visible) { ChatLogic.layout(visible) }
    // 跨会话通信（session_comm）：连续的跨会话消息折叠成组；组展开状态按段首 id 记
    val commOn = LocalModules.current.isOn(CommState.ID) // 跨会话通信模块（modules.md：客户端只问 LocalModules）
    val commRuns = remember(visible, commOn) { CommState.runs(visible, commOn) }
    val en = tr(R.string.lang_code) == "en"
    val pendingSends = batchableSends(here) // 规则确认卡不进「全部允许」：它没有在等执行的动作
    // 列表结构：0 = 顶部（翻页提示），然后消息与审批卡交错，然后说明 / 后台行，最后三点
    val total = 1 + rows.size + (if (note != null) 1 else 0) + (if (thinking) 1 else 0) + (if (groupTyping) 1 else 0)

    // 跟随底部：只在用户手动滚动时更新，内容增长不会把它误判为"离开底部"
    // 会话键：主聊天恒为 main（sessionId 从 null 解析成 main 时不算换会话）
    val chatKey = if (s.isMain) "main" else s.sessionId ?: ChatViewModel.DRAFT_KEY
    val commOpen = remember(chatKey) { androidx.compose.runtime.mutableStateMapOf<String, Boolean>() }
    var infoOpen by remember(chatKey) { mutableStateOf(false) }
    // 清空对话：只在主聊天的 ⋯ 里给入口，旧 Core（chat.history 不带 cleared_at）不显示
    var clearAsk by remember(chatKey) { mutableStateOf(false) }
    if (clearAsk) ClearChatDialog(vm) { clearAsk = false }
    var stick by remember(chatKey) { mutableStateOf(true) }
    var seenUpTo by remember(chatKey) { mutableStateOf<String?>(null) }
    val atBottom by remember {
        derivedStateOf {
            val info = list.layoutInfo
            val lastVis = info.visibleItemsInfo.lastOrNull()
            ChatLogic.nearBottom(lastVis?.index ?: -1, info.totalItemsCount, (lastVis?.let { it.offset + it.size - info.viewportEndOffset }) ?: 0)
        }
    }
    LaunchedEffect(list, chatKey) {
        snapshotFlow { list.isScrollInProgress to atBottom }.collect { (scrolling, bottom) -> if (scrolling) stick = bottom }
    }
    LaunchedEffect(stick, last?.id) { if (stick) seenUpTo = last?.id }
    // 已读（sessions-rpc A-06 最小版，sidechat S-21 合并后以它为准）：历史加载完、跟随底部、回合结束、App 在前台 → chat.mark_seen
    val appState by androidx.lifecycle.ProcessLifecycleOwner.get().lifecycle.currentStateFlow.collectAsState()
    val foreground = appState.isAtLeast(androidx.lifecycle.Lifecycle.State.RESUMED)
    LaunchedEffect(chatKey, stick, last?.id, s.loading, s.turnActive, foreground) {
        if (stick && foreground && !s.loading && !s.turnActive && s.sessionId != null) vm.markSeen()
    }
    // soul.typing（B:soul-engine）：App 退到后台（按 Home、切走）立刻发 typing:false，不等 Core 的 6 s 超时；和 web visibilitychange 一致
    val started = appState.isAtLeast(androidx.lifecycle.Lifecycle.State.STARTED)
    LaunchedEffect(started) { if (!started) vm.typingStop() }
    val unread = if (stick) 0 else ChatLogic.unreadCount(visible, seenUpTo)

    // 自己发消息时回到底部
    val lastUserId = visible.lastOrNull { it.role == "user" }?.id
    LaunchedEffect(lastUserId) { if (ChatLogic.justSent(lastUserId)) stick = true }
    // 消息增高、引用栏、键盘和旋转都以实际测量结果为准。只由这里请求下一次布局贴底，
    // 避免多个 scrollToItem 与跳转动画互相取消，导致后续的尺寸变化无人处理。
    LaunchedEffect(list, chatKey) {
        snapshotFlow {
            if (stick && !list.isScrollInProgress && list.canScrollForward) list.layoutInfo else null
        }.collect { info ->
            if (info != null && info.totalItemsCount > 0) list.requestScrollToItem(info.totalItemsCount - 1, Int.MAX_VALUE / 2)
        }
    }
    // 列表边缘的回弹（overscroll）没收完时，Compose 会把按下当成「停住滚动」吃掉，卡片上的按钮第一下点不动（0.3.9.1 冒烟 A7）；
    // 回弹照常画，只是不再报告「进行中」
    val defaultOverscroll = androidx.compose.foundation.rememberOverscrollEffect()
    val overscroll = remember(defaultOverscroll) { defaultOverscroll?.let(::TapThroughOverscroll) }

    // 滑到顶：往前翻页（只在用户滚动中触发，避免首屏定位时误触发）
    LaunchedEffect(list, s.hasMore, chatKey) {
        snapshotFlow { list.firstVisibleItemIndex <= 1 && list.isScrollInProgress }
            .distinctUntilChanged().filter { it }.collect { if (s.hasMore && !s.loadingOlder) vm.loadOlder() }
    }
    // 拉到的这页不满一屏、列表滚不动：用户没法「滑到顶」，直接接着往前翻
    LaunchedEffect(chatKey, s.hasMore, s.loading, s.loadingOlder, visible.size) {
        if (!s.hasMore || s.loading || s.loadingOlder || visible.isEmpty()) return@LaunchedEffect
        snapshotFlow { list.layoutInfo.totalItemsCount > 1 && !list.canScrollBackward && !list.canScrollForward }.filter { it }.first()
        vm.loadOlder()
    }

    // 心情失败、跳转失败等一次性提示
    val snack = LocalSnack.current
    LaunchedEffect(vm) { vm.toast.collect { snack.show(it) } }
    // 消息列表在屏幕上的可见矩形：长按浮层用它求气泡的可见部分（RU-A1）
    val viewport = remember { ChatViewport() }

    // 点引用条跳回：滚到那条消息、居中（Muse B13 block:center），闪 2 秒（RU-Q4）
    LaunchedEffect(s.flashId) {
        val id = s.flashId ?: return@LaunchedEffect
        val i = rows.indexOfFirst { (it as? ChatMsg)?.id == id }
        if (i < 0) return@LaunchedEffect
        stick = false
        list.scrollToItem(1 + i)
        val info = list.layoutInfo
        val item = info.visibleItemsInfo.firstOrNull { it.index == 1 + i }
        if (item != null) {
            val mid = (info.viewportStartOffset + info.viewportEndOffset) / 2
            val d = (item.offset + item.size / 2 - mid).toFloat()
            if (reduce) list.scrollBy(d) else list.animateScrollBy(d)
        }
    }

    // 定位高亮（E30）：和点引用跳回一样滚到正中、闪 2 秒（ChatMessage 里同一个效果）
    LaunchedEffect(s.highlightId) {
        val id = s.highlightId ?: return@LaunchedEffect
        val i = rows.indexOfFirst { (it as? ChatMsg)?.id == id }
        if (i >= 0) {
            stick = false
            list.scrollToItem(1 + i)
            val info = list.layoutInfo
            val item = info.visibleItemsInfo.firstOrNull { it.index == 1 + i }
            if (item != null) {
                val mid = (info.viewportStartOffset + info.viewportEndOffset) / 2
                val d = (item.offset + item.size / 2 - mid).toFloat()
                if (reduce) list.scrollBy(d) else list.animateScrollBy(d)
            }
        }
        kotlinx.coroutines.delay(2000); vm.clearHighlight()
    }
    // 播报（E32）：一条助手消息写完后完整读一次（流式期间不读碎片；历史加载出来的不读）
    val view = androidx.compose.ui.platform.LocalView.current
    val streamed = remember(chatKey) { HashSet<String>() }
    val name = assistantName()
    LaunchedEffect(s.messages) {
        for (m in s.messages) {
            if (m.role != "assistant") continue
            if (m.streaming) streamed += m.id
            else if (streamed.remove(m.id) && m.body.isNotBlank()) view.announceForAccessibility(tr(R.string.muse_prefix, name) + Md.plain(m.body))
        }
    }

    // 审批通知落点：滚到那张审批卡（审批卡插在发起它的消息后面）
    LaunchedEffect(s.focusApprovalId, rows.size) {
        val id = s.focusApprovalId ?: return@LaunchedEffect
        val i = rows.indexOfFirst { (it as? Approval)?.id == id }
        if (i >= 0) {
            stick = false; val at = 1 + i; if (reduce) list.scrollToItem(at) else list.animateScrollToItem(at, -120)
            kotlinx.coroutines.delay(2000); vm.clearApprovalFocus(id) // 和消息落点一样闪 2 秒（PU-35）
        }
    }

    BoxWithConstraints(Modifier.fillMaxSize().imePadding().background(Muse.bg), contentAlignment = Alignment.TopCenter) {
        // 实际剩余高度已扣掉系统栏、顶栏和键盘。横屏收起键盘后，能留出聊天区就保留右侧灵感入口。
        val compact = maxHeight < 280.dp
        val imeVisible = WindowInsets.isImeVisible
        val shortHeight = 156.dp
        val shortIme = maxHeight < shortHeight && imeVisible
        val wide = maxWidth >= 440.dp
        val inlineQuote = compact && wide
        val inspirationOn = s.isMain && INSPIRATION_FAB && mods0.inspirationOn
        val fabOn = inspirationOn && (!compact || (wide && !imeVisible && maxHeight >= shortHeight + 48.dp))
        val jumpVisible = !stick && total > 1
        fun jumpToLatest() {
            scope.launch {
                val lastIndex = list.layoutInfo.totalItemsCount - 1
                if (lastIndex < 0) return@launch
                if (!reduce) list.animateScrollToItem(lastIndex, Int.MAX_VALUE / 2)
                // 动画途中仍在历史区，滚动观察器会判离底。结束后再接管，手动打断则留在原处。
                stick = true
            }
        }
        val selectedInspiration = if (inspirationOn) vm.inspirations.collectAsStateWithLifecycle().value[""]?.second else null
        val openInspiration = LocalOpenInspiration.current
        val mainChat = s.isMain && !s.isGroup
        if (mainChat || (compact && jumpVisible)) PageMenu(buildList {
            if (compact && jumpVisible) add(PageMenuItem.Action(tr(if (unread > 0) R.string.jump_latest_new else R.string.jump_latest)) { jumpToLatest() })
            if (mainChat && commOn) add(PageMenuItem.Action(tr(R.string.comm_linked)) { infoOpen = !infoOpen })
            if (inspirationOn && !fabOn) {
                add(PageMenuItem.Action(if (selectedInspiration == null) tr(R.string.insp_fab) else tr(R.string.insp_fab_selected_fmt, selectedInspiration)) { openInspiration(null) })
                if (selectedInspiration != null) add(PageMenuItem.Action(tr(R.string.insp_fab_clear)) { vm.clearInspiration() })
            }
            if (mainChat && s.loaded && s.clearSupported) add(PageMenuItem.Action(tr(R.string.clr_menu)) { clearAsk = true })
        })
        Column(Modifier.widthIn(max = 680.dp + ChatGutter * 2).fillMaxSize()) {
        if (s.isGroup) GroupTitleRow(group?.displayName ?: s.title, group?.avatar ?: "", vm::openMain, { s.groupId?.let(onGroupInfo) }, group?.members?.size ?: 0, group?.members.orEmpty())
        else if (!s.isMain) SideTitleRow(if (s.sessionId == null) tr(R.string.new_side) else s.title, vm::openMain, info = if (s.sessionId != null) ({ infoOpen = !infoOpen }) else null)
        if (usageShown) UsageNotice({ bvm?.dismissUsageNotice(); usageShown = false }, Modifier.padding(horizontal = 16.dp, vertical = 4.dp))
        if (infoOpen && commOn) {
            val linked: @Composable () -> Unit = { LinkedSessionsPanel(vm.coreClient, s.sessionId ?: "main") { infoOpen = false; vm.openCommSession(it) } }
            // 打开弹窗时键盘会收起，保持本次展示方式，避免又切回内嵌面板。
            val asDialog = remember { compact || mainChat }
            if (asDialog) androidx.compose.ui.window.Dialog(onDismissRequest = { infoOpen = false }) {
                Column(Modifier.verticalScroll(rememberScrollState())) { linked() }
            } else linked()
        }
        // 分叉旁聊：最后一条复制来的消息后面画分隔行（sidechat S-13）
        val lastForked = if (s.forkedFrom != null) visible.lastOrNull { it.forked }?.id else null
        // 清空对话：最上面是清空前没办完的事时先写一行标题；清空前的和之后的之间画分隔行
        val firstKept = visible.firstOrNull { it.kept }?.id
        val lastCleared = if (s.clearedAt != null) ChatClear.lastCleared(visible) else null
        // 顶部「已清空 · 撤销」：撤销时间内一直在（刷新、换设备也在），过了时间或清空后发了消息就不画；到点自己收起
        var undoGone by remember { mutableStateOf<String?>(null) }
        val undoId = (if (s.isMain) ChatClear.undoRow(s.clearId, s.undoUntil, s.wide, s.messages) else null)?.takeIf { it != undoGone }
        LaunchedEffect(undoId, s.undoUntil) {
            if (undoId != null) { kotlinx.coroutines.delay((s.undoUntil - System.currentTimeMillis()).coerceAtLeast(0L) + 50L); undoGone = undoId }
        }
        // 运行中浏览器任务横幅（browser-ui BU-21）：主聊天在 Core 侧 id 是 main。
        // 占自己的一行、把消息列表往下推，不浮在列表上压住最上面的消息（bugs-0.3.9.1 V1）
        BrowserBanner({ id -> if (s.isMain) id == "main" || id == s.sessionId else id == s.sessionId })
        Box(Modifier.weight(1f).fillMaxWidth()) {
            // 整页历史加载失败（还没有任何消息）：居中 PageState，不再是列表顶部一行链接
            if (ChatLogic.showLoadFailed(s.isMain, s.sessionId, s.loadFailed, visible.isEmpty())) LoadFailedPage(s.loadFailCode, vm::retryLoad)
            else androidx.compose.runtime.CompositionLocalProvider(LocalChatViewport provides viewport) {
            LazyColumn(Modifier.fillMaxSize().chatEdges(list.canScrollBackward, list.canScrollForward)
                .onGloballyPositioned { c -> viewport.rect = androidx.compose.ui.geometry.Rect(c.positionOnScreen(), c.size.toSize()) }, state = list,
                contentPadding = PaddingValues(horizontal = ChatGutter, vertical = 8.dp), overscrollEffect = overscroll) {
                item(key = "top") { ListTop(s, visible.isEmpty()) }
                if (undoId != null) item(key = "clear_undo") { ClearUndoRow { vm.undoClear(undoId) } }
                // 没有可用模型时不画起始建议：那些建议点一下就发一条消息，闸门在发送栏上，这条路等于绕过闸门（P2-8）
                if (!gated && s.queue.isEmpty() && FirstScreenLogic.show(s.isMain, s.isGroup, s.loaded, s.loadFailed, visible.size)) item(key = "first_screen") { FirstScreenBlock(vm::runStarter) }
                items(rows.size, key = { when (val r = rows[it]) { is ChatMsg -> r.id; is Approval -> "apr_" + r.id; else -> "row$it" } }) { k ->
                    val r = rows[k]
                    if (r is Approval && r.card.kind == "module") { ApprovalFrame(r, vm) { ModuleAskCardView(r, vm) }; return@items } // 助理替你开关功能的确认卡（T-325）
                    if (r is Approval && r.card.kind == "workflow") { ApprovalFrame(r, vm) { WorkflowApprovalView(r, vm) }; return@items } // 工作流审批卡（模块关着不显示）
                    if (r is Approval) {
                        if (pendingSends.size >= 2 && r.id == pendingSends.first().id) ApprovalBatchRow(pendingSends, vm)
                        if (s.focusApprovalId == r.id) Box(Modifier.clip(androidx.compose.foundation.shape.RoundedCornerShape(20.dp)).background(Muse.accentSoft).padding(4.dp)) {
                            ApprovalAnyCard(r, vm, assistantName(), deletable = true)
                        } else ApprovalAnyCard(r, vm, assistantName(), deletable = true)
                        return@items
                    }
                    val m = r as ChatMsg
                    val i = vIndex[m.id] ?: 0
                    val lo = layout.getOrNull(i)
                    // 作者行：群里助手消息，换了 Bot 或断开分组时在上方标头像 + 名字
                    if (s.isGroup && m.role == "assistant" && lo?.joinPrev != true)
                        AuthorRow(group?.members?.firstOrNull { it.botId == m.botId }, bs?.bot(m.botId), m.botId)
                    if (m.comm != null) { // 跨会话消息（session_comm）：来源条气泡；连续多条只画组头，展开后逐条
                        val run = commRuns[m.id]
                        if (run != null && run.first == m.id) CommGroupHeader(run.second, commOpen[m.id] == true) { commOpen[m.id] = commOpen[m.id] != true }
                        if (run == null || commOpen[run.first] == true) CommMessage(m, commOn, inGroup = run != null, onOpen = vm::openCommSession)
                        return@items
                    }
                    if (m.id == firstKept) SepRow(tr(R.string.clr_kept_header))
                    MessageItem(
                        PhoneCards.strip(m, phoneRuns), prevSame = lo?.joinPrev == true, nextSame = lo?.joinNext == true,
                        highlighted = s.highlightId == m.id, flashing = s.flashId == m.id, vm = vm,
                        prev = visible.getOrNull(i - 1),
                        onOpenArtifact = onOpenArtifact, onOpenSession = onOpenSession, onOpenTask = onOpenTask,
                        timeLabel = if (lo?.timeBreak == true) ChatLogic.timeLabel(m.createdAt, en).ifBlank { null } else null,
                        trace = traces[m.id], traceLive = s.busy != "idle" && s.messages.indexOf(m) > turnFrom,
                        status = if (m.id == statusHost) liveText else null,
                        phones = PhoneCards.toolsOf(m, phoneRuns),
                        collapseOptions = shortIme && k == rows.lastIndex,
                    )
                    if (m.id == lastForked) s.forkedFrom?.let { f -> ForkDivider(f) }
                    if (m.id == lastCleared) SepRow(tr(R.string.clr_divider))
                }
                if (note != null) item(key = "note") { StatusNoteRow(note, vm) }
                if (thinking) item(key = "thinking") { if (s.compacting) ToolActivity(tr(R.string.act_compacting)) else TraceStatusLine(liveText, Modifier.padding(start = 6.dp, top = 12.dp, bottom = 2.dp)) }
                if (groupTyping) item(key = "group_typing") { GroupTyping(typingMembers) }
            }
            }
        }
        // 操作行与消息视口分开，历史中间和末条消息都不需要为浮层留白。
        if (fabOn || (!compact && jumpVisible)) {
            Row(Modifier.fillMaxWidth().padding(horizontal = ChatGutter - 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = if (fabOn) androidx.compose.foundation.layout.Arrangement.End else androidx.compose.foundation.layout.Arrangement.Center) {
                JumpToLatest(show = !compact && jumpVisible, unread = unread, modifier = Modifier, onClick = ::jumpToLatest)
                if (fabOn) InspirationFab(selectedInspiration, onOpen = { openInspiration(null) }, onClear = vm::clearInspiration,
                    modifier = Modifier.weight(1f, fill = false))
            }
        }
        s.error?.let { err ->
            Text(
                err, color = Muse.destructive, style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.fillMaxWidth().clickable(onClickLabel = tr(R.string.dismiss_notice)) { vm.clearError() }
                    .semantics { liveRegion = LiveRegionMode.Polite }.padding(horizontal = 20.dp, vertical = 4.dp),
            )
        }
        if (s.stopFailed) Text(
            tr(R.string.stop_failed), style = MuseType.caption, color = Muse.textSecondary,
            modifier = Modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite }.padding(horizontal = 20.dp, vertical = 4.dp),
        )
        // 已归档的旁聊（sessions-rpc）：说明发消息会恢复，也可直接恢复（同 web）
        if (!s.isMain && s.sessionId != null && s.archived && s.isGroup) Text(
            tr(R.string.gr_archived_here), style = MuseType.caption, color = Muse.textSecondary,
            modifier = Modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite }.padding(horizontal = 20.dp, vertical = 4.dp),
        )
        else if (!s.isMain && s.sessionId != null && s.archived) Row(
            Modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite }.padding(start = 20.dp, end = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(tr(R.string.sr_archived_here), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.weight(1f))
            androidx.compose.material3.TextButton(vm::restoreCurrent) { Text(tr(R.string.sr_restore), style = MuseType.caption, color = Muse.accent) }
        }
        if (s.isMain) ClipShareBanner() // 剪贴板里有共享算力链接（ui/ShareScreens.kt）
        if (!s.isGroup) s.brief?.let { b -> BriefBar(b, s.briefSending, onRevise = vm::reviseBrief) }
        // 没有可用模型时不给「交给别的设备跑」的入口：它同样能把一轮请求发出去（P2-8）
        if (!gated && !s.isGroup && (s.isMain || s.sessionId != null)) DelegatedBar(vm.coreClient, if (s.isMain) null else s.sessionId, vm::jumpTo)
        // 排队列表（T-019）：编辑一条 = 它的字和附件带回输入框（独立草稿键，原来没发的草稿留着），改完回原位
        val editKey = "$chatKey#edit"
        val editing = s.editing
        fun clearEditDraft() { Drafts.put(editKey, ""); dev.yoli.pam.net.Uploads.discard(editKey) }
        // 排队列表留着（能删、能改、能排序），但闸门关着时「现在就发」不发：那是绕过发送栏的第三条路（P2-8）
        if (!s.isGroup && (s.isMain || s.sessionId != null)) QueueTray(s.queue, editing?.id, QueueActs(
            sendNow = { id -> if (!gated) vm.queueSendNow(id) }, steerNow = vm::queueSteerNow,
            edit = { q -> if (!s.editSaving) { Drafts.put(editKey, q.text); dev.yoli.pam.net.Uploads.restore(editKey, q.attachments); vm.queueEdit(q) } },
            remove = vm::queueDelete, reorder = vm::queueReorder,
            toSide = { id -> vm.queueToSide(id) { snack.show(tr(R.string.q_moved_side)) } },
            retry = vm::queueRetry,
        ))
        // 这台 Familiar 还没有可用的模型：用一张卡替换发送栏，不放人进空聊天发消息撞报错（P1-10）。
        // gated 在列表之前就算好了（P2-8）：同一个值同时管起始建议、排队「现在就发」、DelegatedBar 和这里。
        // 首跑引导正盖在上面时这张卡不画（优先级在 ModelGate.cardVisible）：引导走完 / 跳过后它立刻回来，
        // 那正是「先走引导，再看模型门」的顺序 —— gated 本身没变，发送照样拦着。
        if (gated) {
            if (ModelGate.cardVisible(gated = gated, touring = touring)) ModelGateCard()
        } else Composer(
            draftKey = if (editing != null) editKey else chatKey, compact = compact,
            inlineQuote = inlineQuote, showExecutionMode = !s.isGroup,
            turnActive = s.turnActive, isMain = s.isMain, quote = if (editing != null) null else s.quote, noSlash = editing != null || (!s.isMain && s.sessionId == null),
            onClearQuote = { vm.setQuote(null) }, onSend = { t, a -> vm.send(t, a) },
            onSaveEdit = if (editing != null) ({ t, a -> vm.queueSave(t, a, ::clearEditDraft) }) else null,
            editSaving = s.editSaving, editUnavailable = s.editUnavailable,
            onSendMode = if (editing != null) null else { t, a, m -> vm.send(t, a, m) }, onStop = vm::stop,
            onCancelEdit = if (editing != null) ({ if (!s.editSaving) { clearEditDraft(); vm.queueCancelEdit() } }) else null, queued = s.queue.isNotEmpty(),
            onTyping = vm::typing,
            onTypingStop = vm::typingStop,
            prefill = if (editing != null) null else s.prefill, onPrefillTaken = vm::prefillTaken,
            autoFocus = !s.isMain && s.sessionId == null, // 新旁聊草稿页：输入框自动聚焦并弹键盘（sidechat S-02）
            // 群聊：占位「发给群」，不带附件和斜杠命令，@ 弹成员菜单
            placeholder = if (s.isGroup) tr(R.string.gr_placeholder) else null, showAttach = !s.isGroup,
            mentions = group?.members.orEmpty(), hiddenCmds = if (s.isGroup) ChatLogic.SLASH.map { it.first }.toSet() else emptySet(),
        )
        }
    }
}

/** 顶部（chat-messages E28 E29）：首次加载左右交替的气泡骨架（不带文字）/ 翻页中只有小转圈；整页加载失败在外层换成居中 PageState。
 *  空态（不带命令提示）归 A:onboarding-empty / sidechat；到顶自动翻页，没有按钮和“已经是最早”。 */
@Composable
private fun ListTop(s: ChatState, empty: Boolean) {
    when {
        empty && s.loading -> BubbleSkeleton()
        // 空态不放文字（onboarding-empty E1，顶栏已有头像胶囊；与 web 一致）；旁聊（含草稿页）同主聊天（sidechat S-09）
        s.loadingOlder -> Box(Modifier.fillMaxWidth().padding(10.dp), contentAlignment = Alignment.Center) {
            CircularProgressIndicator(Modifier.size(20.dp).semantics { contentDescription = tr(R.string.loading_older) }, strokeWidth = 2.dp, color = Muse.textTertiary)
        }
        else -> Box(Modifier.size(1.dp))
    }
}

@Composable
private fun BubbleSkeleton() {
    Column(Modifier.fillMaxWidth().semantics { contentDescription = tr(R.string.loading_chat) }) {
        listOf(0.6f, 0.4f, 0.75f, 0.3f).forEachIndexed { i, w ->
            Box(Modifier.fillMaxWidth().padding(top = 16.dp), contentAlignment = if (i % 2 == 1) Alignment.CenterEnd else Alignment.CenterStart) {
                Box(Modifier.fillMaxWidth(w).height(40.dp).clip(androidx.compose.foundation.shape.RoundedCornerShape(16.dp)).background(Muse.fill))
            }
        }
    }
}

@Composable
private fun JumpToLatest(show: Boolean, unread: Int, modifier: Modifier, onClick: () -> Unit) {
    AnimatedVisibility(show, modifier, enter = fadeIn(motion(120)), exit = fadeOut(motion(120))) {
        Box {
            Box(
                Modifier.size(44.dp).shadow(4.dp, CircleShape).clip(CircleShape).background(Muse.elevated)
                    .clickable(onClickLabel = tr(R.string.jump_latest)) { onClick() }
                    .semantics { contentDescription = if (unread > 0) tr(R.string.jump_latest_new) else tr(R.string.jump_latest) },
                contentAlignment = Alignment.Center,
            ) { Icon(FamiliarIcons.down, null, tint = Muse.text, modifier = Modifier.size(18.dp)) }
            // 有新消息只亮一个小点，不写条数（三端一致，docs/design/push.md）
            if (unread > 0) Box(Modifier.align(Alignment.TopEnd).size(8.dp).clip(CircleShape).background(Muse.accent))
        }
    }
}

/** 三点气泡（Muse）：只有三个错峰呼吸点，没有文字；读屏使用助手当前名字；减弱动效时静态显示。 */
@Composable
internal fun TypingDots(dot: androidx.compose.ui.unit.Dp = 6.dp) {
    val reduce = LocalReduceMotion.current
    val tr = androidx.compose.animation.core.rememberInfiniteTransition(label = "dots")
    Row(verticalAlignment = Alignment.CenterVertically) {
        repeat(3) { i ->
            val a = if (reduce) 0.6f else tr.animateFloat(0.25f, 0.25f, androidx.compose.animation.core.infiniteRepeatable(
                androidx.compose.animation.core.keyframes { durationMillis = 1200; 0.25f at 0; 1f at 480; 0.25f at 960 },
                initialStartOffset = androidx.compose.animation.core.StartOffset(i * 200)), label = "d$i").value
            Box(Modifier.padding(end = if (i < 2) 3.dp else 0.dp).size(dot).graphicsLayerAlpha(a).clip(CircleShape).background(Muse.textSecondary))
        }
    }
}

/** 本次会话内的说明行：一轮没写出文字就停下「已停止」；步数上限「这件事步骤太多，先做到这里 · 继续」。居左、caption。 */
@Composable
private fun StatusNoteRow(n: StatusNote, vm: ChatViewModel) {
    Row(Modifier.padding(start = 6.dp, top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        // 颜色与 web .status-note 一致：说明文字 textSecondary，可点的部分 link
        if (n.kind == "stopped") Text(tr(R.string.stopped), style = MuseType.caption, color = Muse.textSecondary)
        else if (n.kind == "failed" && n.reason != null) Column {
            Text(n.reason, style = MuseType.caption, color = Muse.textSecondary)
            if (n.paidAsk != null) PaidAskRow(n.paidAsk, vm) { vm.retryLast() }
            else Text(tr(R.string.retry), style = MuseType.caption.copy(color = Muse.link),
                modifier = Modifier.clickable(onClickLabel = tr(R.string.retry)) { vm.retryLast() }.padding(vertical = 4.dp))
            FailDetail(n.detail)
        }
        else if (n.kind == "failed") Text(tr(R.string.reply_unfinished_retry), style = MuseType.caption.copy(color = Muse.link),
            modifier = Modifier.clickable(onClickLabel = tr(R.string.retry)) { vm.retryLast() }.padding(vertical = 4.dp))
        else {
            Text(tr(R.string.max_steps_note) + " · ", style = MuseType.caption, color = Muse.textSecondary)
            Text(tr(R.string.continue_word), style = MuseType.caption, color = Muse.link,
                modifier = Modifier.clickable(onClickLabel = tr(R.string.continue_word)) { vm.continueTurn() }.padding(vertical = 4.dp))
        }
    }
}

/** 旁聊页标题行（sidechat S-05）：顶栏下面，居左，‹ 回主要聊天 + 标题单行省略；和消息同一个左边缘 */
@Composable
private fun SideTitleRow(title: String, onBack: () -> Unit, info: (() -> Unit)? = null) {
    Row(Modifier.fillMaxWidth().padding(start = 4.dp, end = 14.dp, top = 2.dp, bottom = 2.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.sc_back_main), onClick = onBack), contentAlignment = Alignment.Center) {
            Icon(FamiliarIcons.back, tr(R.string.sc_back_main), tint = Muse.text)
        }
        Text(title, style = MuseType.cardTitle, color = Muse.text, maxLines = 1, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f).semantics { heading() })
        if (info != null) CommInfoButton(info) // 会话信息「关联会话」（session_comm，模块关着不出现）
    }
}

/** 分叉分隔行：「从「…」分出」/「从主要聊天分出」，样式同时间分隔行 */
@Composable
private fun ForkDivider(f: ForkedFrom) =
    SepRow(if (f.main) tr(R.string.sc_forked_main) else tr(R.string.sc_forked_fmt, f.title.ifBlank { tr(R.string.sr_untitled) }))

/** 分隔行（分叉、清空对话），样式同时间分隔行 */
@Composable
private fun SepRow(text: String) {
    Text(
        text, style = MuseType.caption, color = Muse.textTertiary,
        modifier = Modifier.fillMaxWidth().padding(vertical = 12.dp), textAlign = androidx.compose.ui.text.style.TextAlign.Start, // 说明文字居左（F23），与 web .ts-row 同
    )
}

/** 清空后顶部的一行「已清空 · 撤销」，样式同时间分隔行，不抢眼 */
@Composable
private fun ClearUndoRow(onUndo: () -> Unit) {
    Row(Modifier.fillMaxWidth().padding(vertical = 8.dp), horizontalArrangement = androidx.compose.foundation.layout.Arrangement.Center, verticalAlignment = Alignment.CenterVertically) {
        Text(tr(R.string.clr_cleared) + " · ", style = MuseType.caption, color = Muse.textTertiary)
        Text(tr(R.string.undo), style = MuseType.caption, color = Muse.textSecondary,
            modifier = Modifier.clip(androidx.compose.foundation.shape.RoundedCornerShape(4.dp)).clickable(onClick = onUndo).padding(horizontal = 4.dp, vertical = 6.dp))
    }
}

/** 清空对话的确认框（docs/design/chat-clear.md）：固定三句 + chat.clear.preview 给的几句；清空后 Snackbar 撤销（同归档） */
@Composable
private fun ClearChatDialog(vm: ChatViewModel, onClose: () -> Unit) {
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var preview by remember { mutableStateOf<Triple<Boolean, Int, Int>?>(null) }
    var working by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { preview = vm.clearPreview() }
    val lines = buildList {
        add(tr(R.string.clr_line_ui)); add(tr(R.string.clr_line_memory_fmt, assistantName())); add(tr(R.string.clr_line_search))
        preview?.let { (busy, queued, _) ->
            if (busy) add(tr(R.string.clr_line_busy))
            if (queued > 0) add(tr(R.string.clr_line_queued_fmt, queued))
        }
    }
    androidx.compose.material3.AlertDialog(
        onDismissRequest = { if (!working) onClose() },
        title = { Text(tr(R.string.clr_title)) },
        text = { Column(verticalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(6.dp)) { lines.forEach { Text("• $it", style = MuseType.body) } } },
        confirmButton = {
            androidx.compose.material3.TextButton({
                working = true
                scope.launch {
                    val id = vm.clearChat()
                    working = false; onClose()
                    if (id != null) snack.show(tr(R.string.clr_done), action = tr(R.string.undo), onAction = { vm.undoClear(id) })
                }
            }, enabled = !working) { Text(tr(if (working) R.string.clr_working else R.string.clr_confirm), color = Muse.destructive) }
        },
        dismissButton = { androidx.compose.material3.TextButton(onClose, enabled = !working) { Text(tr(R.string.cancel)) } },
        containerColor = Muse.surface,
    )
}

private fun Modifier.graphicsLayerAlpha(a: Float) = this.then(Modifier.graphicsLayer { alpha = a })


/** 照常转发滚动和回弹绘制，只是 isInProgress 恒为 false：可滚动容器据它决定按下时要不要先「停住」而吞掉这次点击 */
internal class TapThroughOverscroll(private val inner: androidx.compose.foundation.OverscrollEffect) : androidx.compose.foundation.OverscrollEffect {
    override fun applyToScroll(
        delta: androidx.compose.ui.geometry.Offset,
        source: androidx.compose.ui.input.nestedscroll.NestedScrollSource,
        performScroll: (androidx.compose.ui.geometry.Offset) -> androidx.compose.ui.geometry.Offset,
    ) = inner.applyToScroll(delta, source, performScroll)
    override suspend fun applyToFling(velocity: androidx.compose.ui.unit.Velocity, performFling: suspend (androidx.compose.ui.unit.Velocity) -> androidx.compose.ui.unit.Velocity) =
        inner.applyToFling(velocity, performFling)
    override val isInProgress: Boolean get() = false
    override val node: androidx.compose.ui.node.DelegatableNode get() = inner.node
}

/** 聊天页整页「没加载出来」：说清原因（正在换线路重连 / 当前网络连不上你的 Familiar / 线上服务暂时没响应），给「重试」和「查看网络路径」 */
@Composable
private fun LoadFailedPage(code: String?, retry: () -> Unit) {
    val g = LocalGraph.current
    val conn by g.client.state.collectAsStateWithLifecycle()
    val issue by g.connIssue.collectAsStateWithLifecycle()
    var path by remember { mutableStateOf(false) }
    val reason = ChatLogic.loadFailReason(code, conn, issue is dev.yoli.pam.net.ConnIssue.Unreachable)
    PageState(
        PageKind.LoadFailed,
        body = when (reason) {
            ChatLogic.LoadFailReason.Switching -> tr(R.string.cl_fail_switching)
            ChatLogic.LoadFailReason.NoNetwork -> tr(R.string.cl_fail_no_network)
            ChatLogic.LoadFailReason.ServiceSlow -> tr(R.string.cl_fail_slow)
            ChatLogic.LoadFailReason.Generic -> null // PageState 的通用一句
        },
        // 重试：没连着先让连接立刻重来（用户亲手点，降档的入口也重新试）；连着就探一下链路再拉
        onAction = {
            if (conn is dev.yoli.pam.net.ConnState.Connected) g.client.probeNow() else g.client.reconnectNow(user = true)
            retry()
        },
        extra = {
            androidx.compose.foundation.layout.Spacer(Modifier.height(12.dp))
            Pill(tr(R.string.cl_view_path), { path = true }, kind = PillKind.Ghost, compact = true)
        },
    )
    if (path) NetworkPathDialog { path = false }
}

/** 零模型硬闸门（P1-10，纯逻辑，单测见 ModelGateTest）：只有这几种同时成立才拦下发消息——
 *  主聊天（不是旁聊 / 群聊）、连着 Core、模型来源模块开着、且 models.list 明确说 usable == false。
 *  断线不在这里拦（连接遮罩负责）；状态还没读回来（null）也不拦，免得先闪一张错误的卡再自己消失。 */
internal object ModelGate {
    fun block(isMain: Boolean, isGroup: Boolean, connected: Boolean, modulesOn: Boolean, usable: Boolean?): Boolean =
        isMain && !isGroup && connected && modulesOn && usable == false

    /**
     * 这张卡这一刻画不画 —— 「首跑引导 vs 模型门」的优先级判据（纯逻辑，单测见 ModelGateTest）。
     *
     * 为什么只让卡片让位、不让门让位：[block] 管的是**发不发得出去**（P1-10 的硬闸门），引导进行中一条都不许松；
     * 这里管的是**谁先上屏**。首跑引导整屏盖在上面（ui/FirstRunGuide.kt 的 TourFrame 是 fillMaxSize + 不透明底色），
     * 底下这张卡本来也看不见；不画它是为了它别在无障碍树 / 将来布局调整里跟引导抢同一屏。
     * 引导走完 / 跳过后 TourActive 归 false，卡片照旧出现：模型门没被藏掉，只是排在引导之后（与 Web 同一口径）。
     */
    fun cardVisible(gated: Boolean, touring: Boolean): Boolean = gated && !touring
}

/** 闸门卡（替换 Composer 的位置）：说清为什么发不出去、三条出路都在「设置 › 模型」里 */
@Composable
private fun ModelGateCard() {
    val nav = LocalOpenNav.current
    Column(
        Modifier.fillMaxWidth().padding(horizontal = ChatGutter, vertical = 12.dp)
            .clip(androidx.compose.foundation.shape.RoundedCornerShape(16.dp))
            .background(Muse.accentSoft).padding(horizontal = 14.dp, vertical = 12.dp),
        verticalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(8.dp),
    ) {
        Text(tr(R.string.chat_gate_title), style = MuseType.cardTitle)
        Text(tr(R.string.chat_gate_body), style = MuseType.caption.copy(color = Muse.textSecondary))
        Pill(tr(R.string.chat_gate_cta), { nav("settings", "model", null) }, compact = true, kind = PillKind.Primary)
    }
}

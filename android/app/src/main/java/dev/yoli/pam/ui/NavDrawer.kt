// 抽屉主栏长按排序，旁聊按 Core 顺序懒加载，设置、搜索和新建始终留在底部。
// 由 MainScaffold 挂载，菜单操作复用 SessionActions。
// 短屏和键盘展开时主栏随列表滚动，给会话留出空间。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.zIndex
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonPrimitive

/** 主栏（底栏 / 抽屉选项卡）：放哪几个、什么顺序，存在 Core（nav.bar.get / nav.bar.set，proto/CONTRACT.md「主栏」），所有设备一致；
 *  一台改了 Core 发 nav.bar.updated（CoreClient 收到调 applyRemote），这台跟着变。本机 SharedPreferences nav/nav_bar 只存 Core 给过的结果当缓存
 *  （"@core,chat,feed,…"），没连上用缓存；老 Core 没有 nav.bar 用默认三项（D7：主栏锁死聊天 / 动态 / 目标，产物移进设置）。以前本机存的 nav/tab_order 不再当来源。同 web lib/tabOrder.ts：
 *  「开启功能」和「放到主栏」分开，开着的才出现；最多 MAX 个（含聊天），聊天固定。抽屉和底栏只画主栏；不在主栏的功能从设置首页那一行（或它自己的入口，如灵感的悬浮按钮）进。
 *  存的是页面 id（Tab.id），可以含关着的功能（关掉不丢位置）和这一版不认识的 id（新版加的页面，原样回存）。 */
object TabOrder {
    const val MAX = 5
    private const val MARK = "@core"
    private const val KEY = "nav_bar"
    /** 默认主栏就这三项（D7 锁死：聊 / 动态 / 目标）。「产物」不再占主栏一个位置——它是 SettingsRows 里 main 组的 own_page 行，
     *  没放进主栏时从设置根页「产物」那一行直达；旧 Core 里已经存了四个的，仍按 Core 的名册画（主栏是所有设备共用的设置）。 */
    val DEFAULT_PINNED = listOf(Tab.Chat, Tab.Feed, Tab.Goals)
    private val DEFAULT_IDS = DEFAULT_PINNED.map { it.id }
    private var prefs: android.content.SharedPreferences? = null
    private var remote: (suspend (String, kotlinx.serialization.json.JsonObject) -> kotlinx.serialization.json.JsonObject)? = null
    private var scope: kotlinx.coroutines.CoroutineScope? = null
    @Volatile private var supported = true
    private val _state = kotlinx.coroutines.flow.MutableStateFlow<List<String>?>(null)
    /** 主栏 id 列表；null = 没有 Core 给过的结果（用默认） */
    val state: kotlinx.coroutines.flow.StateFlow<List<String>?> = _state

    /** Graph 启动时调：读本机缓存，记下发请求的方法（CoreClient.request）和协程作用域 */
    fun attach(c: Context, scope: kotlinx.coroutines.CoroutineScope, send: suspend (String, kotlinx.serialization.json.JsonObject) -> kotlinx.serialization.json.JsonObject) {
        prefs = c.getSharedPreferences("nav", Context.MODE_PRIVATE).also { _state.value = fromCache(it.getString(KEY, null)) }
        this.scope = scope; remote = send
    }
    /** 缓存只认带 @core 标记的；旧版 "Chat,Feed,…"、"@pin,…" 都当没有 */
    fun fromCache(raw: String?): List<String>? = raw?.split(',')?.takeIf { it.firstOrNull() == MARK }?.drop(1)?.let(::norm)
    /** 去空、去重、聊天不在就补到最前 */
    fun norm(ids: List<String>): List<String> = ids.filter { it.isNotBlank() }.distinct().let { if (Tab.Chat.id in it) it else listOf(Tab.Chat.id) + it }
    private fun setLocal(ids: List<String>?) {
        val v = ids?.let(::norm)
        prefs?.edit()?.apply { if (v == null) remove(KEY) else putString(KEY, (listOf(MARK) + v).joinToString(",")) }?.apply()
        _state.value = v
    }
    /** Core 来的设置（nav.bar.get / set 的返回、nav.bar.updated 的 payload）；custom=false = 默认，清缓存 */
    fun applyRemote(o: kotlinx.serialization.json.JsonObject) {
        val arr = o["pinned"] as? kotlinx.serialization.json.JsonArray ?: return
        val custom = (o["custom"] as? kotlinx.serialization.json.JsonPrimitive)?.content
        setLocal(if (custom == "false") null else arr.mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.content })
    }
    /** 连上后拉一次（App.kt onConnected）；老 Core（unknown_method）用默认，断线、超时留缓存 */
    suspend fun sync() {
        val r = remote ?: return
        runCatching { r("nav.bar.get", kotlinx.serialization.json.JsonObject(emptyMap())) }
            .onSuccess { supported = true; applyRemote(it) }
            .onFailure { if ((it as? dev.yoli.pam.net.RpcException)?.code == "unknown_method") { supported = false; setLocal(null) } }
    }
    /** 第几次发出去的：连着改几次时回包可能乱序，只认最后一次的回包（旧回包把新排序盖回去会让主栏闪回旧的） */
    private val sent = java.util.concurrent.atomic.AtomicInteger(0)
    private fun send(ids: List<String>?) {
        val r = remote ?: return
        if (!supported) return
        val mine = sent.incrementAndGet()
        scope?.launch {
            val p = kotlinx.serialization.json.JsonObject(mapOf("pinned" to (ids?.let { l -> kotlinx.serialization.json.JsonArray(l.map(::JsonPrimitive)) } ?: kotlinx.serialization.json.JsonNull)))
            runCatching { r("nav.bar.set", p) }
                .onSuccess { if (mine == sent.get()) applyRemote(it) }
                .onFailure { if (mine == sent.get()) sync() } // Core 拒了或没连上：重拉，以 Core 为准
        }
    }

    /** 主栏 id（含关着的、不认识的） */
    fun ids(saved: List<String>?): List<String> = norm(saved ?: DEFAULT_IDS)
    data class Bar(val pinned: List<String>, val bar: List<Tab>)
    /** 主栏 = 放了的、开着的、认识的，最多 MAX 个 */
    fun bar(saved: List<String>?, isOn: (Tab) -> Boolean): Bar {
        val pinned = ids(saved)
        return Bar(pinned, pinned.mapNotNull { Tab.byId(it) }.filter(isOn).take(MAX))
    }
    /** 放进 / 移出主栏；放进时主栏（开着的）已满回 null，不自动挤掉别的；聊天移不走。新放进的接在最后 */
    fun toggle(pinned: List<String>, isOn: (Tab) -> Boolean, t: Tab, on: Boolean): List<String>? = when {
        !on -> if (t == Tab.Chat) pinned else pinned - t.id
        pinned.count { it != t.id && Tab.byId(it)?.let(isOn) == true } >= MAX -> null
        else -> pinned - t.id + t.id
    }
    /** 拖动后：shown 是主栏里看得见的新顺序，看不见的（功能关着、不认识）保留在后面 */
    fun reorder(pinned: List<String>, shown: List<Tab>): List<String> = shown.map { it.id } + pinned.filter { id -> shown.none { it.id == id } }
    /** 先在本机改（界面立刻变），再交给 Core */
    fun save(pinned: List<String>) {
        if (_state.value != null && norm(pinned) == _state.value) return // 长按拖了一下没换位：不用再告诉 Core，别的设备也不会收到无谓的 nav.bar.updated
        setLocal(pinned); send(_state.value)
    }
    /** 管理页「恢复默认」：回到默认主栏（所有设备） */
    fun reset() { setLocal(null); send(null) }
    /** 测试用 */
    internal fun resetForTest(send: (suspend (String, kotlinx.serialization.json.JsonObject) -> kotlinx.serialization.json.JsonObject)?, scope: kotlinx.coroutines.CoroutineScope?) {
        prefs = null; remote = send; this.scope = scope; supported = true; _state.value = null; sent.set(0)
    }
}

@Composable
fun NavDrawer(
    open: Boolean, order: List<Tab>, tab: Tab, chat: ChatState,
    onReorder: (List<Tab>) -> Unit, onTab: (Tab) -> Unit, onOpenSession: (String) -> Unit,
    onMoreSessions: () -> Unit,
    onSettings: () -> Unit, onNewSide: () -> Unit, onSearch: (() -> Unit)? = {}, onArchive: (() -> Unit)? = null,
    actions: SessionActions? = null,
    /** 底部按钮行上方的挂件（A:shell 放 OTA「新版本已就绪」小标记） */
    footer: @Composable () -> Unit = {},
    // 多 Bot 与群聊（collab §3.7）：模块关着时 bots = null 或 flags 为关，不显示对应区
    bots: BotsState? = null, onOpenBot: (Bot) -> Unit = {}, onOpenGroup: (BotGroup) -> Unit = {}, onNewGroup: () -> Unit = {}, onNewBot: () -> Unit = {},
) {
    val sides = remember(chat.sessions) { chat.sessions.filter { !it.isPrimary && !it.archived } }

    ModalDrawerSheet(
        drawerContainerColor = Muse.surface, drawerShape = RoundedCornerShape(topEnd = 24.dp, bottomEnd = 24.dp),
        windowInsets = WindowInsets(0, 0, 0, 0),
    ) {
        Column(Modifier.fillMaxSize().statusBarsPadding().navigationBarsPadding().imePadding().padding(horizontal = 12.dp)) {
            BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
                // 每个主栏选项占 50dp。至少保留两行旁聊和分组标题，否则让主栏一起滚动。
                val fixedTabs = maxHeight >= (order.size * 50 + 220).dp
                val tabs: @Composable () -> Unit = {
                    Column {
                        Text("Familiar", style = MuseType.groupTitle, modifier = Modifier.padding(start = 12.dp, top = 16.dp, bottom = 12.dp))
                        ReorderableTabs(order, current = tab.takeIf { it != Tab.Chat || chat.isMain }, onReorder = onReorder, onTab = onTab)
                        HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp))
                    }
                }
                Column(Modifier.fillMaxSize()) {
                    if (fixedTabs) tabs()
                    LazyColumn(Modifier.weight(1f).fillMaxWidth()) {
                        if (!fixedTabs) item("tabs") { tabs() }
                        if (bots != null) item("bots") {
                            Column {
                                BotGroupSections(bots, current = chat.sessionId.takeIf { tab == Tab.Chat && !chat.isMain }, onOpenBot, onOpenGroup, onNewGroup, onNewBot)
                            }
                        }
                        item("sides") {
                            Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).padding(start = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                                Text(tr(R.string.nav_side_chats), style = MuseType.section, modifier = Modifier.weight(1f).semantics { heading() })
                                if (onArchive != null) Box(
                                    Modifier.size(48.dp).clip(CircleShape).clickable(role = Role.Button, onClick = onArchive),
                                    contentAlignment = Alignment.Center,
                                ) { Icon(FamiliarIcons.archive, tr(R.string.nav_archived), tint = Muse.textSecondary, modifier = Modifier.size(20.dp)) }
                            }
                        }
                        items(sides, key = { "side:${it.id}" }) { s ->
                            SideRow(s, s.title.ifBlank { tr(R.string.sr_untitled) }, tab == Tab.Chat && !chat.isMain && chat.sessionId == s.id, actions) { onOpenSession(s.id) }
                        }
                        if (chat.sessionsLoaded && sides.isEmpty() && chat.sessionTail == SessionTail.Done) item {
                            Text(tr(R.string.nav_no_side), style = MuseType.caption, modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp))
                        }
                        if (open && chat.sessionTail != SessionTail.Done) item("more") {
                            SessionListTail(chat.sessionTail, sides.size, onMoreSessions)
                        }
                    }
                }
            }
            HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(horizontal = 12.dp))
            footer()
            Row(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                CircleBtn(FamiliarIcons.settings, tr(R.string.settings), onSettings)
                if (onSearch != null) Row( // 搜索模块关着（docs/design/modules.md）：没有搜索胶囊
                    Modifier.weight(1f).height(48.dp).clip(RoundedCornerShape(14.dp)).background(Muse.fill).clickable(role = Role.Button, onClick = onSearch).padding(horizontal = 14.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Icon(FamiliarIcons.search, null, tint = Muse.textSecondary, modifier = Modifier.size(20.dp))
                    Text(tr(R.string.nav_search), style = MuseType.list, color = Muse.textSecondary, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(start = 10.dp))
                } else Spacer(Modifier.weight(1f))
                CircleBtn(FamiliarIcons.compose, tr(R.string.sc_new_side_a11y), onNewSide)
            }
        }
    }
}

/** 仅在列表末项进入可见范围后取下一批。请求失败时由用户重试。 */
@Composable
internal fun SessionListTail(tail: SessionTail, count: Int, onMore: () -> Unit) {
    LaunchedEffect(tail, count) { if (tail == SessionTail.More) onMore() }
    Box(Modifier.fillMaxWidth().heightIn(min = 48.dp), contentAlignment = Alignment.Center) {
        if (tail == SessionTail.Retry) Pill(tr(R.string.retry), onMore, kind = PillKind.Ghost, compact = true)
        else LoadingDots(alignment = Alignment.Center)
    }
}

/** 长按后上下拖动换位；松手保存。读屏用「上移 / 下移」自定义操作。 */
@Composable
private fun ReorderableTabs(order: List<Tab>, current: Tab?, onReorder: (List<Tab>) -> Unit, onTab: (Tab) -> Unit) {
    var list by remember { mutableStateOf(order) }
    var dragging by remember { mutableStateOf<Tab?>(null) }
    var offset by remember { mutableFloatStateOf(0f) }
    LaunchedEffect(order) { if (dragging == null) list = order }
    val rowPx = with(LocalDensity.current) { 50.dp.toPx() } // 行高 48 + 间距 2
    val haptic = LocalHapticFeedback.current
    val save by rememberUpdatedState(onReorder)
    fun move(t: Tab, by: Int) {
        val i = list.indexOf(t); val j = (i + by).coerceIn(0, list.lastIndex); if (i == j) return
        list = list.toMutableList().apply { removeAt(i); add(j, t) }
    }
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        list.forEach { t ->
            key(t) {
                val isDrag = dragging == t
                val label = if (t == Tab.Chat) tr(R.string.nav_main_chat) else t.label
                Row(
                    Modifier.fillMaxWidth().height(48.dp)
                        .zIndex(if (isDrag) 1f else 0f)
                        .graphicsLayer { if (isDrag) { translationY = offset; shadowElevation = 6.dp.toPx(); shape = RoundedCornerShape(12.dp); clip = true } }
                        .clip(RoundedCornerShape(12.dp))
                        .background(if (isDrag || current == t) Muse.accentSoft else Muse.surface)
                        .selectable(selected = current == t, role = Role.Tab) { onTab(t) }
                        .pointerInput(order, rowPx) {
                            detectDragGesturesAfterLongPress(
                                onDragStart = { haptic.performHapticFeedback(HapticFeedbackType.LongPress); dragging = t; offset = 0f },
                                onDrag = { change, d ->
                                    change.consume(); offset += d.y
                                    while (offset > rowPx / 2 && list.indexOf(t) < list.lastIndex) { move(t, 1); offset -= rowPx }
                                    while (offset < -rowPx / 2 && list.indexOf(t) > 0) { move(t, -1); offset += rowPx }
                                },
                                onDragEnd = { dragging = null; offset = 0f; if (list != order) save(list) },
                                onDragCancel = { dragging = null; offset = 0f; list = order },
                            )
                        }
                        .semantics {
                            customActions = listOf(
                                CustomAccessibilityAction(tr(R.string.nav_move_up)) { move(t, -1); save(list); true },
                                CustomAccessibilityAction(tr(R.string.nav_move_down)) { move(t, 1); save(list); true },
                            )
                        }
                        .padding(horizontal = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Box(Modifier.size(28.dp), contentAlignment = Alignment.Center) {
                        Icon(t.icon, null, tint = if (current == t) Muse.accent else Muse.textSecondary, modifier = Modifier.size(20.dp))
                    }
                    Spacer(Modifier.size(8.dp))
                    Text(label, style = MuseType.list, color = if (current == t) Muse.accent else Muse.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
}

/** 旁聊行：点开；长按（触感反馈）弹出管理菜单；置顶行标题右侧图钉，未读点在最右。 */
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
private fun SideRow(s: SessionInfo, title: String, selected: Boolean, actions: SessionActions?, onClick: () -> Unit) {
    var menu by remember { mutableStateOf(false) }
    val haptic = LocalHapticFeedback.current
    Box {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 48.dp).clip(RoundedCornerShape(12.dp))
                .background(if (selected || menu) Muse.accentSoft else Muse.surface)
                .combinedClickable(
                    role = Role.Button, onClick = onClick,
                    onLongClickLabel = tr(R.string.sr_more_fmt, title),
                    onLongClick = if (actions == null) null else ({ haptic.performHapticFeedback(HapticFeedbackType.LongPress); menu = true }),
                )
                .semantics { this.selected = selected }
                .padding(start = 12.dp, end = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(title, style = if (selected || s.unread > 0) MuseType.list else MuseType.bodyCompact, color = if (selected) Muse.accent else Muse.text, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
            if (s.pinned) Icon(FamiliarIcons.pin, tr(R.string.sr_pinned), tint = Muse.textTertiary, modifier = Modifier.padding(start = 8.dp).size(16.dp))
            if (s.unread > 0) Box(Modifier.padding(start = 8.dp).size(8.dp).clip(CircleShape).background(Muse.accent)
                .semantics { contentDescription = tr(R.string.nav_unread) })
            if (actions != null) Box(
                Modifier.size(44.dp).clip(CircleShape).clickable(role = Role.Button) { menu = true },
                contentAlignment = Alignment.Center,
            ) { Icon(FamiliarIcons.more, tr(R.string.sr_more_fmt, title), tint = Muse.textSecondary, modifier = Modifier.size(20.dp)) }
        }
        if (actions != null) DropdownMenu(menu, { menu = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
            sessionMenu(s, actions).forEachIndexed { i, (label, danger, act) ->
                if (danger && i > 0) HorizontalDivider(color = Muse.divider)
                DropdownMenuItem(
                    text = { Text(label, style = MuseType.body, color = if (danger) Muse.destructive else Muse.text) },
                    onClick = { menu = false; act() },
                )
            }
        }
    }
}

@Composable
private fun CircleBtn(icon: androidx.compose.ui.graphics.vector.ImageVector, desc: String, onClick: () -> Unit) {
    Box(
        Modifier.size(48.dp).clip(CircleShape).clickable(role = Role.Button, onClick = onClick),
        contentAlignment = Alignment.Center,
    ) { Icon(icon, desc, tint = Muse.text, modifier = Modifier.size(22.dp)) }
}

/** 抽屉里的「群聊」「Bot」区；合并显示时是一个「Bot 与群聊」区（群在前、Bot 在后），只是入口合并（§0） */
@Composable
private fun BotGroupSections(b: BotsState, current: String?, onOpenBot: (Bot) -> Unit, onOpenGroup: (BotGroup) -> Unit, onNewGroup: () -> Unit, onNewBot: () -> Unit) {
    val mods = LocalModules.current
    val showGroups = mods.isOn("groups")
    val showBots = mods.isOn("bots")
    if (!showGroups && !showBots) return
    val groups = b.groups.filter { !it.archived }
    @Composable fun head(title: String, addLabel: String, onAdd: () -> Unit, menu: List<Pair<String, () -> Unit>> = emptyList()) {
        var open by remember { mutableStateOf(false) }
        Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).padding(start = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(title, style = MuseType.section, modifier = Modifier.weight(1f).semantics { heading() })
            Box {
                Box(Modifier.size(48.dp).clip(CircleShape).clickable(role = Role.Button, onClickLabel = addLabel) { if (menu.isEmpty()) onAdd() else open = true }, contentAlignment = Alignment.Center) {
                    Icon(FamiliarIcons.plus, addLabel, tint = Muse.textSecondary, modifier = Modifier.size(20.dp))
                }
                // 合并显示：栏头 + 弹出「新建 Bot / 新建群聊」（Figma D2）
                androidx.compose.material3.DropdownMenu(open, { open = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
                    menu.forEach { (label, act) ->
                        androidx.compose.material3.DropdownMenuItem(text = { Text(label, style = MuseType.body) }, onClick = { open = false; act() })
                    }
                }
            }
        }
    }
    @Composable fun groupRows() {
        groups.forEach { g -> key(g.id) { EntityRow(g.avatar, g.displayName, g.snippet, g.unread > 0, current == g.sessionId) { onOpenGroup(g) } } }
    }
    @Composable fun botRows() {
        b.otherBots.forEach { x -> key(x.id) { EntityRow(x.avatar, x.name, x.label, false, current != null && current == x.sessionId) { onOpenBot(x) } } }
    }
    if (b.merged && showGroups && showBots) {
        head(tr(R.string.nav_bots_groups), tr(R.string.nav_new), onNewGroup, listOf(tr(R.string.nav_new_bot) to onNewBot, tr(R.string.nav_new_group) to onNewGroup))
        botRows(); groupRows() // 先 Bot 后群聊（Figma D2）
        if (b.loaded && groups.isEmpty() && b.otherBots.isEmpty()) Text(tr(R.string.nav_no_groups), style = MuseType.caption, modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp))
    } else {
        if (showBots) {
            head(tr(R.string.nav_bots), tr(R.string.nav_new_bot), onNewBot)
            botRows()
            if (b.loaded && b.otherBots.isEmpty()) Text(tr(R.string.nav_no_bots), style = MuseType.caption, modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp))
        }
        if (showGroups) {
            head(tr(R.string.nav_groups), tr(R.string.nav_new_group), onNewGroup)
            groupRows()
            if (b.loaded && groups.isEmpty()) Text(tr(R.string.nav_no_groups), style = MuseType.caption, modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp))
        }
    }
    HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(start = 8.dp, end = 8.dp, top = 8.dp, bottom = 8.dp))
}

/** 群 / Bot 行：头像、名字、一行预览（群：最近一条；Bot：标签）、未读点 */
@Composable
private fun EntityRow(avatar: String, title: String, sub: String, unread: Boolean, selected: Boolean, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 52.dp).clip(RoundedCornerShape(12.dp)).background(if (selected) Muse.accentSoft else Muse.surface)
            .clickable(role = Role.Button, onClick = onClick).semantics { this.selected = selected }.padding(horizontal = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BotAvatar(avatar, title, 28)
        Spacer(Modifier.size(8.dp))
        Column(Modifier.weight(1f).padding(vertical = 6.dp)) {
            Text(title, style = MuseType.list, color = if (selected) Muse.accent else Muse.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (sub.isNotBlank()) Text(sub, style = MuseType.caption, color = if (selected) Muse.textSecondary else Muse.textTertiary, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        if (unread) Box(Modifier.padding(start = 8.dp).size(8.dp).clip(CircleShape).background(Muse.accent).semantics { contentDescription = tr(R.string.nav_unread) })
    }
}

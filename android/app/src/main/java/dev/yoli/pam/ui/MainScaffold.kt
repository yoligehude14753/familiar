// 主框架：顶栏（A:shell：左圆形汉堡开侧边抽屉 NavDrawer、中头像 + 名字胶囊 + 活动状态、右页面 ⋯；顶栏下连接横幅 ConnBanner），底部 5 tab 只有图标（选中实心，顺序跟抽屉里的排序走）；全局 Snackbar（LocalSnack）。
// 主栏和覆盖页按目的地直接切换，系统返回按抽屉、覆盖页、来源页、会话的顺序处理。
// 通知点开 / 运行记录跳转到对应会话与消息。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.ota.UpdateBadge

import androidx.activity.compose.BackHandler
import dev.yoli.pam.proto.str
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.isImeVisible
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.rememberDrawerState
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Snackbar
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.key
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.ui.semantics.Role
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.selectable
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import dev.yoli.pam.net.ConnState
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.StateFlow

enum class Tab(private val labelRes: Int, val icon: androidx.compose.ui.graphics.vector.ImageVector, val selectedIcon: androidx.compose.ui.graphics.vector.ImageVector) {
    Chat(R.string.tab_chat, FamiliarIcons.chat, FamiliarIcons.chatFilled),
    Feed(R.string.tab_feed, FamiliarIcons.feed, FamiliarIcons.feedFilled),
    // 点子不再单独一页（FAMILIAR-主动性设计 §7）：并进目标页「主动发现」的「建议」栏；点子详情（Overlay.Idea）照常能进。
    // 灵感也不占主入口（用户 11-12）：整页是覆盖页 Overlay.Inspiration，从主聊天悬浮按钮、深链、点子详情进。
    Goals(R.string.tab_goals, FamiliarIcons.goal, FamiliarIcons.goalFilled),
    Artifacts(R.string.tab_artifacts, FamiliarIcons.artifact, FamiliarIcons.artifactFilled),
    // 下面几个能放主栏（用户 11-12：开启和放主栏分开），页面本身是覆盖页：点了打开对应覆盖页，不切 tab（opensPage）。人物是记忆页里的分区
    Memory(R.string.mem_title, FamiliarIcons.memory, FamiliarIcons.memory),
    Inspiration(R.string.insp_title, FamiliarIcons.inspiration, FamiliarIcons.inspirationFilled),
    Skills(R.string.sk_title, FamiliarIcons.tool, FamiliarIcons.tool),
    Browser(R.string.br_kind, FamiliarIcons.globe, FamiliarIcons.globe),
    Workflows(R.string.wf_title, FamiliarIcons.list, FamiliarIcons.list);

    val label: String get() = tr(labelRes)
    /** 页面 id：Core nav.bar 里存的（同 web 的页面 key） */
    val id: String get() = name.lowercase()
    /** 所属功能模块（docs/design/modules.md）；null = 基础功能 */
    val module: String? get() = when (this) { Feed -> "feed"; Goals -> "goals"; Inspiration -> "inspiration"; Skills -> "skills"; Browser -> "browser"; Workflows -> "workflows"; else -> null }
    /** 页面是覆盖页：点了打开覆盖页 */
    val opensPage: Boolean get() = tabPage(this) != null

    companion object { fun byId(id: String): Tab? = entries.firstOrNull { it.id == id } }
}

/** 主栏里「记忆、灵感、技能、浏览器、工作流」打开的覆盖页：返回回主框架 */
internal fun tabPage(t: Tab): Overlay? = when (t) {
    Tab.Memory -> Overlay.MemoryHome(from = null)
    Tab.Inspiration -> Overlay.Inspiration()
    Tab.Skills -> Overlay.Skills(from = null)
    Tab.Browser -> Overlay.Browser()
    Tab.Workflows -> Overlay.Workflows()
    else -> null
}

/** 覆盖页所属的功能模块：关着时显示 ModuleOffScreen（深链、旧通知点进来） */
internal fun Overlay.module(): String? = when (this) {
    is Overlay.Idea -> "ideas"
    is Overlay.Inspiration -> "inspiration"
    is Overlay.Goal -> "goals"
    is Overlay.Search -> "search"
    is Overlay.Connectors -> "connectors"
    is Overlay.Connector -> "connectors"
    is Overlay.Skills -> "skills"
    is Overlay.Proactive -> "proactive"
    is Overlay.Person -> "relationships"
    is Overlay.Browser -> "browser"
    is Overlay.Workflows -> "workflows"
    Overlay.DefaultAssistant -> "default_assistant"
    is Overlay.SettingsPage -> when { key == "data-controls" || key == "report-issue" -> "data_controls"; key == "app-lock" -> if (dev.yoli.pam.AppLock.configured) null else "app_lock" /* 锁还开着：模块关了也能进来关掉 */; key == "data-sources" -> "ingest"; key == "inspiration-visibility" -> "inspiration"; else -> null }
    is Overlay.Bots, is Overlay.BotEdit -> "bots"
    Overlay.NewGroup, is Overlay.GroupInfo -> "groups"
    else -> null
}

sealed interface Overlay {
    data object Settings : Overlay
    /** 设置子页（settings-structure §3）：permissions / devices / device:<id> / notifications / appearance / app-lock / about / developer */
    /** from = 从哪个覆盖页进来（记忆页「正在读」进数据源页），返回回那里；null 按层级回 */
    data class SettingsPage(val key: String, val from: Overlay? = null) : Overlay
    /** 后台保活引导（Android 11 及以下；从 设置 › 通知 › 后台运行 也能进） */
    data class KeepAlive(val from: Overlay) : Overlay
    data object DefaultAssistant : Overlay
    /** 记忆页（memory-ui）：from = 返回去哪（设置 / 搜索页）；文件编辑、记忆库条目返回记忆页 */
    data class MemoryHome(val from: Overlay? = Settings, val initial: String = "") : Overlay
    data class MemoryFile(val file: MemFile, val home: MemoryHome) : Overlay
    /** 人物 / 圈子详情（memory-ui）：back = 返回去哪（记忆页带着搜索词，或从圈子成员进来时回那个圈子） */
    data class Person(val kind: String, val slug: String, val back: Overlay) : Overlay
    /** 技能页从主栏进入时直接回主框架，从设置进入时回设置 */
    data class Skills(val from: Overlay? = Settings) : Overlay
    data class Artifact(val id: String, val from: Overlay? = null, val letter: Boolean = false, val upload: Boolean = false, val fileOpen: FileOpenReceipt? = null) : Overlay // letter：从简报卡打开，删除提示按简报说（cards-widgets §7.4）；upload：id 是用户附件 file_id（media-file-render MFR-03）
    data object ArtifactTrash : Overlay  // ART-05 回收站
    /** 产物历史版本（ArtifactVersions.kt）：version = 0 是列表，n 是第 n 版；from = 从哪进来（预览页、聊天、产物页），列表返回回去 */
    data class ArtifactVersions(val id: String, val version: Int = 0, val from: Overlay? = null) : Overlay
    data class Idea(val id: String, val from: Overlay? = null) : Overlay
    /** 灵感库整页：id = 直接进的详情（深链、通知、点子详情）；from = 返回去哪，null 回主框架 */
    data class Inspiration(val id: String? = null, val from: Overlay? = null) : Overlay
    /** 目标详情（goals-detail）：parent = 从哪个目标详情点子目标进来，返回回那一层；顶层目标的 from = 从哪个覆盖页进来（如点子详情），null 回主框架 */
    data class Goal(val id: String, val parent: Goal? = null, val from: Overlay? = null) : Overlay
    /** 应用内搜索页（app-search S03）：抽屉“搜索”胶囊进来；initial 是返回时恢复的查询 */
    data class Search(val initial: String = "") : Overlay
    /** 已归档的旁聊（sessions-rpc A-04）：抽屉「旁聊」分区的归档图标进来，返回回主框架 */
    data object Archived : Overlay
    /** 设置 > 服务（settings-connectors）：列表返回设置，详情返回列表 */
    data class Connectors(val from: Overlay = Settings) : Overlay
    data class Proactive(val from: Overlay = Settings) : Overlay
    data class Connector(val id: String, val from: Connectors = Connectors()) : Overlay
    /** 浏览器（browser-ui）：taskId = null 是列表页，否则是查看器；from = 返回去哪 */
    data class Browser(val taskId: String? = null, val takeover: Boolean = false, val from: Overlay? = null) : Overlay
    /** 工作流（workflows 模块）：runId = null 是工作流页，否则运行详情；stepSession = 子 agent 只读会话；from = 返回去哪 */
    data class Workflows(val runId: String? = null, val stepSession: String? = null, val from: Overlay? = null) : Overlay
    /** 多 Bot 与群聊（collab §3）：设置 › Bot 列表、Bot 编辑（id = null 新建；from = 返回去哪）、新建群聊、群信息面板 */
    data class Bots(val from: Overlay = Settings) : Overlay
    data class BotEdit(val id: String?, val from: Overlay? = Bots()) : Overlay
    data object NewGroup : Overlay
    data class GroupInfo(val groupId: String) : Overlay
}

/** 设置首页里能移出主栏的功能那几行（Core settings.rows 的 own_page）中本身是 tab 的：动态、目标、产物，点了切到那个 tab */
internal fun settingsTab(key: String): Tab? = Tab.byId(key)?.takeIf { key in BAR_ROWS && !it.opensPage }

/** 设置根页的行、功能详情页（FeatureDetailScreen.kt）的设置去处共用：有自己覆盖页的 key 进覆盖页，其余进设置子页 */
internal fun settingsOverlay(key: String, from: Overlay.SettingsPage? = null): Overlay = when (key) {
    "default-assistant" -> Overlay.DefaultAssistant
    "keepalive" -> Overlay.KeepAlive(from ?: Overlay.SettingsPage("notifications"))
    "bots" -> Overlay.Bots(from ?: Overlay.Settings)
    "connectors" -> Overlay.Connectors(from ?: Overlay.Settings)
    "memory" -> Overlay.MemoryHome(from ?: Overlay.Settings)
    "workflows" -> Overlay.Workflows(from = from ?: Overlay.Settings)
    "skills" -> Overlay.Skills(from ?: Overlay.Settings)
    "proactive" -> Overlay.Proactive(from ?: Overlay.Settings)
    // 生成分享后直接用详情替换表单，返回时不再进入新建页。
    else -> Overlay.SettingsPage(key, if (from?.key == "share:new" && key.startsWith("share:")) from.parent() else from)
}

/** 打开点子详情（点子页的行、聊天点子卡共用，specs/ideas-cards.md I1） */
val LocalOpenIdea = androidx.compose.runtime.staticCompositionLocalOf<(String) -> Unit> { {} }
/** 聊天 navigation 卡（proactive-ui PU-30–32）：target = goal / feed_unit / task，id = goal_id / unit_id / job_id，run = run_id */
val LocalOpenNav = androidx.compose.runtime.staticCompositionLocalOf<(target: String, id: String, run: String?) -> Unit> { { _, _, _ -> } }

/** 覆盖页的上一级：设置子页、默认助手回设置；后台引导回通知子页；记忆编辑、关于里的开发者选项按层级回去；其余回主框架。 */
internal fun Overlay.parent(): Overlay? = when (this) {
    is Overlay.SettingsPage -> from ?: when { key == "developer" -> Overlay.SettingsPage("about"); key == "modules" -> Overlay.SettingsPage("developer"); key == "experiments" || key.startsWith("feature:") -> Overlay.SettingsPage("admin"); key.startsWith("device:") -> Overlay.SettingsPage("devices"); key.startsWith("model:") -> Overlay.SettingsPage("model"); key == "share" -> Overlay.SettingsPage("model"); key.startsWith("share:") -> Overlay.SettingsPage("share"); else -> Overlay.Settings }  // default-ok: 这是 when 分支里 settings key 的字符串前缀（device:/model:），不是参数默认值
    Overlay.DefaultAssistant -> Overlay.Settings
    is Overlay.KeepAlive -> from
    is Overlay.MemoryHome -> from
    is Overlay.MemoryFile -> home
    is Overlay.Person -> back
    is Overlay.Skills -> from
    is Overlay.Connectors -> from
    is Overlay.Proactive -> from
    is Overlay.Connector -> from
    is Overlay.Artifact -> from // 从搜索页点开的产物/点子，返回回到搜索页
    is Overlay.ArtifactVersions -> if (version > 0) copy(version = 0) else from
    is Overlay.Idea -> from
    is Overlay.Inspiration -> from
    is Overlay.Goal -> goalBack(this)
    is Overlay.Browser -> from
    is Overlay.Workflows -> from
    is Overlay.Bots -> from
    is Overlay.BotEdit -> from
    else -> null
}

/** 目标详情读到的当前父目标（goal_id → parent_goal_id）；改挂、移出父目标之后返回按它走，不按打开时记下的那层 */
internal val liveGoalParent = mutableMapOf<String, String?>()

/** 目标详情的返回（规格 3.2，与 web GoalDetail goBack 同一条）：
 *  有父目标：上一层就是它就弹回去，否则换成父目标详情（来源沿用这串详情的来源）；根目标：回到进入这串详情的来源；没读到数据按打开时记下的走。 */
private fun goalBack(o: Overlay.Goal): Overlay? {
    if (!liveGoalParent.containsKey(o.id)) return o.parent ?: o.from
    var root = o
    while (root.parent != null) root = root.parent!!
    val p = liveGoalParent[o.id] ?: return root.from
    return if (o.parent?.id == p) o.parent else Overlay.Goal(p, from = root.from)
}


/** 点通知 / 快速对话进来的落点（specs/notifications-delivery.md §7）：approvalId = 审批卡；editionId = 动态这一期（动态页接之前只切 tab）；prefill = 回复没发出去时预填主聊天输入框；
 *  share = 系统分享进来，sessionId 是 ShareTarget 的键，prefill 填进那个会话的输入框 */
data class OpenRequest(val sessionId: String?, val tab: String?, val nonce: Long, val messageId: String? = null,
                       val approvalId: String? = null, val editionId: String? = null, val prefill: String? = null,
                       val share: Boolean = false)

@Deprecated("Wave 5 Option A: MainActivity 路由统一到 shell.ShellWebHost；旧 Compose 主框架保留为测试夹具，不再从运行时路由")
@OptIn(ExperimentalMaterial3Api::class, androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
fun MainScaffold(openRequests: StateFlow<OpenRequest?>) {
    val g = LocalGraph.current
    val vm: ChatViewModel = viewModel { ChatViewModel(g) }
    val inspirationVm: InspirationViewModel = viewModel { InspirationViewModel(g) }
    val bvm: BotsViewModel = viewModel { BotsViewModel(g) } // 多 Bot 与群聊（collab §3）
    val bots by bvm.state.collectAsStateWithLifecycle()
    val chat by vm.state.collectAsStateWithLifecycle()
    val conn by g.client.state.collectAsStateWithLifecycle()
    val agentStatus by g.client.status.collectAsStateWithLifecycle()
    val assistantName by g.assistantName.collectAsStateWithLifecycle()
    val assistantNameKnown by g.assistantNameKnown.collectAsStateWithLifecycle()
    val reduce = LocalReduceMotion.current
    val host = remember { SnackbarHostState() }
    val snackScope = rememberCoroutineScope()
    val snack = remember { Snack(host, snackScope) }
    // 403（AuthZ）就地提示的唯一出口：连接握手 / 登录 / 取文件被授权类拒绝时弹一句。
    // 只弹提示，不碰登录态（不清凭据、不跳配对页、不触发重新登录）——那是 401（AuthN）的事，见 net/ApiError.kt。
    LaunchedEffect(Unit) { g.notices.collect { snack.show(it) } }
    var tab by rememberSaveable { mutableStateOf(Tab.Chat) }
    var feedFocus by remember { mutableStateOf<String?>(null) } // 要定位的动态单条（H-04），动态页定位完清空
    var overlay by remember { mutableStateOf<Overlay?>(null) }
    var openTask by remember { mutableStateOf<Pair<String, String?>?>(null) } // 聊天「查看运行记录」→ 目标 tab 打开任务详情（job_id, run_id）
    var openGroup by remember { mutableStateOf<String?>(null) } // 聊天里标签链上点了一层 → 目标 tab 滚到那一组（链上各层 id 连起来）
    var discoveryFromChat by rememberSaveable { mutableStateOf<String?>(null) } // 空串表示旧卡没有分类，null 表示从目标页进入
    fun selectTab(target: Tab, discovery: String? = null, page: Overlay? = null) {
        discoveryFromChat = discovery
        tab = target
        overlay = page
    }
    // 从点子详情跳到会话 / 定时任务（不是覆盖页）后，系统返回先回到这个覆盖页（ideas-detail D14）；切 tab 或打开别的覆盖页就作废
    var backTo by remember { mutableStateOf<Overlay?>(null) }
    var panel by remember(overlay, tab) { mutableStateOf(false) } // 切换目标时不恢复已关闭的宠物面板。
    LaunchedEffect(overlay) { if (overlay != null) backTo = null }
    val drawer = rememberDrawerState(DrawerValue.Closed)
    val saved = TabOrder.state.collectAsStateWithLifecycle().value
    val modules = LocalModules.current
    // 主栏 = 放进主栏且没关的（表未知的留位，底栏画同尺寸占位），最多 5 个；没放的不进抽屉，从设置首页那一行进
    val mainBar = remember(saved, modules) { TabOrder.bar(saved) { t -> t.module?.let(modules::isOff) != true } }
    val shown = mainBar.bar
    LaunchedEffect(shown) { if (tab.opensPage || tab.module?.let(modules::isOff) == true) tab = Tab.Chat }
    fun closeDrawer() { snackScope.launch { drawer.close() } }
    val tabStates = rememberSaveableStateHolder()
    val menus = remember { androidx.compose.runtime.mutableStateMapOf<Tab, PageMenuHolder>() } // 各 tab 用 PageMenu 注册的 ⋯ 菜单（A:shell SH-06）；值是注册实例，只有本实例能清掉自己

    fun openChat(sessionId: String?) {
        val gr = bots.groupBySession(sessionId); val bt = bots.botBySession(sessionId)
        when {
            sessionId == null -> vm.openMain()
            gr != null -> vm.openGroup(gr)
            bt != null -> vm.openBot(bt)
            else -> vm.openSession(sessionId)
        }
        tab = Tab.Chat
        overlay = null
    }
    fun locate(sessionId: String?, messageId: String?) {
        tab = Tab.Chat
        overlay = null
        vm.locate(sessionId, messageId)
    }
    // 搜索结果跳到原位置（app-search S11）：先关搜索页再跳；返回一律回到搜索页并恢复查询（同 web 搜索页留在历史里）。
    // 点子/产物/目标/记忆是覆盖页，带 from；聊天、旁聊、动态在 tab 里，记 backTo
    fun openHit(h: SearchHit, q: String) {
        val back = Overlay.Search(q)
        when (h.type) {
            "chat" -> { locate(null, h.id); backTo = back }
            "side" -> { if (h.isTitle) openChat(h.sessionId) else locate(h.sessionId, h.id); backTo = back }
            "feed" -> { feedFocus = h.id; tab = Tab.Feed; overlay = null; backTo = back } // 动态页滚到这条并闪 2 秒（H-04）
            "idea" -> overlay = Overlay.Idea(h.id, from = back)
            "goal" -> overlay = Overlay.Goal(h.id, from = back)
            "artifact" -> { ArtifactSeed.put(h.id, h.o.str("title"), h.o.str("ext")); overlay = Overlay.Artifact(h.id, from = back) } // 标题立即显示、骨架按类型（D1）
            "memory" -> { // 人物/圈子直接开那个人的页；关于你开记忆首页；其余记忆页搜索框预填 q（memory-ui E04/E07）
                val src = h.o.str("source"); val slug = h.o.str("slug")
                val home = Overlay.MemoryHome(from = back, initial = if (src == "profile" || (slug != null && (src == "person" || src == "group"))) "" else q)
                overlay = if (slug != null && (src == "person" || src == "group")) Overlay.Person(src, slug, home) else home
            }
        }
    }

    // 记忆页「你记得我什么？」（memory-ui E12）：关掉覆盖页、切到主要聊天直接发出；断线或主聊天正在回复就放进输入框并提示
    fun askMemory(text: String) {
        val mainBusy = (if (chat.isMain) chat.busy else (agentStatus["main"]?.activity ?: "idle")) != "idle"
        val offline = conn !is ConnState.Connected
        tab = Tab.Chat; overlay = null
        if (offline || mainBusy) { vm.mainDraft(text); snack.show(tr(if (offline) R.string.mem_ask_offline else R.string.mem_ask_busy)) }
        else snackScope.launch { vm.openMain().join(); vm.send(text) }
    }

    // 系统分享的落点（A13）：前台时登记聊天页开着的会话，MainActivity.handleShare 在分享进来那一刻读
    val shareKey = ShareTarget.of(tab == Tab.Chat, overlay != null, chat.isMain, chat.kind, chat.sessionId)
    val shareOwner = remember { Any() }
    androidx.lifecycle.compose.LifecycleResumeEffect(shareKey) { ShareTarget.publish(shareOwner, shareKey); onPauseOrDispose {} }
    DisposableEffect(shareOwner) { onDispose { ShareTarget.release(shareOwner) } }

    val req by openRequests.collectAsStateWithLifecycle()
    LaunchedEffect(req?.nonce) {
        val r = req ?: return@LaunchedEffect
        panel = false // 通知或深链打开新页面时，收起原来的状态面板。
        when {
            r.share -> { tab = Tab.Chat; overlay = null; vm.shareInto(r.sessionId ?: ShareTarget.MAIN, r.prefill) }
            r.prefill != null -> { tab = Tab.Chat; overlay = null; SharePrefill.arrived(r.prefill); vm.mainDraft(r.prefill) } // 点通知进来：只填字，不弹键盘
            r.approvalId != null -> { tab = Tab.Chat; overlay = null; vm.locateApproval(r.sessionId, r.approvalId) }
            r.sessionId != null && r.messageId != null -> locate(r.sessionId, r.messageId)
            r.sessionId != null -> openChat(r.sessionId)
            r.tab?.startsWith("permissions:") == true -> { SysPerms.focus.value = r.tab.removePrefix("permissions:"); overlay = Overlay.SettingsPage("permissions") } // 缺权限通知（settings-permissions 4.12）
            r.tab == "settings:about" -> overlay = Overlay.SettingsPage("about") // 升级下载进度通知
            r.tab == dev.yoli.pam.hands.shell.UnrestrictedGrant.TAB_PAIR -> dev.yoli.pam.hands.shell.PairingFlow.start(g.app) // 打开无限制模式时 App 在后台：点通知进配对引导
            r.tab == dev.yoli.pam.service.Notifier.UNRESTRICTED_RESULT_TAB -> overlay = null // 结果卡在主界面上画（UnrestrictedNoticeHost）
            r.tab == MODEL_SETUP_TAB -> overlay = Overlay.SettingsPage("model:new") // 首次打开代装好了没有模型（ui/OwnMachineSsh.kt 就绪页）
            // 只在 debug 包：截图脚本用 am start --es tab debug:page:<设置子页 key> / debug:connector:<id> 直接打开某一页
            dev.yoli.pam.BuildConfig.DEBUG && r.tab == "debug:chat" -> { tab = Tab.Chat; overlay = null }
            dev.yoli.pam.BuildConfig.DEBUG && r.tab == "debug:settings" -> overlay = Overlay.Settings
            dev.yoli.pam.BuildConfig.DEBUG && r.tab == "debug:connectors" -> overlay = Overlay.Connectors()
            dev.yoli.pam.BuildConfig.DEBUG && r.tab?.startsWith("debug:page:") == true -> overlay = Overlay.SettingsPage(r.tab.removePrefix("debug:page:"))
            dev.yoli.pam.BuildConfig.DEBUG && r.tab?.startsWith("debug:connector:") == true -> overlay = Overlay.Connector(r.tab.removePrefix("debug:connector:"))
            r.tab == "feed" -> { tab = Tab.Feed; overlay = null }
            // 深链 #/inspiration（可带 :<id>）：开灵感库整页（带 id 直接进详情）；模块关着时不开
            r.tab == "inspiration" || r.tab?.startsWith("inspiration:") == true -> if (modules.isOn("inspiration")) {
                overlay = Overlay.Inspiration(r.tab.removePrefix("inspiration").removePrefix(":").ifBlank { null })
            }
            r.tab == "chat" -> tab = Tab.Chat
        }
    }

    // 外部团队邀请只打开确认页，兑换动作留给用户。令牌不写入导航参数。
    // 无 Group 版不会有待确认邀请（深链在 MainActivity 就被 GroupLinks 拦到固定屏）；这里再兜一层，落到 NoGroupScreen。
    val pendingTeamLink by PendingTeamInvite.collectAsStateWithLifecycle()
    LaunchedEffect(pendingTeamLink) {
        if (pendingTeamLink != null) {
            closeDrawer()
            overlay = Overlay.SettingsPage(if (GroupFeature.enabled) TEAM_PROJECTS_PAGE else NO_GROUP_PAGE)
        }
    }

    // 应用内界面遥控（node/UiCommands.kt，Muse ui.navigate.*）：Core 发来的跳转落到现有导航，结果交回命令。
    // 关着的模块：tab 不切（关着的 tab 不显示，切过去会被弹回聊天），回 module_off；覆盖页照开，OverlayHost 显示 ModuleOffScreen
    fun remote(r: dev.yoli.pam.node.UiRequest): kotlinx.serialization.json.JsonObject {
        val a = r.args
        fun done(screen: String, module: String? = null) = dev.yoli.pam.node.UiRemote.result(screen, module?.takeIf { !modules.isOn(it) })
        fun toTab(t: Tab, screen: String, before: () -> Unit = {}): kotlinx.serialization.json.JsonObject {
            val m = t.module
            if (m != null && !modules.isOn(m)) return done(screen, m)
            closeDrawer(); backTo = null; before(); selectTab(t)
            return done(screen)
        }
        fun toOverlay(o: Overlay, screen: String): kotlinx.serialization.json.JsonObject { closeDrawer(); overlay = o; return done(screen, o.module()) }
        return when (r.target) {
            "chat" -> { closeDrawer(); backTo = null; openChat(null); done("chat") }
            "chat.session" -> { closeDrawer(); backTo = null; openChat(a.str("session_id")); done("chat.session") }
            "thread.create" -> {
                closeDrawer(); backTo = null; tab = Tab.Chat; overlay = null
                a.str("text")?.takeIf { it.isNotBlank() }?.let { vm.newSide(it) } ?: vm.newSide()
                done("thread.create")
            }
            "thread.search" -> toOverlay(Overlay.Search(a.str("query") ?: ""), "thread.search")
            "library", "artifacts" -> toTab(Tab.Artifacts, r.target)
            "library.item" -> toOverlay(Overlay.Artifact(a.str("item_id") ?: ""), "library.item")
            "ideas" -> toTab(Tab.Goals, "ideas") // 点子并进目标页「主动发现」的「建议」栏
            "inspiration" -> toOverlay(Overlay.Inspiration(), "inspiration")
            "feed" -> toTab(Tab.Feed, "feed")
            "feed.unit" -> toTab(Tab.Feed, "feed.unit") { feedFocus = a.str("unit_id") }
            "goals", "scheduled.tasks" -> toTab(Tab.Goals, r.target)
            "scheduled.task" -> toTab(Tab.Goals, "scheduled.task") { openTask = (a.str("task_id") ?: "") to null }
            "settings" -> toOverlay(Overlay.Settings, "settings")
            "settings.identity" -> toOverlay(Overlay.MemoryFile(MemFile.Identity, Overlay.MemoryHome()), "settings.identity")
            "memory" -> toOverlay(Overlay.MemoryHome(from = null), "memory")
            "memory.item" -> {
                val (kind, key) = dev.yoli.pam.node.UiCommands.memoryTarget(a.str("path") ?: "")
                    ?: return dev.yoli.pam.node.UiRemote.result("memory.item", null, opened = false, message = "path 不认识")
                val home = Overlay.MemoryHome(from = null)
                when (kind) {
                    "goals" -> toTab(Tab.Goals, "goals")
                    "file" -> toOverlay(Overlay.MemoryFile(MemFile.valueOf(key), home), "memory.item")
                    else -> toOverlay(Overlay.Person(kind, key, home), "memory.item") // person / group
                }
            }
            "back" -> {
                // 同系统返回的优先级：抽屉 → 覆盖页上一级 → 跳出前的覆盖页 → 旁聊回主聊天 → 别的 tab 回聊天
                val moved = when {
                    drawer.isOpen -> { closeDrawer(); true }
                    overlay != null -> { overlay = overlay?.parent(); true }
                    backTo != null -> { overlay = backTo; backTo = null; true }
                    tab == Tab.Chat && !chat.isMain -> { vm.openMain(); true }
                    tab != Tab.Chat -> { tab = Tab.Chat; true }
                    else -> false
                }
                dev.yoli.pam.node.UiRemote.result("back", null, opened = moved, message = if (moved) null else "已经在主要聊天，没有可返回的页面")
            }
            else -> dev.yoli.pam.node.UiRemote.result(r.target, null, opened = false, message = "不支持的页面")
        }
    }
    // remote 读的 modules 是本次组合的值：用 rememberUpdatedState 让常驻的收集协程总调最新那一份
    val remoteNow = androidx.compose.runtime.rememberUpdatedState<(dev.yoli.pam.node.UiRequest) -> kotlinx.serialization.json.JsonObject>({ r -> remote(r) })
    androidx.compose.runtime.DisposableEffect(Unit) { dev.yoli.pam.node.UiRemote.attached++; onDispose { dev.yoli.pam.node.UiRemote.attached-- } }
    LaunchedEffect(Unit) {
        dev.yoli.pam.node.UiRemote.requests.collect { r ->
            if (r == null || !dev.yoli.pam.node.UiRemote.requests.compareAndSet(r, null)) return@collect
            r.ack.complete(runCatching { remoteNow.value(r) }.getOrElse { e -> dev.yoli.pam.node.UiRemote.result(r.target, null, opened = false, message = "跳转失败：${e.message}") })
        }
    }
    // 回到前台或切 tab：撤掉正看着的那个会话的消息通知（§8）
    var resumed by remember { mutableStateOf(0) }
    androidx.lifecycle.compose.LifecycleResumeEffect(Unit) { resumed++; onPauseOrDispose { } }
    // 正看着的页（没有盖着设置等浮层时）：消息通知只在看聊天时不弹，和 web 一致（notifications-delivery §4.1）
    LaunchedEffect(tab, overlay) { g.visibleTab = if (overlay == null) tab else null }
    // 聊天 tab 上正显示的会话：消息通知按会话判断，停在旁聊时主聊天来的照弹（settings-notify-appearance §3.8）
    LaunchedEffect(chat.isMain, chat.sessionId) { g.visibleChatSession = if (chat.isMain) "main" else chat.sessionId }
    // 盖着设置等浮层时不算在看（同上面弹不弹的判定），不撤；关掉浮层回到这一页时再撤
    LaunchedEffect(tab, resumed, chat.sessionId, overlay == null) {
        if (resumed == 0 || overlay != null) return@LaunchedEffect
        if (tab == Tab.Chat) g.notifier.clearSession(if (chat.isMain) chat.sessionId ?: "main" else chat.sessionId ?: return@LaunchedEffect)
    }

    // 子页内部的返回处理（如预览、编辑）优先。抽屉打开时，不穿透到当前旁聊。
    BackHandler(enabled = overlay != null || backTo != null || tab != Tab.Chat || !chat.isMain) {
        when {
            overlay != null -> overlay = overlay?.parent()
            backTo != null -> { overlay = backTo; backTo = null }
            tab != Tab.Chat -> tab = Tab.Chat
            else -> vm.openMain()
        }
    }

    CompositionLocalProvider(LocalOpenSettings provides { overlay = settingsOverlay(it, overlay as? Overlay.SettingsPage) }, LocalOpenInspiration provides { id -> if (modules.isOn("inspiration")) { val o = overlay; overlay = Overlay.Inspiration(id, from = o) } }, LocalBots provides bvm, LocalSnack provides snack, LocalOpenIdea provides { overlay = Overlay.Idea(it) }, LocalOpenArtifact provides { overlay = Overlay.Artifact(it) }, LocalOpenLetter provides { overlay = Overlay.Artifact(it, letter = true) }, LocalOpenUpload provides { overlay = Overlay.Artifact(it, upload = true) },
        LocalOpenFilePreview provides { overlay = Overlay.Artifact(it.artifactId, fileOpen = it) },
        LocalOpenArtifactVersions provides { id -> overlay = Overlay.ArtifactVersions(id, from = overlay) },
        LocalOpenSource provides { kind, id -> val o = overlay; if (kind == "goal") overlay = Overlay.Goal(id, from = o) else { openChat(if (kind == "main") null else id); backTo = o } },
        LocalOpenWorkflowRun provides { id -> overlay = Overlay.Workflows(id, from = overlay) },
        LocalAppLink provides { l ->
            when (l) {
                is AppLink.Chat -> if (l.messageId != null) locate(l.sessionId, l.messageId) else openChat(l.sessionId)
                is AppLink.WorkflowRun -> overlay = Overlay.Workflows(l.runId, from = overlay)
                is AppLink.Artifact -> overlay = Overlay.Artifact(l.artifactId)
            }
        },
        LocalOpenBrowser provides { id, take -> overlay = Overlay.Browser(id, take, from = overlay) } /* 返回回到打开它的地方：聊天（卡片 / 横幅）或设置 > 服务（列表页入口，BU-20） */, LocalOpenNav provides { target, id, run ->
        when (target) {
            "goal" -> selectTab(Tab.Goals, page = Overlay.Goal(id))
            "group" -> { openGroup = id; selectTab(Tab.Goals) } // 标签链上的一层：目标页滚到那一组
            "goals" -> selectTab(Tab.Goals)
            "discovery" -> selectTab(Tab.Goals, discovery = id)
            "task" -> { openTask = id to run; selectTab(Tab.Goals) }
            "feed_unit" -> { feedFocus = id; tab = Tab.Feed; overlay = null } // 动态页滚到这条并闪 2 秒（H-04）
            "feed" -> { tab = Tab.Feed; overlay = null } // 首屏「正在为你准备今天的动态」（T-109）
            "connector" -> overlay = Overlay.Connector(id) // 消息频道的「允许访问」卡（C16）：进 设置 › 服务 › 设备通知
            "artifacts" -> { tab = Tab.Artifacts; overlay = null } // 超过 12 个文件的清单卡（media-file-packages MF-05）
            "settings" -> overlay = settingsOverlay(id) // 主动出口卡「去解决」（fix）：model / permissions / connectors
        }
    }) {
      TaskRunWatcher(onLocate = ::locate) // 立即运行结束的提示，不跟目标页走（tasks-tracking C2）
      val sessionActions = rememberSessionActions(vm)
      SessionDialogs(sessionActions)
      LaunchedEffect(vm) { vm.notice.collect { snack.show(tr(it)) } } // 当前旁聊被删：回主聊天并提示（A-05）
      LaunchedEffect(Unit) { dev.yoli.pam.ota.Updater.checkState.collect { c -> dev.yoli.pam.ota.Updater.announceOnce(c)?.let { snack.show(tr(R.string.ota_auto_started_fmt, it), long = true) } } }
      // 抽屉只由左上菜单打开（左缘横滑留给系统返回），打开后可横滑关闭
      ModalNavigationDrawer(
        drawerState = drawer, gesturesEnabled = drawer.isOpen,
        drawerContent = {
            NavDrawer(
                open = drawer.isOpen, order = shown.filter { t -> t.module?.let(modules::isOn) ?: true }, tab = tab, chat = chat, // 抽屉只列确定开着的 tab
                onReorder = { vis -> TabOrder.save(TabOrder.reorder(mainBar.pinned, vis)) }, // 只排显示中的，隐藏的接在后面
                onTab = { t -> closeDrawer(); backTo = null; if (t == Tab.Chat) openChat(null) else if (t.opensPage) overlay = tabPage(t) else selectTab(t) },
                onOpenSession = { closeDrawer(); backTo = null; openChat(it) }, // 从抽屉切走：搜索结果记下的返回点作废（同底栏切 tab）
                onSettings = { closeDrawer(); overlay = Overlay.Settings },
                onNewSide = { closeDrawer(); backTo = null; tab = Tab.Chat; overlay = null; vm.newSide() },
                onSearch = if (modules.isOn("search")) ({ closeDrawer(); overlay = Overlay.Search() }) else null,
                onArchive = { closeDrawer(); overlay = Overlay.Archived },
                onMoreSessions = vm::loadMoreSessions,
                actions = sessionActions,
                footer = { UpdateBadge(Modifier.padding(bottom = 8.dp)) }, // OTA 小标记从顶栏挪到抽屉底部（A:shell SH-03），顶栏只在汉堡上留一个角点
                bots = bots,
                onOpenBot = { closeDrawer(); backTo = null; tab = Tab.Chat; overlay = null; vm.openBot(it) },
                onOpenGroup = { closeDrawer(); backTo = null; tab = Tab.Chat; overlay = null; vm.openGroup(it) },
                onNewGroup = { closeDrawer(); overlay = Overlay.NewGroup },
                onNewBot = { closeDrawer(); overlay = Overlay.BotEdit(null, from = null) },
            )
        },
      ) {
        Box(Modifier.fillMaxSize()) {
            // 键盘弹起或窗口短时，把头像与名字排在同一行，消息和输入框共用腾出的高度。
            val imeVisible = WindowInsets.isImeVisible
            val windowHeight = LocalConfiguration.current.screenHeightDp
            val compactHeader = compactTopBar(tab) || imeVisible || windowHeight < 600
            val hideChatHeader = tab == Tab.Chat && imeVisible && windowHeight <= 360
            Scaffold(
                modifier = if (overlay != null) Modifier.clearAndSetSemantics {} else Modifier,
                containerColor = Muse.bg,
                snackbarHost = {
                    // 覆盖页（预览页等）画在 Scaffold 之上，盖住这里；开着覆盖页时改由下面 OverlayHost 之后那一份显示
                    if (overlay == null) SnackbarHost(host) { d ->
                        Snackbar(d, shape = RoundedCornerShape(16.dp), containerColor = Muse.text, contentColor = Muse.bg, actionColor = Muse.accentSoft)
                    }
                },
                topBar = {
                  Column(if (hideChatHeader) Modifier.statusBarsPadding() else Modifier) {
                    val busyNow = if (tab == Tab.Chat) chat.busy else (agentStatus["main"]?.activity ?: "idle")
                    // 状态面板（F54）：后台件数跟胶囊同一个会话（聊天页的当前会话，其他页主聊天）
                    val stNow = agentStatus[if (tab == Tab.Chat && !chat.isMain) (chat.sessionId ?: "") else "main"]
                    val bgNow = stNow?.background ?: 0
                    val soulSession = if (tab == Tab.Chat && !chat.isMain) chat.sessionId ?: ChatViewModel.DRAFT_KEY else null
                    if (panel && overlay == null) AgentPanelSheet(busyNow, bgNow, onDismiss = { panel = false }, soulSession = soulSession,
                        onOpenMemory = { overlay = Overlay.MemoryHome(from = null) },
                        onOpenFile = { overlay = Overlay.MemoryFile(it, Overlay.MemoryHome(from = null)) },
                        onOpenTask = { jid -> backTo = null; openTask = jid to null; selectTab(Tab.Goals) },
                        onAllTasks = { backTo = null; selectTab(Tab.Goals) })
                    if (!hideChatHeader) TopBar(
                        onAvatar = { panel = true },
                        // 胶囊永远是助理名字（sidechat S-05）；旁聊标题在聊天页里的标题行
                        title = assistantName.takeIf { assistantNameKnown }, // 首次安装 identity.get 还没回：null → 胶囊里名字位置透明占位
                        soulSession = soulSession, live = !panel,
                        // 胶囊第二行（A:chat-status S01）：聊天页看当前会话，其他页看主聊天；连接状态在下方横幅
                        status = statusLine(conn, busyNow, stNow?.note),
                        cue = if (busyNow == "needs_approval") "waiting" else null, // 第二行写着「等你确认」时头像换成等待的脸
                        onMenu = { snackScope.launch { drawer.open() } }, // 每个顶层页都能开抽屉；设置只从抽屉底部进
                        menu = menus[tab], // 当前 tab 用 PageMenu 注册的项；没有就不显示 ⋯（§5：目前只有目标页）
                        compact = compactHeader,
                    )
                    ConnBanner() // 连接状态横幅，所有 tab 都显示（onboarding-empty §8.2）
                    DiskBanner() // 磁盘低水位提示（docs/design/storage.md）
                    DepsBanner() // 本机核新依赖没装上（docs/design/deps-mirror.md）
                  }
                },
                bottomBar = {
                    // 键盘弹起时收起底栏，输入框直接贴住键盘
                    // 照 Muse 只有图标（F37）：选中实心 + 浅紫底，未选中线性图标
                    if (!imeVisible) BottomTabs(shown, tab, reduce, pending = { t -> t.module?.let { modules.state(it) == null } ?: false }) { t ->
                        // 在旁聊 / 草稿页里点「聊天」回主聊天（sidechat S-06）
                        backTo = null
                        if (t.opensPage) overlay = tabPage(t)
                        else { if (t == Tab.Chat && tab == Tab.Chat && !chat.isMain) vm.openMain(); selectTab(t) }
                    }
                },
            ) { pad ->
                // P1-c：3 步导览挂在这一层上面时，底下的真实页面整体退出无障碍语义树（屏幕阅读器只会读到导览本身）；
                // 指针由导览层自己全屏拦下，已读写入在 ChatViewModel.markSeen 里挂起（TourActive）。
                val tourOn by TourActive.on.collectAsStateWithLifecycle()
                Box(
                    Modifier.padding(pad).consumeWindowInsets(pad).fillMaxSize()
                        .then(if (tourOn) Modifier.clearAndSetSemantics {} else Modifier),
                ) {
                    key(tab) {
                        val t = tab
                        // 消息直达发现不复用目标页的滚动和筛选，返回保留原旁聊。
                        val exit = discoveryFromChat
                        if (t == Tab.Goals && exit != null) {
                            val back = { selectTab(Tab.Chat) }
                            BackHandler(enabled = overlay == null, onBack = back)
                            if (modules.isOff("goals") || modules.isOff("proactive")) ModuleOffScreen(onBack = back)
                            else ChatDiscoveryScreen(exit, onOpenChat = { locate(it, null) }, onBack = back)
                        } else tabStates.SaveableStateProvider(t.name) {
                          val setMenu = remember(t) { PageMenuReg(attach = { h -> menus[t] = h }, detach = { h -> if (menus[t] === h) menus.remove(t) }) }
                          CompositionLocalProvider(LocalPageMenu provides setMenu) {
                            if (t.module?.let(modules::isOff) == true) ModuleOffScreen() else when (t) {
                                Tab.Chat -> ChatScreen(vm, onOpenArtifact = { overlay = Overlay.Artifact(it) }, onOpenSession = ::openChat,
                                    onGroupInfo = { overlay = Overlay.GroupInfo(it) },
                                    onOpenTask = { m ->
                                        // 任务还在不在以 tasks.runs 为准（任务名为空也能打开），删了就留在聊天里提示，不跳走
                                        snackScope.launch {
                                            runCatching { g.client.request("tasks.runs", dev.yoli.pam.proto.jsonOf("job_id" to m.taskId!!, "limit" to 1)) }
                                                .onSuccess { openTask = m.taskId!! to m.runId; selectTab(Tab.Goals) }
                                                .onFailure { e -> snack.show(tr(if ((e as? dev.yoli.pam.net.RpcException)?.code == "not_found") R.string.tt_err_gone else R.string.tt_err_generic)) }
                                        }
                                    })
                                Tab.Feed -> FeedScreen(onDiscuss = ::openChat, focusUnit = feedFocus, onFocused = { feedFocus = null },
                                    onOpenArtifact = { id, title -> ArtifactSeed.put(id, title, null); overlay = Overlay.Artifact(id) }, onLocate = ::locate)
                                Tab.Goals -> GoalsScreen(onLocate = ::locate, onDraft = { text -> tab = Tab.Chat; overlay = null; vm.newSide(text) },
                                    covered = overlay != null,
                                    openTask = openTask, onTaskOpened = { openTask = null }, onOpenGoal = { overlay = Overlay.Goal(it) },
                                    openGroup = openGroup, onGroupOpened = { openGroup = null },
                                    onEditTask = { text -> tab = Tab.Chat; overlay = null; vm.mainDraft(text) })
                                Tab.Artifacts -> ArtifactsScreen(onOpen = { overlay = Overlay.Artifact(it) }, onTrash = { overlay = Overlay.ArtifactTrash })
                                Tab.Memory, Tab.Inspiration, Tab.Skills, Tab.Browser, Tab.Workflows -> Unit // 覆盖页，不当 tab 画（opensPage）
                            }
                          }
                        }
                    }
                }
            }

            OverlayHost(overlay, set = { overlay = it }, openChat = ::openChat, openGoals = { gid, jid -> if (jid != null) openTask = jid to null; selectTab(Tab.Goals, page = gid?.let { Overlay.Goal(it) }) }, openHit = ::openHit, vm = vm, askMemory = ::askMemory,
                backTo = { backTo = it }, openTab = { selectTab(it) }, inspirationVm = inspirationVm,
                useInspiration = { id, name -> backTo = null; tab = Tab.Chat; overlay = null; vm.startInspiration(id, name) })
            if (overlay != null) SnackbarHost(host, Modifier.align(Alignment.BottomCenter).navigationBarsPadding().imePadding()) { d ->
                Snackbar(d, shape = RoundedCornerShape(16.dp), containerColor = Muse.text, contentColor = Muse.bg, actionColor = Muse.accentSoft)
            }
            // 「恢复 / 重置要这台确认」的弹窗：要在 LocalSnack 的 provider 里面（LoginApproval 读 LocalSnack）；锁着时不弹，解锁后再弹（app-lock §3.5）
            val loginLocked by dev.yoli.pam.AppLock.locked.collectAsStateWithLifecycle()
            if (!loginLocked) DataConfirmPrompt()
            if (!loginLocked) dev.yoli.pam.ota.UpdatePrompt() // OTA 新版已就绪：主动弹「有新版本」+ 更新说明
            // 首启覆盖层只有一个挂载点（P0-1）：五屏引导 → 保活页 → 权限逐项引导的先后由 ui/StartupOverlay.kt 的
            // 状态机说了算，同一时刻只画一层（ui/StartupOverlayHost.kt）。以前这三层平级同时挂、靠一个全局布尔
            // 互相让位，onboarding.state 首读还没回来的那一拍没人按住它：Android 11 / API 30 上
            // 保活页或权限逐项引导必然先弹（「保活先出、五屏引导一屏未出」）。现在 CheckingGuide 期间一层都不画。
            // 应用锁锁着时整块不挂（app-lock §3.5：冷启动一律先锁）
            // 导览收尾要整页回主聊天（tab 切 Chat + 清覆盖页）：只切会话的话，从「设置 › 关于」点重看的人会停在设置页
            if (!loginLocked) StartupOverlayHost(vm, onGoChat = { openChat(null) })
            if (!loginLocked) PhoneModuleAskHost() // 在本机打开高敏手机模块时问它缺的授权（ui/PhoneModuleAsk.kt）
            if (!loginLocked) UnrestrictedNoticeHost { key -> SysPerms.focus.value = key; overlay = Overlay.SettingsPage("permissions") }
        }
      }
      BackHandler(enabled = drawer.isOpen) { closeDrawer() }
    }
}

@Composable
private fun OverlayHost(overlay: Overlay?, set: (Overlay?) -> Unit, openChat: (String?) -> Unit, openGoals: (String?, String?) -> Unit, openHit: (SearchHit, String) -> Unit, vm: ChatViewModel, askMemory: (String) -> Unit = {},
                        backTo: (Overlay?) -> Unit = {}, openTab: (Tab) -> Unit = {},
                        inspirationVm: InspirationViewModel? = null, useInspiration: (id: String, name: String) -> Unit = { _, _ -> }) {
    val pageStates = rememberSaveableStateHolder()
    val o = overlay ?: return
    key(o) {
        // 空白区域也参与命中测试，防止点击落到背后的聊天、顶栏或底栏。
        // 覆盖页在 Scaffold 外，不继承内容内边距。消费侧边安全区和导航栏，子页仍按需处理键盘。
        Box(Modifier.fillMaxSize().background(Muse.bg).pointerInput(Unit) {
            awaitPointerEventScope { while (true) awaitPointerEvent() }
        }.windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal)).navigationBarsPadding()) {
            val mods = LocalModules.current
            if (o.module()?.let(mods::isOff) == true) Box(Modifier.statusBarsPadding()) { ModuleOffScreen(onBack = { set(o.parent()) }) } else
            when (o) {
                Overlay.Settings -> pageStates.SaveableStateProvider("settings") {
                    Box(Modifier.statusBarsPadding()) {
                        SettingsScreen(onBack = { set(null) }, onOpen = { k -> settingsTab(k)?.let { openTab(it); backTo(Overlay.Settings) } ?: set(settingsOverlay(k)) }) // 切到 tab 后返回回设置
                    }
                }
                is Overlay.SettingsPage -> Box(Modifier.statusBarsPadding()) {
                    SettingsPage(o.key, onBack = { set(o.parent()) }, onOpen = { set(settingsOverlay(it, from = o)) })
                }
                is Overlay.MemoryHome -> Box(Modifier.statusBarsPadding()) {
                    MemoryHomeScreen(o.initial, onBack = { set(o.from) }, onOpenFile = { set(Overlay.MemoryFile(it, o)) }, onAsk = askMemory,
                        onOpenPerson = { r, q -> set(Overlay.Person(r.kind, r.slug, o.copy(initial = q))) })
                }
                is Overlay.MemoryFile -> Box(Modifier.statusBarsPadding()) { MemoryFileScreen(o.file) { set(o.home) } }
                is Overlay.Person -> Box(Modifier.statusBarsPadding()) { PersonScreen(o.kind, o.slug, onBack = { set(o.back) }, onOpenPerson = { set(Overlay.Person("person", it, o)) }) }
                is Overlay.Skills -> Box(Modifier.statusBarsPadding()) { SkillsScreen(onBack = { set(o.from) }) }
                is Overlay.Artifact -> Box(Modifier.statusBarsPadding()) { ArtifactPreview(o.id, letter = o.letter, upload = o.upload, fileOpen = o.fileOpen) { set(o.from) } }
                is Overlay.Idea -> Box(Modifier.statusBarsPadding()) {
                    // 跳出去后返回回到这张点子（D14）：目标、产物是覆盖页，带 from；会话、定时任务在 tab 里，记 backTo
                    IdeaDetailScreen(o.id, onBack = { set(o.from) }, onOpenChat = { openChat(it); backTo(o) }, onOpenArtifact = { set(Overlay.Artifact(it, from = o)) },
                        onOpenGoals = { gid, jid -> if (gid != null) set(Overlay.Goal(gid, from = o)) else { openGoals(null, jid); backTo(o) } })
                }
                is Overlay.Inspiration -> Box(Modifier.statusBarsPadding()) {
                    // 产物是覆盖页，带 from；会话在 tab 里，记 backTo：看完返回回到灵感库
                    if (inspirationVm != null) InspirationScreen(inspirationVm, openId = o.id, onOpened = {}, onBack = { set(o.from) }, onUse = useInspiration,
                        onOpenArtifact = { set(Overlay.Artifact(it, from = o)) }, onOpenSession = { openChat(it); backTo(o) },
                        onManage = { set(Overlay.SettingsPage("inspiration-visibility", from = o)) })
                }
                is Overlay.Goal -> Box(Modifier.statusBarsPadding()) {
                  // 目标建议行进点子详情（D22），返回回这个目标
                  CompositionLocalProvider(LocalOpenIdea provides { set(Overlay.Idea(it, from = o)) }) {
                    // 讨论、接受建议、定时任务跳出去后返回回到这一层目标详情（同点子详情 D14）
                    GoalDetailScreen(o.id, onBack = { set(goalBack(o)) }, onOpenGoal = { set(Overlay.Goal(it, o)) }, onOpenChat = { openChat(it); backTo(o) },
                        onOpenTask = { jid -> openGoals(null, jid); backTo(o) })
                  }
                }
                is Overlay.KeepAlive -> KeepAliveGuideScreen { set(o.from) }
                is Overlay.Search -> Box(Modifier.statusBarsPadding()) {
                    var last by remember(o) { mutableStateOf(o.initial) }
                    SearchScreen(o.initial, onBack = { set(null) }, onQuery = { last = it }, onPick = { openHit(it, last) })
                }
                Overlay.DefaultAssistant -> Box(Modifier.statusBarsPadding()) { DefaultAssistantScreen { set(Overlay.Settings) } }
                is Overlay.Connectors -> pageStates.SaveableStateProvider("connectors") {
                    Box(Modifier.statusBarsPadding()) { ConnectorsScreen(onBack = { set(o.from) }, onOpen = { set(Overlay.Connector(it, o)) }) }
                }
                is Overlay.Connector -> Box(Modifier.statusBarsPadding()) {
                    // 设备通知是本机服务，不在 Core connectors.list 里
                    if (o.id.substringBefore('/') == DEVICE_NOTIFICATIONS) DeviceNotificationsScreen(o.id.substringAfter('/', "")) { set(o.from) }
                    else ConnectorDetailScreen(o.id, onBack = { set(o.from) })
                }
                is Overlay.Proactive -> Box(Modifier.statusBarsPadding()) { ProactiveScreen(onBack = { set(o.from) }, onAdjustInChat = { text -> set(null); vm.mainDraft(text) }) }
                is Overlay.Bots -> Box(Modifier.statusBarsPadding()) { BotsScreen(onBack = { set(o.from) }, onEdit = { set(Overlay.BotEdit(it, o)) }) }
                is Overlay.BotEdit -> Box(Modifier.statusBarsPadding()) { BotEditScreen(o.id) { set(o.from) } }
                Overlay.NewGroup -> Box(Modifier.statusBarsPadding()) {
                    // 建好再进群发第一条（§3.6）；第一条为空就只进群
                    NewGroupScreen(onBack = { set(null) }, onCreated = { gr, first -> set(null); vm.openGroup(gr); if (first.isNotBlank()) vm.send(first) })
                }
                is Overlay.GroupInfo -> Box(Modifier.statusBarsPadding()) { GroupInfoScreen(o.groupId, onBack = { set(null) }, onRenamed = vm::groupRenamed) }
                Overlay.Archived -> Box(Modifier.statusBarsPadding()) { ArchivedScreen(vm, onBack = { set(null) }, onOpen = { openChat(it); backTo(o) }) } // 同 web：从已归档页打开，返回回到已归档页
                Overlay.ArtifactTrash -> Box(Modifier.statusBarsPadding()) { ArtifactTrashScreen(onBack = { set(null) }) }  // ART-05
                is Overlay.ArtifactVersions -> Box(Modifier.statusBarsPadding()) {
                    if (o.version > 0) ArtifactPreview(o.id, version = o.version) { set(o.parent()) }
                    else ArtifactVersionsScreen(o.id, onBack = { set(o.from) }, onOpen = { set(o.copy(version = it)) })
                }
                is Overlay.Browser -> Box(Modifier.statusBarsPadding()) {
                    if (o.taskId == null) BrowserListScreen(onBack = { set(o.from) }, onOpen = { id, take -> set(Overlay.Browser(id, take, from = o)) })
                    else BrowserScreen(o.taskId, o.takeover, onBack = { set(o.from) })
                }
                is Overlay.Workflows -> Box(Modifier.statusBarsPadding()) {
                    when {
                        o.runId == null -> WorkflowsScreen(onBack = { set(o.from) }, onOpen = { set(Overlay.Workflows(it, from = o)) })
                        o.stepSession != null -> WorkflowStepScreen(o.runId, o.stepSession, onBack = { set(o.from) })
                        else -> WorkflowRunScreen(o.runId, vm, onBack = { set(o.from) }, onOpenRun = { set(Overlay.Workflows(it, from = o.from)) },
                            onOpenStep = { set(Overlay.Workflows(o.runId, it, from = o)) })
                    }
                }
            }
        }
    }
}

/** 胶囊第二行只写活动状态（Muse 同）：回复进行中「努力工作中」（模型来源在排队时换成 Core 给的 note），停在审批上「等你确认」；空闲不显示。连接状态改由 ConnBanner 横幅（onboarding-empty §8.2） */
@Suppress("UNUSED_PARAMETER")
private fun statusLine(conn: ConnState, busy: String, note: String? = null): String? = when {
    busy == "needs_approval" -> tr(R.string.waiting_for_you)
    busy == "working" -> note ?: tr(R.string.working_hard)
    else -> null
}

/** 顶部栏（A:shell SH-01–06）：左圆形汉堡（所有顶层 tab；有新版时右上角点）| 中头像及名字（名字 + 活动状态）| 右页面 ⋯（menu 为空不显示）。
 *  头像挂载点 avatar：默认 SoulAvatar（B:soul-avatar），面板打开时由面板接管当前会话的表情；断线由形象自己看连接状态：连接中、重连中照常循环，真正连不上才停成半透明静帧（soul-avatar E8）。 */
@Composable
private fun TopBar(
    title: String?, status: String?, soulSession: String? = null, live: Boolean = true,
    onMenu: () -> Unit, menu: PageMenuHolder? = null, onAvatar: () -> Unit = {}, compact: Boolean = false, cue: String? = null,
) {
    val updateReady = dev.yoli.pam.ota.Updater.state.collectAsStateWithLifecycle().value is dev.yoli.pam.ota.Updater.State.Ready
    val edge = if (compact) 8.dp else 16.dp
    val top = if (compact) 0.dp else 4.dp
    Box(Modifier.fillMaxWidth().background(Muse.bg).statusBarsPadding()
        .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal))
        .heightIn(min = topBarMinHeight(compact, status != null)).padding(start = edge, end = edge, top = top)) {
        val menuDesc = tr(if (updateReady) R.string.open_menu_update else R.string.open_menu)
        Box(Modifier.align(if (compact) Alignment.CenterStart else Alignment.TopStart).padding(top = top)) {
            RoundButton(FamiliarIcons.menu, menuDesc, Modifier, onMenu)
            if (updateReady) Box(Modifier.align(Alignment.TopEnd).padding(top = 2.dp, end = 2.dp).size(8.dp).clip(CircleShape).background(Muse.accent))
        }
        val name = title ?: dev.yoli.pam.IdentityCache.DEFAULT_NAME // 未取到名字时透明占位，读屏跳过
        // 面板接管角色，避免顶栏在半屏弹层上方露出第二张脸。顶栏自身高度保持不变。
        if (live) Box(Modifier.align(if (compact) Alignment.Center else Alignment.TopCenter).padding(horizontal = 54.dp).semantics(mergeDescendants = true) {
            contentDescription = (if (title != null) name else "") + (status?.let { if (title != null) tr(R.string.sep_fmt, it) else it } ?: "") // 审批态第二行已是「等你确认」，不再追加后缀
        }) { MuseNamePill(name, status, onClick = onAvatar, soulSession = soulSession, live = live, namePending = title == null, compact = compact, cue = cue) }
        if (menu != null && menu.items.isNotEmpty()) Box(Modifier.align(if (compact) Alignment.CenterEnd else Alignment.TopEnd).padding(top = top)) { PageMenuButton(menu) }
    }
}

/** 顶栏最小高度，大字号时只增不裁。聊天页（SH-13）：上 4 + 头像 80 + 名字 20 = 104；有第二行时 120。
 *  其他页紧凑版：上 4 + 46dp 圆按钮 + 下 4 = 54，头像和胶囊并排，不随第二行变高（bugs-0.3.9.1 V4） */
internal fun topBarMinHeight(compact: Boolean, hasStatus: Boolean): androidx.compose.ui.unit.Dp = when {
    compact -> 54.dp
    hasStatus -> 120.dp
    else -> 104.dp
}

/** 顶栏用紧凑版的页：只有聊天页留大头像（形象在对话里有反应可看），其他顶层页头像缩小放到胶囊旁边 */
internal fun compactTopBar(tab: Tab): Boolean = tab != Tab.Chat

/** 底部 tab（A:shell SH-08）：自绘 Row，56dp + 导航栏内边距；每项 48dp 圆形点击区、26dp 图标；读屏 Role.Tab + 选中状态 */
@Composable
private fun BottomTabs(order: List<Tab>, current: Tab, reduce: Boolean, pending: (Tab) -> Boolean = { false }, onTab: (Tab) -> Unit) {
    Row(
        Modifier.fillMaxWidth().background(Muse.bg).navigationBarsPadding().height(56.dp).selectableGroup(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        order.forEach { t ->
            val on = t == current
            val tint by androidx.compose.animation.animateColorAsState(if (on) Muse.accent else Muse.textTertiary, if (reduce) androidx.compose.animation.core.snap() else androidx.compose.animation.core.tween(MuseDuration.fast), label = "tab")
            // 模块表还不知道的 tab（无缓存冷启动）：同尺寸透明占位，不可点、读屏不读；表到了再画图标或去掉，不先缺后补
            if (pending(t)) { Box(Modifier.weight(1f).fillMaxHeight()); return@forEach }
            Box(Modifier.weight(1f).fillMaxHeight(), contentAlignment = Alignment.Center) {
                Box(
                    Modifier.size(48.dp).clip(CircleShape).background(if (on) Muse.accentSoft else Muse.bg)
                        .selectable(selected = on, role = Role.Tab, onClick = { onTab(t) })
                        .semantics { contentDescription = t.label },
                    contentAlignment = Alignment.Center,
                ) { Icon(if (on) t.selectedIcon else t.icon, null, Modifier.size(26.dp), tint = tint) }
            }
        }
    }
}

@Composable
internal fun RoundButton(icon: androidx.compose.ui.graphics.vector.ImageVector, desc: String, modifier: Modifier, onClick: () -> Unit) {
    Row(
        modifier.size(46.dp).clip(CircleShape).border(1.dp, Muse.divider, CircleShape)
            .background(Muse.elevated).clickable(role = Role.Button, onClick = onClick).semantics { contentDescription = desc },
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.Center,
    ) { Icon(icon, null, Modifier.size(22.dp), tint = Muse.text) }
}

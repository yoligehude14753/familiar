// 唯一 Activity：路由 能力告知页 → 后台保活引导 → 主框架（没有登录页，CoreClient 连接前自动登录）；承接节点命令的运行时权限申请；处理通知点开的会话跳转。
package dev.yoli.pam

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import dev.yoli.pam.ui.enableWarmSystemBars
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import dev.yoli.pam.proto.str
import dev.yoli.pam.shell.ShellWebHost
import androidx.lifecycle.repeatOnLifecycle
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.JoinLink
import dev.yoli.pam.node.PermissionBroker
import dev.yoli.pam.ota.Updater
import dev.yoli.pam.service.CoreService
import dev.yoli.pam.service.KeepAliveWorker
import dev.yoli.pam.service.Notifier
import dev.yoli.pam.ui.GroupLink
import dev.yoli.pam.ui.GroupLinks
import dev.yoli.pam.ui.InviteIssue
import dev.yoli.pam.ui.LocalGraph
import dev.yoli.pam.ui.Muse
import dev.yoli.pam.ui.NoGroupScreen
import dev.yoli.pam.ui.OpenRequest
import dev.yoli.pam.ui.PamTheme
import dev.yoli.pam.ui.PendingTeamInvite
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

class MainActivity : ComponentActivity() {
    private val g get() = App.graph
    private val openRequests = MutableStateFlow<OpenRequest?>(null)
    private var linkNotice by mutableStateOf<Int?>(null)
    /** 无 Group 版收到 join / invite 深链：开固定屏（ui/NoGroupScreen.kt）。链接内容一概不看、不发 RPC、不提示 */
    private var noGroup by mutableStateOf(false)
    /** 点「Familiar 想用<功能>」授权通知带进来的那一项（Notifier.permissionAsk）。系统框弹出来才算处理过：锁着、还没回到前台时一直留着 */
    private class AskTap(val item: String, val perms: List<String>, val anyOf: Boolean)
    private val askTaps = MutableStateFlow<AskTap?>(null)
    private val joinCompleted = MutableStateFlow(0L)
    private var joinWatchStarted = false

    private val permLauncher = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { res ->
        // 经 PermissionBroker 弹的系统框（按需询问、模块打开、点授权通知回来）都从这里回来：统一记系统层「问过」，权限页据此区分没问过 / 拒绝且不再询问
        dev.yoli.pam.node.PermissionAsks.recordSystemDialog(this, res.keys.toTypedArray())
        g.perms.finish(res)
        dev.yoli.pam.node.PermissionAsks.refreshAfterChange(this)
    }

    private var healthAsk: dev.yoli.pam.node.HealthPermissions.Ask? = null
    private val healthLauncher = registerForActivityResult(
        androidx.health.connect.client.PermissionController.createRequestPermissionResultContract()
    ) { granted ->
        healthAsk?.result?.complete(granted)
        healthAsk = null
        // 健康是异步查的缓存：授权完先刷新缓存再报 Core，否则一直报授权前的旧值
        dev.yoli.pam.node.PermissionAsks.refreshAfterChange(this)
    }

    private enum class Route { FirstOpen, Main }

    override fun onResume() {
        super.onResume()
        if (dev.yoli.pam.diag.CrashGuard.safeMode) return
        g.reportPermissions()
    }


    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableWarmSystemBars()
        // 崩溃频发安全模式（diag/CrashGuard.kt）：只显示安全模式页，不碰 Graph；「继续打开」后重建走正常启动
        if (dev.yoli.pam.diag.CrashGuard.safeMode) {
            setContent { PamTheme { Box(Modifier.fillMaxSize().background(Muse.bg)) {
                dev.yoli.pam.diag.SafeModeScreen(
                    onShare = { dev.yoli.pam.diag.shareLogs(this@MainActivity, tr(R.string.crash_safe_share)) },
                    onContinue = { dev.yoli.pam.diag.CrashGuard.continueNormally(this@MainActivity); recreate() },
                    reason = dev.yoli.pam.diag.CrashGuard.lastReason(this@MainActivity),
                )
            } } }
            return
        }
        // 算力链接只在用户刚点开时处理一次：系统重建 Activity（进程被杀后恢复）或从「最近任务」重开时会把当初的 VIEW Intent 原样再交一遍，那不是又点了一次
        val replayed = savedInstanceState != null || (intent?.flags ?: 0) and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0
        if (savedInstanceState == null) g.perms.abandon() // 全新打开：上一个界面弹过的系统框（如果有）结果不会交到这里
        handleIntent(intent, replayed)

        // 从别的 App 点审批通知进来批的：批完回到原来的界面（T-030，DEC-68），不把人留在 Familiar 里
        lifecycleScope.launch {
            g.client.events.collect { e ->
                val aid = backAfterApproval
                if (aid != null && e.event == "approval.decided" && e.payload.str("approval_id") == aid) {
                    backAfterApproval = null
                    if (lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) moveTaskToBack(true)
                }
            }
        }

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                g.perms.uiAttached = true
                launch { askTaps.filterNotNull().collect { askFromNotification(it) } }
                try {
                    g.perms.asks.collect { ask ->
                        AppLock.locked.first { !it } // 锁着时不弹系统权限框，解锁后再弹（app-lock §3.10）；超时沿用 PermissionBroker
                        if (g.perms.begin(ask)) permLauncher.launch(ask.perms) // 一次只弹一个；申请方已经不等了的不弹
                    }
                } finally {
                    g.perms.uiAttached = false
                }
            }
        }

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                dev.yoli.pam.node.HealthPermissions.asks.collect { ask ->
                    AppLock.locked.first { !it }
                    if (!ask.result.isCompleted) {
                        healthAsk = ask
                        healthLauncher.launch(ask.perms)
                        ask.result.await()
                        if (healthAsk === ask) healthAsk = null
                    }
                }
            }
        }

        // onStart 那次检查常赶在连上之前失败；连上后补查（每次连上最多一次，免得 Core 端出错时循环）
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                var retried = false
                kotlinx.coroutines.flow.combine(g.client.state, Updater.checkState) { s, c -> (s is ConnState.Connected) to c }.collect { (on, c) ->
                    if (!on) retried = false
                    else if (c == Updater.Check.Failed && !retried) { retried = true; Updater.check(g) }
                }
            }
        }

        g.client.start()
        KeepAliveWorker.schedule(this)
        CoreService.start(this)
        // 乙链路（2.4）：启动时读剪贴板，识别 FAMILIAR- 算力链接存 SecureStore；算力链接打开的不读，免得被剪贴板里别的算力链接盖掉。
        // 处理过的算力链接（问过 / 加过 / 点过 ×）不再暂存：剪贴板里一直留着同一个算力链接时，每次启动都重新认出来再弹一遍就是 0.3.8 反复弹的来源
        if (!linkCode) try {
            val cm = getSystemService(CLIPBOARD_SERVICE) as android.content.ClipboardManager
            val clip = cm.primaryClip?.getItemAt(0)?.coerceToText(this)
            g.sharePrompt.onClipboard(clip)
            dev.yoli.pam.ui.ShareCode.rememberFrom(this, clip?.toString())
        } catch (e: Exception) { /* 剪贴板读不了就忽略 */ }

        setContent {
            PamTheme {
              Box(Modifier.fillMaxSize().background(Muse.bg)) {
                val modules by dev.yoli.pam.ui.ModuleStore.state.collectAsStateWithLifecycle()
                CompositionLocalProvider(LocalGraph provides g, dev.yoli.pam.ui.LocalModules provides modules) {
                    // 首启：首屏（公开包首次打开：扫码 / 粘贴加入链接）→ 主框架（五屏引导 → 后台保活页，都在主框架里）→ 不再显示免责告知页
                    val needsFirstOpen = {
                        dev.yoli.pam.ui.needsFirstOpen(
                            hasSession = g.store.session() != null,
                            hasCustomEntry = g.store.customEntry() != null,
                            hasOverride = AuthApi.override() != null,
                            hasBootstrap = AuthApi.BOOTSTRAP.isNotEmpty(),
                        )
                    }
                    var route by remember { mutableStateOf(
                        when {
                            // 公开包首次打开：无出厂入口、无调试覆盖地址、从未配置自选入口，且本机没有登录会话（已登录设备升级后直接进主框架）。首屏排第一，权限引导不抢在它前面
                            needsFirstOpen() -> Route.FirstOpen
                            // 后台保活页不再占一条路由：它以前排在主框架之前，把挂在主框架里的五屏引导整个挡在外面
                            // （wave11 真机 B 段：只出保活 1 屏、五屏一屏未出）。现在主线一律进主框架 ——
                            // 引导在前、保活在后（ui/KeepAliveGuide.kt 的 KeepAliveAfterGuide，判定仍走 ui.needsKeepAliveGuide）
                            else -> Route.Main
                        }
                    ) }
                    // 连不上页点了「重新登录」（会话已清）：一个入口都没有就回首屏，让用户扫码或粘贴链接
                    val relogins by g.relogins.collectAsStateWithLifecycle()
                    androidx.compose.runtime.LaunchedEffect(relogins) { if (relogins > 0 && route == Route.Main && needsFirstOpen()) route = Route.FirstOpen }
                    val joined by joinCompleted.collectAsStateWithLifecycle()
                    androidx.compose.runtime.LaunchedEffect(joined) { if (joined > 0 && route == Route.FirstOpen) route = Route.Main }
                    // 乙链路（4.4）：Core 就绪后弹隐私确认对话框
                    val pendingCode by g.pendingShareCode.collectAsStateWithLifecycle()
                    // 应用锁锁屏盖在所有路由上（告知页、引导页也一样，冷启动一律先锁，app-lock §3.5）
                    dev.yoli.pam.ui.AppLockGate { when (route) {
                        // Option A：首启与主界面都由统一 React WebView 承载；旧的 Compose Chat/Settings 不再路由
                        Route.FirstOpen -> ShellWebHost(firstOpen = true, onFirstOpenDone = { route = Route.Main }, onShowFirstOpen = { route = Route.FirstOpen })
                        Route.Main -> {
                            // 别的设备重置 / 导入数据后整套界面重建（WebView 重载，native 会话/传输保持）
                            val dataResets by g.client.dataResets.collectAsStateWithLifecycle()
                            androidx.compose.runtime.key(dataResets) {
                                ShellWebHost(firstOpen = false, openRequests = openRequests, onShowFirstOpen = { route = Route.FirstOpen })
                            }
                        }
                    } }
                    // 手机三档「每次询问」的应用内对话框（settings-permissions）：挂在最外层，告知页、引导页上也能答；锁着时不弹，解锁后再弹
                    val askLocked by AppLock.locked.collectAsStateWithLifecycle()
                    if (!askLocked) dev.yoli.pam.ui.NodeAskHost()
                    // 外部链接可能在应用尚未显示时送达。提示保留至解锁并由用户关闭。
                    if (!askLocked) linkNotice?.let { message ->
                        AlertDialog(
                            modifier = Modifier.safeDrawingPadding(),
                            onDismissRequest = { linkNotice = null },
                            text = { Text(tr(message)) },
                            confirmButton = { TextButton(onClick = { linkNotice = null }) { Text(tr(R.string.close)) } },
                        )
                    }
                    // 乙链路（4.5）：隐私提示对话框
                    if (pendingCode != null && !askLocked) { // 锁着时不弹（弹了才算问过），解锁后再弹
                        dev.yoli.pam.ui.ShareAutoRedeemDialog(pendingCode!!, g)
                    }
                    // 无 Group 版收到 join / invite 深链：固定屏（标题 / 说明 / 返回首页）。不解析载荷、不发 RPC、不提示；
                    // 「返回首页」= 关掉这一屏回主聊天。锁着时不弹（同其它外链提示），解锁后再出。
                    if (noGroup && !askLocked) Box(Modifier.fillMaxSize().background(Muse.bg).safeDrawingPadding()) {
                        NoGroupScreen(onBack = {
                            noGroup = false
                            openRequests.value = OpenRequest(null, "chat", System.nanoTime())
                        })
                    }
                }
              }
            }
        }
    }

    override fun onStart() {
        super.onStart()
        if (dev.yoli.pam.diag.CrashGuard.safeMode) return
        if (dev.yoli.pam.ui.DataOps.takePending()) { dev.yoli.pam.ui.DataOps.restartApp(this); return } // 在后台时别的设备恢复 / 重置了数据
        // 回到前台：没连着就立即重连；连着就探一下（后台被冻结过的连接可能已半开，5 s 内判死重连），并预取动态
        if (g.client.state.value !is ConnState.Connected) g.client.reconnectNow() else { g.client.probeNow(); g.jobs.prefetch() }
        dev.yoli.pam.notify.ListenerBind.kick(this, "回到前台")
        Updater.backFromInstaller(this) // 从系统安装器回来、没装上：说一句可以稍后再装
        Updater.onForeground() // 「稍后」过的那一版回前台再提醒一次
        lifecycleScope.launch { Updater.check(g) } // OTA：启动和每次回前台查一次 manifest，有新版就后台下载（用流量时等 Wi-Fi）
        Updater.resume(this) // 刚从“安装未知应用”设置页开了权限回来：接着装
    }

    override fun onDestroy() {
        // 界面真的关了（不是系统重建）：开着的系统框跟着没了，结果不会再回来，别让后面的申请一直等
        if (isFinishing && !dev.yoli.pam.diag.CrashGuard.safeMode) g.perms.abandon()
        super.onDestroy()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (dev.yoli.pam.diag.CrashGuard.safeMode) { setIntent(intent); return } // 「继续打开」重建时再处理
        handleIntent(intent)
    }

    private fun handleIntent(i: Intent?, replayed: Boolean = false) {
        // 点了「Familiar 想用<功能>」授权通知（node/Cmd.kt NodeCtx.need 发的，每项只发一次）：对那一项弹一次系统授权框
        i?.getStringArrayExtra(Notifier.EXTRA_ASK_PERMS)?.let { asked ->
            val item = i.getStringExtra(Notifier.EXTRA_ASK_ITEM)
            i.removeExtra(Notifier.EXTRA_ASK_PERMS)
            if (!replayed && item != null && asked.isNotEmpty()) askTaps.value = AskTap(item, asked.toList(), i.getBooleanExtra(Notifier.EXTRA_ASK_ANY, false))
            return
        }
        // 点了「新版本准备好了」通知：直接到系统安装确认。进程被杀过时先让 Updater 认回已下好的包（校验一遍，不重下）
        if (i?.getBooleanExtra(dev.yoli.pam.service.Notifier.EXTRA_INSTALL_UPDATE, false) == true) {
            i.removeExtra(dev.yoli.pam.service.Notifier.EXTRA_INSTALL_UPDATE)
            if (!replayed) lifecycleScope.launch {
                if (Updater.state.value !is Updater.State.Ready) {
                    Updater.check(g)
                    kotlinx.coroutines.withTimeoutOrNull(60_000) { Updater.state.first { it is Updater.State.Ready } }
                }
                if (Updater.state.value is Updater.State.Ready) Updater.install(this@MainActivity)
            }
            return
        }
        // 只在 debug 包：截图脚本用 am start --es debug_clip <文字> 往剪贴板写一段（adb 写不了别的应用的剪贴板），验聊天页算力链接提示
        if (BuildConfig.DEBUG) i?.getStringExtra("debug_clip")?.let {
            (getSystemService(CLIPBOARD_SERVICE) as android.content.ClipboardManager).setPrimaryClip(android.content.ClipData.newPlainText("debug", it))
        }
        // 只在 debug 包：验系统选择器分级兜底（ui/PickResilience.kt）。不用把手机系统弄坏也能看见降级：
        //   adb shell am start -n dev.yoli.pam/.MainActivity --es pick_tier doc|album|auto     ← 强制先走某一档
        //   adb shell am start -n dev.yoli.pam/.MainActivity --es pick_fail doc|album|all|none ← 假装某一档没响应
        //   adb shell am start -n dev.yoli.pam/.MainActivity --es pick_empty doc|album|all|none ← 假装某一档交回空结果
        if (BuildConfig.DEBUG) {
            i?.getStringExtra("pick_tier")?.let { dev.yoli.pam.ui.PickRoute.setDebugTier(this, it) }
            i?.getStringExtra("pick_fail")?.let { dev.yoli.pam.ui.PickRoute.setDebugFail(this, it) }
            i?.getStringExtra("pick_empty")?.let { dev.yoli.pam.ui.PickRoute.setDebugEmpty(this, it) }
        }
        if (i?.action == Intent.ACTION_SEND || i?.action == Intent.ACTION_SEND_MULTIPLE) {
            dev.yoli.pam.ui.SharePrefill.arrived(i.getStringExtra(Intent.EXTRA_TEXT)) // 预填这段字时不弹键盘（ui/SharePrefill.kt）
            handleShare(i); return
        }
        // join / invite 深链（`<scheme>://join#…`、`<scheme>://invite#…`）：判定与「无 Group 版」的统一定义行为都收在 ui/GroupLinks。
        // join 是**配对链接**（把设备加入一台 Core，走名册 / claim / 设备令牌，属 core 模块），与 Group 无关：两档都照原来的交给 Graph.join
        //   （连上就是登录，CONTRACT「扫码加入」），不吞、不改道；invite 才是团队邀请，关掉团队功能时只开 NoGroupScreen 固定屏。
        // 认的 scheme 不是一个：本档 + 同族 + 构建期注入的历史别名（改名前旧包发出去的链接）都在 JoinLink.ACCEPTED_SCHEMES 里，
        // 清单的 join / invite 过滤器同时注册了 urlScheme 与 legacyUrlScheme，所以这里不能再跟单值 BuildConfig.URL_SCHEME 比。
        val deep = i?.data
        if (i?.action == Intent.ACTION_VIEW && GroupLinks.isGroupLink(deep?.scheme, deep?.host)) {
            if (!replayed) when (val r = GroupLinks.resolve(
                scheme = deep?.scheme,
                host = deep?.host,
                hasSession = g.store.session() != null,
                removed = g.client.state.value is ConnState.Removed,
                link = i.dataString,
                fragment = deep?.fragment,
            )) {
                // 无 Group 版收到团队邀请：不解析载荷、不发 RPC、不写日志、不弹 toast，只开固定屏
                GroupLink.NoGroup -> noGroup = true
                GroupLink.NotGroup -> {}
                is GroupLink.Join -> linkNotice = when (r.action) {
                    JoinLink.DeepLink.AlreadyIn -> R.string.join_already_in
                    JoinLink.DeepLink.Join -> if (g.join(i.dataString)) {
                        watchJoinCompletion()
                        null
                    } else R.string.join_incomplete
                    JoinLink.DeepLink.BadLink -> R.string.join_incomplete
                }
                is GroupLink.Invite -> when (r.issue) {
                    InviteIssue.Incomplete -> linkNotice = R.string.team_invite_incomplete
                    InviteIssue.PairFirst -> linkNotice = R.string.team_invite_pair_first
                    null -> PendingTeamInvite.value = r.link
                }
            }
            i.action = null
            i.data = null
            return
        }
        // 其余 VIEW 深链：共享算力链接（<scheme>://share?code=… 或 https://<站点>/s#FAMILIAR-…）。这里不按 scheme 白名单拦：
        // 历史别名（旧包发出去的 share 链接，清单里也注册了）与站点 https 链接都要进来，认不出算力链接由 SharePromptOnce 给一句提示。
        if (i?.action == Intent.ACTION_VIEW) { if (!replayed) openShareLink(i.data); i.action = null; return }
        val sid = i?.getStringExtra(Notifier.EXTRA_SESSION)?.takeIf { it.isNotBlank() }
        val tab = i?.getStringExtra(Notifier.EXTRA_TAB)
        val mid = i?.getStringExtra(Notifier.EXTRA_MESSAGE)
        val aid = i?.getStringExtra(Notifier.EXTRA_APPROVAL)
        // 点通知时 Familiar 不在眼前（停在后台，或刚被拉起）：记下，这张卡批完就回原来那个 App
        if (aid != null && !replayed) backAfterApproval = aid.takeIf { !lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED) }
        val eid = i?.getStringExtra(Notifier.EXTRA_EDITION)
        val prefill = i?.getStringExtra(Notifier.EXTRA_PREFILL)
        if (sid != null || tab != null) openRequests.value = OpenRequest(sid, tab, System.nanoTime(), mid, aid, eid, prefill)
    }

    private suspend fun askFromNotification(tap: AskTap) {
        var shownAt = 0L
        // 不设时限：锁着就等到解锁再弹。界面离开前台时 ensure 自己收回，这一项留着，下次回到前台接着弹
        val outcome = g.perms.ensure(tap.perms, tap.anyOf, Long.MAX_VALUE) {
            shownAt = android.os.SystemClock.elapsedRealtime()
            askTaps.compareAndSet(tap, null) // 框弹出来就算处理过：框开着时离开再回来不弹第二次
            dev.yoli.pam.node.PermissionAsks.dialogShown(this, listOf(tap.item))
        }
        if (outcome == PermissionBroker.Outcome.NotShown) return
        askTaps.compareAndSet(tap, null)
        // 系统没弹框就直接拒了（以前在系统设置里关过）：用户是点「点这里允许」进来的，带到 设置 › 权限 那一行，不让人点了没反应
        if (outcome == PermissionBroker.Outcome.Refused && android.os.SystemClock.elapsedRealtime() - shownAt < dev.yoli.pam.node.PermGuide.AUTO_DENY_MS)
            openRequests.value = OpenRequest(null, "permissions:${tap.item}", System.nanoTime())
    }

    /** 算力链接（familiar://share?code=… 或 https://familiar.yoliyoli.uk/s#FAMILIAR-…）：记成待兑换算力链接；已连上就直接弹「接受算力分享」，没连上由 onConnected 弹；这个算力链接处理过就只提示一句、不再弹。
     *  认不出算力链接（不是 FAMILIAR-XXXX-XXXX-XXXX-XXXX）要 Toast 说明，不能静默只把 App 拉到前台（0.3.7 冒烟 A1） */
    private fun openShareLink(uri: android.net.Uri?) {
        dev.yoli.pam.ui.ShareCode.rememberFrom(this, uri?.toString()) // 链接里 &from= 的分享人署名：确认框写「Hi，你的朋友<署名>送了你…」
        when (val r = g.sharePrompt.onLink(uri?.toString())) {
            dev.yoli.pam.ui.SharePromptOnce.Link.Bad -> android.widget.Toast.makeText(this, getString(R.string.shr_link_bad), android.widget.Toast.LENGTH_LONG).show()
            // 同一个算力链接只问一次：处理过的不再弹确认框，说一句去哪里手动添加
            is dev.yoli.pam.ui.SharePromptOnce.Link.Handled -> android.widget.Toast.makeText(this, getString(R.string.shr_link_done), android.widget.Toast.LENGTH_LONG).show()
            is dev.yoli.pam.ui.SharePromptOnce.Link.Ask -> {
                linkCode = true
                g.linkShareCode = r.code
                if (g.client.state.value is ConnState.Connected) g.askShareCode()
            }
        }
    }
    private var linkCode = false
    /** 从别的 App 点审批通知进来的那张卡：批完 moveTaskToBack 回原来的界面 */
    private var backAfterApproval: String? = null

    /** 深链原生加入成功（连上并落盘会话）后通知 Compose 从首开分流页切到主界面，React FirstOpen 不再卡住。 */
    private fun watchJoinCompletion() {
        if (joinWatchStarted) return
        joinWatchStarted = true
        lifecycleScope.launch {
            try {
                withTimeoutOrNull(60_000) { g.client.state.first { it is ConnState.Connected } }
                if (g.store.session() != null) joinCompleted.value = System.nanoTime()
            } finally {
                joinWatchStarted = false
            }
        }
    }

    /** 分享进来：文件 / 图片进附件条（选中即上传），EXTRA_TEXT 预填输入框（超长的转成 txt 附件，ui/LongText.kt），不自动发送。
     *  落点（ui/ShareTarget.kt，A13）：Familiar 前台正开着某个旁聊就进那个旁聊，否则进主聊天。
     *  应用锁锁着时先不上传，解锁后再加进附件条（锁着时分享进来的文件不该已经传到 Core 上） */
    private fun handleShare(i: Intent) {
        val to = dev.yoli.pam.ui.ShareTarget.current // 进来这一刻就取：等解锁时这次启动的界面可能已登记成主聊天
        @Suppress("DEPRECATION")
        val roots = listOfNotNull(applicationInfo.dataDir, applicationInfo.deviceProtectedDataDir, "/data/data/$packageName", "/data/user/0/$packageName",
            getExternalFilesDir(null)?.parent, externalCacheDir?.parent)
        val raw: List<android.net.Uri> = when (i.action) {
            Intent.ACTION_SEND_MULTIPLE -> i.getParcelableArrayListExtra<android.net.Uri>(Intent.EXTRA_STREAM).orEmpty()
            else -> listOfNotNull(i.getParcelableExtra<android.net.Uri>(Intent.EXTRA_STREAM))
        }
        val uris: List<android.net.Uri> = raw
            .filter { dev.yoli.pam.net.ShareUriGuard.allowed(it.scheme, it.authority, it.path, packageName, roots) } // 指向 Familiar 自己私有数据的地址不收（net/ShareUriGuard.kt）
        val text = i.getStringExtra(Intent.EXTRA_TEXT)?.takeIf { it.isNotBlank() }
        i.action = null // 旋转 / 重建时不重复加入
        lifecycleScope.launch {
            AppLock.locked.first { !it }
            val toast = { m: String -> android.widget.Toast.makeText(this@MainActivity, m, android.widget.Toast.LENGTH_SHORT).show() }
            if (uris.isNotEmpty()) dev.yoli.pam.net.Uploads.add(g, to, uris) { toast(it) }
            // 分享进来带了文件却一个都没收下（地址指向 Familiar 私有目录 / 读不了）：说一句，不能只剩一个空聊天页
            else if (raw.isNotEmpty()) toast(getString(R.string.pick_share_empty))
            val long = dev.yoli.pam.ui.LongText.shouldAttach(text)
            if (long) dev.yoli.pam.net.Uploads.addText(g, to, dev.yoli.pam.ui.LongText.fileName("shared"), text!!) { toast(it) }
            openRequests.value = OpenRequest(to, "chat", System.nanoTime(), prefill = text.takeUnless { long }, share = true)
        }
    }
}

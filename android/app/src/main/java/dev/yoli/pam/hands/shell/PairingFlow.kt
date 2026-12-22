// 一次无线调试配对的全过程（照 Mika setup/PairingCoordinator.kt + PairingNotifier.kt + PairingCodeReader.kt 的流程与通知文案，Apache-2.0，commit 7172c91，
// 状态机缩成一个循环）：用户点「去无线调试」后 begin()——先在通知栏静静放一条「输入配对码」（系统切到设置后可能冻结后台的 Familiar，等找到窗口再发就发不出了），
// 同时在本机找配对窗口（mDNS）；找到就把通知弹出来，输入框用 RemoteInput，用户不用离开配对窗口；Familiar 的无障碍开着时直接从系统配对窗口读码，用户不用填。
// 填的码交给 ShellChannel.pair：成了通知变「配对成功」，不成留着输入框写明原因。10 分钟没配上就收起。
// 配对码以 Familiar 页内输入为主（ui/PairingManualEntry.kt，状态逻辑 PairInput），通知输入框是备用；分屏时系统设置开在 Familiar 旁边。
// 通知文字的选择是纯逻辑（PairingFlow.notice），测试：android/app/src/test/java/dev/yoli/pam/hands/shell/ShellChannelTest.kt
package dev.yoli.pam.hands.shell

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.RemoteInput
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import android.view.accessibility.AccessibilityNodeInfo
import dev.yoli.pam.MainActivity
import dev.yoli.pam.R
import dev.yoli.pam.SystemGrantPolicy
import dev.yoli.pam.accessibility.A11ySettings
import dev.yoli.pam.accessibility.PamAccessibilityService
import dev.yoli.pam.node.PermGuide
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

object PairingFlow {
    private const val TAG = "PamPairing"
    const val CHANNEL = "pairing_code"
    const val KEY_CODE = "pairing_code"
    const val EXTRA_PORT = "pairing_port"
    private const val ID = 4401
    /** 配对窗口开着的时间有限；从最后一次 begin 起超过这么久没配上就不再找 */
    const val WINDOW_MS = 10 * 60_000L
    private const val DONE_TIMEOUT_MS = 8_000L
    /** 配对码输入框弹出（找到配对窗口）后没人填，隔这么久再响一次：通知常被划走 / 没看到 */
    val REMIND_AT_MS = longArrayOf(8_000L, 20_000L, 40_000L)

    /** 弹出 [sinceMs] 之后到 [nowMs] 为止，该提醒过几次了 */
    fun remindersDue(sinceMs: Long, nowMs: Long): Int = REMIND_AT_MS.count { nowMs - sinceMs >= it }

    /** 「配对」通知收不到：整个 App 的通知关了，或这个频道被调成「无声音 / 不显示」（IMPORTANCE_NONE = 0）；频道还没建过（null）只看 App 开关 */
    fun channelBlocked(appEnabled: Boolean, channelImportance: Int?): Boolean = !appEnabled || channelImportance == 0

    /** 现在配对通知能不能弹出来；顺手把频道建好（不建的话频道查不到） */
    fun channelBlocked(ctx: Context): Boolean {
        val app = ctx.applicationContext
        val nm = app.getSystemService(NotificationManager::class.java)
        return runCatching { ensureChannel(app); channelBlocked(nm.areNotificationsEnabled(), nm.getNotificationChannel(CHANNEL)?.importance) }.getOrDefault(false)
    }

    /** 打开系统里「配对」这个通知频道的设置页（频道被关）；App 级通知关着就开 App 通知页 */
    fun openChannelSettings(ctx: Context) {
        val app = ctx.applicationContext
        val nm = app.getSystemService(NotificationManager::class.java)
        val i = if (nm.areNotificationsEnabled()) Intent(android.provider.Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS)
            .putExtra(android.provider.Settings.EXTRA_CHANNEL_ID, CHANNEL)
        else Intent(android.provider.Settings.ACTION_APP_NOTIFICATION_SETTINGS)
        runCatching { app.startActivity(i.putExtra(android.provider.Settings.EXTRA_APP_PACKAGE, app.packageName).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
    }
    private const val MAX_NODES = 400

    sealed interface Notice {
        /** 带输入框的「输入配对码」；[error] 是上一次没成功的原因；[quiet] 只放进通知栏、不响不弹（还没找到配对窗口） */
        data class EnterCode(val port: Int?, val error: String? = null, val quiet: Boolean = false) : Notice
        data object Working : Notice
        data object Done : Notice
    }

    /** 这时通知该显示什么：配好了 → Done；正在配 → Working；否则输入框（找到窗口才弹出，没找到静静放着）。 */
    fun notice(running: Boolean, working: Boolean, port: Int?, error: String?): Notice = when {
        running -> Notice.Done
        working -> Notice.Working
        else -> Notice.EnterCode(port, error, quiet = port == null && error == null)
    }

    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var watch: Job? = null
    @Volatile private var deadline = 0L
    @Volatile private var working = false
    @Volatile private var lastError: String? = null
    @Volatile private var foundPort: Int? = null
    private val tried = mutableSetOf<String>()

    /** 开始看着配对；已经在看就只把时限往后推。 */
    @Synchronized
    fun begin(ctx: Context) {
        val app = ctx.applicationContext
        deadline = System.currentTimeMillis() + WINDOW_MS
        if (watch?.isActive == true) return
        lastError = null
        foundPort = null
        PairInput.set(PairInput.State.Idle)
        watch = scope.launch {
            var shown: Notice? = null
            var loudSince = 0L   // 输入框「响着弹出」的时刻；0 = 现在不是
            var reminded = 0
            fun update() {
                val n = notice(ShellChannel.running, working, foundPort, lastError)
                if (n != shown) { shown = n; show(app, n) }
                // 弹出来没人填：8 / 20 / 40 秒各再响一次
                if (n is Notice.EnterCode && !n.quiet) {
                    val t = System.currentTimeMillis()
                    if (loudSince == 0L) { loudSince = t; reminded = 0 }
                    val due = remindersDue(loudSince, t)
                    if (due > reminded) { reminded = due; Log.i(TAG, "pairing code not entered, reminding ($due)"); show(app, n) }
                } else { loudSince = 0L; reminded = 0 }
            }
            update()
            while (isActive && System.currentTimeMillis() < deadline && !ShellChannel.running) {
                // 停在「引导 / 等」上的：手机状态变了（Wi‑Fi 回来了、开发者选项开了、用户点了允许……）就重新读快照接着办，不用用户回来再点
                if (SystemGrantPolicy.appMayChangeSystemGrants) pending?.let { was -> val s = PhoneSnapshotReader.read(app); if (PairPlan.next(s, progress(s)) != was) advance(app, foreground = false) }
                if (foundPort != null) cancelDevOn(app)
                if (!working && pending == null) {
                    if (runCatching { navigate(app) }.getOrDefault(false)) { delay(900); continue }
                    foundPort = runCatching { ShellChannel.findPairingPort(app, 4_000) }.getOrNull()
                    readFromScreen(app)?.let { (code, port) ->
                        port?.let { foundPort = it }
                        if (tried.add(code)) { Log.i(TAG, "read a code from the screen; pairing"); submit(app, code, port)?.join() }
                    }
                }
                if (pending == null) update()
                delay(700)
            }
            cancelDevOn(app)
            if (ShellChannel.running) {
                show(app, Notice.Done)
                // 用户是从 Familiar 点「去配对」过去的：配好了把他带回 Familiar
                if (guide) runCatching { app.startActivity(Intent(app, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)) }
            } else cancel(app)
            guide = false
        }
    }

    /** 这次是用户点了「去配对」：Familiar 替他在系统设置里点到配对窗口（[PairingNav]） */
    @Volatile private var guide = false
    @Volatile private var lastTapAt = 0L
    @Volatile private var taps = 0
    private const val TAP_GAP_MS = 1_200L
    private const val MAX_TAPS = 8
    private const val SYSTEM_UI = "com.android.systemui"

    /** 在系统设置 / 系统弹框里按 [PairingNav] 点一下；点了返回 true（调用方稍等页面换好再看） */
    private fun navigate(ctx: Context): Boolean {
        if (!guide || taps >= MAX_TAPS || System.currentTimeMillis() - lastTapAt < TAP_GAP_MS) return false
        val svc = PamAccessibilityService.get() ?: return false
        val settings = Intent(android.provider.Settings.ACTION_SETTINGS).resolveActivity(ctx.packageManager)?.packageName ?: return false
        for (w in runCatching { svc.windows }.getOrNull().orEmpty()) {
            val root = runCatching { w.root }.getOrNull() ?: continue
            if (root.packageName?.toString() !in setOf(settings, SYSTEM_UI)) continue
            val nodes = nodes(root)
            val texts = nodes.mapNotNull { it.text?.toString() }
            // 官方版不替用户点系统的授权确认框（「允许在此网络上进行无线调试吗」之类），只点导航项
            val step = if (SystemGrantPolicy.userOnlySystemGrants) PairingNav.navigationOnly(texts)
            else PairingNav.next(texts, nodes.filter { it.isCheckable && it.isChecked }.mapNotNull { it.text?.toString()?.trim() }.toSet())
            if (step !is PairingNav.Step.Tap) continue
            val node = nodes.firstOrNull { it.text?.toString()?.trim() == step.text } ?: continue
            val target = tapTarget(node, step.text in PairingNav.WIRELESS_ROW) ?: continue
            lastTapAt = System.currentTimeMillis()
            taps++
            val ok = target.performAction(AccessibilityNodeInfo.ACTION_CLICK)
            Log.i(TAG, "guide tap ${if (step.check) "checkbox" else "item"} #$taps ok=$ok")
            return ok
        }
        return false
    }

    /** 这句文字自己或最近的可点上层（最多往上 5 层）。[notSwitch]：开发者选项里「无线调试」那一行要的是进去，整行是个开关时不点（点了会把它关掉） */
    private fun tapTarget(node: AccessibilityNodeInfo, notSwitch: Boolean): AccessibilityNodeInfo? {
        var n: AccessibilityNodeInfo? = node
        repeat(6) {
            val cur = n ?: return null
            if (cur.isClickable && cur.isEnabled) return if (notSwitch && cur.isCheckable) null else cur
            n = cur.parent
        }
        return null
    }

    private fun nodes(root: AccessibilityNodeInfo): List<AccessibilityNodeInfo> {
        val out = mutableListOf<AccessibilityNodeInfo>()
        val queue = ArrayDeque(listOf(root))
        while (queue.isNotEmpty() && out.size < MAX_NODES) {
            val n = queue.removeFirst()
            out += n
            for (i in 0 until n.childCount) n.getChild(i)?.let(queue::add)
        }
        return out
    }

    /** 无线调试 Familiar 自己连开几次都没开起来（[WirelessDebuggingAutoOn] 停手）：提示一次，点了去无线调试页 */
    fun notifyWirelessOff(ctx: Context) {
        val app = ctx.applicationContext
        val page = DeveloperSettings.wirelessDebuggingPage().first().addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        val open = PendingIntent.getActivity(app, 2, page, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = Notification.Builder(app, ensureChannel(app)).setSmallIcon(R.drawable.ic_stat).setCategory(Notification.CATEGORY_STATUS)
            .setContentTitle(app.getString(R.string.pair_notify_wireless_off_title)).setContentText(app.getString(R.string.pair_notify_wireless_off_text))
            .setStyle(Notification.BigTextStyle().bigText(app.getString(R.string.pair_notify_wireless_off_text)))
            .setContentIntent(open).setAutoCancel(true).setOnlyAlertOnce(true).build()
        runCatching { app.getSystemService(NotificationManager::class.java).notify(ID + 1, n) }
    }

    /** 手机断了 Wi-Fi、后台助手跟着停了、「USB 调试」又关着：提示一次，点了去「USB 调试」那一行（不用插线） */
    fun notifyOffWifi(ctx: Context) {
        val app = ctx.applicationContext
        val page = DeveloperSettings.usbDebuggingPage().first().addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        val open = PendingIntent.getActivity(app, 3, page, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = Notification.Builder(app, ensureChannel(app)).setSmallIcon(R.drawable.ic_stat).setCategory(Notification.CATEGORY_STATUS)
            .setContentTitle(app.getString(R.string.pair_notify_off_wifi_title)).setContentText(app.getString(R.string.pair_notify_off_wifi_text))
            .setStyle(Notification.BigTextStyle().bigText(app.getString(R.string.pair_notify_off_wifi_text)))
            .setContentIntent(open).setAutoCancel(true).setOnlyAlertOnce(true).build()
        runCatching { app.getSystemService(NotificationManager::class.java).notify(ID + 3, n) }
    }

    /** 配对窗口所在的页：用户已在「无线调试」页的话只是开着它；开始看着配对，无障碍开着时 Familiar 替用户点到配对窗口 */
    private fun openWindow(ctx: Context, foreground: Boolean) {
        guide = true
        openedAt = System.currentTimeMillis()
        taps = 0
        lastTapAt = 0L
        begin(ctx)
        goTo(ctx, PairPlan.Page.WirelessDebugging, null, foreground)
    }

    @Volatile private var openedAt = 0L
    @Volatile private var rounds = 0
    @Volatile private var skipA11y = false
    @Volatile private var onTheWay = false
    @Volatile private var onTheWayAt = 0L
    /** 上一次因为「办不了 / 要等」停下的那一步；监视循环发现快照推出的下一步变了才重新走 */
    @Volatile private var pending: PairPlan.Next? = null
    /** 点「去配对」时 Familiar 在分屏 / 小窗里：设置开在它旁边（只有 Activity 上下文才问得出来，所以在 [start] 记下） */
    @Volatile private var multiWindow = false
    @Volatile private var wifiWaitSince = 0L
    @Volatile private var wirelessWriteFailed = false
    @Volatile private var developerWriteFailed = false
    @Volatile private var a11yWriteFailed = false
    private val advancing = kotlinx.coroutines.sync.Mutex()

    /** 流程记忆 + 快照里与时间有关的一项（Wi‑Fi 没连上等了多久） */
    private fun progress(s: PhoneSnapshot): PairPlan.Progress {
        val now = System.currentTimeMillis()
        if (s.wifi.known && s.wifi.value == WifiLink.NotConnected) { if (wifiWaitSince == 0L) wifiWaitSince = now } else wifiWaitSince = 0L
        return PairPlan.Progress(
            skipA11y, rounds,
            if (guide && openedAt > 0 && !s.paired) now - openedAt else 0,
            if (wifiWaitSince == 0L) 0 else now - wifiWaitSince,
            wirelessWriteFailed, developerWriteFailed, a11yWriteFailed,
        )
    }

    /** 界面每秒读一次：此刻在哪一步（给「为什么在这一步」的那句话用） */
    fun next(ctx: Context): PairPlan.Next = PhoneSnapshotReader.read(ctx).let { plannedNext(it, progress(it)) }

    /** 官方版（SystemGrantPolicy）的计划只引导用户去系统设置，不会给出「Familiar 直接写系统设置」那一步 */
    private fun plannedNext(snapshot: PhoneSnapshot, progress: PairPlan.Progress): PairPlan.Next =
        if (SystemGrantPolicy.userOnlySystemGrants) PairPlan.userManagedNext(snapshot, progress) else PairPlan.next(snapshot, progress)

    /** 这一刻取码走哪条路（[PairPlan.mode]）：只看快照和这次已经走了几回；前提没齐时界面另用 [next] 说原因 */
    fun mode(ctx: Context): PairPlan.Mode = PhoneSnapshotReader.read(ctx).let { PairPlan.modeOf(it, progress(it)) }

    /** 用户点「去配对」（或别处要配对）：读一份快照 → 能直接办的办、办不了的才引导到缺的那一页；之后手机状态变了自己接着走（[begin] 的监视循环 / 回到 Familiar 的 [resume]） */
    fun start(ctx: Context) {
        val app = ctx.applicationContext
        multiWindow = inMultiWindow(ctx)
        if (!onTheWay || System.currentTimeMillis() - onTheWayAt > WINDOW_MS) {
            rounds = 0; wifiWaitSince = 0L; wirelessWriteFailed = false; developerWriteFailed = false; a11yWriteFailed = false; pending = null
        }
        scope.launch { advance(app, foreground = true) }
    }

    /** 回到 Familiar：刚才被送去某一页的，状态变了就自动接着走，用户不用再点 */
    fun resume(ctx: Context) {
        multiWindow = inMultiWindow(ctx)
        if (onTheWay && !ShellChannel.paired(ctx) && !ShellChannel.running) scope.launch { advance(ctx.applicationContext, foreground = true) }
    }

    /** 按快照往下走，直到停在「引导 / 等 / 配对」上。直接办的失败了记下来（别再写），重新读快照换引导。 */
    private suspend fun advance(app: Context, foreground: Boolean) {
        if (!advancing.tryLock()) return
        try {
            repeat(8) {
                val s = PhoneSnapshotReader.read(app)
                val n = plannedNext(s, progress(s))
                Log.i(TAG, "plan ${describe(n)} wifi=${s.wifi.value}[${s.wifi.source}] dev=${s.developerOptions.value} wireless=${s.wirelessDebugging.value} secure=${s.canWriteSecure.value} a11y=${s.a11yOn.value}")
                when (n) {
                    PairPlan.Next.Done -> { pending = null; onTheWay = false; return }
                    is PairPlan.Next.Do -> if (SystemGrantPolicy.userOnlySystemGrants) return
                    else if (!execute(app, n.action)) when (n.action) {
                        PairPlan.Action.EnableDeveloperOptions -> developerWriteFailed = true
                        PairPlan.Action.TurnOnWirelessDebugging -> wirelessWriteFailed = true
                        PairPlan.Action.EnableAccessibility -> a11yWriteFailed = true
                    }
                    is PairPlan.Next.Guide -> { pending = n; if (foreground) markOnTheWay(); begin(app); goTo(app, n.page, n.why, foreground); return }
                    is PairPlan.Next.Wait -> { pending = n; if (foreground) markOnTheWay(); begin(app); return }
                    is PairPlan.Next.Pair -> { pending = null; pairStep(app, n.mode, foreground); return }
                }
            }
        } finally { advancing.unlock() }
    }

    private fun markOnTheWay() { if (!onTheWay) onTheWayAt = System.currentTimeMillis(); onTheWay = true }

    private fun describe(n: PairPlan.Next) = when (n) {
        PairPlan.Next.Done -> "done"
        is PairPlan.Next.Do -> "do ${n.action}"
        is PairPlan.Next.Guide -> "guide ${n.page} (${n.why})"
        is PairPlan.Next.Wait -> "wait (${n.why})"
        is PairPlan.Next.Pair -> "pair ${n.mode}"
    }

    /** 直接办：Familiar 自己写系统设置，写完回读确认。系统会把「没连 Wi‑Fi / 这个网络没被允许」时写的无线调试马上拨回去，所以要等一小会儿再读。 */
    private suspend fun execute(app: Context, a: PairPlan.Action): Boolean {
        if (SystemGrantPolicy.userOnlySystemGrants) return false
        val cr = app.contentResolver
        return when (a) {
            PairPlan.Action.EnableDeveloperOptions ->
                runCatching { android.provider.Settings.Global.putInt(cr, android.provider.Settings.Global.DEVELOPMENT_SETTINGS_ENABLED, 1) }.getOrDefault(false) &&
                    DeveloperSettings.developerOptions(cr)
            PairPlan.Action.TurnOnWirelessDebugging -> {
                if (!WirelessDebuggingRestore.turnOn(app)) return false
                var stayed = true
                repeat(SETTLE_READS) { delay(SETTLE_STEP_MS); if (!DeveloperSettings.wirelessDebugging(cr)) stayed = false }
                stayed
            }
            PairPlan.Action.EnableAccessibility -> dev.yoli.pam.accessibility.A11yGrant.enableSelf(app)
        }.also { Log.i(TAG, "do $a -> $it") }
    }

    private const val SETTLE_READS = 6
    private const val SETTLE_STEP_MS = 250L

    /** 前提齐了：按取码方式往下走（去无障碍 / 解锁 / 开着配对窗口） */
    private fun pairStep(app: Context, mode: PairPlan.Mode, foreground: Boolean) {
        when (mode) {
            PairPlan.Mode.Auto, PairPlan.Mode.CodeOnly -> { onTheWay = false; openWindow(app, foreground) }
            PairPlan.Mode.EnableA11y -> { markOnTheWay(); if (foreground) { rounds++; A11ySettings.open(app) } }
            PairPlan.Mode.Unlock -> {
                markOnTheWay()
                if (!foreground) return
                val page = PairPlan.unlockPage(rounds++)
                if (page == PairPlan.UnlockPage.Accessibility) A11ySettings.open(app) else runCatching {
                    app.startActivity(Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS, android.net.Uri.parse("package:${app.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                }
            }
        }
    }

    /** 引导页的 Intent 候选（第一个打不开退下一个）。总开关关着才用 Wi‑Fi 浮层，只是没连上去 Wi‑Fi 列表。 */
    fun intentsFor(page: PairPlan.Page): List<Intent> = when (page) {
        PairPlan.Page.AboutPhone -> DeveloperSettings.aboutPhone()
        PairPlan.Page.WifiPanel -> (if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) listOf(Intent(android.provider.Settings.Panel.ACTION_INTERNET_CONNECTIVITY)) else emptyList()) + DeveloperSettings.wifiPage()
        PairPlan.Page.WifiList -> DeveloperSettings.wifiPage()
        PairPlan.Page.WirelessDebugging -> DeveloperSettings.wirelessDebuggingPage()
    }

    /** 去 [page]。前台（用户刚点的）直接开，Familiar 在分屏里就开在旁边；后台（状态自己变了、接着走）后台起界面可能被系统拦，所以同时发一条点了直达的通知 */
    private fun goTo(app: Context, page: PairPlan.Page, why: PairPlan.Why?, foreground: Boolean) {
        val adjacent = if (multiWindow) Intent.FLAG_ACTIVITY_LAUNCH_ADJACENT else 0
        val intents = intentsFor(page)
        val shown = intents.firstOrNull { i -> runCatching { app.startActivity(Intent(i).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or adjacent)) }.isSuccess }
        if (!foreground) notifyNext(app, shown ?: intents.first(), why)
    }

    private fun notifyNext(app: Context, page: Intent, why: PairPlan.Why?) {
        val text = app.getString(whyText(why))
        val open = PendingIntent.getActivity(app, 3, Intent(page).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = Notification.Builder(app, ensureChannel(app)).setSmallIcon(R.drawable.ic_stat).setCategory(Notification.CATEGORY_STATUS)
            .setContentTitle(app.getString(R.string.pair_notify_next_title)).setContentText(text).setStyle(Notification.BigTextStyle().bigText(text))
            .setContentIntent(open).setAutoCancel(true).setTimeoutAfter(WINDOW_MS).build()
        runCatching { app.getSystemService(NotificationManager::class.java).notify(ID + 2, n) }
    }

    /** 每个原因一句话 */
    fun whyText(why: PairPlan.Why?): Int = when (why) {
        PairPlan.Why.DeveloperOff -> SystemGrantPolicy.grantText(R.string.pair_why_dev_off)
        PairPlan.Why.DeveloperWriteRefused -> R.string.pair_why_dev_refused
        PairPlan.Why.WifiRadioOff -> SystemGrantPolicy.grantText(R.string.pair_why_wifi_radio_off)
        PairPlan.Why.WifiNotConnected -> SystemGrantPolicy.grantText(R.string.pair_why_wifi_not_connected)
        PairPlan.Why.WifiReconnecting -> R.string.pair_why_wifi_reconnecting
        PairPlan.Why.WirelessOff, PairPlan.Why.WirelessNoPermission -> SystemGrantPolicy.grantText(R.string.pair_why_wireless_no_perm)
        PairPlan.Why.WirelessNotAllowedHere -> R.string.pair_why_wireless_not_allowed
        null -> R.string.pair_notify_dev_on_text
    }

    /** 用户选了「不开无障碍」：只填 6 位码 */
    fun skipAccessibility(ctx: Context) {
        skipA11y = true
        start(ctx)
    }

    /** Familiar 此刻在分屏 / 小窗里：系统设置要开在它旁边，页内输入框一直看得见 */
    fun inMultiWindow(ctx: Context): Boolean = generateSequence(ctx) { (it as? android.content.ContextWrapper)?.baseContext }
        .filterIsInstance<android.app.Activity>().firstOrNull()?.isInMultiWindowMode == true

    private fun cancelDevOn(ctx: Context) = runCatching { ctx.getSystemService(NotificationManager::class.java).cancel(ID + 2) }

    @Synchronized
    fun end(ctx: Context) {
        watch?.cancel()
        watch = null
        cancel(ctx)
    }

    /** 通知里填的码。不是 6 位数字就原地提示重填；对的话马上换成「正在配对」。返回这次配对的 Job。 */
    fun submit(ctx: Context, raw: String, port: Int?): Job? {
        val app = ctx.applicationContext
        if (ShellChannel.normalizeCode(raw) == null) {
            lastError = app.getString(R.string.pair_notify_code_invalid)
            PairInput.set(PairInput.State.Failed(lastError!!))
            show(app, Notice.EnterCode(port ?: foundPort, lastError))
            return null
        }
        working = true
        PairInput.set(PairInput.State.Working)
        show(app, Notice.Working)
        return scope.launch {
            val err = try { ShellChannel.pair(app, raw, port ?: foundPort) } finally { working = false }
            lastError = err
            PairInput.set(if (err == null) PairInput.State.Done else PairInput.State.Failed(err))
            show(app, if (err == null) Notice.Done else Notice.EnterCode(foundPort, err))
        }
    }

    /** Familiar 的无障碍开着时，从系统设置的配对窗口上读配对码和端口（同一个窗口里的才算）；读到的码不写日志。 */
    private fun readFromScreen(ctx: Context): Pair<String, Int?>? {
        val svc = PamAccessibilityService.get() ?: return null
        val settings = Intent(android.provider.Settings.ACTION_SETTINGS).resolveActivity(ctx.packageManager)?.packageName ?: return null
        for (w in runCatching { svc.windows }.getOrNull().orEmpty()) {
            val root = runCatching { w.root }.getOrNull() ?: continue
            if (root.packageName?.toString() != settings) continue
            val r = PairingScreen.read(texts(root))
            val code = r.code ?: continue
            if (r.port == null && foundPort == null) continue
            return code to r.port
        }
        return null
    }

    private fun texts(root: AccessibilityNodeInfo): List<String> {
        val out = mutableListOf<String>()
        val queue = ArrayDeque(listOf(root))
        var seen = 0
        while (queue.isNotEmpty() && seen++ < MAX_NODES) {
            val n = queue.removeFirst()
            n.text?.toString()?.takeIf { it.isNotBlank() }?.let(out::add)
            for (i in 0 until n.childCount) n.getChild(i)?.let(queue::add)
        }
        return out
    }

    private fun ensureChannel(ctx: Context): String {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, ctx.getString(R.string.pair_channel), NotificationManager.IMPORTANCE_HIGH).apply {
                enableVibration(true)
                setShowBadge(false)
            })
        }
        return CHANNEL
    }

    private fun show(ctx: Context, notice: Notice) {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        val open = PendingIntent.getActivity(ctx, 0, Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val b = Notification.Builder(ctx, ensureChannel(ctx)).setSmallIcon(R.drawable.ic_stat).setCategory(Notification.CATEGORY_STATUS).setContentIntent(open)
        when (notice) {
            is Notice.EnterCode -> {
                val input = RemoteInput.Builder(KEY_CODE).setLabel(ctx.getString(R.string.pair_notify_input)).setAllowFreeFormInput(true).build()
                // RemoteInput 要往 Intent 里填结果，必须是可变的
                val reply = PendingIntent.getBroadcast(ctx, 1,
                    Intent(ctx, PairingCodeReceiver::class.java).apply { notice.port?.let { putExtra(EXTRA_PORT, it) } },
                    PendingIntent.FLAG_MUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
                val action = Notification.Action.Builder(null, ctx.getString(R.string.pair_notify_action), reply)
                    .addRemoteInput(input).setAllowGeneratedReplies(false).setSemanticAction(Notification.Action.SEMANTIC_ACTION_REPLY)
                // 锁着屏也能直接填，不先要求解锁
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) action.setAuthenticationRequired(false)
                val text = notice.error ?: ctx.getString(R.string.pair_notify_enter_text)
                b.setContentTitle(ctx.getString(R.string.pair_notify_enter_title)).setContentText(text).setStyle(Notification.BigTextStyle().bigText(text))
                    .setOngoing(true).setOnlyAlertOnce(notice.quiet).setTimeoutAfter(WINDOW_MS).addAction(action.build())
                if (notice.port != null) b.setSubText(ctx.getString(R.string.pair_notify_window_found))
                // 静静备好的那个：放进通知栏，不响不弹
                if (notice.quiet) b.setGroup("pairing_quiet").setGroupAlertBehavior(Notification.GROUP_ALERT_SUMMARY)
            }
            Notice.Working -> b.setContentTitle(ctx.getString(R.string.pair_notify_working)).setOngoing(true).setOnlyAlertOnce(true).setProgress(0, 0, true)
            Notice.Done -> b.setContentTitle(ctx.getString(R.string.pair_notify_done_title)).setContentText(ctx.getString(R.string.pair_notify_done_text))
                .setAutoCancel(true).setOnlyAlertOnce(true).setTimeoutAfter(DONE_TIMEOUT_MS)
        }
        // 没允许通知时系统会丢掉它；引导页在配对这一步先请用户允许
        runCatching { nm.notify(ID, b.build()) }.onFailure { Log.w(TAG, "pairing notification not posted", it) }
    }

    private fun cancel(ctx: Context) {
        ctx.getSystemService(NotificationManager::class.java).cancel(ID)
    }
}

/**
 * 通知输入框的落点。系统可能冻结后台的 Familiar：收到广播时先解冻它，广播一结束又可能马上冻住，配对停在半路。
 * 所以等配对做完（或最多 [HOLD_MS]）再结束广播。
 */
class PairingCodeReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val code = RemoteInput.getResultsFromIntent(intent)?.getCharSequence(PairingFlow.KEY_CODE)?.toString() ?: return
        val port = intent.getIntExtra(PairingFlow.EXTRA_PORT, -1).takeIf { it > 0 }
        val job = PairingFlow.submit(context, code, port) ?: return
        val pending = goAsync()
        PairingFlow.scope.launch {
            try { withTimeoutOrNull(HOLD_MS) { job.join() } } finally { pending.finish() }
        }
    }

    private companion object {
        /** 广播最短 10 秒不结束就算无响应，留余量 */
        const val HOLD_MS = 8_000L
    }
}

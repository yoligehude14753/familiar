// 前台服务：承载与 Core 的 WS 长连接（照搬 Muse NodeCommandService + FBNS 长连接合一，design.md §10.2）。
// 启动被系统拦截（Android 12+ 后台启动 FGS 限制）时降级到 WorkManager（KeepAliveWorker）。
package dev.yoli.pam.service

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.app.ActivityManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.os.IBinder
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import dev.yoli.pam.App
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.diag.CrashGuard
import dev.yoli.pam.net.ConnState
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import dev.yoli.pam.ui.CONN_QUIET_MS
import dev.yoli.pam.ui.connStatusText
import dev.yoli.pam.ui.connUnreachable

class CoreService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var netCb: ConnectivityManager.NetworkCallback? = null
    private var wirelessObs: android.database.ContentObserver? = null
    private var tzRx: android.content.BroadcastReceiver? = null
    private var fgOk = true
    private var shown = "" // 常驻通知现在显示的那句：重申前台时原样带上，不把文案改回去

    override fun onBind(intent: Intent?): IBinder? = null

    private var safe = false

    override fun onCreate() {
        super.onCreate()
        // 崩溃频发安全模式（diag/CrashGuard.kt）：不碰 Graph，只用一条临时通知满足前台化时限，onStartCommand 里立即退出
        if (CrashGuard.safeMode) {
            safe = true
            AppLog.w("Service", "安全模式：前台服务不启动连接")
            CrashGuard.notifyBlocked(this)
            runCatching {
                ServiceCompat.startForeground(this, Notifier.ID_CONN, Notifier.safeModeStub(this), ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
            }
            return
        }
        running = true
        val g = App.graph
        // 被系统拦（Android 14+ 后台启动 / 类型不符 / ROM 不认通知按钮豁免）时不崩：交给 WorkManager 保活。
        // 没进前台的服务只是普通后台服务，系统约 1 分钟内就会回收，所以手上的通知按钮动作转给加急 Worker，服务立即 stopSelf（§3.2 f）。
        // 不会再被判“没及时前台化”：AOSP ActiveServices.setServiceForegroundInnerLocked 在后台启动限制、app op、权限这些检查抛异常之前
        // 已经清掉 fgRequired 并取消前台化超时，之后 stopSelf 走 bringDown 不会再发 SERVICE_FOREGROUND_CRASH_MSG。
        // 先于清除的只有通知为空、类型不是清单类型的子集，这里固定传清单里的 specialUse 和非空通知，碰不到（读 AOSP main 源码，未真机实测）
        shown = tr(R.string.connecting)
        fgOk = enterForeground(shown)
        AppLog.i("Service", "前台服务创建 foreground=$fgOk bgRestricted=${bgRestricted()}")
        if (!fgOk) KeepAliveWorker.enqueueNow(this)
        scope.launch {
            // 鉴权失败也不停服务：CoreClient 按退避继续自动登录，常驻通知显示「暂时连不上 Familiar，正在重试。」（§3.2 e）
            // 文案同横幅（chat-status §12，门槛在 ui/ConnBanner.kt）：断开的头几秒通知不动（多数重连在这之内完成），之后写「正在重新连接…」，
            // 够得上「连不上」才写「暂时连不上 Familiar，正在重试。」。「等了多久」从 CoreClient.downSince 算（回前台 / 网络恢复时重新起算）
            var everUp = false
            var since = System.currentTimeMillis()
            var wasUp = false
            g.client.state.collectLatest { s ->
                val up = s is ConnState.Connected
                if (up) everUp = true
                if (wasUp != up) { AppLog.i("Conn", "${if (up) "已连上" else "断开"} 上一状态持续 ${System.currentTimeMillis() - since} ms：$s"); since = System.currentTimeMillis() }
                wasUp = up
                if (up || s is ConnState.Removed || s is ConnState.Outdated || s is ConnState.WrongCore) { show(describe(s, 0, everUp)); return@collectLatest }
                // 状态没变也要到点改文案（新状态到来时 collectLatest 取消这次等待）；从没连上过的不用安静期，直接写「正在连接…」
                while (true) {
                    val waited = System.currentTimeMillis() - g.client.downSince.value
                    if (!everUp || waited >= CONN_QUIET_MS) describe(s, waited, everUp).let { if (it != shown) show(it) }
                    if (connUnreachable(s, waited)) break
                    delay(1000)
                }
            }
        }
        scope.launch { // 系统撤掉前台状态时应用收不到任何回调：隔一会儿自己看一眼，掉了就补回来
            var lost = false
            while (true) {
                delay(FG_CHECK_MS)
                runCatching { dev.yoli.pam.hands.shell.ShellChannel.kick(this@CoreService) } // 助手不在（升级、被清理、重启、拔线）就自己连回来
                if (!fgOk || isForegroundNow() != false) { lost = false; continue }
                val back = enterForeground(shown) && isForegroundNow() != false
                if (!lost || back) AppLog.w("Service", "前台状态被系统撤掉 bgRestricted=${bgRestricted()}，重申${if (back) "成功" else "没成，下一轮再试"}")
                lost = !back
            }
        }
        PermWatch.run(scope, applicationContext)
        val cm = getSystemService(ConnectivityManager::class.java)
        netCb = object : ConnectivityManager.NetworkCallback() {
            private var current: Network? = null
            /** 默认网络上一次回调里是否「已验证能上外网」、本机 IPv4 地址（[ConnTimings.kickOnValidated] / [ConnTimings.addressChanged]）；换网络时清空 */
            private var validated: Boolean? = null
            private var addrs: List<String>? = null
            override fun onAvailable(network: Network) {
                val prev = current
                current = network
                val changed = prev != null && prev != network
                if (prev != network) {
                    validated = null; addrs = null
                    AppLog.i("Net", "默认网络可用${if (prev != null) "（换了网络）" else ""}")
                    dev.yoli.pam.net.AuthApi.stats.clear() // 换了网络：上一个网络里各入口的好坏（如出门前的局域网）和「最近连上的那条入口」都作废，重新量
                }
                when {
                    // 默认网络换了（Wi-Fi↔4G）：正在连的尝试绑在旧网络上，掐掉；连着的旧连接多半已半开，直接走新网络重连，hello 带 last_seq 补推（docs/archive/network-optimization.md §2.4）
                    changed -> g.client.networkChanged()
                    g.client.state.value !is ConnState.Connected -> g.client.reconnectNow()
                }
            }
            // 网络刚通过验证（Wi-Fi 认证完、蜂窝数据恢复、VPN 起来）：这一刻才是能通的时候，没连着就掐掉卡着的尝试马上重连一次
            override fun onCapabilitiesChanged(network: Network, caps: android.net.NetworkCapabilities) {
                if (network != current) return
                val v = caps.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_VALIDATED)
                val kick = dev.yoli.pam.net.ConnTimings.kickOnValidated(validated, v, g.client.state.value is ConnState.Connected)
                validated = v
                if (kick) { AppLog.i("Net", "网络刚通过验证，马上重连一次"); g.client.networkChanged() }
            }
            // 本机 IPv4 地址变了（DHCP 换址、Wi-Fi 重连到别的子网）：旧连接的源地址没了，「最近连上的入口」也没有依据
            override fun onLinkPropertiesChanged(network: Network, lp: android.net.LinkProperties) {
                if (network != current) return
                val now = lp.linkAddresses.mapNotNull { (it.address as? java.net.Inet4Address)?.hostAddress }.sorted()
                val changed = dev.yoli.pam.net.ConnTimings.addressChanged(addrs, now)
                addrs = now
                if (changed) { AppLog.i("Net", "本机地址变了"); dev.yoli.pam.net.AuthApi.stats.clear(); g.client.networkChanged() }
            }
            override fun onLost(network: Network) { if (network == current) { AppLog.i("Net", "默认网络断开"); g.client.probeNow() } }
        }.also { cm.registerDefaultNetworkCallback(it) }
        // 无线调试开关变了（被关掉、被打开）：助手不在就马上连一次（连不上时 recover 里按用户开关和 3 次上限替用户再打开），不等下一个整分钟
        wirelessObs = object : android.database.ContentObserver(android.os.Handler(android.os.Looper.getMainLooper())) {
            override fun onChange(selfChange: Boolean) {
                val on = dev.yoli.pam.hands.shell.DeveloperSettings.wirelessDebugging(contentResolver)
                dev.yoli.pam.hands.shell.ShellChannel.onWirelessChanged(applicationContext)
                val kick = dev.yoli.pam.hands.shell.ShellRecovery.reconnectOnWirelessChange(
                    dev.yoli.pam.hands.shell.ShellChannel.running, dev.yoli.pam.hands.shell.ShellChannel.paired(applicationContext),
                    dev.yoli.pam.hands.shell.ShellChannel.canProbe(applicationContext))
                AppLog.i("Shell", "无线调试开关变了：现在${if (on) "开" else "关"}，${if (kick) "助手不在，马上重连" else "不用动"}")
                if (kick) runCatching { dev.yoli.pam.hands.shell.ShellChannel.kick(this@CoreService) }
            }
        }.also { runCatching { contentResolver.registerContentObserver(dev.yoli.pam.hands.shell.DeveloperSettings.wirelessDebuggingUri, false, it) } }
        // 系统时区变了（落地换了时区、手动改了）：马上报给 Core，「每天几点」的任务和安静时段跟着当地走，不等下次重连（R3-29）
        tzRx = object : android.content.BroadcastReceiver() {
            override fun onReceive(c: Context, i: Intent) {
                val tz = runCatching { java.util.TimeZone.getDefault().id }.getOrNull() ?: return
                if (g.client.state.value !is ConnState.Connected) return // 没连着：重连的 hello 会带上
                scope.launch { runCatching { g.client.request("device.timezone", kotlinx.serialization.json.buildJsonObject { put("tz", kotlinx.serialization.json.JsonPrimitive(tz)) }) } }
            }
        }.also { ContextCompat.registerReceiver(this, it, android.content.IntentFilter(Intent.ACTION_TIMEZONE_CHANGED), ContextCompat.RECEIVER_NOT_EXPORTED) }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (safe) {
            runCatching { ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE) }
            stopSelf(startId)
            return START_NOT_STICKY
        }
        // 每次被叫起都重申前台。服务活着不等于还在前台：系统会不通知应用就把前台状态撤掉（小米电量管理把应用标成后台受限后
        // ActiveServices.updateForegroundApps 直接降级）。2026-11-11 14:18 真机崩溃就是这样——服务已被降级，MainActivity 用 startForegroundService
        // 叫它，这里没再 startForeground，30 秒后被判 ForegroundServiceDidNotStartInTimeException。重申失败不退服务：它多半还在前台。
        if (enterForeground(shown)) fgOk = true
        else if (fgOk) AppLog.w("Service", "重申前台没成 bgRestricted=${bgRestricted()}")
        App.graph.client.start()
        // 通知按钮转交来的回复 / 审批（§3.2 f）：在服务自己的协程里执行
        val act = intent?.action == NotificationActionReceiver.ACTION_REPLY
        if (!fgOk) { // 没进前台：动作交给加急 Worker，服务马上退，不常驻、不带着动作长跑
            if (act) NotificationActionWorker.enqueueOrFail(this, intent!!)
            stopSelf(startId)
            return START_NOT_STICKY
        }
        if (act) scope.launch { App.graph.actions.run(intent!!) }
        return START_STICKY
    }

    /**
     * 用户从最近任务里划掉 App：部分 ROM 会把前台服务降成普通后台服务、约一分钟后回收，START_STICKY 重拉又慢又不带通知。
     * 按当前连接状态重新 startForeground 一次，并让保活 Worker 立刻排一次兜底（思路出自 nanoMuse AgentForegroundService.onTaskRemoved）。
     */
    override fun onTaskRemoved(rootIntent: Intent?) {
        super.onTaskRemoved(rootIntent)
        if (safe) return
        AppLog.i("Service", "任务被划掉，重新前台化")
        if (fgOk) runCatching {
            val g = App.graph
            ServiceCompat.startForeground(this, Notifier.ID_CONN, g.notifier.connection(describe(g.client.state.value)),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        }.onFailure { AppLog.w("Service", "划掉后重新前台化失败", it) }
        KeepAliveWorker.enqueueNow(this)
    }

    private fun show(text: String) { shown = text; App.graph.notifier.updateConnection(text) }

    /** 进前台 / 重申前台。固定传清单里的 specialUse 和非空通知：这两样对了，系统在做其余检查之前就撤掉「限时前台化」的计时，之后成不成都不会被判崩。 */
    private fun enterForeground(text: String): Boolean = runCatching {
        ServiceCompat.startForeground(this, Notifier.ID_CONN, App.graph.notifier.connection(text), ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
    }.isSuccess

    /** 系统眼里这个服务现在是不是前台（自己的服务查得到）；查不到返回 null，按「还在」处理 */
    @Suppress("DEPRECATION")
    private fun isForegroundNow(): Boolean? = runCatching {
        getSystemService(ActivityManager::class.java).getRunningServices(Int.MAX_VALUE)
            .firstOrNull { it.service.className == CoreService::class.java.name }?.foreground
    }.getOrNull()

    /** 系统是否把 Familiar 标成「后台受限」（受限时不在前台就进不了前台服务，已有的也会被降级）；只用来写日志 */
    private fun bgRestricted(): Boolean? = runCatching { getSystemService(ActivityManager::class.java).isBackgroundRestricted }.getOrNull()

    override fun onDestroy() {
        if (!safe) AppLog.i("Service", "前台服务销毁")
        running = false
        netCb?.let { runCatching { getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(it) } }
        tzRx?.let { runCatching { unregisterReceiver(it) } }
        wirelessObs?.let { runCatching { contentResolver.unregisterContentObserver(it) } }
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        @Volatile var running = false
        private const val FG_CHECK_MS = 60_000L

        /** 常驻通知正文（chat-status §12，与横幅同一组；§12 晚于 onboarding-empty §8.6，以它为准）：不写 coreId、重试次数、原始报错。
         *  waitedMs：这次断开 / 连接已经等了多久；everUp：服务启动后连上过没有（没连上过写「正在连接…」）。 */
        fun describe(s: ConnState, waitedMs: Long = 0, everUp: Boolean = true): String = when (s) {
            is ConnState.Connected -> tr(R.string.fgs_running)
            ConnState.Removed -> tr(R.string.device_removed_title)
            is ConnState.Outdated -> tr(if (s.side == "core") R.string.ci_outdated_core_title else R.string.ci_outdated_app_title)
            is ConnState.WrongCore -> tr(R.string.wrong_core_title)
            else -> connStatusText(s, waitedMs, everUp) ?: tr(R.string.connecting)
        }

        /** 拉起前台服务；被系统拦截就交给 WorkManager。返回是否成功启动 FGS。 */
        fun start(ctx: Context): Boolean = try {
            launch(ctx, Intent(ctx, CoreService::class.java))
            true
        } catch (e: Exception) {
            // ForegroundServiceStartNotAllowedException（API 31+）等
            KeepAliveWorker.enqueueNow(ctx)
            false
        }

        /**
         * 把 intent 交给服务。服务已经在跑就用普通 startService：不背「限时内必须 startForeground」的约定，
         * 进程这时被系统冻住、过了时限才醒也不会被判崩；onStartCommand 里照样重申前台。没在跑（或普通启动被后台限制拦了）才用 startForegroundService。
         */
        fun launch(ctx: Context, intent: Intent) {
            if (running && runCatching { ctx.startService(intent) }.getOrNull() != null) return
            ContextCompat.startForegroundService(ctx, intent)
        }

        fun stop(ctx: Context) {
            ctx.stopService(Intent(ctx, CoreService::class.java))
        }
    }
}

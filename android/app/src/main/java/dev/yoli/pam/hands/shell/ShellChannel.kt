// 手机操作的 shell 通道（照 Mika 的「内置手机助手」：setup/BuiltinShellManager.kt + core/shell/BuiltinShellEngine.kt 的流程，状态机缩成一条直线）：
// 配对（无线调试的配对码，adb/AdbPairing）→ 连本机 adbd（adb/AdbConnectPort：上次的端口、系统属性、mDNS、扫本机）→ exec 起助手进程
// （app_process 跑 dev.yoli.pam.shell.HelperMain，uid 2000）→ 助手经 HelperHandoffProvider 把 IPamShell 交回来（HelperHub.offer 核对
// shell 身份、一次性口令、APK、签名）。助手常驻，Familiar 进程重启后它自己重新交接；手机重启后要重新连一次（无线调试被系统关掉时，
// 有 WRITE_SECURE_SETTINGS 就自己打开，止损照 Mika WirelessDebuggingAutoOn）。配对过就不需要任何电脑：助手不在时前台服务每分钟、连上 Wi-Fi 时各 kick 一次。测试机上 adb 已授权时，电脑跑 UsbStartScript 写的脚本起的是同一个助手，不用配对。
// 拿到 shell 后顺带：自授 WRITE_SECURE_SETTINGS（之后 A11yGrant 自己开无障碍、自己开无线调试），授不了就直接用 shell 写无障碍列表；
// 摘掉无障碍悬浮按钮；再把其余系统授权一次开齐（ShellGrants.kt）。
// 被清理 / 强停后自己回来（照 Mika，规则在 HelperRestore.kt）：助手不在时退避重连；把「被杀后拉我起来」交给助手；无障碍没绑定时去掉再加回。
// 有 shell → 手机任务走副屏（hands/display/AgentScreen）；没有 → 退回前台无障碍（hands/mika/ScreenReader）。
// 纯逻辑（状态文字、授权命令）测试：android/app/src/test/java/dev/yoli/pam/hands/shell/ShellChannelTest.kt
package dev.yoli.pam.hands.shell

import android.annotation.SuppressLint
import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.Build
import android.os.Process
import android.provider.Settings
import android.util.Log
import dev.yoli.pam.R
import dev.yoli.pam.SystemGrantPolicy
import dev.yoli.pam.accessibility.A11yGrant
import dev.yoli.pam.adb.AdbConnectPort
import dev.yoli.pam.adb.AdbConnection
import dev.yoli.pam.adb.AdbConnectionException
import dev.yoli.pam.adb.AdbKeyUnreadableException
import dev.yoli.pam.adb.AdbPairPort
import dev.yoli.pam.adb.AdbPairing
import dev.yoli.pam.adb.AdbPairingException
import dev.yoli.pam.adb.AdbServiceTypes
import dev.yoli.pam.adb.LocalPortScan
import dev.yoli.pam.adb.NioPortScanner
import dev.yoli.pam.adb.PortCache
import dev.yoli.pam.node.PermGuide
import dev.yoli.pam.shell.IPamShell
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.File
import java.net.Inet4Address

object ShellChannel {
    /** 内置助手从安卓 12 起可用（TLS 导出密钥、AttributionSource 都是 API 31 的）。 */
    const val MIN_SDK = 31
    private const val TAG = "PamShellChannel"
    private const val PREFS = "builtin_shell"
    private const val TLS_PORT_PROPERTY = "service.adb.tls.port"
    private const val USB_STARTED = "usb_started"
    private const val PORT_RANGE_FILE = "/proc/sys/net/ipv4/ip_local_port_range"
    private const val HANDOFF_WAIT_MS = 15_000L
    private const val LOCALHOST = AdbConnectPort.LOCALHOST

    enum class State { Unsupported, NotPaired, WirelessOff, Connecting, Running, Failed }

    /** [detail]：Failed 时给人看的一句原因；[rePair]：要重新配对（设备不认这把钥匙了）。 */
    data class Status(val state: State, val detail: String? = null, val rePair: Boolean = false)

    /** 自授权的结果：[writeSecure] 拿到了 WRITE_SECURE_SETTINGS；[accessibility] 无障碍开着；[note] 没成时的操作提示。 */
    data class Grant(val writeSecure: Boolean, val accessibility: Boolean, val note: String? = null)

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val lock = Mutex()
    private val _status = MutableStateFlow(Status(State.NotPaired))
    val status: StateFlow<Status> = _status.asStateFlow()
    private val _grant = MutableStateFlow<Grant?>(null)
    /** 最近一次拿到 shell 后自授权的结果；还没拿到过 shell 为 null。 */
    val grant: StateFlow<Grant?> = _grant.asStateFlow()

    @Volatile private var hubRef: HelperHub? = null
    @Volatile private var usb: UsbStartScript? = null
    @Volatile private var started = false

    fun hub(ctx: Context): HelperHub = hubRef ?: synchronized(this) { hubRef ?: HelperHub(ctx.applicationContext).also { hubRef = it } }

    /** 现在手里的 shell；没有为 null（不会去连）。 */
    fun shellOrNull(): IPamShell? = hubRef?.shell?.value

    val running: Boolean get() = shellOrNull() != null

    fun supported(): Boolean = Build.VERSION.SDK_INT >= MIN_SDK

    private fun prefs(ctx: Context) = ctx.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun paired(ctx: Context): Boolean = supported() && prefs(ctx).getBoolean("paired", false)

    /** 电脑上起助手的那条命令（测试机 / 不想配对的用户）。 */
    fun usbCommand(ctx: Context): String = usbScript(ctx).command()

    private fun usbScript(ctx: Context): UsbStartScript = usb ?: synchronized(this) { usb ?: UsbStartScript(ctx.applicationContext, hub(ctx)).also { usb = it } }

    /** App 启动时调：跟着助手在不在更新状态、写「用电脑启动」脚本；配对过就在后台把助手连回来。 */
    fun start(ctx: Context) {
        if (!supported()) { _status.value = Status(State.Unsupported); return }
        synchronized(this) { if (started) return; started = true }
        startedAt = android.os.SystemClock.elapsedRealtime()
        val app = ctx.applicationContext
        val h = hub(app)
        usbScript(app).start()
        _status.value = idle(app)
        watchWifi(app)
        scope.launch {
            h.shell.collect { sh ->
                if (sh != null) {
                    _status.value = Status(State.Running)
                    lostWhileRunning = false
                    if (!paired(app)) prefs(app).edit().putBoolean(USB_STARTED, true).apply() // 没配对却有助手：是电脑起的，记下，掉了好说清原因
                    if (SystemGrantPolicy.userOnlySystemGrants) {
                        // 官方版：助手连上只读授权状态，不自授、不替用户开
                        _grant.value = Grant(A11yGrant.canWriteSecure(app), PermGuide.a11yEnabled(app), null)
                    } else {
                        autoOn.reset(); toldBlocked = false // 助手起来了：自动开无线调试从头算（照 Mika）
                        // 刚打开无限制模式、等着配对的：这一轮清单全做、做完出结果（UnrestrictedGrant）；平时只补还没替用户开过的
                        grantAll(app, sh, everything = UnrestrictedGrant.awaitingPair(app))
                        runCatching { UnrestrictedGrant.onShellGranted(app, sh) }.onFailure { Log.w(TAG, "unrestricted result failed", it) }
                    }
                    sendRestoreWish(app)
                    // 无障碍在系统列表里却没绑定（进程被杀后系统当它崩溃了）：去掉再加回；官方版 repairIfUnbound 内部直接返回
                    if (SystemGrantPolicy.appMayChangeSystemGrants) runCatching { A11yGrant.repairIfUnbound(app, sh) }
                    onReady?.invoke()
                } else if (_status.value.state == State.Running) {
                    lostWhileRunning = true
                    _status.value = idle(app)
                    scope.launch { recover(app) } // 助手没了（拔 USB、adbd 重启会带走所有 shell 身份的进程）：退避重连
                }
            }
        }
        scope.launch { reconnect(app) }
    }

    private suspend fun reconnect(app: Context) = if (paired(app)) recover(app) else probe(app)

    /** 没记「配对过」但手里有钥匙、无线调试开着：试一次真连接，连上就补记（见 [ShellRecovery.probeUnmarked]） */
    fun canProbe(ctx: Context): Boolean {
        val app = ctx.applicationContext
        if (!supported() || running) return false
        return ShellRecovery.probeUnmarked(
            paired(app), runCatching { AndroidAdb.hasKey(app) }.getOrDefault(false), wifiConnected(app), wirelessDebugging(app),
            prefs(app).getLong(PROBE_FAILED_AT, 0L), System.currentTimeMillis(),
        )
    }

    private suspend fun probe(app: Context) {
        if (!canProbe(app) || !recovering.compareAndSet(false, true)) return
        try {
            val grace = HANDOFF_GRACE_MS - (android.os.SystemClock.elapsedRealtime() - startedAt)
            if (grace > 0) delay(grace)
            if (!running) ensure(app)
        } finally { recovering.set(false) }
    }

    private const val PROBE_FAILED_AT = "probe_failed_at"

    /** 无线调试开关变了：上次试连没成的记录作废，下一次 [kick] 重新试 */
    fun onWirelessChanged(ctx: Context) { prefs(ctx).edit().remove(PROBE_FAILED_AT).apply() }

    /** 助手是在运行中掉线的（不是 Familiar 刚启动就没连上）：断 Wi-Fi 的提醒只在这种情况发 */
    @Volatile private var lostWhileRunning = false
    private val recovering = java.util.concurrent.atomic.AtomicBoolean(false)
    @Volatile private var startedAt = 0L
    /** Familiar 刚启动时先等这么久：还活着的助手会自己来交接（Familiar 被清理后重启、强停后被助手拉起），不另起一个（照 Mika BuiltinShellEngine） */
    private const val HANDOFF_GRACE_MS = 3_000L

    /** 配对过、助手不在：按 0、2、4、8、16 秒退避重连 5 次（照 Mika RecoveryPolicy）；要重新配对、无线调试关着又开不了的不再试 */
    private suspend fun recover(app: Context) {
        if (!paired(app) || !recovering.compareAndSet(false, true)) return
        try {
            val grace = HANDOFF_GRACE_MS - (android.os.SystemClock.elapsedRealtime() - startedAt)
            if (grace > 0) delay(grace)
            for (attempt in 0 until ShellRecovery.MAX_ATTEMPTS) {
                delay(ShellRecovery.backoffMs(attempt))
                if (running || !paired(app)) return
                if (ensure(app) != null) return
                val st = _status.value
                val canTurnOnWireless = SystemGrantPolicy.appMayChangeSystemGrants && A11yGrant.canWriteSecure(app)
                if (!ShellRecovery.worthRetrying(st.rePair, st.state == State.WirelessOff, canTurnOnWireless, offWifiNow(app))) return
            }
        } finally { recovering.set(false) }
    }

    /** 把「被杀后把我拉起来」交给助手（HelperRestore.kt）；无障碍开关变了（用户亲手关 / 重新开）时也要再交一次 */
    fun sendRestoreWish(ctx: Context) {
        val sh = shellOrNull() ?: return
        runCatching {
            // 官方版只托付「被杀后拉我起来」，不托付写回无障碍
            val wish = if (SystemGrantPolicy.userOnlySystemGrants) RestoreWish.REVIVE
            else RestoreWish.flags(A11yGrant.declined(ctx), dev.yoli.pam.accessibility.AccessibilityRecovery.isListed(ctx))
            sh.setRestoreWish(wish)
        }.onFailure { Log.w(TAG, "cannot hand the restore wish to the helper: ${it.message}") }
    }

    /** 拿到 shell、自授权做完后调一次（App 用它重报权限）。 */
    @Volatile var onReady: (() -> Unit)? = null

    private fun idle(ctx: Context): Status = when {
        ShellRecovery.lostWithoutPairing(paired(ctx), prefs(ctx).getBoolean(USB_STARTED, false)) ->
            Status(State.Failed, ctx.getString(R.string.phone_helper_usb_lost))
        !paired(ctx) -> Status(State.NotPaired)
        offWifiNow(ctx) -> offWifiStatus(ctx)
        wirelessDebugging(ctx) == false -> Status(State.WirelessOff)
        else -> Status(State.Failed, ctx.getString(R.string.phone_helper_stopped))
    }

    /** 没连 Wi-Fi、无线调试明确关着：系统此时不让开无线调试，助手起不来（读不到无线调试开关不下结论） */
    private fun offWifiNow(ctx: Context): Boolean = ShellRecovery.offWifi(wifiConnected(ctx), wirelessDebugging(ctx))

    private fun usbDebuggingOn(ctx: Context): Boolean = runCatching { DeveloperSettings.usbDebugging(ctx.contentResolver) }.getOrDefault(false)

    private fun offWifiStatus(ctx: Context) = Status(State.WirelessOff, ShellRecovery.offWifiDetail(usbDebuggingOn(ctx)))

    /** 手机任务落到前台做时，断 Wi-Fi 导致后台助手起不来的话，要对用户说的一句；不是这个原因返回 null */
    fun offWifiTaskNote(ctx: Context): String? {
        val app = ctx.applicationContext
        if (!supported() || running || !paired(app) || !offWifiNow(app)) return null
        return ShellRecovery.offWifiTaskNote(usbDebuggingOn(app))
    }

    /** 助手因断 Wi-Fi 掉线、「USB 调试」又关着：提醒一次，24 小时内不重复 */
    private fun tellOffWifiOnce(ctx: Context) {
        if (!lostWhileRunning) return
        val p = prefs(ctx)
        val now = System.currentTimeMillis()
        if (!ShellRecovery.tellOffWifi(true, usbDebuggingOn(ctx), p.getLong("off_wifi_told_at", 0L), now)) return
        p.edit().putLong("off_wifi_told_at", now).apply()
        PairingFlow.notifyOffWifi(ctx)
    }

    // 这一项没写过时读出 null：看不清就不拦着
    private fun wirelessDebugging(ctx: Context): Boolean? =
        runCatching { Settings.Global.getString(ctx.contentResolver, DeveloperSettings.ADB_WIFI_ENABLED)?.let { it == "1" } }.getOrNull()

    /**
     * 要用 shell 时调：手里有就直接给；配对过就连本机 adbd 起一个助手，等它交接（最多约 [HANDOFF_WAIT_MS]）。
     * 没配对过、连不上都返回 null（原因在 [status]），调用方退回前台无障碍。
     */
    suspend fun ensure(ctx: Context): IPamShell? {
        if (!supported()) return null
        val app = ctx.applicationContext
        val h = hub(app)
        h.shell.value?.let { return it }
        // 没记「配对过」：手里有钥匙、无线调试开着就试一次真连接，连上了补记；否则只写电脑启动脚本
        val probe = !paired(app)
        if (probe && !canProbe(app)) {
            usbScript(app).refresh()
            return null
        }
        return lock.withLock {
            h.shell.value?.let { return@withLock it }
            // 没连 Wi-Fi 又关着无线调试：连接那一步只会白等、扫端口，直接如实说清楚，等 Wi-Fi 回来（watchWifi）再连
            if (!probe && offWifiNow(app)) {
                _status.value = offWifiStatus(app)
                tellOffWifiOnce(app)
                usbScript(app).refresh()
                return@withLock null
            }
            // 官方版不替用户打开无线调试：关着就如实停在 WirelessOff，等用户自己打开
            if (!probe && SystemGrantPolicy.userOnlySystemGrants && wirelessDebugging(app) == false) {
                _status.value = Status(State.WirelessOff)
                return@withLock null
            }
            if (!probe) _status.value = Status(State.Connecting)
            try {
                if (!probe && SystemGrantPolicy.appMayChangeSystemGrants) turnOnWirelessDebugging(app)
                launchHelper(app)
                val sh = h.shell.value
                if (probe) {
                    if (sh != null) { prefs(app).edit().putBoolean("paired", true).remove(PROBE_FAILED_AT).apply(); Log.i(TAG, "paired flag restored: the stored key connected") }
                    else probeFailed(app)
                } else if (sh == null) _status.value = Status(State.Failed, app.getString(R.string.phone_helper_no_response))
                sh
            } catch (e: Exception) {
                Log.w(TAG, "cannot start the helper: ${e.message}")
                if (probe) probeFailed(app) else _status.value = failure(app, e)
                usbScript(app).refresh()
                null
            }
        }
    }

    /** 试连没成：记下时间（隔 [ShellRecovery.PROBE_GAP_MS] 再试），状态还是没配对，不把没打算配对的人推到「失败」 */
    private fun probeFailed(app: Context) {
        prefs(app).edit().putLong(PROBE_FAILED_AT, System.currentTimeMillis()).apply()
        _status.value = idle(app)
    }

    private fun failure(ctx: Context, e: Exception): Status = when {
        e is AdbKeyUnreadableException -> Status(State.Failed, ctx.getString(R.string.phone_helper_pairing_unreadable), rePair = true)
        e is AdbConnectionException && e.reason == AdbConnectionException.Reason.UNAUTHORIZED ->
            Status(State.Failed, ctx.getString(R.string.phone_helper_pairing_expired), rePair = true)
        wirelessDebugging(ctx) == false -> Status(State.WirelessOff)
        !wifiConnected(ctx) -> offWifiStatus(ctx)
        else -> Status(State.Failed, ctx.getString(R.string.phone_helper_connect_failed))
    }

    @Volatile private var appCtx: Context? = null
    private val autoOn = WirelessDebuggingAutoOn(
        wants = { appCtx?.let(AutoOnSwitch::enabled) ?: true }, // 用户开关（设置 › 权限），默认开；上限 3 次不变
        canWrite = { appCtx?.let(A11yGrant::canWriteSecure) == true },
        read = { appCtx?.let(::wirelessDebugging) },
        write = { appCtx?.let { WirelessDebuggingRestore.turnOn(it) } == true },
    )
    @Volatile private var lastWifi: String? = null
    @Volatile private var toldBlocked = false

    /** 无线调试关着、又有 WRITE_SECURE_SETTINGS：替用户打开（系统在重启、换 Wi-Fi 后会关掉它），等它把端口公布出来。
     *  何时写、写完怎么算、何时停手全照 Mika [WirelessDebuggingAutoOn]；停手时提醒一次。 */
    private suspend fun turnOnWirelessDebugging(ctx: Context) {
        appCtx = ctx.applicationContext
        val wifi = wifiId(ctx)
        if (wifi != lastWifi) { lastWifi = wifi; autoOn.reset(); toldBlocked = false }
        val on = wirelessDebugging(ctx)
        if (on != false) { if (on == true && autoOn.blocked.value != null) { autoOn.reset(); toldBlocked = false }; return }
        when (val g = autoOn.gate(wifi != null)) {
            is AutoOnGate.Wait, is AutoOnGate.Skip -> {
                if (g is AutoOnGate.Skip && g.reason == AutoOnSkip.Blocked && !toldBlocked) { toldBlocked = true; PairingFlow.notifyWirelessOff(ctx) }
                return
            }
            AutoOnGate.Act -> Unit
        }
        val kept = autoOn.turnOn()
        Log.i(TAG, "turn on wireless debugging: kept=$kept blocked=${autoOn.blocked.value}")
        if (!kept) { if (!toldBlocked) { toldBlocked = true; PairingFlow.notifyWirelessOff(ctx) }; return }
        repeat(10) {
            if (tlsPort() != null) return
            delay(300)
        }
    }

    /** 当前 Wi-Fi 的标识（换了网络 [WirelessDebuggingAutoOn] 从头算）；没连 Wi-Fi 为 null */
    private fun wifiId(ctx: Context): String? = runCatching {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        @Suppress("DEPRECATION")
        cm.allNetworks.firstOrNull { cm.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true }?.toString()
    }.getOrNull()

    /**
     * 配对过、助手不在时把它连回来，不等下一件手机任务：前台服务每分钟调一次、连上 Wi-Fi 时调一次。
     * 已经在重连就不重复起；要重新配对的不试（[recover] 里判断）。
     */
    fun kick(ctx: Context) {
        val app = ctx.applicationContext
        if (!supported() || running) return
        if (!paired(app) && !canProbe(app)) return
        scope.launch { reconnect(app) }
    }

    /**
     * 开机、升级装好后的广播里调（照 Mika BootRestoreHandler + BuiltinShellRecovery.restoreAfterBoot）：配对过就打开无线调试、
     * 用新装的 APK 路径重起助手，在广播的时限内等它交接回来。没配对过（只有电脑起过助手）什么都不做。
     */
    suspend fun restoreAfterBoot(ctx: Context): Boolean {
        val app = ctx.applicationContext
        start(app)
        if (!supported() || !paired(app)) return false
        return withTimeoutOrNull(BOOT_BUDGET_MS) {
            kick(app)
            hub(app).shell.first { it != null }
        } != null
    }

    /** 开机广播 goAsync 之后约有一分钟；留余量（Mika 同值） */
    private const val BOOT_BUDGET_MS = 50_000L

    private fun watchWifi(app: Context) {
        runCatching {
            val cm = app.getSystemService(ConnectivityManager::class.java)
            val req = android.net.NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build()
            cm.registerNetworkCallback(req, object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: android.net.Network) = kick(app)
            })
        }.onFailure { Log.w(TAG, "cannot watch Wi-Fi: ${it.message}") }
    }

    private suspend fun launchHelper(ctx: Context) = withContext(Dispatchers.IO) {
        val h = hub(ctx)
        val tls = AndroidAdb.tls(AndroidAdb.identity(ctx))
        // 助手每次交接前都核对 Familiar 的签名
        val command = HelperHandoff.command(ctx.applicationInfo.sourceDir, ctx.packageName, Process.myUid(), ownCertPin(ctx))
        val connection = connect(ctx) { host, port -> AdbConnection.open(host, port, tls) }
        // 流开着 sh 就一直等；交接到了（或超时）再关
        val before = h.shell.value
        connection.use {
            val stream = it.exec(command)
            stream.write(HelperHandoff.stdinLine(h.issueLaunchNonce()))
            withTimeoutOrNull(HANDOFF_WAIT_MS) { h.shell.first { s -> s != null && s !== before } }
        }
    }

    private suspend fun <T> connect(ctx: Context, open: (String, Int) -> T): T {
        val p = prefs(ctx)
        val cache = object : PortCache {
            override fun load() = p.getInt("port", 0).takeIf { it > 0 }
            override fun save(port: Int) { p.edit().putInt("port", port).apply() }
        }
        return AdbConnectPort(::tlsPort, NsdAdbServiceFinder(ctx), cache, scan = portScan(ctx)).connect(open)
    }

    private fun portScan(ctx: Context) =
        LocalPortScan(NioPortScanner(), { localHosts(ctx) }, { LocalPortScan.parseRange(runCatching { File(PORT_RANGE_FILE).readText() }.getOrNull()) })

    /** 扫端口时只扫本机自己：127.0.0.1 和 Wi-Fi 上的 IPv4 地址。 */
    private fun localHosts(ctx: Context): List<String> = listOf(LOCALHOST) + runCatching {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        @Suppress("DEPRECATION")
        cm.allNetworks.filter { cm.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true }
            .flatMap { cm.getLinkProperties(it)?.linkAddresses.orEmpty() }
            .mapNotNull { (it.address as? Inet4Address)?.hostAddress }
    }.getOrDefault(emptyList())

    /** 连着 Wi-Fi 吗（读不到当作连着）；和配对引导共用 [PhoneSnapshotReader.wifi] 这一处读法，不再各读各的 */
    fun wifiConnected(ctx: Context): Boolean = PhoneSnapshotReader.wifi(ctx).value == WifiLink.Connected

    @SuppressLint("PrivateApi")
    private fun tlsPort(): Int? = runCatching {
        Class.forName("android.os.SystemProperties").getMethod("get", String::class.java).invoke(null, TLS_PORT_PROPERTY) as String?
    }.getOrNull()?.trim()?.toIntOrNull()

    /** 在本机找系统的配对窗口（「使用配对码配对设备」开着时 adbd 公布的端口）；没找到为 null。 */
    suspend fun findPairingPort(ctx: Context, timeoutMs: Long = 5_000): Int? =
        if (!supported()) null else NsdAdbServiceFinder(ctx.applicationContext).findPorts(AdbServiceTypes.PAIRING, timeoutMs).firstOrNull()

    /**
     * 用 6 位配对码配对，成功后马上连接并起助手。返回 null = 配好且助手在运行；否则是给用户看的一句原因。
     * [port] 是已经知道的配对端口（无障碍读到的）；为空或不对时 mDNS、扫本机端口自己找，不问用户。
     */
    suspend fun pair(ctx: Context, rawCode: String, port: Int? = null): String? {
        val app = ctx.applicationContext
        if (!supported()) return app.getString(R.string.phone_helper_unsupported)
        val code = normalizeCode(rawCode) ?: return app.getString(R.string.pair_notify_code_invalid)
        val scan = portScan(app)
        val pairPort = AdbPairPort(NsdAdbServiceFinder(app), { skip -> scan.openPorts(skip + listOfNotNull(tlsPort())) })
        try {
            withContext(Dispatchers.IO) {
                val tls = AndroidAdb.tls(AndroidAdb.pairingIdentity(app))
                pairPort.pair(port) { p, timeoutMs -> AdbPairing(tls).pair(LOCALHOST, p, code, timeoutMs) }
            }
        } catch (e: AdbPairingException) {
            Log.w(TAG, "pairing failed: ${e.reason}")
            return when (e.reason) {
                AdbPairingException.Reason.NOT_FOUND -> notFoundText(app)
                AdbPairingException.Reason.WRONG_CODE -> app.getString(R.string.pair_error_wrong_code)
                AdbPairingException.Reason.CONNECT_FAILED -> app.getString(R.string.pair_error_connect)
                else -> app.getString(R.string.pair_error_failed)
            }
        } catch (e: Exception) {
            Log.w(TAG, "pairing failed", e)
            return app.getString(R.string.pair_error_failed)
        }
        prefs(app).edit().putBoolean("paired", true).apply()
        Log.i(TAG, "paired")
        if (ensure(app) != null) return null
        val current = status.value
        val detail = current.detail ?: app.getString(
            if (current.state == State.WirelessOff) R.string.pg1_short_wireless else R.string.phone_helper_retry
        )
        return app.getString(R.string.pair_success_detail, detail)
    }

    /** 用户退出登录时：Familiar 自己替用户打开过的无线调试写回关着（用户自己开的不动）；见 [WirelessDebuggingRestore]。 */
    fun restoreWirelessDebugging(ctx: Context): RestoreResult = WirelessDebuggingRestore.of(ctx).restore()

    /** 解除配对：助手退出、口令和钥匙都删掉（设备那边的授权记录要用户在无线调试页里撤销）。 */
    fun forget(ctx: Context) {
        val app = ctx.applicationContext
        runCatching { shellOrNull()?.destroy() }
        hub(app).forget()
        AndroidAdb.forget(app)
        prefs(app).edit().remove("port").remove("paired").remove(USB_STARTED).apply()
        _status.value = Status(State.NotPaired)
    }

    private fun notFoundText(ctx: Context): String = ctx.getString(when (PairPlan.notFound(PhoneSnapshotReader.read(ctx))) {
        PairPlan.NotFound.NoWifi -> R.string.pair_error_no_wifi
        PairPlan.NotFound.DeveloperOff -> R.string.pg1_step_dev
        PairPlan.NotFound.WirelessOff -> R.string.pg1_short_wireless
        PairPlan.NotFound.WindowClosed -> R.string.pair_error_window_closed
    })

    /** 6 位数字（中间可带空格、横线，全角数字也认）；不是返回 null。出处：Mika core/shell/BuiltinShell.kt 的 PairingCode.normalize。 */
    fun normalizeCode(input: String): String? {
        val digits = input.mapNotNull { c ->
            when {
                c in '0'..'9' -> c
                c in '０'..'９' -> '0' + (c - '０')
                c.isWhitespace() || c == '-' || c == '－' -> null
                else -> return null
            }
        }.joinToString("")
        return digits.takeIf { it.length == 6 }
    }

    /** `pm grant` 给 Familiar 自己授 WRITE_SECURE_SETTINGS 的命令。 */
    fun grantCommand(pkg: String) = "pm grant $pkg ${A11yGrant.WRITE_SECURE_SETTINGS}"

    /** shell 直接写无障碍列表的两条命令（授不了 WRITE_SECURE_SETTINGS 时用）；[current] 是 `settings get` 读到的原值，别的服务原样保留。 */
    fun accessibilityCommands(current: String?, pkg: String): List<String> {
        val next = A11yGrant.withService(current, A11yGrant.component(pkg))
        return listOf("settings put secure enabled_accessibility_services '$next'", "settings put secure accessibility_enabled 1")
    }

    /**
     * 自授 + ShellGrants 一轮。[everything]：用户刚打开无限制模式（同意了确认框里列的全部），清单每项都做、无障碍也不再按「用户关过」跳过；
     * 否则只补还没替用户开过的，失败的留给权限页。两种都只把「之前关着、这次开成了」的记成 Familiar 开的（关无限制模式时收回）
     */
    suspend fun grantAll(ctx: Context, sh: IPamShell, everything: Boolean = false) {
        val app = ctx.applicationContext
        if (everything) A11yGrant.clearDeclined(app)
        _grant.value = runCatching { grantSelf(app, sh) }.getOrNull()
        runCatching {
            if (everything) ShellGrants.run(app, sh, ShellGrants.plan(app).map { it.key }.toSet(), auto = true) else ShellGrants.run(app, sh)
        }.onFailure { Log.w(TAG, "grant-all failed", it) }
    }

    /**
     * 拿到 shell 后顺带做的授权：先 `pm grant` WRITE_SECURE_SETTINGS（成了以后无障碍、无线调试都由 Familiar 自己开），
     * 无障碍没开就开：有权限走 A11yGrant.enableSelf，没有就让 shell 直接写系统设置。用户亲手关过无障碍的不替他开。
     * 小米 / HyperOS 上这两条都要先开开发者选项里的「USB 调试（安全设置）」，没开时系统回 SecurityException，原话只记日志。
     */
    fun grantSelf(ctx: Context, sh: IPamShell): Grant {
        if (SystemGrantPolicy.userOnlySystemGrants) return Grant(A11yGrant.canWriteSecure(ctx), PermGuide.a11yEnabled(ctx), null)
        val writeBefore = A11yGrant.canWriteSecure(ctx)
        val a11yBefore = PermGuide.a11yEnabled(ctx)
        val pkg = ctx.packageName
        var note: String? = null
        fun run(cmd: String): Boolean {
            val result = runCatching { sh.runCommand(cmd) }
            val r = result.getOrNull()
            val ok = r?.getInt("exitCode", -1) == 0
            if (!ok) {
                val output = r?.getString("output")?.lineSequence()?.firstOrNull { it.isNotBlank() }?.take(200)
                Log.w(TAG, output ?: "self grant failed", result.exceptionOrNull())
                note = ctx.getString(R.string.nps_grant_manual)
            }
            return ok
        }
        if (!A11yGrant.canWriteSecure(ctx)) run(grantCommand(pkg))
        val write = A11yGrant.canWriteSecure(ctx)
        if (!PermGuide.a11yEnabled(ctx) && !A11yGrant.declined(ctx)) {
            if (!(write && A11yGrant.enableSelf(ctx))) {
                val current = runCatching { sh.runCommand("settings get secure enabled_accessibility_services").getString("output")?.trim() }.getOrNull()
                accessibilityCommands(current, pkg).all(::run)
            }
        }
        dropShortcut(ctx, sh)
        val a11y = PermGuide.a11yEnabled(ctx)
        if (write && !writeBefore) UnrestrictedGrant.noteSelfGranted(ctx, UnrestrictedGrant.WRITE_SECURE)
        if (a11y && !a11yBefore) UnrestrictedGrant.noteSelfGranted(ctx, PermGuide.A11Y)
        Log.i(TAG, "self grant: write_secure=$write accessibility=$a11y")
        return Grant(write, a11y, note.takeIf { !write || !a11y })
    }

    /** shell 把 Familiar 从无障碍快捷方式里摘掉的命令（[raw] 是 `settings get` 读到的原值）；Familiar 不在里面返回 null。摘空了就删掉这一项 */
    fun dropShortcutCommand(key: String, raw: String?, pkg: String): String? {
        if (!PermGuide.a11yOn(raw, pkg)) return null
        val next = A11yGrant.withoutService(raw, pkg)
        return if (next.isEmpty()) "settings delete secure $key" else "settings put secure $key '$next'"
    }

    /** 屏幕边上那个半截的 Familiar 悬浮按钮（系统的无障碍快捷方式）：有 WRITE_SECURE_SETTINGS 由 Familiar 自己摘，没有就让 shell 摘 */
    private fun dropShortcut(ctx: Context, sh: IPamShell) {
        if (A11yGrant.canWriteSecure(ctx)) { A11yGrant.dropShortcut(ctx); return }
        for (k in A11yGrant.SHORTCUT_KEYS) runCatching {
            val raw = sh.runCommand("settings get secure $k").getString("output")
            dropShortcutCommand(k, raw, ctx.packageName)?.let { sh.runCommand(it) }
        }
    }
}

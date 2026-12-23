// 进程级单例：存储、HTTP、CoreClient（全 App 一条 WS）、节点执行器、通知；
// 并在这里把 bot_message / approval.requested 事件转成本地通知（前台服务和 WorkManager 兜底共用）。
package dev.yoli.pam

import dev.yoli.pam.ui.money
import android.app.Application
import android.os.Build
import android.os.SystemClock
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.ProcessLifecycleOwner
import dev.yoli.pam.data.SecureStore
import dev.yoli.pam.data.Session
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.AuthException
import dev.yoli.pam.net.ConnIssue
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.net.Credentials
import dev.yoli.pam.net.JoinCandidate
import dev.yoli.pam.net.RouteDiag
import dev.yoli.pam.net.RoutePolicy
import dev.yoli.pam.net.RouteTry
import dev.yoli.pam.node.NodeExecutor
import dev.yoli.pam.node.PermissionBroker
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import dev.yoli.pam.service.Notifier
import dev.yoli.pam.service.NotifyPrefs
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import okhttp3.OkHttpClient
import java.util.concurrent.TimeUnit

/** sessions.updated 的这几种变化撤掉该会话的消息通知：别的设备读过了、会话删了、归档了（T-154） */
internal val SESSION_CLEARS = setOf("seen", "deleted", "archived")

/** 扫码加入的终态错误码（Core hello 拒绝，proto/CONTRACT.md「扫码加入」）：这台设备的 node_id 在对方 Core 上还占着名额，
 *  一次性令牌没被消费——文案与「链接已失效或已用过」相反，不能混用。 */
internal const val JOIN_NODE_TAKEN = "node_taken"

/** 一次加入停在「整屏类终态」时的码（见 [joinStopOf]）。这三个都不是网络不通：重试同一条链接没有意义，
 *  首屏的「再试一次」要改成 reconnectNow(user = true)——Removed 走 rejoin 登录、WrongCore 重新选绑定、
 *  Outdated 只认用户亲手点的重试（CoreClient.waitUserRetry 的注释：切网 / 回前台的自动唤醒不算）。 */
internal const val JOIN_WRONG_CORE = "wrong_core"
internal const val JOIN_CLIENT_TOO_OLD = "client_too_old"
internal const val JOIN_CORE_TOO_OLD = "core_too_old"
internal const val JOIN_REMOVED = "device_removed"
internal val JOIN_STOP_CODES = setOf(JOIN_WRONG_CORE, JOIN_CLIENT_TOO_OLD, JOIN_CORE_TOO_OLD, JOIN_REMOVED)

/** 这一次加入停在了三种「不是网络不通」的终态：返回该说的文案 + 交给界面的码（首屏按码换脱困动作）。
 *  其余状态（Connecting / Waiting / AuthFailed / JoinRejected …）返回 null，照原路走。
 *  Outdated 按是哪一端太旧分开说（App 太旧 → 升级 App；Core 太旧 → 升级服务器）。 */
internal fun joinStopOf(st: ConnState): Pair<Int, String>? = when (st) {
    is ConnState.Removed -> R.string.join_stop_removed to JOIN_REMOVED
    is ConnState.WrongCore -> R.string.join_stop_wrong_core to JOIN_WRONG_CORE
    is ConnState.Outdated -> if (st.side == "core") {
        R.string.ci_outdated_core_body to JOIN_CORE_TOO_OLD
    } else {
        R.string.ci_outdated_app_body to JOIN_CLIENT_TOO_OLD
    }
    else -> null
}

/** 首开被判 node_taken 时要不要**自动**换一次设备标识、拿同一条链接重放（纯逻辑，单测见 JoinAutoRotateTest）。
 *  node_taken 不是「链接坏了」也不是「网络不通」：它说的是「这台设备**现在这个** node_id 在对方 Familiar 上还占着名额」
 *  （core/src/pam/identity/auth.py::_require_joinable —— devices 里这行没有 removed_at、且还有没过期的令牌）。
 *  重装 App / `pm clear` 之后 node_id 又从 ANDROID_ID 重新派生出来（data/SecureStore.nodeId），跟上次安装一模一样，
 *  所以「重装 → 首次加入」必然撞：Core 拒、一次性令牌不消费，端上却只丢一句「用新设备标识重试」等用户自己想明白，
 *  首开就卡死（wave11 K20 截图 fo_02/fo_03、wave12 两台模拟器各自独立复现）。
 *  规则：①只对 node_taken 自动换，别的码（链接失效 / 连不上）换标识没用；②**同一条链接只自动换一次**——
 *  第二次还是 node_taken 说明换标识也救不了，这时候才把话讲给用户；否则会一条链接接一条地换下去，
 *  在核上堆出一串僵尸设备行（见 [Graph.autoRotatedLink] / [Graph.rotateNodeId]）。 */
internal fun shouldAutoRotateOnTaken(code: String?, link: String?, autoRotatedLink: String?): Boolean =
    code == JOIN_NODE_TAKEN && !link.isNullOrBlank() && link != autoRotatedLink

/** 一次加入的「见没见过 Connecting」守卫（纯逻辑，单测见 JoinAttemptGuardTest）。
 *  成因：连接循环的 state 在新一轮加入开始的那一拍还挂着上一轮的终态（WrongCore / Removed / Outdated）。
 *  join() 一写 `joinProgress = Connecting`，`combine(state, joinProgress)` 立刻会用那个旧终态判「这次加入停住了」——
 *  刚写进去的 pendingJoin 当场被清掉、界面打回 Unreachable + 旧错误卡，用户点重试 / 贴新链接永远进不到真正的连接。
 *  规则：换了一轮加入（[seq] 变了）或进度变了就重新记；只有本次加入真进过 [ConnState.Connecting]（[seen]），
 *  终态（[joinStopOf]）/「连不上」（Waiting、AuthFailed）才算这次加入的结果。 */
internal class JoinAttemptGuard {
    private var seq = Int.MIN_VALUE
    private var progress: dev.yoli.pam.net.JoinProgress? = null
    private var seen = false

    /** 这一拍：先按 [seq] / [progress] 判断是不是新的一轮，再记 [state] 是不是 Connecting；返回「本次加入见过 Connecting 没有」 */
    fun observe(seq: Int, progress: dev.yoli.pam.net.JoinProgress, state: ConnState): Boolean {
        if (seq != this.seq || progress != this.progress) { this.seq = seq; this.progress = progress; seen = false }
        if (state is ConnState.Connecting) seen = true
        return seen
    }
}

/** 一次加入停在终态时该拍哪条唤醒通道（纯逻辑，单测见 JoinWakeTest）。
 *  连接循环在 [ConnState] 的终态里各自 sleep 在自己的唤醒通道上：Removed 等 CoreClient.rejoin()、
 *  WrongCore 等 CoreClient.resolveWrongCore()、Outdated 等 CoreClient.reconnectNow(user = true)（只认用户亲手点的重试）。
 *  「扫码 / 粘贴 / 再试一次」进门必须按当前状态把对应那条通道叫醒，否则新的加入链接永远进不来（P1）。 */
internal enum class JoinWake { None, Rejoin, ResolveWrongCore }

/** 当前 ConnState 该叫醒哪条通道；Outdated 返回 [JoinWake.None]——它由 reconnectNow(user = true) 的 userRetry 接手。 */
internal fun joinWakeOf(st: ConnState): JoinWake = when (st) {
    is ConnState.Removed -> JoinWake.Rejoin
    is ConnState.WrongCore -> JoinWake.ResolveWrongCore
    else -> JoinWake.None
}

/** 一次加入里每条候选线路各自为什么没通（纯逻辑，单测见 JoinDiagTest）：
 *  地址按名册顺序，kind 取名册给的（没有就按地址形态猜 [AuthApi.urlKind]），reason 取最近一次探测记下的原因码
 *  （[AuthApi.probeReason]，从没探过 / 探通后清掉的就写「不可达」）。界面用 routeLine 逐条写给人看。 */
internal fun joinDiagOf(urls: List<String>, kinds: Map<String, String> = emptyMap()): List<RouteTry> =
    urls.distinct().map { u ->
        RouteTry(u, kinds[u] ?: AuthApi.urlKind(u), AuthApi.probeReason(u) ?: RouteDiag.UNREACHABLE)
    }

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        instance = this
        // 每步耗时记一行落盘日志：11-12 K20 开机后被无障碍服务拉起，BIND_APPLICATION 在主线程上占了 7.9 s，没有分步数据
        val t0 = SystemClock.elapsedRealtime()
        var t = t0
        val steps = StringBuilder()
        fun mark(name: String) { val n = SystemClock.elapsedRealtime(); steps.append(' ').append(name).append('=').append(n - t); t = n }
        L.init(this)
        dev.yoli.pam.diag.AppLog.init(this, BuildConfig.DEBUG) // 手机端落盘日志（diag/AppLog.kt）
        BuildStamp.install(this) // hello 上报的构建号取运行时装着的 versionCode（BuildStamp.kt）：别的层只读它
        mark("log")
        dev.yoli.pam.diag.CrashGuard.install(this)
        dev.yoli.pam.diag.CrashGuard.evaluate(this)
        AppLock.init(this) // 应用锁：冷启动先锁、前后台计时（AppLock.kt）
        mark("guard")
        // 崩溃频发安全模式：不初始化 Graph（MainActivity 只显示安全模式页，CoreService / 保活不拉起），用户点「继续打开」后再初始化
        if (dev.yoli.pam.diag.CrashGuard.safeMode) return
        graph
        mark("graph")
        // 下面这些不挡首帧、也不挡前台服务，放后台线程：改系统设置、写脚本、挂回调都是跨进程调用，开机时一次就几百 ms
        // 官方版（SystemGrantPolicy）启动时不补回、不修复系统授权，只重新连接手机助手
        if (SystemGrantPolicy.appMayChangeSystemGrants) graph.scope.launch {
            runCatching { dev.yoli.pam.accessibility.A11yGrant.restoreIfRevoked(this@App) }
            // 列表里有却没绑定（进程被杀后系统当它崩溃了）：有修改系统设置的授权就去掉再加回（照 Mika AccessibilityRepair）
            runCatching { dev.yoli.pam.accessibility.A11yGrant.repairIfUnbound(this@App) }
        }
        // 手机操作的 shell 通道：配对过就在后台把助手连回来；拿到 shell、自授权做完后重报权限
        dev.yoli.pam.hands.shell.ShellChannel.onReady = { runCatching { graph.reportPermissions(); graph.reportCapabilities(); dev.yoli.pam.node.DataSourceWatchers.syncLater(this)
            // 被清理 / 强停后由助手拉起来的（HelperRestore.kt）：没有界面，前台服务和保活在这里补起
            if (!dev.yoli.pam.service.CoreService.running) {
                dev.yoli.pam.service.KeepAliveWorker.schedule(this)
                dev.yoli.pam.service.CoreService.start(this)
            }
        } }
        graph.scope.launch { runCatching { dev.yoli.pam.hands.shell.ShellChannel.start(this@App) } }
        // 无限制模式开关变了（本机、网页、离线时别处改的）：开就一次开全，关就收回 Familiar 开的（hands/shell/UnrestrictedGrant.kt）
        dev.yoli.pam.hands.shell.UnrestrictedGrant.start(this, graph.scope)
        mark("rest")
        val sinceFork = if (Build.VERSION.SDK_INT >= 24) t0 - android.os.Process.getStartElapsedRealtime() else -1
        dev.yoli.pam.diag.AppLog.i("App", "启动耗时 onCreate ${t - t0} ms（进程起来到 onCreate ${sinceFork} ms）：$steps")
    }

    companion object {
        private lateinit var instance: App
        @Volatile private var built: Graph? = null

        /** 进程级单例；正常启动在 onCreate 里建好，安全模式下第一次被用到时才建 */
        val graph: Graph
            get() = built ?: synchronized(this) { built ?: build() }

        /** 已建好的 Graph；没建（安全模式）返回 null，不顺手建 */
        fun graphIfBuilt(): Graph? = built

        private fun build(): Graph {
            val g = Graph(instance)
            built = g
            g.notifier.createChannels()
            dev.yoli.pam.node.DataSourceWatchers.start(instance, g.scope)
            g.watchPhoneModules()
            // 读图（画像 §A）：排周期任务，接电 / 熄屏时读一轮。排任务、挂广播都是跨进程调用，放后台
            g.scope.launch { dev.yoli.pam.node.ImageReader.start(instance) }
            g.startEventNotifications()
            return g
        }
    }
}

class Graph(val app: Application) {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    val store = SecureStore(app)
    /** 首屏缓存（net/ViewCache.kt）：聊天历史、目标 / 任务列表上次拉到的那份，下次进来先画；按「这台 Familiar + 这个主人」隔开，登出 / 换 Familiar 时全删 */
    val viewCache = dev.yoli.pam.net.ViewCache(app) { store.session()?.let { dev.yoli.pam.net.ViewCache.scopeOf(it.hostId, it.ownerId) } }
    init {
        store.refreshSeedTrust()
        dev.yoli.pam.ui.ModuleStore.load(app) // 功能模块表的本机缓存（hello_ok 到之前用）
        dev.yoli.pam.net.ClientConfig.load(app) // Core 下发配置的本机缓存（hello_ok 到之前用）
        dev.yoli.pam.ui.soul.SoulStore.loadCached(app) // 形象 policy：打包默认 + 本机缓存，首帧就按上次服务端给的参数画（读失败兜底成打包值）
    }
    val http: OkHttpClient = OkHttpClient.Builder()
        .dns(dev.yoli.pam.net.SslipDns) // 名册里的 sslip.io 公网入口本地解析
        .eventListenerFactory(okhttp3.EventListener.Factory { dev.yoli.pam.net.ConnPhase.Listener() }) // 握手卡在 dns / tcp / tls / 升级哪一层，失败时写进日志（net/ConnPhase.kt）；只认带 ConnPhase 标签的连接请求
        .addInterceptor(dev.yoli.pam.net.Tunnel.interceptor) // 发往这台 Core 的数据请求在 Noise 连上时走加密通道（net/Tunnel.kt）
        .addInterceptor(dev.yoli.pam.net.LanOnly.interceptor) // 没走隧道、带令牌的请求不许明文发往公网（net/LanOnly.kt）
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS) // WS 长连接；心跳由应用层负责
        .build()
    val auth = AuthApi(http.newBuilder().readTimeout(20, TimeUnit.SECONDS).build()).also { it.bound = { store.boundHost } }
    init {
        // 调试开关（AuthApi.publicOnly / debugPin）：只走公网入口、只用某一条入口。debug 包用
        // adb shell run-as dev.yoli.pam… 写 shared_prefs/pam_debug.xml；没有这个文件就是默认（都关）
        app.getSharedPreferences("pam_debug", android.content.Context.MODE_PRIVATE).let { p ->
            AuthApi.publicOnly = p.getBoolean("public_only", false)
            AuthApi.debugPin = p.getString("pin_entry", null)?.takeIf { it.isNotBlank() }
        }
    }
    val notifier = Notifier(app, { assistantLabel() }, { assistantName.value })
    val perms = PermissionBroker(app)
    /** 手机「操作」三档（settings-permissions） */
    val nodePolicy = dev.yoli.pam.node.NodePolicy(app)
    val node = NodeExecutor(app, perms, notifier, ::isForeground, nodePolicy)
    /**
     * 本机的 node_id（Core 用它认设备）。原来是一次性 `by lazy`——「用新设备标识重试」（Core 回 node_taken 时的脱困路）就换不动。
     * 现在是读属性：第一次读照旧取 [store] 里那个（Android ID 派生，落盘），[rotateNodeId] 之后一律用新的那个。
     * 每条连接都读一次，命中内存缓存，不再走一遍 SharedPreferences。
     */
    @Volatile private var nodeIdValue: String? = null
    @Volatile private var rotatedNodeId: String? = null
    val nodeId: String get() = rotatedNodeId ?: nodeIdValue ?: store.nodeId().also { nodeIdValue = it }
    val displayName: String = "${Build.MANUFACTURER} ${Build.MODEL}".trim()

    val client = CoreClient(
        http = http,
        scope = scope,
        credentials = ::resolveCredentials,
        refreshAuth = ::refresh,
        seqStore = object : CoreClient.SeqStore {
            override var lastSeq: Long
                get() = store.lastSeq
                set(v) { store.lastSeq = v }
            override var epoch: String?
                get() = store.dataEpoch
                set(v) { store.dataEpoch = v }
        },
        bound = { store.boundHost },
        probeJoin = { url -> auth.probe(url) },
    ).also { c ->
        c.invokeHandler = { dev.yoli.pam.service.WakeHold.during(app) { node.execute(it) } } // 执行期间持 CPU 唤醒锁，息屏不打盹
        c.durableCommands = node.allSpecs.filter { it.durable }.map { it.name }.toSet() // 跨断线跑完的名单只来自 CommandSpec.durable，和上报给 Core 的同一份
        dev.yoli.pam.ui.TabOrder.attach(app, scope) { m, p -> c.request(m, p) } // 主栏存 Core（nav.bar.*），本机只缓存
        c.onConnected = {
            connIssue.value = null
            scope.launch { dev.yoli.pam.ui.TabOrder.sync() }
            registerNode()
            // 乙链路（4.4）：Core 就绪后检查暂存算力链接，通知 UI 弹隐私提示
            checkShareCode()
            // 称呼：开屏问卷已删，握手后在后台静默标一次「问过了」（设置 › 称呼 照旧能改）
            dev.yoli.pam.ui.NamingSilent.maybe(this@Graph)
        }
        // 扫码加入：hello_ok.auth 是 Core 刚签发的令牌（同 login 响应）；存下会话、清掉待用链接，之后照常用 access_token 连
        c.onAuth = { a, base ->
            try {
                val coreBase = base ?: AuthApi.DEFAULT_CORE_URL ?: throw IllegalStateException("missing core base")
                // 扫码加入是明确换主机：先丢掉旧主机的手边票（同主机 Noise 刷新走的也是这个回调，不能误清它的 device_secret）
                if (store.pendingJoin != null || c.joinWindowOpen()) AuthApi.clearTicket()
                store.saveSession(auth.parseSession(coreBase, a), rebind = true) // 扫码加入是明确加入：覆盖设备绑定
                store.pendingJoin = null; joinError.value = null; joinErrorCode.value = null; joinDiag.value = emptyList(); joinSkipped.value = emptyList()
                activeJoinInfo = null
                joinProgress.value = dev.yoli.pam.net.JoinProgress.Idle
                // 这一次加入是「被判 node_taken 后自动换标识」救回来的：留一行日志，之后查「为什么这台手机的 node_id 跟别人不一样」有据可循
                if (autoRotatedLink != null) {
                    AppLog.i("Join", "已用新设备标识重新加入（node=$nodeId）：原来那个标识在对方 Familiar 上还占着名额，链接没被消费，换标识就进去了")
                    autoRotatedLink = null
                }
                lastJoinLink = null   // 加进去了：这条一次性链接作废，别留着当「换新设备标识重试」的料
                true
            } catch (e: Exception) {
                AppLog.w("Join", "认证结果没有保存成功，不发布 Connected：${e.message ?: e.javaClass.simpleName}")
                false
            }
        }
        c.onRoster = ::adoptRoster
        c.onDegraded = { routeWatch.poke("degraded") }
        // 握手被 403 拒（AuthZ）：只提示一句，绝不进 refreshAuth（那是重新登录）
        c.onAuthZ = { code -> notice(dev.yoli.pam.ui.authzText(code)) }
    }

    /** hello_ok.roster：Core 当前的名册（以前只在登录 / 刷新令牌时更新，Core 加了入口要等十几个小时）。变了就存下并马上比一次入口 */
    private fun adoptRoster(r: kotlinx.serialization.json.JsonArray) {
        val s = store.session() ?: return
        val fresh = auth.parseSession(s.coreUrl, kotlinx.serialization.json.buildJsonObject {
            put("access_token", kotlinx.serialization.json.JsonPrimitive(s.accessToken)); put("roster", r)
        })
        if (fresh.roster.isEmpty() || (fresh.roster == s.roster && fresh.rosterKinds == s.rosterKinds)) return
        store.saveSession(s.copy(roster = fresh.roster, rosterKinds = fresh.rosterKinds))
        AppLog.i("Conn", "名册更新：" + fresh.roster.joinToString("，") { RouteDiag.label(it) })
        routeWatch.poke("roster")
    }

    /** 连着时按质量换入口（net/RouteWatch.kt）：定时、当前入口变差、名册变了时比一次，更好的入口等空闲时换过去 */
    val routeWatch: dev.yoli.pam.net.RouteWatch by lazy {
        dev.yoli.pam.net.RouteWatch(
            stats = AuthApi.stats,
            current = { client.connectedBase },
            candidates = {
                val s = store.session()
                if (s == null) emptyList<String>() to emptyMap() else {
                    val noise = AuthApi.pinOf(s.corePub) != null
                    RoutePolicy.collect(s.roster, emptyList(), s.coreUrl, noise, client.lanOnly).own to s.rosterKinds
                }
            },
            pick = { c, k -> auth.pick(c, k) },
            idle = { client.idle },
            switchTo = { client.switchTo(it) },
            log = { AppLog.i("Conn", it) },
            generation = { client.connectionGeneration },
        )
    }
    init { routeWatch.start(scope) }

    private fun credsOf(s: Session): Credentials {
        val pin = AuthApi.pinOf(s.corePub) // 有 Core 公钥就走 Noise 加密通道（中继只能走它）
        val c = Credentials(AuthApi.wsUrl(s.coreUrl, noise = pin != null), s.accessToken, nodeId, pin, AuthApi.normalize(s.coreUrl),
            route = AuthApi.routeOf(s.coreUrl, s.rosterKinds))
        val plan = RoutePolicy.collect(s.roster, emptyList(), s.coreUrl, pin != null, client.lanOnly)
        return withAlt(c, plan.all, s.rosterKinds)
    }

    /** 给凭据配上赛跑的下一条入口（首选 1.5 s 没 hello_ok 就并发起它，先成功的为准；net/EntryRace.kt）；名册里没有别的入口就不配。
     *  **只给带 access_token 的会话凭据用**：扫码加入的 hello 带一次性配对令牌，两条入口同时 hello 会让后到的那条被判「已用过」，
     *  先赢的那条若被取消还会存下作废的令牌（joinCredentials 因此不配 alt，CoreClient 也跳过 RaceTick）。 */
    private fun withAlt(c: Credentials, cands: List<String>, kinds: Map<String, String>): Credentials {
        return RoutePolicy.withAlternate(c, cands, kinds, AuthApi.stats, client.lanOnly)
    }

    /** 第几次「探测全没通、盲连一次」（EntryRace.blindPick 在候选里轮流）；连上就归零 */
    private var blindRound = 0

    /** 每次连接前的凭证：这次扫码 / 粘贴的加入链接还在窗口里（[CoreClient.beginJoin] 之后 60 s）就先按链接走；
     *  其余时候有会话就挑能通的地址，没有会话就免登录（只在本机 / 局域网成立）。
     *  **加入必须能盖过已存的会话**（w13 真机静默失败）：以前不管有没有在加入都先看会话，已登录、只是连不上旧 Core 的设备
     *  扫码 / 粘一条新的加入链接之后，配对令牌一次都发不出去——连接循环永远拿旧会话的令牌去连旧 Core，对面的 devices / members
     *  永远是 0 行，界面上也没有任何提示。用「加入窗口」而不是「pendingJoin 非空」当条件：窗口只由用户这次动作打开，
     *  上次残留的链接不会在下次冷启动时把设备悄悄改绑到另一台 Core；窗口结束后自然回到会话那条路。 */
    private suspend fun resolveCredentials(): Credentials {
        val joinOpId = client.joinOperationId
        if (client.joinWindowOpen()) pendingJoin()?.let { return joinCredentials(it, joinOpId) }
        store.session()?.let { return credsOf(reach(it)) }
        return credsOf(autoLogin())
    }

    // ---------- 扫码加入（user journey 6.2 / 6.3，CONTRACT「扫码加入」） ----------
    /** 配对失败的提示（配对码无效 / 过期 / 已用过、node_taken 设备标识被占、链接不对）；界面显示一行，下次扫码清掉。
     *  具体是哪一种由 [failJoin] 的 code 决定（P0-2：终态错误码要原样透传到文案层） */
    val joinError = MutableStateFlow<String?>(null)
    /** 上面那句提示对应的**原始错误码**（node_taken / unauthorized / …；网络不通时为 null）。
     *  界面靠它决定给哪个脱困按钮：node_taken → 「用新设备标识重试」，其余 → 「再试一次」。只放码，不放文案。 */
    val joinErrorCode = MutableStateFlow<String?>(null)
    /** 这一次加入「每条候选线路各自为什么没通」（url / kind / 原因码，net.ConnIssue.RouteTry）。
     *  [joinCredentials] 挑不到能通的地址时，把名册里每条地址的 [AuthApi.probeReason] 汇总到这里，
     *  首屏 / 连接遮罩据此逐条写出「局域网 192.0.2.23：超时」这类原因，而不是只写一句笼统的「连不上」。
     *  连上 / 换新链接时清空，不把上一轮的原因留在界面上。 */
    val joinDiag = MutableStateFlow<List<RouteTry>>(emptyList())
    /** 扫码加入时被 lan_only 按策略跳过的公网 / 中继入口：只显示「已跳过」，不算作试过或不可达。 */
    val joinSkipped = MutableStateFlow<List<String>>(emptyList())
    /** 这一次加入的进度（界面据此显示「正在连接…」/ 连不上，不再看连接循环里上一轮遗留的状态） */
    val joinProgress = MutableStateFlow(dev.yoli.pam.net.JoinProgress.Idle)

    /** 上一次扫码 / 粘贴的加入链接：加入失败后仍留着。P0-3 的「用新设备标识重试」要拿**同一条链接**重放
     *  （Core 在 node_taken 冲突时不消费一次性令牌，所以换个 node_id 再试一次通常就成）。
     *  不放回 store.pendingJoin：那个字段非空会让连接循环一直拿这张用不了的令牌重试，也挡住免登录那条退路。 */
    @Volatile var lastJoinLink: String? = null
    /**
     * 这一次加入链接自带的算力链接码（载荷可选 `s`，CONTRACT-1plusn §3.1 / 全链路输入链接 ≤ 1 次）。
     * **必须在 join() 那一刻取出**：`CoreClient` 先回调 onAuth（App 在这里清 `store.pendingJoin`），
     * 之后才回调 onConnected —— 到 onConnected 再读 pendingJoin 永远是空的，带 `s` 的链接就白带了。
     * `checkShareCode()` 用完即清（一次性）。
     * 声明位置在 init 之前：init 里那条连接状态的 collect 会经 retryJoin → join 读到它（InitOrderTest）。
     */
    @Volatile var joinShareCode: String? = null
        private set

    /** 已经替哪一条链接自动换过设备标识（见 [shouldAutoRotateOnTaken]）：同一条链接只自动换一次。
     *  换了链接（重新扫码 / 粘贴）值自然不同，下一轮又能自动换——那是另一条链接、另一份令牌，不构成死循环。
     *  不落盘：进程重启后重新扫码是用户动作，从「自动换一次」重新开始是对的。 */
    @Volatile private var autoRotatedLink: String? = null

    /** 第几次 [join]（每扫一次码 / 粘一次链接 / 重放一次链接都 +1）：连接循环那边的「这次加入见过 Connecting 没有」靠它判断是不是新一轮。
     *  只看 [joinProgress] 的变化不够——界面已经停在 Connecting 时再点一次加入（重放同一条链接）它不会变，guard 就不会重置。 */
    private val joinSeq = MutableStateFlow(0)

    /**
     * 界面看的「为什么没连上」（net/ConnIssue.kt）：线路全不通时列出试过的线路和原因；Core 明确拒绝时说明要重新登录。连上后清空。
     * 连接循环照常退避重试（网络可能自己恢复），这里只负责让人看得见卡在哪、并给出「换一个入口 / 重新登录」。
     */
    val connIssue = MutableStateFlow<ConnIssue?>(null)

    /** 本次用户加入操作最近一次解析的链接（只用于失败后按本轮真实探测结果填逐条诊断） */
    @Volatile private var activeJoinInfo: dev.yoli.pam.net.JoinInfo? = null

    /**
     * 403（AuthZ）就地提示的出口：MainScaffold 收、弹一条 Snackbar（不是 Toast，浮层页也盖得住）。
     * 与登录态完全无关——授权失败不清凭据、不跳配对页、不触发重新登录；这里只说一句「这件事不归你做」。
     * 来源：连接握手被 403 拒（[CoreClient.onAuthZ]）、登录 / 刷新被 403 拒（[AuthZException]）、取文件被 403 拒（[dev.yoli.pam.net.FileTransfer]）。
     */
    val notices = MutableSharedFlow<String>(extraBufferCapacity = 8)

    /** 同一条权限提示的去重窗口：一次失败风暴（握手 403 + 刷新 403 + 取文件 403 同一件事）只弹一条 */
    private val noticeLock = Any()
    private var noticeLast = ""
    private var noticeLastAt = 0L

    /** 发一条就地提示（空串丢弃：tr() 在没有 Context 时返回空串，别弹一片空白；同一句在 1 s 内只弹一次） */
    fun notice(text: String) {
        if (text.isBlank()) return
        val now = System.currentTimeMillis()
        synchronized(noticeLock) {
            if (text == noticeLast && now - noticeLastAt < NOTICE_QUIET_MS) return
            noticeLast = text
            noticeLastAt = now
        }
        notices.tryEmit(text)
    }

    init {
        // 连接循环里上一轮遗留的 Waiting 不算这次的结果：这次加入真正进过「连接中」之后又回到等待 / 被拒，才算连不上
        scope.launch {
            val guard = JoinAttemptGuard()
            // state × 本次加入进度 × 第几次加入：三路一起看，才能在「同一拍里旧终态 + 新 Connecting」时不误判
            val waves = kotlinx.coroutines.flow.combine(client.state, joinProgress, joinSeq) { st, jp, seq -> Triple(st, jp, seq) }
            waves.collect { (st, jp, seq) ->
                // 换了一轮加入（joinSeq +1）或 joinProgress 变了时 guard 自己归零；返回值 = 本次加入见过 Connecting 没有
                val sawConnecting = guard.observe(seq, jp, st)
                if (jp != dev.yoli.pam.net.JoinProgress.Connecting && jp != dev.yoli.pam.net.JoinProgress.Retrying) return@collect
                // P1-4：这一次加入停在了「连到的不是那台 / 版本对不上 / 已被移除」——原来这三支落在 else 里，
                // 首屏一直转「正在连接」，也没有任何出口。现在写成一次加入失败：文案 + 码，界面按码换脱困动作。
                // **只在本次加入真进过 Connecting 之后**才认这几个终态（和下面的 Waiting / AuthFailed 同一条守卫，见 [JoinAttemptGuard]）：
                // 上一轮停在 WrongCore / Removed / Outdated 时 client.state 一直挂着那个旧终态，join() 刚写进
                // joinProgress = Connecting 的这一拍就会被它判成「这次加入停住了」——刚写入的 pendingJoin 当场被清掉、
                // 界面打回 Unreachable + 旧错误卡，「重试 / 贴新链接」永远进不到真正的连接。
                if (sawConnecting) joinStopOf(st)?.let { (res, code) ->
                    AppLog.w("Join", "这次加入停在 ${st.javaClass.simpleName}（$code），按加入失败说清原因")
                    store.pendingJoin = null      // P2-5：别让连接循环拿这张用不了的令牌继续重探（它同时挡住免登录那条退路）
                    joinProgress.value = dev.yoli.pam.net.JoinProgress.Unreachable
                    joinErrorCode.value = code
                    joinError.value = tr(res)
                    return@collect
                }
                when (st) {
                    is dev.yoli.pam.net.ConnState.Connecting -> {}   // 已在上面记进 sawConnecting
                    // 60 秒内（每 2 秒一次）连不上只写「网络慢，正在重试」；窗口用完才是连不上
                    is dev.yoli.pam.net.ConnState.Waiting, is dev.yoli.pam.net.ConnState.AuthFailed ->
                        if (sawConnecting || jp == dev.yoli.pam.net.JoinProgress.Retrying) {
                            if (client.joinWindowOpen()) joinProgress.value = dev.yoli.pam.net.JoinProgress.Retrying
                            else {
                                // P2-5：判定「连不上」就清掉待用的加入链接——留着它，连接循环会一直拿这张
                                // 用不了的令牌重探（60 秒窗口每轮再来一次），也把免登录那条退路挡住了。
                                // lastJoinLink 不动：「再试一次」要重放同一条链接。
                                store.pendingJoin = null
                                joinProgress.value = dev.yoli.pam.net.JoinProgress.Unreachable
                                joinUnreachable()
                            }
                        }
                    else -> {}
                }
            }
        }
        // Core 对这一次加入回了终态错误码（P0-2：node_taken 等，CoreClient 已从紧跟的 close 4401 里保真带出来）：
        // 把原始码交给 failJoin 说清原因——node_taken 是「这台设备的标识在对方那里还占着名额」，不是「链接已失效或已用过」。
        // 首开卡死（wave12）：node_taken 在这里**先自动换一次设备标识重放**，用户不该被一句内部错误码拦住。
        // 能重放的事实依据：Core 在 node_taken 分支上不消费一次性令牌（auth.py::redeem_pairing —— 占用判定在删码之前，
        // 冲突就走异常、pairings 原样留着），所以「换 node_id + 同一条链接」是 Core 自己认的脱困路。
        scope.launch {
            client.state.collect { st ->
                if (st !is dev.yoli.pam.net.ConnState.JoinRejected) return@collect
                val rejectedOp = st.operationId
                if (rejectedOp != null && client.joinOperationId != rejectedOp) return@collect
                if (store.pendingJoin == null) return@collect
                if (shouldAutoRotateOnTaken(st.code, lastJoinLink, autoRotatedLink)) {
                    autoRotatedLink = lastJoinLink
                    AppLog.w("Join", "首次加入被判 ${st.code}：这台设备的旧标识在对方 Familiar 上还占着名额，自动换标识重放（第 2 次尝试，先不打扰用户）")
                    // 换标识 + 重放同一条链接：join() 会重新置 pendingJoin / joinSeq / Connecting，下一拍照常走这条 collect
                    if (retryJoinWithNewNode(preserveWindow = true)) return@collect
                    AppLog.w("Join", "自动换标识后没能重放这条链接（lastJoinLink 已失效），按失败讲给用户")
                }
                if (rejectedOp != null) failJoin(st.code, rejectedOp) else failJoin(st.code)
            }
        }
    }
    fun pendingJoin(): dev.yoli.pam.net.JoinInfo? = dev.yoli.pam.net.JoinLink.parse(store.pendingJoin)

    /** 扫到 / 粘贴到链接：存下来、立刻按链接里的名册和公钥去连。链接不对返回 false（不改状态）。
     *  [keepJoinWindow] = node_taken 自动换标识重放：保留本次用户操作的 60 s 截止时间与已验证候选，不重开新窗口。 */
    fun join(link: String?, keepJoinWindow: Boolean = false): Boolean {
        val l = dev.yoli.pam.net.JoinLink.find(link) ?: return false
        val info = dev.yoli.pam.net.JoinLink.parse(l) ?: return false
        // 先在 CoreClient 的 policyLock 内分配 / 保留用户加入操作并作废旧操作，再把新链接、候选、序号和进度在同一个临界区绑定到该操作：
        // 旧连接不能再提交这一步的新链接，credentials() 也不会在旧操作仍有效时先看到新链接。
        client.beginJoin(reset = !keepJoinWindow) { _ ->
            // 载荷可选自带的算力链接码在这里就先取出来：等 onConnected 再读 pendingJoin 已经晚了（onAuth 先把它清掉）
            joinShareCode = info.shareCode
            joinError.value = null
            joinErrorCode.value = null
            joinDiag.value = emptyList()   // 新一轮加入：上一轮逐条线路的原因作废
            joinSkipped.value = emptyList()
            activeJoinInfo = info
            // 新一轮加入：先换序号，再看进度——连接循环那边的「这次加入见过 Connecting 没有」必须在写入 Connecting 之前归零，
            // 否则上一轮停住的终态（WrongCore / Removed / Outdated）会抢在这一拍把刚写进去的 pendingJoin 判死
            joinSeq.value += 1
            joinProgress.value = dev.yoli.pam.net.JoinProgress.Connecting
            lastJoinLink = l
            store.pendingJoin = l
        }
        // P1：上一轮停在了整屏类终态（Removed / WrongCore / Outdated）时，连接循环睡在各自的唤醒通道上、不会再自己醒：
        // 原来只叫 Removed 那一条，扫码 / 粘贴 / 「再试一次」在 WrongCore、Outdated 上就永久失效。现在按当前状态全叫醒，
        // 再统一 reconnectNow(user = true)——Outdated 只认用户亲手点的重试（CoreClient.waitUserRetry），
        // 新的链接本身就是一次用户动作，所以要带 user = true。
        wakeJoinStopped()
        client.reconnectNow(user = true)
        // 现在还连着旧 Core 时，reconnectNow 只是叫醒「等下一轮」的通道，连接循环正停在 connectOnce 里等帧：不掐掉这条连接，
        // 新的加入链接要等它自己断了才生效。扫码 / 粘贴是明确要换到新 Core，直接换（forceReconnect 对有进行中回合的先探后断）。
        if (client.state.value is dev.yoli.pam.net.ConnState.Connected) client.forceReconnect()
        return true
    }

    /** 按当前 [ConnState] 叫醒连接循环的终态等待（见 [joinWakeOf]）：Removed → rejoin（配对令牌登录会清掉移除标记）、
     *  WrongCore → resolveWrongCore（放下「不是那台」的选择页，重新走登录 + 选路）。其余状态没事可做。 */
    private fun wakeJoinStopped() {
        when (joinWakeOf(client.state.value)) {
            JoinWake.Rejoin -> client.rejoin()
            JoinWake.ResolveWrongCore -> client.resolveWrongCore()
            JoinWake.None -> {}
        }
    }

    /** 首屏「再试一次」在没有链接可重放时的出口：按当前状态叫醒终态等待，再让 Outdated 认这次用户动作。
     *  和 [join] 走同一套唤醒 + reconnectNow(user = true)，两条路的脱困行为不会各说各话。 */
    fun wakeJoinStoppedAndReconnect() {
        wakeJoinStopped()
        client.reconnectNow(user = true)
    }

    /** 首屏「再试一次」：拿**同一条链接**重放。没有链接（还没扫过）返回 false，由界面改走「扫码 / 粘贴」。 */
    fun retryJoin(): Boolean = lastJoinLink?.let { join(it) } ?: false

    /**
     * 换设备标识 + 重放同一条链接（P0-3 的手动出口，也是首开 node_taken 的**自动**脱困路，见 init 里那条 collect）：
     * Core 回 node_taken 时它没有消费一次性令牌——占着名额的是这台设备**现在这个** node_id。换一个新的、落盘，再用**同一条链接**重放一遍。
     * 不动 store.pendingJoin 以外的任何东西：会话、入口、其它本机数据都不受影响。返回 false = 没有可重放的链接。
     */
    fun retryJoinWithNewNode(preserveWindow: Boolean = false): Boolean {
        val l = lastJoinLink ?: return false
        rotateNodeId()
        return join(l, keepJoinWindow = preserveWindow)
    }

    /** 换一个本机 node_id 并落盘（键名与数据的真源是 data/SecureStore.nodeId）。返回新的标识，只为日志 / 界面确认。 */
    private fun rotateNodeId(): String {
        val fresh = "android-" + java.util.UUID.randomUUID()
        runCatching {
            app.getSharedPreferences("pam_plain", android.content.Context.MODE_PRIVATE).edit()
                .putString("node_device_id", fresh).apply()
        }.onFailure { AppLog.w("Join", "新的设备标识没写进本机存储：${it.message}") }
        rotatedNodeId = fresh
        nodeIdValue = fresh
        AppLog.w("Join", "node_taken 脱困：换成新的设备标识 $fresh，重放同一条加入链接")
        return fresh
    }

    /** 用链接里的有效候选构造本轮加入计划：中继不做独立 HTTP health，交给 CoreClient 直接以真实 WS/Noise msg2 验证；
     *  直连候选的匿名 health 由 CoreClient 按本轮候选执行（结果归属本轮，不读全局 probeFail 做决定）。
     *  带一次性配对令牌的凭据只放进 [Credentials.joinCandidates]，不套 withAlt 竞速；唯一带令牌的 hello 由 CoreClient 串行发放。 */
    private suspend fun joinCredentials(j: dev.yoli.pam.net.JoinInfo, operationId: Long): Credentials {
        val pin = AuthApi.pinOf(j.corePub) ?: run { failJoin(expectedOperationId = operationId); throw java.io.IOException("链接里的公钥不对") }
        val raw = j.urls.filter { !AuthApi.publicOnly || AuthApi.isPublic(it) }
        val policyLanOnly = client.lanOnly
        val cands = RoutePolicy.effective(raw, policyLanOnly, noise = true)
        if (cands.isEmpty()) {
            if (client.joinWindowOpen()) {
                val current = client.updateJoinIfCurrent(operationId) {
                    joinDiag.value = emptyList()
                    joinSkipped.value = RoutePolicy.lanOnlySkipped(raw, policyLanOnly)
                    joinProgress.value = dev.yoli.pam.net.JoinProgress.Retrying
                }
                if (!current) throw java.io.IOException("加入操作已更新")
                throw dev.yoli.pam.net.JoinRetryLater("没有符合当前网络策略的加入入口")
            }
            val current = client.updateJoinIfCurrent(operationId) {
                joinDiag.value = emptyList()
                joinSkipped.value = RoutePolicy.lanOnlySkipped(raw, policyLanOnly)
                store.pendingJoin = null
                joinProgress.value = dev.yoli.pam.net.JoinProgress.Unreachable
            }
            if (!current) throw java.io.IOException("加入操作已更新")
            joinUnreachable(operationId)
            throw java.io.IOException("没有符合当前网络策略的加入入口")
        }
        val trusted = client.joinTrustedBases().map(AuthApi::normalize).toSet()
        // 既有入口优先级：低档位（LAN / 本机）先于公网，中继最后；同档内本轮已验证候选优先（node_taken 自动重放免 health），其余保名册顺序。
        val ordered = cands.withIndex().sortedWith(compareBy<IndexedValue<String>>(
            { AuthApi.routeTier(RoutePolicy.kindOf(it.value, j.kinds)) },
            { if (AuthApi.normalize(it.value) in trusted) 0 else 1 },
            { it.index },
        )).map { it.value }
        val list = ordered.map { base ->
            val norm = AuthApi.normalize(base)
            JoinCandidate(
                base = norm,
                wsUrl = AuthApi.wsUrl(norm, noise = true),
                route = AuthApi.routeOf(norm, j.kinds),
                kind = RoutePolicy.kindOf(norm, j.kinds),
                trusted = norm in trusted,
            )
        }
        val current = client.updateJoinIfCurrent(operationId) {
            joinSkipped.value = RoutePolicy.lanOnlySkipped(raw, policyLanOnly)
            joinDiag.value = emptyList()
            AuthApi.known = cands // 扫码期间的同核回落只用当前策略允许的候选
        }
        if (!current) throw java.io.IOException("加入操作已更新")
        val primary = list.first()
        return Credentials(
            wsUrl = primary.wsUrl, accessToken = "", nodeId = nodeId, pin = pin,
            base = primary.base, route = primary.route,
            pairingToken = j.token, displayName = displayName,
            joinCandidates = list,
        )
    }

    /** 加入失败时的文案（P0-2）：node_taken 不能再说成「链接已失效或已用过」——链接根本没被消费，
     *  占着名额的是这台设备的 node_id（脱困：换新设备标识 / 重新生成链接，见 P0-3）。其余码保持原文案。
     *  同时把原始码记进 [joinErrorCode]，界面按码给不同的脱困按钮。 */
    private fun applyFailedJoinState(code: String?) {
        activeJoinInfo = null
        store.pendingJoin = null
        // 加入码已失效时只接受新链接。node_taken 没有消费加入码，仍可换标识重试。
        if (code != JOIN_NODE_TAKEN) lastJoinLink = null
        joinProgress.value = dev.yoli.pam.net.JoinProgress.Idle
        joinErrorCode.value = code
        joinError.value = when (code) {
            JOIN_NODE_TAKEN -> tr(R.string.join_node_taken)
            else -> tr(R.string.join_failed)
        }
    }

    private fun failJoin(code: String? = null, expectedOperationId: Long? = null) {
        // 结束操作与清 App 侧绑定在同一把 policyLock 内完成；旧轮次传自己的操作 ID，不会清掉新扫码的链接。
        val ended = if (expectedOperationId != null) {
            client.endJoin(expectedOperationId) { applyFailedJoinState(code) }
        } else {
            client.endJoin(null) { applyFailedJoinState(code) }
        }
        if (!ended) return
        if (code != null) AppLog.w("Join", "这次加入被拒：$code")
    }

    /** 加入没连上（不是被拒）：首屏的 JoinEntry 有一行错误文案，但用户也可能是从设备页 / 「接上我的服务器」扫码进来的，
     *  那个对话框在 join() 返回 true 的一刹那就关了 —— 这条 Toast 是唯一一定看得见的一句话（w13：静默失败）。 */
    private fun joinUnreachable(expectedOperationId: Long? = null) {
        var msg = ""
        val apply = {
            activeJoinInfo?.let { j ->
                val raw = j.urls.filter { !AuthApi.publicOnly || AuthApi.isPublic(it) }
                val cands = RoutePolicy.effective(raw, client.lanOnly, noise = true)
                joinDiag.value = joinDiagOf(cands, j.kinds)
            }
            msg = tr(R.string.join_unreachable)
            joinError.value = msg
        }
        if (expectedOperationId != null) {
            if (!client.updateJoinIfCurrent(expectedOperationId) { apply() }) return
        } else apply()
        scope.launch(Dispatchers.Main) { android.widget.Toast.makeText(app, msg, android.widget.Toast.LENGTH_LONG).show() }
    }

    /** job.progress 进度与动态预取（net/Jobs.kt） */
    val jobs = dev.yoli.pam.net.Jobs(client, scope, viewCache).also { it.start() }
    init {
        // 形象状态源随 Graph 订阅（连上后拉 design.policy.get、收 design.updated）：形象未知时只画透明占位、没有形象进组合，
        // 不能等形象组合来 bind，否则 policy 永远拉不到、永远是占位；之后形象组合里的 bind 因 bound === client 直接返回
        dev.yoli.pam.ui.soul.SoulStore.bind(client, scope, app)
    }

    fun isForeground(): Boolean =
        ProcessLifecycleOwner.get().lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)

    /** 主界面正显示的 tab（盖着设置等浮层时为 null），MainScaffold 写 */
    @Volatile var visibleTab: dev.yoli.pam.ui.Tab? = null
    /** 聊天 tab 上正显示的会话（主聊天写 "main"），MainScaffold 写 */
    @Volatile var visibleChatSession: String? = null
    /** 用户正看着这一页：App 在前台且停在这个 tab（§4.1，和 web 的“聚焦且在动态页”一致） */
    private fun inView(t: dev.yoli.pam.ui.Tab) = isForeground() && visibleTab == t
    /** 正看着这个会话：在聊天 tab 且停在同一个会话（同 web inViewSession、macOS Shell.viewing(session:)）；停在旁聊时主聊天来的消息照弹 */
    private fun inViewSession(sid: String) = inView(dev.yoli.pam.ui.Tab.Chat) && visibleChatSession == sid

    /**
     * 每次连之前挑一个地址（docs/design/conn-route.md：档位先，同档按各入口最近的成功率和延迟），换了就记进会话；都不通抛错交给退避重试。
     * 握手不通、连着时断开、请求超时都记在那条入口的质量里（AuthApi.stats），不再是「刚坏过就 2 分钟不用」的硬标记。
     */
    private suspend fun reach(s: Session): Session {
        // 会话自己的地址（名册 + 上次地址 + 构建种子）全不通时，再试用户自选入口：会话里的 Core 可能已经不在了
        // （11-11 真机：会话只剩一台临时 Core 的地址，填过的入口明明通却没人试）。自选入口若是另一台 Core，令牌会被拒，走 refresh → 重新登录
        val noise = AuthApi.pinOf(s.corePub) != null // 钉着 Core 公钥：公网明文入口（http://公网IP:端口，国内入口）也参选，见 AuthApi.candidates
        // 候选、探活、恢复、备用连接、换入口、诊断全部走 RoutePolicy 这一份有效线路策略：
        // Core 说过只允许局域网后，公网 / 中继只作为「策略跳过」保留在诊断里，不探、不握手、不盲连。
        val plan = RoutePolicy.collect(s.roster, listOfNotNull(store.customEntry()?.url), s.coreUrl, noise, client.lanOnly)
        // 刚才还连着、现在断了（CoreClient.takeResume），或 RouteWatch 刚选好要换过去的入口：直接连它，不把名册探一遍。
        // 取之前先过有效候选策略（4403 后旧公网线路不算可恢复）；已有记录看得出别的入口明显更好时不直连，重新选。
        val resume = client.takeResume { r ->
            RoutePolicy.canResume(r, plan) && !AuthApi.betterKnown(r, plan.own, s.rosterKinds, AuthApi.stats)
        }
        val round = blindRound
        return when (val d = RoutePolicy.choose(
            session = s,
            candidates = plan,
            resume = resume,
            stats = AuthApi.stats,
            pick = { c, k -> auth.pick(c, k) },
            reasonOf = AuthApi::probeReason,
            blindRound = round,
        )) {
            is RoutePolicy.Choice.Chosen -> {
                blindRound = 0
                if (d.fallback) AppLog.i("Conn", "会话里的地址都不通，改走自选入口 ${RouteDiag.label(d.base)}")
                if (d.base == AuthApi.normalize(s.coreUrl)) s else s.copy(coreUrl = d.base).also { store.saveSession(it) }
            }
            is RoutePolicy.Choice.Unreachable -> {
                blindRound++
                noRoute(d.issue)
                // 探测全没通（health 上限 https 8 s / http 3 s，比一次真握手的 20 s 紧）：探测超时 / 说不清的入口不等于连不上，挑一条真去握手，各入口轮流
                // （被拒绝、DNS 解析不了、证书不对这类立刻有结论的不盲连）。不改会话里的地址：没验证过的入口不记
                d.blindBase?.let { b ->
                    AppLog.i("Conn", "探测都没通，直接试握手 ${RouteDiag.label(b)}")
                    return s.copy(coreUrl = b)
                }
                throw java.io.IOException(
                    if (d.issue.tried.isEmpty() && d.issue.lanOnlySkipped.isNotEmpty()) "Core 只允许局域网（lan_only），没有可用的局域网入口"
                    else "局域网和公网地址都连不上",
                )
            }
        }
    }

    /** 用户点了「重新登录」：+1，MainActivity 看到后没有任何入口就回首次打开的分流页 */
    val relogins = MutableStateFlow(0)

    /**
     * 线路没通时给界面一个原因。tried 只有真实探过但失败 / 盲连选过的线路；lanOnly 策略跳过的公网 / 中继只进
     * [ConnIssue.Unreachable.lanOnlySkipped]，绝不冒充「试过」。日志也把两段分开写。
     */
    private fun noRoute(tried: List<RouteTry>, lanOnlySkipped: List<String> = emptyList()) =
        noRoute(RoutePolicy.issue(tried, lanOnlySkipped))

    private fun noRoute(issue: ConnIssue.Unreachable) {
        if (connIssue.value != issue) {
            val triedText = issue.tried.joinToString("；") { "${RouteDiag.label(it.url)}(${it.kind ?: "-"}) ${it.reason}" }
            val skippedText = if (issue.lanOnlySkipped.isEmpty()) "" else
                "；Core 只允许局域网（lan_only），这一轮按策略没试：" + issue.lanOnlySkipped.joinToString("，") { RouteDiag.label(it) }
            AppLog.i("Conn", "线路全不通：$triedText$skippedText")
        }
        if (connIssue.value !is ConnIssue.Rejected) connIssue.value = issue // 已经知道是被拒绝（等着重新登录）时不盖掉原因
    }

    /** 设置里「退出登录」：Core 已作废这台的令牌（auth.logout），这里丢掉本机会话、绑定和手边票，断开后重新走登录（本机 / 局域网免登录照旧自动回来，别处要一次性加入链接）。设备仍在名册里 */
    fun signedOut() {
        AppLog.i("Conn", "用户退出登录：清掉本机登录会话与设备绑定")
        runCatching { dev.yoli.pam.hands.shell.ShellChannel.restoreWirelessDebugging(app) }.onSuccess { AppLog.i("Conn", "退出登录：无线调试开关 $it") }
        relogin(keepBinding = false)
    }

    /** 「重新登录」：丢掉这台设备存着的登录（默认只清会话、保留设备绑定，自选入口和其他本机数据不动）；主动退出传 keepBinding = false 连绑定一起清 */
    fun relogin(keepBinding: Boolean = true) {
        AppLog.i("Conn", "用户点了重新登录：清掉本机登录会话")
        store.clearSession(keepBinding = keepBinding)
        viewCache.clear()
        connIssue.value = null
        AuthApi.stats.clear()
        relogins.value++
        client.reconnectNow()
    }

    /**
     * 被移除页「用我自己的 Familiar」：装的是别人转来的包、连进了别人的 Core 时用。丢掉登录和自选入口，包里的入口随之不再生效（AuthApi.trustSeed），
     * 回首开分流页从头配自己的；最近问过的分享算力链接交回暂存，首开页先引导去电脑上装 Familiar，加入自己的 Core 后再问一次加不加。
     */
    fun useOwnFamiliar() {
        AppLog.i("Conn", "用户点了用我自己的 Familiar：丢掉原来那台 Core 的登录和入口")
        store.clearCustomEntry()
        store.clearBindingAndSession()
        viewCache.clear()
        connIssue.value = null
        AuthApi.stats.clear()
        if (sharePrompt.toAsk() == null) dev.yoli.pam.ui.ShareCode.reopenLast(app)?.let { sharePrompt.onClipboard(it) }
        relogins.value++
        client.reconnectNow()
    }

    /** 选择页「继续用原来的 Familiar」：回到原来那台（绕开刚连到的地址）重新连 */
    fun keepBound() {
        val wrong = (client.state.value as? ConnState.WrongCore)?.base?.let(AuthApi::normalize)
        if (wrong != null && store.customEntry()?.url?.let(AuthApi::normalize) == wrong) {
            AppLog.i("Conn", "继续用原来的 Familiar：丢掉指向另一台 Core 的自选入口")
            store.clearCustomEntry()
        }
        AppLog.i("Conn", "用户选了继续用原来的 Familiar")
        client.resolveWrongCore()
        client.reconnectNow(user = true)
    }

    /** 选择页「换到这个 Familiar」：丢掉原来的登录、手边票和绑定，以刚连到的地址为入口重新登录、绑到它（原来那台的聊天不会带过来）。中继地址换不了（和 web 一致，选择页不给这个按钮，改给回首启重新加入） */
    fun switchHere(base: String?) {
        AppLog.i("Conn", "用户选了换到这个 Familiar")
        store.clearBindingAndSession()
        viewCache.clear()
        if (!base.isNullOrBlank() && !AuthApi.isRelay(base)) store.saveCustomEntry(base, "", "")
        connIssue.value = null
        AuthApi.stats.clear()
        client.resolveWrongCore()
        client.reconnectNow(user = true)
    }

    /** 用户自己连过的地址：上次会话的地址，没有就用首开分流填的 / 认领的入口；都没有是 null */
    fun savedCoreUrl(): String? = store.lastCoreUrl() ?: store.customEntry()?.url

    /** 一个能连的地址都没有（没连过、没填过入口、构建没注入种子、不是调试直连）：首次打开走分流页，连接循环不对外发请求 */
    fun unconfigured(): Boolean = savedCoreUrl() == null && AuthApi.BOOTSTRAP.isEmpty() && AuthApi.override() == null

    /** 登录用哪个地址：先挑能通的；都不通就用调试直连、首个种子或用户连过的地址，交给登录报网络错误重试；一个都没有不发请求 */
    private suspend fun loginBase(): String {
        if (unconfigured()) throw java.io.IOException("还没有连接过任何 Core")
        // 自选入口、构建种子、上次会话的地址都试（以前有上次地址就不看自选入口：上次那台不在了就永远登不上）
        val plan = RoutePolicy.collect(listOfNotNull(store.customEntry()?.url), emptyList(), store.lastCoreUrl(), noise = false, lanOnly = client.lanOnly)
        auth.pick(plan.own)?.let { return it }
        noRoute(plan.own.map { RouteTry(it, AuthApi.urlKind(it), AuthApi.probeReason(it) ?: RouteDiag.UNREACHABLE) }, plan.lanOnlySkipped)
        return AuthApi.override() ?: AuthApi.DEFAULT_CORE_URL ?: AuthApi.normalize(savedCoreUrl()!!)
    }

    /** 免登录：换令牌（Core [auth] auto_login，本机 / 局域网生效）；地址挑能通的。
     *  公网入口不免登录（401 / 503）：统一登录之后这台手机唯一的进场方式是电脑给的一次性加入链接（没有静态凭据、没有确认码），
     *  所以这里如实抛 [dev.yoli.pam.net.JoinRequiredException]，界面落到「这台手机还没有加入」页（扫码 / 粘贴链接）。 */
    private suspend fun autoLogin(): Session {
        val base = loginBase()
        return try {
            auth.login(base, nodeId, displayName).also { store.saveSession(it) }
        } catch (e: AuthException) {
            // 401（或 token_* 码）与 503 才是「先去电脑拿加入链接」；403 与 5xx 不是登录问题，照原样抛给界面
            if (!dev.yoli.pam.net.ApiError.joinRequired(e.status)) throw e
            throw dev.yoli.pam.net.JoinRequiredException()
        } catch (e: dev.yoli.pam.net.AuthZException) {
            notice(e.message?.takeIf { it.isNotBlank() } ?: dev.yoli.pam.ui.authzText(e.code)) // 403：只提示一句，不清凭据、不跳配对页
            throw e
        }
    }
    /** 乙链路（2.4 + 4.4）：Core 就绪后待兑换的 FAMILIAR- 算力链接；非空时 UI 弹隐私确认框（只在内存里，框显示后落盘的暂存就清掉了） */
    val pendingShareCode = MutableStateFlow<String?>(null)
    /** 「接受算力分享」同一个算力链接只问一次：暂存在 SecureStore，已处理清单在 ShareCode（和聊天页剪贴板提示共用） */
    val sharePrompt = dev.yoli.pam.ui.SharePromptOnce(object : dev.yoli.pam.ui.SharePromptOnce.Io {
        override var pending: String?
            get() = store.pendingShareCode
            set(v) { store.pendingShareCode = v }
        override fun handled(code: String) = dev.yoli.pam.ui.ShareCode.dismissed(app, code)
        override fun markHandled(code: String) = dev.yoli.pam.ui.ShareCode.dismiss(app, code)
    })
    /** 连上 Core 后（每次重连都会调）/ 已连着时点开算力链接：有没处理过的暂存算力链接才弹确认框。
     *  处理过的不弹；Core 说这个算力链接已经加过（models.share_known；旧 Core 没有这个方法、或 5 s 没回，按没加过）也不弹，直接记为已处理 */
    suspend fun checkShareCode() {
        // 可选的 `s`（CONTRACT-1plusn §3.1 / 全链路输入链接 ≤ 1 次）：加入链接自带的算力链接码在这里落进待兑换暂存，
        // 下面照常弹确认框 —— 用户不用为算力再贴第二条链接。已处理过的 onJoinPayload 返回 false，不重复弹。
        // 先读 join() 那一刻取出来的 joinShareCode：onAuth 已经把 store.pendingJoin 清掉了，只看它就是永远读不到（P1-a）。
        // 旧路径（pendingJoin 还在，比如加入中断后重启）仍然兜底。
        val fromJoin = joinShareCode ?: store.pendingJoin?.let { dev.yoli.pam.net.JoinLink.shareCodeIn(it) }
        joinShareCode = null // 一次性：这一次连接用过就不留
        fromJoin?.let { sharePrompt.onJoinPayload(it) }
        val code = sharePrompt.toAsk() ?: return
        if (pendingShareCode.value == code) return
        val known = runCatching {
            (client.request("models.share_known", dev.yoli.pam.proto.jsonOf("code" to code), timeoutMs = 5_000)["known"] as? kotlinx.serialization.json.JsonPrimitive)?.content == "true"
        }.getOrDefault(false)
        if (known) {
            sharePrompt.shown(code)
            // 用户点开的算力链接（不是剪贴板里认出来的）：已经在使用顺序里也要说一声，不能只把 App 拉到前台什么都不提示（S19）
            if (linkShareCode == code) kotlinx.coroutines.withContext(Dispatchers.Main) {
                android.widget.Toast.makeText(app, app.getString(R.string.shr_link_known), android.widget.Toast.LENGTH_LONG).show()
            }
        } else if (sharePrompt.toAsk() == code) pendingShareCode.value = code
        if (linkShareCode == code) linkShareCode = null
    }
    /** 刚点开的算力链接里的码（MainActivity.openShareLink 记下，checkShareCode 用完清掉） */
    @Volatile var linkShareCode: String? = null
    fun askShareCode() { scope.launch { checkShareCode() } }
    /**
     * 这台设备被移除后用户点「重新连接」（settings-devices §7.4）：带 rejoin 登录，成功后恢复连接循环；失败抛给界面提示。
     * 公网入口不免登录又没有别的进场通道（没有静态凭据、没有确认码）：抛 [dev.yoli.pam.net.JoinRequiredException]，
     * 界面落到「重新扫码 / 粘贴加入链接」——电脑设备页「添加手机」给的一次性链接就是重新进场的唯一方式。
     */
    suspend fun rejoin() {
        val base = loginBase()
        val s = try {
            auth.login(base, nodeId, displayName, rejoin = true)
        } catch (e: AuthException) {
            if (!dev.yoli.pam.net.ApiError.joinRequired(e.status)) throw e
            throw dev.yoli.pam.net.JoinRequiredException()
        } catch (e: dev.yoli.pam.net.AuthZException) {
            notice(e.message?.takeIf { it.isNotBlank() } ?: dev.yoli.pam.ui.authzText(e.code)) // 403：权限不够不等于设备被移除，别把「重新连接」说成失败原因
            throw e
        }
        store.saveSession(s)
        client.rejoin()
    }

    private fun rejected(r: CoreClient.Rejection?) {
        val cause = if (r?.coreChanged == true) ConnIssue.Rejected.Cause.CORE_CHANGED else ConnIssue.Rejected.Cause.TOKEN
        if (connIssue.value !is ConnIssue.Rejected) AppLog.i("Conn", "Core 拒绝了本机存的登录（${cause.name.lowercase()}：${r?.message ?: "-"}），重新登录")
        connIssue.value = ConnIssue.Rejected(cause)
    }

    /** hello 被拒：先用刷新令牌换；刷新令牌也失效就重新自动登录，并记下原因（[connIssue]）。 */
    private suspend fun refresh(): Boolean {
        // 扫码加入的 hello 被拒（配对码无效 / 过期 / 已用过）：只清这次失败操作绑定的链接，不碰期间新扫码的链接
        if (store.session() == null && store.pendingJoin != null) { failJoin(expectedOperationId = client.authFailureOperationId); return true }
        val s = store.session()?.let { try { reach(it) } catch (_: java.io.IOException) { it } }
        return try {
            val fresh = s?.takeIf { it.refreshToken.isNotBlank() }?.let {
                try { auth.refresh(it.coreUrl, it.refreshToken, nodeId) } catch (_: AuthException) { null }
            }
            if (fresh != null) store.saveSession(fresh) else {
                // Core 明确不认这台设备存着的登录（hello 被拒 + 刷新也被拒 / Core 公钥变了）：不是网络问题，界面按「需要重新登录」说明原因；
                // 在局域网会静默免登录成功（连上即清），在公网入口则停在「这台手机还没有加入」页（要一次性加入链接）
                if (s != null) rejected(client.lastRejection)
                autoLogin()
            }
            true
        } catch (_: AuthException) {
            false
        } catch (e: dev.yoli.pam.net.DeviceRemovedException) {
            throw e // 设备已被移除：交给 CoreClient 停在 Removed
        } catch (e: dev.yoli.pam.net.WrongCoreException) {
            throw e // 连到的不是设备加入的那台：交给 CoreClient 停在 WrongCore（整屏问用户），不重试、不换绑定
        } catch (e: dev.yoli.pam.net.AuthZException) {
            // 403（授权类）：刷新被拒不等于登录失效 —— 不清会话、不重新登录，只提示一句，过一会儿再试（这 5 秒是让界面那句话留得住，不是网络等待）
            notice(e.message?.takeIf { it.isNotBlank() } ?: dev.yoli.pam.ui.authzText(e.code))
            delay(5_000)
            true
        } catch (_: Exception) {
            // 网络不可达：保留会话，直接返回 false 交回调用方按退避重连。
            // 以前这里 delay(5_000) 再返回 true，等于假装刷新成功、白等 5 秒，看着像卡住了（CORE-309）
            AppLog.i("Conn", "刷新登录时网络不可达，不等了：按退避下一轮再连")
            false
        }
    }

    /** 登记自选中继入口：存 customEntry、把中继地址插到名册最前、钉 core_pub，立刻重连。 */
    fun adoptOwnMachine(hostId: String, corePub: String, relayUrl: String = Endpoints.relayUrl()) {
        val entryUrl = relayUrl.trimEnd('/') + "/h/$hostId"
        store.saveCustomEntry(entryUrl, hostId, corePub)
        val s = store.session() ?: return client.reconnectNow() // 还没会话：自动登录从这条入口开始
        val roster = listOf(entryUrl) + s.roster.filter { it != entryUrl }
        val pub = corePub.ifBlank { s.corePub }
        store.saveSession(s.copy(coreUrl = entryUrl, roster = roster, corePub = pub, rosterKinds = s.rosterKinds + (entryUrl to "relay")))
        client.reconnectNow()
    }

    /** 取消自选入口：清掉 customEntry，把会话名册里中继入口去掉、恢复原 coreUrl。 */
    fun clearOwnMachine() {
        store.clearCustomEntry()
        val s = store.session() ?: return
        val relay = s.roster.firstOrNull { it.contains("/h/") }
        if (relay == null) return
        val roster = s.roster.drop(1)
        val coreUrl = roster.firstOrNull() ?: s.coreUrl
        store.saveSession(s.copy(coreUrl = coreUrl, roster = roster))
        client.reconnectNow()
    }

    /** 上次报给 Core 的系统授权状态（settings-permissions 4.14）；权限页回到前台读到变化时调 reportPermissions 重报 */
    @Volatile private var lastPerms: Map<String, String> = emptyMap()
    @Volatile private var lastDefaultAssistant: Boolean? = null
    fun reportPermissions() {
        if (client.state.value !is dev.yoli.pam.net.ConnState.Connected) return
        if (dev.yoli.pam.ui.SysPerms.report(app) == lastPerms && dev.yoli.pam.ui.DefaultAssistant.held(app) == lastDefaultAssistant) return
        scope.launch { registerNode() }
    }

    /** 上次 node.register 成功报上去的命令名：模块开关变了但要报的命令没变（比如 hello_ok 刚带来同一张表）就不重报 */
    @Volatile private var lastCommands: Set<String>? = null

    /** 高敏手机模块（node/PhoneModules）开关变了（模块表或无限制模式）：命令表只随 node.register 上报，所以重新登记一次（命令 + 权限），再报能力（数据源开没开）；不用重启 App。
     *  首个值是启动时的缓存表，连上时 onConnected 已经会登记，这里跳过；没连着时不报，连上时 onConnected 按当时的开关报 */
    fun watchPhoneModules() {
        scope.launch {
            dev.yoli.pam.node.PhoneModules.switchesFlow
                .map { it.snapshot() }
                .distinctUntilChanged()
                .drop(1)
                .collect {
                    if (client.state.value !is dev.yoli.pam.net.ConnState.Connected) return@collect
                    val commands = node.specs(dev.yoli.pam.ui.DefaultAssistant.held(app)).map { it.name }.toSet()
                    if (commands == lastCommands) return@collect
                    AppLog.i("Node", "手机功能模块开关变了，重新上报命令和权限")
                    registerNode()
                }
        }
    }

    /** 能渲染的卡（cards-widgets §2.6）+ 主动上报数据源开关（node/DataSources）+ 应用内 UI 遥控命令（node/UiCommands）：Core 只记录，失败不重试。
     *  不带 device_commands：命令已经由 node.register 报过 */
    fun reportCapabilities() {
        if (client.state.value !is dev.yoli.pam.net.ConnState.Connected) return
        scope.launch {
            runCatching { client.request("client.register_capabilities", jsonOf("client_id" to nodeId, "platform" to "android",
                "capabilities" to jsonOf("rendering" to jsonOf("supported_presentations" to JsonArray(dev.yoli.pam.ui.SUPPORTED_PRESENTATIONS.map { kotlinx.serialization.json.JsonPrimitive(it) }),
                    "supported_inline_presentations" to JsonArray(listOf(kotlinx.serialization.json.JsonPrimitive("option")))),
                    "data_sources" to dev.yoli.pam.node.DataSources.capabilities(app)))) }
        }
    }

    /** 节点登记：最多 6 次，退避 5→60 s（照搬 HatchNodeClient）。 */
    private suspend fun registerNode() {
        var d = 5_000L
        repeat(6) {
            val specs = node.specs(dev.yoli.pam.ui.DefaultAssistant.held(app))
            val ok = runCatching {
                client.request("node.register", jsonOf(
                    "node_id" to nodeId,
                    "display_name" to displayName,
                    "platform" to "android",
                    "commands" to JsonArray(specs.map { it.toJson() }),
                    "permissions" to dev.yoli.pam.ui.SysPerms.report(app).also { lastPerms = it }.let(dev.yoli.pam.ui.SysPerms::toJson),
                ))
            }.isSuccess
            if (ok) {
                lastCommands = specs.map { it.name }.toSet()
                lastDefaultAssistant = dev.yoli.pam.ui.DefaultAssistant.held(app)
                // 能渲染的卡（cards-widgets §2.6）：Core 只记录，失败不重试
                reportCapabilities()
                dev.yoli.pam.node.DataSources.retryCoreOff(null, "重新连上 Core") // 之前被 Core 回 source_off 停采的源，每次连上都再试一次（还关着 Core 会再回 source_off）
                dev.yoli.pam.node.DataSources.flush() // 断线期间攒下的主动上报
                dev.yoli.pam.node.DataBackfill.kick(app) // 没报完的存量回填接着报
                dev.yoli.pam.node.ImageReader.kick(app, fresh = true) // 读图：登记两个图片源，条件满足就读一轮
                return
            }
            delay(d)
            d = (d * 2).coerceAtMost(60_000)
        }
    }

    /** 助理名字（Core identity.get，IDENTITY.md 的「名字」）：努力工作中、回复按钮、空态、读屏前缀用；用户给助理改名后 identity.updated 触发重拉。侧栏品牌和 App 名不跟着改 */
    private val identityKv = dev.yoli.pam.ui.PlainKv.of(app)
    private val cachedIdentity = IdentityCache.load(identityKv) // 冷启动先用上次核实的身份
    val assistantName = MutableStateFlow(cachedIdentity?.name ?: IdentityCache.DEFAULT_NAME)
    /** 名字是否已知（读到缓存或 identity.get 回来过）：首次安装时顶栏胶囊先画透明占位，避免自定义名字闪烁 */
    val assistantNameKnown = MutableStateFlow(cachedIdentity != null)
    /** 签名 emoji（IDENTITY.md「签名 emoji」，未设为 null）：和名字一起显示在顶栏名字胶囊、通知标题（P-EMO-1） */
    val assistantEmoji = MutableStateFlow(cachedIdentity?.emoji)
    /** 名字胶囊、通知标题用的完整写法：有签名 emoji 时放在名字前 */
    fun assistantLabel(): String = assistantEmoji.value?.let { "$it ${assistantName.value}" } ?: assistantName.value

    private fun applyIdentity(o: JsonObject) {
        assistantName.value = o.str("name")?.takeIf { it.isNotBlank() } ?: IdentityCache.DEFAULT_NAME
        assistantEmoji.value = o.str("emoji")?.takeIf { it.isNotBlank() }
        assistantNameKnown.value = true
        IdentityCache.save(identityKv, IdentityCache.Entry(assistantName.value, assistantEmoji.value))
    }
    private suspend fun refreshIdentity() {
        runCatching { client.request("identity.get") }.onSuccess(::applyIdentity)
            .onFailure { if ((it as? dev.yoli.pam.net.RpcException)?.code == "unknown_method") assistantNameKnown.value = true } // 旧 Core 没有 identity.get：就用缓存或默认名，不一直留透明占位；断线、超时不算
    }

    /** 通知按钮动作的执行器（CoreService 里跑，service/NotificationActions.kt） */
    val actions = dev.yoli.pam.service.NotificationActions(client, notifier)

    /** 已弹过的事件 id（message / approval / edition）：MessagingStyle 追加后同 id 再发不再等于覆盖，靠它去重；进程重启后靠 10 分钟窗口兜底 */
    private val notified = java.util.Collections.synchronizedSet(LinkedHashSet<String>())
    private fun firstTime(k: String): Boolean = synchronized(notified) {
        if (!notified.add(k)) return false
        if (notified.size > 2000) notified.iterator().let { it.next(); it.remove() }
        true
    }
    /** 断线是什么时候开始的、断了多久、这次连上时 Core 的最大 seq（hello_ok.seq）：离线超过 10 分钟重连补推来的事件只弹卡在你身上的（PushGate.replaySkips）。
     *  补推按 seq 判，不拿事件的 Core 钟去比本机钟（r2 S20-F1） */
    @Volatile private var offlineSince: Long? = null
    @Volatile private var everConnected = false
    @Volatile private var helloSeq = 0L
    @Volatile private var offlineMs = 0L

    /** 真弹出来了才告诉 Core 记一笔（push.shown）：没弹的不占后面的间隔和去重。旧 Core 没有 key、没有这个方法，忽略 */
    private fun reportShown(push: dev.yoli.pam.service.PushGate.Push?, event: String, sid: String? = null) {
        val key = push?.key ?: return
        scope.launch {
            runCatching { client.request("push.shown", jsonOf("key" to key, "cls" to push.cls, "alert" to push.alert, "event" to event, "session_id" to sid),
                timeoutMs = 10_000, waitConnectedMs = 0) }
        }
    }

    fun startEventNotifications() {
        scope.launch {
            client.state.collect { st ->
                if (st is ConnState.Connected) {
                    offlineMs = offlineSince?.let { System.currentTimeMillis() - it } ?: 0L
                    helloSeq = client.helloSeq
                    everConnected = true
                    offlineSince = null
                } else if (offlineSince == null && everConnected) offlineSince = System.currentTimeMillis()
                if (st is ConnState.Connected) {
                    refreshIdentity()
                    refreshPushClasses()
                    backfillApprovals()
                    // 发版会重启 Core，后台连着的手机马上重连：借这一下问一次有没有新版，Wi-Fi 下在后台下好（ota/Updater.kt）
                    scope.launch { dev.yoli.pam.ota.Updater.check(this@Graph, auto = true) }
                }
            }
        }
        scope.launch {
            client.events.collect { ev ->
                val p = ev.payload
                // 首次登录 last_seq=0 时 Core 会补推全部历史：只为 10 分钟内的事件弹通知；不带 ts_ms 的当旧事件不弹（三端统一，§3.8）。按 Core 钟比（G-C8-07）
                val fresh = dev.yoli.pam.net.CoreClock.fresh(ev.tsMs)
                when (ev.event) {
                    // 不直接用 payload：重连补推的旧 identity.updated 可能晚于 identity.get 到达，会把名字退回旧值；收到就重拉最新
                    "identity.updated" -> { scope.launch { refreshIdentity() } }
                    "push.settings.updated" -> dev.yoli.pam.service.NotifyPrefs.savePushClasses(app, p)
                    // 别的设备恢复或重置了数据：这里显示的都是旧的，重启全量重拉（在后台就等回前台）
                    "data.replaced" -> if (fresh && dev.yoli.pam.ui.DataOps.onReplaced(isForeground())) dev.yoli.pam.ui.DataOps.restartApp(app)
                    // 设置 › 数据源「立即同步」打到手机的源（C0 ingest）：重报一遍存量
                    // 数据源页改了某个手机源的读取开关：之前 Core 回过 source_off 的马上按新开关再试（关着的会再回 source_off）
                    "ingest.updated" -> if (p.str("change") == "settings") p.str("source")?.takeIf { it.startsWith("android.") }
                        ?.let { dev.yoli.pam.node.DataSources.clearCoreOff(it.removePrefix("android.")) }
                    "ingest.sync_requested" -> if (fresh && p.str("platform") == "android") {
                        // 这一下踢没踢到由 SyncKick 统一算（D13）：回填类的源照旧 DataBackfill.resync；
                        // 读图的两个源（android.screenshots / android.pictures）不等两轮之间的间隔马上读一轮；
                        // 录音 / 视频源（android.recordings / android.videos）走 MediaTextReader 自己那条队（60 s 内只跑一轮）；
                        // 踢不动的（源没登记、读取关着、录音转文字关着）记成 skipped 给数据源页显示，不再像过去那样「点了什么都不发生」。
                        // 放 scope.launch 里：读 sources.list 是一次 RPC，别堵住事件流。
                        scope.launch { dev.yoli.pam.node.SyncKick.run(app, p.str("source")) }
                    }
                    // 带视频的卡到了：Wi-Fi 下后台先把视频存下来，点开就是秒开（net/MediaPrefetch.kt、docs/design/media-fetch.md）；update 只是改状态，不重复
                    "delta.presentation" -> if (p.bool("update") != true) dev.yoli.pam.net.MediaPrefetch.onPresentation(this@Graph, p.str("kind"), p.obj("data"))
                    "bot_message" -> {
                        var sid = p.str("session_id") ?: "main"
                        if (fresh) dev.yoli.pam.net.MediaPrefetch.scanRecent(this@Graph, p.str("session_id") ?: "main") // 主动卡随这条消息到，补扫一遍最近几条里的视频卡
                        val mid = p.str("message_id") ?: ev.seq.toString()
                        // 推不推由 Core 定（push 戳，docs/design/push.md）：没盖戳的旧 Core 照旧——route=in_app（他 5 分钟内在用）或正看着这个会话不弹。
                        // 手机任务要你亲手做的那一步手机自己有带「好了」的通知（phoneHandover），这里不再弹一条
                        val stamp = dev.yoli.pam.service.PushGate.stamp(p)
                        val push = (stamp as? dev.yoli.pam.service.PushGate.Stamp.On)?.push
                        // 来源只决定标题（titleKind），响到什么程度按 Core 给的类（kind：blocked 审批级、asked 提醒级）
                        val titleKind = Notifier.Kind.of(p.str("source"), p.str("notify_kind"))
                        var kind = Notifier.Kind.forLevel(push?.cls, titleKind)
                        var title: String? = null
                        // 通知里回复的那一轮派出的子 agent 交回结果（source=reply，进主聊天）：追加进被回复的那条通知，同一渠道（§5.4）；要响的（审批级、提醒级）照自己的档
                        // 用户自己开口那轮的回复（origin=chat，N5）不算交回：通知里回的那轮已由 delta.message_done 追加过（同一个 m:<id> 不再弹）
                        val back = actions.lastReply?.takeIf { kind == titleKind && p.str("source") == "reply" && p.str("origin") != "chat" && sid == "main" && System.currentTimeMillis() < it.until }
                        if (back != null) { kind = back.kind; sid = back.sessionId }
                        val show = when (stamp) {
                            dev.yoli.pam.service.PushGate.Stamp.Legacy -> p.str("route") != "in_app" && !inViewSession(sid)
                            dev.yoli.pam.service.PushGate.Stamp.Off -> false
                            is dev.yoli.pam.service.PushGate.Stamp.On -> p.str("phone_kind") != "handover" &&
                                dev.yoli.pam.service.PushGate.showNow(stamp.push, isForeground(), inViewSession(sid)) &&
                                !dev.yoli.pam.service.PushGate.replaySkips(ev.seq, helloSeq, offlineMs, stamp.push.cls)
                        }
                        if (fresh && show && NotifyPrefs.allowed(app) && firstTime("m:$mid")) {
                            // Core 给了标签（Familiar 自己发起的那几类，msg_label）：标题用它的一行「哪一类 · 哪一件 · 状态」；没给的照旧按来源 / 会话名
                            if (back == null) title = p.obj("label")?.str("text")?.takeIf { it.isNotBlank() } ?: conversationTitle(titleKind, sid)
                            // 通知正文是 Core 算好的成品（notify_body：已去记号、按类别取段、定好长度），端上直接显示，不再清洗；没有就不带正文
                            val text = p.str("notify_body").orEmpty()
                            // 到点提醒：标题「提醒」，正文就是提醒的事（N8）；条目标题不要，免得又冒出任务名
                            val reminder = titleKind == Notifier.Kind.Reminder
                            notifier.botMessage(kind, sid, mid, title, text, ev.tsMs ?: System.currentTimeMillis(),
                                itemTitle = if (reminder) null else p.str("notify_title")?.takeIf { it.isNotBlank() }, alert = push?.alert ?: true)
                            reportShown(push, "bot_message", sid)
                        }
                    }
                    // 通知里回复后，只认这一轮的回答：message_start.reply_to_message_id 指向这次发出的消息（§5.4）。
                    // 同时进主聊天的定时任务结果、主动推送、浏览器交回（post_agent_message）不带它，不会被认领。
                    "delta.message_start" -> actions.awaiting?.let { w ->
                        val rt = p.str("reply_to_message_id")
                        if ((p.str("session_id") ?: "main") == "main" && rt != null && rt == w.inputId) p.str("message_id")?.let { w.answers += it }
                    }
                    "delta.message_done" -> actions.awaiting?.let { w ->
                        if (System.currentTimeMillis() > w.until) { actions.awaiting = null; return@let }
                        if ((p.str("session_id") ?: "main") != "main" || p.str("status").let { it != null && it != "complete" }) return@let
                        val mid = p.str("message_id")?.takeIf { it in w.answers } ?: return@let
                        val text = p.str("notify_body")?.takeIf { it.isNotBlank() } ?: return@let
                        if (!inViewSession("main") && NotifyPrefs.allowed(app) && firstTime("m:$mid")) {
                            notifier.replyAnswer(w.kind, w.sessionId, mid, text, w.echo)
                            w.echo = null
                        }
                    }
                    // 只有这一轮（回过它的消息）的 turn_done 才结束等待；别的回合（被抢先的主动投递等）的 turn_done 不算
                    "delta.turn_done" -> actions.awaiting?.let { w ->
                        if ((p.str("session_id") ?: "main") == "main" && p.str("origin") == "chat" && w.answers.isNotEmpty()) actions.awaiting = null
                    }
                    "approval.requested" -> if (fresh) showApproval(p, replayed = ev.seq != null && ev.seq > 0 && ev.seq <= helloSeq)
                    "approval.decided", "approval.deleted" -> p.str("approval_id")?.let { notifier.cancelApproval(it) }
                    // 登录安全通知（Core 写好文案）：做这件事的就是这台手机时不弹；在前台也弹，不受「推到系统通知的事」档位限制
                    "security.notice" -> if (fresh && NotifyPrefs.allowed(app) && p.str("actor_node_id") != nodeId
                        && dev.yoli.pam.service.PushGate.stamp(p) != dev.yoli.pam.service.PushGate.Stamp.Off
                        && !dev.yoli.pam.service.PushGate.replaySkips(ev.seq, helloSeq, offlineMs, "security")) {
                        val id = p["event_id"]?.toString()?.trim('"')
                        val title = p.str("notify_title").orEmpty()
                        val text = p.str("notify_body").orEmpty()
                        if (id != null && (title.isNotEmpty() || text.isNotEmpty()) && firstTime("sec:$id")) {
                            notifier.securityNotice(id, title.ifEmpty { tr(R.string.ls_notice_title) }, text)
                            reportShown((dev.yoli.pam.service.PushGate.stamp(p) as? dev.yoli.pam.service.PushGate.Stamp.On)?.push, "security.notice")
                        }
                    }
                    // 别的设备读过了（chat.mark_seen）或会话删了、归档了：撤掉这个会话的消息通知（§8、§4.4 以 Core 未读为准）
                    "sessions.updated" -> if (p.str("change") in SESSION_CLEARS) p.str("session_id")?.let { notifier.clearSession(it) }
                    // 删消息 / 删会话的连带：附件的本地缓存、手机任务的过程文件跟着清掉
                    "files.deleted" -> ids(p, "file_ids").let { dev.yoli.pam.net.FileTransfer.evict(app, it) }
                    "phone.runs.deleted" -> ids(p, "run_ids").let { dev.yoli.pam.hands.PhoneTrace.drop(app, it) }
                }
            }
        }
    }

    private fun ids(p: JsonObject, key: String) = (p[key] as? kotlinx.serialization.json.JsonArray).orEmpty().mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.content }

    /** 审批通知：推不推照 Core 的 push 戳（Familiar 在前台时不弹，审批卡就在眼前）；旧 Core 没盖戳时前台也弹（PU-37）。自动放行的审计事件和已决定的不弹。
     *  backfill：连上时补弹漏掉的（approvals.list 不带戳），设置里关了「等你处理的事」就不补 */
    private fun showApproval(p: JsonObject, backfill: Boolean = false, replayed: Boolean = false) {
        val aid = p.str("approval_id") ?: return
        if (p.bool("auto") == true || (p.str("status") ?: "pending") != "pending") return
        val stamp = dev.yoli.pam.service.PushGate.stamp(p)
        if (stamp == dev.yoli.pam.service.PushGate.Stamp.Off) return
        if (stamp is dev.yoli.pam.service.PushGate.Stamp.On && !dev.yoli.pam.service.PushGate.showNow(stamp.push, isForeground(), false)) return
        if (backfill && !dev.yoli.pam.service.NotifyPrefs.pushes(app, "blocked")) return
        // 重连补推来的旧审批：可能早就批过了，以连上时 approvals.list 补弹的为准（还在等的才弹）
        if (replayed && offlineMs > dev.yoli.pam.service.PushGate.LONG_OFFLINE_MS) return
        if (!NotifyPrefs.allowed(app) || !firstTime("a:$aid")) return
        reportShown((stamp as? dev.yoli.pam.service.PushGate.Stamp.On)?.push, "approval.requested", p.str("session_id"))
        // 落点 = App 内审批卡所在的会话：来源不是聊天（定时任务 / 点子 / 动态 / 主动）的卡显示在主聊天（ChatViewModel.approvalsHere），不去隐藏的执行会话
        val src = (p["source"] as? JsonObject)?.str("kind") ?: "chat"
        // 通知的标题和正文是 Core 按界面语言拼好的（approval.requested.notify.title / body），端上只显示
        val note = p.obj("notify") ?: return
        val title = note.str("title")?.takeIf { it.isNotBlank() } ?: return
        notifier.approval(Notifier.ApprovalNote(aid, if (src == "chat") p.str("session_id") else "main", title,
            note.str("body").orEmpty(), p.bool("payment") == true || (p["card"] as? JsonObject)?.str("kind") == "payment",
            openOnly = note.bool("open_only") == true))
    }

    /** 每次连上：先按 Core 的待批列表撤掉已经不在等的审批通知（前台也撤）；App 不在前台时再补弹断线期间漏掉、还在等的（§6.4）。请求失败什么都不动 */
    private suspend fun backfillApprovals() {
        runCatching { client.request("approvals.list") }.onSuccess { r ->
            val list = (r["approvals"] as? JsonArray).orEmpty().mapNotNull { it as? JsonObject }
            notifier.cancelApprovalsExcept(list.filter { (it.str("status") ?: "pending") == "pending" }.mapNotNullTo(HashSet()) { it.str("approval_id") })
            if (isForeground()) return@onSuccess
            list.forEach { e -> e.let { a ->
                if (!notifier.approvalShown(a.str("approval_id") ?: return@let)) showApproval(a, backfill = true)
            } }
        }
    }

    /** Core 的「推到系统通知的事」存一份到本机：手机自己发起的通知（交给你亲手做、权限、到点 / 地点提醒）照它判。旧 Core 没有这个方法就不存（三类都推） */
    private suspend fun refreshPushClasses() {
        runCatching { client.request("push.settings", timeoutMs = 5_000, waitConnectedMs = 0) }.onSuccess { dev.yoli.pam.service.NotifyPrefs.savePushClasses(app, it) }
    }

    /** 会话标题：主聊天不设；定时任务结果只写“定时任务”，不露任务名（F02，goals-tasks-prompts P2-5）；旁聊等其他会话用会话标题（§4.2） */
    private suspend fun conversationTitle(kind: Notifier.Kind, sid: String): String? {
        if (kind == Notifier.Kind.Task) return tr(R.string.tt_label)
        if (kind == Notifier.Kind.Reminder) return tr(R.string.reminder_title)
        if (sid == "main") return null
        return runCatching { client.request("sessions.list", timeoutMs = 5_000, waitConnectedMs = 1_000) }.getOrNull()
            ?.let { r -> (r["sessions"] as? JsonArray)?.firstNotNullOfOrNull { (it as? JsonObject)?.takeIf { o -> o.str("session_id") == sid || o.str("id") == sid }?.str("title") } }
            ?.takeIf { it.isNotBlank() }
    }

    companion object {
        /** 同一条权限提示的去重窗口（与 web `AUTHN_QUIET_MS` 同一量级：一次失败风暴只弹一条） */
        private const val NOTICE_QUIET_MS = 1_000L

        /** 连接前要试的名册：会话里的在前，用户自选的入口补在最后（会话里的全不通才轮到它） */
        fun withFallback(roster: List<String>, custom: String?): List<String> = (roster + listOfNotNull(custom?.takeIf { it.isNotBlank() })).distinct()
    }
}

object BuildConfigCompat {
    fun versionName(app: Application): String =
        runCatching { app.packageManager.getPackageInfo(app.packageName, 0).versionName ?: "0" }.getOrDefault("0")
}

/** 助理名字 / 签名 emoji 的本机缓存（pam_plain）：identity.get 成功时写，Graph 启动时同步读。纯逻辑，单测注入 PlainKv */
object IdentityCache {
    const val DEFAULT_NAME = "mili"
    const val KEY_NAME = "identity_name_v2"
    const val KEY_EMOJI = "identity_emoji"
    data class Entry(val name: String, val emoji: String?)

    /** 没缓存过（首次安装、清数据）返回 null */
    fun load(kv: dev.yoli.pam.ui.PlainKv): Entry? {
        // 旧缓存里的 Familiar 无法区分默认值与用户同名。等 Core 确认后，所有名字都原样缓存。
        val name = runCatching {
            kv.get(KEY_NAME) ?: kv.get("identity_name")?.takeUnless { it == "Familiar" }
        }.getOrNull()?.takeIf { it.isNotBlank() } ?: return null
        return Entry(name, runCatching { kv.get(KEY_EMOJI) }.getOrNull()?.takeIf { it.isNotBlank() })
    }

    fun save(kv: dev.yoli.pam.ui.PlainKv, e: Entry) {
        kv.put(KEY_NAME, e.name)
        kv.put(KEY_EMOJI, e.emoji ?: "") // 空串 = 没设 emoji（PlainKv 没有 remove）
    }
}

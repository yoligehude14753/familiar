// 与 Agent Core 的 WebSocket 长连接：hello(last_seq) → hello_ok；req/res 配对；event 分发并记 seq；
// invoke 交给节点执行器并回 client.invoke.result；存活检测（docs/archive/network-optimization.md §2.3，判定在 net/Liveness.kt）：任何入站帧都算存活，
// 空闲 25 s 发 ping、等回音 10 s；回复进行中 2 s 没帧 / 回前台 / 进程刚被系统挂起过就立刻探一次、等 5 s；慢链路按实测回音时延放宽到 15 s。
// 计时用单调时钟，进程被冻结的那段不算「没回音」。切网 forceReconnect()、回前台 probeNow()；先立即重连再 0.5→15 s 退避；
// 连上之后断的第一次重连直接连回原线路（takeResume），不先把名册探一遍。连着时的回音 / 请求超时 / 断开记进入口质量（RouteStats），
// RouteWatch 选到更好的入口后在空闲时 switchTo 过去。
// 契约 2（D12）：仅走中继（或 HTTP /v1/auth/refresh 走不通）时，握手被拒不再只能等人回家连 Wi-Fi —— 下一轮连接用 Noise 首帧 hello 发
// refresh_token 换新令牌（不行再一次 device_secret），Core 走既有 hello_ok.auth 回新会话，这条连接继续用（helloOf / nextNoiseToken）。
// D4：断线时透出 Offline，把「这台电脑离线（合盖 / 关机）」和「本机网络不通」分开（offlineOf）。
// 不依赖 Android（只用 OkHttp + 协程），单元测试用 MockWebServer 跑真实帧。
package dev.yoli.pam.net

import dev.yoli.pam.BuildStamp
import dev.yoli.pam.R
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.tr

import dev.yoli.pam.proto.AgentStatus
import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.Proto
import dev.yoli.pam.proto.RpcError
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong

sealed interface ConnState {
    data object Idle : ConnState
    data class Connecting(val attempt: Int) : ConnState
    data class Waiting(val attempt: Int, val delayMs: Long, val reason: String) : ConnState
    data class Connected(val coreId: String) : ConnState
    data class AuthFailed(val message: String) : ConnState
    /** 这台设备在设备页被移除（settings-devices §7.4）：不再自动重连，等用户点「重新连接」（Graph.rejoin） */
    data object Removed : ConnState
    /** 协议版本对不上（proto/CONTRACT.md「协议版本」）：side = "client"（这个 App 太旧）/ "core"（Familiar 服务器太旧）。不再自动重连，等用户升级后点重试 */
    data class Outdated(val side: String) : ConnState
    /** 连到的 Familiar 不是这台设备加入的那台（Core 回 wrong_core / host_id 对不上）：不再自动重连、不换绑定，整屏问「继续用原来的 / 换到这个」（WrongCoreScreen）。base = 连到的那个地址 */
    data class WrongCore(val hostId: String, val base: String?) : ConnState
    /** Core 对这一次**扫码加入**回了终态错误码（终态白名单只有契约那 5 个：unauthorized / node_taken / device_removed /
     *  client_too_old / wrong_core，见 [isTerminalCode]）：重试同一个 node_id 结果不变，不进退避重试、不刷新令牌。
     *  白名单之外的码（too_many / bad_request / 将来新码）走 Dropped 的可重试路径，不停在这里。
     *  code 原样留着给界面说清原因（node_taken 的脱困是换新 node_id 或用新链接重试，见 App.join / P0-3）；
     *  等用户重新扫码或点重试（[CoreClient.rejoin] / [CoreClient.reconnectNow]）才继续。
     *  以前 node_taken 会先被丢掉、再被紧跟的 close 4401 折叠成 AuthFailed，界面就说成「链接已失效或已用过」。 */
    data class JoinRejected(val code: String, val message: String, val operationId: Long? = null) : ConnState
}

/** login / refresh 回 403 device_removed，或连接收到 device_removed 错误帧 */
class DeviceRemovedException : Exception("device_removed")

/**
 * 断线时「为什么」（D4）：同样是连不上，「这台电脑离线了」和「本机网络不通」得给用户说两句不同的话——
 * 前者是笔记本合盖 / 关机（Familiar 跟着暂停），再怎么折腾手机的网络、换 Wi-Fi 都没用；后者才是本机网络的问题。
 * [CoreClient.offline] 透出这个区分，界面据此说「这台电脑当前离线（合盖或关机时 Familiar 会暂停）」。
 */
sealed interface Offline {
    /** 线路那头有回应，但这台电脑上的 Familiar 不在：中继 / 公网入口回 502 / 503 / 504，或 Core 自己关了服务（close 1012） */
    data class Asleep(val base: String?) : Offline
    /** 本机网络层面就不通：解析不了、连不上、没路由、超时、证书不对（RouteDiag 的那几种原因） */
    data class Network(val base: String?) : Offline
}

/** 免登录被明确拒绝，等待用户扫码 / 粘贴链接或更新凭据。 */
class JoinRequiredException : Exception("join_required")

/**
 * message 是给用户看的话（按 code 映射，ui/UserMessage.kt）；Core 原文只存 raw，不上屏（onboarding-empty §7）。
 * [model]：voice.dictation.start 回 not_available 时带的 Core 识别模型状态（{state, have, size}），其余错误为 null。
 */
class RpcException(val code: String, val raw: String = "", shown: String? = null, val model: JsonObject? = null,
                   /** true = Core 在 res 帧里回的错误（不是本地等超时 / 掉线）：timeout / too_large / overloaded 只有这种才自动重试（[CoreClient.request]） */
                   val remote: Boolean = false,
                   /** true = 所属连接已由统一健康状态机确认死路并允许本连接的 pending 安全请求补发一次（替代全局 deadPathGen） */
                   val retryAfterDisconnect: Boolean = false) : Exception(shown ?: dev.yoli.pam.ui.userMessageByCode(code)) {
    init { if (raw.isNotEmpty()) android.util.Log.w("pam", "rpc $code: $raw") }  // 原文只进日志，便于排查
}

/** pin = Core 的 Noise 静态公钥（登录时拿到）：有就走 /v1/noise 加密通道并钉住，没有（老 Core）才走明文 /v1/ws */
/** base：这次连的 Core 地址（http(s)://…，[CoreClient.lastFailedUrl] 用）；测试里可以不给 */
/** pairingToken（扫码加入，CONTRACT「扫码加入」）：还没有令牌，hello 带一次性配对令牌，Core 随 hello_ok 签发（[CoreClient.onAuth]）；此时 accessToken 为空、pin 必填 */
data class Credentials(val wsUrl: String, val accessToken: String, val nodeId: String, val pin: ByteArray? = null, val base: String? = null, val route: String? = null,
                       val pairingToken: String? = null, val displayName: String? = null,
                       /** 赛跑的下一条入口（同一台 Core 的另一条线路，其余字段同本条）：首选入口 [ConnTimings.RACE_DELAY_MS] 内没 hello_ok 就并发起它，先成功的为准（EntryRace） */
                       val alt: Credentials? = null,
                       /** 扫码加入候选（按优先级）：中继候选直接真实 WS/Noise 验证；仅获准的一条发送带 pairing_token 的 hello（msg3） */
                       val joinCandidates: List<JoinCandidate> = emptyList())

/** 扫码加入的一条候选传输；[trusted] = 同一用户加入操作里已通过真实 Noise msg2 验证的入口，重放优先且免 HTTP health。 */
data class JoinCandidate(val base: String, val wsUrl: String, val route: String? = null, val kind: String? = null, val trusted: Boolean = false)

class CoreClient(
    private val http: OkHttpClient,
    private val scope: CoroutineScope,
    /** 每次连接前取凭据（没有令牌就自动登录）；失败抛异常，按断线退避重试。 */
    private val credentials: suspend () -> Credentials,
    /** hello 被拒时刷新令牌 / 重新自动登录；成功返回 true，明确拒绝抛 [JoinRequiredException]。 */
    private val refreshAuth: suspend () -> Boolean,
    private val seqStore: SeqStore,
    private val pingIntervalMs: Long = 25_000,
    /** 急着要结论的探测（回复卡住、回前台、刚被挂起过）等回音多久。原来 3 s：公网入口一次握手就要 2–4 s，回音晚 3 s 很常见，
     *  连接其实没坏却被自己掐断，再连回反而要几秒到几十秒（2026-11-11 线上 55 次手机断开里 32 次是手机先断） */
    private val pongTimeoutMs: Long = 5_000,
    /** 空闲心跳等回音多久：没人在等结果，多等几秒比误断便宜 */
    private val idlePongTimeoutMs: Long = pongTimeoutMs * 2,
    private val stallMs: Long = 2_000,
    /** 一条入口从开连接到 hello_ok 的上限（局域网 6 s，见 [ConnTimings.helloMs]）。原来 Android 一律 15 s、web / Mac 各有各的，三端统一放长到 20 s：
     *  慢但能通的（国内到 Cloudflare 的 TLS p90 约 6 s、WS 升级 p90 约 7.7 s）不被砍，卡死的靠 [raceDelayMs] 并发起下一条，不多等 */
    private val helloTimeoutMs: Long = ConnTimings.HELLO_MS,
    /** 首选入口这么久还没 hello_ok 就并发起 [Credentials.alt]；首选在这之前就失败则立刻起 */
    private val raceDelayMs: Long = ConnTimings.RACE_DELAY_MS,
    /** 扫码加入这一次连接的握手 + hello 总上限：和网页端一样给中继 20 秒（经中继第一次常要 3–17 秒） */
    private val joinHelloTimeoutMs: Long = JoinRetry.HANDSHAKE_MS,
    /** 扫码加入：从点「连接」起这么久内，连不上 / 握手被掐 / 中继说电脑不在线（503、1012）都不判失败，每隔 [joinRetryMs] 再试一次 */
    private val joinWindowMs: Long = JoinRetry.WINDOW_MS,
    private val joinRetryMs: Long = JoinRetry.EVERY_MS,
    private val backoff: Backoff = Backoff(maxMs = ConnTimings.BACKOFF_MAX_MS, jitter = ConnTimings.BACKOFF_JITTER),
    /** 中继入口 hello 前失败时原地等多久再试同一条（同 web client.ts）：Core 到中继的长连接断了几秒内会连回来（core relay_link.py），这期间握手被拒 503 / 断 1012 */
    private val relayRetryMs: Long = 2_000,
    /** 单调时钟（ms）：存活判定用，不受改系统时间影响 */
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
    /** 墙上时钟（ms）：只用于 [downSince] */
    private val wall: () -> Long = System::currentTimeMillis,
    /** 入口质量（选路用）：连着时的心跳回音记成功，请求超时 / 握手不通 / 连着时断开记失败 */
    private val stats: RouteStats = AuthApi.stats,
    /** 刚连上、还没收到过任何回包的连接上，请求发出后静默这么久（链路上一帧都没来）就先发一个 ping 探一下：见 [FIRST_REPLY_MS] */
    private val firstReplyMs: Long = FIRST_REPLY_MS,
    /** 上面那个 ping 等回音多久；回音也没有才判这条线路是死路并换路 */
    private val firstProbeMs: Long = FIRST_PROBE_MS,
    private val deadPathCooldownMs: Long = DEAD_PATH_COOLDOWN_MS,
    /** 设备绑定的 host_id（SecureStore.boundHost）：hello 带上，Core 不是这台就回 wrong_core；hello_ok 的 host_id 也对它（老 Core 不核对）。空 = 没绑定 */
    private val bound: () -> String = { "" },
    /** 扫码加入非中继候选的匿名 health（由 App 注入 AuthApi.probe；默认按「仅超时」交真实握手，兼容无 HTTP 桩的单测） */
    private val probeJoin: suspend (String) -> HealthProbeResult = { HealthProbeResult.SoftTimeout() },
    /** 有直连候选时，延迟多久开始准备中继传输（0 直连候选则立即准备）；复用 AuthApi.LAN_WAIT_MS 的优先级等待 */
    private val joinRelayDelayMs: Long = AuthApi.LAN_WAIT_MS,
    /** 中继已就绪时最多再等更优直连候选多久（受 LAN_WAIT_MS 约束） */
    private val joinDirectWaitMs: Long = AuthApi.LAN_WAIT_MS,
    /** 已通过 Noise msg2 的候选在未获准兑换前的保留上限（服务端 msg1→msg3 10 s） */
    private val joinPreparedTtlMs: Long = JOIN_PREPARED_TTL_MS,
    private val joinTickMs: Long = 25L,
    /** 只读本机凭据，检查唤醒时是否已换会话，无需探测线路或登录。 */
    private val sessionTokens: () -> Pair<String, String>? = { null },
) {
    /** epoch：上次 hello_ok 的数据纪元，hello 带上（别的设备重置 / 导入后对不上，Core 回 reset）；不存的实现一直 null */
    interface SeqStore {
        var lastSeq: Long
        var epoch: String?
            get() = null
            set(@Suppress("UNUSED_PARAMETER") v) {}
    }

    private val _state = MutableStateFlow<ConnState>(ConnState.Idle)
    val state: StateFlow<ConnState> = _state
    /** 最近一次 hello_ok.seq（连上那一刻 Core 的最大 seq）：seq 不大于它的事件是重连补推来的 */
    @Volatile var helloSeq = 0L
        private set

    private val _downSince = MutableStateFlow(wall())
    /** 这次没连上从什么时候算起（墙上时钟 ms；连着时为 0）。界面按它决定显示什么（ui/ConnBanner.kt 的门槛）。
     *  回前台、网络恢复、用户点重试（[reconnectNow] / [forceReconnect]）重新起算：进程被冻结 / 手机睡着的那段不算「等了很久」 */
    val downSince: StateFlow<Long> = _downSince

    private val _offline = MutableStateFlow<Offline?>(null)
    /** 这次没连上是「这台电脑离线（合盖 / 关机，Familiar 会暂停）」还是「本机网络不通」（D4）；连着 / 明确被拒 / 被移除时为 null */
    val offline: StateFlow<Offline?> = _offline

    private fun setState(s: ConnState) {
        if (s is ConnState.Connected) { _downSince.value = 0; _offline.value = null } else if (_downSince.value == 0L) _downSince.value = wall()
        // 已经是「被拒 / 被移除 / 版本不对 / 连错机器」时别说成网络或电脑离线：那些是登录态的事，界面另有话说
        if (s is ConnState.AuthFailed || s is ConnState.Removed || s is ConnState.Outdated || s is ConnState.WrongCore || s is ConnState.JoinRejected) _offline.value = null
        _state.value = s
    }

    private val _restarting = MutableStateFlow<Restart?>(null)
    /** 计划内重启（core.restarting / hello_ok.restarting）：Soon 准备中，顶部提示「服务即将重启…」；Now 正在关停或刚因此断开，
     *  断线这段横幅说「Familiar 正在升级，马上回来」而不是连不上；重新连上（hello_ok 没带 restarting）清掉 */
    val restarting: StateFlow<Restart?> = _restarting

    private fun restartDownClock() { if (_downSince.value != 0L) _downSince.value = wall() }

    private val _events = MutableSharedFlow<Frame.Event>(extraBufferCapacity = 256)
    val events: SharedFlow<Frame.Event> = _events

    private val _dataResets = MutableStateFlow(0)
    /** 这个进程里连上过之后又收到 hello_ok.reset（落后超过补推上限、或别的设备重置 / 导入了数据）就加一：手上的数据不全或已作废，
     *  界面整页重拉（MainActivity 按它重建界面），别悄悄缺一段。在这次 Connected 之前更新 */
    val dataResets: StateFlow<Int> = _dataResets
    @Volatile private var everConnected = false
    /** 连着时断开、还没定要不要记成入口坏了一次：等下次 hello_ok 比 started_at（Core 重启过就不记） */
    @Volatile private var pendingDrop: Pair<String, Long?>? = null
    @Volatile private var startedAt: Long? = null

    /** 节点命令执行器；返回 result 或抛 RpcException。 */
    var invokeHandler: (suspend (Frame.Invoke) -> JsonObject)? = null
    /** 跨断线继续跑的节点命令（phone.task 连等用户最长 3 小时；phone.task.attach 是 Core 重启后接着等它）：在客户端作用域里执行，不随这条连接取消；结果等重连后再回（Core 侧同样留着这次 invoke）。 */
    var durableCommands: Set<String> = setOf("phone.task", "phone.task.attach")
    private val durableRunning = java.util.concurrent.atomic.AtomicInteger(0)
    /** 扫码加入：hello_ok 带 auth（Core 刚签发的令牌，同 login 响应）时先于 Connected 调用，参数 (auth, 这次连的 base)；
     *  返回 true 表示必要认证信息已保存成功；缺 auth / 返回 false / 抛异常都不发布 Connected。 */
    var onAuth: ((JsonObject, String?) -> Boolean)? = null
    /** 每次 hello_ok 后调用（用来 node.register）。 */
    var onConnected: (suspend () -> Unit)? = null
    /** hello_ok 带的名册（Core 按本端平台给，同 login 响应的 roster）：端上据此更新存着的名册，不用等十几个小时后刷新令牌 */
    var onRoster: ((kotlinx.serialization.json.JsonArray) -> Unit)? = null
    /** 统一健康状态机确认一次独立故障（探测失败 / 明显慢往返）后通知 RouteWatch 立即比较入口；不按并发 RPC 数量累计。 */
    var onDegraded: (() -> Unit)? = null
    /** 403（AuthZ）就地提示的出口：参数是 Core 的错误码（拿不到时为 null，界面给通用句）。
     *  与 [onAuth] / [refreshAuth] 那条「重新配对」的路完全分开——授权失败不是登录失效，绝不清凭据、绝不跳配对页。 */
    var onAuthZ: ((code: String?) -> Unit)? = null
    /** 只有当前会话的免登录也被拒绝时，才提示重新加入。 */
    var onJoinRequired: ((Rejection?) -> Unit)? = null
    /** 一次 403 风暴（同一批请求同时被拒）只提示一次 */
    private val authZAt = AtomicLong(0)

    private data class Pending(val id: String, val method: String, val deferred: CompletableDeferred<JsonObject>)

    /** 已建立连接的全部可变状态都归这个实例：pending / 活动回合 / RTT / 唯一探测 / 首个关闭原因 / 自己的 Tunnel。
     *  全局只保留「当前是哪一个 Connection」的引用；所有异步回调先核对身份再落账。 */
    private inner class Connection(
        val generation: Long,
        val socket: WebSocket,
        val cred: Credentials,
        val base: String?,
        val phase: ConnPhase,
        val helloSentAtMs: Long,
        val helloReceivedAtMs: Long,
        val initialRttMs: Long,
        livenessConfig: Liveness.Config,
    ) {
        val liveness = ConnectionLiveness(generation, initialRttMs, helloReceivedAtMs, livenessConfig, clock)
        val pending = ConcurrentHashMap<String, Pending>()
        /** 已实际发送、随后超时 / 取消的请求 ID：有界保留，用于判定迟到 res 是否属于本连接（命中即移除）。 */
        private val lateLock = Any()
        private val lateResponses = LinkedHashMap<String, Long>()
        fun rememberLateResponse(id: String, atMs: Long) {
            synchronized(lateLock) {
                pruneLateLocked(atMs)
                lateResponses[id] = atMs
                while (lateResponses.size > MAX_LATE_RESPONSES) {
                    val it = lateResponses.entries.iterator()
                    if (!it.hasNext()) break
                    it.next(); it.remove()
                }
            }
        }
        fun takeLateResponse(id: String, atMs: Long): Boolean = synchronized(lateLock) {
            pruneLateLocked(atMs)
            val at = lateResponses.remove(id) ?: return@synchronized false
            atMs - at <= LATE_RESPONSE_TTL_MS
        }
        private fun pruneLateLocked(atMs: Long) {
            val it = lateResponses.entries.iterator()
            while (it.hasNext()) if (atMs - it.next().value > LATE_RESPONSE_TTL_MS) it.remove()
        }
        /** 进行中的回复："req:<id>" 或 session_id（收到 delta.turn_done 清掉）；只属于本连接。 */
        val activeTurns = ConcurrentHashMap<String, Long>()
        @Volatile var tunnel: Tunnel? = null
        /** 统一判死确认死路且允许本连接安全请求在新连接补发一次。 */
        @Volatile var retryAfterDisconnect: Boolean = false
        @Volatile var lastResponseAtMs: Long = -1L
        @Volatile var connectedAtMs: Long = 0L
        val dropLogged = java.util.concurrent.atomic.AtomicBoolean(false)
        val normalizedBase: String? = base?.let(AuthApi::normalize)
        fun isSendable(): Boolean = current === this && !liveness.isClosingOrClosed
        fun failPending() {
            val retry = retryAfterDisconnect
            val all = pending.keys.mapNotNull { pending.remove(it) }
            all.forEach { it.deferred.completeExceptionally(RpcException("disconnected", "", retryAfterDisconnect = retry)) }
        }
    }

    private val reqSeq = AtomicLong(0)
    private val seenInvokes = LinkedHashSet<String>()
    /** 还在跑的 invoke：Core 发 invoke.cancel 时停掉它（批量写日历逐项之间停；上传照片另有 photos.upload_cancel） */
    private val invokeJobs = java.util.concurrent.ConcurrentHashMap<String, Job>()
    /** 唯一可发送的正式连接：发布、替换与清理都在 [policyLock] 内完成；[current] 只是它的读取入口。 */
    private val readyConnection = MutableStateFlow<Connection?>(null)
    private val current: Connection? get() = readyConnection.value
    private val _generation = MutableStateFlow(0L)
    /** 每次正式连接提交时单调递增的正式连接代次（同一 coreId 快速重连也不会被 StateFlow 合并掉）。 */
    val generationFlow: StateFlow<Long> = _generation
    val connectionGeneration: Long get() = current?.generation ?: 0L
    private val ws: WebSocket? get() = current?.socket
    private var loop: Job? = null
    /** 新一轮 connectOnce 的生成号：旧轮次 / 延迟任务 / 迟到回调据此知道自己已过期 */
    private val connectGen = AtomicLong(0)
    /** 选路策略代次：lan_only 限制、切网、主动重试、新轮次都会推进；旧代次的候选即使成功帧已排进队列也不能生效 */
    private val policyEpoch = AtomicLong(0)
    /** 用户主动重试的代次：连接途中的主动重试据此作废在途候选并开新轮，不计入口失败 */
    private val userRetryEpoch = AtomicLong(0)
    /** 串行化「外部作废在途候选 / 切网 / 主动重试」与「hello_ok 提交为已连接」，避免迟到成功帧钻过期检查后的空窗 */
    private val policyLock = Any()
    private val wake = Channel<Unit>(Channel.CONFLATED)
    /** 为什么要断开重连（重新选路）：一次重连只有这一个值，只经 [requestReconnect] 写，hello_ok 清空。
     *  NET_CHANGED = 默认网络换了（连着时等回合结束再断；连接尝试中则掐掉，这次失败不算入口坏了）；DEAD_PATH = 统一探测定论死路。 */
    private enum class Reason { NET_CHANGED, DEAD_PATH }

    /** 这台 Familiar 说过只允许局域网（错误帧 lan_only 或 4403，proto/CONTRACT.md「联网方式」）：App.reach 选路时跳过公网 / 中继入口；
     *  [networkChanged] 或用户点重试（[reconnectNow] user）清掉 */
    @Volatile var lanOnly = false
        private set
    private val pendingReason = java.util.concurrent.atomic.AtomicReference<Reason?>(null)
    private fun requestReconnect(reason: Reason) { pendingReason.set(reason) }

    val isRunning: Boolean get() = loop?.isActive == true

    /** 上一次没等到 hello_ok 就断开的地址（health 通、WS / Noise 握手不通）；连上任一条清空。下次挑路先绕开它（App.reach） */
    @Volatile var lastFailedUrl: String? = null
        private set
    /** 最近一次被 Core 明确拒绝（hello 之前）：coreChanged = Core 公钥和登录时钉的不一样。refreshAuth 据此说明为什么要重新登录；连上后清空 */
    data class Rejection(val message: String, val coreChanged: Boolean)
    @Volatile var lastRejection: Rejection? = null
        private set
    private data class SessionKey(val host: String, val tokens: Pair<String, String>?)
    private fun sessionKey() = SessionKey(bound(), sessionTokens())
    @Volatile private var needsJoin: SessionKey? = null
    /** 一次用户加入操作（扫码 / 粘贴 / 手动重试）的身份与绝对截止时间（单调时钟 ms）；
     *  node_taken 自动换标识重放保留原 operationId 与截止时间，实际连接尝试由 connectGen 递增。同时用 [policyLock] 串行。 */
    @Volatile var joinOperationId: Long = 0L
        private set
    @Volatile private var joinDeadline: Long = Long.MAX_VALUE
    private var joinOperationSeq = 0L
    /** 分配新的用户加入操作（reset=true），或保留原操作与截止时间（reset=false，node_taken 重放）。
     *  [bind] 在同一把 [policyLock] 内与新操作身份一起发布，旧连接不能插到新链接之前提交。 */
    fun beginJoin(reset: Boolean = true, bind: ((Long) -> Unit)? = null) {
        synchronized(policyLock) {
            if (reset || joinOperationId == 0L) {
                joinOperationId = ++joinOperationSeq
                joinDeadline = clock() + joinWindowMs
                joinAttempts = 0
                joinTrustedBases.clear()
            }
            bind?.invoke(joinOperationId)
        }
    }
    /** 结束当前（或指定身份）的加入操作；旧轮次的清理传入自己的 [expectedOperationId] 时不会清掉新操作。 */
    fun endJoin(expectedOperationId: Long? = null, onEnded: (() -> Unit)? = null): Boolean {
        synchronized(policyLock) {
            if (expectedOperationId != null && joinOperationId != expectedOperationId) return false
            joinOperationId = 0L
            joinDeadline = Long.MAX_VALUE
            joinTrustedBases.clear()
            onEnded?.invoke()
            return true
        }
    }
    /** 仅当仍是 [expectedOperationId] 时更新它的状态（旧轮次不能改新操作链接 / 进度 / 诊断）。 */
    fun updateJoinIfCurrent(expectedOperationId: Long, block: () -> Unit): Boolean {
        synchronized(policyLock) {
            if (joinOperationId != expectedOperationId) return false
            block()
            return true
        }
    }
    /** 还在 [joinWindowMs] 内：连不上不算失败、继续试 */
    fun joinWindowOpen(): Boolean = joinOperationId != 0L && clock() < joinDeadline
    private var joinAttempts = 0
    /** 同一加入操作里通过真实传输验证（Noise msg2 校验通过 / 兼容明文 WS Open）的入口：node_taken 自动重放优先且免 health。 */
    private val joinTrustedBases = java.util.concurrent.ConcurrentHashMap.newKeySet<String>()
    fun joinTrustedBases(): Set<String> = joinTrustedBases.toSet()
    private data class JoinRound(val operationId: Long, val deadline: Long)

    /** 中继这一轮已经原地重试过（再失败才记进 lastFailedUrl，App.reach 换名册下一条） */
    private var relayRetried = false

    /** 连上之后断开：下一轮直接连回这条线路，不先把名册里的地址探一遍（探一遍多一个来回，公网入口上是 1–3 s）。取一次就清；
     *  这次直连没成再按平常的选路走。切网引起的断开不留（新网络要重新选路）。 */
    @Volatile private var resumeBase: String? = null
    private var resumed = false

    /** App.reach 调：有就说明「刚才还连着这条，先直接连它」（或 [switchTo] 刚选好的那条）。accept 为假时这次不直连（照平常选路），也不算直连过 */
    fun takeResume(accept: (String) -> Boolean = { true }): String? = resumeBase?.let { r ->
        resumeBase = null
        r.takeIf { RoutePolicy.canSwitch(it, lanOnly) && accept(it) }?.also { resumed = true }
    }

    /** 现在连着哪条入口（规整后的地址，hello_ok 之后才有）；没连着 null */
    @Volatile var connectedBase: String? = null
        private set
    /** 最近一次提交的 hello_ok 公开字段（原生传输桥 transport.hello 透传给页面）：保留全部公开字段，
     *  只剔除协议信封 type 与原生独占的凭据控制面（auth / refresh_token / device_secret / access_token）；
     *  断线清空，避免重放旧 core 的配置。 */
    @Volatile var lastHelloRaw: JsonObject? = null
        private set
    /** 主动换入口：断开当前连接、下一轮直连 base（不算一次失败、不退避） */
    @Volatile private var switchBase: String? = null
    /** 连续几次因「新连接首批静默」换路（任何一条本连接匹配 res 回来清零）；到上限后仍关闭恢复但不再标记死路重选，免得所有入口都慢时来回抖 */
    private val deadPathStrikes = java.util.concurrent.atomic.AtomicInteger(0)
    @Volatile private var lastDeadPathAt = Long.MIN_VALUE / 2

    /** 换入口不会打断任何东西：连着、没有进行中的回复、没有没回的请求、本连接没在上传、发送队列是空的 */
    val idle: Boolean get() {
        val c = current ?: return false
        return c.liveness.state != Liveness.State.Closing && c.liveness.state != Liveness.State.Closed &&
            c.pending.isEmpty() && c.activeTurns.isEmpty() && c.tunnel?.uploading(wall()) != true && c.socket.queueSize() == 0L
    }

    private fun livenessConfig(): Liveness.Config {
        val tick = minOf(250L, pingIntervalMs, pongTimeoutMs, firstReplyMs.coerceAtLeast(1L)).coerceAtLeast(1L)
        return Liveness.Config(
            firstFloorMs = firstProbeMs,
            urgentFloorMs = pongTimeoutMs,
            idleFloorMs = idlePongTimeoutMs,
            capMs = maxOf(idlePongTimeoutMs, pongTimeoutMs * 3),
            pingIntervalMs = pingIntervalMs,
            stallMs = stallMs,
            firstReplyMs = firstReplyMs,
            tickMs = tick,
            suspendGapMs = Liveness.SUSPEND_GAP_MS,
        )
    }

    /** RouteWatch 选好了更好的入口、且已经空闲：在同一连接状态边界内复核后断开，下一轮直连 base（hello 带 last_seq 补推） */
    @Synchronized
    fun switchTo(base: String) {
        val target = AuthApi.normalize(base)
        val conn: Connection
        synchronized(policyLock) {
            conn = current ?: return
            if (!RoutePolicy.canSwitch(target, lanOnly)) return
            if (!idle) return
            switchBase = target
        }
        closeConnection(conn, Liveness.CloseCause.Local("换到更好的入口", "switch"), cancelSocket = true)
    }

    @Synchronized
    fun start() {
        if (loop?.isActive == true) {
            if (needsJoin != null) wake.trySend(Unit)
            return
        }
        loop = scope.launch { runLoop() }
    }

    @Synchronized
    fun stop() {
        loop?.cancel()
        loop = null
        val conn = current
        if (conn != null) {
            closeConnection(conn, Liveness.CloseCause.Local("停止客户端", "stop"), cancelSocket = false)
            runCatching { conn.socket.close(1000, "bye") }
            conn.failPending()
            conn.liveness.markClosed()
            if (unpublishConnectionIfOwned(conn)) conn.tunnel?.let { Tunnel.clearIfCurrent(it) }
        }
        setState(ConnState.Idle)
    }

    /** 回到前台 / 网络恢复：连着只提交一次探测原因（唯一发送者仍是 pinger），没连着就立即重连。 */
    fun probeNow(reason: Liveness.ProbeReason = Liveness.ProbeReason.Foreground) {
        val conn = current
        if (conn != null) {
            conn.liveness.requestProbe(reason)
        } else reconnectNow()
    }

    /**
     * 默认网络换了（Wi-Fi↔4G、回家 / 出门）：旧 socket 绑在旧网络上，多半已是半开连接；直接断开、立即走新网络重连，重连前重新选路（App.reach，hello 带 last_seq 补推）。
     * 回复还在进行时不当场断：先提交 NetworkCheck 探测（旧连接真断由统一状态机判死重连），还活着就等这一轮 turn_done 后再断开换路，不打断回合。
     */
    fun forceReconnect() {
        var connected: Connection? = null
        var doomed: List<Racer> = emptyList()
        var delayed = false
        synchronized(policyLock) {
            backoff.reset()
            restartDownClock()
            resumeBase = null
            lanOnly = false // 默认网络换了：lan_only 时跳过的公网 / 中继重新可试
            policyEpoch.incrementAndGet()
            val c = current
            if (c != null) {
                requestReconnect(Reason.NET_CHANGED) // 回复中也先记下：回合里自己断了，下一轮同样要重新选路
                if (c.activeTurns.isNotEmpty()) {
                    c.liveness.requestProbe(Liveness.ProbeReason.NetworkCheck)
                    delayed = true // 回合结束由 pinger 断开
                } else connected = c
            } else {
                // 还在连接尝试中（ws 为空）：把旧网络上的在途候选全部退休并取消，迟到的成功帧不能把旧轮次变成已连接
                val live = attemptRacers.filter { !it.isRetired }
                if (live.isNotEmpty()) {
                    requestReconnect(Reason.NET_CHANGED)
                    doomed = live
                }
            }
        }
        connected?.let { closeConnection(it, Liveness.CloseCause.Local("网络变了 / 强制重连", "network_change"), cancelSocket = true) }
        doomed.forEach { it.retire() }
        if (delayed) return
        wake.trySend(Unit)
        if (loop?.isActive != true) start()
    }

    /** 收到 lan_only（错误帧或 4403）：锁住这一轮策略，同时清掉已经排好但不再允许的原线路 / 切换入口 */
    private fun markLanOnly() {
        synchronized(policyLock) {
            lanOnly = true
            policyEpoch.incrementAndGet()
            if (switchBase?.let { !RoutePolicy.canSwitch(it, true) } == true) switchBase = null
            if (resumeBase?.let { !RoutePolicy.canSwitch(it, true) } == true) resumeBase = null
        }
    }

    /** 网络恢复 / 回到前台：立刻重连，退避清零。[user] = 用户亲手点了重试：握手不通被降档的入口按原档位重新试 */
    fun reconnectNow(user: Boolean = false) {
        var doomed: List<Racer> = emptyList()
        if (user) {
            synchronized(policyLock) {
                stats.clearDemoted()
                lanOnly = false
                policyEpoch.incrementAndGet()
                userRetryEpoch.incrementAndGet()
                // 用户亲手重试 = 重新开一轮：在途候选（含 lan_only 后已取消的旧公网）全部退休，它们的迟到回调一律忽略
                doomed = attemptRacers.filter { !it.isRetired }
                // P1：userRetry 只代表「用户这一刻就要 Outdated 这一关过去」。只有当前真停在 Outdated（[waitUserRetry] 里，
                // 状态此时就是 Outdated）时才置它；其余状态（还在握手 / 停在 Removed / WrongCore / 已经连着）只唤醒，不置标志。
                // 原来无条件 set(true)：标志会一直滞留到本次 connectOnce 结束，紧接着第一次遇到 Outdated 时 [waitUserRetry]
                // 的 getAndSet(false) 当场就拿到那枚陈旧令牌——不经用户就自动重连，「版本对不上」整屏一闪而过（被 conflate 掉）。
                if (waitingUserRetry) userRetry.set(true) else userRetry.set(false)
            }
            doomed.forEach { it.retire() }
        }
        backoff.reset()
        restartDownClock()
        joinRejectWake.trySend(Unit) // 停在「加入被终态拒绝」时，用户重新点一次 / 重新扫码也走这里
        wake.trySend(Unit)
        if (loop?.isActive != true) start()
    }

    private suspend fun runLoop() {
        while (scope.isActive) {
            resumed = false
            // 前台、切网、残留的 wake 只能触发本地复核。扫码可以越过旧会话，失败后仍不能重发旧票。
            val blocked = needsJoin
            if (blocked != null) {
                if (blocked != sessionKey()) {
                    needsJoin = null
                    backoff.reset()
                } else if (!joinWindowOpen()) {
                    setState(ConnState.AuthFailed("join_required"))
                    wake.receive()
                    continue
                }
            }
            // 调用 credentials() 前固定本轮身份快照：凭据获取期间若用户重新扫码/粘贴（新操作）或截止时间已到，
            // 返回的旧凭据不得进入 connectOnce（也不得把旧链接带进新操作）。
            val round = synchronized(policyLock) { JoinRound(joinOperationId, joinDeadline) }
            fun roundReplaced(): Boolean = synchronized(policyLock) { joinOperationId != round.operationId }
            val cred = try {
                credentials()
            } catch (e: CancellationException) {
                throw e
            } catch (e: DeviceRemovedException) {
                if (roundReplaced()) continue
                waitRejoin(); continue
            } catch (e: WrongCoreException) {
                if (roundReplaced()) continue
                waitWrongCore(e.hostId, null); continue
            } catch (e: JoinRequiredException) {
                if (roundReplaced()) continue
                setState(ConnState.AuthFailed(e.message ?: "join_required"))
                wake.receive()
                continue
            } catch (e: JoinRetryLater) {
                if (roundReplaced()) continue
                // 扫码加入：二维码里的地址这一轮都探不通（多半是电脑到中继的线刚断），窗口内每 2 秒再来，不走退避、不判连不上
                joinAttempts++
                AppLog.i("Join", "第 $joinAttempts 次：二维码里的入口这一轮探不通，${joinRetryMs / 1000.0} 秒后再试（${e.message}）")
                setState(ConnState.Waiting(backoff.attempt, joinRetryMs, e.message ?: "join retry"))
                withTimeoutOrNull(joinRetryMs) { wake.receive() }
                continue
            } catch (e: Exception) {
                if (roundReplaced()) continue
                val d = backoff.nextDelayMs()
                // 首次登录的 503 仍给扫码入口，同时按退避等待服务恢复，不锁住会话。
                if (e is AuthException && ApiError.joinRequired(e.status)) setState(ConnState.AuthFailed("join_required"))
                else setState(ConnState.Waiting(backoff.attempt, d, e.message ?: e.javaClass.simpleName))
                withTimeoutOrNull(d) { wake.receive() }
                continue
            }
            if (needsJoin != null && cred.pairingToken == null) {
                // 加入窗口尚未结束但链接已被清走：不能退回原来那张已拒绝的票。
                if (needsJoin == sessionKey()) {
                    setState(ConnState.AuthFailed("join_required"))
                    wake.receive()
                }
                continue
            }
            // 凭据返回后、进入 connectOnce 前重新核对同一操作；旧轮次结果直接作废。
            // 没人调 beginJoin（直接塞带令牌凭据）时也补一个操作身份，和以前从第一次连接起算一致。
            val activeRound: JoinRound = synchronized(policyLock) {
                if (joinOperationId != round.operationId) return@synchronized null
                var id = joinOperationId
                var dl = joinDeadline
                if (cred.pairingToken != null && id == 0L) {
                    id = ++joinOperationSeq
                    joinOperationId = id
                    dl = clock() + joinWindowMs
                    joinDeadline = dl
                    joinAttempts = 0
                    joinTrustedBases.clear()
                }
                JoinRound(id, dl)
            } ?: continue
            if (cred.pairingToken != null && clock() >= activeRound.deadline) {
                // 截止后的凭据直接作废，不再发起新的兑换握手；按退避等待（与旧行为一致，不空转）。
                val d = backoff.nextDelayMs()
                setState(ConnState.Waiting(backoff.attempt, d, "join window expired"))
                withTimeoutOrNull(d) { wake.receive() }
                continue
            }
            setState(ConnState.Connecting(backoff.attempt))
            val joinT0 = clock()
            val outcome = try {
                connectOnce(cred, activeRound.operationId, activeRound.deadline)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Outcome.Dropped(e.message ?: e.javaClass.simpleName)
            }
            // 旧轮次的结果（成功帧 / 失败 / 终态）不能落到新操作或清掉新链接；成功加入后 endJoin 清 0 的同一连接断开仍照常处理。
            val outcomeOwned = synchronized(policyLock) {
                joinOperationId == activeRound.operationId ||
                    (activeRound.operationId != 0L && joinOperationId == 0L)
            }
            if (!outcomeOwned) continue
            when (outcome) {
                Outcome.Removed -> waitRejoin()
                is Outcome.Outdated -> waitUserRetry(outcome.side)
                is Outcome.WrongCore -> { lastFailedUrl = cred.base; waitWrongCore(outcome.hostId, cred.base) }
                is Outcome.AuthRejected -> {
                    // 扫码握手只有 HTTP 401 / 关闭码而没有错误帧时，同样仅拒绝这次加入，不拿旧会话去刷新。
                    if (cred.pairingToken != null) {
                        waitJoinRejected("unauthorized", outcome.message, activeRound.operationId)
                        continue
                    }
                    val session = sessionKey()
                    if (session.tokens != null && session.tokens.first != cred.accessToken) {
                        noiseTok = null
                        continue
                    }
                    lastRejection = Rejection(outcome.message, outcome.coreChanged)
                    // 契约 2：仅走中继时不必先试 HTTP（中继不转 HTTP，/v1/auth/refresh 一定不通）——下一轮直接用 Noise 首帧 hello
                    // 发 refresh_token 换新令牌；Core 走既有 hello_ok.auth 回新会话（onAuth 落盘），这条连接继续用，不用回家连 Wi-Fi。
                    val viaNoise = nextNoiseToken(cred)
                    if (viaNoise != null) { noiseTok = viaNoise; backoff.reset(); continue }
                    val unavailable = try {
                        if (refreshAuth()) {
                            // 成功后必须改用新 access_token，不能沿用上一轮的 Noise 预置票。
                            noiseTok = null
                            continue
                        }
                        null
                    } catch (_: DeviceRemovedException) {
                        waitRejoin(); continue
                    } catch (e: WrongCoreException) {
                        waitWrongCore(e.hostId, cred.base); continue
                    } catch (e: java.io.IOException) {
                        e.javaClass.simpleName
                    } catch (e: Exception) {
                        when {
                            e is JoinRequiredException || (e is AuthException && ApiError.isAuthN(e.status)) -> {
                                noiseTok = null
                                needsJoin = session
                                if (!roundReplaced() && session == sessionKey()) onJoinRequired?.invoke(lastRejection)
                                continue
                            }
                            e is AuthException -> "HTTP ${e.status}"
                            else -> throw e
                        }
                    }
                    // HTTP /v1/auth/refresh 这条路也走不通（地址全不可达 / 中继不转 HTTP / 网关没有这个接口）：这就是出门 >12h 后
                    // 必须回家连 Wi-Fi 的根因，改走 Noise 那条路。票由 AuthApi.refresh 记下（那一刻它已经拿到存着的 refresh_token）。
                    val viaNoiseLater = nextNoiseToken(cred, afterHttp = true)
                    if (viaNoiseLater != null) { noiseTok = viaNoiseLater; backoff.reset(); continue }
                    // 暂时不可达不应把用户送到重新加入页。
                    val d = backoff.nextDelayMs()
                    setState(if (unavailable != null) ConnState.Waiting(backoff.attempt, d, unavailable)
                        else ConnState.AuthFailed(outcome.message))
                    withTimeoutOrNull(d) { wake.receive() }
                }
                is Outcome.Rejected -> waitJoinRejected(outcome.code, outcome.message, activeRound.operationId)
                is Outcome.Denied -> {
                    // 403：认得出这台设备，只是这件事不归它做。不 refreshAuth（那是重新登录）、不清会话、不进 AuthFailed（界面会当成要重新配对）；
                    // 只提示一句，再按退避继续试——这条入口被拒不代表网络坏了，也不代表登录失效。
                    // 设备超限（outcome.code == "device_limit"，契约 1：HTTP 403 / code device_limit）走的就是这一支：
                    // 提示语由 authzText("device_limit") 给「已达 16 台设备上限，请先在设置 › 设备移除一台」，登录态原样保留。
                    authZNotice(outcome.code)
                    val d = backoff.nextDelayMs()
                    setState(ConnState.Waiting(backoff.attempt, d, "authz ${outcome.status}"))
                    withTimeoutOrNull(d) { wake.receive() }
                }
                is Outcome.Dropped -> {
                    val base = outcome.base ?: cred.base
                    // D4：把「这台电脑离线（合盖 / 关机）」和「本机网络不通」分开透给界面：前者换 Wi-Fi 也没用，后者才是网络的事
                    _offline.value = offlineOf(outcome, base)
                    if (!outcome.afterHello && pendingReason.compareAndSet(Reason.NET_CHANGED, null)) { setState(ConnState.Connecting(backoff.attempt)); continue } // 切网时掐掉的那次尝试不算这条入口坏了，马上在新网络上再来
                    if (outcome.cancelled) {
                        // 策略切换 / 主动重试作废的一轮：不是线路失败，不记 lastFailedUrl / handshakeFail，也不走加入重试 / 中继原地重试
                        val d = backoff.nextDelayMs()
                        setState(ConnState.Waiting(backoff.attempt, d, outcome.reason))
                        withTimeoutOrNull(d) { wake.receive() }
                        continue
                    }
                    if (cred.pairingToken != null && !outcome.afterHello) {
                        joinAttempts++
                        AppLog.i("Join", "第 $joinAttempts 次没连上：入口=${joinRouteOf(base)} 原因=${outcome.reason.take(60)} 用了 ${(clock() - joinT0)} ms" +
                            if (joinWindowOpen()) "；${joinRetryMs / 1000.0} 秒后再试" else "；窗口用完，按平常的退避走")
                        if (joinWindowOpen()) {
                            setState(ConnState.Waiting(backoff.attempt, joinRetryMs, outcome.reason))
                            withTimeoutOrNull(joinRetryMs) { wake.receive() }
                            continue
                        }
                    }
                    if (outcome.afterHello) {
                        // 主动换入口：直连选好的那条；切网：重新选路；其余是这条入口自己断了，下一轮先直接连回它。
                        // 记不记失败等重连上比过 started_at 再定（Core 重启不算入口坏），Core 先说了 bye 的不记、退避从头来
                        val sw = switchBase.also { switchBase = null }?.takeIf { RoutePolicy.canSwitch(it, lanOnly) }
                        val reasonBefore = pendingReason.getAndSet(null)
                        val net = reasonBefore != null
                        val alreadyCounted = outcome.closeCause is Liveness.CloseCause.ProbeTimeout
                        if (sw == null && !net && base != null && !outcome.bye && !alreadyCounted) pendingDrop = base to startedAt
                        if (outcome.bye) backoff.reset()
                        if (outcome.deadPathReroute) backoff.reset()
                        resumeBase = sw ?: base?.takeIf {
                            !net && cred.pairingToken == null && RoutePolicy.canSwitch(it, lanOnly)
                        }
                        if (sw != null) { setState(ConnState.Connecting(backoff.attempt)); continue }
                    } else if (resumed) {
                        // 直连原线路没成：没探过它通不通，不记成坏线路、不算一次失败，马上按平常的选路再来
                        setState(ConnState.Connecting(backoff.attempt))
                        continue
                    }
                    if (!outcome.afterHello && base != null && AuthApi.isRelay(base) && !relayRetried) {
                        relayRetried = true
                        setState(ConnState.Waiting(backoff.attempt, relayRetryMs, outcome.reason))
                        withTimeoutOrNull(relayRetryMs) { wake.receive() }
                        continue
                    }
                    relayRetried = false
                    if (!outcome.afterHello && outcome.countHandshakeFailure) {
                        lastFailedUrl = base
                        base?.let { stats.handshakeFail(it) } // 连续几次就降档（RouteStats.DEMOTE_AFTER）
                    }
                    val d = backoff.nextDelayMs()
                    setState(ConnState.Waiting(backoff.attempt, d, outcome.reason))
                    withTimeoutOrNull(d) { wake.receive() }
                }
            }
        }
    }

    /** 被移除：停在 Removed，直到 rejoin() 唤醒 */
    private suspend fun waitRejoin() {
        setState(ConnState.Removed)
        rejoinWake.receive()
        backoff.reset()
    }
    private val rejoinWake = Channel<Unit>(Channel.CONFLATED)
    /** 「重新连接」已带 rejoin 重新登录成功：恢复连接循环 */
    fun rejoin() {
        if (needsJoin != null) wake.trySend(Unit)
        joinRejectWake.trySend(Unit)
        rejoinWake.trySend(Unit)
    }

    /** 扫码加入被 Core 终态拒绝（node_taken 之类）：停在 [ConnState.JoinRejected]，**不重试**——
     *  同一个 node_id / 同一张一次性令牌再来多少次都是同一个结果（以前是 60 秒里白连 30 次，界面还说「链接已失效」）。
     *  用户重新扫码（[rejoin]）或点重试（[reconnectNow]）才继续。 */
    private suspend fun waitJoinRejected(code: String, message: String, operationId: Long) {
        synchronized(policyLock) {
            if (joinOperationId != operationId) return
            joinRejectWake.tryReceive() // 启动本次扫码的唤醒不能再放行已被拒绝的同一张链接。
            AppLog.w("Join", "Core 拒绝了这次加入：${code}（终态，不重试）")
            setState(ConnState.JoinRejected(code, message, operationId))
        }
        joinRejectWake.receive()
        backoff.reset()
    }
    private val joinRejectWake = Channel<Unit>(Channel.CONFLATED)

    /** 连到的不是设备加入的那台：停在 WrongCore，不重试；用户在选择页选完（[resolveWrongCore]）才继续 */
    private suspend fun waitWrongCore(hostId: String, base: String?) {
        setState(ConnState.WrongCore(hostId, base))
        wrongCoreWake.receive()
        backoff.reset()
    }
    private val wrongCoreWake = Channel<Unit>(Channel.CONFLATED)
    /** 选择页点了「继续用原来的」或「换到这个」（后者已先改了绑定）：恢复连接循环 */
    fun resolveWrongCore() { wrongCoreWake.trySend(Unit) }

    private val userRetry = java.util.concurrent.atomic.AtomicBoolean(false)
    /** 连接循环此刻正停在 [waitUserRetry] 里等用户：只有这时用户点重试才算「要过 Outdated 这一关」，
     *  [reconnectNow] 的 user 标志据此决定置不置 [userRetry]（离开时归 false，见 [waitUserRetry] 的 finally）。 */
    @Volatile private var waitingUserRetry = false
    /** 协议版本对不上：停在 Outdated，切网 / 回前台的自动唤醒不算，等用户亲手点重试（[reconnectNow] user = true）。
     *  进来**不**清 userRetry：用户点「再试一次 / 换新链接」时这一轮可能还在握手（还没停到这里），那一刻 userRetry 已经被置 true、
     *  wake 令牌已经进了 CONFLATED 通道；进来就 set(false) 会把这唯一一次用户意图抹掉，剩下的令牌让循环白转一圈再睡回去，
     *  表现就是「点了没反应 / 新链接也进不来」（P1）。只认 getAndSet 抓住的那一次。
     *  出去（被用户意图放行 / 循环被取消）时把残留清掉：标志只能用一次，留下的一枚会让下一个 Outdated 被糊过去。 */
    private suspend fun waitUserRetry(side: String) {
        // 先立「我在等用户」再改状态：reconnectNow 看到 Outdated 时 waitingUserRetry 一定已经是 true（不留中间那一拍）
        waitingUserRetry = true
        setState(ConnState.Outdated(side))
        try {
            while (!userRetry.getAndSet(false)) wake.receive()
            backoff.reset()
        } finally {
            waitingUserRetry = false
            userRetry.set(false)
        }
    }

    /** 日志里只记入口类别（中继 / 公网 / 局域网），不记地址和加入码 */
    private fun joinRouteOf(base: String?): String = when {
        base == null -> "-"
        AuthApi.isRelay(base) -> "中继"
        AuthApi.isPublic(base) -> "公网"
        else -> "局域网"
    }

    /**
     * 这次断开像「这台电脑离线」还是「本机网络不通」（D4）：线路那头**有回应**但对面没有 Familiar——
     * 中继 / 公网入口回 502 / 503 / 504（Core 没连上中继、入口后面的 Core 没起来），或 Core 自己关了服务（close 1012）——
     * 算离线，多半是笔记本合盖 / 关机；连不上 / 解析不了 / 超时 / 证书不对这些本机网络层面的事算网络不通。
     */
    private fun offlineOf(o: Outcome.Dropped, base: String?): Offline {
        val http = o.httpCode
        val asleep = (http != null && http in ASLEEP_HTTP) || o.closedCode == ASLEEP_CLOSE
        return if (asleep) Offline.Asleep(base) else Offline.Network(base)
    }

    private sealed interface Outcome {
        data object Removed : Outcome
        data class Outdated(val side: String) : Outcome
        data class WrongCore(val hostId: String) : Outcome
        data class AuthRejected(val message: String, val coreChanged: Boolean = false) : Outcome
        /** 403（AuthZ：fence_denied / role_insufficient / policy_locked …）：这条入口 / 这件事不归这台设备做。
         *  不清凭据、不跳配对页、不走 refreshAuth（那等于重新登录）；界面就地提示一句，按退避继续试（可能只是这条路径不归本机用）。
         *  status 是握手的 HTTP 状态（WS 升级被拒时拿不到错误体，code 暂时为 null，界面给通用句）；拿不到状态时也是 null（同 [ApiError.classify]）。 */
        data class Denied(val status: Int?, val reason: String, val code: String? = null) : Outcome
        /** Core 在 hello 之前明确拒绝，且这个码在终态白名单里（[isTerminalCode]）：code 原样透传给界面，不然只能落到通用 Closed(4401) 上 */
        data class Rejected(val code: String, val message: String) : Outcome
        /** base：实际失败 / 断开的那条入口（赛跑时可能不是首选）；null = 就是 [Credentials.base]。
         *  httpCode / closedCode：这次失败带回来的 HTTP 状态与关闭码，[offlineOf] 据此分「这台电脑离线」和「网络不通」。 */
        data class Dropped(val reason: String, val afterHello: Boolean = false, val bye: Boolean = false, val base: String? = null,
                           val httpCode: Int? = null, val closedCode: Int? = null,
                           /** 这一轮被策略 / 切网 / 主动重试作废，不是这条入口坏了：不计失败、不设 lastFailedUrl */
                           val cancelled: Boolean = false,
                           /** 所属连接的首个关闭原因（统一状态机登记） */
                           val closeCause: Liveness.CloseCause? = null,
                           /** 统一判死确认新连接未获业务响应且允许死路重选 */
                           val deadPathReroute: Boolean = false,
                           /** false = 加入候选失败已在候选终结时记过入口失败，不再重复记 */
                           val countHandshakeFailure: Boolean = true) : Outcome
    }

    private sealed interface WsEv
    private sealed interface SockEv : WsEv { val from: WebSocket }
    /** 首选入口等了 [raceDelayMs] 还没 hello_ok：该起下一条了 */
    private data object RaceTick : WsEv
    private data class Open(override val from: WebSocket, val atMs: Long = 0L) : SockEv
    private data class Msg(val text: String, override val from: WebSocket, val atMs: Long = 0L) : SockEv
    private data class Closed(val code: Int, val reason: String, override val from: WebSocket, val atMs: Long = 0L) : SockEv
    private data class Failed(val reason: String, val httpCode: Int?, override val from: WebSocket, val atMs: Long = 0L) : SockEv
    private data class JoinHealthEv(val index: Int, val result: HealthProbeResult) : WsEv
    private data object JoinTick : WsEv

    /**
     * 一次连接尝试里的一条候选入口：凭据、分层耗时、代次，以及可取消状态。
     * [retire] 可由外部线程（切网 / 主动重试）调用：先原子地标成退休再取消 socket；事件循环据此忽略它之后的一切迟到回调。
     */
    private class Racer(
        val gen: Long,
        @Volatile var epoch: Long,
        val cred: Credentials,
        val phase: ConnPhase,
        val startedAt: Long,
        val socket: WebSocket,
        val joinIndex: Int = -1,
        val joinTier: Int = 0,
    ) {
        @Volatile var preparedAtMs: Long? = null
        @Volatile var helloSentAtMs: Long? = null
        @Volatile var helloReceivedAtMs: Long? = null
        @Volatile var helloCommittedAtMs: Long? = null
        @Volatile var noiseMsg1SentAtMs: Long? = null
        @Volatile var noiseMsg2ReceivedAtMs: Long? = null
        private val retired = java.util.concurrent.atomic.AtomicBoolean(false)
        private val claimed = java.util.concurrent.atomic.AtomicBoolean(false)
        /** 还在竞速（没被取消也没被认领为赢家）；延迟任务据此决定要不要掐 */
        val live: Boolean get() = !retired.get() && !claimed.get()
        val isRetired: Boolean get() = retired.get()
        /** 取消并作废；即使刚好被认领，也能把尚未提交的赢家拉下来（提交前还会再核对一次） */
        fun retire() {
            if (!retired.compareAndSet(false, true)) return
            runCatching { socket.cancel() }
        }
        fun claim(): Boolean = !retired.get() && claimed.compareAndSet(false, true)
        fun adoptEpoch(next: Long) { if (!retired.get() && !claimed.get()) epoch = next }
    }

    /** 现在还没定胜负的候选（连接尝试中）；[networkChanged] / [forceReconnect] / 主动重试据此退休并取消旧尝试里的候选 */
    @Volatile private var attemptRacers: List<Racer> = emptyList()

    /** 默认网络变了（Wi-Fi↔蜂窝、IP 变了）：正在连的尝试绑在旧网络上，掐掉；退避清零、马上在新网络上再连（连着的情况用 [forceReconnect]） */
    fun networkChanged() {
        var connected: Connection? = null
        var doomed: List<Racer> = emptyList()
        synchronized(policyLock) {
            lanOnly = false // 换了网络：只允许局域网时跳过的公网入口重新可试
            policyEpoch.incrementAndGet()
            val c = current
            if (c != null) connected = c else {
                val live = attemptRacers.filter { !it.isRetired }
                if (live.isNotEmpty()) { requestReconnect(Reason.NET_CHANGED); doomed = live }
            }
        }
        if (connected != null) { forceReconnect(); return }
        doomed.forEach { it.retire() }
        reconnectNow()
    }

    /** 契约 2：这一轮连接改用 Noise 首帧 hello 换令牌 —— Refresh 先试刷新令牌，不行再一次设备凭据；hello_ok 之后归空 */
    private enum class NoiseTok { Refresh, DeviceSecret }
    @Volatile private var noiseTok: NoiseTok? = null

    /**
     * 这次连接要发的 hello。契约 2：[noiseTok] 非空时不带 access_token，改带 refresh_token（它被拒再试一次 device_secret）——
     * Core 验过后走既有 hello_ok.auth 发新令牌，客户端当场落盘并**继续用这条连接**，不用重连一次。
     * 其余字段照旧由 [FrameCodec.hello] 生成（proto/Frames.kt 不在本次白名单，所以令牌字段在这里改写）。
     * 只有钉着 Core 公钥（Noise 通道）且不是扫码加入时才换：明文 WS 上不许把刷新令牌发出去。
     */
    private fun helloOf(c: Credentials): String {
        val plain = FrameCodec.hello(c.accessToken, c.nodeId, seqStore.lastSeq,
            // 构建号取运行时装着的 versionCode（BuildStamp，读不到就 unknown）：编译期常量在换过包的机器上会冒充旧版本
            build = BuildStamp.installedVersionCode, route = c.route, pairingToken = c.pairingToken, displayName = c.displayName,
            tz = runCatching { java.util.TimeZone.getDefault().id }.getOrNull(), epoch = seqStore.epoch, bound = bound())
        if (c.pin == null || c.pairingToken != null) return plain
        val tok = noiseTok ?: return plain
        val t = AuthApi.ticket() ?: return plain
        val field = if (tok == NoiseTok.Refresh) "refresh_token" else "device_secret"
        val value = if (tok == NoiseTok.Refresh) t.refreshToken else t.deviceSecret
        if (value.isBlank()) return plain
        val o = FrameCodec.json.parseToJsonElement(plain).jsonObject
        val name = c.displayName
        return buildJsonObject {
            o.forEach { (k, v) -> if (k != "access_token") put(k, v) } // 契约 2：带了刷新令牌就不带访问令牌
            put(field, JsonPrimitive(value))
            // 契约 2 那张帧里还带 device_family / display_name（Frames.kt 的 hello 只在扫码加入时带这两个，这里补齐）
            if (o["device_family"] == null) put("device_family", JsonPrimitive("phone"))
            if (o["display_name"] == null && !name.isNullOrBlank()) put("display_name", JsonPrimitive(name))
        }.toString()
    }

    /**
     * 契约 2：这次握手被拒之后，能不能改用 Noise 首帧 hello 换令牌（refresh_token → device_secret 各一次）。
     * 三件事都成立才走：钉着 Core 公钥（走的是 Noise 通道）、手边有票、并且「仅走中继」或「HTTP /v1/auth/refresh 这条路走不通」。
     * 别的入口上 HTTP 刷新还能用时不走这条（刷新令牌不往 WS 上塞）。不会死循环：refresh_token 试过就不再来，
     * device_secret 也只试一次，两轮都不行就回到原来的退避 + 重新登录那条路。
     */
    private fun nextNoiseToken(cred: Credentials, afterHttp: Boolean = false): NoiseTok? {
        if (cred.pin == null) return null
        val relayOnly = cred.route == "relay" || AuthApi.isRelay(cred.base.orEmpty())
        if (!relayOnly && !(afterHttp && AuthApi.lastRefreshUnreachable)) return null
        val t = AuthApi.ticket() ?: return null
        return when {
            noiseTok == null && t.refreshToken.isNotBlank() -> NoiseTok.Refresh
            noiseTok == NoiseTok.Refresh && t.deviceSecret.isNotBlank() -> NoiseTok.DeviceSecret
            else -> null
        }
    }

    private enum class JoinSlotState { Pending, WaitingHealth, Opening, Prepared, Redeeming, Failed, Done }

    private suspend fun connectOnce(cred0: Credentials, joinOpId: Long = 0L, joinWindowDeadline: Long = Long.MAX_VALUE): Outcome {
        val joinMode = cred0.pairingToken != null
        val gen = connectGen.incrementAndGet()
        var epoch = 0L
        var retryMark = 0L
        var joinIdentityOk = true
        synchronized(policyLock) {
            epoch = policyEpoch.incrementAndGet()
            retryMark = userRetryEpoch.get()
            joinIdentityOk = joinOperationId == joinOpId && (!joinMode || clock() < joinWindowDeadline)
        }
        if (!joinIdentityOk) return Outcome.Dropped("join operation expired", false, false, cred0.base, cancelled = true, countHandshakeFailure = false)
        fun allowed(c: Credentials?): Boolean = c != null && (c.base == null || RoutePolicy.canSwitch(c.base, lanOnly))
        val root = if (joinMode) cred0 else {
            listOfNotNull(cred0, cred0.alt).firstOrNull { allowed(it) }
                ?: return Outcome.Dropped("route policy skipped", false, false, cred0.base, cancelled = true, countHandshakeFailure = false)
        }
        var cred = root
        val planStartedAt = clock()
        val joinDeadline: Long = if (joinMode) joinWindowDeadline else Long.MAX_VALUE
        val ch = Channel<WsEv>(Channel.UNLIMITED)
        val committed = java.util.concurrent.atomic.AtomicReference<Connection?>(null)
        var helloOk = false

        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) { ch.trySend(Open(webSocket, clock())) }
            override fun onMessage(webSocket: WebSocket, text: String) {
                val at = clock()
                // 明文 WS（老 Core / 单测）在有效文本消息入口登记活动；Noise 已在每个成功解密块上登记，不重复。
                if (webSocket !is NoiseWebSocket) {
                    val f = FrameCodec.decode(text)
                    if (f !is Frame.Unknown) {
                        val cc = committed.get()
                        if (cc != null && cc.socket === webSocket) cc.liveness.noteActivity(at)
                    }
                }
                ch.trySend(Msg(text, webSocket, at))
            }
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(code, null); ch.trySend(Closed(code, reason, webSocket, clock()))
            }
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) { ch.trySend(Closed(code, reason, webSocket, clock())) }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                ch.trySend(Failed(t.message ?: t.javaClass.simpleName, response?.code, webSocket, clock()))
            }
        }

        var bye = false
        var remoteEnd: String? = null
        val racers = LinkedHashMap<WebSocket, Racer>()
        val deadlines = ArrayList<Job>()
        var lastFail: Outcome.Dropped? = null
        var wrongSeen: Outcome.WrongCore? = null
        var alt: Credentials? = if (joinMode) null else root.alt?.takeIf { allowed(it) }
        var socket: WebSocket? = if (joinMode) null else null

        // ---------- 扫码加入候选：真实传输就绪与唯一兑换资格分开 ----------
        class JoinSlot(val index: Int, val cand: JoinCandidate, val cred: Credentials, val tier: Int) {
            var state = JoinSlotState.Pending
            var ws: WebSocket? = null
            var r: Racer? = null
            var prepDeadline: Long = Long.MAX_VALUE
            var preparedAt: Long = 0L
            var failure: String? = null
            val live: Boolean get() = state != JoinSlotState.Failed && state != JoinSlotState.Done
        }
        val joinSlots = ArrayList<JoinSlot>()
        if (joinMode) {
            val pairs = ArrayList<Pair<JoinCandidate, Credentials>>()
            if (cred0.joinCandidates.isNotEmpty()) {
                cred0.joinCandidates.forEach { jc ->
                    val c = cred0.copy(wsUrl = jc.wsUrl, base = jc.base, route = jc.route ?: cred0.route, alt = null, joinCandidates = emptyList())
                    if (allowed(c)) pairs.add(jc to c)
                }
            } else {
                // 兼容旧调用方：单凭据 / 顺序 alt 都转成加入候选，严格串行发送带令牌的 hello。
                var x: Credentials? = cred0
                while (x != null) {
                    val c = x.copy(alt = null, joinCandidates = emptyList())
                    if (allowed(c)) pairs.add(JoinCandidate(c.base.orEmpty(), c.wsUrl, c.route, c.route, trusted = true) to c)
                    x = x.alt
                }
            }
            val dedup = LinkedHashMap<String, Pair<JoinCandidate, Credentials>>()
            pairs.forEach { p -> dedup.putIfAbsent(AuthApi.normalize(p.first.base), p) }
            dedup.values.forEachIndexed { i, (jc, c) ->
                joinSlots.add(JoinSlot(i, jc, c, AuthApi.routeTier(jc.kind ?: AuthApi.urlKind(jc.base))))
            }
            if (joinSlots.isEmpty()) return Outcome.Dropped("route policy skipped", false, false, cred0.base, cancelled = true, countHandshakeFailure = false)
        }
        // 候选有效性判断之后才建立连接子作用域：提前返回不再泄漏 connJob；加入阶段的 tick / 匿名探测归独立子 Job，赢家提交即取消。
        val connJob = Job(scope.coroutineContext[Job])
        val connScope = CoroutineScope(scope.coroutineContext + SupervisorJob(connJob))
        val joinPhaseJob = SupervisorJob(connScope.coroutineContext[Job])
        val joinScope = CoroutineScope(connScope.coroutineContext + joinPhaseJob)
        var redeeming: JoinSlot? = null
        var redemptionDeadline = Long.MAX_VALUE
        val hasDirect = joinSlots.any { it.tier < 2 }
        val relayStartAt = if (!hasDirect) planStartedAt else planStartedAt + joinRelayDelayMs
        fun slotOf(r: Racer?): JoinSlot? = r?.takeIf { it.joinIndex >= 0 }?.let { joinSlots.getOrNull(it.joinIndex) }

        /** 只把这一轮仍然有效的候选发布给外部取消入口；旧轮次的 finally 不能清掉新轮次的快照 */
        fun publish() {
            synchronized(policyLock) {
                if (connectGen.get() == gen) attemptRacers = racers.values.filter { it.live }
            }
        }
        /** 候选必须属于本轮、属于当前策略代次、而且尚未被取消 / 认领 */
        fun isCurrent(r: Racer): Boolean = r.live && r.gen == gen && r.epoch == epoch && policyEpoch.get() == epoch

        fun open(c: Credentials, joinIndex: Int = -1, joinTier: Int = 0): WebSocket {
            val phase = ConnPhase(clock)
            val s: WebSocket = c.pin?.let { pin ->
                NoiseWebSocket(
                    http, c.wsUrl, pin, listener, phase, clock,
                    deferOpen = joinMode,
                    onReady = if (joinMode) { ws -> ch.trySend(Open(ws, clock())) } else null,
                )
            } ?: http.newWebSocket(Request.Builder().url(c.wsUrl).tag(ConnPhase::class.java, phase).build(), listener)
            val r = Racer(gen, epoch, c, phase, clock(), s, joinIndex, joinTier)
            racers[s] = r
            publish()
            if (!joinMode) {
                val limit = if (c.pairingToken != null) joinHelloTimeoutMs else ConnTimings.helloMs(c.base, helloTimeoutMs)
                // 到点只取消 socket（让它的失败走正常 preHelloFailed 记一条握手失败），不提前退休候选、不越过事件循环改 racers
                deadlines += connScope.launch { delay(limit); if (!helloOk && r.live) s.cancel() }
            }
            return s
        }

        fun failJoinSlot(slot: JoinSlot, reason: String, countRoute: Boolean = true) {
            if (!slot.live) return
            slot.state = JoinSlotState.Failed
            slot.failure = reason
            if (redeeming === slot) redeeming = null
            val r = slot.r
            if (r != null) {
                racers.remove(r.socket)
                r.retire()
            }
            publish()
            val norm = AuthApi.normalize(slot.cand.base)
            if (AuthApi.probeFail[norm] == null) {
                AuthApi.probeFail[norm] = when {
                    reason.contains("timeout", true) || reason.contains("超时") -> RouteDiag.TIMEOUT
                    else -> RouteDiag.UNREACHABLE
                }
            }
            if (countRoute && slot.ws != null) slot.cand.base.takeIf { it.isNotBlank() }?.let { stats.handshakeFail(it) }
            android.util.Log.w("pam", "加入候选 ${RouteDiag.label(slot.cand.base)} 未获兑换：$reason" +
                (r?.let { "（${it.phase.describe(reason)}）" } ?: ""))
        }

        fun openJoinSlot(slot: JoinSlot) {
            if (!slot.live || (slot.state != JoinSlotState.Pending && slot.state != JoinSlotState.WaitingHealth)) return
            val now = clock()
            if (joinDeadline != Long.MAX_VALUE && now >= joinDeadline) { failJoinSlot(slot, "join window expired", countRoute = false); return }
            if (!allowed(slot.cred)) { failJoinSlot(slot, "route policy skipped", countRoute = false); return }
            slot.state = JoinSlotState.Opening
            slot.prepDeadline = if (joinDeadline == Long.MAX_VALUE) now + joinHelloTimeoutMs else minOf(joinDeadline, now + joinHelloTimeoutMs)
            try {
                val s = open(slot.cred, slot.index, slot.tier)
                slot.ws = s
                slot.r = racers[s]
            } catch (e: Exception) {
                failJoinSlot(slot, "open failed ${e.message ?: e.javaClass.simpleName}", countRoute = false)
            }
        }

        fun progressJoin(): Outcome? {
            if (!joinMode || helloOk) return null
            val opReplaced = synchronized(policyLock) { joinOperationId != joinOpId }
            if (opReplaced) return Outcome.Dropped("join operation replaced", false, false, null, cancelled = true, countHandshakeFailure = false)
            val now = clock()
            if (joinDeadline != Long.MAX_VALUE && now >= joinDeadline) {
                joinSlots.filter { it.live }.forEach { failJoinSlot(it, "join window expired", countRoute = false) }
                redeeming = null
                return Outcome.Dropped("join window expired", false, false, null, cancelled = true, countHandshakeFailure = false)
            }
            for (s in joinSlots) {
                if (!s.live) continue
                if (s.r?.isRetired == true) { failJoinSlot(s, "cancelled", countRoute = false); continue }
                when (s.state) {
                    JoinSlotState.WaitingHealth -> if (now >= s.prepDeadline) failJoinSlot(s, "health timeout")
                    JoinSlotState.Opening -> if (now >= s.prepDeadline) failJoinSlot(s, "handshake timeout")
                    JoinSlotState.Prepared -> if (now - s.preparedAt >= joinPreparedTtlMs) failJoinSlot(s, "prepared candidate expired", countRoute = false)
                    JoinSlotState.Redeeming -> if (now >= redemptionDeadline) failJoinSlot(s, "hello timeout")
                    else -> {}
                }
            }
            val directLive = joinSlots.any { it.tier < 2 && it.live }
            val relayDue = !hasDirect || !directLive || now >= relayStartAt
            if (relayDue) joinSlots.filter { it.live && it.tier == 2 && it.state == JoinSlotState.Pending }.forEach { openJoinSlot(it) }

            if (redeeming == null) {
                val prepared = joinSlots.filter { it.live && it.state == JoinSlotState.Prepared && it.r?.live == true }
                if (prepared.isNotEmpty()) {
                    val best = prepared.sortedWith(compareBy<JoinSlot>({ it.tier }, { it.index }, { it.preparedAt })).first()
                    // 同档里更靠前的候选（如原首选 / 更高优先级入口）还在准备时，短时间内等它；等不到再用已就绪的
                    val betterPending = joinSlots.any {
                        it.live && it.state != JoinSlotState.Prepared &&
                            (it.tier < best.tier || (it.tier == best.tier && best.tier < 2 && it.index < best.index))
                    }
                    val waitUntil = planStartedAt + joinDirectWaitMs
                    if (!(betterPending && now < waitUntil)) {
                        val r = best.r
                        if (r == null || !r.live || r.isRetired) {
                            failJoinSlot(best, "stale prepared", countRoute = false)
                        } else {
                            val hello = helloOf(best.cred)
                            var claimed = false
                            var sent = false
                            var failure: String? = null
                            // 最终发送资格与 send(hello) 必须在同一 policyLock 临界区：重新读单调时钟并核对操作 / 代次 / 候选 / 策略 / 截止时间。
                            synchronized(policyLock) {
                                val at = clock()
                                val stillOk = redeeming == null &&
                                    joinOperationId == joinOpId &&
                                    connectGen.get() == gen &&
                                    policyEpoch.get() == epoch &&
                                    userRetryEpoch.get() == retryMark &&
                                    best.live && best.state == JoinSlotState.Prepared &&
                                    best.r === r &&
                                    r.live && !r.isRetired && r.gen == gen && r.epoch == epoch &&
                                    allowed(best.cred) &&
                                    at < joinDeadline &&
                                    at - best.preparedAt < joinPreparedTtlMs
                                if (stillOk) {
                                    val sentAt = clock()
                                    if (sentAt >= joinDeadline) {
                                        failure = "join window expired"
                                    } else {
                                        r.phase.enter(ConnPhase.HELLO)
                                        r.helloSentAtMs = sentAt
                                        best.state = JoinSlotState.Redeeming
                                        redeeming = best
                                        redemptionDeadline = minOf(joinDeadline, sentAt + joinHelloTimeoutMs)
                                        claimed = true
                                        sent = best.ws?.send(hello) == true
                                    }
                                } else {
                                    failure = when {
                                        !allowed(best.cred) -> "route policy skipped"
                                        joinOperationId != joinOpId || connectGen.get() != gen ||
                                            policyEpoch.get() != epoch || userRetryEpoch.get() != retryMark -> "cancelled"
                                        at >= joinDeadline -> "join window expired"
                                        at - best.preparedAt >= joinPreparedTtlMs -> "prepared candidate expired"
                                        else -> "stale prepared"
                                    }
                                }
                            }
                            if (!claimed) {
                                when (failure) {
                                    "join window expired", "route policy skipped", "stale prepared", "prepared candidate expired" ->
                                        failJoinSlot(best, failure!!, countRoute = false)
                                    else -> Unit // 操作 / 策略 / 重试代次已作废：交给事件循环按 settleRetired 收口，不碰候选
                                }
                            } else if (sent) {
                                joinTrustedBases.add(AuthApi.normalize(best.cand.base))
                                AppLog.i("Join", "获准发送配对 hello：${RouteDiag.label(best.cand.base)}（候选 #${best.index + 1}，唯一在途兑换）")
                            } else {
                                failJoinSlot(best, "hello send failed")
                            }
                        }
                    }
                }
            }
            if (joinSlots.none { it.live } && racers.isEmpty() && redeeming == null) {
                return Outcome.Dropped("加入候选全部失败", false, false, null, countHandshakeFailure = false)
            }
            return null
        }

        /** 起下一条入口（仅普通会话赛跑；扫码加入的候选由 [progressJoin] 统一调度，绝不并发兑换） */
        fun startAlt(): Boolean {
            if (joinMode) return false
            synchronized(policyLock) {
                val a = alt ?: return false
                alt = null
                if (!allowed(a)) {
                    android.util.Log.i("pam", "跳过策略不再允许的备用入口 ${a.base?.let(RouteDiag::label) ?: "-"}")
                    return false
                }
                if (epoch != policyEpoch.get() || userRetryEpoch.get() != retryMark || pendingReason.get() == Reason.NET_CHANGED) {
                    android.util.Log.i("pam", "跳过已作废轮次的备用入口 ${a.base?.let(RouteDiag::label) ?: "-"}")
                    return false
                }
                android.util.Log.i("pam", "并发起下一条入口 ${a.base?.let(RouteDiag::label) ?: "-"}（首选 ${root.base?.let(RouteDiag::label) ?: "-"} 还没握手成功）")
                open(a)
                return true
            }
        }

        fun preHelloFailed(from: WebSocket, out: Outcome.Dropped): Outcome.Dropped? {
            val r = racers.remove(from)
            publish()
            if (r != null) {
                android.util.Log.w("pam", "握手没成 ${r.cred.base?.let(RouteDiag::label) ?: "-"}：${r.phase.describe(out.reason)}")
                val stale = synchronized(policyLock) {
                    !r.live || r.epoch != epoch || policyEpoch.get() != epoch ||
                        userRetryEpoch.get() != retryMark || pendingReason.get() == Reason.NET_CHANGED
                }
                if (stale) {
                    r.retire()
                    return Outcome.Dropped("cancelled", base = socketBase(r.cred), cancelled = true, countHandshakeFailure = false)
                }
            }
            if (racers.values.any { isCurrent(it) }) { r?.cred?.base?.let { stats.handshakeFail(it) }; return null }
            if (startAlt()) { r?.cred?.base?.let { stats.handshakeFail(it) }; return null }
            return out
        }

        fun latchLanOnly(from: WebSocket): Outcome? {
            var nextEpoch = 0L
            var staleEvent = false
            synchronized(policyLock) {
                val r = racers[from]
                val candidateCurrent = if (helloOk) from === socket else (r != null && r.live && r.gen == gen && r.epoch == epoch)
                val externalInvalidated = policyEpoch.get() != epoch || userRetryEpoch.get() != retryMark ||
                    pendingReason.get() == Reason.NET_CHANGED
                if (externalInvalidated || !candidateCurrent || r?.isRetired == true) staleEvent = true
                else {
                    markLanOnly()
                    nextEpoch = policyEpoch.get()
                }
            }
            if (staleEvent) return Outcome.Dropped("cancelled", afterHello = helloOk, cancelled = true, countHandshakeFailure = false)
            if (helloOk) {
                if (!allowed(cred)) {
                    val cc = committed.get()
                    if (cc != null) closeConnection(cc, Liveness.CloseCause.Local("只允许局域网", "lan_only"), cancelSocket = true)
                    return Outcome.Dropped("lan_only", afterHello = true, base = socketBase(cred), closedCode = LAN_ONLY_CLOSE, countHandshakeFailure = false)
                }
                return null
            }
            epoch = nextEpoch
            val removed = racers.values.filter { !allowed(it.cred) }
            removed.forEach { racers.remove(it.socket) }
            removed.forEach { it.retire() }
            if (joinMode) removed.forEach { r -> slotOf(r)?.let { failJoinSlot(it, "lan_only route policy", countRoute = false) } }
            racers.values.forEach { it.adoptEpoch(epoch) }
            publish()
            if (joinMode) {
                joinSlots.filter { it.live && !allowed(it.cred) }.forEach { failJoinSlot(it, "lan_only route policy", countRoute = false) }
                if (joinSlots.any { it.live } || racers.values.any { isCurrent(it) }) {
                    // 允许的 LAN 候选可能仍在等待 health / 打开 / 就绪；后续事件/节拍推进
                    return null
                }
                return Outcome.Dropped("lan_only", base = socketBase(cred), cancelled = true, countHandshakeFailure = false)
            }
            if (racers.values.any { isCurrent(it) }) return null
            if (startAlt() && racers.values.any { isCurrent(it) }) return null
            return Outcome.Dropped("lan_only", base = socketBase(cred), cancelled = true, countHandshakeFailure = false)
        }

        fun wrongCoreFrom(from: WebSocket, hostId: String): Outcome.WrongCore? {
            val out = Outcome.WrongCore(hostId)
            wrongSeen = out
            val r = racers.remove(from)
            publish()
            try { from.close(1000, null) } catch (_: Exception) { from.cancel() }
            if (joinMode) {
                slotOf(r)?.let { failJoinSlot(it, "wrong_core", countRoute = it.ws != null) }
                if (joinSlots.any { it.live } || racers.values.any { isCurrent(it) }) return null
                return out
            }
            if (racers.values.any { isCurrent(it) } || startAlt()) { r?.cred?.base?.let { stats.handshakeFail(it) }; return null }
            return out
        }

        fun settleRetired(): Outcome? {
            if (joinMode) {
                if (joinOperationId != joinOpId) return Outcome.Dropped("join operation replaced", base = socketBase(cred), cancelled = true, countHandshakeFailure = false)
                if (pendingReason.get() == Reason.NET_CHANGED) return Outcome.Dropped("network changed", base = socketBase(cred), cancelled = true, countHandshakeFailure = false)
                if (userRetryEpoch.get() != retryMark) return Outcome.Dropped("retry", base = socketBase(cred), cancelled = true, countHandshakeFailure = false)
                if (policyEpoch.get() != epoch) return Outcome.Dropped("policy changed", base = socketBase(cred), cancelled = true, countHandshakeFailure = false)
                joinSlots.filter { it.live && it.r?.isRetired == true }.forEach { failJoinSlot(it, "cancelled", countRoute = false) }
                return progressJoin()
            }
            if (racers.values.any { isCurrent(it) }) return null
            if (pendingReason.get() == Reason.NET_CHANGED)
                return Outcome.Dropped("network changed", base = socketBase(cred), cancelled = true, countHandshakeFailure = false)
            if (userRetryEpoch.get() != retryMark)
                return Outcome.Dropped("retry", base = socketBase(cred), cancelled = true, countHandshakeFailure = false)
            if (policyEpoch.get() != epoch)
                return Outcome.Dropped("policy changed", base = socketBase(cred), cancelled = true, countHandshakeFailure = false)
            if (startAlt() && racers.values.any { isCurrent(it) }) return null
            return lastFail ?: Outcome.Dropped("cancelled", base = socketBase(cred), cancelled = true, countHandshakeFailure = false)
        }

        try {
            if (!joinMode) {
                socket = open(root)
                // 带一次性配对令牌（扫码加入）的凭据不并发第二条 hello；普通会话照旧 happy eyeballs 赛跑。
                if (alt != null && cred0.pairingToken == null) deadlines += connScope.launch { delay(raceDelayMs); if (!helloOk) ch.trySend(RaceTick) }
            } else {
                // 直连候选：可信（node_taken 重放 / 单凭据兼容）直接开真实传输；其余先做本次匿名 health（仅结果归属本轮）。
                // 中继候选永不等独立 /v1/health：由 progressJoin 在 0 ms（无直连）或 LAN_WAIT_MS 后直接开真实 WS/Noise。
                for (s in joinSlots) {
                    when {
                        s.tier == 2 -> {}
                        s.cand.trusted -> openJoinSlot(s)
                        else -> {
                            s.state = JoinSlotState.WaitingHealth
                            val now = clock()
                            val budget = RouteStats.probeTimeoutMs(s.cand.base) + 1_000L
                            s.prepDeadline = if (joinDeadline == Long.MAX_VALUE) now + budget else minOf(joinDeadline, now + budget)
                            joinScope.launch {
                                val res = try { probeJoin(s.cand.base) } catch (ce: CancellationException) { throw ce } catch (e: Exception) { HealthProbeResult.Failed(RouteDiag.reasonOf(e)) }
                                ch.trySend(JoinHealthEv(s.index, res))
                            }
                        }
                    }
                }
                joinScope.launch {
                    while (isActive) {
                        delay(joinTickMs)
                        if (!helloOk) ch.trySend(JoinTick)
                    }
                }
                progressJoin()?.let { return it }
            }

            for (ev in ch) {
                if (ev is RaceTick) {
                    if (!helloOk) {
                        if (!racers.values.any { isCurrent(it) }) { settleRetired()?.let { return it }; continue }
                        startAlt()
                    }
                    continue
                }
                if (ev is JoinHealthEv) {
                    if (helloOk) continue
                    if (joinOperationId != joinOpId) { settleRetired()?.let { return it }; continue }
                    val slot = joinSlots.getOrNull(ev.index) ?: continue
                    if (slot.live && slot.state == JoinSlotState.WaitingHealth) {
                        when (val r = ev.result) {
                            is HealthProbeResult.Ok -> { stats.ok(slot.cand.base, r.latencyMs); openJoinSlot(slot) }
                            is HealthProbeResult.SoftTimeout -> openJoinSlot(slot) // 仅探测超时：交给真实 WS/Noise 再验证
                            is HealthProbeResult.Failed -> failJoinSlot(slot, "probe ${r.reason}", countRoute = false)
                        }
                    }
                    progressJoin()?.let { return it }
                    continue
                }
                if (ev is JoinTick) { if (!helloOk) progressJoin()?.let { return it }; continue }
                ev as SockEv
                val from = ev.from
                if (helloOk) {
                    if (from !== socket) continue // 输掉 / 已作废的那条：它的迟到事件一律不管
                } else {
                    val r = racers[from] ?: continue // 已退休 / 已被移除的候选：不更新任何状态，也不记入口失败
                    if (joinMode) {
                        val slot = slotOf(r)
                        val stale = !r.live || r.isRetired || r.gen != gen || r.epoch != epoch || policyEpoch.get() != epoch ||
                            joinOperationId != joinOpId || clock() >= joinDeadline || slot == null || !slot.live
                        if (stale) {
                            racers.remove(from); publish()
                            if (slot != null && slot.live) failJoinSlot(slot, "cancelled", countRoute = false)
                            settleRetired()?.let { return it }
                            continue
                        }
                    } else if (!isCurrent(r)) {
                        racers.remove(from)
                        publish()
                        settleRetired()?.let { return it }
                        continue
                    }
                }
                when (ev) {
                    is Open -> {
                        val r = racers[from] ?: continue
                        if (joinMode) {
                            val slot = slotOf(r) ?: continue
                            if (!slot.live) continue
                            val at = ev.atMs.takeIf { it > 0 } ?: clock()
                            r.preparedAtMs = at
                            r.noiseMsg2ReceivedAtMs = (from as? NoiseWebSocket)?.msg2ReceivedAt ?: at
                            slot.preparedAt = at
                            slot.state = JoinSlotState.Prepared
                            joinTrustedBases.add(AuthApi.normalize(slot.cand.base))
                            progressJoin()?.let { return it }
                        } else {
                            r.phase.enter(ConnPhase.HELLO)
                            val hello = helloOf(r.cred)
                            val sentAt = clock()
                            r.helloSentAtMs = sentAt
                            if (!from.send(hello)) {
                                val out = Outcome.Dropped("hello send failed", false, false, socketBase(r.cred), countHandshakeFailure = false)
                                val next = preHelloFailed(from, out)
                                if (next != null) return wrongSeen ?: next
                                lastFail = out
                            }
                        }
                    }
                    is Msg -> {
                        val at = ev.atMs.takeIf { it > 0 } ?: clock()
                        val f = FrameCodec.decode(ev.text)
                        if (joinMode && !helloOk && f is Frame.HelloOk) {
                            val r = racers[from]!!
                            val slot = slotOf(r)!!
                            if (redeeming !== slot || r.helloSentAtMs == null || joinOperationId != joinOpId) {
                                racers.remove(from); publish()
                                failJoinSlot(slot, "unexpected hello_ok before redemption", countRoute = false)
                                continue
                            }
                        }
                        when (f) {
                            is Frame.HelloOk -> {
                                val won = racers[from]
                                if (won == null) { from.cancel(); continue }
                                var invalid = false
                                var skipWrong = false
                                var winOutcome: Outcome? = null
                                // 代次 / 策略兜底与外部作废在同一把锁里串行：即使成功帧已排在事件队列里，已退休或旧代次的候选也不能提交为已连接
                                synchronized(policyLock) {
                                    val joinSlot = slotOf(won)
                                    val commitNow = clock()
                                    // 提交前再次核对同一操作、连接 / 策略 / 重试代次、唯一兑换者、候选状态和两个绝对截止时间；再 claim / onAuth。
                                    val joinCommitOk = !joinMode || (
                                        joinSlot != null && joinSlot.live && joinSlot.r === won &&
                                            redeeming === joinSlot && joinSlot.state == JoinSlotState.Redeeming &&
                                            joinOperationId == joinOpId &&
                                            won.gen == gen && connectGen.get() == gen &&
                                            won.epoch == epoch && policyEpoch.get() == epoch &&
                                            userRetryEpoch.get() == retryMark &&
                                            allowed(won.cred) &&
                                            commitNow < joinDeadline && commitNow < redemptionDeadline
                                        )
                                    if (!isCurrent(won) || !joinCommitOk || !won.claim()) {
                                        invalid = true
                                    } else if (won.cred.pairingToken == null && Proto.wrongCore(bound(), f.hostId)) {
                                        val wrong = wrongCoreFrom(from, f.hostId.orEmpty())
                                        if (wrong != null) winOutcome = wrong else skipWrong = true
                                    } else if (Proto.issue(coreProto = f.proto) == "core") {
                                        won.retire()
                                        runCatching { from.close(1000, null) }
                                        winOutcome = Outcome.Outdated("core")
                                    } else {
                                        var authReady = true
                                        if (won.cred.pairingToken != null) {
                                            val a = f.auth
                                            if (a == null) {
                                                authReady = false
                                                winOutcome = Outcome.Rejected("auth_failed", "加入成功响应缺少认证信息")
                                            } else if (onAuth != null) {
                                                val saved = try { onAuth!!.invoke(a, won.cred.base) } catch (_: Throwable) { false }
                                                if (!saved) {
                                                    authReady = false
                                                    winOutcome = Outcome.Rejected("auth_failed", "认证信息没有保存成功")
                                                }
                                            }
                                        } else f.auth?.let { a ->
                                            val saved = try { onAuth?.invoke(a, won.cred.base) ?: true } catch (_: Throwable) { false }
                                            if (!saved) {
                                                authReady = false
                                                winOutcome = Outcome.Dropped("认证信息保存失败", false, false, won.cred.base, countHandshakeFailure = false)
                                            }
                                        }
                                        if (!authReady) {
                                            won.retire()
                                            runCatching { from.cancel() }
                                        } else {
                                            val helloSent = won.helloSentAtMs ?: clock()
                                            val receivedAt = at
                                            helloOk = true
                                            joinPhaseJob.cancel()
                                            won.helloReceivedAtMs = receivedAt
                                            won.noiseMsg1SentAtMs = (from as? NoiseWebSocket)?.msg1SentAt
                                            won.noiseMsg2ReceivedAtMs = (from as? NoiseWebSocket)?.msg2ReceivedAt
                                            socket = from; cred = won.cred
                                            racers.values.filter { it.socket !== from }.forEach { it.retire() }
                                            if (joinMode) joinSlots.forEach { s ->
                                                if (s === joinSlot) { s.r = won } else if (s.live) { s.state = JoinSlotState.Done; s.r?.retire() }
                                            }
                                            racers.clear(); publish()
                                            deadlines.forEach { it.cancel() }
                                            val helloRtt = (receivedAt - helloSent).coerceAtLeast(0)
                                            android.util.Log.i("pam", "连上 ${won.cred.base?.let(RouteDiag::label) ?: "-"}：hello $helloRtt ms，" +
                                                "msg1→msg2 ${(won.noiseMsg2ReceivedAtMs ?: 0) - (won.noiseMsg1SentAtMs ?: 0)} ms，${won.phase.summary()}" +
                                                if (joinMode) "（加入候选 #${joinSlot?.index?.plus(1) ?: 1}）" else if (won.cred !== root) "（赛跑赢了首选）" else "")
                                            CoreClock.note(f.nowMs)
                                            pendingDrop?.let { (url, before) -> if (RouteStats.dropCountsAgainstRoute(false, before, f.startedAt)) stats.fail(url) }
                                            pendingDrop = null; startedAt = f.startedAt
                                            val firstEpoch = seqStore.epoch == null && f.epoch != null
                                            f.epoch?.let { seqStore.epoch = it }
                                            if (f.reset || (firstEpoch && seqStore.epoch != null)) seqStore.lastSeq = f.seq
                                            if (f.reset && everConnected) _dataResets.value += 1
                                            everConnected = true
                                            if (cred.pairingToken != null) { endJoin(); AppLog.i("Join", "加入成功（第 ${joinAttempts + 1} 次连接，入口 ${joinRouteOf(cred.base)}）") }
                                            typingPingMs = f.typingPingMs
                                            namingAsked = f.namingAsked
                                            credentialMasking = f.credentialMasking
                                            _restarting.value = if (f.restarting) Restart.Soon else null
                                            _diskLevel.value = diskLevelOf(f.disk)
                                            ClientConfig.onSnapshot(f.clientConfig)
                                            _depsOk.value = f.depsOk
                                            _asrModels.value = f.asrModels
                                            _voiceServer.value = f.voiceServer?.let { dev.yoli.pam.voice.AsrRoute.Server(it.available, it.reason, it.model) } ?: dev.yoli.pam.voice.AsrRoute.Server(false, "off")
                                            voicePolicy = dev.yoli.pam.voice.AsrRoute.Policy.from(f.voiceClient)
                                            dev.yoli.pam.ui.soul.SoulStore.onHello(f.soul)
                                            if (f.modules != null) dev.yoli.pam.ui.ModuleStore.replace(f.modules) else dev.yoli.pam.ui.ModuleStore.markKnown()
                                            _status.value = f.status ?: emptyMap()
                                            hasStatus = f.status != null

                                            val newConn = Connection(gen, from, won.cred, won.cred.base, won.phase, helloSent, receivedAt, helloRtt, livenessConfig())
                                            (from as? NoiseWebSocket)?.let { n ->
                                                val t = Tunnel(n)
                                                newConn.tunnel = t
                                                // 有效 Noise 块（含未完结大帧、流块）在成功解密后登记；旧连接的回调因 current 身份核对不会污染新连接。
                                                n.onStream = { bytes -> if (current === newConn) t.onFrame(bytes) }
                                                n.onRx = { if (current === newConn) newConn.liveness.noteActivity(clock()) }
                                                Tunnel.set(t, from.request().url.let { u -> u.host + if (u.port != 443 && u.port != 80) ":${u.port}" else "" })
                                                won.cred.pin?.let { pin ->
                                                    BulkConn.bind(BulkConn.Target(http, won.cred.wsUrl, pin, won.cred.nodeId) {
                                                        kotlinx.coroutines.runBlocking { request("bulk.ticket", timeoutMs = 10_000, waitConnectedMs = 0) }.str("ticket") ?: throw java.io.IOException("no ticket")
                                                    })
                                                }
                                            }
                                            backoff.reset()
                                            noiseTok = null
                                            needsJoin = null
                                            lastFailedUrl = null; lastRejection = null; relayRetried = false; pendingReason.set(null)
                                            cred.base?.let { stats.handshakeOk(it) }
                                            connectedBase = cred.base?.let(AuthApi::normalize)
                                            lastHelloRaw = f.raw?.let { raw ->
                                                JsonObject(raw.filterKeys { it !in HELLO_PRIVATE_KEYS })
                                            }
                                            f.roster?.let { r -> runCatching { onRoster?.invoke(r) } }
                                            helloSeq = f.seq
                                            // 发布顺序：先完整构造并绑定，再写 connectedAtMs，在 policyLock 内发布唯一可发送连接，最后发布 generation 与 Connected。
                                            newConn.connectedAtMs = clock()
                                            won.helloCommittedAtMs = newConn.connectedAtMs
                                            committed.set(newConn)
                                            readyConnection.value = newConn
                                            _generation.value = gen
                                            setState(ConnState.Connected(f.coreId))
                                            connScope.launch { pinger(newConn) }
                                            onConnected?.let { cb -> connScope.launch { runCatching { cb() } } }
                                            connScope.launch { runCatching { BackgroundPause.apply(request("background.status")) } }
                                        }
                                    }
                                }
                                if (invalid) {
                                    won.retire(); racers.remove(from); publish()
                                    if (joinMode) slotOf(won)?.let { failJoinSlot(it, "invalidated", countRoute = false) }
                                    settleRetired()?.let { return it }; continue
                                }
                                if (skipWrong) continue
                                winOutcome?.let { return it }
                            }
                            is Frame.Res -> {
                                val cc = committed.get()
                                if (cc != null && from === cc.socket) {
                                    // 已知响应 = 当前连接 pending 或已超时 / 取消请求的有限迟到记录；未知 ID 只作为有效帧活动，不算本连接业务往返。
                                    val pending = cc.pending.remove(f.id)
                                    val late = if (pending == null) cc.takeLateResponse(f.id, at) else false
                                    val known = pending != null || late
                                    cc.liveness.noteFrame(Liveness.FrameKind.Response, knownResponse = known, nowMs = at)
                                    if (known) { cc.lastResponseAtMs = at; deadPathStrikes.set(0) }
                                    pending?.let { p ->
                                        if (f.ok) p.deferred.complete(f.result ?: JsonObject(emptyMap()))
                                        else p.deferred.completeExceptionally(RpcException(f.error?.code ?: "error", f.error?.message ?: "", model = f.error?.model, remote = true))
                                    }
                                }
                            }
                            is Frame.Event -> {
                                val cc = committed.get()
                                f.seq?.let { if (it > seqStore.lastSeq) seqStore.lastSeq = it }
                                if (f.event == "delta.turn_done") f.payload.str("session_id")?.let { cc?.activeTurns?.remove(it) }
                                if (f.event == "core.restarting") _restarting.value = restartPhase(f.payload.str("phase"))
                                if (f.event == "modules.updated") dev.yoli.pam.ui.ModuleStore.replace(f.payload["modules"] as? JsonObject)
                                if (f.event == "nav.bar.updated") dev.yoli.pam.ui.TabOrder.applyRemote(f.payload)
                                if (f.event == "storage.level") _diskLevel.value = diskLevelOf(f.payload.str("level"))
                                if (f.event == "background.updated") BackgroundPause.apply(f.payload)
                                if (f.event == "config.updated") ClientConfig.onSnapshot(f.payload)
                                if (f.event == "edition.updated") (f.payload["unrestricted"] as? kotlinx.serialization.json.JsonPrimitive)
                                    ?.takeIf { !it.isString }?.content?.toBooleanStrictOrNull()?.let(ClientConfig::onEdition)
                                if (f.event == "deps.status") _depsOk.value = depsOkOf(f.payload)
                                if (f.event == "voice.model") _voiceServer.value = _voiceServer.value.after(dev.yoli.pam.voice.AsrRoute.CoreModel.of(f.payload))
                                if (f.event == "agent.status") AgentStatus.of(f.payload)?.let { a -> _status.value = _status.value + (a.sessionId to a) }
                                // 顶层语音帧现在也统一走协议无关的 Event 通道：合法带 id 的帧再喂给原生听写引擎。
                                if (f.seq == null && f.payload.str("type") == f.event &&
                                    (f.event == "voice.transcript" || f.event == "voice.error")) {
                                    f.payload.str("id")?.takeIf { it.isNotBlank() }?.let { id ->
                                        _voice.tryEmit(Frame.Voice(f.event, id, f.payload))
                                    }
                                }
                                _events.emit(f)
                            }
                            is Frame.Invoke -> if (markInvoke(f.id)) {
                                val j = (if (f.command in durableCommands) scope else connScope).launch(start = CoroutineStart.LAZY) {
                                    try { handleInvoke(f) } finally { invokeJobs.remove(f.id) }
                                }
                                invokeJobs[f.id] = j
                                j.start()
                            }
                            is Frame.InvokeCancel -> invokeJobs.remove(f.id)?.cancel()
                            is Frame.Voice -> _voice.tryEmit(f)
                            is Frame.Pong -> {
                                val cc = committed.get()
                                cc?.liveness?.noteFrame(Liveness.FrameKind.Pong, probeId = f.probeId, nowMs = at)?.pongRttMs?.let { rtt ->
                                    cc.normalizedBase?.let { stats.echo(it, rtt) }
                                }
                            }
                            Frame.Ping -> from.send(FrameCodec.pong())
                            Frame.Bye -> { bye = true; stats.holdForRestart() }
                            is Frame.Error -> if (f.error.code == "device_removed") {
                                committed.get()?.let { closeConnection(it, Liveness.CloseCause.Local("device_removed", "device_removed"), cancelSocket = false) }
                                runCatching { from.close(1000, null) }
                                return Outcome.Removed
                            } else if (f.error.code == "wrong_core") {
                                wrongCoreFrom(from, "")?.let { return it }
                            } else if (Proto.issue(errorCode = f.error.code) == "client") {
                                committed.get()?.let { closeConnection(it, Liveness.CloseCause.Local("client_too_old", "protocol"), cancelSocket = false) }
                                runCatching { from.close(1000, null) }
                                return Outcome.Outdated("client")
                            } else if (f.error.code == LAN_ONLY) {
                                latchLanOnly(from)?.let { return it }
                            } else if (ApiError.isAuthZ(code = f.error.code)) {
                                committed.get()?.let { closeConnection(it, Liveness.CloseCause.ProtocolError("authz ${f.error.code}"), cancelSocket = false) }
                                runCatching { from.close(1000, null) }
                                return Outcome.Denied(null, f.error.message.ifBlank { f.error.code }, f.error.code)
                            } else if (isTerminalCode(f.error.code)) {
                                committed.get()?.let { closeConnection(it, Liveness.CloseCause.ProtocolError("error ${f.error.code}"), cancelSocket = false) }
                                runCatching { from.close(1000, null) }
                                return if (cred.pairingToken != null) Outcome.Rejected(f.error.code, f.error.message)
                                else Outcome.AuthRejected(f.error.message.ifBlank { f.error.code })
                            } else if (!helloOk && isAuthCode(f.error.code)) {
                                runCatching { from.close(1000, null) }
                                return Outcome.AuthRejected(f.error.message.ifBlank { f.error.code })
                            } else if (!helloOk && cred.pairingToken != null) {
                                runCatching { from.close(1000, null) }
                                val base = racers[from]?.cred?.base ?: socketBase(cred)
                                if (joinMode) {
                                    slotOf(racers[from])?.let { failJoinSlot(it, "error ${f.error.code}") }
                                    progressJoin()?.let { return it }
                                    lastFail = Outcome.Dropped("error ${f.error.code}", false, bye, base)
                                    continue
                                }
                                return Outcome.Dropped("error ${f.error.code}", helloOk, bye, base)
                            }
                            is Frame.Unknown -> Unit
                        }
                    }
                    is Closed -> {
                        if (!helloOk && ev.code == WRONG_CORE_CLOSE) { wrongCoreFrom(from, "")?.let { return it }; continue }
                        if (ev.code == LAN_ONLY_CLOSE) {
                            latchLanOnly(from)?.let { return it }
                            if (!helloOk && racers[from] == null) continue
                        }
                        if (helloOk) {
                            val cc = committed.get()
                            if (from === socket && cc != null) {
                                cc.liveness.beginClose(Liveness.CloseCause.RemoteClosed(ev.code, ev.reason), ev.atMs.takeIf { it > 0 } ?: clock())
                                if (remoteEnd == null) remoteEnd = "closed ${ev.code} ${ev.reason}".trim()
                            }
                            return Outcome.Dropped("closed ${ev.code} ${ev.reason}".trim(), true, bye || ev.code == DATA_REPLACED_CLOSE,
                                socketBase(cred), closedCode = ev.code, closeCause = cc?.liveness?.closeCause,
                                deadPathReroute = cc?.retryAfterDisconnect == true)
                        }
                        if (joinMode) {
                            val r = racers[from]
                            val slot = slotOf(r)
                            if (ev.code == NoiseXX.PIN_MISMATCH) {
                                racers.remove(from); publish()
                                slot?.let { failJoinSlot(it, "noise pin mismatch", countRoute = true) }
                                progressJoin()?.let { return it }
                                lastFail = Outcome.Dropped("noise pin mismatch", false, bye, socketBase(r?.cred ?: cred), closedCode = ev.code)
                                continue
                            }
                            val out: Outcome = if (ev.code == 4001 || ev.code == 4401 || ev.code == 1008)
                                Outcome.AuthRejected(ev.reason.ifBlank { "unauthorized" })
                            else Outcome.Dropped("closed ${ev.code} ${ev.reason}".trim(), false, bye || ev.code == DATA_REPLACED_CLOSE,
                                socketBase(r?.cred ?: cred), closedCode = ev.code)
                            if (out !is Outcome.Dropped) return out
                            r?.let { racers.remove(from); publish() }
                            slot?.let { failJoinSlot(it, out.reason) }
                            progressJoin()?.let { return it }
                            lastFail = out
                            continue
                        }
                        val out: Outcome = if (!helloOk && (ev.code == 4001 || ev.code == 4401 || ev.code == 1008 || ev.code == NoiseXX.PIN_MISMATCH))
                            Outcome.AuthRejected(ev.reason.ifBlank { "unauthorized" }, coreChanged = ev.code == NoiseXX.PIN_MISMATCH)
                        else Outcome.Dropped("closed ${ev.code} ${ev.reason}".trim(), false, bye || ev.code == DATA_REPLACED_CLOSE, racers[from]?.cred?.base ?: socketBase(cred),
                            closedCode = ev.code)
                        if (out !is Outcome.Dropped) return out
                        val next = preHelloFailed(from, out)
                        if (next != null) return wrongSeen ?: next
                        lastFail = out
                    }
                    is Failed -> {
                        if (helloOk) {
                            val cc = committed.get()
                            if (from === socket && cc != null) {
                                if (ev.reason == "noise pin mismatch" || ev.httpCode == null && ev.reason.contains("decrypt")) {
                                    // decrypt / protocol failure 仍作为网络/协议错误保留来源
                                }
                                cc.liveness.beginClose(Liveness.CloseCause.NetworkFailure(ev.reason, ev.httpCode), ev.atMs.takeIf { it > 0 } ?: clock())
                                if (remoteEnd == null) remoteEnd = ev.reason
                            }
                            return Outcome.Dropped(ev.reason, true, bye, socketBase(cred), httpCode = ev.httpCode, closeCause = cc?.liveness?.closeCause,
                                deadPathReroute = cc?.retryAfterDisconnect == true)
                        }
                        val out: Outcome = when (ApiError.classify(ev.httpCode)) {
                            ApiFailure.AuthN -> Outcome.AuthRejected("HTTP ${ev.httpCode}")
                            ApiFailure.AuthZ -> Outcome.Denied(ev.httpCode, ev.reason)
                            ApiFailure.Other -> Outcome.Dropped(ev.reason, false, bye, racers[from]?.cred?.base ?: socketBase(cred), httpCode = ev.httpCode)
                        }
                        if (joinMode) {
                            if (out !is Outcome.Dropped) return out
                            val r = racers[from]
                            val slot = slotOf(r)
                            r?.let { racers.remove(from); publish() }
                            slot?.let { failJoinSlot(it, out.reason) }
                            progressJoin()?.let { return it }
                            lastFail = out
                            continue
                        }
                        if (out !is Outcome.Dropped) return out
                        val next = preHelloFailed(from, out)
                        if (next != null) return wrongSeen ?: next
                        lastFail = out
                    }
                }
            }
            return wrongSeen ?: lastFail ?: Outcome.Dropped("channel closed", helloOk, bye, socketBase(cred))
        } finally {
            val cc = committed.get()
            if (helloOk && cc != null) {
                if (cc.liveness.decision == null) {
                    val cause: Liveness.CloseCause = when {
                        remoteEnd == null -> Liveness.CloseCause.Local("连接结束", "ended")
                        remoteEnd.startsWith("closed") -> Liveness.CloseCause.RemoteClosed(parseCloseCode(remoteEnd), remoteEnd)
                        else -> Liveness.CloseCause.NetworkFailure(remoteEnd)
                    }
                    cc.liveness.beginClose(cause, clock())
                }
                cc.liveness.markClosed()
                logDrop(cc) // 先记再清：下面 Tunnel.clearIfCurrent 会把在途的流全部失败掉
                if (_restarting.value != null) _restarting.value = Restart.Now
            }
            if (cc != null) {
                cc.failPending()
                cc.tunnel?.let { Tunnel.clearIfCurrent(it) }
                unpublishConnectionIfOwned(cc)
            }
            synchronized(policyLock) { if (connectGen.get() == gen) attemptRacers = emptyList() }
            racers.keys.forEach { it.cancel() }
            socket?.cancel()
            joinPhaseJob.cancel()
            connJob.cancel()
        }
    }

    private fun parseCloseCode(remoteEnd: String): Int = Regex("\\b(\\d{3,4})\\b").find(remoteEnd)?.groupValues?.get(1)?.toIntOrNull() ?: -1

    private fun socketBase(c: Credentials): String? = c.base

    /** 403 就地提示：一次风暴只叫一次（[AUTHZ_QUIET_MS]），别让重连退避把同一条提示刷成一片 */
    private fun authZNotice(code: String?) {
        val now = clock()
        val last = authZAt.get()
        if (now - last < AUTHZ_QUIET_MS || !authZAt.compareAndSet(last, now)) return
        runCatching { onAuthZ?.invoke(code) }
            .onFailure { android.util.Log.w("pam", "403 提示没送到界面：${it.message}") }
    }

    /** 统一判死 / 关闭决策只在这里落一次：首个 CloseDecision 已由状态机在原子边界里确定。 */
    private fun applyCloseDecision(conn: Connection, attempt: Liveness.CloseAttempt, cancelSocket: Boolean) {
        if (!attempt.first) return
        val d = attempt.decision
        if (d.cause is Liveness.CloseCause.ProbeTimeout) {
            val now = clock()
            val fresh = !d.firstResponseSeen
            var reroute = false
            if (fresh) {
                while (true) {
                    val strikes = deadPathStrikes.get()
                    if (strikes >= MAX_DEAD_PATH_REROUTES || now - lastDeadPathAt < deadPathCooldownMs) break
                    if (deadPathStrikes.compareAndSet(strikes, strikes + 1)) {
                        lastDeadPathAt = now
                        reroute = true
                        break
                    }
                }
            }
            conn.retryAfterDisconnect = reroute
            if (reroute) {
                requestReconnect(Reason.DEAD_PATH)
                backoff.reset()
                restartDownClock()
                wake.trySend(Unit)
            }
            conn.normalizedBase?.let { stats.fail(it) } // 一次健康故障只记一次线路失败
            runCatching { onDegraded?.invoke() }
            AppLog.w("pam", if (reroute) "探测定论死路，允许安全请求补发并换路：${conn.normalizedBase ?: "-"}（${d.cause.detail}）"
                else "探测定论关闭连接：${conn.normalizedBase ?: "-"}（已获业务响应=${d.firstResponseSeen}，${d.cause.detail}）")
        }
        if (cancelSocket) runCatching { conn.socket.cancel() }
    }

    private fun closeConnection(conn: Connection, cause: Liveness.CloseCause, cancelSocket: Boolean = true) {
        val attempt = conn.liveness.beginClose(cause, clock())
        if (attempt.first) applyCloseDecision(conn, attempt, cancelSocket)
        else if (cancelSocket && conn.liveness.state == Liveness.State.Closed) runCatching { conn.socket.cancel() }
    }

    /** 一条连接结束：用连接自己的首个关闭原因和探测快照留分层日志（旧连接不再覆盖新连接）。 */
    private fun logDrop(conn: Connection) {
        if (!conn.dropLogged.compareAndSet(false, true)) return
        val d = conn.liveness.decision
        val cause = d?.cause
        val (who, detail) = when (cause) {
            is Liveness.CloseCause.RemoteClosed -> DropReport.Who.Remote to cause.detail
            is Liveness.CloseCause.NetworkFailure -> DropReport.Who.Network to cause.detail
            is Liveness.CloseCause.Local, is Liveness.CloseCause.ProbeTimeout,
            is Liveness.CloseCause.PingSendFailed, is Liveness.CloseCause.ProtocolError -> DropReport.Who.Local to cause.detail
            null -> DropReport.Who.Unknown to ""
        }
        val now = clock()
        val n = conn.socket as? NoiseWebSocket
        val tunnel = conn.tunnel
        val lastRxAt = d?.lastRxAtMs ?: conn.helloReceivedAtMs
        val upFrom = conn.connectedAtMs.takeIf { it > 0 } ?: conn.helloReceivedAtMs
        val lastRespQuiet = conn.lastResponseAtMs.takeIf { it > 0 }?.let { now - it } ?: -1L
        val probe = d?.probe
        AppLog.w("Conn", DropReport.line(DropReport.Facts(
            who, detail, now - upFrom, if (lastRxAt > 0) now - lastRxAt else -1L,
            n?.controlBacklog() ?: conn.socket.queueSize(), 0, tunnel?.streamCount() ?: 0,
            tunnel?.uploading(wall()) ?: false, conn.base?.let(RouteDiag::label),
            source = cause?.source ?: "", closeCode = cause?.code, generation = conn.generation,
            firstResponseSeen = d?.firstResponseSeen, lastResponseQuietMs = lastRespQuiet,
            probeId = probe?.probeId, probeReasons = probe?.reasons?.joinToString(",") ?: "",
        )))
    }

    /** hello 之前的「令牌 / 设备身份不认」类错误码：能靠「刷新令牌 → 重新登录」恢复。
     *  node_taken 列在这里是为了和 Core 的错误码表对齐、别再落进通用的 Closed(4401)（它是设备身份被占用，
     *  走 [Outcome.Rejected] 那个更早的分支，不放宽 I1 的判定）。 */
    private fun isAuthCode(code: String) = code in setOf("unauthorized", "auth_failed", "invalid_token", "token_expired", "forbidden", "node_taken")

    /** 终态白名单（proto/CONTRACT.md「登录」「扫码加入」那 5 个，全端同一份）：Core 已经给这次加入定了性，
     *  重试同一个 node_id / 同一张一次性令牌结果不变，不进退避重试。白名单之外的码（too_many、bad_request、将来新加的码、
     *  代理层塞进来的码）只说明这条入口这次不可用，走可重试路径（见 Frame.Error 那条兜底分支）。 */
    private val TERMINAL_CODES = setOf("unauthorized", "node_taken", "device_removed", "client_too_old", "wrong_core")
    private fun isTerminalCode(code: String) = code in TERMINAL_CODES

    /** 唯一探测执行者：所有原因只由状态机合并，这里负责按预算发一次带 probe_id 的 ping 并提交一次关闭。 */
    private suspend fun pinger(conn: Connection) {
        val tick = conn.liveness.config.tickMs
        val socket = conn.socket
        while (current === conn && !conn.liveness.isClosingOrClosed) {
            delay(tick)
            val now = clock()
            if (current !== conn) return
            conn.activeTurns.entries.removeIf { now - it.value > 600_000 } // 丢了 turn_done 的兜底
            if (conn.activeTurns.isEmpty() && pendingReason.get() == Reason.NET_CHANGED) {
                closeConnection(conn, Liveness.CloseCause.Local("切网后推迟的换路", "network_change"), cancelSocket = true)
                return
            }
            val long = durableRunning.get() > 0
            when (val plan = conn.liveness.evaluate(now, conn.activeTurns.isNotEmpty(), long)) {
                is Liveness.TickPlan.Close -> {
                    applyCloseDecision(conn, Liveness.CloseAttempt(true, plan.decision), cancelSocket = true)
                    return
                }
                is Liveness.TickPlan.SendProbe -> {
                    val queued = (socket as? NoiseWebSocket)?.controlBacklog() ?: socket.queueSize()
                    val uploading = conn.tunnel?.uploading(wall()) ?: false
                    when (val started = conn.liveness.startProbe(now, plan.reasons, queued, uploading, long) { id ->
                        socket.send(FrameCodec.ping(id))
                    }) {
                        is Liveness.ProbeStart.Failed -> {
                            applyCloseDecision(conn, Liveness.CloseAttempt(true, started.decision), cancelSocket = true)
                            return
                        }
                        is Liveness.ProbeStart.Already -> Unit
                        is Liveness.ProbeStart.Started -> android.util.Log.d("pam",
                            "探测 #${started.probe.probeId} 发出：原因=${started.probe.reasons.joinToString(",")} 预算=${started.probe.waitMs} ms 基线=${started.probe.baseWaitMs} ms")
                    }
                }
                Liveness.TickPlan.None -> Unit
            }
        }
    }

    @Synchronized
    private fun markInvoke(id: String): Boolean {
        // 重连后 Core 可能重投同一 invoke：去重（照搬 NodeCommandService “Dropping redelivered command”）
        if (!seenInvokes.add(id)) return false
        while (seenInvokes.size > 200) seenInvokes.remove(seenInvokes.first())
        return true
    }

    private suspend fun handleInvoke(f: Frame.Invoke) {
        if (f.command !in durableCommands) return runInvoke(f, durable = false)
        durableRunning.incrementAndGet()
        try { runInvoke(f, durable = true) } finally { durableRunning.decrementAndGet() }
    }

    private suspend fun runInvoke(f: Frame.Invoke, durable: Boolean) {
        val h = invokeHandler
        val params = try {
            if (h == null) throw RpcException("not_supported", "本端未启用节点命令")
            val r = withTimeout(f.timeoutMs?.takeIf { it > 0 } ?: 10_000) { h(f) }
            FrameCodec.invokeResultParams(f.id, true, r, null)
        } catch (e: RpcException) {
            FrameCodec.invokeResultParams(f.id, false, null, RpcError(e.code, e.raw.ifEmpty { e.message ?: "" }))  // 节点命令错误回给 Core 的是原文（给 agent 看）
        } catch (e: kotlinx.coroutines.TimeoutCancellationException) {
            FrameCodec.invokeResultParams(f.id, false, null, RpcError("timeout", tr(R.string.exec_timeout)))
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            FrameCodec.invokeResultParams(f.id, false, null, RpcError("internal", e.message ?: e.javaClass.simpleName))
        }
        if (!durable) {
            runCatching { request("client.invoke.result", params, waitConnectedMs = 5_000) }
            return
        }
        // 结果回传时连接正好断了：等重连后再交（Core 那边这次 invoke 还在等）
        runCatching { Reconnect.retrying { request("client.invoke.result", params, timeoutMs = 60_000, waitConnectedMs = 15_000) } }
    }

    private val _status = MutableStateFlow<Map<String, AgentStatus>>(emptyMap())
    /** 会话工作状态（A:chat-status S02）：hello_ok.status 快照 + agent.status 增量；key = session_id（主聊天 "main"）。 */
    val status: StateFlow<Map<String, AgentStatus>> = _status
    /** 超时兜底（ChatViewModel.verifyWithCore）向 Core 核对过的会话状态：错过 agent.status 帧时把本地快照改成 Core 说的，别的页的顶栏也跟着收口 */
    fun noteStatus(a: AgentStatus) { _status.value = _status.value + (a.sessionId to a) }
    /** Core 发 agent.status（hello_ok 带 status）；旧 Core 退回按 delta 推断。 */
    @Volatile var hasStatus = false

    private val _diskLevel = MutableStateFlow("ok")
    /** 磁盘低水位档（hello_ok.disk / storage.level，docs/design/storage.md）：ok 时不出提示条（ui/DiskBanner）。 */
    val diskLevel: StateFlow<String> = _diskLevel

    private val _depsOk = MutableStateFlow(true)
    /** 本机核这一版依赖装上没有（hello_ok.deps / deps.status，docs/design/deps-mirror.md）：false 时顶部一句提示（ui/DiskBanner 的 DepsBanner）。 */
    val depsOk: StateFlow<Boolean> = _depsOk

    private val _asrModels = MutableStateFlow<List<dev.yoli.pam.voice.AsrModel.Manifest>?>(null)
    /** hello_ok.voice.asr_models：识别模型清单（每个文件带 urls，voice/AsrModel）；null = 这个进程还没收到过，空表 = voice_input 关着 */
    val asrModels: StateFlow<List<dev.yoli.pam.voice.AsrModel.Manifest>?> = _asrModels

    private val _voiceServer = MutableStateFlow(dev.yoli.pam.voice.AsrRoute.Server.OFFLINE)
    /** 连着的 Core 能不能做服务器识别（hello_ok.voice.server，之后随 voice.model 事件更新模型状态）：断线时也留着上次的说法，用的地方再看 [state] 是否连着 */
    val voiceServer: StateFlow<dev.yoli.pam.voice.AsrRoute.Server> = _voiceServer
    /** hello_ok.voice.client：自动切换识别方式的阈值；还没连上过时是默认值 */
    @Volatile var voicePolicy = dev.yoli.pam.voice.AsrRoute.Policy()
    private val _voice = MutableSharedFlow<Frame.Voice>(extraBufferCapacity = 256)
    /** Core 推的 voice.* 帧（服务器识别的 partial / endpoint / error） */
    val voice: SharedFlow<Frame.Voice> = _voice

    /** 发一条二进制帧（语音上行 PCM：0x56 | stream_no | PCM）；没连着或发不出去返回 false */
    fun sendBinary(b: ByteArray): Boolean = ws?.send(okio.ByteString.Companion.of(*b)) ?: false

    val streamEpoch: String? get() = seqStore.epoch

    /** hello_ok.naming_asked：这台 Core 问过称呼没有；没连上过 / 旧 Core 为 null（ui/NamingSettings 的静默标记用） */
    @Volatile var namingAsked: Boolean? = null
    /** hello_ok.credential_masking：聊天里的密码 / 验证码会不会被隐去；旧 Core / 没连上过为 null（按会隐去） */
    @Volatile var credentialMasking: Boolean? = null
    /** soul.typing 节流间隔（hello_ok.soul.typing_ping_ms）。 */
    @Volatile var typingPingMs: Long = 3000

    /** 发一个 req 并等 res。未连接时最多等 waitConnectedMs 让连接建立。
     *  业务期限从本次 request 起算（含等待连接、读重试、安全补发，不再每次补发重新获得整份预算）。
     *  统一判死确认死路时，安全的（读 / 幂等写，[resendSafe]）在新连接上补发一次；其余抛 disconnected 由调用方对账。 */
    suspend fun request(method: String, params: JsonObject = JsonObject(emptyMap()), timeoutMs: Long = 30_000, waitConnectedMs: Long = 15_000,
                        retryOnDisconnect: Boolean = true, expectedGeneration: Long? = null): JsonObject {
        val deadline = clock() + timeoutMs.coerceAtLeast(0)
        fun remaining(): Long = deadline - clock()
        try {
            val left = remaining()
            return requestOnce(method, params, left.coerceAtLeast(1), if (waitConnectedMs <= 0) 0 else minOf(waitConnectedMs, left.coerceAtLeast(0)), deadline, expectedGeneration)
        } catch (e: RpcException) {
            if (e.remote && e.code in RETRY_LATER_CODES && isReadMethod(method)) { // Core 说「稍后再试」：读类等一会儿重试一次，写类不动
                val left = remaining()
                if (left <= 0) throw e
                delay(minOf(RETRY_LATER_BACKOFF_MS, left))
                return requestOnce(method, params, remaining().coerceAtLeast(1), if (waitConnectedMs <= 0) 0 else minOf(waitConnectedMs, remaining().coerceAtLeast(0)), deadline, expectedGeneration)
            }
            if (!retryOnDisconnect || e.code != "disconnected" || waitConnectedMs <= 0 || !e.retryAfterDisconnect || !resendSafe(method)) throw e
        }
        // 断开的一拍里 state 还停在 Connected：等它离开 Connected 再排队等新连接，免得一上来就判 offline
        withTimeoutOrNull(minOf(RESEND_SETTLE_MS, remaining().coerceAtLeast(0))) { state.first { it !is ConnState.Connected } }
        val left = remaining()
        if (left <= 0) throw RpcException("timeout", method)
        return requestOnce(method, params, left, minOf(waitConnectedMs, left), deadline, expectedGeneration)
    }

    private suspend fun requestOnce(method: String, params: JsonObject, timeoutMs: Long, waitConnectedMs: Long, deadline: Long,
                                    expectedGeneration: Long? = null): JsonObject {
        val conn = socketOrWait(waitConnectedMs)
        // 页面拥有的读取：只允许在发起时的正式连接代次上发送（取得发送对象后再核对，首次发送与稍后重试都检查）。
        if (expectedGeneration != null && conn.generation != expectedGeneration) throw RpcException("disconnected", method)
        val id = "a" + reqSeq.incrementAndGet()
        val d = CompletableDeferred<JsonObject>()
        val p = Pending(id, method, d)
        conn.pending[id] = p
        val turn = method == "chat.stream" || method == "chat.option.select"
        if (turn) conn.activeTurns["req:$id"] = clock()
        var sentReq = false
        try {
            // safety S-TM-11：设备时区随消息带上，Core 只在和他的时区不同时给模型补一个设备时间
            val tz = if ((turn || method == "chat.list.select") && "client_tz" !in params) runCatching { java.util.TimeZone.getDefault().id }.getOrNull()?.takeIf { it.isNotBlank() } else null
            val payload = if (tz != null) JsonObject(params + ("client_tz" to kotlinx.serialization.json.JsonPrimitive(tz))) else params
            if (!conn.socket.send(FrameCodec.req(id, method, payload))) {
                // 发不出去 = 这条连接已在关：登记一个确定的本地原因并取消；清理统一走 finally，不残留 pending / activeTurn。
                closeConnection(conn, Liveness.CloseCause.Local("发送 $method 失败", "send_failure"), cancelSocket = true)
                throw RpcException("disconnected", method, retryAfterDisconnect = conn.retryAfterDisconnect)
            }
            sentReq = true
            conn.liveness.noteRequestSent(clock())
            val left = (deadline - clock()).coerceAtLeast(1)
            val result = withTimeout(left) { d.await() }
            if (turn && result["message_id"] !is kotlinx.serialization.json.JsonNull) {
                result.str("session_id")?.let { conn.activeTurns[it] = clock() }
            }
            return result
        } catch (e: kotlinx.coroutines.TimeoutCancellationException) {
            // 已实际发送且仍未被回复的请求保留有限迟到记录；业务超时只结束这个请求（不直接记线路失败 / 不判死）。
            if (sentReq && conn.pending[id] === p) conn.rememberLateResponse(id, clock())
            val now = clock()
            if (conn === current && conn.liveness.quietFor(now) >= LINK_QUIET_MS) {
                conn.liveness.requestProbe(Liveness.ProbeReason.RpcTimeout)
            }
            throw RpcException("timeout", method)
        } catch (e: CancellationException) {
            if (sentReq && conn.pending[id] === p) conn.rememberLateResponse(id, clock())
            throw e
        } finally {
            conn.pending.remove(id, p)
            if (turn) conn.activeTurns.remove("req:$id")
        }
    }

    /** 只清理属于 [conn] 的正式连接发布信息；旧 finally 不能清掉新连接。 */
    private fun unpublishConnectionIfOwned(conn: Connection): Boolean = synchronized(policyLock) {
        if (readyConnection.value !== conn) return@synchronized false
        readyConnection.value = null
        connectedBase = null
        lastHelloRaw = null
        BulkConn.bind(null)
        true
    }

    /** 取一条**此刻真能发**的连接：只订阅唯一的可发送连接状态 [readyConnection]，不依赖另一个 state / generation 的更新次序。
     *  waitConnectedMs<=0 保持立即可用 / 立即 offline；返回前再次核对对象与关闭状态，若刚好被替换则按剩余绝对期限继续等待。 */
    private suspend fun socketOrWait(waitConnectedMs: Long): Connection {
        if (loop?.isActive != true) start()
        if (waitConnectedMs <= 0L) return readyConnection.value?.takeIf { it.isSendable() } ?: throw RpcException("offline")
        readyConnection.value?.takeIf { it.isSendable() }?.let { return it }
        val deadline = clock() + waitConnectedMs
        while (true) {
            val left = deadline - clock()
            if (left <= 0L) throw RpcException("offline")
            val conn = withTimeoutOrNull(left) {
                readyConnection.first { it?.isSendable() == true }
            } ?: throw RpcException("offline")
            if (conn.isSendable() && readyConnection.value === conn) return conn
        }
    }

    companion object {
        /** 连上时耗时超过这个才在日志里留一行分层耗时（平时不刷） */
        const val SLOW_CONNECT_LOG_MS = 3_000L
        const val LINK_QUIET_MS = 5_000L
        /** 首批请求（新连接尚无业务响应）发出后持续无有效活动多久，向唯一状态机提交 FirstRequest 原因（之后统一按本轮探测预算等）。 */
        const val FIRST_REPLY_MS = 6_000L
        /** 首批请求独立触发时的基础探测下限。 */
        const val FIRST_PROBE_MS = 3_000L
        /** 扫码候选通过 msg2 后到获准发 msg3 的保留上限（Core msg1→msg3 10 s）。 */
        const val JOIN_PREPARED_TTL_MS = 9_000L
        /** 同一条连接换路的最小间隔 / 连续换路次数上限（任何回包清零）：防止所有入口都慢时来回抖 */
        const val DEAD_PATH_COOLDOWN_MS = 20_000L
        const val MAX_DEAD_PATH_REROUTES = 2
        /** 换路断开后，等 state 离开 Connected 的最长时间，再补发安全的请求 */
        const val RESEND_SETTLE_MS = 3_000L
        /** 已发送后超时 / 取消的请求迟到响应记录：每条连接最多保留 128 项、单调时间 60 秒。 */
        private const val MAX_LATE_RESPONSES = 128
        private const val LATE_RESPONSE_TTL_MS = 60_000L
        /** Core 回的三个「可以稍后重试」的错误码（proto/CONTRACT.md 通用错误，M58）；端上映射到现有的 err_timeout，不新写文案 */
        val RETRY_LATER_CODES = setOf("timeout", "too_large", "overloaded")
        const val RETRY_LATER_BACKOFF_MS = 800L
        private val READ_ONLY_METHODS = setOf("chat.history", "chat.unread_count", "core.status", "background.status")
        /** hello_ok 交给页面时要剔除的协议信封与原生凭据控制面；其余公开字段全部透传，不维护字段白名单。 */
        private val HELLO_PRIVATE_KEYS = setOf("type", "auth", "refresh_token", "device_secret", "access_token")
        /** 纯读请求：自动重试一次；写类绝不自动重试（第一次可能已经做了一半） */
        fun isReadMethod(method: String): Boolean = method.endsWith(".list") || method.endsWith(".get") || method in READ_ONLY_METHODS

        /** 换路断开后可以在新连接上补发一次的请求：只读（*.list / *.get / chat.history / core.status）和幂等写
         *  （node.register 是 upsert，Core 同一连接重报只挪位置；chat.mark_seen 已读指针只前进不后退）。
         *  其余写类（chat.stream、各种创建 / 删除 / 审批…）绝不自动重发：第一次可能已经到了 Core，重发会做两遍，交给调用方按结果对账 */
        fun resendSafe(method: String): Boolean =
            method.endsWith(".list") || method.endsWith(".get") || method in RESEND_SAFE_METHODS
        private val RESEND_SAFE_METHODS = setOf("chat.history", "chat.unread_count", "core.status", "background.status", "node.register", "chat.mark_seen")
        /** Core 恢复 / 重置了数据后断开各端用的关闭码：不是入口坏了，重连时按 epoch 全量重拉 */
        const val DATA_REPLACED_CLOSE = 4409
        /** Core 的 hello 回 wrong_core 后关连接用的 close code（gateway.session）：设备加入的不是这台 Familiar */
        const val WRONG_CORE_CLOSE = 4412
        /** 一次 403（AuthZ）风暴只提示一次：断网回来 / 一批请求同时被拒时，用户不该看到一叠一样的提示（同 web AUTHN_QUIET_MS） */
        const val AUTHZ_QUIET_MS = 1_000L
        /** 只允许局域网（Core trust.admit）：错误帧 code 与关闭码 */
        const val LAN_ONLY = "lan_only"
        const val LAN_ONLY_CLOSE = 4403
        /** 有对端回应但这台电脑上的 Familiar 不在：[offlineOf] 判「离线」用的 HTTP 状态与关闭码。
         *  503 = 中继说 Core 没连上 / 入口后面的 Core 没起来；1012 = Core 自己关了服务（重启、停服） */
        private val ASLEEP_HTTP = setOf(502, 503, 504)
        private const val ASLEEP_CLOSE = 1012
    }

}

enum class Restart { Soon, Now }

/** core.restarting 的 phase → [CoreClient.restarting]：draining / ready 准备中，stopping 正在关停，cancelled 撤销 */
fun restartPhase(phase: String?): Restart? = when (phase) {
    "cancelled" -> null
    "stopping" -> Restart.Now
    else -> Restart.Soon
}

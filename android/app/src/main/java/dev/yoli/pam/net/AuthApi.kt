// HTTP 登录 / 刷新：POST /v1/auth/login（Core [auth] auto_login，本机 / 局域网免登录）、/v1/auth/refresh（CONTRACT 登录节）。
// 旧的静态凭据登录（passphraseLogin）、新设备 6 位确认（login_request / login_poll）随统一登录整体删除，这里不再有对应方法。
// 契约 2（Noise WS 刷新令牌）：login / refresh / hello_ok.auth 给的 refresh_token 与 device_secret 都记进 [AuthApi.ticket]，
// 仅走中继（或 HTTP /v1/auth/refresh 这条路走不通）时由 CoreClient 拿它在 Noise 首帧 hello 里换新令牌。
// device_secret 是长期凭据，换到就落 [dev.yoli.pam.data.SecureStore]（[attachDeviceSecret]），冷启动后仍能撑住中继兜底这条路（D12）。
package dev.yoli.pam.net

import dev.yoli.pam.data.Session
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.util.concurrent.TimeUnit

class AuthException(val status: Int, message: String) : Exception(message)

/** 匿名 health 探测的结构化结果：扫码候选只把「仅超时」交给真实 WS/Noise 再验证；明确失败不盲连。 */
sealed interface HealthProbeResult {
    data class Ok(val latencyMs: Long) : HealthProbeResult
    data class SoftTimeout(val reason: String = RouteDiag.TIMEOUT) : HealthProbeResult
    data class Failed(val reason: String) : HealthProbeResult
}

/**
 * 登录 / 刷新被 403 拒（AuthZ：fence_denied / role_insufficient / policy_locked / cloud_review_disabled …）：
 * 认得出这台设备，只是这台设备这件事不归它做。与 [AuthException]（401 / 网络）分开，是因为处置相反——
 * 401 清会话、回配对页；403 只提示一句，绝不清凭据、绝不跳配对页（[dev.yoli.pam.net.ApiError]）。
 * device_removed 仍走 [DeviceRemovedException]（既有语义：设备页被移除，等用户点重新连接）。
 */
class AuthZException(val status: Int, val code: String?, shown: String? = null) :
    Exception(shown ?: dev.yoli.pam.ui.authzText(code))

/** 连到的 Core 不是这台设备加入的那台（login / refresh 回 409 wrong_core，或响应的 host_id 对不上）：不签令牌、不换绑定，由 [CoreClient] 停在 [ConnState.WrongCore] 问用户 */
class WrongCoreException(val hostId: String = "") : Exception("wrong_core")

/** 原生传输桥登录/设备凭据结果：完整凭据只留在原生 pendingAuth，确认 session.save 后才落盘与换票。 */
data class BridgeAuth(val session: Session, val refreshToken: String, val deviceSecret: String)

class AuthApi(private val http: OkHttpClient) {
    /** 设备绑定的 host_id（SecureStore.boundHost，Graph 接上）：登录 / 刷新 / 申请都带上；空 = 还没绑定，不带 */
    @Volatile var bound: () -> String = { "" }
    private fun JsonObject.withBound(): JsonObject = bound().ifBlank { null }?.let { JsonObject(this + ("bound" to kotlinx.serialization.json.JsonPrimitive(it))) } ?: this
    private fun wrongCore(code: Int, obj: JsonObject?): WrongCoreException? {
        val e = obj?.get("error") as? JsonObject
        return if (code == 409 && e != null && e.str("code") == "wrong_core") WrongCoreException(e.str("host_id").orEmpty()) else null
    }
    /** 老 Core 不核对 bound：自己对响应里的 host_id，对不上就当被拒（令牌不入库） */
    private fun checked(s: Session, expected: String?, enforce: Boolean): Session {
        if (enforce && dev.yoli.pam.proto.Proto.wrongCore(expected, s.hostId)) throw WrongCoreException(s.hostId)
        return s
    }

    /** device_family 固定 phone（设备页只分手机 / 电脑，settings-devices §8.2）；rejoin：被移除后用户点了重新连接 */
    suspend fun login(coreUrl: String, nodeId: String, displayName: String, rejoin: Boolean = false): Session =
        post(coreUrl, "/v1/auth/login", jsonOf(
            "node_id" to nodeId, "platform" to "android", "display_name" to displayName, "device_family" to "phone",
            "rejoin" to (if (rejoin) true else null),
        ).withBound())

    /**
     * POST /v1/auth/refresh。刷新令牌用一次就轮换（Core 侧），所以一进来就把它记进 [ticket]：
     * 这一次 HTTP 刷新要是走不通（仅走中继、或者中继 / 网关没有这个接口），CoreClient 还要拿同一张票走 Noise 首帧 hello（契约 2）。
     * 结果同时记进 [lastRefreshUnreachable]：走不通 ≠ 令牌不认，前者才该换 Noise 那条路，后者仍按「重新登录」处理。
     */
    suspend fun refresh(coreUrl: String, refreshToken: String, nodeId: String): Session {
        noteTicket(refreshToken, null)
        lastRefreshUnreachable = false
        return try {
            post(coreUrl, "/v1/auth/refresh", jsonOf("refresh_token" to refreshToken, "node_id" to nodeId).withBound())
        } catch (e: java.io.IOException) {
            lastRefreshUnreachable = true
            throw e
        } catch (e: AuthException) {
            // 401 / 403 是「票不认 / 这件事不归你做」，照旧交给上层重新登录或就地提示；其余（404 中继不转 HTTP、5xx 对面坏了）算这条路走不通
            lastRefreshUnreachable = e.status != 401 && e.status != 403
            throw e
        }
    }

    /** 原生传输桥（Android WebView 壳）的登录：device_family / bound 可由页面指定；platform 恒为 android。
     *  候选登录（页面没给 bound）绝不回落到当前绑定、不校验当前绑定、也不提前记票：成功与否交由 GraphTransportHost pendingAuth。 */
    suspend fun loginBridge(coreUrl: String, nodeId: String, displayName: String, deviceFamily: String?, bound: String?): BridgeAuth {
        val b = bound?.takeIf { it.isNotBlank() }
        val body = jsonOf(
            "node_id" to nodeId, "platform" to "android", "display_name" to displayName,
            "device_family" to (deviceFamily?.takeIf { it in setOf("phone", "computer") } ?: "phone") as String,
        ).withBound(b)
        val (s, obj) = postRaw(coreUrl, "/v1/auth/login", body, expectedBound = b, enforceBound = b != null, noteTicket = false)
        return BridgeAuth(s, obj.str("refresh_token").orEmpty(), obj.str("device_secret").orEmpty())
    }

    /** 原生传输桥的设备凭据换令牌：POST /v1/auth/device。 */
    suspend fun deviceBridge(coreUrl: String, secret: String, nodeId: String, displayName: String, bound: String?): BridgeAuth {
        val b = bound?.takeIf { it.isNotBlank() }
        val body = jsonOf(
            "secret" to secret, "node_id" to nodeId, "platform" to "android",
            "display_name" to displayName, "device_family" to "phone",
        ).withBound(b)
        val (s, obj) = postRaw(coreUrl, "/v1/auth/device", body, expectedBound = b, enforceBound = b != null, noteTicket = false)
        return BridgeAuth(s, obj.str("refresh_token").orEmpty(), obj.str("device_secret").orEmpty())
    }

    /** 只接受显式给的 bound；null/空表示候选登录，不回落当前绑定。 */
    private fun JsonObject.withBound(explicit: String?): JsonObject {
        val b = explicit?.takeIf { it.isNotBlank() }
        return b?.let { JsonObject(this + ("bound" to kotlinx.serialization.json.JsonPrimitive(it))) } ?: this
    }

    /** 登录 / 刷新的请求体里带着刷新令牌、回应里带访问令牌：公网明文地址一律不试（[LanOnly]） */
    private inline fun <T> viaAuthBases(coreUrl: String, call: (String) -> T): T =
        tryBases(authBases(coreUrl).filter(LanOnly::allowed).ifEmpty { throw java.io.IOException("plain http:// to a public address refused") }, call)

    private suspend fun post(coreUrl: String, path: String, body: JsonObject): Session =
        postRaw(coreUrl, path, body, expectedBound = bound(), enforceBound = true, noteTicket = true).first

    private suspend fun postRaw(
        coreUrl: String,
        path: String,
        body: JsonObject,
        expectedBound: String?,
        enforceBound: Boolean,
        noteTicket: Boolean,
    ): Pair<Session, JsonObject> = withContext(Dispatchers.IO) { viaAuthBases(coreUrl) { base ->
        val req = Request.Builder()
            .url(base + path)
            .post(body.toString().toRequestBody("application/json".toMediaType()))
            .build()
        http.newCall(req).await { resp ->
            val text = resp.body?.string().orEmpty()
            val obj = runCatching { FrameCodec.json.parseToJsonElement(text) as? JsonObject }.getOrNull()
            val code = ApiError.codeOf(obj)
            // 设备被移除：既有语义，先于分类器判（它既不是令牌过期也不是权限不够）
            if (code == ApiError.DEVICE_REMOVED) throw DeviceRemovedException()
            wrongCore(resp.code, obj)?.let { throw it }
            // 401 / 403 只认分类器一处：401（或 token_invalid / token_expired / device_revoked）落到下面的 AuthException，
            // 由 App.autoLogin / rejoin 换成「先去拿加入链接」；403（授权类）单独抛 AuthZException，只提示、不动登录态。
            if (!resp.isSuccessful) when (ApiError.classify(resp.code, code)) {
                ApiFailure.AuthZ -> throw AuthZException(resp.code, code)
                ApiFailure.AuthN, ApiFailure.Other -> {
                    val msg = obj?.str("error") ?: obj?.str("message") ?: "HTTP ${resp.code}"
                    throw AuthException(resp.code, msg)
                }
            }
            if (obj == null) throw AuthException(resp.code, "HTTP ${resp.code}")
            val s = checked(parseSession(coreUrl, obj, noteTicket = noteTicket), expectedBound, enforceBound)
            s to obj
        }
    } }

    /** login / refresh / login_poll / hello_ok.auth（扫码加入、claim 登录、Noise 刷新）的响应 → [Session]（形状相同，CONTRACT「登录」） */
    fun parseSession(coreUrl: String, obj: JsonObject, noteTicket: Boolean = true): Session = sessionOf(coreUrl, obj, noteTicket)

    /**
     * 在候选地址里挑能连的：全部并发探 /v1/health（http 3 s、https 8 s 超时），按 [decideRoute] 选；都不通返回 null。
     * kinds：名册给的入口类型（Session.rosterKinds），没给的按 [urlKind] 兜底。
     */
    suspend fun pick(candidates: List<String>, kinds: Map<String, String> = emptyMap()): String? =
        pickWith(candidates, kinds, stats) { healthy(it) }

    /**
     * await：所在协程取消时请求随之断开，不占着 IO 线程等到超时。不通的原因记进 [probeFail]（界面诊断用）；
     * 返回值是本次探测自己的结构化结论，扫码候选的兑换资格只依据这个返回值，不再从全局 [probeFail] 反推。
     */
    suspend fun probe(coreUrl: String): HealthProbeResult {
        val base = normalize(coreUrl) // 中继自己回 /v1/health（Core 连着才 200），不换成 httpBase
        val t = RouteStats.probeTimeoutMs(base) / 1000
        val c = http.newBuilder().connectTimeout(t, TimeUnit.SECONDS).callTimeout(t, TimeUnit.SECONDS).build()
        val t0 = System.nanoTime()
        val why: String? = try {
            // 匿名探活：GET、不带任何头 / 令牌 / 请求体（[LanOnly.isAnonymousProbe] 据此放行）。
            // 公网明文入口（http://公网IP:端口，国内没有备案域名的入口）只允许跑这个和 Noise，探活被拒会把一条能用的入口说成不可达。
            c.newCall(Request.Builder().url(base + LanOnly.HEALTH_PATH).get().build()).await { r ->
                if (!r.isSuccessful) RouteDiag.http(r.code) else if (!serving(r.body?.string())) RouteDiag.STANDBY else null
            }
        } catch (e: LanOnly.Refused) {
            // 本地策略拦下了这次探活（正常不该发生：探活不带凭据）。记成 refused，**不记成不可达**——
            // 它不是网络的问题，也不能被 EntryRace 当「说不清」拿去盲连（那只会白等一次握手）
            RouteDiag.REFUSED
        } catch (e: java.io.IOException) { RouteDiag.reasonOf(e) } catch (e: IllegalArgumentException) { RouteDiag.UNREACHABLE }
        if (why == null) probeFail.remove(base) else probeFail[base] = why
        return when (why) {
            null -> HealthProbeResult.Ok((System.nanoTime() - t0) / 1_000_000)
            RouteDiag.TIMEOUT -> HealthProbeResult.SoftTimeout(why)
            else -> HealthProbeResult.Failed(why)
        }
    }

    /** 旧选路入口：只要是否成功，失败详情由 [probeFail] / [probe] 提供。 */
    private suspend fun healthy(coreUrl: String): Boolean = probe(coreUrl) is HealthProbeResult.Ok

    /** health 200 只说明进程活着：主备里的备核（standby / 回切中 draining）不接会话，挑地址时跳过（同 macOS CoreHealth.serving）。中继和旧单核不报 role，算能用 */
    private fun serving(body: String?): Boolean = runCatching {
        val o = kotlinx.serialization.json.Json.parseToJsonElement(body ?: "{}") as JsonObject
        o.str("draining") != "true" && (o.str("role") ?: "primary") in setOf("primary", "hybrid", "local")
    }.getOrDefault(true)

    companion object {
        /** 构建时由 PAM_BOOTSTRAP 注入的入口（app/build.gradle.kts），公开包和默认构建为空。只作已配对设备的回落，见 [BOOTSTRAP]。 */
        val BUILT_IN: List<String> = dev.yoli.pam.BuildConfig.BOOTSTRAP_URLS.split(',').map { it.trim() }.filter { it.isNotEmpty() }.map(::normalize)

        @Volatile private var seedTrusted = false

        /**
         * 生效的种子：只有这台设备自己连过的 Core（会话地址、名册、自选入口）就是种子那台时才用，否则为空。
         * 安装包会被转给别人（分享页、下载页），新装的设备不能凭包里的地址连进打包人的 Core，只能走首开分流和配对。
         * 代码里不认具体主机，入口是什么类型一律按 [urlKind] 判断。
         */
        val BOOTSTRAP: List<String> get() = if (seedTrusted) BUILT_IN else emptyList()

        /** 按这台设备自己连过的地址决定种子是否生效（Graph 启动、存会话、名册更新、改自选入口时调） */
        fun trustSeed(own: Collection<String?>) { seedTrusted = seedApplies(BUILT_IN, own) }

        fun seedApplies(builtIn: List<String>, own: Collection<String?>): Boolean {
            val mine = own.filterNotNull().filter { it.isNotBlank() }.map(::normalize).toSet()
            return builtIn.map(::normalize).any { it in mine }
        }
        /** 第一个种子：自动登录 / 重新连接都挑不出能通的地址时兜底；没有种子就是 null（不去猜地址） */
        val DEFAULT_CORE_URL: String? get() = BOOTSTRAP.firstOrNull()

        /** 公网先通时最多再等局域网多久（局域网正常几十 ms 就回） */
        const val LAN_WAIT_MS = 1_000L
        /** 同档已有入口探通后，最多再等可能更好的（没量过的、或历史代价更低的）多久（happy eyeballs 式的短窗口） */
        const val SETTLE_MS = 1_000L
        /** 连着时换到同档另一条入口的门槛：代价不到当前的一半、且至少省 1 s（Tailscale magicsock 同样只在明显更好时才换，免得来回跳） */
        const val SWITCH_MIN_GAIN_MS = 1_000.0
        /** 连着时换到更低一档的上限：那条量过的代价超过当前的这么多倍、且超过 [SWITCH_DOWN_MAX_COST_MS] 就不换（11-12 K20：从代价 61 的公网换到 4593 的局域网） */
        const val SWITCH_DOWN_MAX_RATIO = 3.0
        const val SWITCH_DOWN_MAX_COST_MS = 1_000.0
        /** 每条入口最近的成功率和延迟（进程内）；网络变了清空（CoreService） */
        val stats = RouteStats()
        /** 每条地址最近一次探测没通的原因（[RouteDiag] 的码）；探通就删。只给「连不上」页列线路用，不参与选路 */
        val probeFail = java.util.concurrent.ConcurrentHashMap<String, String>()
        fun probeReason(url: String): String? = probeFail[normalize(url)]

        /**
         * 契约 2 的手边票：最近一次 login / refresh / hello_ok.auth 给的 refresh_token 与 device_secret。
         * refresh_token 每用一次就轮换（Core 侧），所以每次拿到新的都立刻覆盖（[sessionOf] 与 [refresh] 两处收口）。
         * refresh_token 随 [dev.yoli.pam.data.Session] 落盘、HTTP 刷新时由 [refresh] 装回这张票；
         * device_secret 是这台设备的长期凭据（同 web lib/deviceSecret.ts、macOS Keychain.deviceSecret），换到就写进
         * [dev.yoli.pam.data.SecureStore]，冷启动后由 [attachDeviceSecret] 装回来——手机冷重启、直连 HTTP 被掐、
         * 只剩 Noise WS 的中继兜底场景靠它换令牌，不然只能把人踢回登录页（D12）。
         */
        class Ticket(val refreshToken: String, val deviceSecret: String)
        @Volatile private var ticketValue: Ticket? = null
        private val ticketLock = Any()
        fun ticket(): Ticket? = ticketValue?.takeIf { it.refreshToken.isNotBlank() || it.deviceSecret.isNotBlank() }

        /** 退出登录（契约 session.clear）：内存里的手边票（refresh_token / device_secret）也一起清掉，
         * 不只是删加密存储里的 device_secret；否则同一进程里下一次 Noise 兜底还能拿旧票换令牌。 */
        fun clearTicket() {
            synchronized(ticketLock) { ticketValue = null }
            lastRefreshUnreachable = false
        }

        /** device_secret 的落盘口（换到新凭据时写一次）：[dev.yoli.pam.data.SecureStore] 构造时接上。没接上（纯逻辑单测）就只在进程内 */
        @Volatile private var secretWrite: (String) -> Unit = { }

        /**
         * 接上 device_secret 的落盘口，并把已经存着的那张凭据装回手边票：冷启动后第一次 [ticket] 就带着它，
         * 中继兜底不用重新登记设备。saved 由调用方从加密存储里读出来（[dev.yoli.pam.data.SecureStore.deviceSecret]）。
         */
        fun attachDeviceSecret(saved: String, write: (String) -> Unit) {
            secretWrite = write
            if (saved.isBlank()) return
            synchronized(ticketLock) { ticketValue = Ticket(ticketValue?.refreshToken.orEmpty(), saved) }
        }

        /** 记一张票：只覆盖给出来的字段（刷新响应常常只回 refresh_token，device_secret 沿用上一次的） */
        fun noteTicket(refreshToken: String?, deviceSecret: String?) {
            val fresh = deviceSecret?.takeIf { it.isNotBlank() }
            synchronized(ticketLock) {
                val old = ticketValue
                val r = refreshToken?.takeIf { it.isNotBlank() } ?: old?.refreshToken.orEmpty()
                val d = fresh ?: old?.deviceSecret.orEmpty()
                if (r.isNotBlank() || d.isNotBlank()) ticketValue = Ticket(r, d)
            }
            // 换到新凭据就落盘（login / refresh / hello_ok.auth 都从 [sessionOf] / [refresh] 收到这里）。
            // 响应里没给这个字段、网络错误、401 之外的失败都不动存储里那张：只有明确不认了由
            // [dev.yoli.pam.data.SecureStore.clearSession]（含 [clearTicket]）连同会话一起清（和 refresh_token 同一个生命周期）。
            fresh?.let(secretWrite)
        }

        /** 上一次 [refresh] 是不是「HTTP /v1/auth/refresh 这条路走不通」（地址全不可达，或回应 404 / 5xx）：
         *  CoreClient 据此在握手被拒后改走 Noise 首帧 hello 换令牌（契约 2），而不是干等着回家连 Wi-Fi。 */
        @Volatile var lastRefreshUnreachable = false

        /** 响应里的令牌先记进 [ticket]，再按 CONTRACT「登录」拼成 [Session]。
         *  放在 companion：Noise 刷新那条路在 CoreClient 的连接循环里（拿不到 AuthApi 实例），要跟 login / refresh 同一份解析。 */
        fun sessionOf(coreUrl: String, obj: JsonObject, noteTicket: Boolean = true): Session {
            if (noteTicket) noteTicket(obj.str("refresh_token"), obj.str("device_secret"))
            return Session(
                coreUrl = coreUrl,
                accessToken = obj.str("access_token") ?: throw AuthException(200, "响应里没有 access_token"),
                refreshToken = obj.str("refresh_token") ?: "",
                expiresAtMs = System.currentTimeMillis() + (obj.long("expires_in") ?: 3600) * 1000,
                ownerId = obj.str("owner_id") ?: "",
                roster = (obj["roster"] as? JsonArray).orEmpty().mapNotNull { (it as? JsonObject)?.str("url") }.filterNot(::isLoopback),
                corePub = obj.str("core_pub") ?: "",
                hostId = obj.str("host_id") ?: "",
                rosterKinds = (obj["roster"] as? JsonArray).orEmpty().mapNotNull { e ->
                    val o = e as? JsonObject ?: return@mapNotNull null
                    val k = o.str("kind")?.takeIf { it in ROUTE_KINDS } ?: return@mapNotNull null
                    o.str("url")?.let { normalize(it) to k }
                }.toMap(),
            )
        }
        /** 探测在这里跑：选完后没回的探测照常跑完、记进 [stats]，不随 pick 取消 */
        private val probeScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

        /** 档位（同 web net.ts routeTier）：0 局域网 / 本机，1 tailnet 和公网（同档按质量），2 中继 */
        fun routeTier(kind: String?) = when (kind) { "relay" -> 2; "lan", "local" -> 0; else -> 1 }

        /**
         * 纯决策（三端同一套，web net.ts decideRoute、macOS RoutePick.decide；docs/design/conn-route.md）。
         * cost[i] = 这条入口现在的估计代价（[RouteStats.cost]，探通的已含这次的耗时；null = 没有样本）；skip[i] = 最近失败过、不等它；
         * done[i] = 探测结果（null = 还在探）；settled = 第一条探通后已过 [SETTLE_MS]；lanOpen = 还在局域网等待期。
         * 档位先：局域网通就用；公网先通时局域网等待期内还等它；中继前两档都不通才用（长连接最容易断）。
         * 同档按代价挑探通的里最便宜的；同档还有没回的、而它可能更好（没样本或历史代价更低）时，在 settle 窗口内等它。
         * 返回下标；[WAIT] 还要等；[NONE] 全都不通。
         */
        fun decideRoute(tiers: List<Int>, cost: List<Double?>, skip: List<Boolean>, done: List<Boolean?>, settled: Boolean, lanOpen: Boolean): Int {
            val anyOk = done.any { it == true }
            for (t in 0..RouteStats.DEMOTED_TIER) {
                val ok = tiers.indices.filter { tiers[it] == t && done[it] == true }
                val pend = tiers.indices.filter { tiers[it] == t && done[it] == null }
                if (ok.isNotEmpty()) {
                    val best = ok.minBy { cost[it] ?: Double.MAX_VALUE }
                    val bestCost = cost[best] ?: Double.MAX_VALUE
                    // 只按代价比：刚断过一次、但一向比先回的那条好得多的入口（11-11 的 edge 对 Cloudflare）照样等它
                    if (!settled && pend.any { (cost[it] ?: -1.0) < bestCost }) return WAIT
                    return best
                }
                if (pend.any { !skip[it] } && !(t == 0 && !lanOpen && anyOk)) return WAIT
            }
            return if (done.all { it != null }) NONE else WAIT
        }
        const val WAIT = -1
        const val NONE = -2

        /**
         * 连着 cur 时要不要换到 best（三端同一套）：换到更低一档（如回到局域网）就换，除非它量过的代价超过当前 [SWITCH_DOWN_MAX_RATIO] 倍且超过
         * [SWITCH_DOWN_MAX_COST_MS]（低档但很慢的不换；这两个 Core 能经 client.toml [route] 下发，[ClientConfig]）；更高一档不换；
         * 同档要明显更好——代价不到当前的一半、且至少省 [SWITCH_MIN_GAIN_MS]。连着时的请求超时、断开都记在当前入口的代价里，变差了自然会换。
         */
        fun shouldSwitch(curTier: Int, curCost: Double?, bestTier: Int, bestCost: Double?): Boolean {
            if (bestTier > curTier) return false
            if (bestTier < curTier) return curCost == null || bestCost == null
                || bestCost <= curCost * ClientConfig.num("switch_down_max_ratio", SWITCH_DOWN_MAX_RATIO)
                || bestCost <= ClientConfig.num("switch_down_max_cost_ms", SWITCH_DOWN_MAX_COST_MS)
            if (curCost == null || bestCost == null) return false
            return bestCost * 2 < curCost && curCost - bestCost >= SWITCH_MIN_GAIN_MS
        }

        /**
         * 只看已有记录（不发请求）：candidates 里有没有哪条按 [shouldSwitch] 比 cur 明显更好。RouteWatch 每 10 s 据此决定要不要真比一次，
         * App.reach 据此决定断线后还直连原线路还是重新选。没量过、或最近一次不通的不算：不在家时名册里的局域网地址档位更低，不挡着就会一直去探。
         */
        fun betterKnown(cur: String, candidates: List<String>, kinds: Map<String, String>, stats: RouteStats): Boolean {
            val c = normalize(cur)
            fun tier(u: String) = stats.tier(u, kinds[u] ?: urlKind(u))
            val curTier = tier(c)
            val curCost = stats.cost(c)
            return candidates.map(::normalize).distinct().any {
                it != c && stats.cost(it) != null && !stats.skip(it) && shouldSwitch(curTier, curCost, tier(it), stats.cost(it))
            }
        }

        /** 并发探测 + [decideRoute]；探测结果（成功带耗时）记进 stats。probe 可替换（单测） */
        suspend fun pickWith(candidates: List<String>, kinds: Map<String, String>, stats: RouteStats, lanWaitMs: Long = LAN_WAIT_MS,
                             settleMs: Long = SETTLE_MS, probe: suspend (String) -> Boolean): String? {
            if (candidates.isEmpty()) return null
            val now = { System.nanoTime() / 1_000_000 }
            val start = now()
            val tiers = candidates.map { stats.tier(it, kinds[normalize(it)] ?: urlKind(it)) }
            val skip = candidates.map { stats.skip(it) }
            val done = MutableList<Boolean?>(candidates.size) { null }
            val ch = Channel<Pair<Int, Boolean>>(Channel.UNLIMITED)
            candidates.forEachIndexed { i, u ->
                probeScope.launch {
                    val t0 = now()
                    val ok = try { probe(u) } catch (_: Exception) { false }
                    if (ok) stats.ok(u, now() - t0) else stats.fail(u)
                    ch.trySend(i to ok)
                }
            }
            var firstOk: Long? = null
            while (true) {
                val t = now()
                val lanOpen = 0 in tiers && t - start < lanWaitMs
                val settled = firstOk?.let { t - it >= settleMs } ?: false
                val r = decideRoute(tiers, candidates.map { stats.cost(it) }, skip, done, settled, lanOpen)
                if (r >= 0) return candidates[r]
                if (r == NONE) return null
                val next = listOfNotNull(if (lanOpen) start + lanWaitMs else null, firstOk?.takeIf { !settled }?.plus(settleMs)).minOrNull()
                val ev = if (next != null) withTimeoutOrNull((next - t).coerceAtLeast(1)) { ch.receive() } else ch.receive()
                ev?.let { (i, ok) -> done[i] = ok; if (ok && firstOk == null) firstOk = now() }
            }
        }

        /** 最近一次 [candidates] 给出的地址（名册 + 出厂入口）：公网回退（[authBases]、[bulkBases]）和隧道（Tunnel.sameCore）从这里找同一台 Core 的公网入口 */
        @Volatile var known: List<String> = BOOTSTRAP

        /**
         * 地址的类型（同 Core auth.url_kind、web urlKind、名册条目的 kind）：中继路径 relay；IP 按网段（100.64/10 tailscale，
         * 私网 / 链路本地 lan，其余 public）；域名 https → public、http → lan；回环 local。不认具体主机。
         */
        fun urlKind(u: String): String? {
            val n = normalize(u)
            if (isRelay(n)) return "relay"
            val uri = runCatching { java.net.URI(n) }.getOrNull() ?: return null
            val host = uri.host?.trim('[', ']')?.lowercase() ?: return null
            if (host == "localhost" || host == "::1" || host.startsWith("127.")) return "local"
            val p = host.split('.').map { it.toIntOrNull() }
            if (p.size == 4 && p.all { it != null }) {
                val a = p[0]!!; val b = p[1]!!
                if (a == 100 && b in 64..127) return "tailscale"
                return if (a == 10 || (a == 172 && b in 16..31) || (a == 192 && b == 168) || (a == 169 && b == 254)) "lan" else "public"
            }
            if (':' in host) return if (host.startsWith("fc") || host.startsWith("fd") || host.startsWith("fe80")) "lan" else "public"
            return if (uri.scheme == "https") "public" else "lan"
        }

        /** 公网入口或中继：不在家时还能用的那些（局域网、tailscale、本机都不算） */
        fun isPublic(u: String) = urlKind(u).let { it == "public" || it == "relay" }

        /**
         * 只走 Noise 的入口：中继（只转 Noise WS），和公网明文入口（http://公网IP:端口——不出境的国内入口没有备案域名时就是这种）。
         * 实时通道在 Noise 里，其余请求连上后走隧道（Tunnel.kt）；登录 / 刷新这类不进隧道的 HTTP 改走同一台 Core 的 https 入口（[authBases]）。
         */
        fun noiseOnly(u: String) = normalize(u).let { isRelay(it) || !LanOnly.allowed(it) }

        /** 同一台 Core 能直接发 HTTP 的公网入口（https；不含中继和公网明文入口），按 [known] 的顺序 */
        private fun publicDirect(from: List<String> = known) = from.map(::normalize).filter { urlKind(it) == "public" && LanOnly.allowed(it) }.distinct()

        /**
         * 大文件（附件上传、文件下载、安装包）走哪条路，按顺序试（[BulkBase]）：
         * 文件达到 [minBytes]（client_config.media.bulk_min_mb）时，先试能直连 HTTP 的入口——当前地址是局域网 / tailnet / 本机，
         * 或名册里的 https 公网入口（不含中继和公网明文入口）——这些请求带 X-Pam-Bulk，不进隧道（Tunnel.kt）；
         * 直连之后（或文件不到阈值、[size] 不知道时）是原来的路：当前地址先，网络出错再换同一台 Core 的 https 公网入口，
         * Noise 连着时这些请求走隧道，中继不转 HTTP、只用公网入口。没有直连入口的用户先走第二条加密连接（[BulkBase.conn]，X41），再退回这一段。
         */
        fun bulkBases(coreUrl: String, size: Long = -1L, minBytes: Long = BulkRoute.minBytes(), from: List<String> = known): List<BulkBase> {
            val cur = normalize(coreUrl)
            val kind = urlKind(cur)
            val tunnel = when (kind) {
                "relay" -> publicDirect(from).ifEmpty { listOf(relayOrigin(cur)) } // 名册里没有 https 入口：小文件仍走聊天隧道里的续传会话（地址只用来过 Tunnel 拦截器，不会真发到中继），不回落空地址
                "public" -> (listOf(cur) + publicDirect(from)).distinct()
                else -> listOf(cur)
            }.map { BulkBase(it, false) }
            if (size < 0 || size < minBytes) return tunnel
            val direct = buildList {
                if (kind != "relay" && kind != null && LanOnly.allowed(cur)) add(cur)
                addAll(publicDirect(from))
            }.distinct().map { BulkBase(it, true) }
            // 没有直连入口（只连着中继 / 国内明文入口）：另开第二条加密连接传，聊天那条隧道留给聊天（BulkConn）；开不了时拦截器退回聊天隧道
            if (direct.isEmpty()) return listOf(BulkBase(BulkRoute.CONN_BASE, false, conn = true)) + tunnel
            return (direct + tunnel).distinct()
        }

        /** debug 构建带 -PpamCoreUrl 时只连这个地址（本机测试不碰共享的 heyi）；release 恒为空。 */
        fun override(): String? = dev.yoli.pam.BuildConfig.CORE_URL_OVERRIDE.takeIf { it.isNotBlank() }?.let(::normalize)

        /**
         * 调试开关「只走公网入口」（模拟手机走流量 / Mac 在外面的 Wi-Fi）：候选里去掉局域网和 tailnet（http://）地址。
         * debugPin 非空时只用这一条入口（逐条实测 CF / edge1 / 中继）。Graph 启动时从 SharedPreferences pam_debug 读
         * （public_only、pin_entry；debug 包用 adb run-as 写），默认都关；界面上没有入口。
         */
        @Volatile var publicOnly = false
        @Volatile var debugPin: String? = null

        /**
         * 连接前要试的地址：Core 给的名册，再补上首次连接种子，去重保序；有 override 时只有它。只走公网时只留公网入口和中继（按类型，不看主机）。
         * noise：这次连接钉着 Core 公钥、走 Noise（App.reach）。公网明文地址（http://公网IP:端口）只在这时参选：令牌在 Noise 里、其余请求走隧道；
         * 没有公钥时（首次登录、老 Core）不用——登录、刷新、hello 会把令牌明文发过公网（LanOnly）。调试 override / pin 不受限。
         */
        fun candidates(roster: List<String>, last: String?, noise: Boolean = false): List<String> {
            val all = (roster + BOOTSTRAP + listOfNotNull(last)).map(::normalize).distinct().filter { noise || LanOnly.allowed(it) }
            known = all
            return override()?.let { listOf(it) }
                ?: debugPin?.let { listOf(normalize(it)) }
                ?: all.filter { !publicOnly || isPublic(it) }
        }

        /** 一条条试：网络出错（IOException）换下一条；拿到 HTTP 回应（含 4xx/5xx，抛 [AuthException]）就不再换 */
        internal inline fun <T> tryBases(bases: List<String>, call: (String) -> T): T {
            var last: java.io.IOException? = null
            for (b in bases) {
                try { return call(b) } catch (e: java.io.IOException) { last = e }
            }
            throw last ?: java.io.IOException("no auth base")
        }

        /**
         * 登录 / 刷新 / 新设备确认用哪些地址（按顺序试，网络出错换下一条）：auth 接口不走 Noise 隧道，中继又不转 HTTP，
         * 连着中继或公网明文入口（[noiseOnly]）时按顺序试同一台 Core 的每条 https 公网入口；以前只试写死的第一条，它一断，令牌到期后就刷新不了、整条中继通路也跟着用不了。
         */
        fun authBases(coreUrl: String, from: List<String> = known): List<String> =
            normalize(coreUrl).let { if (noiseOnly(it)) publicDirect(from).ifEmpty { listOf(it) } else listOf(it) }

        private fun isLoopback(u: String) = Regex("^https?://(127\\.0\\.0\\.1|localhost|\\[::1])(:|/|$)").containsMatchIn(normalize(u))

        /** 用户输入 "100.x.y.z:18810" / "http://…" / "ws://…" 都规整成 http(s)://host:port。 */
        fun normalize(input: String): String {
            var s = input.trim().trimEnd('/')
            if (s.startsWith("ws://")) s = "http://" + s.removePrefix("ws://")
            if (s.startsWith("wss://")) s = "https://" + s.removePrefix("wss://")
            if (!s.startsWith("http://") && !s.startsWith("https://")) s = "http://$s"
            return s.removeSuffix("/v1/ws")
        }

        /** HTTP 用的地址：连着中继或公网明文入口时改走第一条 https 公网入口（它们只走 Noise WS） */
        fun httpBase(coreUrl: String) = authBases(coreUrl).first()

        /**
         * 这个地址能不能带上登录令牌：相对路径（会拼到 Core 自己的地址上）和主机端口都与 Core 入口一致的绝对地址可以；
         * 别的主机一律不带——文件卡、音视频的 url 是卡片数据里的字段，不能让它把令牌送到外面去。
         */
        fun sendsTokenTo(coreUrl: String, url: String, from: List<String> = known): Boolean {
            if (!url.startsWith("http")) return true
            val u = url.toHttpUrlOrNull() ?: return false
            return (authBases(coreUrl, from) + normalize(coreUrl)).mapNotNull { it.toHttpUrlOrNull() }
                .any { it.scheme == u.scheme && it.host.equals(u.host, ignoreCase = true) && it.port == u.port }
        }

        fun wsUrl(coreUrl: String, noise: Boolean = false): String {
            val h = normalize(coreUrl)
            return (if (h.startsWith("https://")) "wss://" + h.removePrefix("https://") else "ws://" + h.removePrefix("http://")) + if (noise) "/v1/noise" else "/v1/ws"
        }

        /** 中继地址去掉 /h/<host_id>：只剩中继的源。Tunnel 拦截器按主机认同一台 Core、按 /v1/ 开头的路径进隧道，带 /h/<id> 前缀的路径不会被拦 */
        fun relayOrigin(u: String) = u.replace(Regex("/h/[a-z2-7]{16}/?$"), "")

        /** 中继地址（<relay>/h/<host_id>）只走 Noise WS；HTTP（文件、安装包）不走它 */
        fun isRelay(u: String) = Regex("/h/[a-z2-7]{16}/?$").containsMatchIn(u)

        /** 名册条目 kind / hello.route 的取值（proto/CONTRACT.md「登录」roster）；客户端不按主机自己猜 */
        val ROUTE_KINDS = setOf("lan", "tailscale", "public", "relay", "local")

        /** 这次连的地址在名册里的 kind；不在名册里（默认地址、老 Core）按 urlKind 的通用规则兜底 */
        fun routeOf(coreUrl: String, kinds: Map<String, String>): String? = kinds[normalize(coreUrl)] ?: urlKind(coreUrl)

        fun pinOf(corePub: String): ByteArray? = corePub.takeIf { it.isNotBlank() }?.let {
            runCatching { android.util.Base64.decode(it, android.util.Base64.URL_SAFE or android.util.Base64.NO_PADDING or android.util.Base64.NO_WRAP) }
                .getOrNull()?.takeIf { b -> b.size == 32 }
        }
    }
}

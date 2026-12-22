// 出处：nanoMuse android/src/android/app/src/main/java/io/github/nanomuse/net/LanOnly.kt（GPL-3.0-or-later，commit f86708a）
// 明文 http:// 只给本机和自己的网络用：主机是本机、私网段（10/8、172.16/12、192.168/16、Tailscale 等用的 100.64/10、链路本地、IPv6 ULA / 链路本地）
// 或本地名（不带点，或 .local .lan .home .internal .home.arpa .localdomain .ts.net）；其余必须 https://。
// network_security_config 表达不了「任何私网地址」，所以规则在代码里判（不查 DNS）：AuthApi 挑地址时跳过不合规的入口
// （例外：钉着 Core 公钥走 Noise 时公网明文入口也能选——只跑 /v1/noise 和不带令牌的 /v1/health，见 AuthApi.noiseOnly），
// [interceptor] 拦下带令牌发往公网明文地址的请求（经 Noise 隧道发出的请求在它之前已被 Tunnel 接走，不受影响）。
// 2026-12 修：探活（AuthApi.healthy，GET /v1/health、不带任何凭据）以前也被一并拦掉，公网明文入口于是永远「不可达」。
// 拦的是**凭据出手机**，不是「明文到公网」本身 —— 匿名探活没有秘密可漏，放行（[isAnonymousProbe]）；带凭据的照旧拒。
package dev.yoli.pam.net

import dev.yoli.pam.data.Session
import okhttp3.Interceptor
import okhttp3.Request
import java.io.IOException
import java.net.Inet4Address
import java.net.Inet6Address
import java.net.InetAddress
import java.net.URI

object LanOnly {
    private val localSuffixes = listOf(".local", ".lan", ".home", ".internal", ".home.arpa", ".localdomain", ".ts.net")
    /** 带凭据的请求头（Headers 取名字大小写不敏感）：有值就算带凭据 */
    private val credentialHeaders = setOf("authorization", "proxy-authorization", "cookie")
    private val credentialHeaderHints = listOf("auth", "token", "cookie", "secret", "api-key", "apikey")
    /** 地址里的令牌参数（AuthApi.wsUrl 的 ?access_token=…、文件卡的签名链接等） */
    private val credentialParams = setOf(
        "access_token", "refresh_token", "auth_token", "token", "device_secret", "pairing_token", "ticket", "session",
        "password", "passwd", "sig", "signature", "api_key", "apikey", "access_key",
    )
    /** 匿名探活的路径：CONTRACT 里 pam 自己的连通性探测（AuthApi.healthy 也用它，两边不许各写一份） */
    const val HEALTH_PATH = "/v1/health"
    const val NOISE_PATH = "/v1/noise"

    /**
     * 只有 [NoiseWebSocket] 会给真正的固定公钥 Noise 升级请求贴这个标记；普通 HTTP / 原生明文 WebSocket
     * 拿不到它。标记里只留密钥长度，不复制 / 暴露公钥字节；真正发 msg3 之前的公钥核对仍在 NoiseWebSocket 里。
     */
    class PinnedNoise private constructor(internal val keySize: Int) {
        internal fun valid() = keySize == 32
        internal companion object {
            fun of(pin: ByteArray) = PinnedNoise(pin.size)
        }
    }

    /** http:// 地址但主机不在本地网络时返回主机名（没有主机返回 ""）；https 或本地网络返回 null */
    fun refusedHost(url: String): String? {
        val trimmed = url.trim()
        if (trimmed.isEmpty()) return null
        val uri = runCatching { URI(trimmed) }.getOrNull() ?: return null
        if (!uri.scheme.equals("http", ignoreCase = true) && !uri.scheme.equals("ws", ignoreCase = true)) return null
        val host = uri.host?.trim('[', ']')?.lowercase() ?: return ""
        return if (isLocal(host)) null else host
    }

    fun allowed(url: String) = refusedHost(url) == null

    /**
     * 这次请求里有凭据吗？判据（任一即可，方向保守：判不清就当有）：
     * Authorization / Proxy-Authorization / Cookie 或名字带 auth / token / secret 等凭据头有值；地址 userinfo 或带令牌参数；
     * 带请求体（登录 / 刷新 / 数据写都在 body 里）；路径在 /v1/auth/ 下。
     * 匿名探活（GET、无请求体、无上述头与参数）返回 false —— 它只是问「这台在不在」，没有秘密可漏。
     */
    fun carriesCredentials(req: Request): Boolean {
        for (i in 0 until req.headers.size) {
            val name = req.headers.name(i).lowercase()
            if ((name in credentialHeaders || credentialHeaderHints.any { it in name }) && req.headers.value(i).isNotBlank()) return true
        }
        val u = req.url
        if (u.username.isNotEmpty() || u.password.isNotEmpty()) return true
        for (i in 0 until u.querySize) {
            val k = u.queryParameterName(i).lowercase()
            if (k in credentialParams || k.contains("token") || k.contains("secret")) return true
        }
        if (req.body != null) return true
        return u.encodedPath.startsWith("/v1/auth/")
    }

    /** 匿名连通性探测：GET /v1/health 且不带任何凭据（[carriesCredentials]）。明文公网入口只许跑这个和 Noise（AuthApi.noiseOnly） */
    fun isAnonymousProbe(req: Request): Boolean =
        req.method == "GET" && req.url.encodedPath.trimEnd('/') == HEALTH_PATH && req.url.querySize == 0 && !carriesCredentials(req)

    /**
     * 固定公钥 Noise 的 WebSocket 升级：明文公网地址唯一允许的非匿名请求。
     * 升级请求本身不带令牌 / 查询参数 / 请求体，只由 [PinnedNoise] 标记是 NoiseWebSocket 发的；Noise 第一帧只有临时公钥，
     * Core 回 msg2 后客户端先核对写死的公钥，对不上不会发带 hello 凭据的 msg3。普通 `/v1/noise` HTTP GET、
     * 原生 ws / 外部拼出的明文请求都没有这个标记，照旧被拦。
     */
    fun isPinnedNoiseUpgrade(req: Request): Boolean {
        val tag = req.tag(PinnedNoise::class.java) ?: return false
        if (!tag.valid() || req.method != "GET" || req.body != null) return false
        val u = req.url
        if (u.encodedPath != NOISE_PATH || u.querySize != 0) return false
        if (u.username.isNotEmpty() || u.password.isNotEmpty()) return false
        if (carriesCredentials(req)) return false
        if (!req.header("Upgrade").equals("websocket", ignoreCase = true)) return false
        val connection = req.header("Connection") ?: return false
        if (connection.split(',').none { it.trim().equals("upgrade", ignoreCase = true) }) return false
        if (req.header("Sec-WebSocket-Key").isNullOrBlank() || req.header("Sec-WebSocket-Version").isNullOrBlank()) return false
        return true
    }

    /** 主机（域名或 IP 字面量）是本机或本地网络 */
    fun isLocal(host: String): Boolean {
        val h = host.lowercase().trim('[', ']')
        if (h == "localhost" || h.endsWith(".localhost")) return true
        val literal = ipLiteral(h)
        if (literal != null) return isPrivate(literal)
        if (!h.contains('.')) return true
        return localSuffixes.any { h.endsWith(it) }
    }

    /** 回环、私网、运营商级 NAT（100.64/10）、链路本地、ULA */
    fun isPrivate(address: InetAddress): Boolean {
        if (address.isLoopbackAddress || address.isSiteLocalAddress || address.isLinkLocalAddress || address.isAnyLocalAddress) return true
        val b = address.address
        return when (address) {
            is Inet4Address -> (b[0].toInt() and 0xff) == 100 && (b[1].toInt() and 0xc0) == 64
            is Inet6Address -> (b[0].toInt() and 0xfe) == 0xfc
            else -> false
        }
    }

    /** IP 字面量解析成地址（从不查 DNS），不是字面量返回 null */
    private fun ipLiteral(host: String): InetAddress? {
        val v4 = Regex("^(\\d{1,3})\\.(\\d{1,3})\\.(\\d{1,3})\\.(\\d{1,3})$").matchEntire(host)
        if (v4 != null) {
            val parts = v4.groupValues.drop(1).map { it.toInt() }
            if (parts.any { it > 255 }) return null
            return InetAddress.getByAddress(ByteArray(4) { parts[it].toByte() })
        }
        if (host.contains(':') && Regex("^[0-9a-f:.%]+$").matches(host)) return runCatching { InetAddress.getByName(host) }.getOrNull()
        return null
    }

    class Refused(host: String) : IOException("plain http:// to $host refused: use https:// or a private address")

    /** 明文（http:// / ws://）发往非本地地址、且**带凭据**的请求一律拒绝。
     *  network_security_config 因为表达不了 RFC1918 网段而放开 base-config（局域网直连 IP 才能工作），
     *  公网明文拦截就落在这里：令牌不出手机，公网 http:// 入口直接失败并提示改用 https://。
     *  匿名探活（[isAnonymousProbe]）放行：探活失败只是「这条路这次不通」，不能因为本地策略把它说成不可达，
     *  更不能让它进 EntryRace 的盲连池（见 RouteDiag.reasonOf）。 */
    val interceptor = Interceptor { chain ->
        val req = chain.request()
        val u = req.url
        if (!u.isHttps && !isLocal(u.host) && !isAnonymousProbe(req) && !isPinnedNoiseUpgrade(req)) throw Refused(u.host)
        chain.proceed(req)
    }
}

/**
 * 所有需要屏幕展示 / 选路 / 握手 / 恢复 / 备用连接的入口都从这里取「这一轮真正有效的线路」：
 * - 策略（lan_only、本地明文策略、是否有固定公钥走 Noise）只在这里判一次，避免探活放行后握手被另一套规则拦住，
 *   也避免 4403 后从原线路恢复、赛跑备用入口、RouteWatch 换入口或大文件同核回落又从完整名册里挑回公网。
 * - 公网明文域名 [AuthApi.isPublic] 会按域名 / scheme 猜成 lan；这里用 [LanOnly.allowed] 交叉判断，按真实出站规则归类。
 * - 策略跳过与实际尝试严格分开：策略跳过的只进 [Candidates.lanOnlySkipped] / `ConnIssue.Unreachable.lanOnlySkipped`，
 *   不进 tried、不探活、不参与盲连，也不标成可尝试的 REFUSED 失败项。
 */
object RoutePolicy {
    data class Candidates(
        /** 会话自己的有效候选（名册 + 上次地址 + 构建种子），按原有顺序先探。 */
        val own: List<String>,
        /** 不在 own 里的有效自选入口，own 全不通才探。 */
        val extra: List<String>,
        /** 所有有效的同 Core 候选（own + extra），供原线路恢复 / 入口切换 / 备用连接共用。 */
        val all: List<String>,
        /** Core 说只允许局域网时，这一轮按策略没试、也不许探的公网 / 中继地址。 */
        val lanOnlySkipped: List<String>,
        val noise: Boolean,
        val lanOnly: Boolean,
    )

    sealed interface Choice {
        data class Chosen(val base: String, val fallback: Boolean = false, val direct: Boolean = false) : Choice
        data class Unreachable(val issue: ConnIssue.Unreachable, val blindBase: String?) : Choice
    }

    /** 实际按网络策略是公网 / 中继：包括会被 [LanOnly.allowed] 判成公网明文的域名入口。 */
    fun isPublic(url: String): Boolean {
        val n = AuthApi.normalize(url)
        return AuthApi.isPublic(n) || !LanOnly.allowed(n)
    }

    /** 这条地址在这一轮（lan_only / 是否走 Noise）是否允许参与探活、握手、恢复或备用连接。 */
    fun allowed(url: String, lanOnly: Boolean, noise: Boolean): Boolean {
        val n = AuthApi.normalize(url)
        if (lanOnly && isPublic(n)) return false
        if (!noise && !LanOnly.allowed(n)) return false
        return true
    }

    fun effective(candidates: List<String>, lanOnly: Boolean, noise: Boolean): List<String> =
        candidates.map(AuthApi::normalize).distinct().filter { allowed(it, lanOnly, noise) }

    fun lanOnlySkipped(candidates: List<String>, lanOnly: Boolean): List<String> =
        if (!lanOnly) emptyList() else candidates.map(AuthApi::normalize).distinct().filter(::isPublic)

    /** 显示 / 诊断用的入口类型：名册给了以名册为准；公网明文域名不能被 [AuthApi.urlKind] 误认成 lan。 */
    fun kindOf(url: String, kinds: Map<String, String> = emptyMap()): String? {
        val n = AuthApi.normalize(url)
        return kinds[n] ?: if (!LanOnly.allowed(n)) "public" else AuthApi.urlKind(n)
    }

    /**
     * 统一收集一次有效候选。保留原来的两段顺序（先会话自己的，再自选入口）；AuthApi.known 同步成有效集合，
     * 让 Tunnel / BulkRoute 的同 Core 回落也不会在 lan_only 时重新拿出公网地址。
     */
    fun collect(roster: List<String>, custom: List<String>, last: String?, noise: Boolean, lanOnly: Boolean): Candidates {
        val declaredRaw = AuthApi.candidates(roster, last, noise)
        val allRaw = AuthApi.candidates(roster + custom, last, noise)
        val all = effective(allRaw, lanOnly, noise)
        val own = effective(declaredRaw, lanOnly, noise).filter { it in all }
        val skipped = lanOnlySkipped(allRaw, lanOnly)
        AuthApi.known = all
        return Candidates(own, (all - own.toSet()).distinct(), all, skipped, noise, lanOnly)
    }

    /** 原线路恢复也要先过有效线路策略（lan_only 后旧公网线路不能直接恢复）。 */
    fun canResume(base: String, plan: Candidates): Boolean = AuthApi.normalize(base) in plan.all

    /** 只有当前策略允许的线路才参与 RouteWatch / 主动切入口。 */
    fun canSwitch(base: String, lanOnly: Boolean): Boolean = !lanOnly || !isPublic(base)

    /** 备用连接（EntryRace 的第二条入口）必须从过滤后的同一份有效候选里选。 */
    fun alternate(
        primary: String,
        candidates: List<String>,
        kinds: Map<String, String>,
        stats: RouteStats,
        lanOnly: Boolean,
        noise: Boolean,
    ): String? {
        val usable = effective(candidates, lanOnly, noise)
        return EntryRace.alternate(primary, usable, kinds, stats)
    }

    /** 给首选凭据配同策略下的备用入口；caller 传完整名册也不会把 lan_only 应跳过的公网 / 中继塞进赛跑。 */
    fun withAlternate(
        c: Credentials,
        candidates: List<String>,
        kinds: Map<String, String>,
        stats: RouteStats,
        lanOnly: Boolean,
    ): Credentials {
        val primary = c.base ?: return c
        val next = alternate(primary, candidates, kinds, stats, lanOnly, c.pin != null) ?: return c
        return c.copy(alt = c.copy(
            wsUrl = AuthApi.wsUrl(next, noise = c.pin != null),
            base = next,
            route = AuthApi.routeOf(next, kinds),
            alt = null,
        ))
    }

    /** 生产派生入口：策略跳过只进 lanOnlySkipped，tried 永远只有真实探过 / 选过但失败的线路。 */
    fun issue(tried: List<RouteTry>, lanOnlySkipped: List<String> = emptyList()): ConnIssue.Unreachable {
        val attempted = tried.map { AuthApi.normalize(it.url) }.toSet()
        val skipped = lanOnlySkipped.map(AuthApi::normalize).distinct().filter { it !in attempted }
        return ConnIssue.Unreachable(tried, skipped)
    }

    /**
     * App.reach 的完整决策（恢复 -> 最近成功 -> 两段探活 -> 盲连候选），测试直接走这里。
     * [resume] 只会是调用方已经用 [canResume] 放行并取走的原线路；这里再校验一次，防止旧调用方把它硬塞回来。
     */
    suspend fun choose(
        session: Session,
        candidates: Candidates,
        resume: String?,
        stats: RouteStats = AuthApi.stats,
        pick: suspend (List<String>, Map<String, String>) -> String?,
        reasonOf: (String) -> String?,
        blindRound: Int = 0,
    ): Choice {
        val kinds = session.rosterKinds
        val resumed = resume?.let(AuthApi::normalize)?.takeIf { it in candidates.all }
        if (resumed != null && !AuthApi.betterKnown(resumed, candidates.own, kinds, stats)) {
            return Choice.Chosen(resumed, direct = true)
        }
        stats.lastGood()?.let { raw ->
            val good = AuthApi.normalize(raw)
            if (good in candidates.own && !stats.demoted(good) && !AuthApi.betterKnown(good, candidates.own, kinds, stats)) {
                return Choice.Chosen(good, direct = true)
            }
        }
        return when (val reached = reachWith(candidates.own, candidates.extra, { pick(it, kinds) }, reasonOf) {
            kindOf(it, kinds)
        }) {
            is Reach.Hit -> Choice.Chosen(reached.base, fallback = reached.fallback)
            is Reach.Miss -> {
                val blind = EntryRace.blindPick(reached.tried.filter { it.url in candidates.own }, stats, blindRound)
                Choice.Unreachable(issue(reached.tried, candidates.lanOnlySkipped), blind)
            }
        }
    }
}

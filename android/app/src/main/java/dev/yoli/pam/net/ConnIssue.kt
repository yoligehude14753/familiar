// 连不上时到底卡在哪（2026-11-11 真机：会话里只剩一台已经不存在的 Core 的地址，App 只探这些地址，一直「正在重试」，
// 用户填过的入口明明能通却没人去试，界面也说不出试了哪些线路）。这里是纯逻辑，单测 net/ConnIssueTest.kt：
// - reachWith：先试会话自己的地址（名册 + 上次地址 + 构建种子），全不通再试用户自选入口；都不通给出每条线路的失败原因。
// - RouteDiag：把探测异常 / HTTP 状态归成几种原因码，界面按码取文案（ui/ConnIssueUi.kt），不上屏原始报错。
// - ConnIssue：连接循环之外给界面看的「为什么没连上」——线路全不通（列出线路）/ Core 明确拒绝（回到登录）。
//   2026-12 增：Core 说了只允许局域网（lan_only）时，公网 / 中继入口这一轮**按策略没试**——
//   它们和「探过但不通」必须分开（[ConnIssue.Unreachable.lanOnlySkipped]），否则界面把一条没试过的入口说成不可达。
package dev.yoli.pam.net

/** 一条线路这次没通：url 规整后的地址；kind 同名册（lan / tailscale / public / relay / local）；reason 见 [RouteDiag] */
data class RouteTry(val url: String, val kind: String?, val reason: String)

sealed interface ConnIssue {
    /**
     * 网络层面：试过的线路全都不通（连接循环照常退避重试）。
     * 类型保持 Unreachable（ui/ConnBanner.kt:83、ui/ConnIssueUi.kt:150、ui/ConnectCover.kt:114 靠 `as? Unreachable` 取 tried
     * 列线路，换一个新变体会让它们拿不到原因、把「连不上」的一屏变成没内容）。
     * lanOnlySkipped = Core 说了只允许局域网（CoreClient.lanOnly）时**按策略没去试**的公网 / 中继入口：它们照常列在
     * tried 里，但原因标成 [RouteDiag.REFUSED]「不在这个网络里」而不是 [RouteDiag.UNREACHABLE]——「没试过」不等于「不可达」，
     * 也不许进 EntryRace 的盲连池。这个字段非空即说明本次失败里有策略成分（AppLog 也据此分行写）。
     * 切网 / 用户点重试后 lanOnly 清掉，这些入口重新参选。
     */
    data class Unreachable(val tried: List<RouteTry>, val lanOnlySkipped: List<String> = emptyList()) : ConnIssue
    /** Core 明确拒绝了这台设备存着的登录（令牌失效、刷新被拒、Core 公钥和登录时的不一样）：要重新登录，不是网络问题 */
    data class Rejected(val cause: Cause) : ConnIssue {
        enum class Cause { TOKEN, CORE_CHANGED }
    }
}

sealed interface Reach {
    /** fallback = 会话自己的地址都不通，用的是自选入口（可能是另一台 Core：令牌被拒就走重新登录） */
    data class Hit(val base: String, val fallback: Boolean) : Reach
    data class Miss(val tried: List<RouteTry>) : Reach
}

object RouteDiag {
    const val TIMEOUT = "timeout"          // 连接或响应超时
    /** 端口没人听 / 主机不可达，以及**明文公网被本地策略拒**（[LanOnly.Refused]；界面文案「不在这个网络里」正好对上）。
     *  后者 2026-12 从 UNREACHABLE 挪到这里：它是本地规则的一次拒绝，不是网络断，也不该被 EntryRace 拿去盲连。 */
    const val REFUSED = "refused"
    const val DNS = "dns"                  // 域名解析不了
    const val TLS = "tls"                  // 证书 / 握手不对
    const val STANDBY = "standby"          // 有回应但这台不接会话（备核 / 回切中）
    const val UNREACHABLE = "unreachable"  // 其他网络错误，或没有记录
    /** 有回应但不是 2xx（502 = 入口后面的 Core 没起来）。这里只说明「这条入口这次不通」，**不参与登录态判定**：
     *  401 / 403 该清会话还是只提示，一律由 [ApiError] 按码 + 状态判（web/src/lib/http.ts 同一份码表）。
     *  探活拿到 401 只表示这条入口对不带凭据的 /v1/health 不客气，不代表这台设备被踢了。 */
    fun http(code: Int) = "http_$code"

    fun reasonOf(e: Throwable): String = when (e) {
        is java.net.SocketTimeoutException, is java.io.InterruptedIOException -> TIMEOUT
        is java.net.UnknownHostException -> DNS
        is javax.net.ssl.SSLException -> TLS
        is java.net.ConnectException, is java.net.NoRouteToHostException -> REFUSED
        // 明文公网被本地策略拦下（LanOnly.refused）：这条路这次不通，但**不是网络不通**。
        // 归成 REFUSED 还有一层用处：EntryRace.blindPick 只收 TIMEOUT / UNREACHABLE，归成不可达会被拿去盲连、白等一次握手。
        is LanOnly.Refused -> REFUSED
        else -> if (e.message?.contains("timeout", ignoreCase = true) == true) TIMEOUT else UNREACHABLE
    }

    /** 给用户看的地址：去掉协议，中继只留主机（路径里的 host id 没有信息量）；不带任何凭据（入口本来就不许带） */
    fun label(url: String): String {
        val n = AuthApi.normalize(url)
        val rest = n.substringAfter("://")
        return if (AuthApi.isRelay(n)) rest.substringBefore('/') else rest
    }
}

/**
 * 两段挑路：own = 会话自己的候选（名册 + 上次地址 + 构建种子），extra = 用户自选入口里不在 own 的那些。
 * own 有通的就用它（不去碰 extra：自选入口可能是另一台 Core）；own 全不通才试 extra；都不通返回每条的失败原因（reasonOf 查不到按 unreachable）。
 */
suspend fun reachWith(
    own: List<String>, extra: List<String>,
    pick: suspend (List<String>) -> String?,
    reasonOf: (String) -> String?,
    kindOf: (String) -> String? = AuthApi::urlKind,
): Reach {
    if (own.isNotEmpty()) pick(own)?.let { return Reach.Hit(it, fallback = false) }
    val more = extra.filter { it !in own }.distinct()
    if (more.isNotEmpty()) pick(more)?.let { return Reach.Hit(it, fallback = true) }
    return Reach.Miss((own + more).distinct().map { RouteTry(it, kindOf(it), reasonOf(it) ?: RouteDiag.UNREACHABLE) })
}

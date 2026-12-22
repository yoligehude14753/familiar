// 扫码加入的链接（proto/CONTRACT.md「扫码加入」）有两种写法，载荷完全一样（`<base64url(JSON)>`）：
//   1) 深链 `<scheme>://join#<b64u>`（电脑设备页 / 终端里出的二维码，Android 清单直接接管）
//   2) 网页链接 `<https_entry>#join=<b64u>`（Core 的 devices.pairing.create 回的 web_link，H5 / 手机浏览器打开；这里也认，粘贴同样能加入）
// 原文：`<scheme>://join#<base64url(JSON)>`（scheme 是本变体自己的深链协议，单一来源配置档（profiles/）→ BuildConfig.URL_SCHEME：cn/global 是 familiar，治理版是 familiar-gov），JSON = {v:1, t:配对令牌, r:[{url, kind}…] 名册, k:core_pub, h:host_id, s?:算力链接码}。
// `s` 是 CONTRACT-1plusn §3.1 的可选键（share_code / 算力链接码）：带上它，一次配对同时挂上算力，用户不用再手贴第二条链接（全链路输入链接 ≤ 1 次）。
//   缺 `s` 时行为与以前完全一致（向后兼容，老端忽略未知键；新端对老链接解析出的 shareCode 是 null）。
// 内容只在 # 后；二维码内容就是整条链接。find() 能从一段文字（粘贴的消息 / 旧包发来的消息）里认出链接；parse() 失败返回 null（不是我们的链接、版本不对、缺字段、公钥不是 32 字节）。
// 认的 scheme 不止本档一个（P1-2「历史 scheme 别名」）：ACCEPTED_SCHEMES = 本档 + 同族（familiar / familiar-gov / familiar-official）+ 构建期注入的历史别名。
//   历史别名（旧包装过的那几个）的唯一真源是 core/src/pam/data/pre_rename_identity.json 的 profile_url_schemes，**必须构建期注入**：
//   - ops/ci/check_brand.py 对旧品牌名做 fail-closed 全仓扫描（含大小写 / 分隔符 / 编码写法），逻辑里写死就红；
//   - ops/ci/ratchet_scheme.py 的深链 scheme 硬编码基线是 0（只能从配置档 / 注入取）。
//   注入字段名见 LEGACY_SCHEMES 的注释（BuildConfig.LEGACY_URL_SCHEMES + manifestPlaceholders["legacyUrlScheme"]）。
// 纯 JVM，单测见 JoinLinkTest。
package dev.yoli.pam.net

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.intOrNull

data class JoinInfo(
    val token: String,
    val roster: List<Pair<String, String>>,
    val corePub: String,
    val hostId: String,
    /** 载荷可选自带的算力链接码（`s` 字段，CONTRACT-1plusn §3.1）：认不出 / 没带时为 null */
    val shareCode: String? = null,
) {
    /** 名册地址（规整过，按顺序即优先级） */
    val urls: List<String> get() = roster.map { it.first }
    /** 地址 → kind（hello.route 用，同 Session.rosterKinds） */
    val kinds: Map<String, String> get() = roster.toMap()
}

/** 一次加入（点「连接」、扫码、点开深链）走到哪了：Connecting = 已交给连接循环、还没结果；Unreachable = 链接里的地址这一轮都连不上（还会按退避重试）。成功（拿到令牌）/ 被拒（Graph.joinError）都回 Idle。 */
enum class JoinProgress { Idle, Connecting, Retrying, Unreachable }

/** 扫码加入连不上时的重试规则（和「装到我的服务器」登录同一套）：点「连接」起 60 秒内每 2 秒试一次，期间界面写「网络慢，正在重试」，用完才说连不上 */
object JoinRetry {
    const val WINDOW_MS = 60_000L
    const val EVERY_MS = 2_000L
    /** 一次连接（握手 + hello）的总上限，和网页端中继入口的 20 秒对齐 */
    const val HANDSHAKE_MS = 20_000L
    fun windowOpen(startedAt: Long?, now: Long, windowMs: Long = WINDOW_MS): Boolean = startedAt != null && now - startedAt < windowMs
}

/** 扫码加入时取凭据没挑到能通的入口、窗口还没用完：连接循环按 2 秒再来，不走退避 */
class JoinRetryLater(message: String) : java.io.IOException(message)

object JoinLink {
    /** 本包的深链 scheme（清单 intent-filter 用的同一个值）；下面各函数的 scheme 参数收单档时用它，单测传别的值验另一个变体 */
    val SCHEME: String get() = dev.yoli.pam.BuildConfig.URL_SCHEME

    /** 同族 scheme：都是 Familiar 自己的深链，链接形状完全一样（`<scheme>://join/?#payload`），只是渠道 / 改名阶段不同
     *  （= profiles/ 下各 *.toml 的 identity.url_scheme 全集：open / official-cn / official-global / internal / parallel）。
     *  只放宽「在一段粘贴文字里认链接」这一层（用户拿旧包 / 另一个渠道的链接来粘），**不影响系统协议注册**：
     *  那在 AndroidManifest 的 intent-filter，仍按档各认自己的（多档共存互不抢占，见 ops/ci/ratchet_scheme.py）。 */
    private val FAMILY = listOf("familiar", "familiar-gov", "familiar-official", "familiar-official-global", "familiar-par")

    /** scheme 的合法形状（同 RFC 3986 的 scheme 文法；注入的历史别名也要过这一关，垃圾串不许进正则） */
    private val SCHEME_RE = Regex("[A-Za-z][A-Za-z0-9+.-]{1,31}")

    /** 构建期注入的历史 scheme 别名（旧品牌时期的那几个，原文只存于 pre_rename_identity.json 的 profile_url_schemes）。
     *
     *  ★ 注入字段（build.gradle.kts 按 pamChannel / pamProfile 从 pre_rename_identity.json 取，每个变体都有一份，没有别名就是空串）：
     *    - `buildConfigField("String", "LEGACY_URL_SCHEMES", "\"<别名1>,<别名2>\"")`（逗号分隔）→ 本对象直接当普通常量读
     *    - `manifestPlaceholders["legacyUrlScheme"]` → AndroidManifest 的 `<data android:scheme="${legacyUrlScheme}" …/>`（系统注册那一层）
     *  字段恒存在，所以直接读（以前用反射是为了字段还没加时本文件照常编译，那个过渡态已经过去）；
     *  取值仍裹 runCatching：读不到（单测桩 / 裁剪异常）就当没有别名，只认本档 + 同族。
     *  proguard-rules.pro 的 -keepclassmembers 兜住这个字段，免得 R8 只做常量折叠时把它裁掉。
     *  本文件不写历史 scheme 字面量（check_brand / ratchet_scheme 都会红）。 */
    val LEGACY_SCHEMES: List<String> by lazy { injectedLegacy() }

    /** 认的 scheme 全集：本档在前（优先），其后同族与历史别名；去重保序 */
    val ACCEPTED_SCHEMES: List<String> get() = (listOf(SCHEME) + FAMILY + LEGACY_SCHEMES).distinct()

    /** 生成侧用的规范写法（Core 只按本档 scheme 生成新链接）：`<scheme>://join#` */
    fun prefix(scheme: String = SCHEME): String = "$scheme://join#"

    /** 构建期注入的历史别名 → 可用 scheme 表；字段是普通 String 常量（BuildConfig 由 gradle 生成，每个变体都有） */
    private fun injectedLegacy(): List<String> = runCatching {
        dev.yoli.pam.BuildConfig.LEGACY_URL_SCHEMES
    }.getOrNull().orEmpty()
        .split(',', ';', '|', ' ')
        .map { it.trim() }
        .filter { it.isNotEmpty() && SCHEME_RE.matches(it) }

    // 前面不能紧挨着别的 scheme 字符（否则 xfamiliar://join# 也会被认成 familiar）；`join` 后面允许 `/#` 与 `/?`（Windows 侧规范化出来的写法）
    private val reCache = java.util.concurrent.ConcurrentHashMap<String, Regex>()
    private fun re(schemes: Collection<String>): Regex {
        val list = schemes.map { it.trim() }.filter { it.isNotEmpty() && SCHEME_RE.matches(it) }.distinct()
        val key = list.joinToString("|")
        return reCache.getOrPut(key) {
            // 长的排前面：同族 scheme 互为前缀（familiar / familiar-gov），先试长的少一次回溯
            val alt = (list.ifEmpty { listOf(SCHEME) }).sortedByDescending { it.length }.joinToString("|") { Regex.escape(it) }
            Regex("(?<![A-Za-z0-9+.-])(?:$alt)://join/?\\??#([A-Za-z0-9_-]+=*)")
        }
    }

    /** 网页写法：`<https_entry>#join=<b64u>`（`#` 后面是 `join=`；地址部分不带空白和锚点） */
    private val webRe = Regex("(?<![A-Za-z0-9+.-])https?://[^\\s#]+#join=([A-Za-z0-9_-]+=*)")

    /** 像不像一条 join 链接（任意 scheme / 网页写法）；配合 [find] 用来区分「剪贴板里没有链接」与「有链接但不是本版本认的」 */
    private val shapeRe = Regex("(?<![A-Za-z0-9+.-])(?:[A-Za-z][A-Za-z0-9+.-]{1,31}://join/?\\??#|https?://[^\\s#]+#join=)")
    fun looksLikeJoinLink(text: CharSequence?): Boolean = text != null && shapeRe.containsMatchIn(text)

    /** join 深链（点开链接、不是用户在分流页里主动粘贴）只在这台设备还没登录、或被移除后要重新加入时处理：
     *  已登录的设备点开别人的链接，不能改写会话，也不能把一次性令牌留在本机等下次退出登录时自动加入。 */
    fun deepLinkAllowed(hasSession: Boolean, removed: Boolean): Boolean = !hasSession || removed

    /** 未登录时收到深链，分流页该不该自己翻到「添加这台设备」页让人看到进度 / 失败原因：有一次加入在进行（或刚失败 / 链接不对）、人还在选择页上 */
    fun opensJoinPage(progress: JoinProgress, error: String?, onChoose: Boolean): Boolean =
        onChoose && (progress != JoinProgress.Idle || error != null)

    /** 点开 join 深链该做什么：能加入就交给 Graph.join（未登录或被移除后）；已登录不动会话只提示「这台设备已经在用 Familiar 了」；链接本身不对提示「不是加入链接」。
     *  顺序：先看这台设备能不能加（已登录的不管链接对错都只提示一句，不去解析别人的一次性令牌），再看链接 */
    enum class DeepLink { Join, AlreadyIn, BadLink }

    fun deepLinkAction(hasSession: Boolean, removed: Boolean, link: String?): DeepLink =
        deepLinkAction(hasSession, removed, link, ACCEPTED_SCHEMES)

    /** 只认这一档（单测 / 明确要按另一变体解析时用）：不叠加别名 */
    fun deepLinkAction(hasSession: Boolean, removed: Boolean, link: String?, scheme: String): DeepLink =
        deepLinkAction(hasSession, removed, link, listOf(scheme))

    fun deepLinkAction(hasSession: Boolean, removed: Boolean, link: String?, schemes: Collection<String>): DeepLink = when {
        !deepLinkAllowed(hasSession, removed) -> DeepLink.AlreadyIn
        find(link, schemes)?.let { parse(it, schemes) } == null -> DeepLink.BadLink
        else -> DeepLink.Join
    }

    /** 从任意文字里找出链接（整条或夹在消息里）：本档 + 同族 + 构建期注入的历史别名 */
    fun find(text: CharSequence?): String? = find(text, ACCEPTED_SCHEMES)

    fun find(text: CharSequence?, scheme: String): String? = find(text, listOf(scheme))

    fun find(text: CharSequence?, schemes: Collection<String>): String? {
        if (text == null) return null
        // 深链写法优先（同一段文字里两种都有时，深链能直接交给系统接管）
        return re(schemes).find(text)?.value ?: webRe.find(text)?.value
    }

    /** 链接里的载荷（base64url 那一段）：两种写法取同一段；两边都不像返回 null */
    private fun payloadOf(link: String?, schemes: Collection<String>): String? {
        if (link == null) return null
        re(schemes).find(link)?.let { return it.groupValues[1] }
        return webRe.find(link)?.groupValues?.get(1)
    }

    private fun b64u(s: String): ByteArray? = runCatching {
        val b = s.trimEnd('=')
        java.util.Base64.getUrlDecoder().decode(b + "=".repeat((4 - b.length % 4) % 4))
    }.getOrNull()

    fun parse(link: String?): JoinInfo? = parse(link, ACCEPTED_SCHEMES)

    fun parse(link: String?, scheme: String): JoinInfo? = parse(link, listOf(scheme))

    fun parse(link: String?, schemes: Collection<String>): JoinInfo? {
        val raw = b64u(payloadOf(link, schemes) ?: return null) ?: return null
        val o = runCatching { Json.parseToJsonElement(String(raw, Charsets.UTF_8)) as? JsonObject }.getOrNull() ?: return null
        if ((o["v"] as? JsonPrimitive)?.intOrNull != 1) return null
        fun JsonObject.field(key: String) = (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.content?.takeIf { it.isNotBlank() }
        val token = o.field("t") ?: return null
        val pub = o.field("k") ?: return null
        if (b64u(pub)?.size != 32) return null  // 不用 AuthApi.pinOf（android.util.Base64，单测里是桩）
        val roster = (o["r"] as? JsonArray).orEmpty().mapNotNull { e ->
            val r = e as? JsonObject ?: return@mapNotNull null
            val url = r.field("url") ?: return@mapNotNull null
            val kind = r.field("kind")?.takeIf { it in AuthApi.ROUTE_KINDS } ?: AuthApi.urlKind(url) ?: "lan"
            AuthApi.normalize(url) to kind
        }.distinctBy { it.first }
        if (roster.isEmpty()) return null
        return JoinInfo(token, roster, pub, o.field("h").orEmpty(), shareCodeOf(o))
    }

    /**
     * 载荷里的可选 `s`（算力链接码）：只在认得出 FAMILIAR-… 的形状时才返回，认不出就当没带
     * （垃圾串不该被当成算力链接塞进待兑换暂存，确认框弹出来只会是一句「格式不对」）。
     * 形状的单一真相源是 [dev.yoli.pam.ui.ShareCode]（与剪贴板识别、分享页输入框同一套正则），这里不另写一份。
     */
    private fun shareCodeOf(o: JsonObject): String? {
        val raw = (o["s"] as? JsonPrimitive)?.takeIf { it.isString }?.content?.takeIf { it.isNotBlank() } ?: return null
        return dev.yoli.pam.ui.ShareCode.fromLink(raw)
    }

    /** 「一次配对同时挂上算力」的那一段（CONTRACT-1plusn §3.1）：链接里带了 `s` 就返回它，没带 / 认不出返回 null。
     *  调用方（[dev.yoli.pam.App.join]）拿到非空值就落进待兑换暂存，连上之后自动走算力确认，不再让用户手贴第二条链接。 */
    fun shareCodeIn(link: String?): String? = parse(link)?.shareCode
}

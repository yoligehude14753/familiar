// 共享算力（Figma「11 共享算力」，同 web pages/Models.tsx 的共享部分 + pages/ShareCompute.tsx + Chat.tsx 剪贴板提示）。
// 接收方（share_receive 模块）：添加模型来源选「共享算力」→ 算力链接 → models.share_redeem 预览对方名字和额度 → models.share_add 进使用顺序；
// 已加的共享来源详情页看额度、测试、删除（退出分享）。分享方（compute_share 模块）：设置 › 模型 › 分享我的算力，生成算力链接、复制邀请文字、踢人、撤销。
// 聊天页剪贴板提示：回到前台时看一眼剪贴板，是 FAMILIAR- 开头的算力链接就在输入框上方提示「添加」；同一条剪贴板只读一次（Android 12+ 每读一次弹一次系统提示）。
package dev.yoli.pam.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.os.Build
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.runtime.collectAsState
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.repeatOnLifecycle
import dev.yoli.pam.L
import dev.yoli.pam.R
import dev.yoli.pam.awaitClipboardFocus
import dev.yoli.pam.clipboardText
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import java.text.SimpleDateFormat
import java.util.Date

/** 聊天页剪贴板提示「添加」→ 设置 › 模型 › 添加模型来源（预填算力链接）；MainScaffold 提供 */
val LocalOpenSettings = staticCompositionLocalOf<(String) -> Unit> { {} }

/**
 * 新增用户可见文案的临时落位（BRIEF §3）：代码里先给中英两份，英文与 `strings.xml` 键由 WP-7 统一落盘。
 * 两种语言写在同一处，避免 global 包里冒中文（本包语言由渠道决定，见 L.kt）。
 */
internal fun bilingual(zh: String, en: String): String = if (L.locale().language == "en") en else zh

object ShareCode {
    /** 本体长度 / 分组（proto/codes.json：16 位 × 5 bit = 80 bit，4 位一组）；与 Core codes.BODY_LEN、web codes.generated 一致 */
    private const val BODY_LEN = 16
    private const val GROUP = 4
    /** 组间允许的分隔：空白 + 全部连字符变体（ASCII -、U+2010…U+2013、U+2212、U+FF0D 全角 －）。
     *  屏幕 / 转发文本里的连字符常常不是 ASCII（旧版网页把 - 换成 U+2011 显示，全角输入法打出来的是 U+FF0D），
     *  字符类与 web findCode、Windows share-code.ts、macOS FirstOpen.swift 逐字一致；
     *  U+2014（em dash 是破折号）与 U+FF0F（全角斜杠）故意不折。 */
    private const val SEP = "[\\s\\-\\u2010-\\u2013\\u2212\\uFF0D]*"
    /** 同一个字符类，逐个去掉时用（契约 4 第 4 条：整段输入去分隔符后数长度） */
    private val SEP_ONLY = Regex("[\\s\\-\\u2010-\\u2013\\u2212\\uFF0D]")
    /** 历史前缀（改名前的旧包发出去的算力链接）：本端随包发布、读不到 Core 的 pre_rename_identity.json，
     *  所以字面量只在这里出现一次（ops/ci/check_brand.py 的白名单为这一条 reason 放行；web / relay / site 三份由 ops/ci/gen_codes.py 生成） */
    val HISTORIC_PREFIXES: List<String> = listOf("PUSE")
    /** 前缀全集：当前前缀 + 历史前缀（长的先试，短的可能只是长的子串）；出口一律规范化成 FAMILIAR-XXXX-… */
    private val PREFIXES: List<String> = (listOf("FAMILIAR") + HISTORIC_PREFIXES).sortedByDescending { it.length }
    private val RE = Regex("(?:" + PREFIXES.joinToString("|") + ")" + SEP + "([0-9A-TV-Z]{4})" + SEP + "([0-9A-TV-Z]{4})" + SEP + "([0-9A-TV-Z]{4})" + SEP + "([0-9A-TV-Z]{4})", RegexOption.IGNORE_CASE)
    private const val PREFS = "pam.share"
    /** 算力链接落地页（site/public/s.html）：邀请文字里的链接，码跟在 # 后 */
    val SHARE_PAGE_URL: String get() = dev.yoli.pam.Endpoints.siteUrl("/s#")
    val DEAD = setOf("invalid_token", "revoked", "kicked", "expired")

    /** Crockford 折叠：口令字母表里没有 O / I / L，抄错的 O→0、I/L→1（输入宽容、输出规范）。
     *  折叠只有这一处真源（[find] 与 [bare] 共用）；顺序同 Core `codes.norm` 的 normalize 链与 web `normalizeCode`
     *  ——先把前缀剥掉再折，否则前缀里的 I / L 会被折成 1，历史前缀就再也剥不下来。 */
    private fun fold(s: String): String = s.uppercase().replace('O', '0').replace('I', '1').replace('L', '1')

    fun find(text: CharSequence?): String? {
        val m = RE.find(text ?: return null) ?: return null
        return "FAMILIAR-" + m.groupValues.drop(1).joinToString("-") { fold(it) }
    }
    /** 算力链接（familiar://share?code=… / https://familiar.yoliyoli.uk/s#FAMILIAR-…）里的码：先 % 解码再按 find 认；认不出（如 FAMILIAR-TEST-0000 不够 16 位）返回 null，调用方要给提示 */
    fun fromLink(link: String?): String? {
        val raw = link?.takeIf { it.isNotBlank() } ?: return null
        val decoded = try { java.net.URLDecoder.decode(raw, "UTF-8") } catch (e: Exception) { raw }
        return find(decoded) ?: find(raw)
    }
    /**
     * 契约 4 第 4 条（D11）：**整个输入框**那一段字去掉全部分隔符、折完 O→0 / I→1 / L→1 之后恰好 16 位、不是纯数字、
     * 且过 Crockford Base32 → 规范成 FAMILIAR-XXXX-XXXX-XXXX-XXXX；其余返回 null。判纯数字用的是**折叠后**的本体。
     * 只认「整段文本」，不扫夹在话里的裸本体——那是 [find] 的自由文本扫描，契约明令不放宽（剪贴板里别人的 16 位订单号不能被当口令）。
     * 识别顺序由调用方保证：加入链接 → 带前缀的口令/链接 → 纯 URL → 本函数。
     */
    fun bare(text: CharSequence?): String? {
        // 折叠在前：先去分隔、再折 O→0 / I→1 / L→1，最后才判长度与文法（同 Core `codes.norm` 的 normalize 链、macOS FirstOpen.bareCode）。
        // 顺序反了（先判纯数字、后折叠）会让 OOOO-OOOO-OOOO-OOOO 这类「折完就是 16 位纯数字」的输入从下一行漏过去，
        // 把一个手机号 / 订单号式的纯数字当成口令去兑换；折叠幂等，先折不会把真正的口令判坏。
        val body = fold(text?.toString()?.trim()?.replace(SEP_ONLY, "").orEmpty())
        if (body.length != BODY_LEN) return null
        if (body.all { it in '0'..'9' }) return null   // 折完仍是 16 位纯数字：更像手机号 / 订单号，不当口令
        if (!Regex("^[0-9A-TV-Z]{$BODY_LEN}$").matches(body)) return null
        return "FAMILIAR-" + body.chunked(GROUP).joinToString("-")
    }
    /** 输入框里有内容但认不出算力链接（如 abc123、FAMILIAR-AB12）：这时「兑换」是灰的，要在框下说明格式；空着不算 */
    fun badFormat(text: CharSequence?): Boolean = !text.isNullOrBlank() && find(text) == null && bare(text) == null
    fun short(code: String) = code.replace(Regex("^(FAMILIAR-\\w{4})-\\w{4}-\\w{4}-(\\w{4})$"), "$1-…-$2")
    private fun prefs(c: Context) = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    /** 已处理算力链接清单（最多 50 条，最新在前）：聊天页提示点过「添加」/ ×、「接受算力分享」确认框显示过、手动兑换成功的算力链接，之后都不再提示。
     *  新版存有序的 handled（换行分隔）；旧版的无序集合 seen 只读不写 */
    private fun handledList(c: Context): List<String> = prefs(c).getString("handled", null)?.split('\n')?.filter { it.isNotBlank() }.orEmpty()
    fun dismiss(c: Context, code: String) { prefs(c).edit().putString("handled", handledCodesPlus(handledList(c), code).joinToString("\n")).apply() }
    fun dismissed(c: Context, code: String) = code in handledList(c) || code in prefs(c).getStringSet("seen", emptySet()).orEmpty()
    /** 用户主动重新输入算力链接时允许再次确认；自动剪贴板识别仍沿用已处理清单。 */
    fun reopen(c: Context, code: String) {
        prefs(c).edit().putString("handled", handledList(c).filter { it != code }.joinToString("\n"))
            .putStringSet("seen", prefs(c).getStringSet("seen", emptySet()).orEmpty() - code).apply()
    }
    /** 换成自己的 Familiar 后（Graph.useOwnFamiliar）：最近处理过的那个算力链接移出清单交回来，新 Core 上再问一次要不要加 */
    fun reopenLast(c: Context): String? {
        val code = handledList(c).firstOrNull() ?: return null
        prefs(c).edit().putString("handled", handledList(c).drop(1).joinToString("\n"))
            .putStringSet("seen", prefs(c).getStringSet("seen", emptySet()).orEmpty() - code).apply()
        return code
    }
    /** 分享方链接里的码只返回一次：按 share_id 记在本机 */
    fun saveOwn(c: Context, shareId: String, code: String) { prefs(c).edit().putString("own:$shareId", code).apply() }
    fun own(c: Context, shareId: String): String? = prefs(c).getString("own:$shareId", null)?.substringBefore("\n") // 旧版存的是「码\n密码」

    /** 邀请链接里的分享人署名：…/s#FAMILIAR-…&from=<昵称>（同 web lib/shareCode.ts、macOS FirstOpen.sharer）。
     *  只在 # 后，不发给服务器；没校验，只给确认框标题用，兑换后以中继给的 label 为准 */
    private val FROM_RE = Regex("[#&?]from=([^&#\\s]{1,240})")
    fun findFrom(text: CharSequence?): String? {
        val raw = FROM_RE.find(text ?: return null)?.groupValues?.get(1) ?: return null
        val v = try { java.net.URLDecoder.decode(raw.replace("+", "%2B"), "UTF-8") } catch (e: Exception) { raw }
        return NamingLogic.clean(v.trim()).trim().ifEmpty { null }
    }
    /** 邀请链接：算力链接后带 &from=<署名>、&amt=<额度>（没有就不带），算力链接页据此写「Hi，你的朋友<署名>送了你 10M 的 token」 */
    fun link(code: String, from: String?, amt: String? = null): String {
        val f = from?.trim()?.takeIf { it.isNotEmpty() }?.let { NamingLogic.clean(it) }
        return SHARE_PAGE_URL + code + (f?.let { "&from=" + java.net.URLEncoder.encode(it, "UTF-8").replace("+", "%20") } ?: "") + (amt?.let { "&amt=$it" } ?: "")
    }
    /** 链接里的额度（同 web shareCode.inviteAmount）：总量「10M」、只有每天额度「d10M」、不限量「u」；看不出额度给 null */
    fun amt(mode: String?, lim: JsonObject?): String? {
        if (mode == "unlimited" || mode == "seat") return "u"
        lim?.long("total_tokens")?.takeIf { it > 0 }?.let { return mb(it) }
        return lim?.long("daily_tokens")?.takeIf { it > 0 }?.let { "d" + mb(it) }
    }
    /** 认出算力链接和署名就按算力链接记下（最多 20 条），确认框用 fromOf 取 */
    fun rememberFrom(c: Context, text: String?) {
        val code = fromLink(text) ?: return
        val from = findFrom(text) ?: findFrom(try { java.net.URLDecoder.decode(text, "UTF-8") } catch (e: Exception) { null }) ?: return
        val keep = prefs(c).getString("from", null)?.split('\n')?.filter { it.isNotBlank() && !it.startsWith("$code\t") }.orEmpty()
        prefs(c).edit().putString("from", (listOf("$code\t$from") + keep).take(20).joinToString("\n")).apply()
    }
    fun fromOf(c: Context, code: String?): String? = code?.let { k ->
        prefs(c).getString("from", null)?.split('\n')?.firstOrNull { it.startsWith("$k\t") }?.substringAfter('\t')?.ifBlank { null }
    }

    /** token 数：中英文都写 41K / 10M / 10B（用户 11-12：额度一律写 token 数，不写「万 / 亿」，同 web fmtTokens） */
    fun tokens(n: Long?): String {
        if (n == null) return tr(R.string.shr_usage_pending)
        fun f(x: Double) = if (x % 1.0 == 0.0) x.toLong().toString() else "%.1f".format(java.util.Locale.ROOT, x)
        return when { n >= 1_000_000_000L -> f(n / 1e9) + "B"; n >= 1_000_000 -> f(n / 1e6) + "M"; n >= 1_000 -> f(n / 1e3) + "K"; else -> n.toString() }
    }
    /** 分享额度的单位只有 M（百万）和 B（十亿），中英文一样写（同 web fmtMB）：10M、100M、10B */
    fun mb(n: Long): String {
        fun f(x: Double) = if (x % 1.0 == 0.0) x.toLong().toString() else "%.1f".format(java.util.Locale.ROOT, x)
        return if (n >= 1_000_000_000L) f(n / 1e9) + "B" else if (n >= 1_000_000L) f(n / 1e6) + "M" else tokens(n)  // 不到 100 万的小额度不写成「0M」
    }
    /** 自定义额度：数字 + M/B（大小写都行，不写单位按 M）；不合法或 ≤0 回 null */
    fun parseMB(text: String): Long? {
        val m = Regex("^\\s*(\\d+(?:\\.\\d+)?)\\s*([mMbB]?)\\s*$").find(text) ?: return null
        val n = m.groupValues[1].toDouble() * (if (m.groupValues[2].equals("b", true)) 1e9 else 1e6)
        return n.toLong().takeIf { it > 0 }
    }
    fun date(sec: Long): String = SimpleDateFormat("MM-dd HH:mm", L.locale()).format(Date(sec * 1000))

    // 列表和兑换预览共用。旧版没给余额时，分别扣除整份分享和本设备的用量，以更小的余额为准。
    data class DailyQuota(val cap: Long?, val left: Long?)
    fun dailyQuota(s: JsonObject): DailyQuota {
        val limits = s.obj("limits")
        val device = limits?.long("per_device_daily_tokens")?.takeIf { it > 0 }
        val shared = (limits?.long("daily_tokens") ?: s.long("daily_tokens"))?.takeIf { it > 0 }
        val cap = s.long("today_cap") ?: listOfNotNull(shared, device).minOrNull()
        s.long("today_left")?.let { return DailyQuota(cap, it.coerceAtLeast(0)) }
        if (s.str("state") in setOf("daily_limit", "device_daily_limit")) return DailyQuota(cap, 0)
        val used = s.obj("usage")?.long("today") ?: s.long("today_tokens")
        val deviceUsed = s.obj("device_usage")?.long("today")
        val sharedCap = shared ?: cap?.takeIf { device == null }
        val balances = listOfNotNull(
            sharedCap?.let { limit -> used?.let { limit - it } },
            device?.let { limit -> deviceUsed?.let { limit - it } },
        )
        val left = when {
            balances.any { it <= 0 } -> 0L
            sharedCap != null && used == null || device != null && deviceUsed == null -> null
            else -> balances.minOrNull()
        }
        return DailyQuota(cap, left)
    }
    /** 模型页入口和分享页共用的状态（share.list.status.state，bugs-0.3.9.1 M14：入口写「未开启」、分享页写「已连接」）；
     *  旧 Core 没给时按同一规则推：no_relay 没配中继 | offline 没连上 | idle 连上了、没有进行中的分享 | active。同 web shareStatus */
    fun state(given: String?, configured: Boolean?, connected: Boolean?, activeShares: Int): String = given?.takeIf { it.isNotBlank() } ?: when {
        configured == false -> "no_relay"; connected == false -> "offline"; activeShares > 0 -> "active"; else -> "idle"
    }
}

/** owner_limit 有两种：这份分享剩的不够这次请求 / 分享方那边并发满（同 web stateChip）。按 Core 给的 state_code 区分
 *  （owner_quota_short = 剩余额度不够这次请求）；不读 state_msg 里的中文。旧 Core 没给 state_code 就按 state（落到通用 owner_limit 文案）。 */
internal fun stateLabelRes(st: String?, code: String? = null): Int = when (code?.takeIf { it.isNotBlank() } ?: st) {
    "daily_limit", "device_daily_limit" -> R.string.shr_st_daily
    "total_limit" -> R.string.shr_st_total
    "owner_offline" -> R.string.shr_st_offline
    "relay_down" -> R.string.shr_st_relay_down
    "owner_quota_short" -> R.string.shr_st_quota_short
    "owner_limit" -> R.string.shr_st_owner_limit
    "revoked" -> R.string.shr_st_revoked
    "kicked" -> R.string.shr_st_kicked
    "expired" -> R.string.shr_st_expired
    else -> R.string.shr_st_invalid
}
internal fun stateLabel(st: String?, code: String? = null): String = tr(stateLabelRes(st, code))

/** 分享方自己的一份分享不在进行中时写什么：已过期 / 已停止 */
internal fun stoppedLabel(status: String?): String = tr(if (status == "expired") R.string.shr_st_expired else R.string.shr_st_stopped)

/** 使用顺序列表里共享来源那一行的副标（S0 / S0b） */
fun shareSub(s: JsonObject): String {
    val st = s.str("state")
    if (st == "daily_limit" || st == "device_daily_limit") return tr(R.string.shr_reset_tomorrow)
    val (cap, left) = ShareCode.dailyQuota(s)
    val quota = when {
        left != null && cap != null -> tr(R.string.shr_left_fmt, ShareCode.tokens(left), ShareCode.tokens(cap))
        left != null -> tr(R.string.shr_left_only_fmt, ShareCode.tokens(left))
        cap != null -> tr(R.string.shr_daily_tokens_fmt, ShareCode.tokens(cap))
        else -> null
    }
    return listOfNotNull(s.str("model")?.ifBlank { null }, quota,
        s.long("expires_at")?.takeIf { it > 0 }?.let { tr(R.string.shr_exp_fmt, ShareCode.date(it).take(5)) }).joinToString(" · ")
}

@Composable
private fun ReceivedQuota(s: JsonObject) {
    val (cap, left) = ShareCode.dailyQuota(s)
    when {
        left != null -> Kv(tr(R.string.shr_today_left), if (cap == null) ShareCode.tokens(left)
            else tr(R.string.shr_of_fmt, ShareCode.tokens(left), ShareCode.tokens(cap)))
        cap != null -> Kv(tr(R.string.shr_per_day), ShareCode.tokens(cap))
        else -> Kv(tr(R.string.shr_per_day), tr(R.string.shr_unlimited))
    }
    s.obj("limits")?.long("total_tokens")?.let { total ->
        val used = s.obj("usage")?.long("total") ?: s.long("total_left")?.let { (total - it).coerceAtLeast(0) }
        Div()
        Kv(tr(R.string.shr_total), if (used == null) ShareCode.tokens(total)
            else tr(R.string.shr_used_of_fmt, ShareCode.tokens(used), ShareCode.tokens(total)))
    }
}

/** 行标题后的标签：「共享算力」+ 状态 */
@Composable
fun ShareBadges(s: JsonObject) {
    Badge(tr(R.string.shr_shared), Muse.fill, Muse.textSecondary)
    s.str("state")?.let { st -> if (st in ShareCode.DEAD) Badge(stateLabel(st, s.str("state_code")), Muse.destructiveFill, Muse.destructive) else Badge(stateLabel(st, s.str("state_code")), Muse.warnFill, Muse.warn) }
}

@Composable
private fun Badge(text: String, bg: androidx.compose.ui.graphics.Color, fg: androidx.compose.ui.graphics.Color) {
    Spacer(Modifier.width(6.dp))
    Text(text, style = MuseType.caption.copy(color = fg), maxLines = 1, modifier = Modifier.background(bg, RoundedCornerShape(8.dp)).padding(horizontal = 8.dp, vertical = 1.dp))
}

@Composable
private fun Kv(k: String, v: String) {
    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(k, style = MuseType.body, modifier = Modifier.weight(1f)); Text(v, style = MuseType.caption.copy(color = Muse.textSecondary))
    }
}

@Composable
private fun Rows(content: @Composable () -> Unit) { MuseCard(padding = PaddingValues(0.dp)) { content() } }
@Composable
private fun Div() = HorizontalDivider(color = Muse.divider, thickness = 1.dp)
@Composable
private fun Section(text: String, top: Boolean = true) = Text(text, style = MuseType.section, modifier = Modifier.padding(top = if (top) 16.dp else 0.dp, bottom = 8.dp))
@Composable
private fun Caption(text: String, color: androidx.compose.ui.graphics.Color = Muse.textTertiary) = Text(text, style = MuseType.caption.copy(color = color), modifier = Modifier.padding(top = 8.dp))

/** 头像字：中文名取最后一个字（老王→王），拉丁名取首字母（Yuki→Y）——Figma「11 共享算力」 */
internal fun avatarChar(name: String): String {
    val cps = name.trim().codePoints().toArray()
    if (cps.isEmpty()) return "?"
    val han = cps.lastOrNull { Character.UnicodeScript.of(it) == Character.UnicodeScript.HAN }
    return if (han != null) String(Character.toChars(han)) else String(Character.toChars(cps[0])).uppercase()
}

@Composable
private fun Avatar(ch: String, large: Boolean = false) {
    Box(Modifier.size(if (large) 40.dp else 32.dp).background(Muse.fill, CircleShape), contentAlignment = Alignment.Center) {
        Text(avatarChar(ch), style = (if (large) MuseType.groupTitle else MuseType.cardTitle))
    }
}

@Composable
private fun PrimaryBtn(text: String, enabled: Boolean = true, modifier: Modifier = Modifier.fillMaxWidth(), onClick: () -> Unit) =
    Button(onClick, enabled = enabled, modifier = modifier, colors = ButtonDefaults.buttonColors(containerColor = Muse.text, contentColor = Muse.bg)) { Text(text) }

private fun hint(code: String?) = when (code) {
    "redeemers_full" -> tr(R.string.shr_h_full); "wrong_code" -> tr(R.string.shr_h_wrong); "revoked", "expired" -> tr(R.string.shr_h_new)
    "kicked" -> tr(R.string.shr_h_kicked); "pending" -> tr(R.string.shr_h_pending); "owner_offline" -> tr(R.string.shr_h_offline); "rate_limited" -> tr(R.string.shr_h_rate); "bad_code" -> tr(R.string.shr_h_bad); "no_relay" -> tr(R.string.shr_h_no_relay)
    "timeout" -> tr(R.string.shr_h_timeout); "unreachable" -> tr(R.string.shr_h_unreachable); "relay_down" -> tr(R.string.shr_h_relay_down)
    "owner_timeout" -> tr(R.string.shr_h_owner_timeout); "offline", "disconnected" -> tr(R.string.shr_h_link)
    "clock" -> tr(R.string.shr_h_clock)
    "daily_limit", "device_daily_limit", "total_limit", "owner_limit", "invalid_token" -> stateLabel(code)
    "not_allowed" -> tr(R.string.shr_h_not_allowed)
    else -> tr(R.string.shr_redeem_failed)
}

/** 共享中继地址（share.relay.get / set，同 web components/ShareRelay.tsx）：没设置时分享方和兑换方都默认用默认通道（source=default），不用「采用」、没有确认框；
 *  可直接填自己的地址（写进 Core 的 familiar.env 同一行），「恢复默认」删掉这一行回默认通道。 */
@Composable
fun ShareRelayCard(need: Boolean = false) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader { g.client.request("share.relay.get") }
    ReloadOn(l, "models.updated", "share.updated")
    val d = l.data ?: return
    val cur = d.str("current").orEmpty()
    val src = d.str("source").orEmpty()
    val saved = if (src == "file") d.str("user").orEmpty() else ""
    var url by remember(saved) { mutableStateOf(saved) }
    var busy by remember { mutableStateOf(false) }
    fun host(u: String) = u.substringBefore(' ').removePrefix("https://").removePrefix("http://")
    fun save(u: String) = scope.launch {
        busy = true
        runCatching { g.client.request("share.relay.set", jsonOf("url" to u)) }
            .onSuccess { l.data = it; snack.show(if (u.isBlank()) tr(R.string.shr_relay_cleared) else tr(R.string.shr_relay_done_fmt, host(u))) }
            .onFailure { snack.show(userMessage(it)) }
        busy = false
    }
    Section(tr(R.string.shr_relay_section))
    if (need && cur.isEmpty()) Text(tr(R.string.shr_relay_need), style = MuseType.caption.copy(color = Muse.destructive), modifier = Modifier.padding(bottom = 8.dp))
    Rows {
        val note = if (src == "default" && cur.isNotEmpty()) " · " + tr(R.string.shr_relay_default) else ""
        Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp)) {
            Text(tr(R.string.shr_relay_current), style = MuseType.body)
            Text((if (cur.isEmpty()) tr(R.string.shr_relay_unset) else host(cur)) + note, style = MuseType.caption)
        }
    }
    run {
        OutlinedTextField(url, { url = it }, modifier = Modifier.fillMaxWidth().padding(top = 10.dp), singleLine = true,
            label = { Text(tr(R.string.shr_relay_input)) }, placeholder = { Text("https://…", color = Muse.textTertiary) },
            keyboardOptions = KeyboardOptions(keyboardType = androidx.compose.ui.text.input.KeyboardType.Uri, autoCorrectEnabled = false))
        val changed = url.trim() != saved
        if (changed || src == "file") Row(Modifier.fillMaxWidth().padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End)) {
            if (src == "file") OutlinedButton({ save("") }, enabled = !busy) { Text(tr(R.string.shr_relay_clear), color = Muse.text) }
            PrimaryBtn(tr(R.string.shr_relay_save), !busy && changed && url.isNotBlank(), Modifier) { save(url.trim()) }
        }
    }
}

/** R1–R3：算力链接兑换 → 看对方额度 → 加入使用顺序；ready=false（没配中继）时先在上面引导设中继，兑换键灰掉 */
@Composable
fun ShareRedeemForm(prefill: String?, onDone: () -> Unit, ready: Boolean = true, myId: String? = null) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var code by rememberSaveable { mutableStateOf(prefill.orEmpty()) }
    var busy by remember { mutableStateOf<String?>(null) }
    var res by remember { mutableStateOf<JsonObject?>(null) }
    // 契约 4 第 4 条（D11）：整个输入框是 16 位裸本体也认；带前缀的口令 / 链接仍先由 find 认（剪贴板自由文本扫描不放宽）
    val norm = ShareCode.find(code) ?: ShareCode.bare(code)
    // 框下那一行：认不出格式时说清长什么样；整段 16 位裸本体认出来时说一句会按完整口令兑换
    val support: String? = when {
        ShareCode.badFormat(code) -> tr(R.string.shr_h_bad)
        norm != null && ShareCode.find(code) == null -> tr(R.string.shr_code_recognized)
        else -> null
    }
    fun redeem() = scope.launch {
        busy = "redeem"; res = null
        val p = mutableListOf<Pair<String, Any?>>("code" to norm, "name" to "Android")
        // 请求本身没回来（等太久、断线）也写进下面的失败卡、按钮变「再试一次」：以前只弹一下提示，按钮转一圈恢复原样，看不出差哪一步
        runCatching { g.client.request("models.share_redeem", jsonOf(*p.toTypedArray())) }.onSuccess { res = it }.onFailure { e ->
            val c = (e as? dev.yoli.pam.net.RpcException)?.code ?: "internal"
            res = jsonOf("ok" to false, "code" to c)
        }
        busy = null
    }
    val r = res
    if (!ready) ShareRelayCard(need = true)
    // Figma R2：兑换成功后算力链接栏留在上面，下面接「对方的分享」
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        OutlinedTextField(code, { code = it; res = null }, modifier = Modifier.fillMaxWidth(), singleLine = true,
            label = { Text(tr(R.string.shr_code)) }, placeholder = { Text("FAMILIAR-XXXX-XXXX-XXXX-XXXX", color = Muse.textTertiary) },
            textStyle = MuseType.body.copy(fontWeight = FontWeight.Medium),
            trailingIcon = { TextButton({
                val clip = ctx.clipboardText()
                (ShareCode.find(clip) ?: ShareCode.bare(clip))?.let { code = it; res = null } ?: snack.show(tr(R.string.shr_no_clip))
            }) { Text(tr(R.string.shr_paste), color = Muse.link) } },
            // 格式不对时兑换键在本地就灰了，走不到 Core 的 bad_code：直接在框下说算力链接长什么样（空着不提示）
            supportingText = if (support != null) ({ Text(support, style = MuseType.caption) }) else null,
            keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Characters, autoCorrectEnabled = false))
    }
    if (r != null && r.bool("ok") == true) {
        val lim = r.obj("limits") ?: JsonObject(emptyMap())
        val label = r.str("label")?.ifBlank { null } ?: tr(R.string.shr_shared)
        val model = (r["models"] as? kotlinx.serialization.json.JsonArray)?.firstOrNull()?.let { (it as? kotlinx.serialization.json.JsonPrimitive)?.content }
        Section(tr(R.string.shr_theirs))
        Rows {
            Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                Avatar(label, large = true)
                Column(Modifier.padding(start = 12.dp)) {
                    Text(label, style = MuseType.cardTitle)
                    Text((model?.let { tr(R.string.shr_gives_fmt, it) } ?: tr(R.string.shr_gives_default)) + tr(R.string.shr_their_machine), style = MuseType.caption)
                }
            }
            Div(); ReceivedQuota(r)
            Div(); Kv(tr(R.string.shr_expires), lim.long("expires_at")?.takeIf { it > 0 }?.let {
                val days = maxOf(0L, (it - System.currentTimeMillis() / 1000 + 86399) / 86400).toInt()
                tr(R.string.shr_until_left_fmt, ShareCode.date(it), days)
            } ?: tr(R.string.shr_forever))
            lim.long("concurrency")?.let { Div(); Kv(tr(R.string.shr_conc), tr(R.string.shr_upto_fmt, it.toInt())) }
        }
        Caption(if (r.str("replaces") != null) tr(R.string.shr_replace_hint) else tr(R.string.shr_add_hint))
        Caption(tr(R.string.shr_idle_note))
        Box(Modifier.padding(top = 16.dp)) {
            PrimaryBtn(tr(R.string.shr_add), busy == null) {
                scope.launch {
                    busy = "add"
                    runCatching { g.client.request("models.share_add", jsonOf("pending_id" to r.str("pending_id"))) }
                        .onSuccess { norm?.let { ShareCode.dismiss(ctx, it) }; snack.show(tr(R.string.shr_added)); onDone() }
                        .onFailure { snack.show(userMessage(it)); busy = null }
                }
            }
        }
        return
    }
    if (r != null) {
        MuseCard(modifier = Modifier.padding(top = 12.dp)) {
            val pending = r.str("code") == "pending"  // 分享方开了「要我同意」：Core 在后台等，同意后自动加入
            Text(hint(r.str("code")),
                style = MuseType.body.copy(color = if (pending) Muse.text else Muse.destructive, fontWeight = FontWeight.Medium))
        }
    } else Caption(tr(R.string.shr_redeem_hint))
    // 「我的分享号」（同 Web）：对方要用「指定的人」分享给你时填这个；只代表这台设备
    myId?.takeIf { it.isNotBlank() }?.let { id ->
        val pretty = id.chunked(4).joinToString("-")
        Section(tr(R.string.shr_my_id))
        Rows {
            Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(pretty, style = MuseType.body.copy(fontWeight = FontWeight.Medium))
                    Text(tr(R.string.shr_my_id_hint), style = MuseType.caption)
                }
                TextButton({ (ctx.getSystemService(android.content.Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager).setPrimaryClip(android.content.ClipData.newPlainText("Familiar", pretty)); snack.show(tr(R.string.copied_short)) }) {
                    Text(tr(R.string.copy), color = Muse.link)
                }
            }
        }
    }
    Box(Modifier.padding(top = 16.dp)) {
        PrimaryBtn(when { busy == "redeem" -> tr(R.string.shr_redeeming); r != null -> tr(R.string.shr_retry); else -> tr(R.string.shr_redeem) }, ready && norm != null && busy == null) { redeem() }
    }
    if (ready) ShareRelayCard()
}

/** 已加的共享来源：额度、测试、重新输算力链接、删除 */
@Composable
fun ShareDetail(s: JsonObject, onReenter: () -> Unit, onBack: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val id = s.str("id").orEmpty()
    var busy by remember { mutableStateOf<String?>(null) }
    var test by remember { mutableStateOf<JsonObject?>(null) }
    var askRemove by remember { mutableStateOf(false) }
    val st = s.str("state")
    val dead = st != null && st in ShareCode.DEAD
    val lim = s.obj("limits") ?: JsonObject(emptyMap())
    if (st != null) MuseCard(modifier = Modifier.padding(bottom = 8.dp)) {
        Text(stateLabel(st, s.str("state_code")), style = MuseType.body.copy(color = if (dead) Muse.destructive else Muse.warn, fontWeight = FontWeight.Medium))
        if (st == "daily_limit" || st == "device_daily_limit")
            Text(tr(R.string.shr_reset_tomorrow), style = MuseType.caption, modifier = Modifier.padding(top = 2.dp))
    }
    Section(tr(R.string.shr_theirs), top = st != null)
    Rows {
        Kv(tr(R.string.shr_model), s.str("model")?.ifBlank { null } ?: tr(R.string.shr_default_model)); Div()
        ReceivedQuota(s); Div()
        Kv(tr(R.string.shr_expires), s.long("expires_at")?.takeIf { it > 0 }?.let { tr(R.string.shr_until_fmt, ShareCode.date(it)) } ?: tr(R.string.shr_forever))
        lim.long("concurrency")?.let { Div(); Kv(tr(R.string.shr_conc), tr(R.string.shr_upto_fmt, it.toInt())) }
        s.bool("owner_online")?.let { Div(); Kv(tr(R.string.shr_owner), if (it) tr(R.string.shr_online) else tr(R.string.shr_offline)) }
    }
    test?.objs("checks")?.firstOrNull()?.let { ck ->
        MuseCard(modifier = Modifier.padding(top = 10.dp)) {
            val ok = ck.bool("ok") == true
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(if (ok) "✓" else "✕", style = MuseType.cardTitle.copy(color = if (ok) Muse.success else Muse.destructive), modifier = Modifier.width(24.dp))
                Text(tr(R.string.shr_reply), style = MuseType.body, modifier = Modifier.weight(1f))
                Text("%.1f s".format((ck.long("ms") ?: 0) / 1000.0), style = MuseType.caption)
            }
            if (!ok) Text(tr(EngineChecks.errorRes(ck.str("error_kind"))), style = MuseType.caption.copy(color = Muse.destructive))
        }
    }
    Row(Modifier.fillMaxWidth().padding(top = 16.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        if (st == "invalid_token") PrimaryBtn(tr(R.string.shr_reenter)) { onReenter() }
        else if (dead) Caption(tr(R.string.shr_dead_hint))  // 被撤销 / 移出 / 过期：重新输同一个算力链接也没用
        else {
            OutlinedButton({ scope.launch { busy = "refresh"; runCatching { g.client.request("models.share_quota", jsonOf("id" to id)) }.onFailure { snack.show(userMessage(it)) }; busy = null } },
                enabled = busy == null, modifier = Modifier.weight(1f)) { Text(if (busy == "refresh") tr(R.string.shr_refreshing) else tr(R.string.shr_refresh)) }
            PrimaryBtn(if (busy == "test") tr(R.string.shr_testing) else tr(R.string.shr_test), busy == null, Modifier.weight(1f)) {
                scope.launch { busy = "test"; test = null; runCatching { g.client.request("models.test", jsonOf("id" to id), timeoutMs = 300_000) }.onSuccess { test = it }.onFailure { snack.show(userMessage(it)) }; busy = null }
            }
        }
    }
    MuseCard(modifier = Modifier.padding(top = 16.dp), padding = PaddingValues(0.dp)) {
        Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable { askRemove = true }.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(tr(R.string.shr_remove), style = MuseType.body.copy(color = Muse.destructive))
        }
    }
    if (askRemove) AlertDialog(
        onDismissRequest = { askRemove = false },
        title = { Text(tr(R.string.shr_remove_title_fmt, s.str("name").orEmpty())) },
        text = { Text(if (dead) tr(R.string.shr_remove_dead_body) else tr(R.string.shr_remove_body)) },
        dismissButton = { TextButton({ askRemove = false }) { Text(tr(R.string.cancel)) } },
        confirmButton = {
            TextButton({
                askRemove = false
                scope.launch { runCatching { g.client.request("models.remove", jsonOf("id" to id)) }.onSuccess { onBack() }.onFailure { snack.show(userMessage(it)) } }
            }) { Text(tr(R.string.mdl_delete), color = Muse.destructive) }
        },
    )
}

/** 模型列表底部「分享」分组（compute_share 模块开着才显示） */
@Composable
fun ShareEntry(onOpen: (String) -> Unit) {
    if (!LocalModules.current.isOn("compute_share") || LocalModules.current.table["compute_share"] == null) return
    val g = LocalGraph.current
    val l = rememberLoader { g.client.request("share.list") }
    ReloadOn(l, "share.updated")
    val act = l.data?.objs("shares")?.firstOrNull { it.str("status") == "active" }
    val relay = l.data?.obj("relay")
    val st = ShareCode.state(l.data?.obj("status")?.str("state"), relay?.bool("configured"), relay?.bool("connected"), l.data?.objs("shares")?.count { it.str("status") == "active" } ?: 0)
    val acts = l.data?.objs("shares").orEmpty().filter { it.str("status") == "active" }
    val sub = if (l.data == null) "" else if (act == null || st != "active") when (st) {
        "no_relay" -> tr(R.string.shr_svc_none); "offline" -> tr(R.string.shr_svc_down); else -> tr(R.string.shr_svc_idle)
    } else if (acts.size > 1) {
        val counts = acts.mapNotNull { it.long("today_tokens") }
        listOfNotNull(tr(R.string.shr_n_active_fmt, acts.size),
            if (counts.size == acts.size) tr(R.string.shr_today_used_fmt, ShareCode.tokens(counts.sum())) else null).joinToString(" · ")
    } else {
        val lim = act.obj("limits"); val max = lim?.long("max_members") ?: lim?.long("max_redeemers"); val n = (act.long("members") ?: 0).toInt()
        listOf(tr(R.string.shr_on), max?.let { tr(R.string.shr_people_fmt, n, it.toInt()) } ?: tr(R.string.shr_people_n_fmt, n), tr(R.string.shr_today_used_fmt, ShareCode.tokens(act.long("today_tokens")))).joinToString(" · ")
    }
    Section(tr(R.string.shr_section))
    Rows {
        Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).clickable { onOpen("share") }.padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Icon(FamiliarIcons.share, null, Modifier.size(20.dp), tint = Muse.textSecondary)
            Column(Modifier.weight(1f).padding(start = 12.dp)) { Text(tr(R.string.shr_title), style = MuseType.body); Text(sub, style = MuseType.caption) }
            Icon(FamiliarIcons.chev, null, Modifier.size(16.dp), tint = Muse.textTertiary)
        }
    }
}

// ---------- 分享方 ----------
// 两种分法（FAMILIAR-并发与算力共享策略 11-11）：按 token 分起步 10M / 100M / 10B 或自定义，每天上限可选；不限量只定并发，1 到本机名额的一半
private val DAILY = listOf(0L, 10_000_000L, 100_000_000L, 1_000_000_000L)
private val TOTAL = listOf(10_000_000L, 100_000_000L, 10_000_000_000L)
private const val CUSTOM = -1L
/** 不限量最多给几个并发：share.list 的 host.unlimited_max_concurrency，拿不到按 1 */
/** 两种方式的并发都只能选 1 到这台机器名额的一半（Core host.max_concurrency；旧 Core 只给 unlimited_max_concurrency），同 Web */
private fun unlCap(host: JsonObject?) = maxOf(1, (host?.long("max_concurrency") ?: host?.long("unlimited_max_concurrency") ?: 1L).toInt())
/** 生成算力链接表单的默认值（纯函数）：share.list 晚回来时，用户已经选过的并发不被默认值覆盖 */
internal object ShareDefaults {
    fun concDefault(mode: String, cap: Int): Int = if (mode == "unlimited") 1 else minOf(3, cap)
    fun concAfterList(picked: Boolean, current: Int, mode: String, cap: Int): Int = if (picked) current else concDefault(mode, cap)
}
/** 人数上限（公开算力链接的最多几人、指定的人名单），Core 给的为准，Web / Android / Core 三处一致 */
private fun maxPeople(host: JsonObject?) = (host?.long("max_members") ?: 10L).toInt()
private val PEOPLE = listOf(1, 3, 5, 10)
// 默认值和选项同 Web（ShareCompute.tsx）：到期不设 / 7 / 30 / 90 天，最多 5 人，并发 min(3, 上限)
private val DAYS = listOf(0 to R.string.shr_forever, 7 to R.string.shr_d7, 30 to R.string.shr_d30, 90 to R.string.shr_d90)
/** 分享号：16 位 base32（小写字母和 2–7），可带 - 和空格（同 Web normId、Core DEVICE_RE） */
internal fun normShareId(s: String): String? = s.lowercase().replace(Regex("[\\s-]"), "").takeIf { Regex("^[a-z2-7]{16}$").matches(it) }
private const val DAY = 86_400L

/** key = "share" 分享列表（生效中的每份一行 + 已停止的）；"share:new" 生成算力链接；"share:<share_id>" 一份分享的详情。
 *  和网页一样可以同时有多份分享（S24）：网页建的、手机建的都在这里看、改、停 */
@Composable
fun SharePage(key: String, onOpen: (String) -> Unit, onBack: () -> Unit) {
    if (LocalModules.current.isOff("compute_share") || (LocalModules.current.known && LocalModules.current.table["compute_share"] == null)) { Placeholder(tr(R.string.shr_off_module)); return }
    val g = LocalGraph.current
    // 生成页不用等分享列表：以前点开关 / 按钮后要等 share.list 回来才出页面，慢网下像没点到（S28）
    if (key == "share:new") { ShareGenerate { id -> if (id != null) onOpen("share:$id") else onBack() }; return }
    val l = rememberLoader { g.client.request("share.list") }
    ReloadOn(l, "share.updated")
    val d = l.data
    if (d == null) { if (l.error != null) Placeholder(l.error ?: "") else LoadingDots(); return }
    val shares = d.objs("shares")
    val relay = d.obj("relay")
    when {
        key.startsWith("share:") -> shares.firstOrNull { it.str("share_id") == key.removePrefix("share:") }?.let { ShareActive(it, relay, d.obj("host"), onBack) } ?: run {
            LaunchedEffect(key) { l.reload() } // 刚生成的那份：列表是生成前拉的，再拉一次
            if (l.loading) LoadingDots() else Placeholder(tr(R.string.shr_gone))
        }
        shares.isEmpty() -> { ShareOff { onOpen("share:new") }; ShareRelayCard(need = relay?.bool("configured") == false) }
        else -> ShareList(shares, relay, d.obj("host"), onOpen)
    }
}

@Composable
private fun ShareList(shares: List<JsonObject>, relay: JsonObject?, host: JsonObject?, onOpen: (String) -> Unit) {
    val act = shares.filter { it.str("status") == "active" }
    val stopped = shares.filter { it.str("status") != "active" }
    if (host?.bool("model_ready") == false) Caption(tr(R.string.shr_no_model), Muse.destructive)
    // max_shared_concurrency：0 = 模型同时只能处理 1 个、先留给自己（不分），null = 不限（同 web ShareCompute 顶部那一行）
    if (host != null && "max_shared_concurrency" in host) {
        val hc = host.long("max_shared_concurrency")
        Caption(tr(R.string.shr_host_cap, when (hc) { null -> tr(R.string.shr_unlimited); 0L -> tr(R.string.shr_host_none); else -> hc.toString() }))
        if (hc == 0L) Caption(tr(R.string.shr_solo), Muse.destructive)
    }
    // 现在几个 + 最近一段时间最多几个（Core 的滑动窗口，不是一个时刻的点）
    host?.obj("recent")?.let { r -> Caption(tr(R.string.shr_host_now_fmt, (host?.long("active_requests") ?: 0).toInt(), ((r.long("window_s") ?: 300L) / 60).toInt().coerceAtLeast(1), (r.long("active_peak") ?: 0).toInt())) }
    if (act.isNotEmpty() && relay?.bool("configured") == true && relay.bool("connected") == false)
        Caption(tr(R.string.shr_relay_down), Muse.destructive)
    ShareRelayCard(need = relay?.bool("configured") == false)
    @Composable
    fun Item(s: JsonObject, on: Boolean) {
        val lim = s.obj("limits")
        val name = s.str("label")?.ifBlank { null } ?: s.str("from_name")?.ifBlank { null } ?: s.str("display_name")?.ifBlank { null } ?: stampName(s.long("created_at")) ?: tr(R.string.shr_title)
        val tail = s.str("code_hint")?.takeLast(4).orEmpty()
        val max = lim?.long("max_members") ?: lim?.long("max_redeemers")
        val n = (s.long("members") ?: 0).toInt()
        val sub = listOfNotNull(tail.takeIf { it.isNotBlank() }?.let { tr(R.string.shr_tail_fmt, it) },
            if (on) (max?.let { tr(R.string.shr_people_fmt, n, it.toInt()) } ?: tr(R.string.shr_people_n_fmt, n)) else stoppedLabel(s.str("status")),
            if (on && (s.long("active_requests") ?: 0L) > 0L) tr(R.string.shr_using_fmt, (s.long("active_requests") ?: 0L).toInt()) else null,
            lim?.long("daily_tokens")?.let { tr(R.string.shr_today_of_fmt, ShareCode.tokens(s.long("today_tokens")), ShareCode.tokens(it)) } ?: tr(R.string.shr_today_fmt, ShareCode.tokens(s.long("today_tokens"))),
            lim?.long("total_tokens")?.let { tr(R.string.shr_used_of_fmt, ShareCode.tokens(s.long("total_tokens")), ShareCode.tokens(it)) }).joinToString(" · ")
        Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).clickable { onOpen("share:" + s.str("share_id").orEmpty()) }.padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(name, style = MuseType.body.copy(color = if (on) Muse.text else Muse.textSecondary), maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(sub, style = MuseType.caption)
            }
            Icon(FamiliarIcons.chev, null, Modifier.size(16.dp), tint = Muse.textTertiary)
        }
    }
    Section(tr(R.string.shr_active_fmt, act.size), top = false)
    Rows {
        if (act.isEmpty()) Text(tr(R.string.shr_none_active), style = MuseType.caption, modifier = Modifier.padding(16.dp))
        act.forEachIndexed { i, s -> if (i > 0) Div(); Item(s, true) }
    }
    Box(Modifier.padding(top = 16.dp)) { PrimaryBtn(tr(R.string.shr_new)) { onOpen("share:new") } }
    if (stopped.isNotEmpty()) {
        Section(tr(R.string.shr_stopped_fmt, stopped.size))
        Rows { stopped.forEachIndexed { i, s -> if (i > 0) Div(); Item(s, false) } }
    }
}

@Composable
private fun ShareOff(onGenerate: () -> Unit) {
    Text(tr(R.string.shr_intro), style = MuseType.body.copy(color = Muse.textSecondary))
    Box(Modifier.padding(top = 16.dp)) { PrimaryBtn(tr(R.string.shr_new)) { onGenerate() } }
    Section(tr(R.string.shr_how))
    Rows {
        listOf(Triple(FamiliarIcons.lock, R.string.shr_gen, R.string.shr_gen_sub), Triple(FamiliarIcons.share, R.string.shr_send, R.string.shr_send_sub), Triple(FamiliarIcons.people, R.string.shr_manage, R.string.shr_manage_sub))
            .forEachIndexed { i, (ic, t, s) ->
                if (i > 0) Div()
                Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(ic, null, Modifier.size(20.dp), tint = Muse.textSecondary)
                    Column(Modifier.padding(start = 12.dp)) { Text(tr(t), style = MuseType.body); Text(tr(s), style = MuseType.caption) }
                }
            }
    }
}

@Composable
private fun <T> PickRow(k: String, value: T, opts: List<T>, label: (T) -> String, onPick: (T) -> Unit) {
    var open by remember { mutableStateOf(false) }
    if (opts.size <= 1) { // 只有一个可选的（比如这台机器只够分 1 个并发）：直接显示，不做成一个只有一项的下拉
        Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(k, style = MuseType.body, modifier = Modifier.weight(1f)); Text(label(value), style = MuseType.caption.copy(color = Muse.textSecondary))
        }
        return
    }
    Box {
        Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable { open = true }.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(k, style = MuseType.body, modifier = Modifier.weight(1f)); Text(label(value), style = MuseType.caption.copy(color = Muse.textSecondary))
            Icon(FamiliarIcons.chev, null, Modifier.padding(start = 4.dp).size(16.dp), tint = Muse.textTertiary)
        }
        DropdownMenu(open, { open = false }, modifier = Modifier.align(Alignment.CenterEnd).heightIn(max = 320.dp)) { // 选项多时能滚动，不会被屏幕底部裁掉
            opts.forEach { o -> DropdownMenuItem({ Text(label(o)) }, { onPick(o); open = false }) }
        }
    }
}

/** 没起名字的分享用「分享·日期时间」区分（创建时留空也这样起；老分享按创建时间补）；sec 为空返回 null */
@Composable
private fun stampName(sec: Long?): String? = sec?.takeIf { it > 0 }?.let { tr(R.string.shr_default_name_fmt, ShareCode.date(it)) }

@Composable
private fun ShareGenerate(onDone: (String?) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var name by rememberSaveable { mutableStateOf("") }
    var label by rememberSaveable { mutableStateOf("") }
    var mode by rememberSaveable { mutableStateOf("quota") }
    var direct by rememberSaveable { mutableStateOf(false) }
    var ids by rememberSaveable { mutableStateOf(listOf("")) }
    var daily by rememberSaveable { mutableStateOf(0L) }
    var total by rememberSaveable { mutableStateOf(TOTAL[0]) }
    var custom by rememberSaveable { mutableStateOf("") }
    var days by rememberSaveable { mutableStateOf(0) }
    var people by rememberSaveable { mutableStateOf(5) }
    var conc by rememberSaveable { mutableStateOf(1) }
    var concPicked by rememberSaveable { mutableStateOf(false) } // 用户自己选过并发：share.list 晚到时不能再用默认值盖掉
    var busy by remember { mutableStateOf(false) }
    val unl = tr(R.string.shr_unlimited)
    val stampLabel = stampName(System.currentTimeMillis() / 1000).orEmpty()
    // 并发上限、人数上限要问 share.list；页面不等它（S28），没回来前并发只给 1
    var cap by remember { mutableStateOf(1) }
    var most by remember { mutableStateOf(10) }
    var ready by remember { mutableStateOf(true) } // 这台电脑有没有能分享出去的模型（share.list 的 host.model_ready）
    var solo by remember { mutableStateOf(false) } // host.max_shared_concurrency 为 0：先留给自己，朋友用不上
    LaunchedEffect(Unit) {
        runCatching { g.client.request("share.list") }.onSuccess {
            val h = it.obj("host")
            cap = unlCap(h); most = maxPeople(h); ready = h?.bool("model_ready") != false; solo = h?.long("max_shared_concurrency") == 0L
            conc = ShareDefaults.concAfterList(concPicked, conc, mode, cap)
        }
    }
    val customN = ShareCode.parseMB(custom)
    val allow = ids.mapNotNull { normShareId(it) }.distinct()
    val badId = ids.any { it.isNotBlank() && normShareId(it) == null }
    Section(tr(R.string.shr_name_seen), top = false)
    // 「对方看到的名字」是署名 display_name（≤20 字，接收方看到「来自 …」），不是只有自己看得到的备注 label（S23）；空着用你的称呼
    OutlinedTextField(name, { name = it.take(20) }, modifier = Modifier.fillMaxWidth(), singleLine = true, label = { Text(tr(R.string.shr_name)) },
        placeholder = { Text(tr(R.string.shr_name_ph), color = Muse.textTertiary) })
    OutlinedTextField(label, { label = it.take(40) }, modifier = Modifier.fillMaxWidth().padding(top = 8.dp), singleLine = true, label = { Text(tr(R.string.shr_label)) },
        placeholder = { Text(stampName(System.currentTimeMillis() / 1000).orEmpty(), color = Muse.textTertiary) }, supportingText = { Text(tr(R.string.shr_label_sub)) })
    Section(tr(R.string.shr_which))
    Rows { Column(Modifier.padding(horizontal = 16.dp, vertical = 12.dp)) { Text(tr(R.string.shr_platform), style = MuseType.body); Text(tr(R.string.shr_platform_sub), style = MuseType.caption) } }
    Section(tr(R.string.shr_how_share))
    Rows {
        PickRow(tr(R.string.shr_mode), mode, listOf("quota", "unlimited"), { tr(if (it == "quota") R.string.shr_mode_quota else R.string.shr_mode_unl) }) {
            mode = it; conc = ShareDefaults.concDefault(it, cap); concPicked = false
        }
        Div()
        PickRow(tr(R.string.shr_scope), direct, listOf(false, true), { tr(if (it) R.string.shr_scope_direct else R.string.shr_scope_public) }) { direct = it }
    }
    Caption(tr(if (mode == "quota") R.string.shr_mode_quota_sub else R.string.shr_mode_unl_sub))
    Caption(tr(if (direct) R.string.shr_scope_direct_sub else R.string.shr_scope_public_sub))
    if (direct) {
        Section(tr(R.string.shr_allow))
        ids.forEachIndexed { i, x ->
            OutlinedTextField(x, { v -> ids = ids.mapIndexed { j, y -> if (j == i) v.take(24) else y } }, modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp), singleLine = true,
                label = { Text(tr(R.string.shr_their_id)) }, placeholder = { Text("xxxx-xxxx-xxxx-xxxx", color = Muse.textTertiary) },
                isError = x.isNotBlank() && normShareId(x) == null,
                trailingIcon = if (ids.size > 1) ({ TextButton({ ids = ids.filterIndexed { j, _ -> j != i } }) { Text(tr(R.string.shr_remove_id), color = Muse.link) } }) else null,
                keyboardOptions = KeyboardOptions(autoCorrectEnabled = false))
        }
        if (badId) Caption(tr(R.string.shr_id_bad), Muse.destructive)
        if (ids.size < most) TextButton({ ids = ids + "" }) { Text(tr(R.string.shr_add_id), color = Muse.link) }
        Caption(tr(R.string.shr_allow_hint))
    }
    Section(tr(R.string.shr_quota))
    Rows {
        if (mode == "quota") {
            PickRow(tr(R.string.shr_total), total, TOTAL + CUSTOM, { if (it == CUSTOM) tr(R.string.shr_custom) else ShareCode.mb(it) }) { total = it }; Div()
            if (total == CUSTOM) {
                OutlinedTextField(custom, { custom = it.take(12) }, modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp), singleLine = true,
                    label = { Text(tr(R.string.shr_custom_label)) }, placeholder = { Text("50M / 2B", color = Muse.textTertiary) },
                    isError = custom.isNotBlank() && customN == null,
                    supportingText = { Text(customN?.let { tr(R.string.shr_custom_eq_fmt, ShareCode.tokens(it)) } ?: tr(R.string.shr_custom_hint)) })
                Div()
            }
            PickRow(tr(R.string.shr_per_day), daily, DAILY, { if (it == 0L) unl else ShareCode.mb(it) }) { daily = it }; Div()
        }
        PickRow(tr(R.string.shr_expires), days, DAYS.map { it.first }, { d -> tr(DAYS.first { it.first == d }.second) }) { days = it }; Div()
        if (direct) Kv(tr(R.string.shr_max_people), tr(R.string.shr_people_list))
        else PickRow(tr(R.string.shr_max_people), people, PEOPLE.filter { it <= most }, { it.toString() }) { people = it }
        Div()
        PickRow(tr(R.string.shr_per_conc), conc, (1..cap).toList(), { it.toString() }) { conc = it; concPicked = true }
    }
    if (mode == "quota") Caption(tr(R.string.shr_count_rule))
    Caption(tr(R.string.shr_people_rule_fmt, most))
    val amount = if (total == CUSTOM) customN else total
    if (!ready) Caption(tr(R.string.shr_no_model), Muse.destructive)
    else if (solo) Caption(tr(R.string.shr_solo), Muse.destructive)
    val ok = (mode == "unlimited" || amount != null) && (!direct || (allow.isNotEmpty() && !badId))
    Box(Modifier.padding(top = 16.dp)) {
        PrimaryBtn(if (busy) tr(R.string.shr_creating) else tr(R.string.shr_gen), !busy && ready && ok) {
            scope.launch {
                busy = true
                val now = System.currentTimeMillis() / 1000
                val quota = mode == "quota"
                val limits = jsonOf("daily_tokens" to daily.takeIf { quota && it > 0 }, "total_tokens" to (if (quota) amount else null), "expires_at" to (if (days > 0) now + days * DAY else null),
                    "max_members" to (if (direct) null else people), "concurrency" to conc.coerceAtMost(cap))
                val p = mutableListOf<Pair<String, Any?>>("display_name" to name.trim(), "label" to label.trim().ifBlank { stampLabel }, "mode" to mode, "limits" to limits,
                    "scope" to (if (direct) "direct" else "public"))
                if (direct) p += "allow" to allow
                runCatching { g.client.request("share.create", jsonOf(*p.toTypedArray())) }
                    .onSuccess { r -> r.str("share_id")?.let { ShareCode.saveOwn(ctx, it, r.str("code").orEmpty()) }; onDone(r.str("share_id")) }
                    .onFailure { snack.show(userMessage(it)); busy = false }
            }
        }
    }
    Caption(tr(R.string.shr_gen_hint))
}

/** 要复制的算力链接：整条 https://…/s#<算力链接>&from=<署名>&amt=<额度>（算力链接只在 # 后面，# 不发给服务器）。
 *  对齐 Web 新代 ShareCompute.tsx 的 LinkBlock：只复制这一条链接，不再拼「填口令 + 还没装就打开链接」三合一邀请文字
 *  （一句话里塞两条链接，用户不知道该粘哪一段）。label 是分享方自己的备注，不进链接。 */
private fun shareLink(code: String, s: JsonObject): String {
    val lim = s.obj("limits")
    return ShareCode.link(code, s.str("from_name") ?: s.str("display_name"), ShareCode.amt(s.str("mode"), lim))
}

@Composable
private fun ShareActive(s: JsonObject, relay: JsonObject?, host: JsonObject?, onBack: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val sid = s.str("share_id").orEmpty()
    val u = rememberLoader(sid) { g.client.request("share.usage", jsonOf("share_id" to sid)) }
    ReloadOn(u, "share.updated")
    // 用量：分享方每次请求结束发 share.updated；再每 30 秒补拉一次，页面停着不动也不会一直写 0（S25）
    LaunchedEffect(sid) { while (true) { kotlinx.coroutines.delay(30_000); u.reload() } }
    val on = s.str("status") == "active"
    val own = remember(sid) { ShareCode.own(ctx, sid) }
    var ask by remember { mutableStateOf<JsonObject?>(null) } // {kind: revoke} 或成员
    var busy by remember { mutableStateOf(false) }
    var fewer by remember { mutableStateOf<Long?>(null) } // 改人数到现有人数以下：先说清楚不会移出谁
    var text by remember { mutableStateOf<Pair<String, String>?>(null) } // 改备注名 / 署名：(键, 当前值)
    var newId by remember { mutableStateOf("") }
    val lim = s.obj("limits") ?: JsonObject(emptyMap())
    val max = lim.long("max_members") ?: lim.long("max_redeemers")
    val members = u.data?.objs("member_usage").orEmpty().filter { it.long("kicked_at") == null && it.long("left_at") == null }
    val left = u.data?.objs("member_usage").orEmpty().filter { it.long("left_at") != null && it.long("kicked_at") == null }
    val gone = s.obj("removed")?.takeIf { (it.long("members") ?: 0) > 0 } // 已移出的人用掉的也算在合计里：单列一行，列表之和才对得上（M14）
    val kicked = u.data?.objs("member_usage").orEmpty().filter { it.long("kicked_at") != null }
    fun update(vararg p: Pair<String, Any?>, done: () -> Unit = {}) = scope.launch {
        runCatching { g.client.request("share.update", jsonOf("share_id" to sid, *p)) }
            .onSuccess { snack.show(tr(R.string.shr_saved)); done() }.onFailure { snack.show(userMessage(it)) }
    }
    fun edit(k: String, v: Long?) = update("limits" to jsonOf(k to v))
    val allow = s.arr("allow").mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.content }
    val direct = s.str("scope") == "direct"
    val most = maxPeople(host)
    fun withCur(opts: List<Long>, cur: Long) = if (cur in opts) opts else (opts + cur).sortedBy { if (it == 0L) Long.MAX_VALUE else it }
    fun copy(text: String, ok: Int) {
        (ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(ClipData.newPlainText("Familiar", text))
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) snack.show(tr(ok)) // 13+ 系统自己会提示已复制
    }
    // 对方兑换时带来的称呼；没有就按兑换先后叫「朋友 N」，不显示设备尾号（同 web memberName）
    val rank = u.data?.objs("member_usage").orEmpty().sortedBy { it.long("joined_at") ?: 0L }.mapIndexed { i, m -> m.str("member_id") to i + 1 }.toMap()
    fun who(m: JsonObject) = m.str("name")?.ifBlank { null } ?: tr(R.string.shr_friend_n_fmt, rank[m.str("member_id")] ?: 1)
    fun ago(ts: Long?): String {
        if (ts == null) return tr(R.string.shr_never)
        val d = System.currentTimeMillis() / 1000 - ts
        return when { d < 120 -> tr(R.string.shr_just_now); d < 3600 -> tr(R.string.shr_min_fmt, (d / 60).toInt()); d < DAY -> tr(R.string.shr_hour_fmt, (d / 3600).toInt()); else -> tr(R.string.shr_day_fmt, (d / DAY).toInt()) }
    }
    val n = (s.long("members") ?: 0).toInt()
    val now = u.data ?: s // share.usage 也带这份分享的今天 / 累计，比列表那次拉的新
    Rows {
        Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp)) {
            Text(s.str("label")?.ifBlank { null } ?: s.str("from_name")?.ifBlank { null } ?: stampName(s.long("created_at")) ?: tr(R.string.shr_title), style = MuseType.body.copy(fontWeight = FontWeight.Medium))
            Text(listOf(if (on) (max?.let { tr(R.string.shr_people_fmt, n, it.toInt()) } ?: tr(R.string.shr_people_n_fmt, n)) else stoppedLabel(s.str("status")),
                tr(R.string.shr_today_used_fmt, ShareCode.tokens(now.long("today_tokens") ?: s.long("today_tokens")))).joinToString(" · "), style = MuseType.caption)
        }
    }
    if (on && relay?.bool("configured") == true && relay.bool("connected") == false)
        Caption(tr(R.string.shr_relay_down), Muse.destructive)
    if (on) ShareRelayCard(need = relay?.bool("configured") == false)
    if (on) Section(tr(R.string.shr_code))
    if (on) MuseCard {
        if (own != null) {
            val code = own
            val link = shareLink(code, s)
            // 算力链接打码（同 Web 详情页）：完整算力链接只在生成后的那一页显示，这里只露 FAMILIAR- 和末四位；复制仍是完整的
            Text(maskCode(code), style = MuseType.groupTitle.copy(fontWeight = FontWeight.Medium))
            Text(listOf(lim.long("expires_at")?.takeIf { it > 0 }?.let { tr(R.string.shr_expire_at_fmt, ShareCode.date(it)) } ?: tr(R.string.shr_no_expiry)).joinToString(" · "),
                style = MuseType.caption, modifier = Modifier.padding(top = 4.dp))
            Row(Modifier.fillMaxWidth().padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                // 只有一个按钮：复制整条算力链接（同 Web 新代 ShareCompute.tsx 的「复制链接」）
                Button({ copy(link, R.string.shr_copied_code) }, modifier = Modifier.weight(1f), colors = ButtonDefaults.buttonColors(containerColor = Muse.text, contentColor = Muse.bg)) {
                    Icon(FamiliarIcons.copy, null, Modifier.size(16.dp)); Spacer(Modifier.width(6.dp)); Text(tr(R.string.shr_copy_link), maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
            Text(tr(if (direct) R.string.shr_scope_direct_sub else R.string.shr_scope_public_sub), style = MuseType.caption, modifier = Modifier.padding(top = 8.dp))
        } else Text(tr(R.string.shr_code_elsewhere), style = MuseType.body.copy(color = Muse.textSecondary))
    }
    if (on) {
        // 名字和名单创建后也能改（同 Web）：备注名只有自己看得到，署名给对方看，名单只在「指定的人」时有
        Section(tr(R.string.shr_names))
        Rows {
            Row(Modifier.fillMaxWidth().clickable { text = "label" to s.str("label").orEmpty() }.padding(horizontal = 16.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) { Text(tr(R.string.shr_label), style = MuseType.body); Text(tr(R.string.shr_label_sub), style = MuseType.caption) }
                Text(s.str("label")?.ifBlank { null } ?: tr(R.string.shr_not_set), style = MuseType.caption)
            }
            Div()
            Row(Modifier.fillMaxWidth().clickable { text = "display_name" to s.str("display_name").orEmpty() }.padding(horizontal = 16.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) { Text(tr(R.string.shr_name), style = MuseType.body); Text(tr(R.string.shr_seen_as_fmt, s.str("from_name")?.ifBlank { null } ?: tr(R.string.shr_a_friend)), style = MuseType.caption) }
                Text(s.str("display_name")?.ifBlank { null } ?: tr(R.string.shr_your_name), style = MuseType.caption)
            }
        }
        if (direct) {
            Section(tr(R.string.shr_allow_n_fmt, allow.size))
            Rows {
                allow.forEachIndexed { i, d ->
                    if (i > 0) Div()
                    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(d.chunked(4).joinToString("-"), style = MuseType.body, modifier = Modifier.weight(1f))
                        if (allow.size > 1) TextButton({ update("allow" to allow.filter { it != d }) }) { Text(tr(R.string.shr_remove_id), color = Muse.destructive) }
                    }
                }
                if (allow.size < most) {
                    Div()
                    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                        OutlinedTextField(newId, { newId = it.take(24) }, modifier = Modifier.weight(1f), singleLine = true,
                            placeholder = { Text("xxxx-xxxx-xxxx-xxxx", color = Muse.textTertiary) }, isError = newId.isNotBlank() && normShareId(newId) == null,
                            keyboardOptions = KeyboardOptions(autoCorrectEnabled = false))
                        TextButton({ normShareId(newId)?.let { id -> update("allow" to allow + id) { newId = "" } } ?: snack.show(tr(R.string.shr_id_bad)) }, enabled = newId.isNotBlank()) {
                            Text(tr(R.string.shr_add_to_list), color = Muse.link)
                        }
                    }
                }
            }
            Caption(tr(R.string.shr_allow_remove_hint))
        }
    }
    Section(tr(R.string.shr_quota))
    // 额度、到期、人数、并发都能在这里改（share.update 只改传入的那一项）；总量那行另显示已用多少
    Rows {
        val unl = tr(R.string.shr_unlimited)
        val tok = { n: Long -> if (n == 0L) unl else ShareCode.tokens(n) }
        val used = ShareCode.tokens(now.long("total_tokens") ?: s.long("total_tokens"))
        val quota = s.str("mode") == null || s.str("mode") == "quota"  // 席位 / 不限量不计 token：不给额度行（旧席位分享也一样）
        if (!on) {
            if (s.str("status") == "expired") {  // 过期的能延期：选一个新的到期时间就重新生效，算力链接不变（同 Web）
                PickRow(tr(R.string.shr_extend), 0, listOf(0) + DAYS.map { it.first }.filter { it > 0 }, { d -> if (d == 0) tr(R.string.shr_pick_time) else tr(R.string.shr_from_now_fmt, d) }) { d ->
                    if (d > 0) edit("expires_at", System.currentTimeMillis() / 1000 + d * DAY)
                }; Div()
            }
            if (quota) {
                Kv(tr(R.string.shr_per_day), lim.long("daily_tokens")?.let { ShareCode.tokens(it) } ?: unl); Div()
                Kv(tr(R.string.shr_total), lim.long("total_tokens")?.let { tr(R.string.shr_used_of_fmt, used, ShareCode.tokens(it)) } ?: tr(R.string.shr_used_fmt, used)); Div()
            }
            Kv(tr(R.string.shr_expires), lim.long("expires_at")?.takeIf { it > 0 }?.let { tr(R.string.shr_until_fmt, ShareCode.date(it)) } ?: tr(R.string.shr_forever)); Div()
            Kv(tr(R.string.shr_max_people), max?.toString() ?: unl); Div()
            Kv(tr(R.string.shr_per_conc), lim.long("concurrency")?.toString() ?: unl)
        } else {
        if (quota) {
        PickRow(tr(R.string.shr_per_day), lim.long("daily_tokens") ?: 0L, withCur(DAILY, lim.long("daily_tokens") ?: 0L), tok) { edit("daily_tokens", it.takeIf { n -> n > 0 }) }; Div()
        PickRow(tr(R.string.shr_total), lim.long("total_tokens") ?: 0L, withCur(TOTAL, lim.long("total_tokens") ?: 0L),
            { n -> if (n == 0L) tr(R.string.shr_used_fmt, used) else tr(R.string.shr_used_of_fmt, used, ShareCode.tokens(n)) }) { edit("total_tokens", it.takeIf { n -> n > 0 }) }; Div()
        }
        val exp = lim.long("expires_at")?.takeIf { it > 0 }
        PickRow(tr(R.string.shr_expires), if (exp != null) -1 else 0, (if (exp != null) listOf(-1) else emptyList()) + DAYS.map { it.first },
            { d -> if (d == -1 && exp != null) tr(R.string.shr_until_fmt, ShareCode.date(exp)) else tr(DAYS.first { it.first == d }.second) }) { d ->
            if (d >= 0) edit("expires_at", if (d > 0) System.currentTimeMillis() / 1000 + d * DAY else null)
        }; Div()
        // 人数：指定的人按名单、席位按席位数，只读（同 Web）；公开算力链接能改，改到现有人数以下先说明
        if (direct || s.str("mode") == "seat") Kv(tr(R.string.shr_max_people), max?.toString() ?: unl)
        else PickRow(tr(R.string.shr_max_people), max ?: 0L, withCur(PEOPLE.map { it.toLong() }, max ?: 0L), { n -> if (n == 0L) unl else n.toString() }) { v ->
            if (v > 0 && v < members.size) fewer = v else edit("max_members", v.takeIf { n -> n > 0 })
        }
        Div()
        if (s.str("mode") == "seat") Kv(tr(R.string.shr_per_conc), tr(R.string.shr_per_person_one))
        else {  // 两种方式都只能选 1 到这台机器名额的一半（N-D27-09）
            val c = lim.long("concurrency") ?: 0L
            PickRow(tr(R.string.shr_per_conc), c, withCur((1L..unlCap(host).toLong()).toList(), c), { n -> if (n == 0L) unl else n.toString() }) { edit("concurrency", it.coerceAtLeast(1)) }
        }
        }
        // 累计用量分三类，都按 1:1 计：新算的输入 / 命中缓存的输入 / 输出（share.list 的 tokens_split）
        s.obj("tokens_split")?.takeIf { (now.long("total_tokens") ?: 0L) > 0 }?.let { sp ->
            Div(); Kv(tr(R.string.shr_split), tr(R.string.shr_split_fmt, ShareCode.tokens(sp.long("prefill")), ShareCode.tokens(sp.long("cached")), ShareCode.tokens(sp.long("decode"))))
        }
    }
    Section(tr(R.string.shr_users_fmt, members.size))
    Rows {
        if (members.isEmpty()) Text(if (!on) tr(R.string.shr_stopped_body) else if (kicked.isEmpty() && left.isEmpty()) tr(R.string.shr_nobody) else tr(R.string.shr_nobody_now), style = MuseType.caption, modifier = Modifier.padding(16.dp))
        members.forEachIndexed { i, m ->
            if (i > 0) Div()
            val active = m.bool("active") == true
            Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Avatar(who(m))
                Column(Modifier.weight(1f).padding(start = 12.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) { Text(who(m), style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis); if (active) Badge(tr(R.string.shr_active), Muse.successFill, Muse.success) }
                    // Figma A3：「Mac · 今天 18K / 200K · 累计 1.3M」，下一行「2 分钟前在用」；平台和名字一样时不重复
                    val today = ShareCode.tokens(m.long("today_tokens"))
                    Text(listOfNotNull(m.str("platform")?.takeIf { it.isNotBlank() && it != m.str("name") },
                        lim.long("daily_tokens")?.let { tr(R.string.shr_today_of_fmt, today, ShareCode.tokens(it)) } ?: tr(R.string.shr_today_fmt, today),
                        tr(R.string.shr_total_fmt, ShareCode.tokens(m.long("total_tokens")))).joinToString(" · "), style = MuseType.caption)
                    if (!active) Text(ago(m.long("last_at")), style = MuseType.caption)
                }
                if (on) TextButton({ ask = m }) { Text(tr(R.string.shr_kick), color = Muse.destructive) }
            }
        }
        gone?.takeIf { kicked.isEmpty() && left.isEmpty() }?.let { r -> // 移出的人已在下面逐个列出时不再合并成一行
            if (members.isNotEmpty()) Div()
            Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp)) {
                Text(tr(R.string.shr_removed_fmt, (r.long("members") ?: 0).toInt()), style = MuseType.body.copy(color = Muse.textSecondary))
                Text(listOf(tr(R.string.shr_today_fmt, ShareCode.tokens(r.long("today_tokens"))), tr(R.string.shr_total_fmt, ShareCode.tokens(r.long("total_tokens")))).joinToString(" · "), style = MuseType.caption)
            }
        }
    }
    if (kicked.isNotEmpty()) {
        Section(tr(R.string.shr_kicked_fmt, kicked.size))
        Rows {
            kicked.forEachIndexed { i, m ->
                if (i > 0) Div()
                Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                    Avatar(who(m))
                    Column(Modifier.weight(1f).padding(start = 12.dp)) {
                        Text(who(m), style = MuseType.body.copy(color = Muse.textSecondary), maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text(listOfNotNull(
                            m.long("kicked_at")?.takeIf { it > 0 }?.let { tr(R.string.shr_kicked_at_fmt, ShareCode.date(it).take(5)) },
                            tr(R.string.shr_total_fmt, ShareCode.tokens(m.long("total_tokens"))),
                        ).joinToString(" · "), style = MuseType.caption)
                    }
                }
            }
        }
    }
    if (left.isNotEmpty()) {
        Section(tr(R.string.shr_quit_fmt, left.size))
        Rows {
            left.forEachIndexed { i, m ->
                if (i > 0) Div()
                Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                    Avatar(who(m))
                    Column(Modifier.weight(1f).padding(start = 12.dp)) {
                        Text(who(m), style = MuseType.body.copy(color = Muse.textSecondary), maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text(listOfNotNull(
                            m.long("left_at")?.takeIf { it > 0 }?.let { tr(R.string.shr_left_at_fmt, ShareCode.date(it).take(5)) },
                            tr(R.string.shr_total_fmt, ShareCode.tokens(m.long("total_tokens"))),
                        ).joinToString(" · "), style = MuseType.caption)
                    }
                }
            }
        }
        Caption(tr(R.string.shr_left_hint))
    }
    if (on) MuseCard(modifier = Modifier.padding(top = 16.dp), padding = PaddingValues(0.dp)) {
        Column(Modifier.fillMaxWidth().clickable { ask = jsonOf("kind" to "revoke") }.padding(horizontal = 16.dp, vertical = 12.dp)) {
            Text(tr(R.string.shr_revoke), style = MuseType.body.copy(color = Muse.destructive)); Text(tr(R.string.shr_revoke_sub), style = MuseType.caption)
        }
    }
    // 已停止 / 已过期的可删除（Core 只允许删非进行中的，同 web Detail）
    if (!on) MuseCard(modifier = Modifier.padding(top = 16.dp), padding = PaddingValues(0.dp)) {
        Column(Modifier.fillMaxWidth().clickable { ask = jsonOf("kind" to "delete") }.padding(horizontal = 16.dp, vertical = 12.dp)) {
            Text(tr(R.string.shr_delete), style = MuseType.body.copy(color = Muse.destructive)); Text(tr(R.string.shr_delete_sub), style = MuseType.caption)
        }
    }
    ask?.let { a ->
        val kind = a.str("kind")
        val revoke = kind == "revoke"
        val delete = kind == "delete"
        AlertDialog(
            onDismissRequest = { ask = null },
            title = { Text(if (revoke) tr(R.string.shr_revoke_title) else if (delete) tr(R.string.shr_delete_title) else tr(R.string.shr_kick_title_fmt, who(a))) },
            text = { Text(if (revoke) tr(R.string.shr_revoke_sub) else if (delete) tr(R.string.shr_delete_body) else tr(R.string.shr_kick_body_fmt, who(a))) },
            dismissButton = { TextButton({ ask = null }) { Text(tr(R.string.cancel)) } },
            confirmButton = {
                TextButton({
                    scope.launch {
                        busy = true
                        runCatching {
                            when {
                                revoke -> g.client.request("share.revoke", jsonOf("share_id" to sid))
                                delete -> g.client.request("share.delete", jsonOf("share_id" to sid))
                                else -> g.client.request("share.kick", jsonOf("share_id" to sid, "member_id" to a.str("member_id")))
                            }
                        }.onSuccess { ask = null; if (delete) snack.show(tr(R.string.shr_deleted)); if (revoke || delete) onBack() }.onFailure { snack.show(userMessage(it)) }
                        busy = false
                    }
                }, enabled = !busy) { Text(if (busy) tr(R.string.shr_working) else if (revoke) tr(R.string.shr_revoke_btn) else if (delete) tr(R.string.shr_delete_btn) else tr(R.string.shr_kick), color = Muse.destructive) }
            },
        )
    }
    fewer?.let { v ->
        AlertDialog(
            onDismissRequest = { fewer = null },
            title = { Text(tr(R.string.shr_fewer_title_fmt, v.toInt())) },
            text = { Text(tr(R.string.shr_fewer_body_fmt, members.size, v.toInt())) },
            dismissButton = { TextButton({ fewer = null }) { Text(tr(R.string.cancel)) } },
            confirmButton = { TextButton({ edit("max_members", v); fewer = null }) { Text(tr(R.string.shr_change), color = Muse.accent) } },
        )
    }
    text?.let { (key, cur) ->
        var v by remember(key) { mutableStateOf(cur) }
        val isLabel = key == "label"
        AlertDialog(
            onDismissRequest = { text = null },
            title = { Text(tr(if (isLabel) R.string.shr_label else R.string.shr_name)) },
            text = {
                OutlinedTextField(v, { v = it.take(if (isLabel) 40 else 20) }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                    placeholder = { Text(tr(if (isLabel) R.string.shr_label_ph else R.string.shr_name_ph), color = Muse.textTertiary) },
                    supportingText = { Text(tr(if (isLabel) R.string.shr_label_sub else R.string.shr_name_now)) })
            },
            dismissButton = { TextButton({ text = null }) { Text(tr(R.string.cancel)) } },
            confirmButton = { TextButton({ update(key to v.trim()) { text = null } }) { Text(tr(R.string.shr_save), color = Muse.accent) } },
        )
    }
}

/** 算力链接打码：只露 FAMILIAR- 和末四位（同 Web maskCode） */
internal fun maskCode(c: String): String = Regex("^(FAMILIAR-)(.*)(.{4})$", RegexOption.IGNORE_CASE).find(c)?.let { m ->
    m.groupValues[1] + m.groupValues[2].replace(Regex("[^-]"), "•") + m.groupValues[3]
} ?: c

// ---------- 聊天页剪贴板提示（C1） ----------
private var lastClip: Long = 0L // 同一条剪贴板只读一次：Android 12+ 每次读都会弹「Familiar 读取了剪贴板」

@Composable
fun ClipShareBanner() {
    if (!LocalModules.current.isOn("share_receive")) return
    val ctx = LocalContext.current
    val open = LocalOpenSettings.current
    val owner = LocalLifecycleOwner.current
    var code by remember { mutableStateOf<String?>(null) }
    val view = LocalView.current
    LaunchedEffect(owner, view) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            view.awaitClipboardFocus()
            val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            val desc = cm.primaryClipDescription ?: return@repeatOnLifecycle
            val stamp = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) desc.timestamp else 0L
            if (stamp != 0L && stamp == lastClip) return@repeatOnLifecycle
            if (!desc.hasMimeType("text/*")) return@repeatOnLifecycle
            lastClip = stamp
            code = ShareCode.find(ctx.clipboardText())?.takeIf { !ShareCode.dismissed(ctx, it) }
        }
    }
    // 正等着 / 正弹着「接受算力分享」的就是这个算力链接：不和确认框一起出；确认框弹过（记为已处理）后也收起（S29，同网页 ClipShare）
    val pending by LocalGraph.current.pendingShareCode.collectAsState()
    val c = code?.takeIf { it != pending && !ShareCode.dismissed(ctx, it) } ?: return
    MuseCard(modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp), padding = PaddingValues(start = 16.dp, end = 4.dp, top = 8.dp, bottom = 8.dp), elevated = true) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(FamiliarIcons.link, null, Modifier.size(20.dp), tint = Muse.accent)
            Column(Modifier.weight(1f).padding(start = 12.dp)) {
                Text(giftTitle(ShareCode.fromOf(ctx, c), null, null), style = MuseType.body.copy(fontWeight = FontWeight.Medium))
                Text(tr(R.string.shr_clip_sub_fmt, ShareCode.short(c)), style = MuseType.caption, maxLines = 2)
            }
            Button({ ShareCode.dismiss(ctx, c); code = null; open("model:new:$c") }, colors = ButtonDefaults.buttonColors(containerColor = Muse.text, contentColor = Muse.bg),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp), modifier = Modifier.heightIn(min = 32.dp)) { Text(tr(R.string.shr_clip_add), style = MuseType.caption.copy(color = Muse.bg)) }
            androidx.compose.material3.IconButton({ ShareCode.dismiss(ctx, c); code = null }, modifier = Modifier.semantics { contentDescription = tr(R.string.shr_clip_dismiss) }) {
                Icon(FamiliarIcons.close, null, Modifier.size(16.dp), tint = Muse.textSecondary)
            }
        }
    }
}

/** 乙链路（4.4 + 4.5）：Core 就绪后的「接受算力分享」确认框。同一个算力链接只问一次（SharePromptOnce）：一显示就记为已处理并清掉暂存，
 *  接受 / 取消 / 兑换失败 / 点外面 / 返回键 / 切到后台都只是关掉它，之后启动、重连、回前台不会再弹这个算力链接 */
private fun unlimitedMode(mode: String?) = mode == "unlimited" || mode == "seat"

/** 接收方标题（同 web ShareCard giftTitle）：「Hi，你的朋友{署名}送了你 10B 的 token」/「…给你分享了无限 token」；没署名写「你的朋友」，拿不到额度写「送了你 token」 */
private fun giftTitle(from: String?, mode: String?, lim: JsonObject?): String {
    val who = from?.let { tr(R.string.shr_gift_who_fmt, it) } ?: ""
    val total = lim?.long("total_tokens")?.takeIf { it > 0 }
    val daily = lim?.long("daily_tokens")?.takeIf { it > 0 }
    return when {
        unlimitedMode(mode) -> tr(R.string.shr_gift_unl_fmt, who)
        total != null -> tr(R.string.shr_gift_amt_fmt, who, ShareCode.mb(total))
        daily != null -> tr(R.string.shr_gift_daily_fmt, who, ShareCode.mb(daily))
        else -> tr(R.string.shr_gift_fmt, who)
    }
}

/** 确认框的额度行（同 web cardLine）：「10B token · 每天 10M · 到 12-31」/「每天 10M token」/「无限 token」 */
private fun amountLine(mode: String?, lim: JsonObject?): String {
    if (unlimitedMode(mode)) return tr(R.string.shr_unl_tokens)
    val total = lim?.long("total_tokens")?.takeIf { it > 0 }
    val daily = lim?.long("daily_tokens")?.takeIf { it > 0 }
    return listOfNotNull(total?.let { tr(R.string.shr_tokens_fmt, ShareCode.mb(it)) },
        daily?.let { if (total != null) tr(R.string.shr_per_day_fmt, ShareCode.mb(it)) else tr(R.string.shr_daily_tokens_fmt, ShareCode.mb(it)) },
        lim?.long("expires_at")?.takeIf { it > 0 }?.let { tr(R.string.shr_until_fmt, ShareCode.date(it).take(5)) }).joinToString(" · ").ifBlank { tr(R.string.shr_unl_tokens) }
}

@Composable
fun ShareAutoRedeemDialog(code: String, g: dev.yoli.pam.Graph) {
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    val close = { if (g.pendingShareCode.value == code) g.pendingShareCode.value = null }
    LaunchedEffect(code) { g.sharePrompt.shown(code) }
    // 切到后台也算已处理：不在兑换中就关掉，回来不再看到它
    val owner = LocalLifecycleOwner.current
    DisposableEffect(owner, code) {
        val obs = LifecycleEventObserver { _, e -> if (e == Lifecycle.Event.ON_STOP && !busy) close() }
        owner.lifecycle.addObserver(obs)
        onDispose { owner.lifecycle.removeObserver(obs) }
    }
    // 先预览（不带 add）：框里写谁分享的、多少额度、哪个算力链接；预览就失败（对方不在线、已撤销……）直接在框里说原因，不再关框后什么都没加上（S29、S30，同网页 ShareAccept）
    var res by remember(code) { mutableStateOf<JsonObject?>(null) }
    LaunchedEffect(code) {
        res = runCatching { g.client.request("models.share_redeem", dev.yoli.pam.proto.jsonOf("code" to code, "name" to "Android"), timeoutMs = 30_000) }
            .getOrElse { jsonOf("ok" to false, "code" to (it as? dev.yoli.pam.net.RpcException)?.code) }
    }
    val r = res
    val ok = r?.bool("ok") == true
    val from = r?.str("label")?.ifBlank { null } ?: ShareCode.fromOf(g.app, code)
    AlertDialog(
        modifier = Modifier.safeDrawingPadding(),
        onDismissRequest = { if (!busy) close() },
        title = { Text(giftTitle(from, if (ok) r?.str("mode") else null, if (ok) r?.obj("limits") else null)) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(tr(R.string.shr_accept_code_fmt, ShareCode.short(code)), style = MuseType.caption)
                when {
                    r == null -> Text(tr(R.string.shr_accept_checking))
                    ok -> {
                        val lim = r.obj("limits")
                        Text(amountLine(r.str("mode"), lim), style = MuseType.body.copy(fontWeight = FontWeight.Medium))
                        if (r.str("replaces") != null) Text(tr(R.string.shr_replace_hint), style = MuseType.caption)
                    }
                    else -> {
                        val pending = r.str("code") == "pending"
                        Text(hint(r.str("code")), color = if (pending) Muse.text else Muse.destructive)
                    }
                }
            }
        },
        confirmButton = {
            if (ok) Button(
                enabled = !busy,
                onClick = {
                    scope.launch {
                        busy = true
                        try {
                            g.client.request("models.share_add", dev.yoli.pam.proto.jsonOf("pending_id" to r?.str("pending_id")))
                            val label = r?.str("label")?.takeIf { it.isNotBlank() }
                            android.widget.Toast.makeText(g.app, label?.let { tr(R.string.shr_accept_added_from_fmt, it) } ?: tr(R.string.shr_accept_added), android.widget.Toast.LENGTH_SHORT).show()
                        } catch (e: Exception) {
                            android.widget.Toast.makeText(g.app, userMessage(e), android.widget.Toast.LENGTH_LONG).show()
                        } finally { busy = false; close() }
                    }
                }
            ) { Text(if (busy) tr(R.string.shr_working) else tr(R.string.shr_add)) }
            else TextButton({ close() }) { Text(if (r == null) tr(R.string.cancel) else tr(R.string.shr_got_it)) }
        },
        dismissButton = {
            if (ok) OutlinedButton(onClick = { if (!busy) close() }) { Text(tr(R.string.cancel)) }
        }
    )
}

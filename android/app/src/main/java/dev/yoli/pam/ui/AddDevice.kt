// 设置 › 设备：给另一台电脑或手机生成一次性加入链接。
// 复用 devices.pairing.create；链接只由已登录设备生成，复制或发送前检查有效期。
// 入口是 DevicesPage，链接由另一台设备的首次连接页消费。
// 二维码用**紧凑的深链**（`familiar://join#…`）：比网页写法短一截，码点少、更好扫，系统也能直接接管；
// 下面再按 Core 回的名册（roster 的 kind）说清这次能不能「同 Wi-Fi 直连 / 远程已就绪」，免得人拿着一条根本连不上的链接来回试。
package dev.yoli.pam.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.net.JoinLink
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/** 「添加设备」的纯逻辑（无 Android 依赖，单测见 AddDeviceLogicTest）：
 *  1) 二维码 / 复制用的是哪条链接——深链优先（紧凑），没有才退回网页写法；
 *  2) 这次生成的名册能怎么连：同 Wi-Fi 直连 / 远程（公网、中继、Tailscale）已就绪 / 只有回环（发给别的设备一定连不上）。 */
object AddDeviceLogic {
    /** 一次生成的加入链接：link 一定是 JoinLink 认得的（深链或网页写法），kinds 是名册里的入口类型。
     *  [relayReady]：Core 在 `reachability.relay.state` 里说的中继真实状态（只有 connected 才是 true）；
     *  旧 Core 不带 reachability 时为 null——那时按名册说话，不新造结论。 */
    data class Pair(val link: String, val expiresAtMs: Long, val kinds: List<String>, val loopbackOnly: Boolean,
                    val relayReady: Boolean? = null)

    /** 能不能连、怎么连（界面上那句「同 Wi-Fi 可直连 / 远程已就绪」由它决定）。
     *  [RelayPending]：远程那一侧只有中继、而中继还没握上（Core 的 reachability.relay.state != connected）：
     *  这时说「远程已就绪」是假的，改成「远程连接正在准备，先连同一张 Wi-Fi 或稍后重试」。 */
    enum class Reach { SameWifi, Remote, Both, LoopbackOnly, None, RelayPending }

    /** 名册里局域网（lan）与远程（public / relay / tailscale）各有几类入口；
     *  [relayReady] 见 [Pair.relayReady]，只影响「远程只剩中继且中继没握上」这一种情况。 */
    fun reach(kinds: Collection<String>, loopbackOnly: Boolean, relayReady: Boolean? = null): Reach {
        val k = kinds.map { it.trim().lowercase() }.filter { it.isNotEmpty() }
        if (loopbackOnly || (k.isNotEmpty() && k.all { it == "local" })) return Reach.LoopbackOnly
        val lan = k.any { it == "lan" }
        val relay = k.any { it == "relay" }
        // 公网入口（public）与 tailnet（tailscale）不靠中继：有它们就不算「远程只有中继」
        val otherRemote = k.any { it == "public" || it == "tailscale" }
        val remote = relay || otherRemote
        // 远程只有中继、中继还在准备：这条链接眼下只能同 Wi-Fi 连（Core 说 state != connected，connected 才认）
        if (remote && relay && !otherRemote && relayReady == false) return Reach.RelayPending
        return when {
            lan && remote -> Reach.Both
            lan -> Reach.SameWifi
            remote -> Reach.Remote
            else -> Reach.None
        }
    }

    /** 二维码 / 复制 / 分享用哪条：深链（`<scheme>://join#…`，紧凑）优先，没有网页写法才用 web_link；两条都不认就是 null（不出二维码） */
    fun compactLink(deep: String?, web: String?): String? =
        listOfNotNull(deep, web).firstOrNull { it.isNotBlank() && JoinLink.find(it) != null }

    /** devices.pairing.create 的几个拒绝码（Core 的 nodes_rpc）：三种各有各的说法，不能都糊成「请重试」。 */
    const val CODE_NO_REACHABLE = "no_reachable_entry"        // 名册一条可达入口都没有：重试多少次都是同一个结论
    const val CODE_RELAY_CONNECTING = "relay_connecting"      // 中继还在握手（Core 已等过一轮，retry_after_s=3）：几秒后自己就好
    const val CODE_RELAY_UNAVAILABLE = "relay_unavailable"    // 中继**出错**：再等也不会自己好，得去设备页打开 / 修复
    /** 待用码名额到顶（Core 的 PAIRING_MAX=5，每张 24 h，`auth.create_pairing`）：重试一万次还是这个码，得先去撤销或等过期 */
    const val CODE_TOO_MANY = "too_many"

    /** devices.pairing.create 回包 → [Pair]；没有能认的链接 / 没有 expires_in 返回 null（界面按「没生成」处理） */
    fun pair(r: JsonObject, nowMs: Long): Pair? {
        val link = compactLink(r.str("link"), r.str("web_link")) ?: return null
        val ttl = r.long("expires_in") ?: return null
        val kinds = r.objs("roster").mapNotNull { it.str("kind") }
        // loopback_only 是布尔：旧写法 ` r["loopback_only"] != null ` 把 false（Core 明确说「不只回环」）也当成 true，
        // 好端端的链接被说成「只监听本机」。只认真正的 true。
        val loop = r.bool("loopback_only") == true
        return Pair(link, nowMs + ttl * 1000, kinds, loop, relayReady(r))
    }

    /** 回包里 `reachability.relay` 的真实状态（Core 的 _reachability：disabled / connecting / connected / error）。
     *  connected=true（或 state=connected）才算准备好；没带 reachability（旧 Core）返回 null，界面保持老口径。
     *  这一栏就是 P0-4 那条「别拿一张不可达的码骗人」的服务端结论，客户端不再靠 kinds 里有没有 relay 自己猜。 */
    fun relayReady(r: JsonObject): Boolean? {
        val relay = r.obj("reachability")?.obj("relay") ?: return null
        val connected = relay.bool("connected")
        if (connected != null) return connected
        val state = relay.str("state")?.trim()?.lowercase()
        return when (state) {
            null, "" -> null
            "connected" -> true
            else -> false   // disabled / connecting / error：远程这一侧还没准备好
        }
    }

    /** devices.pairing.create 被 Core 拒了之后的专属文案：每条各有各的脱困动作，不能都说「请重试」。
     *  · no_reachable_entry：这台电脑没有别的设备能连上的入口（名册一条可达入口都没有，重试多少次都是同一个结论）；
     *  · relay_connecting：远程通道还在握手（Core 已经等过一轮，它回 retry_after_s=3）——几秒后自己就好，真去重试；
     *  · relay_unavailable：远程通道出了错，等不出结果——让人去设备页打开 / 修复「在外面也能连回电脑」。
     *  · too_many：这台电脑上待用的加入链接满了（最多 5 条、24 h）——重试必然失败，让人去撤销几条或等过期。
     *  其余码 / 没码返回 null，用通用的 dev_add_failed。 */
    fun createFailRes(code: String?): Int? = when (code) {
        CODE_NO_REACHABLE -> R.string.dev_add_no_reachable
        CODE_RELAY_CONNECTING -> R.string.dev_add_relay_connecting
        CODE_RELAY_UNAVAILABLE -> R.string.dev_add_relay_unavailable
        CODE_TOO_MANY -> R.string.dev_add_too_many
        else -> null
    }

    /** 这个拒绝码值不值得自动再来一次：只有「远程通道正在准备」会自己好（文案也这么写，就得真去重试）；
     *  出错 / 没有可达入口 / 其余码再要多少次都是同一个结论。 */
    fun retryableCode(code: String?): Boolean = code == CODE_RELAY_CONNECTING

    /** relay_connecting 的自动重试预算：**自己**最多再来两次（第一次生成 + 两轮 3 s 重试，约 6 s）。
     *  第 3 次（[RELAY_AUTO_RETRIES] 已用满）仍是这个码，就别再自己转：界面那时已经不写「几秒后自动重试」了。 */
    const val RELAY_AUTO_RETRIES = 2

    /** 自动重试用完时该显示的文案：中继确实没准备好，脱困动作是去设备页打开 / 修复（配「再试一次」按钮由人决定要不要再来一轮）。
     *  不能再写 dev_add_relay_connecting——那句话是「几秒后自动重试」，用完额度以后它已经不成立了。 */
    val RELAY_RETRY_USED_UP_RES: Int = R.string.dev_add_relay_unavailable

    /** relay_connecting 撞上第 [used] 次（这次之前已经自动重试过的次数）之后界面该怎么走：
     *  [autoRetry] = 还要不要自己再等 3 s 重来一次；用完时为 false，[res] 是那时该显示的文案（否则 null，用按码给的那条）。 */
    data class RelayRetry(val autoRetry: Boolean, val res: Int?)

    fun relayRetryAfter(used: Int): RelayRetry =
        if (used < RELAY_AUTO_RETRIES) RelayRetry(true, null) else RelayRetry(false, RELAY_RETRY_USED_UP_RES)

    /**
     * D9（计划第五节「纯本机核 no_reachable_entry 卡住出码」）：这个拒绝码能不能页内一键脱困。
     * no_reachable_entry 说的是「这台电脑现在没有别的设备能连上的入口」——名册里没有局域网 / 公网入口时，
     * 把联网方式切回「局域网和公网」（network.set mode=public）就能让 Core 重新签出带局域网入口的码，
     * 用户不必自己跑到设置里找。其余码（中继在准备 / 出错 / 链接过期）不靠这个开关解决，返回 false。
     */
    fun canOpenChannel(code: String?): Boolean = code == CODE_NO_REACHABLE

    /**
     * 眼下的状态算不算「不可达」，要显示一键开通道 + 监听 network.updated 自动重画（P1 复审 #5）：
     *  · 拒绝码是 no_reachable_entry（Core 名册里一条可达入口都没有）；
     *  · 或者**签发成功但 loopbackOnly**（Core 在 public 模式下对纯回环核照签，名册里只有 127.0.0.1）——
     *    这张码别的设备一定扫不通，和拒发是同一个处置。
     */
    fun unreachable(code: String?, loopbackOnly: Boolean): Boolean = canOpenChannel(code) || loopbackOnly

    /** 一键开通道那一下要发的 RPC 参数：切回「局域网和公网」（默认档，契约 MODES = public / lan） */
    fun openChannelParams(): kotlinx.serialization.json.JsonObject = jsonOf("mode" to "public")

    /** 名册里算「别的设备真连得上」的入口类型（Core 的 `roster[].kind`，与 [reach] 同一套口径：
     *  local = 只有本机回环，不在这张表里；不认识的 kind 也不算——宁可多说一句，不拿一张连不上的码骗人）。 */
    val REACHABLE_KINDS = setOf("lan", "public", "relay", "tailscale")

    /** 名册里至少有一条**非回环**的可达入口——只有这时别的设备才真连得上。
     *  空名册、只有 local 一条、或 Core 明说 loopback_only，都不算。 */
    fun hasNonLoopback(kinds: Collection<String>, loopbackOnly: Boolean): Boolean {
        if (loopbackOnly) return false
        return kindsOf(kinds).any { it in REACHABLE_KINDS }
    }

    /** 面板打开时先看手上那条还能不能用（P1-3）：Core 只留 5 条待用码（每条 24 h），每开一次面板签一张的话第 6 次就回
     *  too_many —— 界面只剩「请重试」，而重试必然失败（要等 24 h 或去 Core 清 devices.pairing）。
     *  所以：**没过期 + 名册里有非回环入口 + 还够对方用**（[InstallHintLogic.REUSE_MIN_LEFT_MS]）就复用，不再签发。
     *  回环那一条不复用：别的设备本来就扫不通它，留着不如重签一张看看名册有没有变好。 */
    fun reusable(cached: Pair?, nowMs: Long): Pair? = cached?.takeIf {
        it.expiresAtMs - nowMs >= InstallHintLogic.REUSE_MIN_LEFT_MS && hasNonLoopback(it.kinds, it.loopbackOnly)
    }

    /** 点了「一键开通道」之后要不要再签一张（P1-2，D9 实测）：`network.set` 只改「谁能连进来」，造不出监听地址、也打不开中继。
     *  [before] / [after] 都是名册里的入口类型（roster[].kind）：
     *  · 名册没变 → false（再签一张还是同一份名册，只是白占一个 24 h 待用名额）；
     *  · 从空 / 只有回环到仍然只有回环 → false（别的设备还是连不上，界面该给结论 + 下一步，不是同一个死循环）；
     *  · 多出了非回环入口 → true（这时才真该重签出码）。 */
    fun shouldResignAfterOpenChannel(before: Collection<String>, after: Collection<String>): Boolean {
        if (!hasNonLoopback(after, false)) return false
        return kindsOf(after) != kindsOf(before)
    }

    /** 这一刻「一键开通道」是不是空操作（P1-2）：Core 已经是「局域网和公网」（[mode] = public），名册却还是空 / 只剩回环。
     *  联网方式没得改，监听地址和中继也不会因为这个开关出现 —— 点下去只会白签一张 24 h 的码、界面逐像素不变（d9-01/02 同 md5）。
     *  [mode] 未知（老 Core / 读失败）时不说死，照旧让它点：点了会重签一次，名册变没变由 [shouldResignAfterOpenChannel] 判。 */
    fun openChannelPointless(mode: String?, kinds: Collection<String>, loopbackOnly: Boolean): Boolean =
        !hasNonLoopback(kinds, loopbackOnly) && mode?.trim()?.lowercase() == "public"

    /** `too_many` 之后「重新生成」不该无限重试：名额要等 24 h 才回来，点多少次都是同一个结论。
     *  按钮置灰，脱困动作（去电脑上撤销 / 等过期）由 `dev_add_too_many` 那句话负责说。 */
    fun regenerateBlocked(code: String?): Boolean = code == CODE_TOO_MANY

    /** 这句「只有回环」的结论该信多久（P1-3）：纯本机核上它不会自己变好，等 `network.updated` 来推翻。
     *  期间再打开面板就别再签一张（否则 5 个待用名额十几次开关就用光了，而每张都是别人扫不通的码）。 */
    const val LOOPBACK_MEMO_MS = 10 * 60_000L

    /** 上次签出来「只有回环 / 一条入口都没有」这句话还该不该信：[atMs] 是上次记下的时刻（0 = 没记过）。 */
    fun loopbackMemoFresh(atMs: Long, nowMs: Long): Boolean = atMs > 0L && nowMs - atMs in 0 until LOOPBACK_MEMO_MS

    /** 名册 → 入口类型的集合（比名册「变没变」用） */
    private fun kindsOf(kinds: Collection<String>): Set<String> =
        kinds.map { it.trim().lowercase() }.filter { it.isNotEmpty() }.toSet()

    /** 「同 Wi-Fi 可直连 / 远程已就绪」这行提示用哪个文案资源 */
    fun reachRes(q: Reach): Int = when (q) {
        Reach.Both -> R.string.dev_add_reach_both
        Reach.SameWifi -> R.string.dev_add_reach_same
        Reach.Remote -> R.string.dev_add_reach_remote
        Reach.LoopbackOnly -> R.string.dev_add_reach_loopback
        Reach.None -> R.string.dev_add_reach_none
        Reach.RelayPending -> R.string.dev_add_reach_relay_pending
    }
}

@Composable
fun AddDeviceButton() {
    var open by remember { mutableStateOf(false) }
    Pill(tr(R.string.dev_add_device), { open = true }, Modifier.fillMaxWidth().padding(bottom = 16.dp), kind = PillKind.Primary)
    if (open) AddDeviceDialog { open = false }
}

/** 面板关掉再打开时能复用的那条加入链接（P1-3，进程内一行缓存）：
 *  每开一次面板就签一张 24 h 的码，而 Core 只留 5 条（`auth.PAIRING_MAX`），第 6 次回 `too_many` 之后界面只能干等 24 h。
 *  按 hostId 隔开：换一台 Familiar 就不认这条了（链接里的 Core 公钥 / 入口都是上一台的）。 */
private object PairCache {
    private var hostId: String? = null
    private var pair: AddDeviceLogic.Pair? = null
    /** 上次在这台电脑上签出来就只有回环（别的设备一定连不上）的时刻：名册没变就别再签一张白占名额 */
    private var loopbackHost: String? = null
    private var loopbackAt = 0L

    /** 还能用的那条（没过期 + 有非回环入口，见 [AddDeviceLogic.reusable]）；没有就是 null，照旧去签发 */
    fun peek(host: String?, nowMs: Long): AddDeviceLogic.Pair? =
        if (host != null && host == hostId) AddDeviceLogic.reusable(pair, nowMs) else null

    fun put(host: String?, p: AddDeviceLogic.Pair) {
        if (host == null) return
        if (host != hostId) { hostId = host; pair = null; loopbackHost = null; loopbackAt = 0L }
        pair = p
        loopbackAt = 0L
    }

    /** 刚签出来就只有回环 / 一条可达入口都没有：记下来，下次打开面板别再签一张（[AddDeviceLogic.hasNonLoopback] 的反面） */
    fun noteLoopback(host: String?) {
        if (host == null) return
        loopbackHost = host
        loopbackAt = System.currentTimeMillis()
    }

    /** 这台电脑刚被判定「只有回环」、之后也没听见网络变化 → 现在重签出来还是同一份名册 */
    fun stuckOnLoopback(host: String?, nowMs: Long): Boolean =
        host != null && host == loopbackHost && AddDeviceLogic.loopbackMemoFresh(loopbackAt, nowMs)

    /** 网络真的变了（`network.updated`）：上一句「只有回环」作废，下次打开面板照旧去签发看看名册变没变 */
    fun networkChanged() {
        loopbackAt = 0L
    }
}

@Composable
private fun AddDeviceDialog(onClose: () -> Unit) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var pair by remember { mutableStateOf<AddDeviceLogic.Pair?>(null) }
    var loading by remember { mutableStateOf(true) }
    var failed by remember { mutableStateOf(false) }
    // Core 拒签时要说清是哪种（no_reachable_entry / relay_connecting / relay_unavailable → 各自的文案），不能一律「请重试」
    var failRes by remember { mutableStateOf<Int?>(null) }
    var generation by remember { mutableStateOf(0) }
    // relay_connecting 的自动重试次数（文案写的是「几秒后自动重试」，那就真等几秒再来一次；
    // 预算 = AddDeviceLogic.RELAY_AUTO_RETRIES，用完之后按出错说，按钮从「重新生成」变「再试一次」）
    var autoRetries by remember { mutableStateOf(0) }
    // 自动重试已经用完（最后一次仍是 relay_connecting）：界面不再说「几秒后自动重试」，改人点「再试一次」
    var retryUsedUp by remember { mutableStateOf(false) }
    // D9：这条失败能不能页内一键开通道（no_reachable_entry / 成功但只回环才有），以及这一次点击在不在进行
    var failCode by remember { mutableStateOf<String?>(null) }
    var opening by remember { mutableStateOf(false) }
    // D9/P1-2：「一键开通道」已经证明改不到什么（联网方式本来就是 public，名册还是空 / 只剩回环）——
    // 这时不再白点、更不再白签一张 24 h 的码，改说一句结论 + 下一步
    var openStuck by remember { mutableStateOf(false) }
    // Core 现在报的联网方式（network.get，只读、不占名额）：null = 还不知道（老 Core / 没读到），不当成「肯定是 public」
    var netMode by remember { mutableStateOf<String?>(null) }
    // 点了开通道、重签还没回来时记下「开之前的名册」：回来跟开之后比一比，名册没变就别再自动重签（纯逻辑 shouldResignAfterOpenChannel）
    var afterOpenKinds by remember { mutableStateOf<List<String>?>(null) }
    // 上一次因为 network.updated 自动重画的时间：同一次网络变化只签一次（Core 待用令牌最多 5 个，刷多了会把好码刷成错误页）
    var lastNetRefreshAt by remember { mutableLongStateOf(0L) }
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(generation) {
        loading = true; failed = false; pair = null; failRes = null; retryUsedUp = false; openStuck = false
        // 重生成一开始就把上一次的拒绝码清掉：留着它会让「通道在别处被打开」的监听继续生效，
        // 每次 network.updated 都再签一张（Core 最多 5 个待用令牌，很快就把有效二维码刷成错误页，P1 复审 #6）
        failCode = null
        // P1-3：面板刚打开（generation == 0）先看手上那条还能不能用 —— 每开一次面板签一张 24 h 的码，
        // Core 只留 5 条（PAIRING_MAX），第 6 次就 too_many，而界面上「重新生成」怎么点都还是那个错误。
        // 人点「重新生成 / 再试一次」时 generation 已经加过，照旧签发新的一张。
        val host = runCatching { g.store.session()?.hostId }.getOrNull()
        val cached = if (generation == 0) PairCache.peek(host, System.currentTimeMillis()) else null
        if (cached != null) {
            pair = cached
            loading = false
            return@LaunchedEffect
        }
        // 上次打开面板时这台电脑就只有回环（而且之后没听见网络变化）：再签一张还是同一份名册，
        // 只是白占一个 24 h 的待用名额 —— D9 里连开 6 次面板正是这么走到 too_many 的。直接给同一句结论；
        // 人真要现在试，「重新生成」那一下照样真去签发。
        if (generation == 0 && PairCache.stuckOnLoopback(host, System.currentTimeMillis())) {
            openStuck = true
            loading = false
            return@LaunchedEffect
        }
        // 自己解析（不再只取 InstallHintLogic.link）：二维码要紧凑深链，提示要知道名册里有哪些入口
        try {
            val p = AddDeviceLogic.pair(g.client.request("devices.pairing.create", jsonOf("ttl_s" to InstallHintLogic.LINK_TTL_S)), System.currentTimeMillis())
            pair = p
            failed = p == null
            if (p != null) {
                failCode = null // 签发成功：上一次的拒绝码作废（监听与「开通道」按钮都跟着收）
                if (AddDeviceLogic.hasNonLoopback(p.kinds, p.loopbackOnly)) {
                    PairCache.put(host, p) // 下次打开面板先复用它，别再占一个待用名额
                } else {
                    PairCache.noteLoopback(host) // 只回环：这张别的设备一定连不上，记住这句结论，别再签第二张
                }
            }
        } catch (e: RpcException) {
            // 名册里一条别的设备能连上的入口都没有时 Core 直接拒发（no_reachable_entry）：这句话不是「请重试」。
            // 中继还在握手（relay_connecting）是唯一会自己好的：文案说「几秒后自动重试」，这里就真的等 Core 说的那几秒再来一次。
            failed = true; failRes = AddDeviceLogic.createFailRes(e.code); failCode = e.code
            if (AddDeviceLogic.retryableCode(e.code)) {
                val next = AddDeviceLogic.relayRetryAfter(autoRetries)   // 预算用没用完由纯逻辑说（单测见 AddDeviceLogicTest）
                if (next.autoRetry) {
                    autoRetries++
                    loading = false
                    delay(3_000)
                    generation++
                    return@LaunchedEffect
                }
                // P2：自动重试已经用完，这次仍是 relay_connecting —— 不能再显示「几秒后自动重试」（界面已经不动了，
                // 那句话是空的）。换成中继出错的脱困说法，按钮改「再试一次」，由人决定要不要再来一轮。
                failRes = next.res
                retryUsedUp = true
            }
        } catch (_: Exception) {
            failed = true
        }
        // P1-2：点了「一键开通道」之后的名册还跟开之前一样（还是空 / 只剩回环）→ 别再自动重签一张，
        // 改成在界面上直说结论 + 下一步（D9：以前这时界面逐像素不变，用户以为坏了）
        val before = afterOpenKinds
        if (before != null) {
            afterOpenKinds = null
            openStuck = !AddDeviceLogic.shouldResignAfterOpenChannel(before, pair?.kinds ?: emptyList())
        }
        // 这一屏不可达（Core 拒发 / 签发成功但只回环）时问一眼联网方式（只读、不占名额）：
        // 「一键开通道」能不能真改到什么，由 network.get 的 mode 和当前名册一起判（见 openChannelPointless）
        if (AddDeviceLogic.unreachable(failCode, pair?.loopbackOnly == true)) {
            netMode = runCatching { g.client.request("network.get", jsonOf()) }.getOrNull()?.str("mode") ?: netMode
        }
        loading = false
    }
    /** 眼下这一屏是不是「不可达」：Core 明确拒发（no_reachable_entry）**或**签发成功但名册只剩回环。
     *  两种都要给一键开通道，也都要监听 network.updated 自动重画（#5：loopback_only=true 以前被漏掉，用户拿到一张别人扫不通的码）。 */
    val unreachable = AddDeviceLogic.unreachable(failCode, pair?.loopbackOnly == true)
    // D9：通道在别处被打开（用户自己开、Core 探测到新网卡）时自动刷出二维码 —— 不用再点一次「重新生成」。
    // 去抖：同一次网络变化（2 s 内连来几条 network.updated）只重画一次，别把待用令牌签光。
    LaunchedEffect(unreachable) {
        if (!unreachable) return@LaunchedEffect
        g.client.events.collect { e ->
            if (e.event != "network.updated") return@collect
            val t = System.currentTimeMillis()
            if (t - lastNetRefreshAt < 2_000L) return@collect
            lastNetRefreshAt = t
            PairCache.networkChanged()   // 网络真的变了：上一句「只有回环」作废
            autoRetries = 0; retryUsedUp = false; generation++
        }
    }
    LaunchedEffect(pair) {
        val expiry = pair?.expiresAtMs ?: return@LaunchedEffect
        now = System.currentTimeMillis()
        while (now < expiry) {
            delay(minOf(1_000L, expiry - now))
            now = System.currentTimeMillis()
        }
    }
    /**
     * 「一键开通道」（D9）：把联网方式切回「局域网和公网」。
     * 开之前先问一眼现在的 mode（network.get，只读、不占名额）：本来就已经是 public、名册却还是空 / 只剩回环 →
     * 这个开关改不了任何东西（`network.set` 只改「谁能连进来」，造不出监听地址、也打不开中继，D9 实测界面逐像素不变），
     * 就别再白签一张 24 h 的待用码，直接给结论 + 下一步（[R.string.dev_add_open_stuck]）。
     * 真改到了（原本是「只局域网」）才重签一次；重签回来再比名册，没变就停手（[AddDeviceLogic.shouldResignAfterOpenChannel]）。
     */
    fun openChannel() {
        if (opening) return
        opening = true
        scope.launch {
            val beforeKinds = pair?.kinds ?: emptyList()
            val loopbackOnly = pair?.loopbackOnly == true
            val modeBefore = runCatching { g.client.request("network.get", jsonOf()) }.getOrNull()?.str("mode")
            if (modeBefore != null) netMode = modeBefore
            if (AddDeviceLogic.openChannelPointless(modeBefore, beforeKinds, loopbackOnly)) {
                opening = false
                openStuck = true
                return@launch
            }
            val ok = runCatching { g.client.request("network.set", AddDeviceLogic.openChannelParams()) }.isSuccess
            opening = false
            if (!ok) { snack.show(tr(R.string.dev_add_open_failed)); return@launch }
            netMode = "public"
            // 吃掉我们自己这次 network.set 引起的 network.updated：不吞的话 2 s 内还会再签一张（D9 观察到 63 ms 内两张）
            lastNetRefreshAt = System.currentTimeMillis()
            autoRetries = 0; retryUsedUp = false
            afterOpenKinds = beforeKinds
            generation++
        }
    }
    /** 眼下这一屏「开通道也白开」：已经试过（openStuck）或现在就能看出来（联网方式本来就是 public + 名册空 / 只回环） */
    val stuck = openStuck || AddDeviceLogic.openChannelPointless(netMode, pair?.kinds ?: emptyList(), pair?.loopbackOnly == true)
    /** 不可达那一支的收尾：能真改到就给「一键开通道」，改不到就直说结论 + 下一步（不再白点、不再白签一张 24 h 的码）。
     *  三支（拒发 / 签发成功但只回环 / 上次就判定只回环而没签）共用同一份，别再各抄一遍
     *  （以前两份 network.set 的副本还容易只改一半）。 */
    val channelAction: @Composable () -> Unit = {
        if (stuck) {
            Text(tr(R.string.dev_add_open_stuck), Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                style = MuseType.caption, color = Muse.destructive)
        } else {
            Pill(tr(if (opening) R.string.dev_add_open_working else R.string.dev_add_open_channel), { openChannel() },
                Modifier.fillMaxWidth(), kind = PillKind.Primary, enabled = !opening)
        }
    }
    val current = pair?.takeIf { it.expiresAtMs > now }
    AlertDialog(
        onDismissRequest = onClose,
        shape = RoundedCornerShape(20.dp),
        containerColor = Muse.surface,
        title = { Text(tr(R.string.dev_add_device), style = MuseType.cardTitle) },
        text = {
            val scroll = rememberScrollState()
            LaunchedEffect(generation) { scroll.scrollTo(0) }
            Column(Modifier.fillMaxWidth().verticalScroll(scroll), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                // 这句是「点「扫码」扫这个二维码」：只有真会出码时才说（加载中 / 有可扫的链接）。
                // 只回环、开通道也白开、名额满了、已过期这几种都不出码，先把人劝去扫一张不存在的码等于没说（D9 P1-1 的同一类问题）
                if (loading || (current != null && !current.loopbackOnly && !stuck)) {
                    Text(tr(R.string.dev_add_body), style = MuseType.body)
                }
                when {
                    loading -> Text(tr(R.string.dev_add_loading), style = MuseType.caption)
                    failed -> {
                        Text(tr(failRes ?: R.string.dev_add_failed), Modifier.semantics { liveRegion = LiveRegionMode.Polite }, style = MuseType.caption, color = Muse.destructive)
                        // D9：no_reachable_entry 在页内一键开通道（切回「局域网和公网」），成功后自动重新出码
                        if (AddDeviceLogic.canOpenChannel(failCode)) channelAction()
                    }
                    // 这条链接眼下用不上（过期 / 上一次就签成「只有回环」而被记住，这次压根没签）：
                    // 都给结论 + 下一步，而不是「已过期，请重新生成」那种看不懂的循环
                    stuck && (current == null || current.loopbackOnly) -> channelAction()
                    current == null -> Text(tr(R.string.dev_add_expired), Modifier.semantics { liveRegion = LiveRegionMode.Polite }, style = MuseType.caption, color = Muse.destructive)
                    // #5：签发成功、但名册里只剩回环（Core 在 public 模式下对纯回环核照签）——
                    // 这张码别的设备一定扫不通，不展示它，按「不可达」处理：说清原因 + 同一套一键开通道。
                    current.loopbackOnly -> {
                        // 开通道还能改到（现在还不是「局域网和公网」）才先说这句原因；改不到就直接给结论 + 下一步
                        if (!stuck) {
                            Text(tr(R.string.dev_add_reach_loopback), Modifier.semantics { liveRegion = LiveRegionMode.Polite }, style = MuseType.caption, color = Muse.destructive)
                        }
                        channelAction()
                    }
                    else -> {
                        // 二维码和下面的链接是同一串（zxing 已是依赖，Qr.encode / QrImage 在 ui/Qr.kt）；对面「添加这台设备」页能扫
                        BoxWithConstraints(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) { QrImage(current.link, minOf(maxWidth, 300.dp)) }
                        // 这条链接怎么连得上：按 Core 回的名册说话（局域网入口 → 同 Wi-Fi 直连；公网 / 中继 → 远程）
                        // relayReady 取 Core 的 reachability.relay（中继没握上时只说「正在准备」，不说「远程已就绪」）
                        val reach = AddDeviceLogic.reach(current.kinds, current.loopbackOnly, current.relayReady)
                        Text(tr(AddDeviceLogic.reachRes(reach)),
                            style = MuseType.caption,
                            color = if (reach == AddDeviceLogic.Reach.LoopbackOnly) Muse.destructive else Muse.textSecondary)
                        SelectionContainer { Text(current.link, style = MuseType.caption) }
                        Text(tr(R.string.dev_add_expiry), style = MuseType.caption, color = Muse.textSecondary)
                        Pill(tr(R.string.dev_add_copy), {
                            if (current.expiresAtMs <= System.currentTimeMillis()) { now = System.currentTimeMillis(); return@Pill }
                            (ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager)
                                .setPrimaryClip(ClipData.newPlainText("Familiar", current.link))
                            snack.show(tr(R.string.dev_add_copied))
                        })
                        Pill(tr(R.string.dev_add_share), {
                            if (current.expiresAtMs <= System.currentTimeMillis()) { now = System.currentTimeMillis(); return@Pill }
                            scope.launch {
                                runCatching { ctx.startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, current.link), null)) }
                                    .onFailure { snack.show(tr(R.string.action_failed)) }
                            }
                        })
                    }
                }
            }
        },
        confirmButton = { TextButton(onClose) { Text(tr(R.string.close)) } },
        // 手动刷新一律把自动重试预算归零：不归零的话，前面用掉的次数会带到下一轮（第 3 次就没额度了，界面又停在「几秒后自动重试」）
        // too_many（待用码名额到顶）时置灰：名额要等 24 h 才回来，点多少次都是同一个错误（P1-3）
        dismissButton = {
            TextButton({ autoRetries = 0; retryUsedUp = false; generation++ },
                enabled = !loading && !AddDeviceLogic.regenerateBlocked(failCode)) {
                Text(tr(if (retryUsedUp) R.string.dev_add_retry else R.string.dev_add_refresh))
            }
        },
    )
}

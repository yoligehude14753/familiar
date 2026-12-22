// 连接横幅（onboarding-empty §8.1 §8.2）：顶栏下方、页面内容上方，左右 20dp，文字居左、「立即重试」在右。
// 已连接不显示；5 s 内连上不显示；没联网单独说；30 s 或连续 5 次失败 / 鉴权失败才给重试。不出现地址、id、秒数、次数。
// 「等了多久」从 CoreClient.downSince 算：回前台、网络恢复、点重试时重新起算，进程被系统冻结的那段不算
// （原来按墙上时钟从断开那刻算，手机在后台被冻几分钟，点开那一刻直接是「暂时连不上」）。
// 时间只在门槛处更新（ui/ConnBannerClock.kt）：原来每秒 tick++ 把整块 Banner 重组一次，连不上时把主线程压到 ANR
// （D2 模拟器 trace ConnBanner.kt:53）。联网状态改由 ConnectivityManager 回调推，不再每秒问一次。
// 依赖：Graph.client.state / downSince；ConnectivityManager 判断有没有网。
package dev.yoli.pam.ui

import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.ui.draw.clip
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.mutableStateOf
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.tr
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.distinctUntilChanged

@Composable
fun ConnBanner() {
    val g = LocalGraph.current
    val conn by g.client.state.collectAsStateWithLifecycle()
    val up = conn is ConnState.Connected
    // 连上过才说「正在重新连接…」，从没连上过一直是「正在连接…」（§8.1 S2/S3）
    var everUp by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(up) { if (up) everUp = true }
    val restarting by g.client.restarting.collectAsStateWithLifecycle()
    if (LocalConnectCover.current) return // 首次连接遮罩盖着时不重复显示
    if (up) { if (restarting != null) RestartBar(tr(R.string.cb_restart_soon)); return }
    // 联网状态走系统推送（默认网络回调）：状态真的变了才重组一次
    val online = rememberOnline()
    // 时钟：只在真正会变样的门槛处醒一次（5 s 静默期结束 / 30 s 连不上 / 300 s 升级期结束），
    // 别的秒数不重组——原来每秒 tick++ 让整块 Banner 全量重组，连不上时主线程被压到 ANR
    val since by g.client.downSince.collectAsStateWithLifecycle()
    var waited by remember(since) { mutableLongStateOf(connBannerWaited(since, System.currentTimeMillis())) }
    LaunchedEffect(since, conn, everUp, online, restarting) {
        while (true) {
            val next = connBannerNextWakeMs(waited, conn, everUp, online, restarting) ?: break
            delay(next)
            val now = connBannerWaited(since, System.currentTimeMillis())
            if (now <= waited) break // 时钟没往前走（进程被冻 / 时间被改）：等下一次重组再算，不原地打转
            waited = now
        }
    }
    // 计划内重启断开的这段（CONN_UPGRADE_MS 内）不算连不上
    if (restarting == dev.yoli.pam.net.Restart.Now && waited < CONN_UPGRADE_MS) { RestartBar(tr(R.string.cb_upgrading)); return }
    if (online && waited < CONN_QUIET_MS) return
    val issue by g.connIssue.collectAsStateWithLifecycle()
    // Core 明确拒绝（登录失效 / 换了 Core）：不说「连不上」，说要重新登录，按钮也换成「重新登录」
    val rejected = online && connRejected(conn, issue)
    val text = if (rejected) tr(R.string.ci_rejected_short) else connStatusText(conn, waited, everUp, online) ?: return
    val retry = online && connUnreachable(conn, waited)
    val tried = connIssueTried(issue)
    val skipped = connIssueSkipped(issue)
    var details by remember { mutableStateOf(false) }
    var relogin by remember { mutableStateOf(false) }
    // 底色与圆点同 web .connbar：警示底色；连不上 / 没联网红点，连接中黄点
    val bad = retry || !online
    Row(
        Modifier.fillMaxWidth().background(Muse.warnFill).padding(horizontal = 20.dp, vertical = 8.dp)
            .semantics { liveRegion = if (bad) LiveRegionMode.Assertive else LiveRegionMode.Polite },
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Row(Modifier.weight(1f, fill = false), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(8.dp).clip(CircleShape).background(if (bad) Muse.destructive else Muse.warn))
            Spacer(Modifier.width(8.dp))
            Text(text, style = MuseType.caption, color = Muse.text)
        }
        if (rejected) {
            Spacer(Modifier.width(12.dp))
            Pill(tr(R.string.ci_relogin), { relogin = true }, compact = true, kind = PillKind.Ghost)
        } else if (retry) {
            // 连不上：「详情」里列出试过的线路和原因，并能换一个入口 / 重新登录（横幅本身不写地址）
            Spacer(Modifier.width(12.dp))
            Pill(tr(R.string.ci_details), { details = true }, compact = true, kind = PillKind.Ghost)
            Spacer(Modifier.width(8.dp))
            Pill(tr(R.string.cb_retry_now), { g.client.reconnectNow(user = true) }, compact = true, kind = PillKind.Ghost) // reconnectNow 重新起算 downSince
        }
    }
    if (details) ConnIssueDialog(tried, skipped) { details = false }
    if (relogin) ReloginDialog({ relogin = false })
}

/** 能不能上互联网（语义同原来每秒算一次的那个判断：默认网络有 NET_CAPABILITY_INTERNET） */
private fun hasInternet(cm: ConnectivityManager?): Boolean =
    cm?.activeNetwork?.let { cm.getNetworkCapabilities(it)?.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) } == true

/** 有没有网，由 ConnectivityManager 的默认网络回调推：网络来了 / 没了 / 能力变了才重组一次。
 *  原来跟着每秒 tick 在主线程上重问一次 activeNetwork（每秒一次 binder 查询），是连不上时 ANR 的另一半。
 *  回到前台时 collectAsStateWithLifecycle 会重新订阅，冷启动那一刻的值也会重算一遍。 */
@Composable
private fun rememberOnline(): Boolean {
    val ctx = LocalContext.current
    val cm = remember(ctx) { ctx.getSystemService(ConnectivityManager::class.java) }
    val flow = remember(cm) {
        callbackFlow {
            fun push() { trySend(hasInternet(cm)) }
            val cb = object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) { push() }
                override fun onLost(network: Network) { push() }
                override fun onUnavailable() { push() }
                override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) { push() }
            }
            push()
            // 缺 ACCESS_NETWORK_STATE 时注册会抛：当作「没网」，别让横幅把界面带崩
            if (runCatching { cm?.registerDefaultNetworkCallback(cb) }.isFailure) trySend(false)
            awaitClose { runCatching { cm?.unregisterNetworkCallback(cb) } }
        }.distinctUntilChanged()
    }
    val online by flow.collectAsStateWithLifecycle(initialValue = hasInternet(cm))
    return online
}

/** 计划内重启：信息色圆点，不给重试 */
@Composable
private fun RestartBar(text: String) {
    Row(
        Modifier.fillMaxWidth().background(Muse.warnFill).padding(horizontal = 20.dp, vertical = 8.dp).semantics { liveRegion = LiveRegionMode.Polite },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(8.dp).clip(CircleShape).background(Muse.accent))
        Spacer(Modifier.width(8.dp))
        Text(text, style = MuseType.caption, color = Muse.text)
    }
}

/** 计划内重启断开后这么久之内说「正在升级」，再久就按普通断线（同 web CONN_UI.upgradeMs） */
const val CONN_UPGRADE_MS = 300_000L

/** 断开这么久之内界面什么都不显示（横幅、形象、常驻通知同一个数）。原来 3 s：公网入口连一次就要 2–4 s，几乎每次重连都露出横幅 */
const val CONN_QUIET_MS = 5_000L
/** 连不上的门槛：等了这么久，或连续失败这么多次（退避 0 / 0.5 / 1 / 2 / 4 s，五次约 8 s） */
const val CONN_UNREACHABLE_MS = 30_000L
const val CONN_UNREACHABLE_FAILS = 5

/** 启动时从没连上过的那一页（ConnectCover）沿用原门槛：15 s / 连续 3 次（三端启动页同一组，web main.tsx、macOS PageState.swift） */
const val CONN_LAUNCH_MS = 15_000L
const val CONN_LAUNCH_FAILS = 3

/** 连不上的门槛（§8.1 S5）：30 s 还没连上、连续 5 次失败、或鉴权失败。横幅、快速对话页、形象、前台通知共用。
 *  原来 15 s / 3 次：Core 发版重启要十几秒才回来、连接被拒 1 秒多就攒够 3 次，每次重启都显示成「暂时连不上」 */
fun connUnreachable(conn: ConnState, waitedMs: Long, afterMs: Long = CONN_UNREACHABLE_MS, fails: Int = CONN_UNREACHABLE_FAILS): Boolean {
    val attempt = when (conn) { is ConnState.Connecting -> conn.attempt; is ConnState.Waiting -> conn.attempt; else -> 0 }
    return waitedMs >= afterMs || attempt >= fails || conn is ConnState.AuthFailed || conn is ConnState.Outdated
}

/** 连接状态文案（chat-status §12，三处同一组）：已连接返回 null；没联网 → 没联网；登录被 Core 拒绝 → 需要重新登录；连不上 → 暂时连不上；从没连上过 → 正在连接…；否则正在重新连接…。 */
fun connStatusText(conn: ConnState, waitedMs: Long, everUp: Boolean, online: Boolean = true): String? = when {
    conn is ConnState.Connected -> null
    !online -> tr(R.string.cb_offline)
    conn is ConnState.AuthFailed -> tr(R.string.ci_rejected_short) // Core 明确拒绝：不是「连不上」
    connUnreachable(conn, waitedMs) -> tr(R.string.cb_unreachable)
    !everUp -> tr(R.string.connecting)
    else -> tr(R.string.cb_reconnecting)
}
